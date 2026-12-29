"""Check loaded annotations against GO annotation rules; overlay results, never filter.

Rule metadata is vendored from go-site (go_rules_upstream.yaml); AmiGO's checks
are SQL over the integrated tables (go_rules.yaml). Every source annotation is
kept: a failing annotation gains its rule IDs, and each rule gains a record with
violation counts. Hard-fail rules should find few violations in released GAFs,
since the GO pipeline filters those rows before release.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pyarrow as pa
import yaml

from amigo3.db import open_build
from amigo3.loading import load_table

HERE = Path(__file__).parent
UPSTREAM_PATH = HERE / "go_rules_upstream.yaml"
CHECKS_PATH = HERE / "go_rules.yaml"
GROUPS = {
    "hard": "Hard-fail rules (filtered by the GO pipeline)",
    "soft": "Soft-fail rules (reported, kept in releases)",
    "mixed": "Mixed-mode rules (non-experimental filtered, experimental reported)",
}
OBO = "http://purl.obolibrary.org/obo/"
ONLY_IN_TAXON = "RO:0002162"  # go-plus renders only_in_taxon as SubClassOf in_taxon some X
NEVER_IN_TAXON = "RO:0002161"
STRINGS = (
    "id",
    "label",
    "description",
    "rule_type",
    "fail_mode",
    "upstream_fail_mode",
    "upstream_status",
    "check_sql",
    "check_note",
    "source_url",
    "upstream_commit",
    "search_text",
)
SCHEMA = pa.schema(
    [(key, pa.string()) for key in STRINGS]
    + [
        ("is_checked", pa.bool_()),
        ("violation_count", pa.int64()),
        ("violating_gene_count", pa.int64()),
        ("violating_species", pa.list_(pa.string())),
    ]
)


def group_id(fail_mode: str) -> str:
    return f"fail_mode:{fail_mode}"


def rule_definitions() -> list[dict]:
    """Upstream rules, each with the effective fail mode of any AmiGO check."""
    upstream = yaml.safe_load(UPSTREAM_PATH.read_text())
    checks = yaml.safe_load(CHECKS_PATH.read_text())["checks"]
    unknown = set(checks) - {rule["id"] for rule in upstream["rules"]}
    if unknown:
        raise ValueError(f"Checks for rules absent from go-site metadata: {sorted(unknown)}")
    rules = []
    for rule in upstream["rules"]:
        check = checks.get(rule["id"])
        fail_mode = (check or {}).get("fail_mode", rule["fail_mode"])
        if check and fail_mode not in GROUPS:
            raise ValueError(f"{rule['id']}: checked rules need a known fail mode")
        rules.append({**rule, "check": check, "effective_fail_mode": fail_mode, "commit": upstream["commit"]})
    return rules


def curie(identifier: str) -> str:
    return identifier.replace(OBO, "").replace("_", ":", 1) if identifier.startswith(OBO) else identifier


def load_taxon_constraints(db, data: Path | None, manifest: dict | None) -> dict | None:
    """GO taxon constraints and NCBITaxon ancestry from the GO-plus snapshot, if loaded."""
    sources = [s for s in (manifest or {}).values() if s["kind"] == "go_plus_json"]
    if not sources:
        return None
    source = sources[0]
    constraints, parents, labels = set(), defaultdict(set), {}
    for graph in json.loads((data / source["path"]).read_text())["graphs"]:
        for edge in graph.get("edges", []):
            subject, predicate, target = curie(edge["sub"]), curie(edge["pred"]), curie(edge["obj"])
            if predicate == ONLY_IN_TAXON and subject.startswith("GO:"):
                constraints.add((subject, "only_in", target))
            elif predicate == "is_a" and subject.startswith("NCBITaxon:"):
                parents[subject].add(target)
        for node in graph.get("nodes", []):
            subject = curie(node["id"])
            if subject.startswith("NCBITaxon:") and node.get("lbl"):
                labels[subject] = node["lbl"]
            if subject.startswith("GO:"):
                for value in node.get("meta", {}).get("basicPropertyValues", []):
                    if curie(value["pred"]) == NEVER_IN_TAXON:
                        constraints.add((subject, "never_in", curie(value["val"])))
    # Loaded taxa absent from GO-plus's taxon import, attached by curated parents.
    for child, parent in (yaml.safe_load(CHECKS_PATH.read_text()).get("taxon_parents") or {}).items():
        parents[child].add(parent)
    closure = {}

    def ancestors(taxon, path=()):
        if taxon not in closure:
            if taxon in path:
                raise ValueError(f"Cycle in NCBITaxon is_a hierarchy at {taxon}")
            result = {taxon}
            for parent in parents.get(taxon, ()):
                result |= ancestors(parent, (*path, taxon))
            closure[taxon] = result
        return closure[taxon]

    pairs = [(taxon, ancestor) for taxon in sorted(parents) for ancestor in sorted(ancestors(taxon))]
    for name, columns, values in (
        (
            "go_taxon_constraints",
            ("term_id", "constraint_type", "taxon_id", "taxon_label"),
            [(*c, labels.get(c[2])) for c in sorted(constraints)],
        ),
        ("taxon_ancestors", ("taxon_id", "ancestor_id"), pairs),
    ):
        table = pa.table(
            {column: [row[i] for row in values] for i, column in enumerate(columns)},
            schema=pa.schema([(column, pa.string()) for column in columns]),
        )
        load_table(db, name, table)
    unresolved = [
        r[0]
        for r in db.execute("""SELECT DISTINCT taxon_id FROM annotations
            WHERE taxon_id NOT IN (SELECT taxon_id FROM taxon_ancestors) ORDER BY 1""").fetchall()
    ]
    return {
        "source": source["id"],
        "only_in_taxon": sum(c[1] == "only_in" for c in constraints),
        "never_in_taxon": sum(c[1] == "never_in" for c in constraints),
        "taxa": len(parents),
        "unresolved_annotation_taxa": unresolved,
    }


def term_taxon_constraints(db, term_id: str) -> list[dict] | None:
    """GO taxon constraints on a term and its is_a/part_of ancestors, as GORULE:0000013 applies them.

    None when the build has no GO-plus snapshot, so callers can tell "no constraint"
    from "constraints not loaded". A term absent from the ontology has only its own.
    """
    if not db.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'go_taxon_constraints'"
    ).fetchone()[0]:
        return None
    closure = db.execute("SELECT isa_partof_closure FROM terms WHERE id = ?", [term_id]).fetchone()
    return (
        db.execute(
            """SELECT c.constraint_type, c.taxon_id, c.taxon_label, c.term_id,
              coalesce(t.label, c.term_id) AS term_label, c.term_id <> ? AS inherited
            FROM go_taxon_constraints c LEFT JOIN terms t ON t.id = c.term_id
            WHERE list_contains(?, c.term_id)
            ORDER BY inherited, c.constraint_type DESC, c.taxon_id, c.term_id""",
            [term_id, closure[0] if closure else [term_id]],
        )
        .to_arrow_table()
        .to_pylist()
    )


def check_annotations(db, data: Path | None = None, manifest: dict | None = None) -> tuple[dict, dict]:
    """Add rule columns to annotations and create the go_rules collection."""
    rules = rule_definitions()
    taxon_report = load_taxon_constraints(db, data, manifest)
    tables = {row[0] for row in db.execute("SHOW TABLES").fetchall()}
    for rule in rules:
        missing = sorted(set((rule["check"] or {}).get("requires", [])) - tables)
        if missing:
            rule["skipped"] = (
                f"Not run in this build: needs {', '.join(missing)} (from a go_plus_json source)."
            )
    checked = [rule for rule in rules if rule["check"] and not rule.get("skipped")]
    db.execute("CREATE TABLE annotation_rule_violations(annotation_id VARCHAR, rule_id VARCHAR)")
    for rule in checked:
        db.execute(
            f"""INSERT INTO annotation_rule_violations
            SELECT DISTINCT annotation_id, ? FROM ({rule["check"]["sql"]})""",
            [rule["id"]],
        )
    modes = pa.table(
        {"rule_id": [r["id"] for r in checked], "fail_mode": [r["effective_fail_mode"] for r in checked]}
    )
    db.register("rule_fail_modes", modes)
    try:
        db.execute("""CREATE TABLE ruled_annotations AS SELECT a.*,
            coalesce(v.rule_violations, []::VARCHAR[]) AS rule_violations,
            v.annotation_id IS NOT NULL AS has_rule_violation,
            coalesce(v.rule_violation_groups, []::VARCHAR[]) AS rule_violation_groups
            FROM annotations a LEFT JOIN (
              SELECT r.annotation_id, list_sort(list(DISTINCT r.rule_id)) AS rule_violations,
                list_sort(list_distinct(list(r.rule_id) || list('fail_mode:' || m.fail_mode))) AS rule_violation_groups
              FROM annotation_rule_violations r JOIN rule_fail_modes m USING (rule_id)
              GROUP BY r.annotation_id
            ) v ON a.id = v.annotation_id""")
    finally:
        db.unregister("rule_fail_modes")
    db.execute("DROP TABLE annotations")
    db.execute("ALTER TABLE ruled_annotations RENAME TO annotations")
    stats = {
        rule_id: (violations, genes, species)
        for rule_id, violations, genes, species in db.execute("""SELECT r.rule_id, count(*),
            count(DISTINCT a.gene_id), list_sort(list(DISTINCT a.species))
            FROM annotation_rule_violations r JOIN annotations a ON a.id = r.annotation_id
            GROUP BY r.rule_id""").fetchall()
    }
    records = []
    for rule in rules:
        check = rule["check"] or {}
        violations, genes, species = stats.get(rule["id"], (0, 0, []))
        records.append(
            {
                "id": rule["id"],
                "label": rule["title"],
                "description": rule["description"],
                "rule_type": rule["type"],
                "fail_mode": rule["effective_fail_mode"],
                "upstream_fail_mode": rule["fail_mode"],
                "upstream_status": rule["status"],
                "check_sql": check.get("sql", "").strip(),
                "check_note": " ".join(filter(None, (check.get("note", ""), rule.get("skipped", "")))),
                "source_url": rule["url"],
                "upstream_commit": rule["commit"],
                "search_text": " ".join((rule["id"], rule["title"], rule["description"])),
                "is_checked": rule in checked,
                "violation_count": violations if rule in checked else None,
                "violating_gene_count": genes if rule in checked else None,
                "violating_species": species,
            }
        )
    load_table(db, "go_rules", pa.Table.from_pylist(records, schema=SCHEMA))
    nodes = {}
    for rule in checked:
        mode = rule["effective_fail_mode"]
        nodes[group_id(mode)] = {"label": GROUPS[mode], "parents": []}
        nodes[rule["id"]] = {"label": f"{rule['id']} · {rule['title']}", "parents": [group_id(mode)]}
    hierarchy = {
        "field": "rule_violation_groups",
        "label": "GO rule violations",
        "nodes": nodes,
        "description": "Rules checked by AmiGO over loaded annotations. Selecting a fail mode includes its rules.",
        "source": f"go-site metadata at {rules[0]['commit']}; checks in go_rules.yaml",
    }
    report = {
        "upstream_commit": rules[0]["commit"],
        "upstream_rules": len(rules),
        "checked_rules": [rule["id"] for rule in checked],
        "skipped_rules": {rule["id"]: rule["skipped"] for rule in rules if rule.get("skipped")},
        "taxon_constraints": taxon_report,
        "violations": {rule["id"]: stats.get(rule["id"], (0,))[0] for rule in checked},
    }
    return hierarchy, report


def go_rule_detail(path: Path, record: dict) -> dict:
    """Violation breakdowns and a sample of failing annotations for one rule."""
    with open_build(path) as db:

        def counts(field: str, limit: int = 25) -> list[dict]:
            return [
                {"value": value, "count": count}
                for value, count in db.execute(
                    f"""SELECT a.{field}, count(*) AS n FROM annotation_rule_violations r
                    JOIN annotations a ON a.id = r.annotation_id WHERE r.rule_id = ?
                    GROUP BY 1 ORDER BY n DESC, 1 LIMIT {limit}""",
                    [record["id"]],
                ).fetchall()
            ]

        sample = (
            db.execute(
                """SELECT a.id, a.gene_id, a.gene_symbol, a.species, a.negation, a.relation,
                a.ontology_class_id, a.term_label, a.evidence_code, a.with_or_from, a.assigned_by,
                a."references", a.annotation_date
                FROM annotation_rule_violations r JOIN annotations a ON a.id = r.annotation_id
                WHERE r.rule_id = ? ORDER BY a.species, a.gene_symbol, a.term_label, a.id LIMIT 25""",
                [record["id"]],
            )
            .to_arrow_table()
            .to_pylist()
        )
        return {
            "record": record,
            "breakdowns": {
                "species": counts("species"),
                "assigned_by": counts("assigned_by"),
                "evidence_code": counts("evidence_code"),
            },
            "sample": sample,
        }

"""Read models for PANTHER trees: gene relatives, family trees and ancestral nodes.

Orthologs are PANTHER's own calls. Paralogs and xenologs come from the event
at the last common ancestor in the same pruned tree. Annotation grids show
upstream annotations only; nothing here infers or applies annotations.
"""

from __future__ import annotations

from collections import defaultdict

from amigo3.db import has_table, open_build
from amigo3.gene import EXPERIMENTAL_CODES, evidence_group
from amigo3.panther import relation, relatives
from amigo3.parse import identifier_variants

ROOT_TERMS = frozenset({"GO:0003674", "GO:0008150", "GO:0005575"})
# Too general to compare across a family; GO's own exclusion lists start here.
GENERIC_TERMS = ROOT_TERMS | {"GO:0005515"}
GROUP_CODES = {"experimental": "E", "iba": "B", "curated": "C", "iea": "I", "other": "O"}
RELATION_ORDER = {"ortholog": 0, "paralog": 1, "xenolog": 2, "homolog": 3}
COMPARISON_COLUMNS = 10
COMPARISON_ROWS = 150
TREE_COLUMNS = 30
TREE_IBA_COLUMNS = 20
PANTHER_FAMILY_URL = "https://www.pantherdb.org/panther/family.do?clsAccession="

NODE_FIELDS = (
    "family_id",
    "ptn",
    "parent_ptn",
    "position",
    "depth",
    "is_leaf",
    "event",
    "taxon_range",
    "subfamily_id",
    "prop_subfamily_id",
    "subfamily_name",
    "branch_length",
    "organism",
    "species",
    "symbol",
    "definition",
    "uniprot_id",
    "gene_id",
    "mapping_status",
)


def has_panther(db) -> bool:
    return has_table(db, "panther_nodes")


def rows(db, sql: str, params=()) -> list[dict]:
    return db.execute(sql, list(params)).to_arrow_table().to_pylist()


def family_nodes(db, family: str) -> list[dict]:
    return rows(
        db,
        f"SELECT {', '.join(NODE_FIELDS)} FROM panther_nodes WHERE family_id = ? ORDER BY position",
        [family],
    )


def version(db) -> str:
    found = db.execute("SELECT string_agg(DISTINCT panther_version, ', ') FROM panther_families").fetchone()
    return found[0] or "" if found else ""


def family_record_ids(db, families: list[str]) -> set[str]:
    if not families:
        return set()
    return {
        r[0]
        for r in db.execute(
            "SELECT id FROM families WHERE id IN (SELECT unnest(?::VARCHAR[]))",
            [["PANTHER:" + f for f in families]],
        ).fetchall()
    }


def gene_annotations(db, gene_ids: list[str]) -> list[dict]:
    if not gene_ids:
        return []
    return rows(
        db,
        """SELECT gene_id, ontology_class_id, term_label, aspect, evidence_code, negation, with_or_from,
             coalesce(isa_partof_closure, [ontology_class_id]) AS closure
           FROM annotations WHERE gene_id IN (SELECT unnest(?::VARCHAR[]))""",
        [gene_ids],
    )


def term_closures(db, terms: list[str]) -> dict[str, set[str]]:
    if not terms:
        return {}
    return {
        identifier: set(closure or [identifier])
        for identifier, closure in db.execute(
            "SELECT id, coalesce(isa_partof_closure, [id]) FROM terms WHERE id IN (SELECT unnest(?::VARCHAR[]))",
            [terms],
        ).fetchall()
    }


def cells(annotations: list[dict], columns: list[str], closures: dict[str, set[str]]) -> dict:
    """Evidence per (gene, term), counting annotations to the term or a more specific one.

    NOT applies when the negated term is the column term or a broader term,
    since a negation also covers more specific terms.
    """
    by_gene = defaultdict(list)
    for annotation in annotations:
        # Sets once per annotation: large families compare thousands of rows per column.
        annotation["_closure"] = set(annotation["closure"] or [annotation["ontology_class_id"]])
        by_gene[annotation["gene_id"]].append(annotation)
    result: dict[str, dict[str, dict]] = defaultdict(dict)
    for gene, items in by_gene.items():
        for term in columns:
            column_closure = closures.get(term, {term})
            groups, codes, negated, direct = set(), set(), False, False
            for a in items:
                if a["negation"]:
                    if a["ontology_class_id"] in column_closure:
                        negated = True
                        codes.add("NOT " + a["evidence_code"])
                    continue
                if term in a["_closure"]:
                    groups.add(evidence_group(a["evidence_code"]))
                    codes.add(a["evidence_code"])
                    direct = direct or a["ontology_class_id"] == term
            if groups or negated:
                result[gene][term] = {
                    "groups": sorted(groups),
                    "codes": sorted(codes),
                    "not": negated,
                    "direct": direct,
                }
    return result


def cell_code(cell: dict) -> str:
    """A compact letter code: E experimental, B IBA, C other curated, I IEA, O other, N NOT.

    >>> cell_code({"groups": ["iba", "experimental"], "not": True})
    'EBN'
    """
    order = "EBCIO"
    letters = {GROUP_CODES[g] for g in cell["groups"]}
    return "".join(c for c in order if c in letters) + ("N" if cell["not"] else "")


def resolve_identifiers(db, identifiers: set[str]) -> dict[str, str]:
    """Explicit identifier links only (with/from seeds → loaded genes)."""
    variants = {v: i for i in identifiers for v in identifier_variants(i)}
    if not variants:
        return {}
    found = {}
    for identifier, gene_id in db.execute(
        "SELECT DISTINCT identifier, gene_id FROM identifier_links WHERE identifier IN (SELECT unnest(?::VARCHAR[]))",
        [sorted(variants)],
    ).fetchall():
        found.setdefault(variants[identifier], set()).add(gene_id)
    return {k: next(iter(v)) for k, v in found.items() if len(v) == 1}


def iba_nodes(db, gene_id: str) -> list[dict]:
    """Ancestral nodes cited by this gene's IBA annotations, resolved to families where loaded."""
    items = rows(
        db,
        """SELECT i.ptn, i.family_id, i.ontology_class_id, i.term_label, i.aspect, i.negation, i.role,
             i.placed_ptn, n.event, n.taxon_range, n.is_leaf, f.family_name
           FROM panther_iba i LEFT JOIN panther_nodes n ON n.ptn = i.ptn
           LEFT JOIN panther_families f ON f.family_id = i.family_id
           WHERE i.gene_id = ? ORDER BY i.ptn, i.negation, i.term_label""",
        [gene_id],
    )
    records = family_record_ids(db, sorted({i["family_id"] for i in items if i["family_id"]}))
    nodes: dict[str, dict] = {}
    for item in items:
        node = nodes.setdefault(
            item["ptn"],
            {
                "ptn": item["ptn"],
                "family_id": "PANTHER:" + item["family_id"] if item["family_id"] else "",
                "family_label": item["family_name"] or "",
                "in_tree": item["event"] is not None,
                "placed_ptn": item["placed_ptn"] or "",
                "family_record": bool(item["family_id"]) and "PANTHER:" + item["family_id"] in records,
                "event": item["event"] or "",
                "taxon_range": item["taxon_range"] or "",
                "is_leaf": bool(item["is_leaf"]),
                "terms": [],
            },
        )
        # The ancestor cited beside a loss is where the function was gained, not lost.
        term = {
            "id": item["ontology_class_id"],
            "label": item["term_label"],
            "aspect": item["aspect"],
            "negated": item["negation"] and item.get("role") != "context",
        }
        if term not in node["terms"]:
            node["terms"].append(term)
    return list(nodes.values())


def resolve_nodes(path, identifiers: list[str]) -> list[dict]:
    """PANTHER node IDs (PTN…) with their family and event when this build's trees contain them."""
    ptns = [i.removeprefix("PANTHER:") for i in identifiers]
    found: dict[str, dict] = {}
    with open_build(path) as db:
        if has_panther(db) and ptns:
            for row in rows(
                db,
                """SELECT n.ptn, n.family_id, f.family_name, n.event, n.taxon_range, n.is_leaf
                   FROM panther_nodes n JOIN panther_families f USING (family_id)
                   WHERE n.ptn IN (SELECT unnest(?::VARCHAR[]))""",
                [ptns],
            ):
                found.setdefault(row["ptn"], {**row, "pruned": False})
            missing = [p for p in ptns if p not in found]
            for row in (
                rows(
                    db,
                    """SELECT m.ptn, n.family_id, f.family_name, n.event, n.taxon_range, n.is_leaf, m.placed_ptn
                   FROM panther_node_map m JOIN panther_nodes n ON n.ptn = m.placed_ptn
                   JOIN panther_families f ON f.family_id = n.family_id
                   WHERE m.ptn IN (SELECT unnest(?::VARCHAR[]))""",
                    [missing],
                )
                if missing
                else []
            ):
                found.setdefault(row["ptn"], {**row, "pruned": True})
            records = family_record_ids(db, sorted({r["family_id"] for r in found.values()}))
        else:
            records = set()
    result = []
    for ptn in ptns:
        row = found.get(ptn)
        result.append(
            {
                "id": "PANTHER:" + ptn,
                "ptn": ptn,
                "in_tree": bool(row) and not row["pruned"],
                # Pruned from the loaded-species tree: the family is known; the event is not.
                "pruned": bool(row) and row["pruned"],
                "placed_ptn": (row or {}).get("placed_ptn") or (ptn if row else ""),
                "family_id": "PANTHER:" + row["family_id"] if row else "",
                "family_label": (row or {}).get("family_name") or "",
                "family_record": bool(row) and "PANTHER:" + row["family_id"] in records,
                "event": "" if not row or row["pruned"] else row.get("event") or "",
                "taxon_range": "" if not row or row["pruned"] else row.get("taxon_range") or "",
                "url": "/panther/" + ptn,
            }
        )
    return result


def unavailable(db, reason: str) -> dict:
    return {"available": False, "reason": reason, "version": version(db) if has_panther(db) else ""}


def gene_evolution(path, record: dict) -> dict:
    with open_build(path) as db:
        if not has_panther(db):
            return {"available": False, "reason": "This build has no PANTHER data.", "version": ""}
        gene_id = record["id"]
        configured = db.execute("SELECT count(*) FROM panther_genes").fetchone()[0] > 0
        assignments = rows(
            db,
            "SELECT * FROM panther_genes WHERE gene_id = ? ORDER BY family_id = '', accession",
            [gene_id],
        )
        leaves = rows(
            db,
            f"SELECT {', '.join(NODE_FIELDS)} FROM panther_nodes WHERE gene_id = ? AND is_leaf ORDER BY family_id",
            [gene_id],
        )
        nodes_cited = iba_nodes(db, gene_id)
        if not assignments and not leaves:
            covered = db.execute(
                "SELECT count(*) FROM panther_genes WHERE species = ?", [record.get("species")]
            ).fetchone()[0]
            if not configured:
                reason = "PANTHER data is not loaded in this build."
            elif not covered:
                reason = "This species is not a PANTHER reference genome."
            else:
                reason = "PANTHER places no protein of this gene in a family."
            return {**unavailable(db, reason), "iba_nodes": nodes_cited}
        assignment = next((a for a in assignments if a["family_id"]), assignments[0] if assignments else None)
        family = leaves[0]["family_id"] if leaves else (assignment or {}).get("family_id") or ""
        has_record = bool(family_record_ids(db, [family])) if family else False
        family_name = db.execute(
            "SELECT family_name FROM panther_families WHERE family_id = ?", [family]
        ).fetchone()
        summary = {
            "family_id": "PANTHER:" + family if family else "",
            "family_name": (family_name[0] if family_name else "")
            or (assignment or {}).get("family_name", ""),
            "family_record": has_record,
            "panther_url": PANTHER_FAMILY_URL + family if family else "",
            "subfamily_id": "PANTHER:"
            + (
                (leaves[0]["prop_subfamily_id"] if leaves else "")
                or (assignment or {}).get("subfamily_id", "")
            ),
            "subfamily_name": (leaves[0]["subfamily_name"] if leaves else "")
            or (assignment or {}).get("subfamily_name", ""),
            "ptn": leaves[0]["ptn"] if leaves else (assignment or {}).get("ptn", ""),
            "accession": (assignment or {}).get("accession", ""),
            "other_leaves": [leaf["ptn"] for leaf in leaves[1:]],
        }
        if summary["subfamily_id"] == "PANTHER:":
            summary["subfamily_id"] = ""
        result = {
            "available": True,
            "version": version(db),
            "family": summary,
            "has_tree": bool(leaves),
            "iba_nodes": nodes_cited,
            "relatives": [],
            "counts": {},
            "comparison": None,
        }
        if not leaves:
            result["tree_reason"] = "No tree for this family is loaded in this build."
            return result
        focus = leaves[0]
        nodes = family_nodes(db, family)
        by_ptn = {n["ptn"]: n for n in nodes}
        calls = {
            (b if a == focus["ptn"] else a): kind
            for a, b, kind in db.execute(
                "SELECT ptn_a, ptn_b, ortholog_type FROM panther_orthologs WHERE family_id = ? AND (ptn_a = ? OR ptn_b = ?)",
                [family, focus["ptn"], focus["ptn"]],
            ).fetchall()
        }
        local = {
            r["id"]: r
            for r in rows(
                db,
                "SELECT id, symbol, species FROM genes WHERE id IN (SELECT unnest(?::VARCHAR[]))",
                [[n["gene_id"] for n in nodes if n["gene_id"]]],
            )
        }
        # Species pairs PANTHER's reference-genome ortholog file covers; others use the tree.
        covered = {r[0] for r in db.execute("SELECT species FROM panther_ortholog_species").fetchall()}
        related = []
        for item in relatives(nodes, focus["ptn"]):
            node = by_ptn[item["ptn"]]
            call = calls.get(item["ptn"])
            both_covered = focus["species"] in covered and node["species"] in covered
            same_species = node["species"] == record.get("species")
            kind = relation(item["lca_event"], call, both_covered, same_species)
            gene = local.get(node["gene_id"]) if node["gene_id"] else None
            related.append(
                {
                    "ptn": node["ptn"],
                    "relation": kind,
                    "panther_call": call or "",
                    "ortholog_source": ("panther" if call else "tree") if kind == "ortholog" else "",
                    "lca_ptn": item["lca_ptn"],
                    "lca_event": item["lca_event"],
                    "lca_taxon_range": item["lca_taxon_range"],
                    "conflict": bool(call) and item["lca_event"] != "speciation",
                    "gene_id": node["gene_id"] or "",
                    "symbol": (gene or {}).get("symbol") or node["symbol"] or node["uniprot_id"],
                    "species": node["species"],
                    "organism": node["organism"],
                    "uniprot_id": node["uniprot_id"],
                    "subfamily_id": node["prop_subfamily_id"],
                    "same_species": same_species,
                    "mapping_status": node["mapping_status"] or "",
                }
            )
        related.sort(
            key=lambda r: (
                RELATION_ORDER[r["relation"]],
                {"LDO": 0, "O": 1}.get(r["panther_call"], 2),
                not r["same_species"],
                r["species"] or "~",
                r["symbol"].lower(),
            )
        )
        result["relatives"] = related
        result["counts"] = {
            kind: sum(r["relation"] == kind for r in related)
            for kind in ("ortholog", "paralog", "xenolog", "homolog")
        }
        result["counts"]["conflicts"] = sum(r["conflict"] for r in related)
        result["comparison"] = comparison(db, record, related)
        return result


def comparison(db, record: dict, related: list[dict]) -> dict:
    """Upstream annotations of a gene beside its loaded orthologs, LDOs first."""
    columns, seen = [record["id"]], {record["id"]}
    for item in related:
        if item["relation"] == "ortholog" and item["gene_id"] and item["gene_id"] not in seen:
            columns.append(item["gene_id"])
            seen.add(item["gene_id"])
        if len(columns) == COMPARISON_COLUMNS:
            break
    annotations = gene_annotations(db, columns)
    # IBA seeds: genes cited in with/from of the focus gene's IBA rows.
    seed_tokens = defaultdict(set)
    for a in annotations:
        if a["gene_id"] == record["id"] and a["evidence_code"] == "IBA" and a["with_or_from"]:
            for token in a["with_or_from"].replace("|", ",").split(","):
                token = token.strip()
                if token and not token.startswith("PANTHER:"):
                    seed_tokens[token].add(a["ontology_class_id"])
    seed_genes = resolve_identifiers(db, set(seed_tokens))
    seeds = defaultdict(set)
    for token, gene in seed_genes.items():
        seeds[gene].update(seed_tokens[token])
    focus_iba = {
        a["ontology_class_id"]
        for a in annotations
        if a["gene_id"] == record["id"] and a["evidence_code"] == "IBA" and not a["negation"]
    }
    candidates = {
        a["ontology_class_id"]
        for a in annotations
        if a["ontology_class_id"] not in GENERIC_TERMS
        and (
            a["evidence_code"] in EXPERIMENTAL_CODES
            or (a["gene_id"] == record["id"] and a["evidence_code"] == "IBA")
        )
    }
    labels = {a["ontology_class_id"]: (a["term_label"], a["aspect"]) for a in annotations}
    closures = term_closures(db, sorted(candidates))
    grid = cells(annotations, sorted(candidates), closures)
    terms = []
    for term in candidates:
        focus = grid.get(record["id"], {}).get(term)
        others = [grid.get(g, {}).get(term) for g in columns[1:]]
        experimental_elsewhere = sum(bool(c and "experimental" in c["groups"]) for c in others)
        focus_iba_only = bool(focus and focus["groups"] == ["iba"])
        label, aspect = labels[term]
        terms.append(
            {
                "id": term,
                "label": label,
                "aspect": aspect,
                "iba_supported_elsewhere": focus_iba_only and experimental_elsewhere > 0,
                "experimental_genes": sum(
                    bool(c and "experimental" in c["groups"]) for c in [focus, *others]
                ),
                "focus_iba": term in focus_iba,
                "cells": {
                    gene: {**cell, "seed": term in seeds.get(gene, set())}
                    for gene in columns
                    if (cell := grid.get(gene, {}).get(term))
                },
            }
        )
    terms.sort(
        key=lambda t: (not t["iba_supported_elsewhere"], -t["experimental_genes"], t["aspect"], t["label"])
    )
    genes = {
        r["id"]: r
        for r in rows(
            db, "SELECT id, symbol, species FROM genes WHERE id IN (SELECT unnest(?::VARCHAR[]))", [columns]
        )
    }
    calls = {r["gene_id"]: r["panther_call"] for r in related if r["gene_id"]}
    sources = {r["gene_id"]: r["ortholog_source"] for r in related if r["gene_id"]}
    return {
        "genes": [
            {
                "id": gene,
                "symbol": genes.get(gene, {}).get("symbol", gene),
                "species": genes.get(gene, {}).get("species", ""),
                "panther_call": calls.get(gene, "") if gene != record["id"] else "",
                "ortholog_source": sources.get(gene, "") if gene != record["id"] else "",
                "focus": gene == record["id"],
                "iba_seed": bool(seeds.get(gene)),
            }
            for gene in columns
        ],
        "terms": terms[:COMPARISON_ROWS],
        "term_total": len(terms),
        "policy": "Rows are terms with experimental evidence for any column gene, or IBA for this gene. A cell counts annotations to the term or a more specific one; NOT counts negations of the term or a broader one.",
    }


def family_tree(path, family: str) -> dict | None:
    family = family.removeprefix("PANTHER:").split(":")[0]
    with open_build(path) as db:
        if not has_panther(db):
            return None
        info = rows(db, "SELECT * FROM panther_families WHERE family_id = ?", [family])
        if not info:
            return None
        nodes = family_nodes(db, family)
        gene_ids = sorted({n["gene_id"] for n in nodes if n["gene_id"]})
        symbols = {
            r["id"]: r["symbol"]
            for r in rows(
                db, "SELECT id, symbol FROM genes WHERE id IN (SELECT unnest(?::VARCHAR[]))", [gene_ids]
            )
        }
        iba = rows(
            db,
            """SELECT placed_ptn AS ptn, ontology_class_id, any_value(term_label) AS label, any_value(aspect) AS aspect,
                 role, count(DISTINCT gene_id) AS genes
               FROM panther_iba WHERE family_id = ? AND role <> 'context' AND placed_ptn IS NOT NULL GROUP BY ALL
               ORDER BY ptn, ontology_class_id""",
            [family],
        )
        modelled: dict[str, dict] = {}
        for row in iba:
            column = modelled.setdefault(
                row["ontology_class_id"],
                {
                    "id": row["ontology_class_id"],
                    "label": row["label"],
                    "aspect": row["aspect"],
                    "kind": "iba",
                    "gain_nodes": [],
                    "loss_nodes": [],
                    "genes": 0,
                },
            )
            target = column["loss_nodes" if row["role"] == "loss" else "gain_nodes"]
            if row["ptn"] not in target:
                target.append(row["ptn"])
            column["genes"] += row["genes"]
        annotations = gene_annotations(db, gene_ids)
        experimental = defaultdict(set)
        labels = {}
        for a in annotations:
            labels[a["ontology_class_id"]] = (a["term_label"], a["aspect"])
            if (
                a["evidence_code"] in EXPERIMENTAL_CODES
                and not a["negation"]
                and a["ontology_class_id"] not in GENERIC_TERMS
            ):
                experimental[a["ontology_class_id"]].add(a["gene_id"])
        columns = sorted(
            modelled.values(),
            key=lambda c: (-len(c["gain_nodes"]) - len(c["loss_nodes"]), -c["genes"], c["label"]),
        )[:TREE_IBA_COLUMNS]
        chosen = {c["id"] for c in columns}
        for term, genes in sorted(experimental.items(), key=lambda item: (-len(item[1]), labels[item[0]][0])):
            if len(columns) >= TREE_COLUMNS:
                break
            if term not in chosen:
                label, aspect = labels[term]
                columns.append(
                    {
                        "id": term,
                        "label": label,
                        "aspect": aspect,
                        "kind": "experimental",
                        "gain_nodes": [],
                        "loss_nodes": [],
                        "genes": len(genes),
                    }
                )
                chosen.add(term)
        closures = term_closures(db, sorted(chosen))
        grid = cells(annotations, sorted(chosen), closures)
        has_record = bool(family_record_ids(db, [family]))
        row = info[0]
        return {
            "family": {
                "id": "PANTHER:" + family,
                "name": row["family_name"],
                "version": row["panther_version"],
                "leaf_count": row["leaf_count"],
                "mapped_leaf_count": row["mapped_leaf_count"],
                "family_record": has_record,
                "panther_url": PANTHER_FAMILY_URL + family,
            },
            "nodes": [
                {
                    "id": n["ptn"],
                    "parent": n["parent_ptn"],
                    "event": n["event"],
                    "taxon_range": n["taxon_range"],
                    "length": n["branch_length"],
                    "leaf": n["is_leaf"],
                    "gene_id": n["gene_id"] or "",
                    "symbol": symbols.get(n["gene_id"]) or n["symbol"] or n["uniprot_id"]
                    if n["is_leaf"]
                    else "",
                    "species": n["species"],
                    "organism": n["organism"],
                    "uniprot_id": n["uniprot_id"],
                    "definition": n["definition"],
                    "subfamily_id": n["prop_subfamily_id"],
                    "subfamily_name": n["subfamily_name"],
                    "subfamily_root": n["subfamily_id"],
                }
                for n in nodes
            ],
            "columns": columns,
            "cells": {
                gene: {term: cell_code(cell) for term, cell in terms.items()} for gene, terms in grid.items()
            },
            "policy": "PANTHER tree pruned to loaded species. Columns are GO terms modelled at ancestral nodes by IBA (gain or loss), then terms with experimental evidence among loaded genes. A cell counts annotations to the term or a more specific one; NOT counts negations of the term or a broader one.",
        }


def panther_node(path, ptn: str) -> dict | None:
    ptn = ptn.removeprefix("PANTHER:")
    with open_build(path) as db:
        if not has_panther(db):
            return None
        query = """SELECT n.ptn, n.family_id, f.family_name, n.event, n.taxon_range, n.is_leaf, n.gene_id, n.symbol
               FROM panther_nodes n JOIN panther_families f USING (family_id) WHERE n.ptn = ? LIMIT 1"""
        found = rows(db, query, [ptn])
        pruned = False
        if not found:
            # A node pruned from the loaded-species tree resolves to where it collapsed.
            placed = db.execute(
                "SELECT placed_ptn FROM panther_node_map WHERE ptn = ? LIMIT 1", [ptn]
            ).fetchone()
            found = rows(db, query, [placed[0]]) if placed else []
            pruned = bool(found)
        if not found:
            return None
        node = found[0]
        return {
            **node,
            "cited_ptn": ptn,
            "pruned": pruned,
            "family_id": "PANTHER:" + node["family_id"],
            "family_record": bool(family_record_ids(db, [node["family_id"]])),
            "panther_url": PANTHER_FAMILY_URL + node["family_id"],
        }


def panther_family_url(path, family: str) -> str | None:
    """Local family page when this build has a record; otherwise None."""
    family = family.removeprefix("PANTHER:").split(":")[0]
    with open_build(path) as db:
        return "/families/PANTHER:" + family if family_record_ids(db, [family]) else None

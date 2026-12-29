"""Proposed GO taxon constraints and obligate-component signatures from the repository.

Both files are curator proposals, not GO taxon constraints. They are shown on term
pages and compared with loaded annotations; they never remove or rewrite one.

* ``proposed_taxon_constraints.yaml`` (Taxon Pathway Variance): a ``never_in_taxon``
  or ``only_in_taxon`` constraint on a GO term, with evidence, the annotations it
  would block, and the annotations it would block wrongly.
* ``signatures.yaml`` (Pathway Satisfiability): a GO process and the obligate
  component its definition entails, with PANTHER and InterPro families as the
  oracles for whether a genome encodes that component.

A proposal applies to its term and the term's is_a/part_of descendants, as GO
taxon constraints do, so a term page also shows proposals made on its ancestors.
"""

from __future__ import annotations

import json

import yaml

from amigo3.db import has_table
from amigo3.go_rules import term_taxon_constraints
from amigo3.loading import read_verified

CONSTRAINTS = "projects/TAXON_PATHWAY_VARIANCE/proposed_taxon_constraints.yaml"
SIGNATURES = "projects/PATHWAY_SATISFIABILITY/taxon_absent_component/signatures.yaml"
SAMPLE = 25
UNION_PREFIX = "NCBITaxon:Union_"


def input_paths(root):
    return [root / path for path in (CONSTRAINTS, SIGNATURES) if (root / path).is_file()] if root else []


def taxon_curie(value) -> str:
    """Signature files give bare NCBI taxon numbers.

    >>> taxon_curie(44689), taxon_curie("NCBITaxon:9606")
    ('NCBITaxon:44689', 'NCBITaxon:9606')
    """
    return str(value) if ":" in str(value) else f"NCBITaxon:{value}"


def records(path: str, document: dict):
    """(id, kind, GO term, payload) for each proposal in one source file."""
    if path == CONSTRAINTS:
        for proposal in document["proposals"]:
            yield proposal["id"], "constraint", proposal["go_term"]["id"], proposal
    else:
        # Target and control genomes are stated once for the file; each case carries them.
        taxa = {key: taxon_curie(document[key]) for key in ("target_taxon", "control_taxon")}
        for case in document["cases"]:
            yield case["id"], "signature", case["go_term"], {**taxa, **case}


def load_taxon_proposals(db, root, expected: dict[str, str]) -> dict:
    db.execute("""CREATE TABLE taxon_proposals(id VARCHAR, kind VARCHAR, go_term_id VARCHAR,
                  source_path VARCHAR, source_sha256 VARCHAR, document_json VARCHAR)""")
    db.execute("CREATE TABLE taxon_proposal_sources(path VARCHAR, sha256 VARCHAR, raw_text VARCHAR)")
    rows = []
    for path in input_paths(root):
        relative, raw, checksum = read_verified(path, root, expected, "Taxon proposal source")
        db.execute("INSERT INTO taxon_proposal_sources VALUES (?, ?, ?)", [relative, checksum, raw.decode()])
        for identifier, kind, term, payload in records(relative, yaml.load(raw, Loader=yaml.CSafeLoader)):
            rows.append((identifier, kind, term, relative, checksum, json.dumps(payload, default=str)))
    if len({(row[0], row[1]) for row in rows}) != len(rows):
        raise ValueError("Duplicate taxon proposal identifiers")
    if rows:
        db.executemany("INSERT INTO taxon_proposals VALUES (?, ?, ?, ?, ?, ?)", rows)
    missing = sorted(
        r[0]
        for r in db.execute(
            "SELECT DISTINCT go_term_id FROM taxon_proposals WHERE go_term_id NOT IN (SELECT id FROM terms)"
        ).fetchall()
    )
    return {
        "sources": len(input_paths(root)),
        "constraints": sum(row[1] == "constraint" for row in rows),
        "signatures": sum(row[1] == "signature" for row in rows),
        "terms_not_in_ontology": missing,
    }


def compare_constraint(
    proposed: str, taxon: str, existing: str, existing_taxon: str, ancestors: dict
) -> str | None:
    """How adding a proposed constraint changes an existing one on the same term.

    Constraint types are ``only_in`` or ``never_in``; ``ancestors`` maps a taxon to
    itself and its NCBITaxon ancestors, for both taxa and every taxon below either.
    The result compares the taxa allowed by both constraints together with those the
    existing one allows: ``duplicate``, ``implied`` (no change), ``tightens`` (fewer
    taxa) or ``conflicts`` (none left).

    Two NCBI taxa are nested or disjoint, but GO's union taxa ("Fungi or Bacteria") can
    also overlap another taxon in part, which shows as a taxon below both. None when
    either taxon is outside the loaded taxonomy, or is a union loaded without its
    members, whose overlaps cannot be seen.

    >>> tree = {"Metazoa": {"Metazoa", "Eukaryota"}, "Eukaryota": {"Eukaryota"},
    ...         "Fungi": {"Fungi", "Eukaryota"}}
    >>> compare_constraint("only_in", "Metazoa", "only_in", "Eukaryota", tree)
    'tightens'
    >>> compare_constraint("only_in", "Eukaryota", "only_in", "Metazoa", tree)
    'implied'
    >>> compare_constraint("never_in", "Metazoa", "never_in", "Metazoa", tree)
    'duplicate'
    >>> compare_constraint("never_in", "Fungi", "only_in", "Metazoa", tree)
    'implied'
    >>> compare_constraint("only_in", "Fungi", "never_in", "Eukaryota", tree)
    'conflicts'
    >>> compare_constraint("never_in", "Fungi", "never_in", "Metazoa", tree)
    'tightens'
    >>> compare_constraint("only_in", "Bacteria", "only_in", "Metazoa", tree) is None
    True
    >>> tree["Fungi"].add("Fungi or Bacteria")
    >>> tree["Fungi or Bacteria"] = {"Fungi or Bacteria"}
    >>> compare_constraint("never_in", "Eukaryota", "only_in", "Fungi or Bacteria", tree)
    'tightens'
    """
    if taxon not in ancestors or existing_taxon not in ancestors:
        return None
    if (proposed, taxon) == (existing, existing_taxon):
        return "duplicate"
    for union in (taxon, existing_taxon):
        if union.startswith(UNION_PREFIX) and sum(union in above for above in ancestors.values()) == 1:
            return None
    inside = existing_taxon in ancestors[taxon]  # proposed taxon within the existing one
    contains = taxon in ancestors[existing_taxon]  # existing taxon within the proposed one
    apart = not any(taxon in above and existing_taxon in above for above in ancestors.values())
    if proposed == "only_in" and existing == "only_in":
        return "implied" if contains else "conflicts" if apart else "tightens"
    if proposed == "never_in" and existing == "never_in":
        return "implied" if inside else "tightens"
    if proposed == "never_in":  # existing only_in
        return "conflicts" if contains else "implied" if apart else "tightens"
    return "conflicts" if inside else "tightens"  # proposed only_in, existing never_in


def go_constraints(db, proposal: dict) -> list[dict] | None:
    """GO's own constraints on the proposal's term and its ancestors, each compared with the proposal."""
    found = term_taxon_constraints(db, proposal["go_term"]["id"])
    if found is None:
        return None
    proposed, taxon = proposal["constraint"].removesuffix("_taxon"), proposal["taxon"]["id"]
    # Every taxon at or below the compared ones: a taxon below two of them shows that they overlap.
    ancestors = {}
    for child, ancestor in db.execute(
        "SELECT taxon_id, ancestor_id FROM taxon_ancestors WHERE ancestor_id IN (SELECT unnest(?))",
        [[taxon, *(c["taxon_id"] for c in found)]],
    ).fetchall():
        ancestors.setdefault(child, set()).add(ancestor)
    return [
        {**c, "relation": compare_constraint(proposed, taxon, c["constraint_type"], c["taxon_id"], ancestors)}
        for c in found
    ]


def blocked_annotations(db, proposal: dict) -> list[dict]:
    """Each listed block, with the loaded annotation rows it names.

    A block names proteins, an evidence code ("IEA (TreeGrafter)" is IEA) and, when
    it is not the proposal's own term, the term annotated. Blocks that only describe
    a group of annotations in prose have no proteins and match nothing.
    """
    result = []
    for block in proposal.get("blocks") or []:
        proteins = [block["protein"]] if block.get("protein") else block.get("proteins") or []
        # Without a stated evidence code a block names no particular annotation rows.
        evidence = str(block.get("evidence") or "").split()
        rows = []
        if proteins and evidence:
            rows = (
                db.execute(
                    """SELECT id, gene_id, gene_symbol, species, ontology_class_id, evidence_code
                    FROM annotations WHERE (db_object_id IN (SELECT unnest(?)) OR canonical_subject_id IN (SELECT unnest(?)))
                      AND ontology_class_id = ? AND evidence_code = ? AND NOT negation
                    ORDER BY gene_symbol, id""",
                    [
                        proteins,
                        proteins,
                        block.get("term") or proposal["go_term"]["id"],
                        evidence[0],
                    ],
                )
                .to_arrow_table()
                .to_pylist()
            )
        result.append({**block, "loaded_annotations": rows})
    return result


def lineage_taxa(db, taxon: str) -> list[str]:
    """The taxa to look for in a lineage: the taxon, or the members of one of GO's union taxa.

    Unions ("Fungi or Dictyostelium") are not in UniProt's lineages. Empty when a union's
    members are not loaded.
    """
    if not taxon.startswith(UNION_PREFIX):
        return [taxon]
    if not has_table(db, "taxon_ancestors"):
        return []
    rows = db.execute(
        "SELECT taxon_id FROM taxon_ancestors WHERE ancestor_id = ? AND taxon_id <> ?", [taxon, taxon]
    ).fetchall()
    return [r[0] for r in rows]


def conflicting_annotations(db, proposal: dict, term_id: str) -> dict:
    """Loaded positive annotations to ``term_id`` or its descendants that the proposal forbids.

    Lineage comes from the build's UniProt taxonomy of loaded species, so rows from
    taxa outside it are never flagged. The counts are None for a union taxon whose
    members are not loaded.
    """
    taxa = lineage_taxa(db, proposal["taxon"]["id"])
    if not taxa:
        return {"total": None, "gene_count": None, "species": [], "sample": []}
    inside = "list_has_any(list_append(t.lineage, a.taxon_id), ?::VARCHAR[])"
    where = f"""FROM annotations a JOIN taxa t ON a.taxon_id = t.taxon_id
        WHERE list_contains(a.isa_partof_closure, ?) AND NOT a.negation
          AND {"NOT " if proposal["constraint"] == "only_in_taxon" else ""}{inside}"""
    parameters = [term_id, taxa]
    count, genes = db.execute(f"SELECT count(*), count(DISTINCT a.gene_id) {where}", parameters).fetchone()
    species = [
        {"value": value, "count": n}
        for value, n in db.execute(
            f"SELECT a.species, count(*) AS n {where} GROUP BY 1 ORDER BY n DESC, 1", parameters
        ).fetchall()
    ]
    sample = (
        db.execute(
            f"""SELECT a.id, a.gene_id, a.gene_symbol, a.species, a.ontology_class_id, a.term_label,
              a.evidence_code, a.assigned_by {where}
            ORDER BY a.species, a.gene_symbol, a.ontology_class_id, a.id LIMIT {SAMPLE}""",
            parameters,
        )
        .to_arrow_table()
        .to_pylist()
    )
    return {"total": count, "gene_count": genes, "species": species, "sample": sample}


def term_taxon_proposals(db, record: dict) -> dict:
    """Constraint proposals and component signatures on this term or its is_a/part_of ancestors."""
    # Snapshots built before proposals were loaded have no such table.
    if "taxon_proposals" not in {r[0] for r in db.execute("SHOW TABLES").fetchall()}:
        return {"constraints": [], "signatures": []}
    closure = record.get("isa_partof_closure") or [record["id"]]
    found = db.execute(
        """SELECT p.id, p.kind, p.go_term_id, coalesce(t.label, p.go_term_id) AS go_term_label,
          p.source_path, p.source_sha256, p.document_json
        FROM taxon_proposals p LEFT JOIN terms t ON t.id = p.go_term_id
        WHERE list_contains(?, p.go_term_id)
        ORDER BY p.go_term_id <> ?, p.id""",
        [closure, record["id"]],
    ).fetchall()
    labels = dict(db.execute("SELECT taxon_id, label FROM taxa").fetchall())
    families = {r[0] for r in db.execute("SELECT id FROM families").fetchall()}
    result = {"constraints": [], "signatures": []}
    for identifier, kind, term, term_label, path, checksum, document in found:
        proposal = json.loads(document)
        item = {
            "id": identifier,
            "go_term_id": term,
            "go_term_label": term_label,
            "inherited": term != record["id"],
            "source_path": path,
            "source_sha256": checksum,
            "proposal": proposal,
        }
        if kind == "constraint":
            item["blocks"] = blocked_annotations(db, proposal)
            item["conflicts"] = conflicting_annotations(db, proposal, record["id"])
            item["go_constraints"] = go_constraints(db, proposal)
            result["constraints"].append(item)
        else:
            item["taxon_labels"] = {
                taxon: labels[taxon]
                for taxon in (proposal["target_taxon"], proposal["control_taxon"])
                if taxon in labels
            }
            item["loaded_families"] = sorted(
                {f"PANTHER:{family}" for family in proposal.get("panther") or []} & families
            )
            result["signatures"].append(item)
    return result

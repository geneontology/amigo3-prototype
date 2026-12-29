"""Chemical pages over shared identities and exact, source-recorded references."""

from __future__ import annotations

from amigo3.db import has_table, open_build
from amigo3.structures import structure_details


def chemical_detail(path, record):
    with open_build(path) as db:
        total, associated = db.execute(
            """SELECT count(*), count(*) FILTER (WHERE has_go_term) FROM reactions
            WHERE list_contains(chemical_ids, ?)""",
            [record["id"]],
        ).fetchone()
        reactions = (
            db.execute(
                """SELECT r.id, r.label, r.go_term_ids, list_contains(r.left_chemical_ids, ?) AS on_left,
            list_contains(r.right_chemical_ids, ?) AS on_right
            FROM reactions r WHERE list_contains(r.chemical_ids, ?)
            ORDER BY NOT r.has_go_term, r.id LIMIT 12""",
                [record["id"]] * 3,
            )
            .to_arrow_table()
            .to_pylist()
        )
        terms = {t for r in reactions for t in r["go_term_ids"]}
        labels = dict(
            db.execute("SELECT id, label FROM terms WHERE list_contains(?, id)", [sorted(terms)]).fetchall()
        )
        for reaction in reactions:
            reaction["go_terms"] = [{"id": t, "label": labels.get(t, t)} for t in reaction.pop("go_term_ids")]
        structure = structure_details(db, [record["id"]]).get(record["id"])
        related = {}
        available = True
        for collection in ("gocams", "modules"):
            fields = {
                row[0]
                for row in db.execute(
                    """SELECT column_name FROM information_schema.columns
                WHERE table_name=?""",
                    [collection],
                ).fetchall()
            }
            if "chemical_ids" not in fields:
                available = False
                continue
            count = db.execute(
                f"SELECT count(*) FROM {collection} WHERE list_contains(chemical_ids, ?)", [record["id"]]
            ).fetchone()[0]
            items = (
                db.execute(
                    f"""SELECT id, label, kind FROM {collection}
                WHERE list_contains(chemical_ids, ?) ORDER BY label, id LIMIT 12""",
                    [record["id"]],
                )
                .to_arrow_table()
                .to_pylist()
            )
            related[collection] = {
                "total": count,
                "items": items,
                "field": "chemical_ids",
                "value": record["id"],
            }
        chebi = chebi_context(db, record["id"])
        patterns = pattern_counts(db, record["id"], "chemical_form_ids", "chemical_closure")
    return {
        "record": record,
        "structure": structure,
        "chebi": chebi,
        "patterns": patterns,
        "reactions": {"total": total, "go_associated_count": associated, "items": reactions},
        "related": related,
        "knowledge_links_available": available,
    }


def pattern_counts(db, identifier, exact_field, closure_field):
    """How many GO term patterns name this entity, exactly or through a subtype."""
    if not has_table(db, "term_patterns"):
        return None
    result = {}
    for key, field in (("exact", exact_field), ("subtypes", closure_field)):
        total = db.execute(
            f"SELECT count(*) FROM term_patterns WHERE list_contains({field}, ?)", [identifier]
        ).fetchone()[0]
        result[key] = {"total": total, "field": field, "value": identifier}
    return result


def chebi_context(db, identifier):
    """The ChEBI hierarchy around a chemical, from the classes GO-plus imports."""
    if not has_table(db, "chebi_classes"):
        return None
    row = db.execute(
        "SELECT definition, parent_ids, form_ids FROM chebi_classes WHERE id=?", [identifier]
    ).fetchone()
    if row is None:
        return None
    definition, parent_ids, form_ids = row

    def named(where, params):
        return (
            db.execute(f"SELECT id, label FROM chebi_classes WHERE {where} ORDER BY label, id", params)
            .to_arrow_table()
            .to_pylist()
        )

    return {
        "definition": definition,
        "parents": named("list_contains(?, id)", [parent_ids]),
        "children": named("list_contains(parent_ids, ?)", [identifier]),
        "forms": named("list_contains(?, id)", [form_ids]),
    }


def chebi_record(path, identifier):
    """A chemical record for a ChEBI class known only from GO-plus, or None."""
    with open_build(path) as db:
        if not has_table(db, "chebi_classes"):
            return None
        row = db.execute("SELECT id, label FROM chebi_classes WHERE id=?", [identifier]).fetchone()
        source = db.execute(
            "SELECT source_id, source_sha256 FROM term_patterns WHERE source_kind='logical_definition' LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "label": row[1],
        "formula": "",
        "charge": "",
        "underlying_chebi_id": "",
        "polymerization_index": "",
        "reactive_part_ids": [],
        "source_uri": "http://purl.obolibrary.org/obo/" + row[0].replace(":", "_"),
        "source_id": source[0] if source else "go_plus",
        "source_sha256": source[1] if source else "",
        "has_structure": False,
    }

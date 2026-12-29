"""How many annotations each GO term has, itself and through its is_a/part_of descendants."""

from __future__ import annotations

from amigo3.db import has_table

TAXON_RULE = "GORULE:0000013"

# ``$`` stands for the term an annotation is counted under.
COUNTS = f"""count(*) AS annotation_count,
    count(*) FILTER (WHERE ontology_class_id = $) AS direct_annotation_count,
    count(DISTINCT gene_id) AS gene_count,
    count(*) FILTER (WHERE negation) AS negated_annotation_count,
    count(*) FILTER (WHERE list_contains(rule_violations, '{TAXON_RULE}')) AS taxon_violation_count"""


def index_term_counts(db) -> None:
    """Count every term's annotations once, at build time; a page would have to scan them all."""
    db.execute(f"""CREATE TABLE term_annotation_counts AS SELECT term, {COUNTS.replace("$", "term")}
        FROM annotations, unnest(list_distinct(isa_partof_closure)) AS u(term) GROUP BY term ORDER BY term""")


def term_annotation_counts(db, term: str) -> dict[str, int]:
    if has_table(db, "term_annotation_counts"):
        cursor = db.execute("SELECT * EXCLUDE (term) FROM term_annotation_counts WHERE term = ?", [term])
    else:  # A build from before the table.
        cursor = db.execute(
            f"SELECT {COUNTS.replace('$', '?')} FROM annotations WHERE list_contains(isa_partof_closure, ?)",
            [term, term],
        )
    names = [column[0] for column in cursor.description]
    return dict(zip(names, cursor.fetchone() or (0,) * len(names), strict=True))

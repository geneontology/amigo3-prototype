"""Structured digests for research agents: enrichment themes and gene review summaries.

They answer the standard questions directly, so an agent needs a few calls, not dozens
of SQL queries over JSON documents. Both are deterministic summaries of build data.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from amigo3.db import open_build
from amigo3.errors import RequestError

# A term joins the theme whose leading term's study genes it overlaps most, if at least this much (Jaccard).
THEME_OVERLAP = 0.3
# A driver gene sits in at least this share of its theme's terms.
DRIVER_SHARE = 0.5
MAX_THEMES = 15
MAX_OTHER_THEMES = 40
MAX_TERMS_PER_THEME = 8
MAX_DRIVERS = 20
# A set this large (or holding this share of the background) says little on its own.
GENERAL_SIZE, GENERAL_SHARE = 500, 0.02


def passes(term: dict, threshold: float) -> bool:
    """A term passes on its posterior (MGSA), else on its FDR."""
    if term.get("posterior") is not None:
        return term["posterior"] >= 1 - threshold
    return term.get("fdr") is not None and term["fdr"] <= threshold


def best_first(term: dict) -> tuple:
    """Sort key on the score a term passes on: its posterior (MGSA), else its p-value."""
    posterior = term.get("posterior")
    return (0 if posterior is None else -posterior, term.get("p_value", 1), term["id"])


def scores(term: dict) -> dict:
    """A term's reported statistics, rounded; ``posterior`` only for MGSA."""
    return {
        **({"posterior": round(term["posterior"], 4)} if term.get("posterior") is not None else {}),
        "p_value": float(f"{term['p_value']:.3g}"),
        "fdr": float(f"{term['fdr']:.3g}") if term.get("fdr") is not None else None,
    }


def gene_names(genes: list[dict]) -> dict[str, str]:
    """Display names by gene ID: the symbol, with the ID where several genes share it.

    >>> gene_names([{"id": "G:1", "symbol": "A"}, {"id": "G:2", "symbol": "B"}, {"id": "G:3", "symbol": "B"}])
    {'G:1': 'A', 'G:2': 'B (G:2)', 'G:3': 'B (G:3)'}
    """
    symbols = {g["id"]: g.get("symbol") or g["id"] for g in genes}
    shared = Counter(symbols.values())
    return {g: symbol if shared[symbol] == 1 else f"{symbol} ({g})" for g, symbol in symbols.items()}


def jaccard(a: set, b: set) -> float:
    """
    >>> jaccard({1, 2, 3}, {2, 3, 4})
    0.5
    """
    return len(a & b) / len(a | b) if a | b else 0.0


def themes(result: dict, threshold: float = 0.05, lookup: list[str] = ()) -> dict:
    """Group passing terms into themes of redundant terms; name drivers and unexplained genes.

    Terms are taken best first; each joins the theme whose leading term's study genes it
    overlaps most (Jaccard, at least ``THEME_OVERLAP``), else leads a new theme. A theme's
    drivers are the genes in at least half of its terms. Unexplained genes are analysed
    study genes in no passing term. ``result`` should hold every tested term with study
    genes, since a requested term's rank or absence is read from it.

    >>> g = lambda *s: [{"id": x, "symbol": x} for x in s]
    >>> result = {"build_id": "b", "counts": {"study": 6, "population": 1000},
    ...   "study": {"matched": g("A", "B", "C", "D", "E", "F"), "outside_background": ["F"]},
    ...   "terms": [
    ...     {"id": "T1", "label": "mitosis", "fdr": 0.001, "p_value": 1e-5, "study_count": 3, "term_size": 9, "genes": g("A", "B", "C")},
    ...     {"id": "T2", "label": "mitotic division", "fdr": 0.002, "p_value": 1e-4, "study_count": 2, "term_size": 6, "genes": g("A", "B")},
    ...     {"id": "T3", "label": "cell process", "fdr": 0.01, "p_value": 1e-3, "study_count": 1, "term_size": 600, "genes": g("D")},
    ...     {"id": "T4", "label": "unrelated", "fdr": 0.9, "p_value": 0.5, "study_count": 1, "term_size": 3, "genes": g("E")}]}
    >>> out = themes(result)
    >>> [(t["label"], [x["id"] for x in t["terms"]], t["driver_genes"]) for t in out["themes"]]
    [('mitosis', ['T1', 'T2'], ['A', 'B', 'C']), ('cell process', ['T3'], ['D'])]
    >>> out["unexplained_study_genes"], out["not_analysed"], out["flags"]
    (['E'], ['F'], {'very_general': ['T3'], 'few_genes': ['T2', 'T3']})
    >>> [(t["id"], t.get("rank"), t.get("theme"), t.get("passes")) for t in themes(result, lookup=["T2", "T4", "T9"])["requested_terms"]]
    [('T2', 2, 'mitosis', True), ('T4', 4, None, False), ('T9', None, None, None)]

    MGSA terms are ordered by posterior, and a term merged into another with the same
    genes is reported with that term's statistics.

    >>> for t, posterior in zip(result["terms"], (0.96, 0.99, 0.2, 0.1)):
    ...     t.update(posterior=posterior, equivalents=[])
    >>> result["terms"][1]["equivalents"] = [{"id": "T8", "label": "cell division"}]
    >>> out = themes(result, lookup=["T1", "T8"])
    >>> [(t["leading_term"], [(x["id"], x["posterior"]) for x in t["terms"]]) for t in out["themes"]]
    [('T2', [('T2', 0.99), ('T1', 0.96)])]
    >>> [(t["id"], t["rank"], t.get("same_genes_as")) for t in out["requested_terms"]]
    [('T1', 2, None), ('T8', 1, {'id': 'T2', 'label': 'mitotic division'})]
    """
    population = result["counts"]["population"]
    passing = [t for t in result["terms"] if passes(t, threshold)]
    passing.sort(key=best_first)
    groups: list[list[dict]] = []
    leaders: list[set] = []
    for term in passing:
        genes = {g["id"] for g in term["genes"]}
        score, best = max(((jaccard(genes, lead), i) for i, lead in enumerate(leaders)), default=(0, -1))
        if score >= THEME_OVERLAP:
            groups[best].append(term)
        else:
            groups.append([term])
            leaders.append(genes)
    name = gene_names(result["study"]["matched"])
    general = [t["id"] for t in passing if t["term_size"] >= min(GENERAL_SIZE, GENERAL_SHARE * population)]
    few = [t["id"] for t in passing if t["study_count"] <= 2]
    out_themes = []
    for group in groups[:MAX_THEMES]:
        counts = Counter(g["id"] for t in group for g in t["genes"])
        drivers = [g for g, n in counts.most_common() if n >= DRIVER_SHARE * len(group)]
        out_themes.append(
            {
                "label": group[0]["label"],
                "leading_term": group[0]["id"],
                "term_count": len(group),
                "study_genes": len(counts),
                "driver_genes": [name[g] for g in sorted(drivers, key=lambda g: (-counts[g], name[g]))][
                    :MAX_DRIVERS
                ],
                "terms": [
                    {
                        "id": t["id"],
                        "label": t["label"],
                        "study_count": t["study_count"],
                        "term_size": t["term_size"],
                        **scores(t),
                        **({"flags": f} if (f := flags_of(t["id"], general, few)) else {}),
                    }
                    for t in group[:MAX_TERMS_PER_THEME]
                ],
            }
        )
    theme_of = {t["id"]: g[0]["label"] for g in groups for t in g}
    ranked = sorted(result["terms"], key=best_first)
    rank = {t["id"]: (i + 1, t["label"], t) for i, t in enumerate(ranked)}
    # MGSA merges terms with the same genes into one row; each still answers for itself.
    for position, _, t in list(rank.values()):
        for e in t.get("equivalents") or []:
            rank.setdefault(e["id"], (position, e["label"], t))
    requested = []
    for term_id in lookup:
        if term_id not in rank:
            requested.append(
                {
                    "id": term_id,
                    "note": "not among the returned terms; the result was truncated, so it may have been tested"
                    if result.get("truncated")
                    else "not tested with study genes (outside set-size bounds, excluded, or no study gene)",
                }
            )
            continue
        position, label, t = rank[term_id]
        requested.append(
            {
                "id": term_id,
                "label": label,
                **({"same_genes_as": {"id": t["id"], "label": t["label"]}} if t["id"] != term_id else {}),
                "rank": position,
                "passes": passes(t, threshold),
                "theme": theme_of.get(t["id"]),
                "study_count": t["study_count"],
                "term_size": t["term_size"],
                **scores(t),
                "genes": [name[g["id"]] for g in t["genes"]][:MAX_DRIVERS],
            }
        )
    outside = set(result["study"].get("outside_background", []))
    analysed = [g for g in result["study"]["matched"] if g["id"] not in outside]
    explained = {g["id"] for t in passing for g in t["genes"]}
    unexplained = sorted((g for g in analysed if g["id"] not in explained), key=lambda g: name[g["id"]])
    return {
        "build_id": result.get("build_id"),
        "threshold": threshold,
        "passing_terms": len(passing),
        "theme_count": len(groups),
        "themes_shown": len(out_themes),
        "themes": out_themes,
        "other_themes": [
            {"label": g[0]["label"], "leading_term": g[0]["id"], "term_count": len(g)}
            for g in groups[MAX_THEMES : MAX_THEMES + MAX_OTHER_THEMES]
        ],
        "unexplained_study_genes": [name[g["id"]] for g in unexplained],
        "unexplained_study_gene_ids": [g["id"] for g in unexplained],
        "not_analysed": sorted(name[g["id"]] for g in result["study"]["matched"] if g["id"] in outside),
        "flags": {"very_general": general, "few_genes": few},
        **({"requested_terms": requested} if lookup else {}),
        "method": (
            f"Passing terms (FDR or 1-posterior <= {threshold}) grouped best first "
            f"(by posterior for MGSA, else p-value): a term joins the theme whose "
            f"leading term's study genes it overlaps most, if Jaccard >= {THEME_OVERLAP}. Drivers are in "
            f">= {DRIVER_SHARE:.0%} of a theme's terms. very_general: set size >= min({GENERAL_SIZE}, "
            f"{GENERAL_SHARE:.0%} of background); few_genes: <= 2 study genes."
        ),
    }


MAX_UNEXPLAINED_TERMS = 6


def gene_annotations(path: Path, names: dict[str, str], aspect: str) -> dict[str, list[str]]:
    """Each gene's own (non-NOT) annotations in one aspect: ``"GO:1 label [EVIDENCE]"``, specific first.

    Used for study genes no enriched term explains, so their functions are at hand.
    ``names`` maps gene IDs to the display names the result is keyed by.
    """
    if not names:
        return {}
    with open_build(path) as db:
        rows = db.execute(
            """SELECT gene_id, ontology_class_id, any_value(term_label),
                 string_agg(DISTINCT evidence_code, ',' ORDER BY evidence_code), len(any_value(isa_partof_closure)) depth
               FROM annotations WHERE gene_id IN (SELECT unnest(?::VARCHAR[])) AND aspect=? AND NOT negation
               GROUP BY gene_id, ontology_class_id ORDER BY depth DESC, ontology_class_id""",
            [list(names), aspect],
        ).fetchall()
    found: dict[str, list[str]] = {gene_id: [] for gene_id in names}
    for gene_id, term, label, evidence, _ in rows:
        if len(found[gene_id]) < MAX_UNEXPLAINED_TERMS:
            found[gene_id].append(f"{term} {label} [{evidence}]")
    return {names[gene_id]: terms for gene_id, terms in found.items() if terms}


def flags_of(term_id: str, general: list[str], few: list[str]) -> list[str]:
    return [name for name, ids in (("very_general", general), ("few_genes", few)) if term_id in ids]


# Review texts are clipped, and changes listed most consequential first up to a cap,
# to keep a batch of genes readable in one tool result.
MAX_REASON, MAX_DESCRIPTION, MAX_CHANGES = 200, 600, 6
CHANGE_ORDER = ("REMOVE", "MODIFY", "NEW", "MARK_AS_OVER_ANNOTATED")


def clip(text: str | None, limit: int) -> str | None:
    """
    >>> clip("one two three", 8), clip("short", 8), clip(None, 8)
    ('one two …', 'short', None)
    """
    if not text or len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " …"


def term_ref(value) -> dict | None:
    """``{id, label}`` of a review's term reference, whatever its shape."""
    if isinstance(value, dict) and value.get("id"):
        return {"id": value["id"], "label": value.get("label")}
    return None


def review_summary(document: dict, gene_id: str, path: str) -> dict:
    """The parts of an AI gene review an agent reasons with, without supporting quotations.

    >>> doc = {"gene_symbol": "X", "status": "COMPLETE", "description": "Kinase.",
    ...   "core_functions": [{"description": "Phosphorylates Y.", "molecular_function": {"id": "GO:1", "label": "kinase"},
    ...     "directly_involved_in": [{"id": "GO:2", "label": "mitosis"}], "supported_by": [{"reference_id": "PMID:1"}]}],
    ...   "existing_annotations": [
    ...     {"term": {"id": "GO:1", "label": "kinase"}, "evidence_type": "IDA", "review": {"action": "ACCEPT", "reason": "Direct assay."}},
    ...     {"term": {"id": "GO:3", "label": "nucleus"}, "evidence_type": "IEA", "review": {"action": "REMOVE", "reason": "Wrong."}}],
    ...   "proposed_new_terms": []}
    >>> s = review_summary(doc, "G:1", "x.yaml")
    >>> s["action_counts"], s["core_functions"][0]["terms"]
    ({'ACCEPT': 1, 'REMOVE': 1}, [{'id': 'GO:1', 'label': 'kinase', 'role': 'molecular_function'}, {'id': 'GO:2', 'label': 'mitosis', 'role': 'directly_involved_in'}])
    >>> [a["action"] for a in s["changes"]]
    ['REMOVE']
    """
    core = []
    for function in document.get("core_functions") or []:
        terms = []
        for role, value in function.items():
            for item in value if isinstance(value, list) else [value]:
                if ref := term_ref(item):
                    terms.append({**ref, "role": role})
        core.append(
            {
                "description": clip(function.get("description"), MAX_REASON),
                "terms": terms,
                "references": sorted(
                    {s["reference_id"] for s in function.get("supported_by") or [] if s.get("reference_id")}
                ),
            }
        )
    reviewed = []
    for annotation in document.get("existing_annotations") or []:
        review = annotation.get("review") or {}
        reviewed.append(
            {
                "term": term_ref(annotation.get("term")),
                "evidence": annotation.get("evidence_type"),
                "qualifier": annotation.get("qualifier"),
                "action": review.get("action"),
                "reason": clip(review.get("reason") or review.get("summary"), MAX_REASON),
                **({"proposed_replacement": [term_ref(t) for t in review["proposed_replacement_terms"]]}
                   if review.get("proposed_replacement_terms") else {}),
            }
        )  # fmt: skip
    changes = [r for r in reviewed if r["action"] not in (None, "ACCEPT", "KEEP_AS_NON_CORE")]
    order = {action: i for i, action in enumerate(CHANGE_ORDER)}
    changes.sort(key=lambda r: order.get(r["action"], len(order)))
    return {
        "gene_id": gene_id,
        "symbol": document.get("gene_symbol"),
        "review_path": path,
        "status": document.get("status"),
        "description": clip(document.get("description"), MAX_DESCRIPTION),
        "core_functions": core,
        "action_counts": dict(sorted(Counter(r["action"] for r in reviewed if r["action"]).items())),
        # Accepted/kept annotations are summarized by count; changes are listed with reasons.
        "changes": changes[:MAX_CHANGES],
        **({"changes_not_listed": len(changes) - MAX_CHANGES} if len(changes) > MAX_CHANGES else {}),
        "proposed_new_terms": [
            {
                "name": p.get("proposed_name"),
                "parent": term_ref(p.get("proposed_parent")),
                "justification": p.get("justification"),
            }
            for p in document.get("proposed_new_terms") or []
        ],
    }


MAX_REVIEW_GENES = 25


def gene_reviews(path: Path, genes: list[str], species: str | None = None) -> dict:
    """Review summaries for genes given by ID or symbol (symbols need ``species`` if ambiguous)."""
    if not 1 <= len(genes) <= MAX_REVIEW_GENES:
        raise RequestError(f"Ask for 1 to {MAX_REVIEW_GENES} genes")
    found, missing, ambiguous = [], [], {}
    with open_build(path) as db:
        for gene in genes:
            rows = db.execute(
                "SELECT id, symbol, species FROM genes WHERE id=? OR (upper(symbol)=upper(?) AND (? IS NULL OR species=?))",
                [gene, gene, species, species],
            ).fetchall()
            exact = [r for r in rows if r[0] == gene]
            rows = exact or rows
            if len(rows) > 1:
                ambiguous[gene] = [f"{r[0]} ({r[2]})" for r in rows]
                continue
            if not rows:
                missing.append(gene)
                continue
            gene_id = rows[0][0]
            reviews = db.execute(
                "SELECT review_path, review_document FROM reviews WHERE gene_id=? ORDER BY review_path",
                [gene_id],
            ).fetchall()
            if not reviews:
                found.append({"gene_id": gene_id, "symbol": rows[0][1], "reviewed": False})
            for review_path, raw in reviews:
                found.append({"reviewed": True, **review_summary(json.loads(raw), gene_id, review_path)})
    return {"reviews": found, "not_found": missing, "ambiguous": ambiguous}

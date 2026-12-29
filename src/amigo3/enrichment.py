"""Gene set over-representation analysis over the pinned integration snapshot.

Two kinds of gene set can be tested. For GO terms, each gene counts once per term: its positive (non-NOT) annotations are propagated
over the reflexive is_a/part_of closure, so a gene annotated to several descendants
of a term is not counted repeatedly. The one-sided hypergeometric test asks whether
the study set holds more annotated genes than a random draw of the same size from
the background. Benjamini-Hochberg and Bonferroni corrections cover every term
whose background size is within the requested bounds, not only those observed in
the study set.

With `method="mgsa"`, terms are instead scored jointly by Bayesian model-based
gene set analysis (MGSA; Bauer, Gagneur & Robinson 2010), run by the genesets
package (Rust, from monarch-initiative/genesets). MGSA explains the study set with
a few active terms, so ancestors and overlapping neighbors of an enriched term are
explained away; each term gets the posterior probability that it is active. The
same sets (size bounds, no roots) are modeled, and sets with identical genes in the
background are merged into one, reported on the most specific term. A single sampling
chain can settle on one of several explanations that fit about equally well, so
posteriors are averaged over MGSA_SEEDS and returned with their spread between chains.

For GO-CAM models, a model's set is the loaded genes it references (activity
enablers and other gene-product participants), as resolved by the build through
explicit identifiers. The default background is every gene of the species that
appears in at least one model. Membership says a gene product is part of the model,
not which role it plays there.

With method="neighborhood", targets are topology-derived communities in the
species-specific GO-CAM gene network. Degree-matched connectivity tests reuse the
network null; GO annotation overlaps provide descriptive labels only. The
method="network" option retains connectivity testing against GO-annotated sets.

Two optional GO exclusions are off by default. `exclude_anti_slim` drops terms in the
GO "anti-slim" subsets (gocheck_do_not_annotate, gocheck_do_not_manually_annotate)
from testing, as roots are: they are too general or uninformative to interpret, and
dropping them also shrinks the multiple-testing burden. Annotations to their
descendants still count. `exclude_review_flagged` drops annotations that an AI gene
review (ai-gene-review) marked REMOVE or MARK_AS_OVER_ANNOTATED before propagation, so
a gene only loses a term when no remaining annotation supports it.

An ND annotation ("no biological data available") says that a curator looked and found
nothing. A gene with no other annotation in the aspect cannot be in any tested set, so it
is left out of the default GO background, where it would only inflate the enrichment of
characterized genes. A custom background keeps such genes: they may have been measured.
"""

from __future__ import annotations

import math
import os
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import duckdb
import genesets
from pydantic import BaseModel, Field, model_validator

from amigo3.db import has_table
from amigo3.errors import RequestError
from amigo3.parse import identifier_variants

ASPECTS = {"P": "biological_process", "F": "molecular_function", "C": "cellular_component"}
ROOTS = ("GO:0008150", "GO:0003674", "GO:0005575")
EXPERIMENTAL = ("EXP", "IDA", "IPI", "IMP", "IGI", "IEP", "HTP", "HDA", "HMP", "HGI", "HEP")
EVIDENCE = {
    "all": "All evidence",
    "no_iea": "Exclude IEA (electronic)",
    "experimental": "Experimental only (" + ", ".join(EXPERIMENTAL) + ")",
    "iba": "IBA only (phylogenetic, PAINT)",
}
EvidencePreset = Literal["all", "no_iea", "experimental", "iba"]
TARGETS = {"go": "GO terms", "gocam": "GO-CAM models", "neighborhood": "Network neighborhoods"}
METHODS = {
    "hypergeometric": "Over-representation (hypergeometric)",
    "mgsa": "Model-based (MGSA, Bayesian)",
    "neighborhood": "Network neighborhoods (GO-CAM)",
    "network": "GO-term connectivity (GO-CAM)",
}
ANTI_SLIM_SUBSETS = ("gocheck_do_not_annotate", "gocheck_do_not_manually_annotate")
FLAGGED_REVIEW_ACTIONS = ("REMOVE", "MARK_AS_OVER_ANNOTATED")
EXCLUSIONS = {
    "exclude_anti_slim": {
        "label": "Exclude anti-slim terms",
        "description": "Do not test GO terms in the do-not-annotate subsets ("
        + ", ".join(ANTI_SLIM_SUBSETS)
        + "): very general or uninformative terms. Annotations to their descendants still count.",
    },
    "exclude_review_flagged": {
        "label": "Exclude annotations flagged by AI gene review",
        "description": "Ignore annotations that an AI gene review marked "
        + " or ".join(FLAGGED_REVIEW_ACTIONS)
        + ". Genes without a review are unaffected.",
    },
}
LOCAL_PREFIXES = ("UniProtKB:", "PomBase:", "WB:")
MAX_GENES = 20000
# One MGSA chain per seed. On real gene sets, averaging eight about halves the terms that
# change sides of the threshold with other seeds, and more chains gain little for their
# cost; the spread between chains marks most of the terms that still can.
MGSA_SEEDS = tuple(range(1, 9))
# Shared by all requests, so concurrent runs queue rather than oversubscribe the CPUs.
# genesets releases the GIL while sampling, so chains run in parallel.
MGSA_POOL = ThreadPoolExecutor(max_workers=os.cpu_count() or 1, thread_name_prefix="mgsa")


# Which methods can score which kind of set, and which optional parameters each
# combination honours. Parameters outside this table are rejected, never ignored.
COMBINATIONS = {
    "go": ("hypergeometric", "mgsa", "network"),
    "gocam": ("hypergeometric", "mgsa"),
    "neighborhood": ("neighborhood",),
}
GO_FILTERS = ("aspect", "evidence", "exclude_anti_slim", "exclude_review_flagged")
NETWORK_PARAMETERS = ("network_taxon", "network_permutations", "network_seed", "network_alternative")
OPTIONAL_PARAMETERS = (*GO_FILTERS, *NETWORK_PARAMETERS, "mgsa_samples_per_term")
COMMON_PARAMETERS = ("species", "target", "method", "min_term_size", "max_term_size", "max_results")


def applicable_parameters(target: str, method: str) -> tuple[str, ...]:
    """Optional request parameters that a target and method actually use.

    >>> applicable_parameters("go", "mgsa")
    ('aspect', 'evidence', 'exclude_anti_slim', 'exclude_review_flagged', 'mgsa_samples_per_term')
    >>> applicable_parameters("gocam", "hypergeometric")
    ()
    >>> applicable_parameters("neighborhood", "neighborhood")
    ('network_taxon', 'network_permutations', 'network_seed', 'network_alternative')
    """
    return (
        *(GO_FILTERS if target == "go" else ()),
        *(NETWORK_PARAMETERS if method in {"network", "neighborhood"} else ()),
        *(("mgsa_samples_per_term",) if method == "mgsa" else ()),
    )


class EnrichmentRequest(BaseModel):
    genes: list[str] = Field(min_length=1, max_length=MAX_GENES)
    species: str
    target: Literal["go", "gocam", "neighborhood"] = "go"
    method: Literal["hypergeometric", "mgsa", "network", "neighborhood"] = "hypergeometric"
    network_taxon: str | None = None
    network_permutations: int = Field(default=1999, ge=99, le=19999)
    network_seed: int = Field(default=0, ge=0, le=2**32 - 1)
    network_alternative: Literal["greater", "less"] = "greater"
    mgsa_samples_per_term: int = Field(default=100, ge=1, le=1000)
    aspect: Literal["P", "F", "C"] = "P"
    evidence: EvidencePreset = "all"
    background: list[str] | None = Field(default=None, max_length=200000)
    min_term_size: int = Field(default=2, ge=1)
    max_term_size: int = Field(default=1000, ge=1)
    max_results: int = Field(default=500, ge=1, le=5000)
    exclude_anti_slim: bool = False
    exclude_review_flagged: bool = False
    view: str | None = None

    @model_validator(mode="after")
    def only_applicable_parameters(self):
        # Neighborhood analysis has one target, so it is the default for that method.
        if self.method == "neighborhood" and "target" not in self.model_fields_set:
            self.target = "neighborhood"
        if self.method not in COMBINATIONS[self.target]:
            raise ValueError(
                f"{TARGETS[self.target]} cannot be tested with method={self.method!r}; choose method "
                + " or ".join(repr(m) for m in COMBINATIONS[self.target])
            )
        used = applicable_parameters(self.target, self.method)
        unused = [k for k in OPTIONAL_PARAMETERS if k in self.model_fields_set and k not in used]
        if unused:
            raise ValueError(
                f"{', '.join(unused)} {'does' if len(unused) == 1 else 'do'} not apply to "
                f"{TARGETS[self.target]} with method={self.method!r}; omit "
                + ("it" if len(unused) == 1 else "them")
            )
        return self


def reported_parameters(request: EnrichmentRequest) -> dict:
    """The parameters an analysis used, with labels; inapplicable ones are absent."""
    parameters = request.model_dump(
        include={*COMMON_PARAMETERS, *applicable_parameters(request.target, request.method)}
    )
    parameters["target_label"] = TARGETS[request.target]
    parameters["method_label"] = METHODS[request.method]
    if request.target == "go":
        parameters["aspect_label"] = ASPECTS[request.aspect]
        parameters["evidence_label"] = EVIDENCE[request.evidence]
        parameters["exclusions"] = [EXCLUSIONS[k]["label"] for k in EXCLUSIONS if getattr(request, k)]
    return parameters


def hypergeometric_sf(k: int, population: int, successes: int, draws: int) -> float:
    """P(X >= k) for X ~ Hypergeometric(population, successes, draws)."""
    upper = min(successes, draws)
    if k <= max(0, draws - (population - successes)):
        return 1.0
    if k > upper:
        return 0.0

    def log_choose(n, r):
        return math.lgamma(n + 1) - math.lgamma(r + 1) - math.lgamma(n - r + 1)

    denominator = log_choose(population, draws)
    logs = [
        log_choose(successes, i) + log_choose(population - successes, draws - i) - denominator
        for i in range(k, upper + 1)
    ]
    peak = max(logs)
    return min(1.0, math.exp(peak) * sum(math.exp(v - peak) for v in logs))


def benjamini_hochberg(p_values: list[float], tests: int) -> list[float]:
    """Adjusted p-values, treating `tests - len(p_values)` unlisted tests as p=1."""
    order = sorted(range(len(p_values)), key=p_values.__getitem__)
    adjusted = [1.0] * len(p_values)
    running = 1.0
    for rank in range(len(order), 0, -1):
        index = order[rank - 1]
        running = min(running, p_values[index] * tests / rank)
        adjusted[index] = running
    return adjusted


def resolve_genes(db, species: str, tokens: list[str], collapse_aliases: bool = False) -> dict:
    """Map user input to gene records: identifiers first, then symbols, then synonyms.

    Symbols are user-facing labels here, never integration keys. A token matching
    several records at the same level is reported as ambiguous and left out.
    Identifiers match exactly first; an input that matches nothing else may match an
    identifier that differs only in letter case, again only if that is unambiguous.
    With `collapse_aliases`, later inputs naming an already matched gene are
    reported as duplicates, so each gene is a single study or background member.
    """
    unique, duplicates = [], []
    seen = set()
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        if token.upper() in seen:
            duplicates.append(token)
            continue
        seen.add(token.upper())
        unique.append(token)
    candidates = {}
    for token in unique:
        variants = identifier_variants(token)
        if ":" not in token:
            variants += [prefix + token for prefix in LOCAL_PREFIXES]
        candidates[token] = variants
    all_ids = sorted({v for vs in candidates.values() for v in vs})
    upper = sorted({t.upper() for t in unique})
    upper_ids = sorted({v.upper() for v in all_ids})
    rows = db.execute(
        """SELECT id, symbol, identifiers, list_transform(synonyms, x -> upper(x)) AS synonyms
        FROM genes WHERE species=? AND (
          upper(id) IN (SELECT unnest(?::VARCHAR[]))
          OR list_has_any(list_transform(identifiers, x -> upper(x)), ?::VARCHAR[])
          OR upper(symbol) IN (SELECT unnest(?::VARCHAR[]))
          OR list_has_any(list_transform(synonyms, x -> upper(x)), ?::VARCHAR[]))""",
        [species, upper_ids, upper_ids, upper, upper],
    ).fetchall()
    by_id, by_folded_id, by_symbol, by_synonym = {}, {}, {}, {}
    symbols = {}
    for gene_id, symbol, identifiers, synonyms in rows:
        symbols[gene_id] = symbol
        for value in {gene_id, *identifiers}:
            by_id.setdefault(value, set()).add(gene_id)
            by_folded_id.setdefault(value.upper(), set()).add(gene_id)
        by_symbol.setdefault((symbol or "").upper(), set()).add(gene_id)
        for synonym in synonyms:
            by_synonym.setdefault(synonym, set()).add(gene_id)
    matched, unresolved, ambiguous = [], [], []
    matched_ids = set()
    for token in unique:
        found, how = set(), ""
        for value in candidates[token]:
            found |= by_id.get(value, set())
        if found:
            how = "identifier"
        elif token.upper() in by_symbol:
            found, how = by_symbol[token.upper()], "symbol"
        elif token.upper() in by_synonym:
            found, how = by_synonym[token.upper()], "synonym"
        else:  # Last, so that exact identifiers and names always win over a case variant.
            for value in candidates[token]:
                found |= by_folded_id.get(value.upper(), set())
            how = "identifier"
        if not found:
            unresolved.append(token)
        elif len(found) > 1:
            ambiguous.append(
                {
                    "input": token,
                    "match": how,
                    "candidates": [{"id": g, "symbol": symbols[g]} for g in sorted(found)],
                }
            )
        else:
            gene_id = next(iter(found))
            if collapse_aliases and gene_id in matched_ids:
                duplicates.append(token)
                continue
            matched_ids.add(gene_id)
            matched.append({"input": token, "id": gene_id, "symbol": symbols[gene_id], "match": how})
    return {"matched": matched, "unresolved": unresolved, "ambiguous": ambiguous, "duplicates": duplicates}


def evidence_clause(evidence: str) -> tuple[str, list]:
    if evidence == "no_iea":
        return "AND evidence_code <> 'IEA'", []
    if evidence == "experimental":
        return "AND evidence_code IN (SELECT unnest(?::VARCHAR[]))", [list(EXPERIMENTAL)]
    if evidence == "iba":
        return "AND evidence_code = 'IBA'", []
    return "", []


def positive_annotations(db, request: EnrichmentRequest) -> tuple[str, list]:
    """The GO annotations a request uses, as a FROM ... WHERE clause and its values."""
    evidence, values = evidence_clause(request.evidence)
    if request.exclude_review_flagged:
        if "review_actions" not in {r[0] for r in db.execute("DESCRIBE annotations").fetchall()}:
            raise RequestError("This build has no annotation reviews; rebuild with --repository")
        evidence += " AND NOT list_has_any(review_actions, ?::VARCHAR[])"
        values.append(list(FLAGGED_REVIEW_ACTIONS))
    return f"FROM annotations WHERE species=? AND aspect=? AND NOT negation {evidence}", [
        request.species,
        request.aspect,
        *values,
    ]


def no_data_genes(db, request: EnrichmentRequest) -> set[str]:
    """Genes whose only annotations in the aspect are ND: curated as having no biological data."""
    if request.target != "go":
        return set()
    source, values = positive_annotations(db, request)
    rows = db.execute(f"SELECT gene_id {source} GROUP BY gene_id HAVING bool_and(evidence_code='ND')", values)
    return {r[0] for r in rows.fetchall()}


def gene_sets(db, request: EnrichmentRequest) -> str:
    """Create temp table gene_terms(gene_id, term); return a SQL source of id/label/status."""
    if request.target == "gocam":
        if not has_table(db, "gocams"):
            raise RequestError("This build has no GO-CAM models; rebuild with --repository")
        db.execute(
            """CREATE TEMP TABLE gene_terms AS
            SELECT DISTINCT m.gene_id, m.term
            FROM (SELECT id AS term, unnest(gene_ids) AS gene_id FROM gocams) m
            JOIN genes g ON g.id=m.gene_id AND g.species=?""",
            [request.species],
        )
        return "SELECT id, label, status FROM gocams"
    source, values = positive_annotations(db, request)
    # Propagated within the selected aspect; one row per gene/term.
    db.execute(
        f"""CREATE TEMP TABLE gene_terms AS
        SELECT DISTINCT c.gene_id, c.term
        FROM (SELECT gene_id, unnest(isa_partof_closure) AS term {source}) c
        JOIN terms t ON t.id=c.term AND t.aspect=?""",
        [*values, request.aspect],
    )
    return "SELECT id, label, '' AS status FROM terms"


def excluded_sets(db, request: EnrichmentRequest) -> list[str]:
    """Set IDs never tested: GO roots, plus anti-slim terms when requested."""
    if not request.exclude_anti_slim:
        return list(ROOTS)
    if "subsets" not in {r[0] for r in db.execute("DESCRIBE terms").fetchall()}:
        raise RequestError("This build has no term subsets; rebuild to exclude anti-slim terms")
    anti_slim = db.execute(
        "SELECT id FROM terms WHERE list_has_any(subsets, ?::VARCHAR[])", [list(ANTI_SLIM_SUBSETS)]
    ).fetchall()
    return [*ROOTS, *(r[0] for r in anti_slim)]


def term_closure(db, ids: list[str]) -> list[tuple[str, str]] | None:
    """(term, ancestor) pairs among `ids`, if this build stores term closures."""
    columns = {r[0] for r in db.execute("DESCRIBE terms").fetchall()}
    if "isa_partof_closure" not in columns:
        return None
    return db.execute(
        """SELECT id, ancestor FROM (
          SELECT id, unnest(isa_partof_closure) AS ancestor FROM terms
          WHERE id IN (SELECT unnest(?::VARCHAR[])))
        WHERE ancestor IN (SELECT unnest(?::VARCHAR[]))""",
        [ids, ids],
    ).fetchall()


def mgsa_terms(
    db, request: EnrichmentRequest, terms: list[dict], study: list[str]
) -> tuple[list[dict], dict]:
    """Score `terms` jointly with MGSA, averaged over chains; equivalent sets collapse onto one row."""
    ids = [t["id"] for t in terms]
    pairs = db.execute(
        """SELECT g.gene_id, g.term FROM gene_terms g JOIN universe u USING (gene_id)
        WHERE g.term IN (SELECT unnest(?::VARCHAR[]))""",
        [ids],
    ).fetchall()
    universe = [r[0] for r in db.execute("SELECT gene_id FROM universe").fetchall()]
    closure = term_closure(db, ids) if request.target == "go" else None

    def chain(seed: int) -> dict:
        return genesets.mgsa(
            pairs,
            study,
            background=universe,
            closure=closure,
            samples_per_term=request.mgsa_samples_per_term,
            seed=seed,
        )

    fits = list(MGSA_POOL.map(chain, MGSA_SEEDS))
    posteriors = [{row["id"]: row["posterior"] for row in fit["terms"]} for fit in fits]
    by_id = {t["id"]: t for t in terms}
    scored = []
    for row in fits[0]["terms"]:  # Equivalent sets are merged before sampling, alike in every chain.
        term, values = by_id[row["id"]], [found[row["id"]] for found in posteriors]
        term["posterior"] = statistics.fmean(values)
        term["posterior_sd"] = statistics.stdev(values)
        term["posterior_min"], term["posterior_max"] = min(values), max(values)
        term["equivalents"] = [{"id": e, "label": by_id[e]["label"]} for e in row["equivalent_ids"]]
        scored.append(term)
    scored.sort(key=lambda t: (-t["posterior"], t["p_value"], t["id"]))
    stats = [fit["stats"] for fit in fits]
    return scored, {
        **{k: statistics.fmean(s[k] for s in stats) for k in stats[0]},
        "modeled_terms": stats[0]["modeled_terms"],
        "samples": sum(s["samples"] for s in stats),
        "burn": sum(s["burn"] for s in stats),
        "chains": len(fits),
        "seeds": list(MGSA_SEEDS),
    }


def enrich(path: Path, request: EnrichmentRequest, build_id: str | None = None) -> dict:
    if request.min_term_size > request.max_term_size:
        raise RequestError("min_term_size must not exceed max_term_size")
    if request.method in {"network", "neighborhood"}:
        from amigo3.network_enrichment import enrich_network

        return enrich_network(path, request, build_id)
    with duckdb.connect(str(path / "integration.duckdb"), read_only=True) as db:
        species = [r[0] for r in db.execute("SELECT DISTINCT species FROM genes ORDER BY 1").fetchall()]
        if request.species not in species:
            raise RequestError(
                f"Species {request.species!r} is not loaded; choose one of {', '.join(species)}"
            )
        study = resolve_genes(db, request.species, request.genes, collapse_aliases=True)
        background = (
            resolve_genes(db, request.species, request.background, collapse_aliases=True)
            if request.background is not None
            else None
        )
        labels = gene_sets(db, request)
        excluded = excluded_sets(db, request)
        annotated = {r[0] for r in db.execute("SELECT DISTINCT gene_id FROM gene_terms").fetchall()}
        no_data = set() if background is not None else annotated & no_data_genes(db, request)
        if background is not None:
            supplied = {g["id"] for g in background["matched"]}
            universe = supplied & annotated
            background["without_annotations"] = sorted(supplied - annotated)
        else:
            universe = annotated - no_data
        study_ids = {g["id"] for g in study["matched"]}
        outside = sorted(study_ids - universe)
        study_ids &= universe
        population, draws = len(universe), len(study_ids)
        terms = []
        tests = with_study_genes = 0
        mgsa_stats = None
        if draws:
            db.execute(
                "CREATE TEMP TABLE universe AS SELECT unnest(?::VARCHAR[]) AS gene_id", [sorted(universe)]
            )
            db.execute(
                "CREATE TEMP TABLE study AS SELECT unnest(?::VARCHAR[]) AS gene_id", [sorted(study_ids)]
            )
            db.execute(
                """CREATE TEMP TABLE sized AS
                  SELECT g.term, count(*) AS term_size,
                    list_sort(list(g.gene_id) FILTER (WHERE s.gene_id IS NOT NULL)) AS genes
                  FROM gene_terms g JOIN universe u USING (gene_id)
                  LEFT JOIN study s USING (gene_id)
                  WHERE g.term NOT IN (SELECT unnest(?::VARCHAR[]))
                  GROUP BY g.term HAVING count(*) BETWEEN ? AND ?""",
                [excluded, request.min_term_size, request.max_term_size],
            )
            # Every set within the bounds is a test, whether or not it holds a study gene.
            tests = db.execute("SELECT count(*) FROM sized").fetchone()[0]
            counts = db.execute(
                f"""SELECT s.term, coalesce(nullif(t.label, ''), s.term), t.status, s.term_size, s.genes
                FROM sized s LEFT JOIN ({labels}) t ON t.id=s.term WHERE len(s.genes) > 0"""
            ).fetchall()
            symbols = {g["id"]: g["symbol"] for g in study["matched"]}
            for term, label, status, size, genes in counts:
                k = len(genes)
                terms.append(
                    {
                        "id": term,
                        "label": label,
                        "status": status or "",
                        "study_count": k,
                        "term_size": size,
                        "expected": draws * size / population,
                        "fold_enrichment": (k / draws) / (size / population),
                        "p_value": hypergeometric_sf(k, population, size, draws),
                        "genes": [{"id": g, "symbol": symbols.get(g) or g} for g in genes],
                    }
                )
            fdr = benjamini_hochberg([t["p_value"] for t in terms], tests)
            for term, adjusted in zip(terms, fdr, strict=True):
                term["fdr"] = adjusted
                term["bonferroni"] = min(1.0, term["p_value"] * tests)
            terms.sort(key=lambda t: (t["p_value"], -t["fold_enrichment"], t["id"]))
            with_study_genes = len(terms)  # Before MGSA merges sets with identical genes.
            if request.method == "mgsa" and terms:
                terms, mgsa_stats = mgsa_terms(db, request, terms, sorted(study_ids))
    return {
        "build_id": build_id,
        "parameters": {
            **reported_parameters(request),
            "background": "custom"
            if background is not None
            else "annotated genes in species"
            + (f", without {len(no_data):,} known only as having no data (ND)" if no_data else "")
            if request.target == "go"
            else "genes in any GO-CAM model in species",
            "test": "Bayesian model-based gene set analysis (MGSA): posterior probability that each set is "
            "active, with term, false-positive and false-negative rates integrated out under uniform priors, "
            f"averaged over {len(MGSA_SEEDS)} independent sampling chains"
            if request.method == "mgsa"
            else "one-sided hypergeometric (over-representation)",
            "sets": "reflexive is_a/part_of; NOT annotations excluded; root terms excluded"
            if request.target == "go"
            else "genes referenced by each model (any participant role)",
            "correction": "Benjamini-Hochberg and Bonferroni over all sets within the size bounds"
            + (
                "; MGSA posteriors need no correction, FDR is shown for comparison"
                if request.method == "mgsa"
                else ""
            ),
        },
        "counts": {
            "input": len(request.genes),
            "study": draws,
            "population": population,
            "no_data_genes": len(no_data),
            "tests": tests,
            "terms_with_study_genes": with_study_genes,
        },
        "mgsa": mgsa_stats,
        "study": {**study, "outside_background": outside},
        "background": background,
        "terms": terms[: request.max_results],
        "truncated": len(terms) > request.max_results,
    }

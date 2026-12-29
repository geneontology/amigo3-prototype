"""Competitive gene-set connectivity on a fixed, species-specific GO-CAM graph.

The null is uniform sampling of study sets within exact degree strata, NOT
independent edges or the NEAT hypergeometric approximation. Small null spaces
are enumerated; otherwise use seeded Monte Carlo with the observed set added
to the reference distribution. GO memberships and graph topology stay fixed.
"""

import itertools
import math
import random
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
import numpy as np

from amigo3.db import open_build
from amigo3.enrichment import (
    EnrichmentRequest,
    benjamini_hochberg,
    excluded_sets,
    gene_sets,
    reported_parameters,
    resolve_genes,
)
from amigo3.errors import RequestError
from amigo3.gene_network import gene_network
from amigo3.neighborhoods import describe, overview, stored_communities
from amigo3.parse import normalize_id

# Dense matrices are built for this many bytes, and at most this many terms or sampled sets, at a time.
MATRIX_BYTES, MAX_BATCH = 64 * 2**20, 2048


class NetworkEdgesRequest(EnrichmentRequest):
    term_id: str
    include_context: bool = False


def options(path: Path):
    graph = gene_network(path)
    with open_build(path) as db:
        species = db.execute("SELECT DISTINCT species, taxon_id FROM genes ORDER BY 1, 2").fetchall()
    return {
        "taxa": [
            {"species": s, **graph.coverage[t]}
            for s, t in species
            if t in graph.coverage and graph.coverage[t]["catalog_genes"]
        ],
        "default_permutations": 1999,
        "max_permutations": 19999,
    }


def prepare(path: Path, request: EnrichmentRequest):
    neighborhood = request.method == "neighborhood"
    if request.min_term_size > request.max_term_size:
        raise RequestError("min_term_size must not exceed max_term_size")
    graph = gene_network(path)
    with duckdb.connect(str(path / "integration.duckdb"), read_only=True) as db:
        rows = db.execute(
            "SELECT id, symbol, taxon_id FROM genes WHERE species=?", [request.species]
        ).fetchall()
        if not rows:
            raise RequestError("Species is not loaded")
        candidates = sorted(
            {t for _, _, t in rows if t in graph.coverage and graph.coverage[t]["catalog_genes"]}
        )
        taxon = normalize_id(request.network_taxon) if request.network_taxon else None
        if taxon is None:
            if len(candidates) != 1:
                raise RequestError(
                    "Choose an exact network_taxon for this species: "
                    + (", ".join(candidates) or "no GO-CAM gene network available")
                )
            taxon = candidates[0]
        if taxon not in candidates:
            raise RequestError("The selected network taxon is not available for this species")
        labels = {g: label for g, label, t in rows if t == taxon}
        study = resolve_genes(db, request.species, request.genes, collapse_aliases=True)
        background = (
            resolve_genes(db, request.species, request.background, collapse_aliases=True)
            if request.background is not None
            else None
        )
        study_ids = {g["id"] for g in study["matched"]}
        allowed = {g["id"] for g in background["matched"]} if background is not None else set(labels)
        catalog_nodes, reference_edges = graph.catalog_graph(taxon, labels)
        retained = []
        reference_adjacency = {g: set() for g in catalog_nodes}
        adjacency = {g: set() for g in catalog_nodes & allowed}
        for a, b, edge in reference_edges:
            reference_adjacency[a].add(b)
            reference_adjacency[b].add(a)
            if a in adjacency and b in adjacency:
                adjacency[a].add(b)
                adjacency[b].add(a)
                retained.append((a, b, edge))
        isolated = {g for g, neighbors in adjacency.items() if not neighbors}
        universe = set(adjacency) - isolated
        adjacency = {g: adjacency[g] for g in sorted(universe)}
        used = study_ids & universe
        study.update(
            {
                "outside_background": sorted(study_ids - universe),
                "outside_custom_background": sorted(study_ids - allowed) if background is not None else [],
                "not_in_network": sorted(
                    (study_ids & allowed if background is not None else study_ids) - catalog_nodes
                ),
                "isolated_in_background": sorted(study_ids & isolated),
            }
        )
        if background is not None:
            background.update(
                {
                    "not_in_network": sorted(allowed - catalog_nodes),
                    "isolated_in_background": sorted(isolated),
                }
            )
        # GO is descriptive only in neighborhood mode, always on the reference
        # graph and independent of the study/background. Neighborhood requests
        # reject the annotation controls, so the defaults (BP, all evidence) apply.
        annotation_request = (
            request.model_copy(update={"target": "go", "method": "network"}) if neighborhood else request
        )
        gene_sets(db, annotation_request)
        excluded = excluded_sets(db, annotation_request)
        annotated_universe = {g for g, ns in reference_adjacency.items() if ns} if neighborhood else universe
        go_sets = defaultdict(set)
        for g, term in db.execute(
            "SELECT gene_id, term FROM gene_terms WHERE gene_id IN (SELECT unnest(?::VARCHAR[])) AND term NOT IN (SELECT unnest(?::VARCHAR[]))",
            [sorted(annotated_universe), excluded],
        ).fetchall():
            go_sets[term].add(g)
        term_labels = dict(db.execute("SELECT id, label FROM terms").fetchall())
        partition, descriptions, groups = None, {}, {}
        if neighborhood:
            fixed, partition = stored_communities(db, taxon, [(a, b) for a, b, _ in reference_edges])
            groups = {ident: set(gs) for ident, gs in fixed}
            descriptions = describe(groups, reference_adjacency, labels, go_sets, term_labels, partition)
            memberships = {ident: gs & universe for ident, gs in groups.items()}
            term_labels = {ident: d["label"] for ident, d in descriptions.items()}
        else:
            memberships = go_sets
        memberships = {
            t: gs
            for t, gs in sorted(memberships.items())
            if request.min_term_size <= len(gs) <= request.max_term_size
        }
    return {
        "graph": graph,
        "communities": groups,
        "partition": partition,
        "descriptions": descriptions,
        "taxon": taxon,
        "labels": labels,
        "study": study,
        "background": background,
        "universe": universe,
        "used": used,
        "adjacency": adjacency,
        "edges": retained,
        "memberships": memberships,
        "term_labels": term_labels,
        "coverage": {
            "projection": graph.coverage[taxon],
            "catalog_nodes_in_taxon": len(catalog_nodes),
            "background_network_nodes": len(universe),
            "background_network_edges": len(retained),
            "isolated_background_nodes": len(isolated),
        },
    }


class ConnectivityTest:
    """Count unique connecting pairs between gene sets and terms, as matrix products.

    For a set S, a term T and the pairs {a, b} of the graph, the count is the number of
    neighbors in T summed over S, less the pairs with both ends in S and in T: those
    connect the set and the term in both directions and are counted once.
    """

    def __init__(self, adjacency, study, memberships):
        self.adjacency, self.study, self.memberships = adjacency, study, memberships
        self.pools = defaultdict(list)
        for gene, neighbors in sorted(adjacency.items()):
            self.pools[len(neighbors)].append(gene)
        self.draws = Counter(len(adjacency[g]) for g in study)
        self.strata = [(degree, self.pools[degree], k) for degree, k in sorted(self.draws.items())]
        self.null_size = math.prod(math.comb(len(pool), k) for _, pool, k in self.strata)
        self.index = {g: i for i, g in enumerate(sorted(adjacency))}
        directed = [(self.index[a], self.index[b]) for a in sorted(adjacency) for b in adjacency[a]]
        self.directed = np.array(directed, dtype=np.intp).reshape(-1, 2).T
        self.pairs = self.directed[:, self.directed[0] < self.directed[1]]
        self.batch = MATRIX_BYTES // (4 * (len(self.index) + 3 * self.pairs.shape[1] + 1))
        self.batch = min(MAX_BATCH, max(1, self.batch))
        # Counts are at most twice the number of pairs, which single precision holds exactly.
        self.dtype = np.float32 if self.directed.shape[1] < 2**24 else np.float64

    def rows(self, sets, count):
        """One row of bits per gene set, given as `count` lists of gene indexes."""
        packed = np.zeros((count, (len(self.index) + 7) // 8), dtype=np.uint8)
        for row, genes in zip(packed, sets, strict=True):
            chosen = np.zeros(len(self.index), dtype=bool)
            chosen[genes] = True
            row[:] = np.packbits(chosen)
        return packed

    def term_batches(self):
        """Yield, for each batch of terms in turn, a function that scores rows of gene sets against them."""
        terms = list(self.memberships.values())
        a, b = self.pairs
        sources, starts = np.unique(self.directed[0], return_index=True)
        for first in range(0, len(terms), self.batch):
            batch = terms[first : first + self.batch]
            members = np.zeros((len(self.index), len(batch)), dtype=self.dtype)
            for column, genes in enumerate(batch):
                members[[self.index[g] for g in genes], column] = 1
            neighbors = np.zeros_like(members)
            if len(sources):
                neighbors[sources] = np.add.reduceat(members[self.directed[1]], starts, axis=0)
            both = members[a] * members[b]

            def score(rows, neighbors=neighbors, both=both):
                chosen = np.unpackbits(rows, axis=1, count=len(self.index)).astype(self.dtype)
                return chosen @ neighbors - (chosen[:, a] * chosen[:, b]) @ both

            yield score

    def scores(self, genes):
        rows = self.rows([[self.index[g] for g in genes]], 1)
        return [int(n) for score in self.term_batches() for n in score(rows)[0]]

    def expectation(self, members):
        """Exact expectation under within-degree sampling, including overlap."""
        probability = {d: self.draws[d] / len(pool) for d, pool in self.pools.items()}
        total = 0.0
        for a in sorted(members):
            da = len(self.adjacency[a])
            for b in sorted(self.adjacency[a]):
                db = len(self.adjacency[b])
                total += probability[db]
                if b in members and a < b:
                    if da == db:
                        n, k = len(self.pools[da]), self.draws[da]
                        both = k * (k - 1) / (n * (n - 1))  # Distinct endpoints guarantee n >= 2.
                    else:
                        both = probability[da] * probability[db]
                    total -= both
        return max(0.0, total)

    def run(self, permutations, seed, alternative):
        strata = [([self.index[g] for g in pool], k) for _, pool, k in self.strata]
        exact = self.null_size <= permutations
        if exact:
            combinations = (itertools.combinations(pool, k) for pool, k in strata)
            samples = (
                list(itertools.chain.from_iterable(parts)) for parts in itertools.product(*combinations)
            )
            count = self.null_size
        else:
            rng = random.Random(seed)
            samples = (
                list(itertools.chain.from_iterable(rng.sample(pool, k) for pool, k in strata))
                for _ in range(permutations)
            )
            count = permutations
        study = self.rows([[self.index[g] for g in self.study]], 1)
        sampled = self.rows(samples, count)
        observed, extreme = [], []
        for score in self.term_batches():
            target = score(study)
            hits = np.zeros(target.shape[1], dtype=np.int64)
            for first in range(0, count, self.batch):
                values = score(sampled[first : first + self.batch])
                hits += np.count_nonzero(
                    values >= target if alternative == "greater" else values <= target, axis=0
                )
            observed += target[0].astype(int).tolist()
            extreme += hits.tolist()
        p_values = [n / count if exact else (n + 1) / (count + 1) for n in extreme]
        return (
            observed,
            p_values,
            {
                "sampling": "exact" if exact else "monte_carlo",
                "samples": count,
                "possible_sets": str(self.null_size),
                "seed": seed,
                "minimum_p_value": 1 / count if exact else 1 / (count + 1),
                "degree_strata": [
                    {"degree": d, "population": len(pool), "study": k} for d, pool, k in self.strata
                ],
                "fixed_study_genes": sorted(g for _, pool, k in self.strata if len(pool) == k for g in pool),
            },
        )


def connecting_edges(edges, study, members):
    return [
        (a, b, edge) for a, b, edge in edges if (a in study and b in members) or (b in study and a in members)
    ]


def enrich_network(path: Path, request: EnrichmentRequest, build_id: str | None):
    ctx = prepare(path, request)
    used, memberships = ctx["used"], ctx["memberships"]
    terms, null = [], None
    if used and memberships:
        test = ConnectivityTest(ctx["adjacency"], used, memberships)
        observed, p_values, null = test.run(
            request.network_permutations, request.network_seed, request.network_alternative
        )
        adjusted = benjamini_hochberg(p_values, len(memberships))
        harmonic = sum(1 / i for i in range(1, len(memberships) + 1))
        for i, (term, members) in enumerate(memberships.items()):
            expected = test.expectation(members)
            terms.append(
                {
                    "id": term,
                    "label": ctx["term_labels"].get(term) or term,
                    "status": "",
                    "study_count": len(used & members),
                    "term_size": len(members),
                    "connections": observed[i],
                    "expected": expected,
                    "fold_enrichment": observed[i] / expected if expected > 0 else None,
                    "p_value": p_values[i],
                    "fdr": adjusted[i],
                    "by_fdr": min(1.0, adjusted[i] * harmonic),
                    "bonferroni": min(1.0, p_values[i] * len(memberships)),
                }
            )
        terms.sort(key=lambda t: (t["p_value"], t["id"]))
    total = len(terms)
    all_terms = terms
    terms = terms[: request.max_results]

    def label(g):
        return {"id": g, "symbol": ctx["labels"].get(g) or g}

    for term in terms:
        members = memberships[term["id"]]
        hits = connecting_edges(ctx["edges"], used, members)
        endpoints = {g for a, b, _ in hits for g in (a, b)}
        term["genes"] = [label(g) for g in sorted(endpoints & used)]
        term["neighbors"] = [label(g) for g in sorted(endpoints & members)]
        term["overlap_genes"] = [label(g) for g in sorted(used & members)]
        if ctx["partition"]:
            term.update(ctx["descriptions"][term["id"]])
    result = {
        "build_id": build_id,
        "parameters": {
            **reported_parameters(request),
            "network_taxon": ctx["taxon"],
            "background": "connected catalog genes in the GO-CAM graph"
            + (", induced by the custom background" if ctx["background"] is not None else ""),
            "test": "one-sided "
            + ("enriched" if request.network_alternative == "greater" else "depleted")
            + " connectivity against uniformly sampled gene sets with the same exact degree profile",
            "sets": "reflexive is_a/part_of; NOT annotations and roots excluded; each connecting pair counted once",
            "correction": "Benjamini–Yekutieli FDR (displayed), Benjamini–Hochberg FDR and Bonferroni over every set within size bounds",
        },
        "counts": {
            "input": len(request.genes),
            "study": len(used),
            "population": len(ctx["universe"]),
            "tests": total,
            "terms_with_study_genes": sum(bool(used & gs) for gs in memberships.values()),
        },
        "study": ctx["study"],
        "background": ctx["background"],
        "terms": terms,
        "truncated": total > len(terms),
        "network": {
            "coverage": ctx["coverage"],
            "null": null,
            "policy": ctx["graph"].result(summary=True)["policy"],
        },
        "mgsa": None,
    }
    result["network"]["kind"] = "neighborhood" if ctx["partition"] else "go"
    if ctx["partition"]:
        result["network"]["neighborhoods"] = overview(ctx, all_terms, {t["id"] for t in terms})
        result["parameters"].update(
            sets="fixed overlapping local neighborhoods, intersected with background; each connecting pair counted once",
            annotation_context="Descriptive GO biological process overlap; does not define or score neighborhoods",
        )
    return result


def edge_details(path: Path, request: NetworkEdgesRequest, build_id: str):
    if request.method not in {"network", "neighborhood"}:
        raise RequestError("Edge inspection requires method='network' or method='neighborhood'")
    ctx = prepare(path, request)
    if request.term_id not in ctx["memberships"]:
        raise RequestError("Term is not among the sets tested under these filters")
    hits = connecting_edges(ctx["edges"], ctx["used"], ctx["memberships"][request.term_id])
    counted = {(a, b) for a, b, _ in hits}
    members = ctx["memberships"][request.term_id]
    displayed_genes = {g for a, b, _ in hits for g in (a, b)}
    if request.include_context and ctx["partition"]:
        displayed_genes |= members
        hits = [
            (a, b, edge)
            for a, b, edge in ctx["edges"]
            if (a, b) in counted or (a in members and b in members)
        ]
    # Full, untruncated evidence. No stochastic test is rerun for inspection.
    edges = [
        {**edge, "source_gene": a, "target_gene": b, "counted": (a, b) in counted} for a, b, edge in hits
    ]
    activity_ids = {a[k] for e in edges for a in e["assertions"] for k in ("source", "target")}
    activities = [ctx["graph"].activities[k] for k in sorted(activity_ids)]
    model_ids = sorted({a["model_id"] for a in activities})
    return {
        "build_id": build_id,
        "taxon": ctx["taxon"],
        "term_id": request.term_id,
        "counted_connections": len(counted),
        "neighborhood": ctx["descriptions"].get(request.term_id),
        "member_ids": sorted(members) if ctx["partition"] else [],
        "study_ids": sorted(ctx["used"]),
        "edges": edges,
        "activities": activities,
        "models": [ctx["graph"].models[k] for k in model_ids],
        "genes": [{"id": g, "symbol": ctx["labels"][g]} for g in sorted(displayed_genes)],
    }

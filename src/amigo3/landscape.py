"""The GO landscape: every term embedded as text, projected to 2D, with coverage overlays.

``amigo3 landscape`` adds three files to a build (docs/landscape.md):

- ``landscape.parquet``: one row per term with its text-embedding projection, overall
  (``x``, ``y``) and within its aspect (``ax``, ``ay``), cluster memberships, creation date,
  and species-independent counts (AIGR projects and modules naming the term).
- ``landscape_counts.parquet``: per term and species (``""`` for all species), distinct genes
  annotated with experimental, IEA and other evidence, GO-CAM models using the term, and
  annotation review entries; each directly and with the is_a/part_of closure.
- ``landscape.json``: the embedding model and text recipe, projection parameters, and the
  named clusters of every projection.

Embeddings are cached outside the build by model and text checksum
(``data/cache/embeddings``), so rebuilding changes only what changed. Only live terms
shape the projection; obsolete terms are placed onto it afterwards.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from amigo3.db import open_build
from amigo3.errors import RequestError

if TYPE_CHECKING:
    from fastembed import TextEmbedding

MODEL = "BAAI/bge-base-en-v1.5"
TEXT_RECIPE = "label. definition Synonyms: synonyms. Parents: is_a and part_of parent labels."
SEED = 42
UMAP = {"n_neighbors": 15, "min_dist": 0.1, "metric": "cosine"}
# Experimental and high-throughput experimental codes; IEA is its own class; the rest is "other".
EXPERIMENTAL = ("EXP", "IDA", "IPI", "IMP", "IGI", "IEP", "HTP", "HDA", "HMP", "HGI", "HEP")
PROJECTIONS = {
    "all": "All of GO",
    "F": "Molecular function",
    "P": "Biological process",
    "C": "Cellular component",
}
ASPECT_ROOTS = {"F": "GO:0003674", "P": "GO:0008150", "C": "GO:0005575"}
# Below this, a neighbor graph is meaningless; such builds (test fixtures) use PCA.
MIN_UMAP_POINTS = 30
METRICS = (
    "exp",
    "exp_closure",
    "iea",
    "iea_closure",
    "other",
    "other_closure",
    "gocams",
    "gocams_closure",
    "reviews",
    "reviews_closure",
)
# Overlays the page and API offer; ``feature`` names the view-profile field that hides them.
OVERLAYS = [
    {"id": "cluster", "label": "Cluster", "kind": "category"},
    {"id": "aspect", "label": "Aspect", "kind": "category"},
    {"id": "gaps", "label": "Gaps: experimental annotations without GO-CAMs", "kind": "gap"},
    {"id": "gocams_closure", "label": "GO-CAMs using the term or a descendant", "kind": "count"},
    {"id": "gocams", "label": "GO-CAMs using the term", "kind": "count"},
    {"id": "exp_closure", "label": "Genes, experimental evidence (with descendants)", "kind": "count"},
    {"id": "exp", "label": "Genes, experimental evidence (direct)", "kind": "count"},
    {"id": "iea_closure", "label": "Genes, IEA (with descendants)", "kind": "count"},
    {"id": "iea", "label": "Genes, IEA (direct)", "kind": "count"},
    {"id": "other_closure", "label": "Genes, other evidence (with descendants)", "kind": "count"},
    {
        "id": "reviews_closure",
        "label": "AI gene review assessments (with descendants)",
        "kind": "count",
        "feature": "review_count",
    },
    {
        "id": "reviews",
        "label": "AI gene review assessments (direct)",
        "kind": "count",
        "feature": "review_count",
    },
    {"id": "projects", "label": "AIGR projects naming the term", "kind": "count", "feature": "review_count"},
    {"id": "modules", "label": "Modules using the term", "kind": "count"},
    {"id": "created", "label": "Creation year", "kind": "year"},
    {"id": "obsolete", "label": "Obsolete terms", "kind": "flag"},
]


def term_text(term: dict, labels: dict[str, str]) -> str:
    """The text embedded for a term: label, definition, synonyms and parent labels.

    An obsolete term is described by what it was, without the "obsolete" prefix.

    >>> term = {"label": "kinase activity", "definition": "Catalysis of phosphate transfer.",
    ...         "synonyms": ["phosphokinase activity"], "parent_ids": ["GO:1"], "obsolete": False}
    >>> term_text(term, {"GO:1": "catalytic activity"})
    'kinase activity. Catalysis of phosphate transfer. Synonyms: phosphokinase activity. Parents: catalytic activity.'
    >>> term_text({"label": "obsolete thing", "definition": "", "synonyms": [], "parent_ids": [], "obsolete": True}, {})
    'thing.'
    """
    label = term["label"]
    if term["obsolete"] and label.startswith("obsolete "):
        label = label.removeprefix("obsolete ")
    parts = [label + "."]
    if term["definition"]:
        parts.append(term["definition"].strip())
    if term["synonyms"]:
        parts.append("Synonyms: " + "; ".join(term["synonyms"]) + ".")
    parents = [labels[p] for p in term["parent_ids"] if p in labels]
    if parents:
        parts.append("Parents: " + "; ".join(parents) + ".")
    return " ".join(parts)


def text_key(model: str, text: str) -> str:
    """The cache key of one text under one model.

    >>> text_key("m", "a") == text_key("m", "a") != text_key("n", "a")
    True
    """
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()


class FastEmbedder:
    """A local ONNX text embedding model (fastembed); needs the ``landscape`` extra."""

    def __init__(self, model: str = MODEL):
        self.name = model
        self.model: TextEmbedding | None = None

    def __call__(self, texts: list[str]) -> np.ndarray:
        from fastembed import TextEmbedding

        self.model = self.model or TextEmbedding(self.name)
        return np.array(list(self.model.embed(texts, batch_size=32)), dtype=np.float32)


def cache_path(cache: Path, model: str) -> Path:
    """
    >>> cache_path(Path("c"), "BAAI/bge-base-en-v1.5").as_posix()
    'c/BAAI--bge-base-en-v1.5.parquet'
    """
    return cache / (model.replace("/", "--") + ".parquet")


# Texts embedded between cache writes: an interrupted run resumes from the last chunk.
CHUNK = 2000


def write_cache(path: Path, known: dict[str, np.ndarray]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.table(
        {
            "key": list(known),
            "vector": pa.array([v.astype(np.float32) for v in known.values()], pa.list_(pa.float32())),
        }
    )
    pq.write_table(table, path.with_suffix(".tmp"), compression="zstd")
    path.with_suffix(".tmp").replace(path)


def embed(texts: list[str], cache: Path, embedder) -> np.ndarray:
    """Unit vectors for ``texts``, computing only those missing from the model's cache file.

    Missing texts are embedded shortest first, so a batch is padded to similar lengths
    rather than to its longest member, and the cache is written after every chunk.
    """
    path = cache_path(cache, embedder.name)
    keys = [text_key(embedder.name, t) for t in texts]
    known: dict[str, np.ndarray] = {}
    if path.exists():
        table = pq.read_table(path)
        vectors = np.stack(table["vector"].to_numpy(zero_copy_only=False))
        known = dict(zip(table["key"].to_pylist(), vectors, strict=True))
    missing = {k: t for k, t in zip(keys, texts, strict=True) if k not in known}
    ordered = sorted(missing.items(), key=lambda item: (len(item[1]), item[0]))
    if ordered:
        print(f"  embedding {len(ordered):,} of {len(texts):,} texts with {embedder.name}", flush=True)
    for start in range(0, len(ordered), CHUNK):
        chunk = ordered[start : start + CHUNK]
        known.update(zip([k for k, _ in chunk], embedder([t for _, t in chunk]), strict=True))
        write_cache(path, known)
        print(f"  {min(start + CHUNK, len(ordered)):,} embedded", flush=True)
    matrix = np.stack([known[k] for k in keys]).astype(np.float32)
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)


def project(vectors: np.ndarray, extra: np.ndarray, seed: int = SEED) -> tuple[np.ndarray, np.ndarray]:
    """2D coordinates for ``vectors`` (UMAP, fixed seed), and ``extra`` placed onto that map.

    Coordinates are rescaled to [-1, 1] on the longer axis so every projection shares a frame.
    """
    if len(vectors) >= MIN_UMAP_POINTS:
        import umap

        reducer = umap.UMAP(n_components=2, random_state=seed, **UMAP)
        coords = reducer.fit_transform(vectors)
        placed = reducer.transform(extra) if len(extra) else np.zeros((0, 2))
    else:
        mean = vectors.mean(axis=0)
        _, _, axes = np.linalg.svd(vectors - mean, full_matrices=False)
        basis = np.zeros((vectors.shape[1], 2), dtype=np.float32)
        basis[:, : min(2, len(axes))] = axes[:2].T
        coords, placed = (vectors - mean) @ basis, (extra - mean) @ basis if len(extra) else np.zeros((0, 2))
    low, high = coords.min(axis=0), coords.max(axis=0)
    center, scale = (low + high) / 2, max(float((high - low).max()) / 2, 1e-9)
    return (coords - center) / scale, (placed - center) / scale


def cluster_count(n: int) -> int:
    """Clusters per projection: about one per 900 live terms, at least 2 and at most 60.

    >>> cluster_count(4), cluster_count(38000), cluster_count(4600)
    (2, 42, 5)
    """
    return max(2, min(60, round(n / 900))) if n > 2 else 1


def assign_clusters(coords: np.ndarray, seed: int = SEED) -> np.ndarray:
    """k-means on the map itself, so every cluster is one contiguous region of the picture."""
    from sklearn.cluster import KMeans

    k = cluster_count(len(coords))
    if k == 1:
        return np.zeros(len(coords), dtype=np.int32)
    return KMeans(n_clusters=k, random_state=seed, n_init=4).fit_predict(coords).astype(np.int32)


def name_cluster(members: list[str], closure: dict[str, list[str]], labels: dict[str, str]) -> list[str]:
    """Up to two terms that name a cluster: the members subsuming most other members.

    The first covers the most members; the second the most of those left uncovered, if
    that is at least a tenth of the cluster. Aspect roots name nothing: they subsume all.

    >>> closure = {"a": ["a"], "b": ["b", "a"], "c": ["c", "a"], "d": ["d"], "e": ["e", "d"]}
    >>> name_cluster(["a", "b", "c", "d", "e"], closure, {k: k for k in closure})
    ['a', 'd']
    >>> name_cluster(["GO:0008150", "x", "y"], {"x": ["x", "GO:0008150"], "y": ["y", "x"]}, {})
    ['x']
    """
    candidates = set(members) - set(ASPECT_ROOTS.values())
    covers = defaultdict(set)
    for member in members:
        for ancestor in closure.get(member, [member]):
            if ancestor in candidates:
                covers[ancestor].add(member)
    chosen, left = [], set(members)
    for _ in range(2):
        best = max(
            candidates & left,
            key=lambda t: (len(covers[t] & left), -len(labels[t] if t in labels else t), t),
            default=None,
        )
        if best is None or (chosen and len(covers[best] & left) < max(2, len(members) / 10)):
            break
        chosen.append(best)
        left -= covers[best]
    return chosen


def creation_dates(graphs: list[dict]) -> dict[str, str]:
    """GO-plus ``oboInOwl:creation_date`` by term, as YYYY-MM-DD.

    >>> creation_dates([{"nodes": [{"id": "http://purl.obolibrary.org/obo/GO_0000001",
    ...   "meta": {"basicPropertyValues": [{"pred": "http://www.geneontology.org/formats/oboInOwl#creation_date",
    ...   "val": "2013-09-16T11:50:41Z"}]}}]}])
    {'GO:0000001': '2013-09-16'}
    """
    prefix = "http://purl.obolibrary.org/obo/GO_"
    dates = {}
    for graph in graphs:
        for node in graph.get("nodes", []):
            if not node["id"].startswith(prefix):
                continue
            for value in (node.get("meta") or {}).get("basicPropertyValues", []):
                if value["pred"].endswith("#creation_date") and value["val"][:4].isdigit():
                    dates["GO:" + node["id"].removeprefix(prefix)] = value["val"][:10]
    return dates


def annotation_counts(db) -> list[tuple]:
    """Distinct non-NOT annotated genes per term, species and evidence class, direct and closure."""
    experimental = ", ".join(f"'{code}'" for code in EXPERIMENTAL)
    db.execute(f"""CREATE TEMP TABLE landscape_annotated AS
      SELECT DISTINCT gene_id, species, ontology_class_id AS term,
        CASE WHEN evidence_code IN ({experimental}) THEN 'exp'
             WHEN evidence_code = 'IEA' THEN 'iea' ELSE 'other' END AS ev
      FROM annotations WHERE NOT negation""")
    db.execute("""CREATE TEMP TABLE landscape_annotation_counts AS
      WITH direct AS (
        SELECT term, coalesce(species, '') AS species, ev, count(DISTINCT gene_id) AS n
        FROM landscape_annotated GROUP BY GROUPING SETS ((term, species, ev), (term, ev))
      ), closure AS (
        SELECT ancestor AS term, coalesce(species, '') AS species, ev, count(DISTINCT gene_id) AS n
        FROM landscape_annotated a JOIN terms t ON t.id = a.term,
          UNNEST(t.isa_partof_closure) AS u(ancestor)
        GROUP BY GROUPING SETS ((ancestor, species, ev), (ancestor, ev))
      )
      SELECT term, species, ev, n, false AS closed FROM direct
      UNION ALL SELECT term, species, ev, n, true FROM closure""")
    return db.execute("SELECT term, species, ev, closed, n FROM landscape_annotation_counts").fetchall()


def compute(build_path: Path, cache: Path, embedder=None, go_plus: Path | None = None) -> dict:
    """Write the landscape files into ``build_path`` and return the summary in landscape.json."""
    from amigo3.megamodels import model_index

    embedder = embedder or FastEmbedder()
    with open_build(build_path) as db:
        terms = (
            db.execute(
                """SELECT id, label, definition, aspect, synonyms, parent_ids, obsolete, isa_partof_closure
               FROM terms ORDER BY id"""
            )
            .to_arrow_table()
            .to_pylist()
        )
        species_taxa = dict(db.execute("SELECT taxon_id, key FROM species").fetchall())
        print("  counting annotations per term and species", flush=True)
        annotations = annotation_counts(db)
        # A review's species is its folder in ai-gene-review: genes/<species key or alias>/<gene>/.
        reviews = db.execute("""SELECT json_extract_string(e.entry_json, '$.term.id') AS term,
              coalesce(s.key, '') AS species, count(*) AS n
            FROM annotation_review_entries e LEFT JOIN species s
              ON split_part(e.path, '/', 2) = s.key OR list_contains(s.aliases, split_part(e.path, '/', 2))
            GROUP BY 1, 2""").fetchall()
        named = {
            table: dict(
                db.execute(
                    f"SELECT term, count(*) FROM (SELECT DISTINCT id, unnest(term_ids) AS term FROM {table}) GROUP BY 1"
                ).fetchall()
            )
            for table in ("projects", "modules")
        }
    labels = {t["id"]: t["label"] for t in terms}
    closure = {t["id"]: t["isa_partof_closure"] or [t["id"]] for t in terms}
    index = {t["id"]: i for i, t in enumerate(terms)}

    print(f"  embedding {len(terms):,} terms", flush=True)
    vectors = embed([term_text(t, labels) for t in terms], cache, embedder)
    live = np.array([not t["obsolete"] for t in terms])
    columns = {name: np.zeros(len(terms), dtype=np.float32) for name in ("x", "y", "ax", "ay")}
    cluster_ids = {
        "cluster": np.full(len(terms), -1, dtype=np.int32),
        "aspect_cluster": np.full(len(terms), -1, dtype=np.int32),
    }
    clusters = []
    aspects = np.array([t["aspect"] for t in terms])
    for projection in PROJECTIONS:
        scope = np.ones(len(terms), dtype=bool) if projection == "all" else aspects == projection
        fit, place = np.flatnonzero(scope & live), np.flatnonzero(scope & ~live)
        if not len(fit):
            continue
        print(f"  projecting {projection}: {len(fit):,} live, {len(place):,} obsolete", flush=True)
        coords, placed = project(vectors[fit], vectors[place])
        x, y, key = ("x", "y", "cluster") if projection == "all" else ("ax", "ay", "aspect_cluster")
        columns[x][fit], columns[y][fit] = coords[:, 0], coords[:, 1]
        columns[x][place], columns[y][place] = placed[:, 0], placed[:, 1]
        assigned = assign_clusters(coords)
        offset = len(clusters)
        cluster_ids[key][fit] = assigned + offset
        # An obsolete term belongs to the cluster of its nearest live neighbor on the map.
        if len(place):
            nearest = ((placed[:, None, :] - coords[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
            cluster_ids[key][place] = assigned[nearest] + offset
        for number in range(int(assigned.max()) + 1):
            members = [terms[i]["id"] for i in fit[assigned == number]]
            center = coords[assigned == number].mean(axis=0)
            naming = name_cluster(members, closure, labels)
            clusters.append(
                {
                    "id": offset + number,
                    "projection": projection,
                    "label": " / ".join(labels[t] for t in naming),
                    "naming_terms": naming,
                    "size": len(members),
                    "x": round(float(center[0]), 4),
                    "y": round(float(center[1]), 4),
                }
            )

    created = creation_dates(json.loads(go_plus.read_text())["graphs"]) if go_plus else {}
    pq.write_table(
        pa.table(
            {
                "id": [t["id"] for t in terms],
                "label": [t["label"] for t in terms],
                "aspect": [t["aspect"] for t in terms],
                "obsolete": [t["obsolete"] for t in terms],
                "created": [created.get(t["id"], "") for t in terms],
                **{name: values.round(5) for name, values in columns.items()},
                **cluster_ids,
                "projects": np.array([named["projects"].get(t["id"], 0) for t in terms], dtype=np.int32),
                "modules": np.array([named["modules"].get(t["id"], 0) for t in terms], dtype=np.int32),
            }
        ),
        build_path / "landscape.parquet",
        compression="zstd",
    )

    print("  counting GO-CAMs per term and species", flush=True)
    counts: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: dict.fromkeys(METRICS, 0))
    for term, species, ev, closed, n in annotations:
        if term in index:
            counts[term, species][ev + ("_closure" if closed else "")] = n
    for term, species, n in reviews:
        if term in index:
            for scope in {species, ""}:
                counts[term, scope]["reviews"] += n
                for ancestor in closure[term]:
                    counts[ancestor, scope]["reviews_closure"] += n
    models: dict[tuple[str, str], set] = defaultdict(set)
    models_closure: dict[tuple[str, str], set] = defaultdict(set)
    for activity in model_index(build_path).activities.values():
        species = species_taxa.get(activity["taxon"], "")
        # A complex can enable an activity: its GO term is then the enabler.
        slots = {activity["function"], activity["process"], activity["location"], activity["gene"]}
        for term in slots & index.keys():
            for scope in {species, ""}:
                models[term, scope].add(activity["model_id"])
                for ancestor in closure[term]:
                    models_closure[ancestor, scope].add(activity["model_id"])
    for scoped, value in models.items():
        counts[scoped]["gocams"] = len(value)
    for scoped, value in models_closure.items():
        counts[scoped]["gocams_closure"] = len(value)
    keys = sorted(counts)
    pq.write_table(
        pa.table(
            {
                "term": [k[0] for k in keys],
                "species": [k[1] for k in keys],
                **{m: np.array([counts[k][m] for k in keys], dtype=np.int32) for m in METRICS},
            }
        ),
        build_path / "landscape_counts.parquet",
        compression="zstd",
    )
    summary = {
        "model": embedder.name,
        "text_recipe": TEXT_RECIPE,
        "projection": {"method": "UMAP", "seed": SEED, **UMAP, "min_points": MIN_UMAP_POINTS},
        "clustering": {"method": "k-means on 2D coordinates", "seed": SEED},
        "experimental_codes": list(EXPERIMENTAL),
        "terms": len(terms),
        "live_terms": int(live.sum()),
        "clusters": clusters,
    }
    (build_path / "landscape.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


@dataclass(eq=False)
class Landscape:
    """The landscape of one build, held in memory for the page and its API."""

    meta: dict
    ids: list[str]
    labels: list[str]
    columns: dict[str, np.ndarray]
    counts: dict[str, dict[str, np.ndarray]]
    species: list[str]

    @classmethod
    def read(cls, path: Path) -> Landscape:
        table = pq.read_table(path / "landscape.parquet")
        ids, labels = table["id"].to_pylist(), table["label"].to_pylist()
        columns = {
            name: table[name].to_numpy(zero_copy_only=False)
            for name in table.column_names
            if name not in ("id", "label")
        }
        position = {t: i for i, t in enumerate(ids)}
        counts: dict[str, dict[str, np.ndarray]] = {}
        rows = pq.read_table(path / "landscape_counts.parquet")
        rows_term, rows_species = rows["term"].to_pylist(), rows["species"].to_pylist()
        metric_values = {m: rows[m].to_numpy() for m in METRICS}
        by_species = defaultdict(list)
        for row, (term, species) in enumerate(zip(rows_term, rows_species, strict=True)):
            by_species[species].append((position[term], row))
        for species, pairs in by_species.items():
            where, rows_at = np.array([p for p, _ in pairs]), np.array([r for _, r in pairs])
            counts[species] = {}
            for metric, values in metric_values.items():
                column = np.zeros(len(ids), dtype=np.int32)
                column[where] = values[rows_at]
                counts[species][metric] = column
        empty = {m: np.zeros(len(ids), dtype=np.int32) for m in METRICS}
        counts.setdefault("", empty)
        meta = json.loads((path / "landscape.json").read_text())
        return cls(meta, ids, labels, columns, counts, sorted(s for s in counts if s))

    def metrics(self, species: str = "") -> dict[str, np.ndarray]:
        if species not in self.counts:
            raise RequestError(f"Unknown species for the landscape: {species}")
        return self.counts[species]

    def scope(self, projection: str) -> np.ndarray:
        if projection not in PROJECTIONS:
            raise RequestError(f"Unknown projection: {projection}; use one of {', '.join(PROJECTIONS)}")
        live = ~self.columns["obsolete"]
        return live if projection == "all" else live & (self.columns["aspect"] == projection)

    def coords(self, projection: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        if projection == "all":
            return self.columns["x"], self.columns["y"], self.columns["cluster"]
        return self.columns["ax"], self.columns["ay"], self.columns["aspect_cluster"]

    def gap_weight(self, species: str = "") -> np.ndarray:
        """Experimentally annotated genes (direct) on terms no GO-CAM uses, even through a descendant."""
        m = self.metrics(species)
        return np.where(m["gocams_closure"] == 0, m["exp"], 0)

    def points_payload(self) -> bytes:
        """Every point's static columns, gzip-compressed JSON; overlays come per species."""
        return _points_payload(self)

    def overlay_payload(self, species: str) -> bytes:
        m = self.metrics(species)
        return gzip.compress(
            json.dumps(
                {"species": species, **{k: v.tolist() for k, v in m.items()}}, separators=(",", ":")
            ).encode()
        )

    def term_row(self, i: int, species: str, projection: str) -> dict:
        m = self.metrics(species)
        x, y, cluster = self.coords(projection)
        return {
            "id": self.ids[i],
            "label": self.labels[i],
            "aspect": str(self.columns["aspect"][i]),
            "obsolete": bool(self.columns["obsolete"][i]),
            "x": round(float(x[i]), 4),
            "y": round(float(y[i]), 4),
            "cluster": int(cluster[i]),
            **{metric: int(m[metric][i]) for metric in METRICS},
            "projects": int(self.columns["projects"][i]),
            "modules": int(self.columns["modules"][i]),
            "created": str(self.columns["created"][i]),
        }

    def summarize(self, members: np.ndarray, species: str) -> dict:
        """Coverage of a set of term positions."""
        m = self.metrics(species)
        exp = m["exp"][members]
        uncovered = m["gocams_closure"][members] == 0
        annotated = (m["exp"][members] + m["iea"][members] + m["other"][members]) > 0
        return {
            "terms": int(len(members)),
            "annotated_terms": int(annotated.sum()),
            "experimental_terms": int((exp > 0).sum()),
            "gocam_terms": int((m["gocams"][members] > 0).sum()),
            "experimental_annotations": int(exp.sum()),
            "experimental_annotations_without_gocam": int(exp[uncovered].sum()),
            "experimental_terms_without_gocam": int(((exp > 0) & uncovered).sum()),
            "gocam_coverage": round(1 - float(exp[uncovered].sum()) / float(exp.sum()), 3)
            if exp.sum()
            else None,
        }

    def top_gaps(self, members: np.ndarray, species: str, limit: int) -> list[dict]:
        """The terms of ``members`` with the most experimentally annotated genes and no GO-CAM."""
        m, weight = self.metrics(species), self.gap_weight(species)
        order = members[np.argsort(-weight[members], kind="stable")][:limit]
        return [
            {
                "id": self.ids[i],
                "label": self.labels[i],
                "exp": int(m["exp"][i]),
                "exp_closure": int(m["exp_closure"][i]),
            }
            for i in order
            if weight[i] > 0
        ]

    def describe(
        self,
        projection: str = "all",
        species: str = "",
        term: str | None = None,
        terms: list[str] | None = None,
        limit: int = 15,
    ) -> dict:
        """The page's JSON: clusters with coverage, the worst gaps, and an optional focus or selection."""
        self.metrics(species)
        scope = self.scope(projection)
        _, _, cluster = self.coords(projection)
        clusters = []
        for entry in self.meta["clusters"]:
            if entry["projection"] != projection:
                continue
            members = np.flatnonzero(scope & (cluster == entry["id"]))
            clusters.append({**entry, **self.summarize(members, species)})
        ranked = sorted(clusters, key=lambda c: -c["experimental_annotations_without_gocam"])
        gaps = [
            {
                "cluster": c["id"],
                "label": c["label"],
                "experimental_annotations_without_gocam": c["experimental_annotations_without_gocam"],
                "gocam_coverage": c["gocam_coverage"],
                "terms": self.top_gaps(np.flatnonzero(scope & (cluster == c["id"])), species, 5),
            }
            for c in ranked[:limit]
            if c["experimental_annotations_without_gocam"]
        ]
        result = {
            "projection": projection,
            "projections": PROJECTIONS,
            "species": species,
            "species_options": self.species,
            "method": {k: v for k, v in self.meta.items() if k != "clusters"},
            "totals": self.summarize(np.flatnonzero(scope), species),
            "gaps": gaps,
            "gap_terms": self.top_gaps(np.flatnonzero(scope), species, limit),
            "clusters": clusters,
        }
        if term:
            result["focus"] = self.focus(term, projection, species)
        if terms:
            positions = {t: i for i, t in enumerate(self.ids)}
            members = np.array(sorted({positions[t] for t in terms if t in positions}), dtype=np.int64)
            result["selection"] = {
                **self.summarize(members, species),
                "unknown": [t for t in terms if t not in positions][:20],
                "gap_terms": self.top_gaps(members, species, limit),
            }
        return result

    def focus(self, term: str, projection: str, species: str, neighbors: int = 12) -> dict:
        """A term's place on the map: its cluster and nearest terms on the same projection."""
        if term not in self.ids:
            raise RequestError(f"Not a GO term in this build: {term}")
        i = self.ids.index(term)
        if projection != "all" and self.columns["aspect"][i] != projection:
            projection = str(self.columns["aspect"][i])
        x, y, cluster = self.coords(projection)
        scope = np.flatnonzero(self.scope(projection))
        distance = (x[scope] - x[i]) ** 2 + (y[scope] - y[i]) ** 2
        nearest = [int(j) for j in scope[np.argsort(distance)] if j != i][:neighbors]
        label = next((c["label"] for c in self.meta["clusters"] if c["id"] == int(cluster[i])), "")
        return {
            **self.term_row(i, species, projection),
            "projection": projection,
            "cluster_label": label,
            "neighbors": [self.term_row(j, species, projection) for j in nearest],
        }


@lru_cache(maxsize=2)
def _points_payload(landscape: Landscape) -> bytes:
    c = landscape.columns
    body = {
        "ids": landscape.ids,
        "labels": landscape.labels,
        "aspect": "".join(c["aspect"].tolist()),
        "obsolete": [i for i, v in enumerate(c["obsolete"]) if v],
        "created": [int(v[:4]) if v else 0 for v in c["created"].tolist()],
        **{k: [round(float(v), 4) for v in c[k]] for k in ("x", "y", "ax", "ay")},
        **{k: c[k].tolist() for k in ("cluster", "aspect_cluster", "projects", "modules")},
        "clusters": landscape.meta["clusters"],
    }
    return gzip.compress(json.dumps(body, separators=(",", ":")).encode())


@lru_cache(maxsize=2)
def landscape(path: Path) -> Landscape | None:
    """The landscape of an immutable build, or None if ``amigo3 landscape`` was not run for it."""
    if not (path / "landscape.json").exists():
        return None
    return Landscape.read(path)

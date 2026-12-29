"""Short, shareable query IDs: content hashes of normalized parameters, kept in a persistent store.

An ID names *what was asked*, not where it ran: the build that computes a result is
reported beside the ID (``build_id``), so the same query keeps one ID across releases.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict, defaultdict, deque
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from amigo3.enrichment import OPTIONAL_PARAMETERS, EnrichmentRequest, applicable_parameters
from amigo3.errors import RequestError
from amigo3.sequences import normalize_sequences, parse_fasta

MAX_PARAMS_BYTES = 64_000
MAX_ROWS = 200_000
# Compressed results kept in memory; one is typically well under a megabyte.
MAX_CACHE_BYTES = 64 * 2**20
# Per client address, new IDs within the window; repeats of a stored query are free.
NEW_IDS_PER_WINDOW, WINDOW_SECONDS = 120, 600
# Request fields that are not part of what was asked.
NOT_QUERY = {"view", "max_results"}
# URL parameter -> EnrichmentRequest field, as the enrichment page writes them.
ENRICHMENT_URL = {
    "species": "species",
    "target": "target",
    "method": "method",
    "aspect": "aspect",
    "evidence": "evidence",
    "min": "min_term_size",
    "max": "max_term_size",
    "network_taxon": "network_taxon",
    "network_alternative": "network_alternative",
    "network_permutations": "network_permutations",
    "network_seed": "network_seed",
}
ENRICHMENT_FLAGS = ("exclude_anti_slim", "exclude_review_flagged")
LISTS = ("genes", "background")
KINDS = {"enrichment": "/enrichment/q/{id}", "sequences": "/sequences/q/{id}"}


def split_list(value: str) -> list[str]:
    """Split a pasted list on commas, whitespace and semicolons, as the page does.

    >>> split_list("ABL1, AURKA;\\nmyc  ")
    ['ABL1', 'AURKA', 'myc']
    >>> split_list("ABL1\\tMYC\\r\\nTP53")
    ['ABL1', 'MYC', 'TP53']
    """
    return [token for token in re.split(r"[\s,;]+", value) if token]


def unique_sorted(values: list[str]) -> list[str]:
    """Order and case do not change an enrichment: keep each identifier once, sorted.

    Of spellings that differ only in case, the first in code-point order is kept, so
    the result does not depend on input order.

    >>> unique_sorted(["myc", "ABL1", "MYC", " aurka "])
    ['ABL1', 'aurka', 'MYC']
    """
    chosen: dict[str, str] = {}
    for value in (v.strip() for v in values):
        if value:
            key = value.upper()
            chosen[key] = min(chosen.get(key, value), value)
    return sorted(chosen.values(), key=lambda v: (v.upper(), v))


def normalize(kind: str, params: dict) -> dict:
    """Validated parameters without defaults or display settings, lists deduplicated and sorted.

    >>> normalize("enrichment", {"genes": ["MYC", "ABL1", "myc"], "species": "human", "aspect": "P", "view": "x"})
    {'genes': ['ABL1', 'MYC'], 'species': 'human'}

    Sequence runs keep their order and labels (a label is the user's own text, so it
    is part of what was asked); pasted FASTA is parsed into labelled sequences.

    >>> normalize("sequences", {"fasta": ">a\\nmkv*"})
    {'sequences': [{'label': 'a', 'sequence': 'MKV'}]}
    >>> normalize("sequences", {"sequences": [{"label": "a", "sequence": "MKV"}]})
    {'sequences': [{'label': 'a', 'sequence': 'MKV'}]}
    >>> normalize("sequences", {"fasta": ">a\\nmkv", "blast": True})
    {'sequences': [{'label': 'a', 'sequence': 'MKV'}], 'blast': True}
    """
    if kind == "sequences":
        if "fasta" in params:
            values = {"sequences": parse_fasta(params["fasta"])}
        else:
            values = {"sequences": normalize_sequences(params.get("sequences") or [])}
        # Optional searches are named only when asked for, so earlier run IDs are unchanged.
        return values | ({"blast": True} if params.get("blast") else {})
    if kind != "enrichment":
        raise RequestError(f"Unknown query kind {kind!r}; known: {', '.join(KINDS)}")
    request = EnrichmentRequest.model_validate(params)
    values = request.model_dump(exclude_defaults=True, exclude=NOT_QUERY)
    for key in LISTS:
        if values.get(key) is not None:
            values[key] = unique_sorted(values[key])
    return values


def query_id(kind: str, params: dict) -> str:
    """A 20-character base32 name (100 bits) for normalized parameters.

    >>> a = query_id("enrichment", normalize("enrichment", {"genes": ["ABL1", "MYC"], "species": "human"}))
    >>> a == query_id("enrichment", normalize("enrichment", {"species": "human", "genes": ["MYC", "ABL1", "MYC"]}))
    True
    >>> len(a), a.isalnum()
    (20, True)
    """
    canonical = json.dumps({"kind": kind, "params": params}, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).digest()
    return base64.b32encode(digest).decode().lower()[:20]


def enrichment_params_from_url(query: dict[str, str]) -> dict | None:
    """The enrichment request a long /enrichment?genes=... link runs, or None for a prefill link.

    >>> enrichment_params_from_url({"genes": "ABL1,MYC", "species": "human", "min": "3", "fdr": "0.01"})
    {'genes': ['ABL1', 'MYC'], 'species': 'human', 'min_term_size': '3'}
    >>> enrichment_params_from_url({"genes": "ABL1", "species": "human", "run": "0"}) is None
    True
    >>> enrichment_params_from_url({"genes": "A", "species": "human", "target": "gocam", "aspect": "F"})
    {'genes': ['A'], 'species': 'human', 'target': 'gocam'}
    """
    if not query.get("genes") or query.get("run") == "0":
        return None
    params = {"genes": split_list(query["genes"])}
    params |= {field: query[key] for key, field in ENRICHMENT_URL.items() if query.get(key)}
    params |= {flag: True for flag in ENRICHMENT_FLAGS if query.get(flag) == "1"}
    if query.get("background"):
        params["background"] = split_list(query["background"])
    # Older links may carry controls their target and method do not use; the page drops them too.
    method = params.get("method", "hypergeometric")
    target = params.get("target", "neighborhood" if method == "neighborhood" else "go")
    used = applicable_parameters(target, method)
    return {k: v for k, v in params.items() if k not in OPTIONAL_PARAMETERS or k in used}


VIEW_PARAMS = (
    "fdr", "show_all", "result_view", "graph_term", "network_context", "overview_top",
    "overview_min_study", "overview_rank", "overview_fdr", "geneset", "view",
)  # fmt: skip


class QueryStore:
    """Persistent SQLite store of normalized queries, keyed by content hash."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.recent = defaultdict(deque)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS queries (id TEXT PRIMARY KEY, kind TEXT NOT NULL, "
                "params TEXT NOT NULL, created_build TEXT, created_at REAL NOT NULL, used_at REAL NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS queries_used ON queries(used_at)")

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def put(self, kind: str, params: dict, build_id: str | None, client: str = "") -> dict:
        """Store a query (idempotent) and return its record, with the build that first stored it."""
        values = normalize(kind, params)
        encoded = json.dumps(values, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode()) > MAX_PARAMS_BYTES:
            raise RequestError(f"Query parameters exceed {MAX_PARAMS_BYTES // 1000} KB")
        identifier, now = query_id(kind, values), time.time()
        with closing(self.connect()) as db, db:
            if db.execute("UPDATE queries SET used_at=? WHERE id=?", (now, identifier)).rowcount == 0:
                self.admit(client, now)
                db.execute(
                    "INSERT INTO queries VALUES (?,?,?,?,?,?)",
                    (identifier, kind, encoded, build_id, now, now),
                )
                excess = db.execute("SELECT count(*) FROM queries").fetchone()[0] - MAX_ROWS
                if excess > 0:  # Forget the longest-unused tenth beyond the cap.
                    db.execute(
                        "DELETE FROM queries WHERE id IN (SELECT id FROM queries ORDER BY used_at LIMIT ?)",
                        (excess + MAX_ROWS // 10,),
                    )
            else:
                build_id = db.execute(
                    "SELECT created_build FROM queries WHERE id=?", (identifier,)
                ).fetchone()[0]
        return self.record(identifier, kind, values, build_id)

    def admit(self, client: str, now: float):
        # Addresses with nothing left in the window are forgotten, so the table stays small.
        for address in [a for a, times in self.recent.items() if times[-1] < now - WINDOW_SECONDS]:
            del self.recent[address]
        recent = self.recent[client]
        while recent and recent[0] < now - WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= NEW_IDS_PER_WINDOW:
            raise PermissionError("Too many new queries from this address; try again in a few minutes")
        recent.append(now)

    def get(self, identifier: str) -> dict | None:
        with closing(self.connect()) as db, db:
            row = db.execute(
                "SELECT kind, params, created_build FROM queries WHERE id=?", (identifier,)
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE queries SET used_at=? WHERE id=?", (time.time(), identifier))
        return self.record(identifier, row[0], json.loads(row[1]), row[2])

    @staticmethod
    def record(identifier, kind, params, build_id):
        return {
            "id": identifier,
            "kind": kind,
            "url": KINDS[kind].format(id=identifier),
            "params": params,
            "created_build": build_id,
        }


class ResultCache:
    """Computed results of stored queries, the least recently used dropped beyond a size limit.

    A result is fixed for a query and a build, so its key names both. Results are held as
    compressed JSON: a large one takes a few megabytes rather than hundreds as Python
    objects, and every reader gets its own copy, whatever thread it runs in.
    """

    def __init__(self, max_bytes: int = MAX_CACHE_BYTES):
        self.max_bytes, self.size = max_bytes, 0
        self.entries: OrderedDict[tuple, bytes] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key: tuple, compute: Callable[[], dict]) -> dict:
        """The stored result, else a computed one; two first readers at once may both compute it."""
        with self.lock:
            packed = self.entries.get(key)
            if packed is not None:
                self.entries.move_to_end(key)
        if packed is not None:
            return json.loads(zlib.decompress(packed))
        result = compute()
        packed = zlib.compress(json.dumps(result).encode(), 1)
        with self.lock:
            if key not in self.entries and len(packed) <= self.max_bytes:
                self.entries[key] = packed
                self.size += len(packed)
                while self.size > self.max_bytes:
                    self.size -= len(self.entries.popitem(last=False)[1])
        return result

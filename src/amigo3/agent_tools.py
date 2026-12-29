"""Structured reads for research agents, answered by the AmiGO app itself.

``amigo_get`` fetches the JSON twin of any AmiGO page or a stored query ID, so an agent
never parses HTML or long query strings. The digests (enrichment themes, gene review
summaries) answer the standard questions in one call each. Requests go to an in-process
app on the same build and query store, with every feature visible and no login.
"""

from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from urllib.parse import urlsplit

QUERY_ID = re.compile(r"[a-z2-7]{20}")
# Under 20k tokens of compact JSON: within what agents read from one tool call.
MAX_BYTES = 48_000


def trim_json(value, limit: int):
    """Halve the longest list (most items), else clip the longest text, until the JSON fits.

    The longest lists are usually row collections (terms, annotations); the few items
    a caller asked for (say, twelve genes) are cut last. Cuts are listed under
    ``trimmed`` so the reader knows the result is partial.

    >>> out = trim_json({"id": "X", "rows": list(range(100)), "note": "n"}, 120)
    >>> len(out["rows"]) < 100, out["trimmed"]
    (True, {'rows': 'list shortened from 100 items'})
    >>> genes = [{"gene": g, "changes": ["x" * 20] * 30} for g in "ABC"]
    >>> out = trim_json({"reviews": genes}, 1200)
    >>> len(out["reviews"]), out["trimmed"]
    (3, {'reviews[].changes': 'list shortened from 30 items'})
    >>> trim_json({"a": 1}, 100)
    {'a': 1}
    """
    if len(json.dumps(value, default=str).encode()) <= limit:
        return value
    value = json.loads(json.dumps(value, default=str))
    trimmed = {}
    root = value if isinstance(value, dict) else {"value": value}
    for _ in range(400):
        best = None

        def visit(node, path):
            nonlocal best
            items = node.items() if isinstance(node, dict) else enumerate(node)
            for key, child in items:
                if node is root and key == "trimmed":
                    continue
                at = f"{path}.{key}" if path else str(key)
                # Ties go to the more deeply nested list, so a record's rows are cut before records.
                depth = at.count(".")
                if isinstance(child, list) and len(child) > 1:
                    rank = (1, len(child), depth, len(json.dumps(child)))
                elif isinstance(child, str) and len(child) > 200:
                    rank = (0, len(child), depth, 0)
                else:
                    rank = None
                if rank and (best is None or rank > best[3]):
                    best = (node, key, at, rank)
                if isinstance(child, (dict, list)):
                    visit(child, at)

        visit(root, "")
        if best is None:
            break
        node, key, at, _ = best
        child = node[key]
        label = re.sub(r"\.\d+(?=\.|$)", "[]", at)
        trimmed.setdefault(
            label, f"list shortened from {len(child)} items" if isinstance(child, list) else "text shortened"
        )
        node[key] = (
            child[: (len(child) + 1) // 2] if isinstance(child, list) else child[: len(child) // 2] + " …"
        )
        root["trimmed"] = trimmed
        if len(json.dumps(root).encode()) <= limit:
            break
    return root


class AgentTools:
    def __init__(self, build_path: Path, state_dir: Path | None = None):
        from fastapi.testclient import TestClient

        from amigo3.api import create_app

        build_path = build_path.resolve()
        app = create_app(
            build_path.parent.parent,
            "duckdb",
            auth_config=False,
            profile="go_central",
            build_id=build_path.name,
            state_dir=state_dir,
            hosted_chat=False,
        )
        self.client = TestClient(app, base_url="http://amigo.internal", raise_server_exceptions=False)
        # Every chat shares this client: a view chosen by one ?profile= link must not reach the others.
        self.client.cookies.jar.set_policy(DefaultCookiePolicy(allowed_domains=[]))

    def fetch(self, path: str, params: dict | None = None) -> dict:
        response = self.client.get(path, params=params, headers={"accept": "application/json"})
        if response.status_code != 200 or not response.headers.get("content-type", "").startswith(
            "application/json"
        ):
            detail = (
                response.json().get("detail") if "json" in response.headers.get("content-type", "") else None
            )
            raise ValueError(f"{path}: {detail or response.status_code}")
        return response.json()

    @staticmethod
    def path_of(url_or_id: str) -> str:
        """An AmiGO path (with query) for a page URL, a path, or a query ID.

        >>> AgentTools.path_of("abcdefghijklmnopqrst"), AgentTools.path_of("https://amigo.example.org/genes/X?a=1")
        ('/enrichment/q/abcdefghijklmnopqrst', '/genes/X?a=1')
        """
        url_or_id = url_or_id.strip()
        if QUERY_ID.fullmatch(url_or_id):
            return "/enrichment/q/" + url_or_id
        parts = urlsplit(url_or_id)
        if not parts.path.startswith("/"):
            raise ValueError("Give an AmiGO page URL or path (starting with /), or a query ID")
        return parts.path + ("?" + parts.query if parts.query else "")

    def get(self, url_or_id: str, limit: int = MAX_BYTES) -> dict:
        path = self.path_of(url_or_id)
        return {"url": path, **trim_json(self.fetch(path), limit)}

    def query_of(self, query: str) -> str:
        """The stored query ID for a query ID or an enrichment link (long or short)."""
        path = self.path_of(query)
        if match := re.fullmatch(r"/enrichment/q/([a-z2-7]{20})(\?.*)?", path):
            return match[1]
        if path.startswith("/enrichment?"):
            return self.fetch(path)["query"]["id"]
        raise ValueError("Give an enrichment query ID or link")

    def enrichment_themes(
        self, query: str, threshold: float = 0.05, terms: list[str] | None = None, limit: int = MAX_BYTES
    ) -> dict:
        identifier = self.query_of(query)
        params = {"threshold": threshold, "terms": ",".join(terms or [])}
        return trim_json(self.fetch(f"/api/queries/{identifier}/themes", params), limit)

    def gene_reviews(self, genes: list[str], species: str | None = None, limit: int = MAX_BYTES) -> dict:
        params = {"genes": ",".join(genes), **({"species": species} if species else {})}
        return trim_json(self.fetch("/api/gene-reviews", params), limit)

    def annotate_sequences(
        self, fasta: str, blast: bool = False, wait_seconds: float = 0, limit: int = MAX_BYTES
    ) -> dict:
        """Store a sequence run, as the Sequences page does, and return its JSON twin and URL.

        New sequences are searched by the server's job runner; with ``wait_seconds`` this
        waits (up to two minutes) for them, else a pending run is re-read later with amigo_get.
        """
        params = {"fasta": fasta, **({"blast": True} if blast else {})}
        response = self.client.post("/api/queries", json={"kind": "sequences", "params": params})
        if response.status_code != 200:
            raise ValueError(f"Sequences: {response.json().get('detail') or response.status_code}")
        url = response.json()["url"]
        deadline = time.monotonic() + min(max(wait_seconds, 0), MAX_WAIT_SECONDS)
        while True:
            result = self.fetch(url)
            if result["complete"] or time.monotonic() >= deadline:
                break
            time.sleep(WAIT_POLL_SECONDS)
        return {"url": url, **trim_json(result, limit)}

    def landscape_coverage(
        self,
        aspect: str = "all",
        species: str | None = None,
        term: str | None = None,
        terms: list[str] | None = None,
        limit: int = MAX_BYTES,
    ) -> dict:
        params = {"projection": aspect, "species": species or "", "limit": 15}
        if term:
            params["term"] = term
        if terms:
            params["terms"] = ",".join(terms)
        result = self.fetch("/api/landscape", params)
        # The cluster list is the map's legend; the gaps already rank the clusters that matter.
        result.pop("clusters", None)
        result.pop("overlays", None)
        return trim_json(result, limit)


MAX_WAIT_SECONDS, WAIT_POLL_SECONDS = 120, 5


@lru_cache(maxsize=4)
def agent_tools(build_path: Path, state_dir: Path | None = None) -> AgentTools:
    """One in-process app per build and store, shared by a process's sessions."""
    return AgentTools(build_path, state_dir)


GET_DESCRIPTION = (
    "Fetch the JSON behind any AmiGO page, by URL or path, or a stored query ID (20 letters/digits): "
    "/genes/{id}, /terms/{id}, /gocams/{id}, /modules/{id}, /references/{id}, /reports/{id}, "
    "/enrichment/q/{query_id} (computed results), /?collection=genes&q=... (search). Large results are trimmed "
    "and say so under 'trimmed'."
)
THEMES_DESCRIPTION = (
    "Interpret an enrichment run by query ID or link: passing terms grouped into themes of redundant terms "
    "(leading term, member terms with p/FDR), driver genes per theme, study genes no passing term explains, and "
    "flags for very general terms or terms resting on 1-2 genes, and the unexplained genes' own annotations. "
    "terms: optional GO IDs (e.g. curated expected terms) to report with rank, p/FDR, theme and genes. "
    "MGSA terms pass on posterior >= 1 - threshold, rank by it and include it; same_genes_as names the term a "
    "requested one was merged into. "
    "Use this first for enrichment questions."
)
LANDSCAPE_DESCRIPTION = (
    "Coverage of the GO landscape (all GO terms on a 2D text-embedding map, page /landscape). Without term or "
    "terms: coverage totals and the largest GO-CAM gaps, i.e. map clusters ranked by experimentally annotated "
    "genes on terms that no GO-CAM uses (directly or through a descendant), with their top uncovered terms. "
    "term (a GO ID): its cluster, annotation/GO-CAM/review counts and nearest terms on the map. terms (GO IDs): "
    "coverage of that set. aspect: all (default), F, P or C. species: a species key such as human or pombe; "
    "omit for all species."
)
REVIEWS_DESCRIPTION = (
    "AI gene review summaries for up to 25 genes (IDs or symbols; give species for ambiguous symbols): "
    "description, core functions with GO terms, counts of annotation actions, each non-accepted annotation "
    "with action and reason, and proposed new terms."
)
SEQUENCES_DESCRIPTION = (
    "Annotate protein sequences (FASTA, or one bare sequence; up to 10) the way AmiGO's Sequences page does, "
    "returning that page's JSON and its short URL (/sequences/q/{id}; give it to the user). A protein already in "
    "UniProtKB is matched exactly (its loaded gene, PANTHER subfamily, PAN-GO and InterPro2GO terms). A new one is "
    "searched with InterProScan at EMBL-EBI: PANTHER subfamily and TreeGrafter graft node, whose PAN-GO terms it "
    "inherits, and InterPro domains; blast=true also finds the nearest Swiss-Prot proteins. Each term has evidence "
    "(pango.basis: exact, graft, subfamily, family; interpro2go) and confidence (high, medium, low). Searches take "
    "minutes: complete=false means status 'pending' sequences; pass wait_seconds (max 120) or re-read the URL "
    "later with amigo_get. methods says whether searches are available on this server."
)

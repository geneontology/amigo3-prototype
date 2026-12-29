"""JSON twins: every HTML page answers with its data at the same URL.

A request asks for the twin with ``Accept: application/json`` (and not ``text/html``) or
``?format=json``. The middleware rewrites the request to the API route the page itself
calls, so the twin has the same data, access checks and view profile as the page.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode

RESOURCE_API = ("terms", "cell_types", "chemicals", "reactions")
RESOURCE_COLLECTIONS = ("gocams", "modules", "rules", "go_rules", "families")
STATIC_PAGES = {"/help/network-enrichment": "network-enrichment-help.html"}
# Most specific first; each maps a page path to its API path.
ROUTES = [
    (re.compile(r"/(?:enrichment|sequences)/q/([a-z2-7]{20})"), lambda m, q: f"/api/queries/{m[1]}/result"),
    (
        re.compile(r"/enrichment"),
        lambda m, q: "/api/enrichment/link" if q.get("genes") else "/api/enrichment",
    ),
    (re.compile(r"/genes/(.+)"), lambda m, q: f"/api/genes/{m[1]}"),
    (re.compile(rf"/({'|'.join(RESOURCE_API)})/(.+)"), lambda m, q: f"/api/{m[1]}/{m[2]}"),
    (re.compile(rf"/({'|'.join(RESOURCE_COLLECTIONS)})/(.+)"), lambda m, q: f"/api/resources/{m[1]}/{m[2]}"),
    (re.compile(r"/(projects|reports|references)/(.+)"), lambda m, q: f"/api/{m[1]}/{m[2]}"),
    (re.compile("|".join(map(re.escape, STATIC_PAGES))), lambda m, q: "/api/static-page" + m[0]),
    (re.compile(r"/help/?"), lambda m, q: "/api/help"),
    (re.compile(r"/help/([\w.-]+)"), lambda m, q: f"/api/help/{m[1]}"),
    (re.compile(r"/(megamodels|predictions|sequences|landscape)"), lambda m, q: f"/api/{m[1]}"),
    (re.compile(r"/chat"), lambda m, q: "/api/chat/config"),
    (re.compile(r"/(index\.html)?"), lambda m, q: "/api/search"),
]


def twin_path(path: str, query: dict[str, str]) -> str | None:
    """The API path holding a page's data, or None if ``path`` is not a page.

    >>> twin_path("/genes/HGNC:1100", {})
    '/api/genes/HGNC:1100'
    >>> twin_path("/modules/MODULE:1", {}), twin_path("/terms/GO:0007049", {})
    ('/api/resources/modules/MODULE:1', '/api/terms/GO:0007049')
    >>> twin_path("/enrichment", {"genes": "A,B"}), twin_path("/enrichment", {})
    ('/api/enrichment/link', '/api/enrichment')
    >>> twin_path("/", {"q": "kinase"}), twin_path("/api/genes/X", {}), twin_path("/app.js", {})
    ('/api/search', None, None)
    """
    for pattern, target in ROUTES:
        if match := pattern.fullmatch(path):
            return target(match, query)
    return None


def wants_json(headers: dict[str, str], query: dict[str, str]) -> bool:
    """
    >>> wants_json({"accept": "application/json"}, {}), wants_json({"accept": "text/html,*/*"}, {})
    (True, False)
    >>> wants_json({"accept": "text/html"}, {"format": "json"})
    True
    """
    if query.get("format") == "json":
        return True
    accept = headers.get("accept", "")
    return "application/json" in accept and "text/html" not in accept


def twin_href(path: str, query_string: str) -> str:
    """The ``?format=json`` link a page advertises for its twin."""
    pairs = [(k, v) for k, v in parse_qsl(query_string, keep_blank_values=True) if k != "format"]
    return quote(path, safe="/:@!$&'()*+,;=-._~") + "?" + urlencode([*pairs, ("format", "json")])


class TwinMiddleware:
    """Route twin requests for pages to their API paths, and mark page responses ``Vary: Accept``."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"GET", "HEAD"}:
            return await self.app(scope, receive, send)
        query = dict(parse_qsl(scope["query_string"].decode("latin-1"), keep_blank_values=True))
        target = twin_path(scope["path"], query)
        if target is None:
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if wants_json(headers, query):
            pairs = [(k, v) for k, v in query.items() if k != "format"]
            scope = {
                **scope,
                "path": target,
                "raw_path": quote(target).encode(),
                "query_string": urlencode(pairs).encode(),
            }

        async def vary(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), (b"vary", b"Accept")]}
            await send(message)

        await self.app(scope, receive, vary)


class TextOnly(HTMLParser):
    """Visible text of a static page, without scripts, styles or navigation."""

    SKIP = {"script", "style", "nav", "head"}

    def __init__(self):
        super().__init__()
        self.depth, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        self.depth += tag in self.SKIP

    def handle_endtag(self, tag):
        self.depth -= tag in self.SKIP

    def handle_data(self, data):
        if not self.depth and data.strip():
            self.parts.append(data.strip())


def static_page(root: Path, path: str) -> dict | None:
    """Title and text of a static explanatory page."""
    name = STATIC_PAGES.get(path)
    if name is None:
        return None
    html = (root / name).read_text()
    parser = TextOnly()
    parser.feed(html)
    title = re.search(r"<title>([^<]*)</title>", html)
    return {
        "path": path,
        "title": title[1].split(" · ")[0] if title else path,
        "text": "\n".join(parser.parts),
    }

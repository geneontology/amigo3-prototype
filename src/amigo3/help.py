"""In-app help: the repository's Markdown docs, and its curated exemplars.

The docs stay ordinary GitHub Markdown. Rendering them here keeps GitHub's
heading anchors, so ``reactions.md#api-and-queries`` works in both places, and
rewrites links for the browser:

- another doc (``megamodels.md``, ``docs/species.md``) opens its help page;
- a file under ``docs/`` (screenshots, data) is served from ``/help/assets/``;
- other repository files (source, fixtures) open on GitHub;
- ``http://127.0.0.1:8030/...`` and other local-server links become same-origin;
- record identifiers (``GO:0006281``, ``RHEA:23260``, ``gomodel:…``) link to their
  pages, as plain text or as a whole code span.

``docs/exemplars.yaml`` names records that show features off well. Help pages,
the search page and record pages all read it, so a good demo ID is written once.
"""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote, urlencode, urlsplit, urlunsplit

import yaml
from markdown_it import MarkdownIt
from markdown_it.token import Token
from pydantic import BaseModel, ConfigDict, Field, model_validator

REPOSITORY = "https://github.com/cmungall/amigo3"
BRANCH = "main"
PACKAGE = Path(__file__).resolve().parent
# A wheel carries docs/ and README.md inside the package; a checkout has them at its root.
DOCS = PACKAGE / "docs" if (PACKAGE / "docs").is_dir() else PACKAGE.parents[1] / "docs"
README = PACKAGE / "README.md" if (PACKAGE / "README.md").is_file() else PACKAGE.parents[1] / "README.md"
EXEMPLARS = DOCS / "exemplars.yaml"
INDEX = "README.md"  # docs/README.md: GitHub shows it for the folder; the app shows it at /help.
README_SLUG = "readme"  # The project README, at /help/readme.
ANALYSES = "analyses"  # Exemplar group for views that are not one collection's records or searches.
# Repository files with a page of their own in the app.
IN_APP = {
    "docs/exemplars.yaml": "/help/exemplars",
    "src/amigo3/web/network-enrichment-help.html": "/help/network-enrichment",
}
ASSET_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".tsv": "text/tab-separated-values",
    ".csv": "text/csv",
    ".txt": "text/plain",
}
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Identifier shapes that have a page in this app. Matched whole, never inside a word or a path.
LINKABLE = [
    (re.compile(pattern), collection)
    for pattern, collection in (
        (r"GO:\d{7}", "terms"),
        (r"RHEA:\d+", "reactions"),
        (r"CHEBI:\d+", "chemicals"),
        (r"CL:\d{7}", "cell_types"),
        (r"gomodel:[0-9a-f]{16}", "gocams"),
        (r"MODULE:[A-Za-z0-9_]{3,}", "modules"),
        (r"(?:PANTHER:)?PTHR\d{5}", "families"),
        (r"GORULE:\d{7}", "go_rules"),
        (r"RULE:[A-Z]+\d+", "rules"),
        (r"PROJECT:[A-Z0-9_]+", "projects"),
        (r"(?:HGNC:\d+|UniProtKB:[A-Z0-9]{6,10}|PomBase:SP[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)", "genes"),
    )
]
CURIE = re.compile(r"(?<![\w:/.#-])(" + "|".join(p.pattern for p, _ in LINKABLE) + r")(?![\w:/-])")


def record_href(collection: str, identifier: str) -> str:
    """The browser page of a record.

    >>> record_href("terms", "GO:0006281")
    '/terms/GO%3A0006281'
    >>> record_href("families", "PTHR11863")
    '/families/PANTHER%3APTHR11863'
    """
    if collection == "families" and identifier.startswith("PTHR"):
        identifier = "PANTHER:" + identifier
    return f"/{collection}/{quote(identifier, safe='')}"


def identifier_href(identifier: str) -> str | None:
    for pattern, collection in LINKABLE:
        if pattern.fullmatch(identifier):
            return record_href(collection, identifier)
    return None


class Slugger:
    """GitHub's heading anchors (github-slugger), including -1, -2 for repeats.

    >>> s = Slugger()
    >>> s.slug("Taxon constraints (GORULE:0000013)"), s.slug("PANTHER’s “trees” — BMP9 & Wnt")
    ('taxon-constraints-gorule0000013', 'panthers-trees--bmp9--wnt')
    >>> s.slug("API"), s.slug("API"), s.slug("API-1"), s.slug("API")
    ('api', 'api-1', 'api-1-1', 'api-2')
    """

    def __init__(self):
        self.occurrences: dict[str, int] = {}

    def slug(self, text: str) -> str:
        result = original = re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")
        while result in self.occurrences:
            self.occurrences[original] += 1
            result = f"{original}-{self.occurrences[original]}"
        self.occurrences[result] = 0
        return result


def page_for(path: str) -> str | None:
    """The help slug of a repository Markdown path, or None if it is not a help page."""
    if path == "README.md":
        return README_SLUG
    if path == "docs":
        return ""
    directory, name = posixpath.split(path)
    if directory != "docs" or not name.endswith(".md"):
        return None
    return "" if name == INDEX else name[:-3]


def rewrite_url(target: str, source: str, image: bool = False) -> str:
    """Point a link from repository document ``source`` at its in-app equivalent.

    >>> rewrite_url("megamodels.md#cross-model-connections", "docs/reactions.md")
    '/help/megamodels#cross-model-connections'
    >>> rewrite_url("docs/species.md", "README.md"), rewrite_url("../README.md", "docs/README.md")
    ('/help/species', '/help/readme')
    >>> rewrite_url("README.md#tour", "docs/species.md"), rewrite_url("docs/", "README.md")
    ('/help#tour', '/help')
    >>> rewrite_url("images/reaction.png", "docs/reactions.md", image=True)
    '/help/assets/images/reaction.png'
    >>> rewrite_url("../scripts/showcase.py", "docs/verification.md")
    'https://github.com/cmungall/amigo3/blob/main/scripts/showcase.py'
    >>> rewrite_url("http://127.0.0.1:8030/megamodels?q=1", "docs/megamodels.md")
    '/megamodels?q=1'
    >>> rewrite_url("/enrichment?genes=HGNC%3A1", "docs/x.md"), rewrite_url("#top", "docs/x.md")
    ('/enrichment?genes=HGNC%3A1', '#top')
    """
    parts = urlsplit(target)
    if parts.scheme in ("http", "https") and parts.hostname in ("127.0.0.1", "localhost", "0.0.0.0"):
        return urlunsplit(("", "", parts.path or "/", parts.query, parts.fragment))
    if parts.scheme or parts.netloc or not parts.path or parts.path.startswith("/"):
        return target
    path = posixpath.normpath(posixpath.join(posixpath.dirname(source), unquote(parts.path)))
    if path.startswith("../"):
        return target
    fragment = "#" + parts.fragment if parts.fragment else ""
    if path in IN_APP:
        return IN_APP[path] + fragment
    page = page_for(path)
    if page is not None:
        return "/help" + ("/" + page if page else "") + fragment
    if path.startswith("docs/") and Path(path).suffix.lower() in ASSET_TYPES and (DOCS / path[5:]).is_file():
        return "/help/assets/" + quote(path[5:]) + fragment
    return f"{REPOSITORY}/{'raw' if image else 'blob'}/{BRANCH}/{quote(path)}{fragment}"


def plain_text(inline: Token) -> str:
    return "".join(c.content for c in inline.children or [] if c.type in ("text", "code_inline"))


def link(href: str, children: list[Token]) -> list[Token]:
    opening = Token("link_open", "a", 1)
    opening.attrSet("href", href)
    return [opening, *children, Token("link_close", "a", -1)]


def autolink(children: list[Token], source: str, identifiers: bool = True) -> list[Token]:
    """Rewrite links and images; link bare identifiers outside existing links."""
    result, depth = [], 0 if identifiers else 1
    for token in children:
        if token.type == "link_open":
            depth += 1
            token.attrSet("href", rewrite_url(token.attrGet("href") or "", source))
            if (token.attrGet("href") or "").startswith("http"):
                token.attrSet("rel", "noopener noreferrer")
        elif token.type == "link_close":
            depth -= 1
        elif token.type == "image":
            token.attrSet("src", rewrite_url(token.attrGet("src") or "", source, image=True))
            token.attrSet("loading", "lazy")
        elif depth == 0 and token.type == "code_inline" and (href := identifier_href(token.content)):
            result.extend(link(href, [token]))
            continue
        elif depth == 0 and token.type == "text" and CURIE.search(token.content):
            position = 0
            for match in CURIE.finditer(token.content):
                if match.start() > position:
                    result.append(Token("text", "", 0, content=token.content[position : match.start()]))
                result.extend(link(identifier_href(match[1]), [Token("text", "", 0, content=match[1])]))
                position = match.end()
            if position < len(token.content):
                result.append(Token("text", "", 0, content=token.content[position:]))
            continue
        result.append(token)
    return result


def markdown() -> MarkdownIt:
    # Docs are committed and trusted, but raw HTML is not needed; GitHub-style tables are.
    return MarkdownIt("js-default", {"html": False})


def render(text: str, source: str) -> dict:
    """Render one repository Markdown document; its first H1 becomes the title."""
    md = markdown()
    tokens = md.parse(text)
    slugs, toc, title, drop = Slugger(), [], None, None
    for i, token in enumerate(tokens):
        if token.type == "heading_open":
            label = plain_text(tokens[i + 1])
            token.attrSet("id", slugs.slug(label))
            level = int(token.tag[1:])
            if level == 1 and title is None:
                title, drop = label, i
            elif level in (2, 3):
                toc.append({"id": token.attrGet("id"), "label": label, "level": level})
        elif token.type == "inline":
            # Headings keep their identifiers as text: a heading is a target, not a link.
            heading = tokens[i - 1].type == "heading_open"
            token.children = autolink(token.children or [], source, identifiers=not heading)
        elif token.type == "table_open":
            token.attrSet("class", "help-table")
    if drop is not None:
        del tokens[drop : drop + 3]
    return {
        "title": title or source,
        "html": md.renderer.render(tokens, md.options, {}),
        "toc": toc,
        "source": source,
        "source_url": f"{REPOSITORY}/blob/{BRANCH}/{source}",
    }


def render_inline(text: str | None, source: str = "docs/exemplars.yaml") -> str | None:
    if not text:
        return None
    md = markdown()
    tokens = md.parseInline(text.strip())
    for token in tokens:
        token.children = autolink(token.children or [], source)
    return md.renderer.render(tokens, md.options, {})


def path_for(slug: str) -> Path | None:
    if slug == README_SLUG:
        return README
    if slug == "":
        return DOCS / INDEX
    if not SLUG.match(slug):
        return None
    path = DOCS / (slug + ".md")
    return path if path.is_file() else None


def pages() -> list[dict]:
    """Every help page with its title: the index, the README and each doc."""
    found = [("", DOCS / INDEX), (README_SLUG, README)]
    found += [(p.stem, p) for p in sorted(DOCS.glob("*.md")) if p.name != INDEX]
    result = []
    for slug, path in found:
        if not path.is_file():
            continue
        first = next((line for line in path.read_text().splitlines() if line.startswith("# ")), slug)
        href = "/help/" + slug if slug else "/help"
        result.append({"slug": slug, "title": first.removeprefix("# ").strip(), "href": href})
    return result


def page(slug: str) -> dict | None:
    path = path_for(slug)
    if path is None:
        return None
    source = "README.md" if slug == README_SLUG else "docs/" + path.name
    return {"slug": slug, **render(path.read_text(), source)}


def asset(relative: str) -> tuple[Path, str] | None:
    """A servable file under docs/, with its media type; nothing outside it."""
    path = (DOCS / relative).resolve()
    media_type = ASSET_TYPES.get(path.suffix.lower())
    if media_type is None or not path.is_relative_to(DOCS.resolve()) or not path.is_file():
        return None
    return path, media_type


class SearchFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    values: list[str | bool | int]


class Exemplar(BaseModel):
    """One record, search or view that shows a feature off well."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="What it demonstrates, as a short phrase")
    collection: str | None = Field(None, description="Required for a record or search")
    id: str | None = None
    search: str | None = None
    filters: list[SearchFilter] = Field(default_factory=list, description="Facet filters for a search")
    url: str | None = Field(None, description="Any other same-origin view, such as an analysis")
    label: str | None = Field(None, description="Overrides the label read from the build")
    why: str | None = None
    look_at: str | None = None
    anchor: str | None = Field(None, description="Tab or section to open, without '#'")
    docs: list[str] = Field(default_factory=list, description="file.md or file.md#anchor, relative to docs/")

    @model_validator(mode="after")
    def one_target(self):
        searches = self.search is not None or bool(self.filters)
        if sum((self.id is not None, searches, self.url is not None)) != 1:
            raise ValueError(f"{self.title!r}: give exactly one of id, search/filters or url")
        if self.url is not None and not self.url.startswith("/"):
            raise ValueError(f"{self.title!r}: url must be a same-origin path")
        if self.collection is None and self.url is None:
            raise ValueError(f"{self.title!r}: a record or search needs its collection")
        return self

    @property
    def kind(self) -> Literal["record", "search", "view"]:
        return "record" if self.id else "view" if self.url else "search"

    @property
    def group(self) -> str:
        return self.collection or ANALYSES

    def href(self) -> str:
        if self.id:
            return record_href(self.collection, self.id) + ("#" + self.anchor if self.anchor else "")
        if self.url:
            return self.url
        params = {"collection": self.collection}
        if self.search:
            params["q"] = self.search
        if self.filters:
            params["filters"] = json.dumps(
                [{"id": f.field, "field": f.field, "values": f.values} for f in self.filters],
                separators=(",", ":"),
            )
        return "/?" + urlencode(params)


class Wanted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection: str
    want: str


class ExemplarFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exemplars: list[Exemplar]
    wanted: list[Wanted] = Field(default_factory=list)


def load_exemplars(path: Path = EXEMPLARS) -> ExemplarFile:
    return ExemplarFile.model_validate(yaml.safe_load(path.read_text()))


def doc_link(reference: str, titles: dict[str, str]) -> dict:
    """``reactions.md#api-and-queries`` as a help link with its page title.

    Names are relative to docs/, except that README.md is the project README.
    """
    name, _, anchor = reference.partition("#")
    slug = README_SLUG if name == "README.md" else page_for("docs/" + name)
    return {
        "ref": reference,
        "slug": slug,
        "href": "/help/" + (slug or "") + ("#" + anchor if anchor else ""),
        "title": titles.get(slug, name),
    }


def exemplar_records(catalog, engine, exemplars: list[Exemplar]) -> dict[tuple[str, str], dict]:
    """The build's records for record exemplars, keyed by (collection, id)."""
    from amigo3.query import Filter, Query

    found = {}
    wanted: dict[str, set[str]] = {}
    for exemplar in exemplars:
        if exemplar.id and exemplar.collection in catalog.collections:
            identifier = exemplar.id
            if exemplar.collection == "families" and identifier.startswith("PTHR"):
                identifier = "PANTHER:" + identifier
            wanted.setdefault(exemplar.collection, set()).add(identifier)
    for collection, ids in wanted.items():
        fields = catalog.collections[collection]["fields"]
        select = ["id", *[f for f in ("symbol", "label", "name") if f in fields]]
        response = engine.query(
            Query(
                collection=collection,
                select=select,
                filters=[Filter(id="id", field="id", values=sorted(ids))],
                page={"size": 100},
            )
        )
        for hit in response["hits"]:
            found[collection, hit["id"]] = hit
    return found


def search_has_hits(catalog, engine, exemplar: Exemplar) -> bool:
    """Whether a featured search finds anything in this build.

    A filter on a field this build lacks (say, review actions without reviews) finds nothing.
    """
    from amigo3.query import Filter, Query

    fields = catalog.collections[exemplar.collection]["fields"]
    if any(f.field not in fields for f in exemplar.filters):
        return False
    response = engine.query(
        Query(
            collection=exemplar.collection,
            search=exemplar.search or "",
            filters=[Filter(id=f.field, field=f.field, values=f.values) for f in exemplar.filters],
            select=["id"],
            page={"size": 1},
        )
    )
    return response["total"] > 0


def exemplars_payload(catalog, engine, presentation: dict, path: Path = EXEMPLARS) -> dict:
    """Exemplars resolved against this build: labels, links and whether each is present."""
    data = load_exemplars(path)
    records = exemplar_records(catalog, engine, data.exemplars)
    titles = {p["slug"]: p["title"] for p in pages()}

    def label_of(group):
        if group == ANALYSES:
            return "Analyses and views"
        config = catalog.collections.get(group) or presentation.get(group) or {}
        return config.get("label", group)

    def loaded(group):
        return group == ANALYSES or group in catalog.collections

    rows = []
    for exemplar in data.exemplars:
        identifier = exemplar.id
        if identifier and exemplar.collection == "families" and identifier.startswith("PTHR"):
            identifier = "PANTHER:" + identifier
        hit = records.get((exemplar.collection, identifier)) if identifier else None
        if identifier:
            available = hit is not None
        elif exemplar.kind == "search":
            available = exemplar.collection in catalog.collections and search_has_hits(
                catalog, engine, exemplar
            )
        else:
            available = exemplar.collection is None or exemplar.collection in catalog.collections
        if available:
            missing = None
        elif not loaded(exemplar.group):
            missing = "This collection is not loaded in this build"
        elif exemplar.kind == "search":
            missing = "No matching records in this build"
        else:
            missing = "Not found in this build"
        name = hit and (hit.get("symbol") or hit.get("label") or hit.get("name"))
        rows.append(
            {
                **exemplar.model_dump(exclude_none=True, exclude={"filters"}),
                "id": identifier,
                "group": exemplar.group,
                "kind": exemplar.kind,
                "href": exemplar.href(),
                "label": exemplar.label or name or identifier or exemplar.search or exemplar.title,
                "available": available,
                "missing_reason": missing,
                "why_html": render_inline(exemplar.why),
                "look_at_html": render_inline(exemplar.look_at),
                "docs": [doc_link(reference, titles) for reference in exemplar.docs],
            }
        )
    order = list(dict.fromkeys(row["group"] for row in rows))
    return {
        "build_id": catalog.build_id,
        "source": "docs/exemplars.yaml",
        "source_url": f"{REPOSITORY}/blob/{BRANCH}/docs/exemplars.yaml",
        "edit_url": f"{REPOSITORY}/edit/{BRANCH}/docs/exemplars.yaml",
        "groups": [{"name": name, "label": label_of(name), "loaded": loaded(name)} for name in order],
        "exemplars": rows,
        "wanted": [{**w.model_dump(), "label": label_of(w.collection)} for w in data.wanted],
    }

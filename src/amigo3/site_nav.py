"""The site navigation shared by every browser page.

Pages mark where the nav goes with a ``<!-- site-nav -->`` comment, optionally
naming the current page: ``<!-- site-nav current=/chat -->``. A later
profile/feature-flag system can hide features by passing a filtered item list.
"""

from __future__ import annotations

import re
from html import escape
from typing import NamedTuple


class NavItem(NamedTuple):
    label: str
    href: str


NAV_ITEMS = (
    NavItem("Search", "/"),
    NavItem("Chat", "/chat"),
    NavItem("Ontology", "/?collection=terms"),
    NavItem("Megamodels", "/megamodels"),
    NavItem("Landscape", "/landscape"),
    NavItem("Enrichment", "/enrichment"),
    NavItem("Predictions", "/predictions"),
    NavItem("Sequences", "/sequences"),
    NavItem("Data sources", "/api/manifest"),
    NavItem("API", "/docs"),
    NavItem("Help", "/help"),
    NavItem("GO Help ↗", "https://geneontology.org/search.html"),
)
PLACEHOLDER = re.compile(r"<!-- site-nav(?: current=(\S+))? -->")


def render_nav(current: str | None = None, items=NAV_ITEMS) -> str:
    """Render the main navigation, marking the item whose href is ``current``.

    >>> print(render_nav("/chat", [NavItem("Search", "/"), NavItem("Chat", "/chat")]))
    <nav class="site-nav" aria-label="Main navigation"><a href="/">Search</a><a href="/chat" aria-current="page">Chat</a></nav>
    """

    def link(item):
        attributes = f'href="{escape(item.href)}"'
        if item.href == current:
            attributes += ' aria-current="page"'
        return f"<a {attributes}>{escape(item.label)}</a>"

    links = "".join(link(item) for item in items)
    return f'<nav class="site-nav" aria-label="Main navigation">{links}</nav>'


def insert_nav(content: str, items=NAV_ITEMS) -> str:
    """Replace a page's nav placeholder with the rendered nav.

    >>> insert_nav("<header><!-- site-nav current=/x --></header>", [NavItem("X", "/x")])
    '<header><nav class="site-nav" aria-label="Main navigation"><a href="/x" aria-current="page">X</a></nav></header>'
    """
    return PLACEHOLDER.sub(lambda match: render_nav(match[1], items), content)

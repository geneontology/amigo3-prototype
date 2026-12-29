"""Read the stored query behind an enrichment page's short URL."""

import re

from playwright.sync_api import expect

SHORT = re.compile(r"/enrichment/q/[a-z2-7]{20}(\?|$)")


def stored_params(page) -> dict:
    """The parameters the page's short link names (it replaces the long form after a run)."""
    expect(page).to_have_url(SHORT)
    return page.evaluate(
        "fetch('/api/queries/' + location.pathname.split('/').pop()).then(r => r.json()).then(q => q.params)"
    )

"""Serve browser pages with content-versioned scripts and stylesheets."""

from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from amigo3.profiles import COOKIE, COOKIE_TTL
from amigo3.site_nav import NAV_ITEMS, insert_nav
from amigo3.twins import twin_href

WEB_DIRECTORY = Path(__file__).parent / "web"
ASSET_REFERENCE = re.compile(r'((?:src|href)=")(/[^"?]+\.(?:js|css))(")')
ICON_LINKS = (
    '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
    '<link rel="icon" href="/favicon.png" type="image/png" sizes="32x32">'
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
    '<link rel="manifest" href="/manifest.webmanifest">'
)
# Pages build HTML from data and escape it by hand; this stops a missed escape from running code.
# Only files of this site run or load. Inline styles stay allowed (pages set widths and positions,
# Cytoscape adds a style element), and graph cards and scenes are data: images.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'self'",
    )
)
IMMUTABLE = "public, max-age=31536000, immutable"


def content_version(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


class BrowserFiles(StaticFiles):
    def __init__(self, directory: Path = WEB_DIRECTORY):
        super().__init__(directory=directory, html=True)
        self.root = directory.resolve()

    def page(self, path: Path, request: Request | None = None):
        """Render a page for one request: its profile decides the nav (docs/profiles.md)."""

        def version(match):
            asset = (self.root / match[2].lstrip("/")).resolve()
            asset.relative_to(self.root)
            return f"{match[1]}{match[2]}?v={content_version(asset)}{match[3]}"

        profiles = getattr(request.app.state, "profiles", None) if request else None
        view = profiles.resolve(request) if profiles else None
        items = [item for item in NAV_ITEMS if not view or view.shows("nav", item.href)]
        content = insert_nav(path.read_text(), items)
        if self.root == WEB_DIRECTORY.resolve():
            scripts = '<script src="/auth.js" defer></script>'
            if profiles:
                # Before page scripts, which read the view synchronously.
                scripts = '<script src="/profile.js" defer></script>' + scripts
            content = content.replace("</head>", f"{ICON_LINKS}{scripts}</head>")
        if request is not None:
            # Every page has a JSON twin at the same URL (amigo3.twins).
            href = html.escape(twin_href(request.url.path, request.url.query))
            content = content.replace(
                "</head>", f'<link rel="alternate" type="application/json" href="{href}"></head>', 1
            )
        response = HTMLResponse(
            ASSET_REFERENCE.sub(version, content),
            headers={"Cache-Control": "no-cache", "Content-Security-Policy": CONTENT_SECURITY_POLICY},
        )
        if view and view.source == "url":
            # A link's view persists, so its scripts, API calls and next pages agree.
            auth = getattr(request.app.state, "auth", None)
            origin = auth.config.origin if auth and auth.config else str(request.base_url)
            secure = origin.startswith("https:")
            response.set_cookie(COOKIE, view.id, max_age=COOKIE_TTL, samesite="lax", secure=secure)
        return response

    def is_not_modified(self, response_headers, request_headers):
        # A browser may still hold a pre-versioning HTML ETag. Even unchanged
        # HTML source must be rendered again when one of its assets changes.
        if response_headers.get("content-type", "").startswith("text/html"):
            return False
        return super().is_not_modified(response_headers, request_headers)

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if isinstance(response, FileResponse) and response.media_type == "text/html":
            return self.page(Path(response.path), Request(scope))
        # A page's versioned URL changes with the content, so it can be kept. Unversioned URLs and
        # those of an earlier version (a page opened before a deploy) must be checked each time.
        if Path(path).suffix in {".js", ".css", ".json"}:
            versions = Request(scope).query_params.getlist("v")
            current = versions and versions == [content_version(self.root / path)]
            response.headers["Cache-Control"] = IMMUTABLE if current else "no-cache"
        return response

import re

import pytest
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.site_nav import NAV_ITEMS, render_nav
from amigo3.web_assets import WEB_DIRECTORY, BrowserFiles


def test_all_browser_pages_version_assets_and_revalidate(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        for path in (
            "/",
            "/index.html",
            "/genes/test",
            "/terms/test",
            "/reports/test",
            "/projects/test",
            "/chat",
            "/enrichment",
            "/help/network-enrichment",
            "/help",
            "/help/reactions",
        ):
            response = client.get(path)
            assert response.status_code == 200
            if path == "/chat":
                assert '<a href="/api/manifest">View data provenance →</a>' in response.text
            assert response.headers["cache-control"] == "no-cache"
            assert '<link rel="icon" href="/favicon.svg" type="image/svg+xml">' in response.text
            assets = re.findall(r'(?:src|href)="(/[^"?]+\.(?:js|css)\?v=[a-f0-9]{16})"', response.text)
            assert assets, path
            assert not re.search(r'(?:src|href)="/[^"?]+\.(?:js|css)"', response.text)
            for asset in assets:
                response = client.get(asset)
                assert response.status_code == 200
                # The URL changes with the content, except for scripts made per build or per request.
                name = asset.split("?")[0]
                if name in ("/species.js", "/profile.js"):
                    assert "immutable" not in response.headers["cache-control"]
                else:
                    assert response.headers["cache-control"] == "public, max-age=31536000, immutable", asset
        index = WEB_DIRECTORY / "index.html"
        old_etag = FileResponse(index, stat_result=index.stat()).headers["etag"]
        response = client.get("/", headers={"If-None-Match": old_etag})
        assert response.status_code == 200  # Must replace cached pre-versioning HTML.
        assert "/presentation.js?v=" in response.text
        response = client.get("/presentation.js")
        assert response.headers["cache-control"] == "no-cache"
        conditional = client.get("/presentation.js", headers={"If-None-Match": response.headers["etag"]})
        assert conditional.status_code == 304
        assert conditional.headers["cache-control"] == "no-cache"


def test_only_the_current_version_is_cached_for_good(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        url = re.search(r'"(/app\.js\?v=[a-f0-9]{16})"', client.get("/").text)[1]
        current = client.get(url)
        assert current.headers["cache-control"] == "public, max-age=31536000, immutable"
        # A forced reload revalidates; the answer must not turn the copy into a short-lived one.
        again = client.get(url, headers={"If-None-Match": current.headers["etag"]})
        assert again.status_code == 304
        assert again.headers["cache-control"] == "public, max-age=31536000, immutable"
        # A page from before a deploy asks for the old version and gets the new file: not for keeps.
        for stale in ("/app.js?v=0123456789abcdef", "/app.js?v=", "/app.js", url + "&v=0"):
            assert client.get(stale).headers["cache-control"] == "no-cache", stale


def test_data_assets_are_revalidated(built_data):
    """Scripts fetch these without a version, so a new script must not get an old scene template."""
    names = [path.name for path in (WEB_DIRECTORY / "assets").glob("*.json")]
    assert "spatial-scene-template.json" in names
    with TestClient(create_app(built_data, "duckdb")) as client:
        for name in names:
            response = client.get("/assets/" + name)
            assert response.headers["cache-control"] == "no-cache", name
            conditional = client.get("/assets/" + name, headers={"If-None-Match": response.headers["etag"]})
            assert conditional.status_code == 304


def directives(response):
    policy = response.headers["content-security-policy"]
    return {name: values for name, *values in (part.split() for part in policy.split(";"))}


def test_version_changes_with_content_even_if_timestamp_and_size_do_not(tmp_path):
    import os

    script = tmp_path / "app.js"
    script.write_text("version=1;")
    page = tmp_path / "index.html"
    page.write_text('<script src="/app.js"></script>')
    files = BrowserFiles(tmp_path)
    first = files.page(page).body
    stat = script.stat()
    script.write_text("version=2;")
    os.utime(script, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert files.page(page).body != first


PAGES = {
    "/": None,
    "/genes/test": None,
    "/terms/test": None,
    "/reports/test": None,
    "/projects/test": None,
    "/references/test": None,
    "/chat": "/chat",
    "/megamodels": "/megamodels",
    "/enrichment": "/enrichment",
    "/predictions": "/predictions",
    "/sequences": "/sequences",
    "/sequences/q/aaaaaaaaaaaaaaaaaaaa": "/sequences",
    "/help/network-enrichment": None,
    "/help": "/help",
    "/help/exemplars": "/help",
}


@pytest.mark.parametrize(("path", "current"), PAGES.items())
def test_every_page_renders_the_shared_nav(built_data, path, current):
    with TestClient(create_app(built_data, "duckdb")) as client:
        response = client.get(path)
    assert response.status_code == 200
    navs = re.findall(r'<nav class="site-nav".*?</nav>', response.text)
    assert navs == [render_nav(current)]
    assert "<!-- site-nav" not in response.text


def test_pages_run_only_this_sites_script_files(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        for path in PAGES:
            response = client.get(path)
            assert directives(response)["script-src"] == ["'self'"], path
            assert not re.search(r"<script(?![^>]*\bsrc=\"/)|\son\w+=|javascript:", response.text), path
        # FastAPI's API browser has an inline script and loads Swagger UI from a CDN.
        api = client.get("/docs")
        assert "cdn.jsdelivr.net" in api.text and "content-security-policy" not in api.headers


def test_pages_use_the_nav_placeholder():
    pages = [path for path in WEB_DIRECTORY.glob("*.html") if "site-header" in path.read_text()]
    for page in pages:
        text = page.read_text()
        assert text.count("<!-- site-nav") == 1, page.name
        assert 'class="site-nav"' not in text, page.name


def test_nav_has_canonical_items_and_a_current_page_for_each_link():
    assert [item.label for item in NAV_ITEMS] == [
        "Search",
        "Chat",
        "Ontology",
        "Megamodels",
        "Landscape",
        "Enrichment",
        "Predictions",
        "Sequences",
        "Data sources",
        "API",
        "Help",
        "GO Help ↗",
    ]
    assert render_nav("/predictions").count('aria-current="page"') == 1
    assert "aria-current" not in render_nav()


@pytest.mark.parametrize(
    "path,media_type",
    [
        ("/favicon.ico", "image/"),  # x-icon or vnd.microsoft.icon, per the platform's MIME table
        ("/favicon.svg", "image/svg+xml"),
        ("/favicon.png", "image/png"),
        ("/apple-touch-icon.png", "image/png"),
        ("/icon-192.png", "image/png"),
        ("/icon-512.png", "image/png"),
        ("/manifest.webmanifest", "application/manifest+json"),
    ],
)
def test_icons_are_served(built_data, path, media_type):
    with TestClient(create_app(built_data, "duckdb")) as client:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(media_type)


def test_manifest_icons_exist(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        for icon in client.get("/manifest.webmanifest").json()["icons"]:
            assert client.get(icon["src"]).status_code == 200

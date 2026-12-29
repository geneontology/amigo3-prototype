"""Skip links, back and forward keep the page's state; error pages report their status."""

import re

import pytest
from playwright.sync_api import expect


def skip_to_content(page):
    page.locator(".skip-link").press("Enter")
    page.wait_for_timeout(300)  # Any history event would have been handled by now.


def test_skip_link_keeps_the_results_page_and_history(page):
    page.goto("/?collection=annotations")
    label = page.locator("#page-label")
    expect(label).to_contain_text("Page 1")
    page.locator("#next").click()
    expect(label).to_contain_text("Page 2")
    url, queries = page.url, []
    page.on("request", lambda r: queries.append(r.url) if r.url.endswith("/api/query") else None)
    skip_to_content(page)
    expect(label).to_contain_text("Page 2")
    assert page.url == url and not queries

    page.locator("#search").fill("GENE1")
    page.locator("#search").press("Enter")
    expect(page.locator("#status")).to_contain_text("matching")
    skip_to_content(page)
    page.go_back()
    expect(page).to_have_url(url)
    expect(page.locator("#search")).to_have_value("")
    expect(page.locator("#status")).not_to_contain_text("matching")
    page.go_forward()
    expect(page).to_have_url(re.compile("q=GENE1"))
    expect(page.locator("#status")).to_contain_text("matching")


def test_skip_link_keeps_the_open_tab_and_history(page):
    page.goto("/terms/GO:0016301")
    overview = page.get_by_role("tab", name="Overview")
    annotations = page.get_by_role("tab", name="Annotations (")
    expect(overview).to_have_attribute("aria-selected", "true")
    annotations.click()
    url = page.url
    skip_to_content(page)
    expect(annotations).to_have_attribute("aria-selected", "true")
    assert page.url == url
    expect(page.locator("#main-content")).to_be_focused()
    page.go_back()
    expect(overview).to_have_attribute("aria-selected", "true")
    page.go_forward()
    expect(annotations).to_have_attribute("aria-selected", "true")


@pytest.mark.parametrize(
    ("path", "endpoint", "message"),
    [
        ("/genes/HGNC:1", "**/api/genes/**", "Unable to load this record (HTTP 502)"),
        ("/sequences", "**/api/sequences", "The request failed (HTTP 502)"),
        ("/", "**/api/query", "The request failed (HTTP 502)"),
    ],
)
def test_an_error_page_reports_its_status(page, path, endpoint, message):
    page.route(
        endpoint,
        lambda route: route.fulfill(status=502, content_type="text/html", body="<html>Bad gateway</html>"),
    )
    page.goto(path)
    expect(page.locator("main")).to_contain_text(message)
    expect(page.locator("main")).not_to_contain_text("not valid JSON")

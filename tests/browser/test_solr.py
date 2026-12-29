"""One search journey on Solr, the engine production runs; the other journeys use DuckDB."""

import os

import pytest
from playwright.sync_api import expect

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.genesets import GenesetClient
from amigo3.solr import publish


@pytest.fixture
def solr_url(browser_data, serve_app):
    url = os.environ.get("AMIGO3_TEST_SOLR")
    if not url:
        pytest.skip("Set AMIGO3_TEST_SOLR to exercise real Solr")
    publish(Catalog(browser_data), url)
    app = create_app(browser_data, "solr", solr_url=url, genesets=GenesetClient(""))
    with serve_app(app) as base:
        yield base


def test_search_facets_paging_and_record_on_solr(page, solr_url):
    page.goto(solr_url + "/?collection=genes")
    expect(page.locator("#rows .row")).to_have_count(4)
    # A bare accession, in lower case.
    page.locator("#search").fill("p00001")
    page.locator("#search-form").get_by_role("button").click()
    expect(page.locator("#rows .row")).to_have_count(1)
    expect(page.locator("#rows .row-title")).to_contain_text("GENE1")

    page.goto(solr_url + "/?collection=annotations&q=GENE1&sort=recommended")
    expect(page.locator("#status strong")).to_have_text("32")
    first = page.locator("[data-record]").first.get_attribute("data-record")
    page.locator("#next").click()
    expect(page.locator("#page-label")).to_contain_text("Page 2")
    expect(page.locator("#rows .row")).to_have_count(7)
    assert page.locator("[data-record]").first.get_attribute("data-record") != first
    page.locator("#previous").click()
    expect(page.locator("#page-label")).to_contain_text("Page 1")

    page.locator("#clear").click()
    method = page.locator('[data-facet-field="method"]')
    method.locator("label").filter(has_text="InterPro2GO").locator("input").check()
    expect(page.locator("#chips")).to_contain_text("Method: InterPro2GO")
    expect(page.locator("#rows .row")).to_have_count(1)
    # The facet leaves out its own filter, so the other method is still offered.
    expect(method).to_contain_text("Literature curation")
    page.locator("#rows .row-title").first.click()
    expect(page.locator("#gene-content")).to_be_visible()
    page.locator("#back-results").click()
    expect(page.locator("#rows .row")).to_have_count(1)
    expect(page.locator("#error")).to_be_hidden()

"""Enrichment requests that fail, overlap, or name a species this build cannot analyse."""

import re

import pytest
from playwright.sync_api import expect

from tests.browser.waiting import wait_for_held

RUN = "#enrichment-form button[type=submit]"


def genesets(species):
    """One example gene set, named after its species."""
    example = {"id": species, "name": f"{species} set", "collection": "test", "count": 1}
    return {"examples": [example], "search": {"enabled": False}, "collections": {}}


def test_chat_keeps_the_query_of_the_results_on_screen(page):
    runs = []

    def second_fails(route):
        if route.request.method == "POST":
            runs.append(route)
            if len(runs) > 1:
                return route.fulfill(status=503, json={"detail": "busy"})
        route.continue_()

    page.route("**/api/enrichment", second_fails)
    page.goto("/enrichment?genes=GENE1&species=human&aspect=F&min=1")
    expect(page.locator("#enrichment-results")).to_be_visible(timeout=20000)
    before = page.evaluate("chatContext()")
    assert before["context"]["query_url"] in before["from"]
    page.locator("#genes").fill("GENE2")
    page.locator(RUN).click()
    expect(page.locator("#enrichment-error")).to_have_text("busy")
    # GENE1's table is still shown, so chat must be sent GENE1's query; the page link is the form's.
    after = page.evaluate("chatContext()")
    assert after == before
    assert before["context"]["query_url"] not in page.url


@pytest.mark.parametrize("failure", ["network", "not JSON"])
def test_a_failed_link_request_does_not_stop_the_run(page, failure):
    page.route(
        "**/api/queries",
        lambda route: (
            route.abort() if failure == "network" else route.fulfill(content_type="text/html", body="<html>")
        ),
    )
    page.goto("/enrichment")
    expect(page.locator("#example-set option").nth(1)).to_be_attached()
    page.locator("#genes").fill("GENE1")
    page.locator("#aspect").select_option("F")
    page.locator("#min-size").fill("1")
    page.locator(RUN).click()
    expect(page.locator("#enrichment-results")).to_be_visible()
    expect(page.locator(RUN)).to_be_enabled()
    expect(page.locator("#enrichment-status")).to_have_text("")
    expect(page).to_have_url(re.compile(r"/enrichment\?genes=GENE1&"))
    assert "query_id" not in page.evaluate("chatContext()")["context"]


@pytest.mark.parametrize(
    ("link", "reason"),
    [
        ("species=zebrafish", "“zebrafish”, which is not in this build"),
        ("species=pombe&target=gocam", "Fission yeast, which has no GO-CAM models in this build"),
        ("species=pombe&method=network", "Fission yeast, which has no GO-CAM network in this build"),
        ("species=zebrafish&method=network", "“zebrafish”, which is not in this build"),
    ],
)
def test_a_link_for_an_unavailable_species_is_not_run(page, link, reason):
    runs = []
    page.on(
        "request",
        lambda r: runs.append(r) if r.method == "POST" and r.url.endswith("/api/enrichment") else None,
    )
    page.goto(f"/enrichment?genes=GENE1&min=1&{link}")
    error = page.locator("#enrichment-error")
    expect(error).to_contain_text(reason)
    expect(error).to_contain_text("nothing was run")
    expect(page.locator("#example-set option").nth(1)).to_be_attached()
    expect(page.locator("#genes")).to_have_value("GENE1")
    expect(page.locator("#species")).to_have_value("human")
    expect(page.locator("#enrichment-results")).to_be_hidden()
    # Editing the form rewrites the address, which must not turn the link into a human one that runs.
    page.locator("#threshold").fill("0.1")
    expect(page).to_have_url(re.compile("run=0"))
    assert not runs
    page.locator(RUN).click()  # An explicit run uses the species the form shows.
    expect(page.locator("#enrichment-results")).to_be_visible()
    expect(error).to_be_hidden()
    assert [r.post_data_json["species"] for r in runs] == ["human"]


def test_examples_follow_the_last_species_chosen(page):
    page.goto("/enrichment")
    expect(page.locator("#example-set option").nth(1)).to_be_attached()
    held = {}
    page.route(
        "**/api/genesets?species=*", lambda route: held.update({route.request.url.split("=")[1]: route})
    )
    with page.expect_request("**/api/genesets?species=pombe"):
        page.locator("#species").select_option("pombe")
    with page.expect_request("**/api/genesets?species=human"):
        page.locator("#species").select_option("human")
    options = page.locator("#example-set option")
    wait_for_held(page, held, 2)
    held["human"].fulfill(json=genesets("human"))
    expect(options).to_have_text(["Choose an example…", "human set · test (1)"])
    held["pombe"].fulfill(json=genesets("pombe"))
    page.wait_for_timeout(300)
    expect(options).to_have_text(["Choose an example…", "human set · test (1)"])


def test_expected_terms_belong_to_the_gene_set_that_was_run(page):
    held = []
    page.route(
        "**/api/enrichment",
        lambda route: held.append(route) if route.request.method == "POST" else route.continue_(),
    )
    page.goto("/enrichment")
    first, second = "HALLMARK_INTERFERON_GAMMA_RESPONSE", "HALLMARK_HYPOXIA"
    page.locator("#example-set").select_option(first)
    expect(page.locator("#genes")).not_to_have_value("")
    page.locator(RUN).click()
    expect(page.locator("#enrichment-status")).to_have_text("Running enrichment…")
    page.locator("#example-set").select_option(second)
    expect(page).to_have_url(re.compile("geneset=" + second))
    # The fixture build has none of the set's genes, so let the held run have one it knows.
    held[0].continue_(post_data=held[0].request.post_data_json | {"genes": ["GENE1"]})
    expect(page.locator("#enrichment-results")).to_be_visible()
    terms = page.evaluate("chatContext()")["context"]["curated_expected_terms"]
    assert "GO:0071346" in terms and "GO:0071456" not in terms

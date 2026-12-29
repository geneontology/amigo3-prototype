"""A slow answer to an earlier request must not replace what a later one shows.

Each test holds the earlier request, lets the later one finish, then releases the first.
"""

import json
import re

import pytest
from playwright.sync_api import expect

from amigo3.api import create_app
from tests.browser.waiting import wait_for_held

SETTLE_MS = 300  # Long enough for a released response to be handled.


@pytest.fixture
def biology_url(serve_app, biology_data):
    with serve_app(create_app(biology_data, "duckdb")) as url:
        yield url


def test_evidence_dialog_keeps_the_annotation_opened_last(page):
    page.goto("/?collection=annotations&display=compact")
    buttons = page.get_by_role("button", name="Evidence & source")
    detail = page.locator("#detail-content")
    held = []
    page.route("**/api/records/annotations/**", lambda route: held.append(route), times=1)
    buttons.nth(0).click()
    page.locator("#close-detail").click()
    buttons.nth(1).click()
    expect(detail.locator("dl")).to_be_visible()
    second = detail.inner_text()
    held[0].continue_()
    page.wait_for_timeout(SETTLE_MS)
    assert detail.inner_text() == second
    # The first record is a different one, so the comparison above means something.
    page.locator("#close-detail").click()
    buttons.nth(0).click()
    expect(detail.locator("dl")).to_be_visible()
    assert detail.inner_text() != second

    # The same holds for the original record inside the dialog.
    page.route("**/api/provenance/**", lambda route: held.append(route), times=1)
    detail.get_by_role("button", name="Inspect original record").click()
    page.locator("#close-detail").click()
    buttons.nth(1).click()
    expect(detail.locator("dl")).to_be_visible()
    wait_for_held(page, held, 2)
    held[1].continue_()
    page.wait_for_timeout(SETTLE_MS)
    expect(page.locator("#source-record")).to_be_empty()


@pytest.mark.parametrize("fails", [False, True])
def test_satisfiability_shows_the_species_evaluated_last(page, fails):
    page.goto("/modules/MODULE%3Atest#satisfiability")
    summary, evaluate = page.locator(".sat-summary"), page.get_by_role("button", name="Evaluate")
    expect(summary).to_contain_text("Human")
    held = []
    page.route("**/api/satisfiability", lambda route: held.append(route), times=1)
    evaluate.click()
    page.select_option("#sat-species", "pombe")
    evaluate.click()
    expect(summary).to_contain_text("Fission yeast")
    if fails:
        held[0].fulfill(status=503, json={"detail": "busy"})
    else:
        held[0].continue_()
    page.wait_for_timeout(SETTLE_MS)
    expect(summary).to_contain_text("Fission yeast")
    expect(page.locator("#sat-status")).to_have_text("")
    assert "species=pombe" in page.url


@pytest.mark.parametrize("fails", [False, True])
def test_a_new_sequence_run_stops_the_earlier_one(page, fails):
    """The page re-reads the first run while the server stores the second, and that read is slow."""
    runs, reads, stored, held = {"first": "a" * 20, "second": "b" * 20}, [], [], []
    form = {
        "limits": {"sequences": 10, "residues_per_run": 1000},
        "build_id": "b",
        "poll_seconds": 0.2,
        "search_where": "here",
        "available": {"interproscan": {"available": True}, "blast": {"available": True}},
    }

    def store(route):
        if "MKK" in route.request.post_data:
            return stored.append(route)
        fulfill_query(route, "first")

    def fulfill_query(route, name):
        route.fulfill(json={"id": runs[name], "url": "/sequences/q/" + runs[name]})

    def read(route):
        name = next(n for n, identifier in runs.items() if identifier in route.request.url)
        reads.append(name)
        if name == "first" and stored:
            return held.append(route)
        route.fulfill(json=result(name))

    def result(name):
        """The first run is still searching; the second is complete at once."""
        counts = {"sequences": 1, "matched": 0, "predicted": 0, "pending": 0, "with_terms": 0}
        sources = {"uniprot_release": f"{name} run", "panther_release": "19", "pango": True}
        done = name == "second"
        return {"build_id": "b", "complete": done, "counts": counts, "sequences": [], "sources": sources}

    page.route("**/api/sequences", lambda route: route.fulfill(json=form))
    page.route("**/api/queries", store)
    page.route("**/api/queries/*/result", read)
    page.goto("/sequences")
    annotate, sources = page.get_by_role("button", name="Annotate"), page.locator("#sources")
    page.locator("#fasta").fill("MEEPQSDPSV")
    annotate.click()
    expect(sources).to_contain_text("first run")
    page.locator("#fasta").fill("MKKKKKKKKK")
    annotate.click()
    wait_for_held(page, held)
    fulfill_query(stored[0], "second")
    expect(sources).to_contain_text("second run")
    if fails:
        held[0].fulfill(status=503, json={"detail": "busy"})
    else:
        held[0].fulfill(json=result("first"))
    page.wait_for_timeout(2 * SETTLE_MS)
    expect(sources).to_contain_text("second run")
    expect(page.locator("#status")).to_have_text("")
    assert reads[-1] == "second"  # The first run is no longer re-read.
    expect(page.locator("#tsv")).to_have_attribute("href", re.compile(runs["second"]))


def test_the_sequences_submitted_last_are_shown(page):
    """The server is slow to store the first submission, and answers the second one first."""
    page.goto("/sequences")
    expect(page.locator("#limits")).not_to_be_empty()
    runs, stored = {"MEE": "a" * 20, "MKK": "b" * 20}, []
    page.route("**/api/queries", lambda route: stored.append(route))
    page.route(
        "**/api/queries/*/result", lambda route: route.fulfill(status=503, json={"detail": route.request.url})
    )
    for start in runs:
        page.locator("#fasta").fill(start + "PQSDPSV")
        page.get_by_role("button", name="Annotate").click()
    wait_for_held(page, stored, 2)
    for route, identifier in reversed(list(zip(stored, runs.values(), strict=True))):
        route.fulfill(json={"id": identifier, "url": "/sequences/q/" + identifier})
        page.wait_for_timeout(SETTLE_MS)
        expect(page).to_have_url(re.compile("/sequences/q/b{20}$"))
        expect(page.get_by_role("alert")).to_contain_text("b" * 20)


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_reaction_neighbours_keep_both_currency_choices(page, biology_url, order):
    page.goto(biology_url + "/reactions/RHEA:23260#neighbors")
    chips, pressed = page.locator("[data-currency]"), page.locator("[data-currency][aria-pressed=true]")
    expect(chips.nth(1)).to_be_visible()
    expect(pressed).to_have_count(0)
    held = []
    page.route("**/api/reaction-neighbors/**", lambda route: held.append(route))
    chips.nth(0).click()
    chips.nth(1).click()
    wait_for_held(page, held, 2)
    for i in order:
        held[i].continue_()
        page.wait_for_timeout(SETTLE_MS)
        expect(pressed).to_have_count(2)
    expect(pressed.first).to_contain_text("Hopping")
    expect(pressed.last).to_contain_text("Hopping")
    expect(page.locator("#reaction-neighbors")).not_to_have_attribute("aria-busy", "true")


def test_pattern_pages_and_their_rows_agree(page, biology_url):
    """A double click on Next opens the next page once; a failed page turn can be tried again."""
    failing = []

    def three_pages(route):
        query = route.request.post_data_json
        if query["collection"] != "term_patterns":
            return route.continue_()
        number = int(query["page"]["cursor"] or 1)
        if failing:
            return route.fulfill(status=503, json={"detail": failing.pop()})
        response = route.fetch(post_data=json.dumps({**query, "page": {"size": 25, "cursor": None}}))
        data = response.json()
        for hit in data["hits"]:
            hit["label"] = f"row of page {number}"
        route.fulfill(json={**data, "next_cursor": str(number + 1) if number < 3 else None})

    page.route("**/api/query", three_pages)
    page.goto(biology_url + "/chemicals/CHEBI:57540#go-patterns")
    label, row = page.locator("#pattern-page"), page.locator("#pattern-results tbody tr").first
    expect(label).to_have_text("Page 1")
    page.locator("#pattern-next").dblclick()
    expect(label).to_have_text("Page 2")
    page.wait_for_timeout(SETTLE_MS)
    expect(label).to_have_text("Page 2")
    expect(row).to_contain_text("row of page 2")
    failing.append("busy")
    page.locator("#pattern-next").click()
    expect(page.locator("#pattern-status")).to_have_text("busy")
    page.locator("#pattern-next").click()
    expect(label).to_have_text("Page 3")
    expect(row).to_contain_text("row of page 3")
    page.locator("#pattern-prev").click()
    expect(label).to_have_text("Page 2")
    expect(row).to_contain_text("row of page 2")

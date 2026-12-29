"""Docs render in the app, and featured examples appear wherever they help."""

import re

import pytest
from playwright.sync_api import expect

from amigo3 import help as help_docs
from amigo3.api import create_app


@pytest.mark.parametrize("width", [1440, 390])
def test_help_doc_lists_examples_from_this_build(browser, serve_app, reaction_data, width):
    with serve_app(create_app(reaction_data, "duckdb")) as base:
        page = browser.new_page(viewport={"width": width, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/help")
        expect(page.get_by_role("heading", level=1)).to_have_text("AmiGO 3 help")
        expect(page.locator(".site-nav [aria-current=page]")).to_have_text("Help")
        expect(page.locator(".exemplar-groups")).to_contain_text("Reactions")
        page.locator("#help-article").get_by_role("link", name="Reactions and GO associations").click()
        expect(page).to_have_url(base + "/help/reactions")
        expect(page.get_by_role("heading", level=1)).to_have_text("Reactions and GO associations")
        tried = page.locator(".help-try")
        expect(
            tried.get_by_role("link", name="A master reaction and its directional accessions")
        ).to_have_attribute("href", "/reactions/RHEA%3A23260")
        expect(tried.locator("li.is-missing").first).to_contain_text("Not found in this build")
        # Screenshots load from docs/, and identifiers in the text link to their pages.
        assert page.locator("#help-article img").first.evaluate(
            "img => img.decode().then(() => img.naturalWidth)"
        )
        expect(page.locator('#help-article a[href="/terms/GO%3A0047034"]').first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.goto(base + "/help/reactions#cell-differentiation")
        expect(page.locator("#cell-differentiation")).to_be_in_viewport()
        assert not errors, errors
        page.close()


def test_featured_records_link_search_record_and_help(page, serve_app, reaction_data):
    with serve_app(create_app(reaction_data, "duckdb")) as base:
        page.goto(base + "/?collection=reactions")
        examples = page.locator(".examples")
        expect(examples.get_by_role("link", name="More examples →")).to_have_attribute(
            "href", "/help/exemplars#group-reactions"
        )
        # Only examples present in this build are offered.
        expect(examples.locator('a[href^="/reactions/"]')).to_have_count(1)
        examples.locator('a[href^="/reactions/"]').click()
        expect(page.locator("#resource-id")).to_have_text("RHEA:23260")
        note = page.locator("#resource-exemplar")
        expect(note).to_contain_text("A master reaction and its directional accessions")
        note.get_by_role("link", name="Why this example?").click()
        expect(page).to_have_url(re.compile(r"/help/exemplars#ex-rhea-23260$"))
        card = page.locator("#ex-rhea-23260")
        expect(card).to_be_in_viewport()
        expect(card).not_to_have_class(re.compile("is-missing"))
        expect(page.locator("#ex-rhea-57720")).to_have_class(re.compile("is-missing"))
        expect(page.locator("#help-lead")).to_contain_text("present in snapshot")
        expect(page.locator("#wanted")).to_contain_text("Wanted")
        # A featured search that finds nothing in this build is not offered.
        page.goto(base + "/?collection=genes")
        expect(page.locator(".examples .examples-more")).to_have_text("Featured examples →")
        expect(page.locator(".examples").get_by_role("link", name="kinase")).to_have_count(0)


def test_featured_search_stays_on_the_search_page(page, serve_app, built_data, tmp_path, monkeypatch):
    exemplars = tmp_path / "exemplars.yaml"
    exemplars.write_text("exemplars:\n  - {title: Gene one, collection: genes, search: GENE1}\n")
    monkeypatch.setattr(help_docs, "EXEMPLARS", exemplars)
    with serve_app(create_app(built_data, "duckdb")) as base:
        page.goto(base + "/?collection=genes")
        page.locator(".examples").get_by_role("link", name="GENE1").click()
        expect(page.locator("#search")).to_have_value("GENE1")
        expect(page).to_have_url(re.compile(r"[?&]q=GENE1"))
        expect(page.locator("#rows .row-title").first).to_have_text("GENE1")

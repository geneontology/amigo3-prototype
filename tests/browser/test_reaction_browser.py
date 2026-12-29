"""Term overviews show associated reactions; shared reactions have their own pages."""

import pytest
from playwright.sync_api import expect

from amigo3.api import create_app


@pytest.mark.parametrize("width", [1440, 390])
def test_reaction_overview_and_browsing(browser, serve_app, reaction_data, width):
    with serve_app(create_app(reaction_data, "duckdb")) as base:
        context = browser.new_context(viewport={"width": width, "height": 1000})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(base + "/terms/GO:0047034#overview")
            card = page.locator(".reaction-card")
            expect(card).to_be_visible()
            expect(card.locator(".reaction-direction")).to_have_text("Direction unspecified")
            expect(card.locator(".reaction-participant")).to_have_count(5)
            expect(card.get_by_role("link", name="NAD(+)", exact=True)).to_have_attribute(
                "href", "/chemicals/CHEBI%3A57540"
            )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            card.get_by_text("Reaction source & association").click()
            expect(card.locator(".reaction-provenance")).to_contain_text("rdfs:seeAlso")
            card.get_by_role("link", name="Browse this term’s reactions").click()
            expect(page.locator("#rows .row")).to_have_count(1)
            page.locator("#rows .row-title").click()
            # The shared reaction page lists every associated term and its mapping direction.
            expect(page.locator("#resource-id")).to_have_text("RHEA:23260")
            expect(page.locator(".reaction-card")).to_be_visible()
            page.get_by_role("tab", name="GO terms (3)", exact=True).click()
            expect(page.locator("#go-terms tbody tr")).to_have_count(3)
            expect(page.locator("#go-terms")).to_contain_text("Left to right")
            page.go_back()
            expect(page.locator(".reaction-card")).to_be_visible()
            page.go_back()
            expect(page.locator("#rows .row")).to_have_count(1)
            assert not errors
        finally:
            context.close()


def test_term_with_several_directions_and_legacy_anchor(browser, serve_app, reaction_data):
    with serve_app(create_app(reaction_data, "duckdb")) as base:
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(base + "/terms/GO:0016301#reaction-GO%3A0016301%2Freaction%2FRHEA%3A23261")
            card = page.locator(".reaction-card")
            expect(card).to_have_count(1)
            expect(card).to_be_visible()
            expect(card.locator(".reaction-direction")).to_have_text("Direction unspecified · Left to right")
            expect(page.get_by_role("tab", name="Overview", exact=True)).to_have_attribute(
                "aria-selected", "true"
            )
            assert not errors
        finally:
            page.close()

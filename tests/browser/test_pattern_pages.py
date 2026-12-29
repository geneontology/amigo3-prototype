"""Definition cards, glyphs, GO terms on entity pages, and reaction tabs in the browser.

Nesting and conjugate-form matching are covered by tests/test_patterns.py against the API;
this reuses the biology build (no extra fixture build) to keep the browser job's budget.
"""

import re

from playwright.sync_api import expect

from amigo3.api import create_app


def test_patterns_and_reaction_tabs(browser, serve_app, biology_data):
    with serve_app(create_app(biology_data, "duckdb")) as base:
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(base + "/terms/GO:0030217")
            card = page.locator(".pattern-card")
            expect(card.locator(".pattern-lineage")).to_have_text("Cell type process › Cell differentiation")
            expect(card.get_by_role("img", name="Cell differentiation")).to_be_visible()

            # Rhea associations make NAD(+) the subject of reaction activity patterns.
            page.goto(base + "/chemicals/CHEBI:57540#go-patterns")
            expect(page.locator("#pattern-status")).to_have_text("2 GO term patterns")
            chip = page.locator("[data-pattern='ReactionActivity']")
            expect(chip.locator("svg.pattern-glyph")).to_be_visible()

            # A slow response for an earlier selection must not overwrite a later one.
            held = []
            page.route(
                "**/api/query",
                lambda route: (
                    held.append(route) if '"type"' in (route.request.post_data or "") else route.continue_()
                ),
            )
            chip.click()
            page.locator("[data-pattern='']").click()
            expect(page.locator("#pattern-status")).to_have_text("2 GO term patterns")
            expect(page.locator("[data-pattern='']")).to_have_attribute("aria-pressed", "true")
            for route in held:
                route.continue_()
            page.wait_for_timeout(300)
            expect(page.locator("[data-pattern='']")).to_have_attribute("aria-pressed", "true")
            expect(page.locator("#pattern-results tbody tr")).to_have_count(2)
            assert "pattern_lineage" not in page.locator("#pattern-browse").get_attribute("href")
            page.unroute("**/api/query")

            # The patterns collection is not a tab, but a link still opens it, with its own tab.
            page.goto(base + "/?collection=term_patterns")
            expect(page.locator(".pattern-row-title svg.pattern-glyph").first).to_be_visible()
            expect(page.locator('.tabs [data-collection="term_patterns"]')).to_be_visible()

            # One tab for reactions, chemicals and cell types, with a switcher beneath it.
            page.goto(base + "/")
            for hidden in (
                "term_patterns",
                "differentiations",
                "reaction_participants",
                "reactions",
                "chemicals",
            ):
                expect(page.locator(f'.tabs [data-collection="{hidden}"]')).to_have_count(0)
            expect(page.locator("#tab-group")).to_be_hidden()
            group = page.locator(".tabs [data-tab-group]")
            expect(group).to_have_count(1)
            expect(group).to_contain_text("Reactions, chemicals & cell types")
            group.click()
            expect(group).to_have_attribute("aria-selected", "true")
            expect(page.locator('#tab-group [data-group-member="reactions"]')).to_have_attribute(
                "aria-pressed", "true"
            )
            expect(page.locator("#rows .row").first).to_contain_text("RHEA:")
            page.locator('#tab-group [data-group-member="chemicals"]').click()
            expect(page).to_have_url(re.compile("collection=chemicals"))
            expect(group).to_have_attribute("aria-selected", "true")
            # Leaving and coming back returns to the collection last chosen in the group.
            page.locator('.tabs [data-collection="genes"]').click()
            expect(page.locator("#tab-group")).to_be_hidden()
            group.click()
            expect(page.locator('#tab-group [data-group-member="chemicals"]')).to_have_attribute(
                "aria-pressed", "true"
            )
            # GO terms facet by pattern class, as a tree with the schema's titles.
            page.locator('.tabs [data-collection="terms"]').click()
            expect(page.locator('[data-hierarchy="pattern_lineage"]')).to_contain_text("Cell type process")

            page.goto(base + "/reactions/RHEA:23260")
            for name in ("Neighbors", "Annotations", "Classification"):
                expect(page.get_by_role("tab", name=name, exact=False)).to_be_visible()
            page.get_by_role("tab", name="Neighbors", exact=False).click()
            expect(page.locator("#reaction-neighbors")).to_contain_text("Currency chemicals")
            page.get_by_role("tab", name="Classification", exact=True).click()
            expect(page.locator(".classification-chain").first).to_contain_text("molecular function")
            page.get_by_role("tab", name="Annotations", exact=False).click()
            expect(page.locator("#annotations")).to_contain_text("protein kinase activity")
            # Browse all lands on exactly the positive annotations the card counted.
            link = page.locator("#annotations a", has_text="Browse all").first
            counted = int(link.inner_text().split()[2])
            link.click()
            expect(page.locator(".row")).to_have_count(counted)
            page.go_back()

            # Phone width: the new cards and tabs must not scroll the page sideways.
            page.set_viewport_size({"width": 390, "height": 900})
            for path in ("/terms/GO:0030217", "/chemicals/CHEBI:57540#go-patterns", "/reactions/RHEA:23260"):
                page.goto(base + path)
                expect(page.locator("#resource-content")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), path
            assert not errors
        finally:
            context.close()

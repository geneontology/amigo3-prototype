"""Proposed taxon constraints and component signatures in the term Overview."""

import pytest
from playwright.sync_api import expect

from amigo3.api import create_app


def test_term_overview_shows_go_taxon_constraints(browser, serve_app, taxon_data):
    with serve_app(create_app(taxon_data, "duckdb")) as base:
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/terms/GO:0007260")
        line = page.locator("#overview #go-taxon-constraints")
        expect(line).to_contain_text(
            # Asserted on two ancestors, listed once.
            "Only in Eukaryota ↗ NCBITaxon:2759 (on cell surface receptor signaling pathway via JAK-STAT GO:0007259 and 1 more)"
        )
        expect(line).to_contain_text(
            "Never in Fungi ↗ NCBITaxon:4751 (on cell surface receptor signaling pathway via JAK-STAT"
        )
        expect(line.get_by_role("link", name="Fungi ↗")).to_have_attribute(
            "href", "https://www.ncbi.nlm.nih.gov/Taxonomy/Browser/wwwtax.cgi?id=4751"
        )
        # The yeast row breaks never in Fungi; the link opens it alone.
        line.get_by_role("link", name="1 annotation violates these →").click()
        expect(page.locator("#status")).to_contain_text("1 annotation")
        page.goto(base + "/terms/GO:0004672")
        expect(page.locator("#resource-title")).to_have_text("protein kinase activity")
        expect(page.locator("#go-taxon-constraints")).to_have_count(0)
        assert not errors
        page.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_term_overview_shows_proposals(browser, serve_app, taxon_data, width):
    with serve_app(create_app(taxon_data, "duckdb")) as base:
        context = browser.new_context(viewport={"width": width, "height": 1000})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(base + "/terms/GO:0007259")
            # In Overview, not a tab of its own.
            expect(page.get_by_role("tab", name="Overview")).to_have_attribute("aria-selected", "true")
            assert not page.get_by_role("tab", name="Proposed", exact=False).count()
            card = page.locator("#taxon-proposal-TPV-001")
            expect(card.get_by_role("heading", name="Never in Nematoda NCBITaxon:6231")).to_be_visible()
            expect(card).to_contain_text("A proposal, not a GO taxon constraint.")
            expect(card).to_contain_text("Proposed addition TPV-001")
            # Compared with GO's real constraints, though AIGR records none.
            expect(card).not_to_contain_text("GO asserts no constraint")
            comparison = card.locator(".go-constraint-comparison")
            expect(comparison).to_contain_text("Duplicates GO’s never in Nematoda ↗")
            expect(comparison).to_contain_text(
                "Would tighten GO’s only in Eukaryota ↗ NCBITaxon:2759 (also on 1 ancestor)"
            )
            expect(card.locator("blockquote").first).to_contain_text(
                "no conserved homolog of the JAK kinases"
            )
            card.get_by_text("2 loaded annotations to this term or a descendant are from Nematoda").click()
            expect(card.get_by_role("row", name="sta-2")).to_contain_text("No")
            card.get_by_text("Would block 9 listed annotations").click()
            expect(card.get_by_role("link", name="sta-1 (IBA)")).to_be_visible()
            only = page.locator("#taxon-proposal-TPV-003")
            expect(only.get_by_role("heading", name="Only in Metazoa NCBITaxon:33208")).to_be_visible()
            expect(only.locator(".taxon-wrong-blocks")).to_contain_text(
                "tyrosine phosphorylation of STAT protein"
            )
            signature = page.locator("#taxon-signature-jak_stat")
            expect(signature.get_by_role("heading", name="Requires Janus kinase (JAK)")).to_be_visible()
            expect(signature.get_by_role("link", name="PTHR45807", exact=True)).to_have_attribute(
                "href", "/families/PANTHER%3APTHR45807"
            )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            # A listed block opens the gene page at its annotation row.
            card.get_by_role("link", name="sta-1 (IBA)").click()
            expect(page.locator("[id^='annotation-worm_gaf']").first).to_be_visible()
            page.goto(base + "/terms/GO:0007260")
            inherited = page.locator("#taxon-proposal-TPV-003")
            expect(inherited).to_contain_text(
                "proposed on cell surface receptor signaling pathway via JAK-STAT"
            )
            expect(inherited).to_contain_text(
                "1 loaded annotation to this term or a descendant is from outside Metazoa"
            )
            page.goto(base + "/terms/GO:0004672")
            expect(page.locator("#resource-title")).to_have_text("protein kinase activity")
            expect(page.locator("#taxon-proposals")).to_have_count(0)
            assert not errors
        finally:
            context.close()

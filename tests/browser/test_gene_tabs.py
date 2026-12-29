"""Gene panels, review summaries, and bookmarks work together on all screen sizes."""

import re

import pytest
from playwright.sync_api import expect


@pytest.mark.parametrize("width", [1440, 390])
def test_gene_tabs_navigation_and_sources(page, width):
    page.set_viewport_size({"width": width, "height": 844})
    page.goto("/genes/HGNC:1")
    expect(page.get_by_role("tab")).to_have_text(
        [
            "Annotations (32)",
            "Predictions (0)",
            "Pathways (2)",
            "Evolution (1)",
            re.compile(r"Reports \(\d+\)"),
        ]
    )
    expect(page.get_by_role("tabpanel")).to_have_count(1)
    expect(page.get_by_role("tabpanel", name="Annotations (32)")).to_be_visible()
    expect(page.get_by_role("tab", name="Core Functions")).to_have_count(0)
    expect(page.locator(".gene-intro #review-overview")).to_have_text(
        "Frozen review summary.GENE1 · review source"
    )
    expect(page.locator("#gene-stats")).to_have_count(0)

    page.get_by_role("tab", name="Annotations (").click()
    page.locator("#review-filter").select_option("MODIFY")
    expect(page.locator("#annotation-list .gene-annotation")).to_have_count(1)
    expect(page.get_by_role("tab", name="Annotations (32)")).to_be_visible()
    page.get_by_role("tab", name="Pathways").click()
    expect(page.locator('#gene-related a[href^="/gocams/"]').first).to_be_visible()
    expect(page.locator('#gene-related a[href^="/modules/"]').first).to_be_visible()
    expect(page.locator('#gene-related a[href^="/families/"]')).to_have_count(0)
    expect(page.locator('#gene-related a[href^="/reports/"]')).to_have_count(0)
    page.get_by_role("tab", name="Reports").click()
    expect(page.locator('#gene-reports a[href^="/reports/"]').first).to_be_visible()
    expect(page.get_by_role("tabpanel")).to_have_count(1)
    page.go_back()
    expect(page.get_by_role("tabpanel", name="Pathways")).to_be_visible()
    page.go_back()
    expect(page.locator("#review-filter")).to_have_value("MODIFY")
    page.reload()
    expect(page.get_by_role("tabpanel", name="Annotations (")).to_be_visible()

    tab = page.get_by_role("tab", name="Annotations (")
    tab.focus()
    tab.press("ArrowRight")
    expect(page.get_by_role("tab", name="Predictions (0)")).to_be_focused()
    expect(page.locator("#gene-prediction-count")).to_contain_text("No preloaded predictions")
    page.keyboard.press("ArrowRight")
    expect(page.get_by_role("tab", name="Pathways")).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(page.get_by_role("tab", name="Evolution (1)")).to_be_focused()
    expect(page.locator('#gene-evolution a[href^="/families/"]')).to_be_visible()
    expect(
        page.locator('#gene-evolution a[href^="/gocams/"], #gene-evolution a[href^="/modules/"]')
    ).to_have_count(0)
    page.keyboard.press("End")
    expect(page.get_by_role("tabpanel", name="Reports")).to_be_visible()
    page.keyboard.press("Home")
    expect(page.get_by_role("tabpanel", name="Annotations (32)")).to_be_visible()

    page.locator("#review-overview .source-ref").click()
    expect(page.get_by_role("tabpanel", name="Reports")).to_be_visible()
    expect(page.locator(".review-source")).to_be_in_viewport()
    page.reload()
    expect(page.locator(".review-source")).to_be_in_viewport()
    page.goto("/genes/HGNC:1#related")
    expect(page.get_by_role("tabpanel", name="Pathways")).to_be_visible()
    page.get_by_role("tab", name="Evolution").click()
    page.reload()
    expect(page.get_by_role("tabpanel", name="Evolution (1)")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [1440, 390])
def test_review_description_expands_in_header(page, width):
    page.set_viewport_size({"width": width, "height": 844})
    description = "A reviewed gene description with supporting biological context. " * 15

    def long_review(route):
        response = route.fetch()
        data = response.json()
        data["reviews"][0]["document"]["description"] = description
        data["reviews"][0]["document"]["core_functions"] = [{"description": "Reviewed kinase activity."}]
        route.fulfill(response=response, json=data)

    page.route("**/api/genes/HGNC%3A1", long_review)
    page.goto("/genes/HGNC:1")
    summary = page.locator(".gene-intro #review-description-0")
    expect(summary).to_be_visible()
    expect(page.get_by_role("tab", name="Core Functions (1)")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#core-functions")).to_contain_text("Reviewed kinase activity.")
    preview = summary.inner_text()
    assert len(preview) <= 321 and preview.endswith("…")
    button = page.get_by_role("button", name="[more…]", exact=True)
    button.click()
    expect(summary).to_have_text(description.strip())
    expect(page.get_by_role("button", name="[less]", exact=True)).to_have_attribute("aria-expanded", "true")
    page.get_by_role("button", name="[less]", exact=True).click()
    expect(summary).to_have_text(preview)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_gene_without_review_has_useful_empty_panels(page):
    page.goto("/genes/HGNC:3#overview")
    expect(page.locator("#gene-content")).to_be_visible()
    expect(page.locator("#review-overview")).to_be_hidden()
    expect(page.get_by_role("button", name="[more…]", exact=True)).to_have_count(0)
    expect(page.get_by_role("tab")).to_have_text(
        ["Annotations (0)", "Predictions (0)", "Pathways (0)", "Evolution (0)", "Reports (0)"]
    )
    expect(page.locator("#overview")).to_be_hidden()
    expect(page.get_by_role("tabpanel", name="Annotations (")).to_be_visible()
    expect(page.locator("#annotation-list")).to_contain_text("No annotations")
    page.get_by_role("tab", name="Pathways").click()
    expect(page.locator("#gene-related")).to_contain_text("No linked pathways")
    page.get_by_role("tab", name="Evolution").click()
    expect(page.locator("#gene-evolution")).to_contain_text("No linked families")
    page.get_by_role("tab", name="Reports").click()
    expect(page.locator("#review-provenance")).to_contain_text("No review documents")


def patch_gene(page, change):
    def handle(route):
        data = route.fetch().json()
        change(data)
        route.fulfill(json=data)

    page.route("**/api/genes/**", handle)


def test_every_annotation_reference_links_to_the_review_bibliography(page):
    def two_references(data):
        data["annotations"][0]["references"] = ["PMID:123", "PMID:456"]
        data["reviews"][0]["document"]["references"] = [
            {"id": "PMID:123", "title": "First"},
            {"id": "PMID:456", "title": "Second"},
        ]

    patch_gene(page, two_references)
    page.goto("/genes/HGNC:1#annotations")
    links = page.locator(".gene-annotation .annotation-references").filter(has_text="PMID:456").locator("a")
    expect(links).to_have_count(2)
    expect(links.nth(0)).to_have_class("review-citation")
    expect(links.nth(1)).to_have_class("review-citation")
    expect(links.nth(1)).to_have_attribute("href", re.compile(r"^#reference-.+-1$"))
    page.get_by_role("tab", name="References (2)").click()
    second = page.locator("#reference-list article").filter(has_text="Second")
    expect(second.locator(".citation-contexts summary")).to_contain_text("Cited in 1 contexts")


def test_more_review_filters_after_using_a_hierarchy_facet(page):
    page.goto("/genes/HGNC:1#annotations")
    expect(page.locator(".gene-annotation").first).to_be_visible()
    page.locator('[data-hierarchy-mode="flat"]').first.click()
    expect(page.locator('[data-hierarchy-mode="flat"]').first).to_have_attribute("aria-pressed", "true")
    page.locator('[data-group-more="review"]').click()
    expect(page.locator('[data-facet-field="review_has_support"]')).to_be_visible()
    expect(page.locator("[data-group-more]")).to_have_count(0)


def test_deep_link_reveals_annotation_hidden_by_default_filter(page):
    def redundant(data):
        data["annotations"][0]["is_redundant"] = True

    patch_gene(page, redundant)
    annotation = page.request.get("/api/genes/HGNC%3A1").json()["annotations"][0]["id"]
    page.goto("/genes/HGNC:1#annotation-" + annotation)
    expect(page.locator(f'[id="annotation-{annotation}"]')).to_be_in_viewport()
    expect(page.locator("#annotation-tally")).to_have_text("All 32 annotations")


def test_summary_box_opens_exactly_the_rows_it_counts(page):
    def negate(data):
        data["annotations"][1]["negation"] = True

    patch_gene(page, negate)
    page.goto("/genes/HGNC:1#annotations")
    for negated, count in ((True, 1), (False, 30)):
        page.locator('[data-annotation-view="summary"]').click()
        box = page.locator('.term-summary-box[data-term-id="GO:0004672"]')
        box = (
            box.filter(has=page.locator(".negative"))
            if negated
            else box.filter(has_not=page.locator(".negative"))
        )
        expect(box.locator(".inspect-term-rows")).to_have_text(re.compile(rf"^{count} annotations? →$"))
        box.locator(".inspect-term-rows").click()
        # The proposed replacement on the GO:0003674 row also names this term; it must not match.
        expect(page.locator("#annotation-list .gene-annotation")).to_have_count(count)
        expect(page.locator("#annotation-list .annotation-term-id").first).to_have_text("GO:0004672")
        expect(page.locator("#annotation-list .gene-annotation .negative")).to_have_count(1 if negated else 0)
        expect(page.locator("#chips")).to_contain_text("GO:0004672")
        expect(page.locator('[data-facet-field="ontology_class_id"]')).to_have_count(0)
        page.locator("#reset-annotations").click()
        expect(page.locator("#annotation-tally")).to_have_text("All 32 annotations")

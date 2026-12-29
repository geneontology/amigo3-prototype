"""The Dynamics tab's flux (FBA) engine on a module with a curated constraint-based model."""

from playwright.sync_api import expect

GLYCEROL = "/modules/MODULE%3Aglycerol_metabolism"


def flux_row(page, label):
    return page.locator("#fba-fluxes tr", has=page.get_by_role("button", name=label, exact=True))


def flux_cell(page, label):
    return flux_row(page, label).locator("td").nth(3)


def test_flux_engine_scenarios_levels_and_url(page):
    page.goto(GLYCEROL + "#dynamics")
    # A module with a CONSTRAINT_BASED model opens on the flux engine.
    expect(page.get_by_role("button", name="Flux balance (FBA)")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#fba-balance")).to_contain_text("mass balanced")
    expect(page.locator("#fba-balance")).to_contain_text("uptake 100 = export 100")
    pills = page.locator("#fba-pills .fba-pill")
    expect(pills).to_have_count(6)
    expect(page.locator("#fba-pills .chk-fail")).to_have_count(0)

    # The GUT1-GUT2 scenario: every curated expectation holds.
    pills.filter(has_text="GUT1-GUT2 dominant").click()
    expect(page.locator("#fba-scenario .chk-ok")).to_have_count(8)
    expect(page.locator("#fba-scenario .chk-fail")).to_have_count(0)
    expect(flux_cell(page, "FAD-dependent glycerol-3-phosphate dehydrogenase")).to_have_text("100")

    # Knocking out GUT2 by its slider reroutes glycerol through dihydroxyacetone.
    slider = page.locator('[data-level="g3p_quinone_dehydrogenase_step"]')
    slider.fill("0")
    expect(flux_cell(page, "FAD-dependent glycerol-3-phosphate dehydrogenase")).to_have_text("0.0")
    expect(flux_cell(page, "Dihydroxyacetone kinase")).to_have_text("100")
    expect(page.locator("#fba-scenario")).to_contain_text("You have changed")
    expect(page.locator("#fba-scenario .chk-fail").first).to_be_visible()
    expect(page.locator("#fba-balance")).to_contain_text("mass balanced")
    assert "level=g3p_quinone_dehydrogenase_step%3A0" in page.url

    # The settings survive a reload, and the Boolean engine is one click away.
    page.reload()
    expect(flux_cell(page, "Dihydroxyacetone kinase")).to_have_text("100")
    page.get_by_role("button", name="Boolean network").click()
    expect(page.locator("#bool-pane")).to_be_visible()
    expect(page.locator("#fba-pane")).to_be_hidden()
    expect(page.locator("#bool-canvas")).to_be_visible()
    assert "engine=boolean" in page.url


def test_find_modules_with_flux_models(page):
    page.goto("/?collection=modules")
    facet = page.locator('[data-facet-field="has_fba_model"]')
    facet.locator("label", has_text="Yes").get_by_role("checkbox").check()
    rows = page.locator("#rows .row")
    expect(rows).to_have_count(1)
    page.locator('[data-display="dynamics"]').click()
    expect(rows.first.locator('[data-field="fba_status"]')).to_contain_text("solves")
    expect(rows.first.locator('[data-field="fba_scenarios_passing"]')).to_contain_text("5")


def test_parallel_handoffs_are_one_arrow_with_their_total_flux(page):
    """Two handoffs between the same steps: the solver sends the flux through one, the arrow shows it."""

    def double(route):
        data = route.fetch().json()
        transitions = data["model"]["transitions"]
        data["model"]["transitions"] = transitions + [{**t, "predicate": "HAS_INPUT"} for t in transitions]
        route.fulfill(json=data)

    page.route("**/api/fba?*", double)
    page.goto(GLYCEROL + "#dynamics")
    expect(page.locator("#fba-balance")).to_contain_text("uptake 100 = export 100")
    arrows = page.evaluate(
        """document.getElementById('fba-canvas')._cyreg.cy.edges('.flow').map(e => ({
            pair: e.source().id() + ' ' + e.target().id(), live: e.hasClass('live'), removed: e.hasClass('removed'),
            flux: Number(e.data('label') || 0), from: Number(e.source().data('label').split('\\n')[1]),
            outgoing: e.source().outgoers('edge.flow').length}))"""
    )
    assert arrows and len({a["pair"] for a in arrows}) == len(arrows)
    assert not any(a["removed"] for a in arrows)
    # A step with a single way on hands over everything it carries.
    single = [a for a in arrows if a["outgoing"] == 1]
    assert any(a["live"] for a in single)
    assert all(a["flux"] == a["from"] and a["live"] == (a["from"] > 0) for a in single)

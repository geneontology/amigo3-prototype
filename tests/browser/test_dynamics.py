"""Module pages simulate the module's wiring, take perturbations, and keep them bookmarkable."""

from playwright.sync_api import expect

from amigo3.boolean import translate


def effect_row(page, label):
    return page.locator("#bool-effects tr", has=page.get_by_role("button", name=label, exact=True))


def test_knockout_changes_long_run_behaviour(page):
    page.goto("/modules/MODULE%3Aerk_cascade#dynamics")
    expect(page.get_by_role("tabpanel")).to_have_attribute("id", "panel-dynamics")
    expect(page.locator("#bool-canvas canvas").first).to_be_visible()
    expect(page.locator("#bool-attractor-note")).to_contain_text("Exact")
    erk = effect_row(page, "ERK1/ERK2 MAP kinase activation")
    expect(erk.locator(".eff")).to_contain_text("same")
    effect_row(page, "RAF MAP kinase kinase kinase activation").get_by_role("button").first.click()
    page.locator("#bool-inspector").get_by_role("button", name="✕ Knock out").click()
    expect(page.locator("#bool-perturbations")).to_contain_text("knocked out")
    expect(erk.locator(".eff")).to_contain_text("down")
    expect(erk.locator("td").nth(1)).to_contain_text("cycles")
    assert "ko=raf_map3k" in page.url
    page.get_by_role("button", name="▶ Play").click()
    expect(page.locator("#bool-clock")).to_contain_text("steady", timeout=15000)
    page.reload()
    expect(page.locator("#bool-perturbations")).to_contain_text("knocked out")
    page.select_option("#bool-view", "effect")
    expect(page.locator("#bool-timeline svg")).to_be_visible()


def test_find_gene_and_toggle_input(page):
    page.goto("/modules/MODULE%3Arelay#dynamics")
    expect(page.locator("#bool-attractor-note")).to_contain_text("Exact")
    page.fill("#bool-find", "GENE2")
    page.press("#bool-find", "Enter")
    expect(page.locator("#bool-inspector h3")).to_have_text("Kinase step")
    expect(page.locator("#bool-inspector a", has_text="GENE2")).to_be_visible()
    expect(effect_row(page, "Response").locator("td").nth(2)).to_contain_text("stays on")
    page.locator("#bool-inputs input").uncheck()
    expect(effect_row(page, "Response").locator("td").nth(2)).to_contain_text("stays off")
    assert "off=signal" in page.url


def test_curated_scenarios_and_their_expectations(page):
    page.goto("/modules/MODULE%3Aerk_cascade#dynamics")
    # Opens on the first scenario whose curated outcome cycles.
    expect(page.locator("#bool-scenario")).to_have_value("sustained_stimulus")
    expect(page.locator(".chk-ok").first).to_be_visible()
    expect(page.locator(".chk-fail")).to_have_count(0)
    page.select_option("#bool-scenario", "feedback_cut")
    assert "scenario=feedback_cut" in page.url
    expect(page.locator("#bool-scenario-detail")).to_contain_text("Connections removed")
    expect(page.locator(".chk-list")).to_contain_text("every attractor is a steady state")
    expect(page.locator(".chk-fail")).to_have_count(0)
    expect(effect_row(page, "ERK1/ERK2 MAP kinase activation").locator("td").nth(2)).to_contain_text(
        "stays on"
    )
    page.reload()
    expect(page.locator("#bool-scenario")).to_have_value("feedback_cut")
    # Changing the curated settings is flagged; expectations still describe the curated run.
    effect_row(page, "MEK1/MEK2 MAP kinase kinase activation").get_by_role("button").first.click()
    page.locator("#bool-inspector").get_by_role("button", name="✕ Knock out").click()
    expect(page.locator("#bool-scenario-detail")).to_contain_text("You have changed")
    # Putting the curated settings back, in whatever order, is not a change.
    page.select_option("#bool-scenario", "feedback_cut")
    expect(page.locator("#bool-perturbations li")).to_have_count(2)
    expect(page.locator("#bool-scenario-detail")).not_to_contain_text("You have changed")
    page.locator("#bool-perturbations li").first.get_by_role("button").click()
    expect(page.locator("#bool-scenario-detail")).to_contain_text("You have changed")
    effect_row(page, "DUSP/MKP dephosphorylation of ERK").get_by_role("button").first.click()
    page.locator("#bool-inspector").get_by_role("button", name="✕ Knock out").click()
    expect(page.locator("#bool-perturbations li")).to_have_count(2)
    expect(page.locator("#bool-scenario-detail")).not_to_contain_text("You have changed")
    page.select_option("#bool-scenario", "")
    expect(page.locator("#bool-scenario-detail")).to_contain_text("Free play")


def test_declared_logic_and_omitted_regulator(page):
    page.goto("/modules/MODULE%3Ajak_stat_signaling#dynamics")
    expect(page.locator("#bool-attractor-note")).to_contain_text("Exact")
    expect(page.locator(".chk-fail")).to_have_count(0)
    effect_row(page, "STAT-dependent transcription").get_by_role("button").first.click()
    expect(page.locator("#bool-inspector")).to_contain_text("activation_logic")
    expect(page.locator("#bool-inspector")).to_contain_text("Leaves out")


def test_controls_respond_while_playing(page):
    page.goto("/modules/MODULE%3Aerk_cascade#dynamics")
    expect(page.locator("#bool-attractor-note")).to_contain_text("Exact")
    effect_row(page, "RAF MAP kinase kinase kinase activation").get_by_role("button").first.click()
    knockout = page.locator("#bool-inspector").get_by_role("button", name="✕ Knock out")
    page.get_by_role("button", name="▶ Play").click()
    page.wait_for_timeout(600)
    # The same button element survives ticks, so a click mid-run lands.
    handle = knockout.element_handle()
    page.wait_for_timeout(600)
    assert handle.evaluate("node => node.isConnected")
    knockout.click()
    expect(page.locator("#bool-perturbations")).to_contain_text("knocked out")


def test_fast_tab_switching_mounts_once(page):
    """Leaving and re-entering the tab while /api/boolean is in flight sets the tab up once."""
    held = []
    page.route("**/api/boolean?*", lambda route: held.append(route))
    page.goto("/modules/MODULE%3Aerk_cascade#structure")
    page.get_by_role("tab", name="Dynamics").click()
    page.get_by_role("tab", name="Structure").click()
    page.get_by_role("tab", name="Dynamics").click()
    page.wait_for_timeout(300)
    assert len(held) == 1
    held[0].continue_()
    expect(page.locator("#bool-attractor-note")).to_contain_text("Exact")
    effect_row(page, "RAF MAP kinase kinase kinase activation").get_by_role("button").first.click()
    page.locator("#bool-inspector").get_by_role("button", name="✕ Knock out").click()
    expect(page.locator("#bool-perturbations")).to_contain_text("knocked out")


def test_faulty_logic_is_reported(page):
    page.goto("/modules/MODULE%3Arelay_logic#dynamics")
    expect(page.locator("#bool-logic-problems")).to_contain_text("regulator kinase is not used")
    effect_row(page, "Response").get_by_role("button").first.click()
    expect(page.locator("#bool-inspector")).to_contain_text("Default rule")


def test_scenario_that_disconnects_a_step(page):
    """A removed connection that leaves a step with nothing holds it off, as ai-gene-review drops it."""
    page.goto("/modules/MODULE%3Aconformance_declared_logic?scenario=modulator_connection_removed#dynamics")
    expect(page.locator("#bool-attractor-note")).to_contain_text("Exact")
    expect(page.locator("#bool-scenario-detail")).to_contain_text("held off: Modulator")
    expect(page.locator(".chk-ok").first).to_be_visible()
    expect(page.locator(".chk-fail")).to_have_count(0)
    expect(page.locator("#bool-inputs")).not_to_contain_text("Modulator")
    # Holding the disconnected step off is the scenario's doing, not a change by the reader.
    expect(page.locator("#bool-scenario-detail")).to_contain_text("Curated expectations")
    expect(page.locator("#bool-scenario-detail")).not_to_contain_text("You have changed")


def test_find_modules_with_curated_dynamics(page):
    page.goto("/?collection=modules")
    status = page.locator('[data-facet-field="dynamics_status"]')
    status.locator("label", has_text="simulable").get_by_role("checkbox").check()
    curated = page.locator('[data-facet-field="has_boolean_scenarios"]')
    curated.locator("label", has_text="Yes").get_by_role("checkbox").check()
    expect(page.locator("#status strong")).to_have_text("3")
    page.locator("#result-sort").select_option("curated_dynamics")
    page.locator('[data-display="dynamics"]').click()
    rows = page.locator("#rows .row")
    expect(rows).to_have_count(3)
    expect(rows.first.locator('[data-field="boolean_scenario_count"]')).to_contain_text("6")
    expect(rows.first.locator('[data-field="expected_attractor_kinds"]')).to_contain_text("CYCLIC")
    # The scenario range intersects the categorical facets, and survives a shared URL.
    facet = page.locator('[data-range-field="boolean_scenario_count"]')
    low = facet.locator('[data-range-input="low"]')
    low.fill("6")
    low.dispatch_event("change")
    expect(rows).to_have_count(2)
    high = page.locator('[data-range-field="boolean_variable_count"] [data-range-input="high"]')
    high.fill("10")
    high.dispatch_event("change")
    expect(rows).to_have_count(1)
    page.reload()
    expect(rows).to_have_count(1)
    expect(page.locator("#result-sort")).to_have_value("curated_dynamics")
    expect(page.locator('[data-display="dynamics"]')).to_have_attribute("aria-pressed", "true")
    link = rows.first.locator('[data-field="dynamics_status"] a')
    expect(link).to_have_attribute("href", "/modules/MODULE%3Aerk_cascade#dynamics")
    link.click()
    expect(page.get_by_role("tabpanel")).to_have_attribute("id", "panel-dynamics")
    expect(page.locator("#bool-scenario")).to_have_value("sustained_stimulus")


def test_large_network_reports_a_switch_as_depending_on_history(page):
    """Above the exact limit the table still tells a toggle from a cycle, and the note counts the outcomes."""
    steps = ["left", "right", *(f"s{i}" for i in range(20))]
    links = [("left", "right", "NEGATIVELY_REGULATES"), ("right", "left", "NEGATIVELY_REGULATES")]
    links += [(a, b, "CAUSES") for a, b in zip(["left", *steps[2:]], steps[2:], strict=False)]
    network = translate(
        {
            "module": {
                "id": "m",
                "parts": [{"node": {"id": s, "label": s}} for s in steps],
                "connections": [{"source": a, "target": b, "connection_type": c} for a, b, c in links],
            }
        }
    )
    page.route(
        "**/api/boolean?*",
        lambda route: route.fulfill(json={**route.fetch().json(), **network}),
    )
    page.goto("/modules/MODULE%3Arelay#dynamics")
    expect(page.locator("#bool-attractor-note")).to_contain_text(
        "Estimated from long asynchronous runs, which settled in 2 different ways: this network has 22 free steps"
    )
    for step in ("left", "right", "s19"):
        expect(effect_row(page, step).locator("td").nth(2)).to_contain_text("depends on history 50% on")


def test_self_regulation_is_reported(page):
    parts = [{"node": {"id": i, "label": i}} for i in ("a", "b")]
    connections = [
        {"source": "a", "target": "b", "connection_type": "CAUSES"},
        {"source": "b", "target": "b", "connection_type": "NEGATIVELY_REGULATES"},
    ]
    network = translate({"module": {"id": "m", "parts": parts, "connections": connections}})
    page.route("**/api/boolean?*", lambda route: route.fulfill(json=network))
    page.goto("/modules/MODULE%3Arelay#dynamics")
    note = page.locator("#bool-self-regulation")
    expect(note).to_contain_text("not simulated")
    expect(note).to_contain_text("b → b (NEGATIVELY_REGULATES)")


def test_no_self_regulation_note_without_one(page):
    page.goto("/modules/MODULE%3Arelay#dynamics")
    expect(page.locator("#bool-attractor-note")).to_contain_text("Exact")
    expect(page.locator("#bool-self-regulation")).to_be_hidden()

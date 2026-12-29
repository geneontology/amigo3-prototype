"""Spatial views retain assertions, evidence, exports and the causal fallback."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

from amigo3.gocam_graph import activity_graph
from tests.browser.waiting import wait_until

FIXTURES = Path(__file__).parents[1] / "fixtures/spatial"
CY = "document.getElementById('pathway-canvas')._cy"
SCENE = "document.getElementById('pathway-canvas')._scene"


def model_route(page, identifier):
    data = page.request.get("/api/resources/gocams/gomodel:test").json()
    model = json.loads((FIXTURES / f"{identifier}.json").read_text())
    data["record"].update(id=model["id"], label=model["title"])
    data["documents"] = {"model": model}
    data["labels"] = {o["id"]: o.get("label", o["id"]) for o in model["objects"]}
    data["activity_graph"] = activity_graph(data["documents"]["model"])
    page.route("**/api/resources/gocams/*", lambda route: route.fulfill(json=data))
    return model


@pytest.mark.parametrize(
    "identifier", ["67c10cc400009089", "59cc772c00000000", "59dc728000000351", "62b4ffe300004795"]
)
def test_real_spatial_layout_evidence_and_causal_roundtrip(page, identifier):
    model = model_route(page, identifier)
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial#graph")
    expect(page.locator('#pathway-canvas[data-view="spatial"][data-spatial-ready="true"]')).to_be_visible()
    expect(page.locator(".spatial-example-notice")).to_contain_text("not GO-CAM assertions")
    assert page.evaluate(CY + ".nodes('.activity').length") == len(model["activities"])
    assert page.evaluate(CY + ".edges().length") == len(activity_graph(model)["edges"])
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []
    assert page.evaluate(CY + ".nodes('.activity').every(n=>n.locked())")
    expect(page.locator("#graph-direction")).to_be_disabled()
    receptor = page.evaluate(SCENE + ".glyphs.find(g=>g.role==='receptor').id")
    page.locator("#graph-activity").select_option(receptor)
    wait_until(page, CY + ".animated() === false")
    expect(page.locator(".spatial-placement:not(.spatial-context-evidence)")).to_contain_text(
        "membrane · receptor"
    )
    page.locator(".spatial-placement:not(.spatial-context-evidence) summary").click()
    expect(page.locator(".spatial-placement:not(.spatial-context-evidence)")).to_contain_text("GO:0005886")
    assert page.evaluate(CY + ".nodes('.spatial-region.faded').length") == 0
    page.locator("#graph-clear").click()
    page.locator("#graph-fit").click()
    with page.expect_download() as download:
        page.locator("#graph-export").click()
    assert download.value.suggested_filename.endswith("-spatial.png")
    assert download.value.path().read_bytes().startswith(b"\x89PNG")
    if identifier == "62b4ffe300004795":
        expect(page.locator("#graph-status")).to_contain_text("9 activities have unresolved placement")
        assert page.evaluate(SCENE + ".unplaced") == 9
    page.locator("#graph-view").select_option("causal")
    assert "layout=spatial" not in page.url
    assert page.evaluate(CY + ".nodes('.spatial-region').length") == 0
    assert page.evaluate(CY + ".nodes().every(n=>!n.locked())")
    expect(page.locator("#graph-direction")).to_be_enabled()
    page.locator("#graph-view").select_option("spatial")
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []


def test_spatial_mobile_reload_and_export(page, tmp_path):
    model = model_route(page, "67c10cc400009089")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial#graph")
    expect(page.locator('#pathway-canvas[data-view="spatial"]')).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.reload()
    expect(page.locator('#pathway-canvas[data-view="spatial"]')).to_be_visible()
    expect(page.locator("#graph-view")).to_have_value("spatial")
    page.locator("#graph-reset").click()
    page.locator("#graph-fit").click()
    page.locator("#pathway-viewer").screenshot(path=str(tmp_path / "spatial-mobile.png"))


def test_template_request_failure_keeps_causal_graph(page):
    model = model_route(page, "67c10cc400009089")
    page.route("**/assets/spatial-templates.json", lambda route: route.abort())
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial#graph")
    expect(page.locator('#pathway-canvas[data-spatial-ready="true"]')).to_be_visible()
    expect(page.locator("#graph-spatial-note")).to_contain_text("could not be loaded")
    assert page.evaluate(CY + ".nodes().length") == len(model["activities"])
    expect(page.locator('#graph-view option[value="spatial"]')).to_have_js_property("disabled", True)
    assert not page.evaluate(CY + ".destroyed()")


@pytest.mark.parametrize("spatial_requested", [False, True])
def test_missing_optional_spatial_library_keeps_causal_viewer(page, spatial_requested):
    model = model_route(page, "67c10cc400009089")
    page.route("**/spatial.js*", lambda route: route.abort())
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    query = "?layout=spatial" if spatial_requested else ""
    page.goto(f"/gocams/{model['id']}{query}#graph")
    expect(page.locator('#pathway-canvas[data-spatial-ready="true"]')).to_be_visible()
    assert not page.evaluate(CY + ".destroyed()")
    assert page.evaluate(CY + '.nodes(".activity").length') == len(model["activities"])
    expect(page.locator('#graph-view option[value="spatial"]')).to_have_js_property("disabled", True)
    assert not any(url.endswith("/api/spatial/ontology") for url in requests)
    page.locator("#graph-activity").select_option(model["activities"][0]["id"])
    expect(page.locator("#graph-inspector h3")).to_be_visible()
    page.locator("#graph-direction").select_option("TB")
    with page.expect_download() as download:
        page.locator("#graph-export").click()
    assert download.value.path().read_bytes().startswith(b"\x89PNG")


def test_spatial_layout_failure_falls_back_without_losing_source_graph(page):
    model = model_route(page, "67c10cc400009089")
    source = (Path(__file__).parents[2] / "src/amigo3/web/spatial.js").read_text()
    page.route(
        "**/spatial.js*",
        lambda route: route.fulfill(
            body=source + "\nAmigoSpatial.arrange=()=>{throw new Error('No feasible layout');};",
            content_type="application/javascript",
        ),
    )
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial#graph")
    expect(page.locator('#pathway-canvas[data-spatial-ready="true"]')).to_be_visible()
    expect(page.locator("#graph-spatial-note")).to_contain_text("No feasible layout")
    expect(page.locator("#graph-view")).to_have_value("causal")
    expect(page.locator("#graph-direction")).to_be_enabled()
    assert "layout=spatial" not in page.url
    assert page.evaluate(CY + ".nodes().length") == len(model["activities"])
    assert not page.evaluate(CY + ".destroyed()")


def wait_for_bounded_solver(page):
    # The live endpoint has a wall-clock budget. Under load, a documented timeout
    # is valid; an API/validation error is not. Optimality is tested separately.
    wait_until(
        page,
        """() => {
        const el=document.getElementById('pathway-canvas');
        return el?.dataset.spatialReady==='true' && el.dataset.view==='spatial' && el.dataset.solverStatus!=='pending';
    }""",
    )
    solver = page.locator("#pathway-canvas").get_attribute("data-solver")
    if solver == "z3":
        panels = page.evaluate(SCENE + ".mode === 'panels'")
        expect(page.locator("#graph-solver-note")).to_contain_text("hard rules satisfied")
        page.locator("#graph-solver-note summary").click()
        expect(page.locator("#graph-solver-note")).to_contain_text(
            "causal flow" if panels else "ligand alignment"
        )
    else:
        assert solver == "lanes"
        assert page.locator("#pathway-canvas").get_attribute("data-solver-status") == "fallback"
        note = page.locator("#graph-solver-note").inner_text()
        assert "did not prove an optimum" in note or "solver request timed out" in note, note
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []
    return page.evaluate(SCENE + ".solver.status") if solver == "z3" else solver


@pytest.mark.parametrize(
    "identifier", ["67c10cc400009089", "59cc772c00000000", "59dc728000000351", "62b4ffe300004795"]
)
def test_z3_placement_uses_same_scene_and_survives_reset(page, identifier):
    model = model_route(page, identifier)
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial&solver=z3#graph")
    first_solver = wait_for_bounded_solver(page)
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []
    expect(page.locator(".spatial-example-notice")).to_contain_text("not GO-CAM assertions")
    assert page.evaluate(CY + ".nodes('.activity').length") == len(model["activities"])
    expect(page.locator("#graph-placement")).to_have_value("z3")
    positions = page.evaluate(SCENE + ".layout.positions")
    page.locator("#graph-reset").click()
    reset_solver = wait_for_bounded_solver(page)
    # Only a proven optimum or the lanes are the same every time.
    if first_solver == reset_solver != "feasible":
        assert page.evaluate(SCENE + ".layout.positions") == positions
    if identifier == "62b4ffe300004795":
        assert page.evaluate(SCENE + ".unplaced") == 9
    page.locator("#graph-placement").select_option("lanes")
    expect(page.locator('#pathway-canvas[data-solver="lanes"]')).to_be_visible()
    assert "solver=z3" not in page.url
    expect(page.locator("#graph-solver-note")).to_be_hidden()
    page.locator("#graph-view").select_option("causal")
    expect(page.locator("#graph-placement-control")).to_be_hidden()


@pytest.mark.parametrize("failure", ["network", "unsat", "unknown"])
def test_z3_failure_retains_lane_layout_and_reports_reason(page, failure):
    model = model_route(page, "67c10cc400009089")
    if failure == "network":
        page.route("**/api/spatial/layout", lambda route: route.abort())
    else:
        page.route(
            "**/api/spatial/layout",
            lambda route: route.fulfill(json={"status": failure, "conflicts": ["membrane_attachment"]}),
        )
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial&solver=z3#graph")
    expect(page.locator('#pathway-canvas[data-solver-status="fallback"]')).to_be_visible()
    expect(page.locator("#graph-solver-note")).to_contain_text("Template lanes shown")
    if failure == "unsat":
        expect(page.locator("#graph-solver-note")).to_contain_text("membrane_attachment")
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []
    assert not page.evaluate(CY + ".destroyed()")


def test_unproven_arrangement_is_drawn_and_marked(page):
    model = model_route(page, "67c10cc400009089")

    def unproven(route):
        result = route.fetch().json()
        assert result["status"] == "optimal", result
        route.fulfill(json={**result, "status": "feasible", "reason": "canceled"})

    page.route("**/api/spatial/layout", unproven)
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial&solver=z3#graph")
    expect(page.locator('#pathway-canvas[data-solver="z3"][data-solver-status="ready"]')).to_be_visible()
    note = page.locator("#graph-solver-note")
    expect(note).to_contain_text("not proven to be the best possible")
    note.locator("summary").click()
    expect(note).to_contain_text("Another run may arrange it differently.")
    expect(note).not_to_contain_text("Stable activity-ID tie-breaking")


def test_switching_view_while_solver_pending_cannot_replace_causal_layout(page):
    model = model_route(page, "67c10cc400009089")
    pending = []
    page.route("**/api/spatial/layout", lambda route: pending.append(route))
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial&solver=z3#graph")
    expect(page.locator('#pathway-canvas[data-solver-status="pending"]')).to_be_visible()
    page.locator("#graph-view").select_option("causal")
    expect(page.locator('#pathway-canvas[data-view="causal"][data-solver="none"]')).to_be_visible()
    # Fulfill a late result after cancellation; it must not touch the new view.
    assert pending
    pending[0].fulfill(json={"status": "unknown"})
    expect(page.locator("#graph-solver-note")).to_be_hidden()
    assert page.evaluate(CY + ".nodes('.spatial-region').length") == 0


def test_il1_modules_explain_interpretation_without_changing_assertions(page):
    model = model_route(page, "59cc772c00000000")
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial#graph")
    expect(page.locator('#pathway-canvas[data-view="spatial"][data-spatial-ready="true"]')).to_be_visible(
        timeout=30000
    )
    assert page.evaluate(CY + ".nodes('.spatial-module').length") == 2
    assert page.evaluate(CY + ".edges('.spatial-context').length") == 1
    expect(page.locator("#graph-spatial-note")).to_contain_text("release is not represented")
    myd88 = model["id"] + "/59cc772c00000026"
    page.locator("#graph-activity").select_option(myd88)
    expect(page.locator(".spatial-context-evidence")).to_contain_text("Template-supplied sidedness")
    expect(page.locator(".spatial-context-evidence")).to_contain_text("PMID:9430229")
    location = page.locator(".spatial-placement:not(.spatial-context-evidence)")
    expect(location).to_contain_text("cytoplasmic side of plasma membrane")
    location.locator("summary").click()
    expect(location).to_contain_text("GO:0019897")
    # Select the maturation edge through the ordinary source-connection inspector.
    page.locator("#graph-activity").select_option(model["id"] + "/626b20c100001883")
    page.locator(".graph-edge-link").click()
    expect(page.locator("#graph-inspector")).to_contain_text("RO:0002629")
    expect(page.locator(".spatial-context-evidence")).to_contain_text("PMID:2787508")
    page.locator("#graph-view").select_option("causal")
    assert page.evaluate(CY + ".nodes('.spatial-module').length") == 0
    assert page.evaluate(CY + ".edges('.spatial-context').length") == 0
    assert page.evaluate(CY + ".edges().length") == 9


def test_missing_scene_configuration_keeps_the_causal_view(page):
    model = model_route(page, "67c10cc400009089")
    page.route("**/assets/spatial-scene-template.json", lambda route: route.abort())
    page.goto(f"/gocams/{model['id']}?scene=example&layout=spatial#graph")
    expect(page.locator('#pathway-canvas[data-spatial-ready="true"]')).to_be_visible()
    expect(page.locator("#graph-spatial-note")).to_contain_text("configuration could not be loaded")
    expect(page.locator('#graph-view option[value="spatial"]')).to_have_js_property("disabled", True)
    assert page.evaluate(CY + ".nodes('.activity').length") == len(model["activities"])


@pytest.mark.parametrize("ancestry", [True, False])
def test_automatic_matching_without_catalog_and_provenance(page, ancestry):
    model = model_route(page, "67c10cc400009089")
    # Failure of the example catalog must not gate automatic matching.
    page.route("**/assets/spatial-templates.json", lambda route: route.abort())
    if ancestry:
        graph = json.loads((FIXTURES.parent / "spatial-auto/ontology.json").read_text())
        graph["source"]["build_id"] = page.request.get("/api/health").json()["build_id"]
        page.route("**/api/spatial/ontology", lambda route: route.fulfill(json=graph))
    else:
        page.route("**/api/spatial/ontology", lambda route: route.abort())
    page.goto(f"/gocams/{model['id']}?layout=spatial&solver=z3#graph")
    expect(page.locator('#pathway-canvas[data-solver="z3"]')).to_be_visible()
    expect(page.locator(".spatial-automatic")).to_contain_text("Automatic matching")
    expect(page.locator(".spatial-example-notice")).to_have_count(0)
    assert page.evaluate(SCENE + ".mode") == ("scaffold" if ancestry else "panels")
    assert page.evaluate(SCENE + ".modules.length") == 0
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []
    if ancestry:
        assert page.evaluate(SCENE + ".matches.length") > 0
        receptor = page.evaluate(SCENE + '.glyphs.find(g=>g.role==="receptor").id')
        page.locator("#graph-activity").select_option(receptor)
        expect(page.locator(".spatial-role-evidence")).to_contain_text("is_a")
        expect(page.locator(".spatial-role-evidence")).to_contain_text("GO:0038023")
    else:
        expect(page.locator(".spatial-automatic")).to_contain_text("Ontology ancestry is unavailable")
        assert not page.evaluate(SCENE + ".layout.regions.some(r=>r.boundary)")
    with page.expect_download() as download:
        page.locator("#graph-export").click()
    assert download.value.path().read_bytes().startswith(b"\x89PNG")


def test_unseen_model_with_no_pattern_gets_compartment_panels(page):
    data = page.request.get("/api/resources/gocams/gomodel:test").json()
    model = json.loads((FIXTURES / "67c10cc400009089.json").read_text())
    model["id"] = "gomodel:unseen"
    for i, a in enumerate(model["activities"]):
        a["id"] = f"new-{i}"
        a["causal_associations"] = []
        a["molecular_function"]["term"] = "GO:0003674"
    data["record"].update(id=model["id"], label="Unseen model")
    data["documents"] = {"model": model}
    data["activity_graph"] = activity_graph(data["documents"]["model"])
    page.route("**/api/resources/gocams/*", lambda route: route.fulfill(json=data))
    page.goto("/gocams/gomodel:unseen?layout=spatial&solver=z3#graph")
    expect(page.locator('#pathway-canvas[data-solver="z3"]')).to_be_visible()
    expect(page.locator(".spatial-automatic")).to_contain_text("No signaling scaffold matched")
    assert page.evaluate(SCENE + ".mode") == "panels"
    assert page.evaluate(CY + '.nodes(".activity").length') == len(model["activities"])


@pytest.mark.parametrize("display_default", [False, True])
def test_neuronal_locations_context_and_membrane_decoration(page, display_default):
    folder = FIXTURES.parent / "spatial-neuronal"
    model = json.loads((folder / "62900b6400001630.json").read_text())
    data = page.request.get("/api/resources/gocams/gomodel:test").json()
    data["record"].update(id=model["id"], label=model["title"])
    data["documents"] = {"model": model}
    data["labels"] = {o["id"]: o.get("label", o["id"]) for o in model["objects"]}
    graph = json.loads(
        (folder / ("transcription-context.json" if display_default else "ontology.json")).read_text()
    )
    graph["source"]["build_id"] = data["build_id"]
    data["activity_graph"] = activity_graph(data["documents"]["model"])
    page.route("**/api/resources/gocams/*", lambda route: route.fulfill(json=data))
    ontology_requests = []

    def ontology_response(route):
        ontology_requests.append(route.request.post_data_json)
        route.fulfill(json=graph)

    page.route("**/api/spatial/ontology", ontology_response)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"/gocams/{model['id']}?layout=spatial&solver=z3#graph")
    wait_for_bounded_solver(page)
    assert any("GO:0045944" in r["locations"] for r in ontology_requests)
    assert all(r["taxon"] == model["taxon"] for r in ontology_requests)
    assert all(r["view"] == data["build_id"] for r in ontology_requests)
    expect(page.locator(".spatial-automatic")).to_contain_text("Neuronal compartments")
    expect(page.locator(".spatial-automatic")).to_contain_text("hippocampal neuron")
    assert page.evaluate(CY + '.nodes(".activity").length') == 5
    assert page.evaluate(CY + ".edges().length") == 4
    assert page.evaluate(SCENE + ".layout.regions.map(r=>r.id)") == (
        ["postsynaptic_membrane", "density_intracellular", "nucleus"]
        if display_default
        else ["postsynaptic_membrane", "density_intracellular", "unplaced"]
    )
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []
    page.locator("#graph-activity").select_option(model["id"] + "/62900b6400001705")
    expect(page.locator(".spatial-placement")).to_contain_text(
        "postsynaptic density, intracellular component"
    )
    if display_default:
        expect(page.locator(".spatial-default-notice")).to_contain_text("Display defaults: 1")
        page.locator("#graph-activity").select_option(model["id"] + "/62900b6400001715")
        expect(page.locator(".spatial-default-evidence")).to_contain_text(
            "eukaryotic-chromatin-transcription"
        )
        expect(page.locator(".spatial-default-evidence")).to_contain_text("chromatin")
        expect(page.locator(".spatial-default-evidence")).to_contain_text("Display region: nucleus")
        assert page.evaluate(CY + '.nodes(".display-default").length') == 1
    with page.expect_download() as download:
        page.locator("#graph-export").click()
    assert download.value.path().read_bytes().startswith(b"\x89PNG")
    page.locator("#graph-view").select_option("causal")
    assert page.evaluate(CY + '.nodes(".spatial-region").length') == 0
    assert page.evaluate(CY + '.nodes(".display-default").length') == 0
    assert page.evaluate(CY + ".edges().length") == 4
    assert errors == []


def test_endosome_golgi_membranes_and_source_preservation(page, tmp_path):
    folder = FIXTURES.parent / "spatial-organelles"
    model = json.loads((folder / "693b3c0900002174.json").read_text())
    data = page.request.get("/api/resources/gocams/gomodel:test").json()
    data["record"].update(id=model["id"], label=model["title"])
    data["documents"] = {"model": model}
    data["activity_graph"] = activity_graph(model)
    data["labels"] = {o["id"]: o.get("label", o["id"]) for o in model["objects"]}
    graph = json.loads((folder / "ontology.json").read_text())
    graph["source"]["build_id"] = data["build_id"]
    page.route("**/api/resources/gocams/*", lambda route: route.fulfill(json=data))
    page.route("**/api/spatial/ontology", lambda route: route.fulfill(json=graph))
    page.goto(f"/gocams/{model['id']}?layout=spatial&solver=z3#graph")
    wait_for_bounded_solver(page)
    expect(page.locator(".spatial-automatic")).to_contain_text("Organelle compartments")
    assert page.evaluate(CY + '.nodes(".activity").length') == 14
    # Repeated assertions share one drawn edge; all 23 source assertions are kept.
    assert page.evaluate(CY + ".edges().length") == 11
    assert page.evaluate(CY + ".edges().map(e=>e.data('associations').length).reduce((a,b)=>a+b,0)") == 23
    assert page.evaluate(SCENE + ".layout.regions.map(r=>r.id)") == [
        "endosome",
        "early_endosome_membrane",
        "golgi",
        "golgi_membrane",
        "unplaced",
    ]
    assert page.evaluate(SCENE + ".unplaced") == 2
    assert page.evaluate(SCENE + ".layout.regions.filter(r=>r.bands?.length).length") == 2
    page.locator("#graph-activity").select_option(model["activities"][0]["id"])
    expect(page.locator(".spatial-placement")).to_contain_text("early endosome membrane")
    page.locator("#graph-clear").click()
    page.locator("#graph-fit").click()
    page.locator("#pathway-viewer").screenshot(path=str(tmp_path / "organelles.png"))
    with page.expect_download() as download:
        page.locator("#graph-export").click()
    assert download.value.path().read_bytes().startswith(b"\x89PNG")
    page.locator("#graph-view").select_option("causal")
    assert page.evaluate(CY + '.nodes(".spatial-region").length') == 0
    # Repeated assertions share one drawn edge; all 23 source assertions are kept.
    assert page.evaluate(CY + ".edges().length") == 11
    assert page.evaluate(CY + ".edges().map(e=>e.data('associations').length).reduce((a,b)=>a+b,0)") == 23


@pytest.mark.parametrize(
    "snapshot", ["matching", "wrong", "mixed", "missing", "unavailable", "unknown_model"]
)
def test_ontology_batches_must_match_the_model_snapshot(page, snapshot):
    folder = FIXTURES.parent / "spatial-neuronal"
    model = json.loads((folder / "62900b6400001630.json").read_text())
    # Force multiple batches without increasing the number of activity cards.
    chain = model["activities"][0]
    for i in range(30):
        chain["part_of"] = {"term": f"GO:{9000000 + i}"}
        chain = chain["part_of"]
    data = page.request.get("/api/resources/gocams/gomodel:test").json()
    build = data["build_id"]
    if snapshot == "unknown_model":
        data.pop("build_id")
    data["record"].update(id=model["id"], label=model["title"])
    data["documents"] = {"model": model}
    data["labels"] = {o["id"]: o.get("label", o["id"]) for o in model["objects"]}
    data["activity_graph"] = activity_graph(data["documents"]["model"])
    page.route("**/api/resources/gocams/*", lambda route: route.fulfill(json=data))
    requests = []

    def ontology_response(route):
        requests.append(route.request.post_data_json)
        graph = json.loads((folder / "transcription-context.json").read_text())
        graph["source"]["build_id"] = build
        if snapshot == "wrong" or (snapshot == "mixed" and len(requests) > 1):
            graph["source"]["build_id"] = "another-build"
        if snapshot == "missing":
            graph["source"].pop("build_id")
        route.fulfill(status=422 if snapshot == "unavailable" else 200, json=graph)

    page.route("**/api/spatial/ontology", ontology_response)
    page.goto(f"/gocams/{model['id']}?layout=spatial#graph")
    expect(page.locator('#pathway-canvas[data-spatial-ready="true"][data-view="spatial"]')).to_be_visible()
    if snapshot == "unknown_model":
        assert requests == []
    else:
        assert len(requests) >= 2
        assert all(r["view"] == build for r in requests)
    assert page.evaluate(CY + '.nodes(".activity").length') == 5
    assert page.evaluate(CY + ".edges().length") == 4
    assert page.evaluate(SCENE + ".ontologyAvailable") == (snapshot == "matching")
    assert page.evaluate(SCENE + ".defaulted") == (1 if snapshot == "matching" else 0)
    if snapshot == "matching":
        assert page.evaluate(SCENE + ".provenance.ontology.build_id") == build
    else:
        assert page.evaluate(SCENE + ".provenance.ontology") is None
        assert page.evaluate(SCENE + ".unplaced") == 1
        expect(page.locator(".spatial-automatic")).to_contain_text("Ontology ancestry is unavailable")
    assert page.evaluate(f"AmigoSpatial.validate({SCENE}, {SCENE}.layout)") == []

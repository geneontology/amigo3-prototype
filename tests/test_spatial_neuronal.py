"""Neuronal display policy uses recorded location ancestry, not model identity."""

import copy
import json
from collections import Counter

from amigo3.spatial import SpatialLayoutRequest, solve_layout
from tests.test_spatial_matching import ROOT, compile_auto, snapshot
from tests.test_spatial_matching import pytestmark as pytestmark


def inputs():
    model = snapshot("62900b6400001630", "spatial-neuronal")
    graph = json.loads((ROOT / "tests/fixtures/spatial-neuronal/ontology.json").read_text())
    definition = json.loads((ROOT / "src/amigo3/web/assets/spatial-scene-template.json").read_text())
    return model, graph, definition


def test_real_postsynaptic_model_retains_source_and_uses_specific_regions():
    model, graph, definition = inputs()
    scene = compile_auto(model, graph, definition)
    assert scene["variant"]["id"] == "neuronal-compartments"
    assert scene["mode"] == "panels" and scene["modules"] == []
    assert Counter(g["region"] for g in scene["glyphs"]) == {
        "density_intracellular": 3,
        "postsynaptic_membrane": 1,
        "unplaced": 1,
    }
    assert scene["contexts"] == ["CL:0002608"]
    assert len(scene["edges"]) == 4
    assert [g["source"]["association"] for g in scene["glyphs"]] == [
        a["occurs_in"] for a in model["activities"]
    ]
    assert scene["diagnostics"][0]["location"] == "GO:0000785"
    assert scene["violations"] == []
    assert [r["id"] for r in scene["layout"]["regions"]] == [
        "postsynaptic_membrane",
        "density_intracellular",
        "unplaced",
    ]
    assert scene["layout"]["regions"][0]["bands"]
    solved = solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000)
    assert solved["status"] == "optimal"


def test_neuronal_policy_follows_ancestry_and_does_not_require_exact_locations():
    model, graph, definition = inputs()
    # Remove the exact root: the actual GO part_of assertion still supports PSD.
    definition["location_roots"] = [r for r in definition["location_roots"] if r["term"] != "GO:0099092"]
    scene = compile_auto(model, graph, definition)
    glyph = next(g for g in scene["glyphs"] if g["source"]["location"] == "GO:0099092")
    assert glyph["region"] == "postsynaptic_density"
    assert glyph["locationResolution"]["path"] == [
        {"subject": "GO:0099092", "predicate": "part_of", "object": "GO:0014069"}
    ]
    # Cell context and model title alone cannot select a neuronal scene.
    for activity in model["activities"]:
        activity["occurs_in"]["term"] = "GO:0000785"
    scene = compile_auto(model, graph, definition)
    assert scene["variant"] is None and scene["unplaced"] == 5


def test_neuronal_vocabulary_and_model_identifiers_are_configuration_only():
    model, graph, definition = inputs()
    original = compile_auto(model, graph, definition)
    identifiers = {
        model["id"],
        *(a["id"] for a in model["activities"]),
        *(n["id"] for n in graph["nodes"]),
        *(r["id"] for r in definition["regions"]),
    }
    names = {identifier: f"opaque-{i}" for i, identifier in enumerate(sorted(identifiers))}

    def rename(value):
        if isinstance(value, str):
            return names.get(value, value)
        if isinstance(value, list):
            return [rename(v) for v in value]
        if isinstance(value, dict):
            return {k: rename(v) for k, v in value.items()}
        return value

    model["title"] = "No biological hint"
    model["activities"].reverse()
    changed = compile_auto(rename(model), rename(graph), rename(definition))
    assert {(names[g["id"]], names[g["region"]]) for g in original["glyphs"]} == {
        (g["id"], g["region"]) for g in changed["glyphs"]
    }
    assert changed["variant"]["id"] == original["variant"]["id"]
    assert changed["violations"] == []


def test_all_configured_neuronal_regions_fit_the_bounded_solver_request():
    model, graph, definition = inputs()
    regions = definition["scene_variants"][0]["regions_any"]
    roots = [r for r in definition["location_roots"] if r["region"] in regions]
    prototype = model["activities"][0]
    model["activities"] = []
    for i, root in enumerate(roots):
        activity = copy.deepcopy(prototype)
        activity.update(id=f"test-{i}", occurs_in={"term": root["term"]}, causal_associations=[])
        model["activities"].append(activity)
    scene = compile_auto(model, None, definition)
    assert len(scene["layout"]["regions"]) == len(roots) > 9
    assert scene["violations"] == []
    SpatialLayoutRequest.model_validate(scene["request"])


def test_location_policy_takes_precedence_but_retains_causal_motif_evidence():
    source, graph, definition = inputs()
    model = snapshot()
    graph["edges"] += json.loads((ROOT / "tests/fixtures/spatial-auto/ontology.json").read_text())["edges"]
    # Synthetic combined fixture tests policy precedence, not a biological assembly.
    activity = copy.deepcopy(source["activities"][0])
    activity["causal_associations"] = []
    model["activities"].append(activity)
    scene = compile_auto(model, graph, definition)
    assert scene["variant"]["id"] == "neuronal-compartments" and scene["mode"] == "panels"
    assert any(match["scaffold"] for match in scene["matches"])
    assert scene["violations"] == []

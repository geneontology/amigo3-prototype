"""Organelle display vocabulary preserves location specificity and assertions."""

import copy
import json
from collections import Counter

import pytest

from amigo3.spatial import SpatialLayoutRequest, solve_layout
from tests.test_spatial_matching import ROOT, compile_auto, snapshot
from tests.test_spatial_matching import pytestmark as pytestmark
from tests.test_spatial_ontology import resolve


def inputs():
    folder = ROOT / "tests/fixtures/spatial-organelles"
    model = snapshot("693b3c0900002174", "spatial-organelles")
    graph = json.loads((folder / "ontology.json").read_text())
    definition = json.loads((ROOT / "src/amigo3/web/assets/spatial-scene-template.json").read_text())
    return model, graph, definition


def test_endosome_golgi_model_retains_membranes_missing_locations_and_causal_assertions():
    model, graph, definition = inputs()
    scene = compile_auto(model, graph, definition)
    assert scene["variant"]["id"] == "organelle-compartments"
    assert scene["mode"] == "panels" and scene["modules"] == []
    assert Counter(g["region"] for g in scene["glyphs"]) == {
        "early_endosome_membrane": 2,
        "endosome": 2,
        "golgi_membrane": 6,
        "golgi": 2,
        "unplaced": 2,
    }
    assert scene["defaulted"] == 0
    assert [g["source"]["association"] for g in scene["glyphs"]] == [
        a.get("occurs_in") for a in model["activities"]
    ]
    assertions = [e for a in model["activities"] for e in a.get("causal_associations", [])]
    assert len(scene["edges"]) == len(assertions) == 23
    assert [e["assertion"] for e in scene["edges"]] == assertions
    assert all(e["kind"] == "causal" for e in scene["edges"])
    assert [d["code"] for d in scene["diagnostics"]] == ["missing_location"] * 2
    assert scene["violations"] == []
    assert {r["id"] for r in scene["layout"]["regions"] if r.get("bands")} == {
        "early_endosome_membrane",
        "golgi_membrane",
    }
    result = solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000)
    assert result["status"] == "optimal"


def test_largest_scene_is_arranged_within_the_production_budget():
    """At the budget the page gets, 14 cards end in a usable arrangement even when proving it takes longer."""
    model, graph, definition = inputs()
    scene = compile_auto(model, graph, definition)
    result = solve_layout(SpatialLayoutRequest.model_validate(scene["request"]))
    # Whether the proof finishes depends on the machine; the arrangement must hold either way.
    assert result["status"] in ("optimal", "feasible"), result
    scores, baseline = ([o["value"] for o in result[k]] for k in ("objectives", "baseline_objectives"))
    assert scores < baseline
    solved = compile_auto(model, graph, definition, result["positions"])
    assert solved["violations"] == []
    assert solved["layout"]["positions"] != scene["layout"]["positions"]


@pytest.mark.parametrize("offset", [0, 24])
def test_organelle_roots_resolve_with_real_ancestry_and_without_ontology(offset):
    model, _, definition = inputs()
    vocabulary = json.loads((ROOT / "tests/fixtures/spatial-organelles/vocabulary.json").read_text())
    variant = next(v for v in definition["scene_variants"] if v["id"] == "organelle-compartments")
    roots = [r for r in definition["location_roots"] if r["region"] in variant["regions_any"]]
    roots = roots[offset : offset + 24]
    prototype = model["activities"][0]
    model["activities"] = []
    for i, root in enumerate(roots):
        activity = copy.deepcopy(prototype)
        activity.update(id=f"test-{i}", occurs_in={"term": root["term"]}, causal_associations=[])
        model["activities"].append(activity)
    for graph in (vocabulary, {}):
        scene = compile_auto(model, graph, definition)
        assert [g["region"] for g in scene["glyphs"]] == [r["region"] for r in roots]
        assert scene["unplaced"] == 0 and scene["violations"] == []
        SpatialLayoutRequest.model_validate(scene["request"])


def test_membrane_ancestry_remains_specific_and_incomparable_locations_stay_unresolved():
    _, graph, _ = inputs()
    # A descendant inherits the membrane, ahead of the whole organelle/cytoplasm.
    graph["edges"].append({"subject": "GO:9999999", "predicate": "is_a", "object": "GO:0031901"})
    result = resolve("GO:9999999", graph)
    assert result["region"] == "early_endosome_membrane"
    assert result["basis"] == "ontology_ancestry"
    assert result["path"] == [graph["edges"][-1]]
    graph["edges"].append({"subject": "GO:9999999", "predicate": "part_of", "object": "GO:0000139"})
    assert resolve("GO:9999999", graph)["code"] == "ambiguous_region"
    # Broad organelle membership never implies membrane membership.
    assert resolve("GO:0005768", graph)["region"] == "endosome"
    assert resolve("GO:0005794", graph)["region"] == "golgi"


def test_organelle_policy_uses_locations_instead_of_model_identity_or_transport_title():
    model, graph, definition = inputs()
    original = compile_auto(model, graph, definition)
    names = {a["id"]: f"activity-{i}" for i, a in enumerate(model["activities"])}
    model.update(id="unseen-model", title="No biological hint")
    for activity in model["activities"]:
        activity["id"] = names[activity["id"]]
        for edge in activity.get("causal_associations", []):
            edge["downstream_activity"] = names[edge["downstream_activity"]]
    model["activities"].reverse()
    changed = compile_auto(model, graph, definition)
    assert {(names[g["id"]], g["region"]) for g in original["glyphs"]} == {
        (g["id"], g["region"]) for g in changed["glyphs"]
    }
    assert changed["violations"] == []
    for activity in model["activities"]:
        activity.pop("occurs_in", None)
    missing = compile_auto(model, graph, definition)
    assert missing["variant"] is None and missing["unplaced"] == len(model["activities"])


def test_organelle_policy_preserves_signaling_motif_evidence():
    source, graph, definition = inputs()
    model = snapshot()
    graph["edges"] += json.loads((ROOT / "tests/fixtures/spatial-auto/ontology.json").read_text())["edges"]
    activity = copy.deepcopy(source["activities"][0])
    activity["causal_associations"] = []
    model["activities"].append(activity)
    scene = compile_auto(model, graph, definition)
    assert scene["variant"]["id"] == "organelle-compartments" and scene["mode"] == "panels"
    assert any(match["scaffold"] for match in scene["matches"])
    assert scene["violations"] == []

"""Automatic bindings depend on source assertions and typed ontology, never IDs."""

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from amigo3.spatial import SpatialLayoutRequest, solve_layout

ROOT = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node is required")


def compile_auto(model, graph=None, definition=None, positions=None):
    if graph is None:
        graph = json.loads((ROOT / "tests/fixtures/spatial-auto/ontology.json").read_text())
    payload = {"model": model, "catalog": {"ontology": graph}, "mode": "automatic", "orderFromDagre": True}
    if definition is not None:
        payload["definition"] = definition
    if positions is not None:
        payload["positions"] = positions
    result = subprocess.run(
        ["node", str(ROOT / "tests/js/spatial.cjs"), str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=True,
    )
    result = json.loads(result.stdout)
    assert result["unchanged"]
    return result["scene"]


def snapshot(identifier="67c10cc400009089", folder="spatial"):
    return json.loads((ROOT / "tests/fixtures" / folder / (identifier + ".json")).read_text())


@pytest.mark.parametrize(
    "identifier,folder",
    [
        ("67c10cc400009089", "spatial"),
        ("59cc772c00000000", "spatial"),
        ("59dc728000000351", "spatial"),
        ("62b4ffe300004795", "spatial"),
        ("62b4ffe300000241", "spatial-samples"),
        ("600ced8500002343", "spatial-samples"),
        ("6086f4f200000223", "spatial-samples"),
    ],
)
def test_real_models_match_without_catalog_and_solve(identifier, folder):
    model = snapshot(identifier, folder)
    scene = compile_auto(model)
    assert scene["available"] and scene["automatic"]
    assert scene["mode"] == "scaffold"
    assert scene["matches"] and scene["modules"] == []
    assert scene["violations"] == []
    assert [g["source"]["association"] for g in scene["glyphs"]] == [
        a.get("occurs_in") for a in model["activities"]
    ]
    assert len(scene["edges"]) == sum(len(a.get("causal_associations", [])) for a in model["activities"])
    assert (
        solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000)["status"]
        == "optimal"
    )
    if identifier == "59cc772c00000000":
        # Causal motifs must not smuggle in curated maturation, sidedness or complexes.
        assert any(m["pattern"] == "receptor-coreceptor" for m in scene["matches"])
        assert all(
            g["region"] == "peripheral_unspecified"
            for g in scene["glyphs"]
            if g["source"]["location"] == "GO:0019897"
        )
        assert all("placement" not in g for g in scene["glyphs"])
    for g in scene["glyphs"]:
        if g["roleResolution"]["rule"]:
            assert all(e["predicate"] == "is_a" for e in g["roleResolution"]["functionPath"])
            assert g["roleResolution"]["ontologySource"]["build_id"]


def test_ids_titles_and_input_order_do_not_select_patterns():
    model = snapshot()
    original = compile_auto(model)
    names = {a["id"]: f"activity-{i}" for i, a in enumerate(model["activities"])}
    model["id"], model["title"] = "unseen-model", "Unrelated title"
    for a in model["activities"]:
        a["id"] = names[a["id"]]
        for edge in a.get("causal_associations", []):
            edge["downstream_activity"] = names[edge["downstream_activity"]]
    model["activities"].reverse()
    changed = compile_auto(model)
    assert {(names[g["id"]], g["role"], g["region"]) for g in original["glyphs"]} == {
        (g["id"], g["role"], g["region"]) for g in changed["glyphs"]
    }
    assert [m["pattern"] for m in changed["matches"]] == [m["pattern"] for m in original["matches"]]
    assert changed["violations"] == []


@pytest.mark.parametrize("change", ["reverse", "unknown_predicate", "remove", "function_part_of"])
def test_unsupported_role_or_connection_uses_panels(change):
    model = snapshot()
    graph = json.loads((ROOT / "tests/fixtures/spatial-auto/ontology.json").read_text())
    if change == "function_part_of":
        for edge in graph["edges"]:
            if edge["object"] == "GO:0048018":
                edge["predicate"] = "part_of"
    else:
        for a in model["activities"]:
            if a["molecular_function"]["term"] == "GO:0008083":
                edges = a.pop("causal_associations")
                if change == "unknown_predicate":
                    a["causal_associations"] = [{**e, "predicate": "RO:unrecognized"} for e in edges]
                if change == "reverse":
                    for e in edges:
                        target = next(b for b in model["activities"] if b["id"] == e["downstream_activity"])
                        target.setdefault("causal_associations", []).append(
                            {**e, "downstream_activity": a["id"]}
                        )
    scene = compile_auto(model, graph)
    assert scene["mode"] == "panels"
    assert scene["violations"] == []
    assert all(not r.get("boundary") and not r.get("parent") for r in scene["layout"]["regions"])
    assert (
        solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000)["status"]
        == "optimal"
    )


def test_missing_ontology_missing_locations_and_unknown_functions_are_explicit():
    model = {
        "id": "unseen",
        "activities": [
            {"id": "nuclear", "occurs_in": {"term": "GO:0005634"}},
            {"id": "unknown"},
            {"id": "chromatin", "occurs_in": {"term": "GO:0000785"}},
        ],
    }
    scene = compile_auto(model, {})
    assert scene["mode"] == "panels"
    assert scene["unplaced"] == 2
    assert {d["code"] for d in scene["diagnostics"]} == {"missing_location", "no_supported_compartment"}
    assert {r["id"] for r in scene["layout"]["regions"]} == {"nucleus", "unplaced"}
    assert (
        solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000)["status"]
        == "optimal"
    )


def test_ambiguous_role_does_not_select_first_rule():
    config = json.loads((ROOT / "src/amigo3/web/assets/spatial-scene-template.json").read_text())
    rule = copy.deepcopy(config["role_rules"][0])
    rule["role"] = "receptor"
    config["role_rules"].append(rule)
    scene = compile_auto(snapshot(), definition=config)
    assert scene["mode"] == "panels"
    assert any(d["code"] == "ambiguous_role" for d in scene["diagnostics"])


def test_oversized_models_fall_back_before_routing():
    scene = compile_auto({"id": "large", "activities": [{"id": str(i)} for i in range(25)]})
    assert not scene["available"]
    assert "up to 24 activities" in scene["reason"]

"""Configured relative compartment constraints apply to baseline and Z3 alike."""

import copy
import json
import subprocess

import pytest

import amigo3.spatial as spatial
from tests.test_spatial_defaults import setup
from tests.test_spatial_matching import ROOT, compile_auto
from tests.test_spatial_matching import pytestmark as pytestmark


def test_membrane_density_nucleus_order_and_named_solver_constraints():
    model, graph, definition, _ = setup()
    scene = compile_auto(model, graph, definition)
    assert [r["id"] for r in scene["layout"]["regions"]] == [
        "postsynaptic_membrane",
        "density_intracellular",
        "nucleus",
    ]
    result = spatial.solve_layout(
        spatial.SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000
    )
    assert result["status"] == "optimal"
    assert {r["id"] for r in result["constraints"]} >= {
        "order_postsynaptic_membrane_density_intracellular",
        "order_postsynaptic_membrane_nucleus",
        "order_density_intracellular_nucleus",
    }
    assert scene["violations"] == []


def test_wrong_side_is_rejected_even_when_cards_still_fit_their_regions():
    model, graph, definition, _ = setup()
    scene = compile_auto(model, graph, definition)
    request = copy.deepcopy(scene["request"])
    regions = {r["id"]: r for r in request["regions"]}
    first, last = regions["postsynaptic_membrane"], regions["nucleus"]
    moves = {first["id"]: last["y"] - first["y"], last["id"]: first["y"] - last["y"]}
    for region in request["regions"]:
        region["y"] += moves.get(region["id"], 0)
    for glyph in request["glyphs"]:
        request["baseline"][glyph["id"]]["y"] += moves.get(glyph["region"], 0)
    result = spatial.solve_layout(spatial.SpatialLayoutRequest.model_validate(request))
    assert result["status"] == "unsat"
    assert any(c.startswith("order_") for c in result["conflicts"])
    scene["layout"]["regions"] = request["regions"]
    scene["layout"]["positions"] = request["baseline"]
    run = subprocess.run(
        [
            "node",
            "-e",
            "global.window={};require(process.argv[1]);const s=JSON.parse(require('fs').readFileSync(0,'utf8'));console.log(JSON.stringify(window.AmigoSpatial.validate(s,s.layout)));",
            str(ROOT / "src/amigo3/web/spatial.js"),
        ],
        input=json.dumps(scene),
        text=True,
        capture_output=True,
        check=True,
    )
    assert any(e.startswith("Compartment ordering:") for e in json.loads(run.stdout))


def test_absent_density_does_not_remove_membrane_to_nucleus_constraint():
    model, graph, definition, _ = setup()
    model["activities"] = [a for a in model["activities"] if a["occurs_in"]["term"] != "GO:0099092"]
    scene = compile_auto(model, graph, definition)
    assert [r["id"] for r in scene["layout"]["regions"]] == ["postsynaptic_membrane", "nucleus"]
    assert scene["violations"] == []


def test_configuration_changes_relative_order_in_both_engines(monkeypatch, tmp_path):
    model, graph, definition, _ = setup()
    # Deliberately reverse the convention to prove the engine has no named-region branch.
    for relation in definition["scene_variants"][0]["constraints"]:
        relation["before"], relation["after"] = relation["after"], relation["before"]
        relation["gap"] = 75
    scene = compile_auto(model, graph, definition)
    assert [r["id"] for r in scene["layout"]["regions"]] == [
        "nucleus",
        "density_intracellular",
        "postsynaptic_membrane",
    ]
    file = tmp_path / "scene.json"
    file.write_text(json.dumps(definition))
    monkeypatch.setattr(spatial, "SCENE_TEMPLATE_PATH", file)
    result = spatial.solve_layout(
        spatial.SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000
    )
    assert result["status"] == "optimal" and scene["violations"] == []


def test_cyclic_relationships_fail_instead_of_silently_drawing_wrong_side():
    model, graph, definition, _ = setup()
    definition["scene_variants"][0]["constraints"].append(
        {
            "id": "test-cycle",
            "op": "region_order",
            "before": "nucleus",
            "after": "postsynaptic_membrane",
            "gap": 40,
        }
    )
    with pytest.raises(subprocess.CalledProcessError, match="non-zero"):
        compile_auto(model, graph, definition)

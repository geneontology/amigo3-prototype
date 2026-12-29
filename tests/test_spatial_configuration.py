"""Template edits change vocabulary/geometry without changing either engine."""

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import amigo3.spatial as spatial
from scripts.spatial_sample_gallery import configuration, load_samples, sample_catalog

ROOT = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node is required")


def compile_with(model, catalog, definition):
    run = subprocess.run(
        ["node", str(ROOT / "tests/js/spatial.cjs"), str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps({"model": model, "catalog": catalog, "definition": definition}),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(run.stdout)["scene"]


def register(monkeypatch, tmp_path, definition):
    file = tmp_path / "scene.json"
    file.write_text(json.dumps(definition))
    monkeypatch.setattr(spatial, "SCENE_TEMPLATE_PATH", file)


def test_adding_a_configured_root_and_region_changes_placement_without_code(monkeypatch, tmp_path):
    manifest, models = load_samples()
    catalog = sample_catalog(manifest, models)
    config = configuration()
    original = compile_with(models[1], catalog, config)
    assert original["unplaced"] == 1
    assert original["diagnostics"][0]["code"] == "no_supported_compartment"
    assert "GO:0005694" in original["diagnostics"][0]["reachable_terms"]
    # A template author can explicitly choose a new context. The shipped template
    # does not make this choice on the user's behalf.
    region = copy.deepcopy(next(r for r in config["regions"] if r["id"] == "nucleus"))
    region.update(id="custom_context", label="chromosome", label_term="GO:0005694")
    config["regions"].insert(5, region)
    config["location_roots"].append({"term": "GO:0005694", "region": "custom_context"})
    changed = compile_with(models[1], catalog, config)
    assert changed["unplaced"] == 0
    assert changed["diagnostics"] == []
    assert changed["violations"] == []
    glyph = next(g for g in changed["glyphs"] if g["region"] == "custom_context")
    assert glyph["source"]["location"] == "GO:0000785"
    assert glyph["locationResolution"]["path"][0]["object"] == "GO:0005694"
    register(monkeypatch, tmp_path, config)
    result = spatial.solve_layout(spatial.SpatialLayoutRequest.model_validate(changed["request"]))
    assert result["status"] == "optimal"


def test_region_and_module_identifiers_are_opaque_to_both_engines(monkeypatch, tmp_path):
    config = configuration()
    catalog = json.loads((ROOT / "src/amigo3/web/assets/spatial-templates.json").read_text())
    model = json.loads((ROOT / "tests/fixtures/spatial/59cc772c00000000.json").read_text())
    constraints = json.loads(spatial.TEMPLATE_PATH.read_text())
    names = {r["id"]: f"region_{i}" for i, r in enumerate(config["regions"])}
    names.update({kind: f"module_{i}" for i, kind in enumerate(config["module_types"])})
    names[config["id"]] = "another-template"

    values = {**names, **{role: f"role_{i}" for i, role in enumerate(config["roles"])}}

    def rename(value):
        if isinstance(value, str):
            return values.get(value, value)
        if isinstance(value, list):
            return [rename(v) for v in value]
        if isinstance(value, dict):
            return {names.get(k, k): rename(v) for k, v in value.items()}
        return value

    changed_config = rename(config)
    scene = compile_with(model, rename(catalog), changed_config)
    assert scene["available"]
    assert len(scene["modules"]) == 3
    assert scene["violations"] == []
    assert scene["unplaced"] == 0
    assert {g["region"] for g in scene["glyphs"]} <= {r["id"] for r in changed_config["regions"]}
    assert not ({g["region"] for g in scene["glyphs"]} & {r["id"] for r in config["regions"]})
    register(monkeypatch, tmp_path, changed_config)
    assert (
        spatial.Glyph(id="without-role", region=names["intracellular"]).role == values[config["default_role"]]
    )
    result = spatial.solve_layout(
        spatial.SpatialLayoutRequest.model_validate(scene["request"]),
        template=rename(constraints),
        timeout_ms=30000,
    )
    assert result["status"] == "optimal"

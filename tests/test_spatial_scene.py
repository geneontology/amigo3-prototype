"""Real GO-CAM snapshots exercise source bindings and spatial invariants."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests/fixtures/spatial"
CATALOG = ROOT / "src/amigo3/web/assets/spatial-templates.json"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def compile_scene(model, catalog=None):
    result = subprocess.run(
        ["node", str(ROOT / "tests/js/spatial.cjs"), str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps({"model": model, "catalog": catalog or json.loads(CATALOG.read_text())}),
        text=True,
        capture_output=True,
        check=True,
    )
    result = json.loads(result.stdout)
    assert result["unchanged"]
    return result["scene"]


@pytest.mark.parametrize("snapshot", sorted(FIXTURES.glob("*.json")), ids=lambda p: p.stem)
def test_real_models_preserve_every_activity_edge_and_location(snapshot):
    model = json.loads(snapshot.read_text())
    scene = compile_scene(model)
    assert scene["available"]
    assert scene["violations"] == []
    assert {g["id"] for g in scene["glyphs"]} == {a["id"] for a in model["activities"]}
    expected = [e for a in model["activities"] for e in a.get("causal_associations", [])]
    assert [e["assertion"] for e in scene["edges"]] == expected
    if snapshot.stem == "67c10cc400009089":
        parallel = [e for e in scene["edges"] if e["source"].endswith("67c10cc400009090")]
        assert len(parallel) == 2
        assert scene["layout"]["routes"][parallel[0]["id"]] != scene["layout"]["routes"][parallel[1]["id"]]
    for a, g in zip(model["activities"], scene["glyphs"], strict=True):
        assert g["source"]["association"] == a.get("occurs_in")
        if not a.get("occurs_in"):
            assert g["region"] == "unplaced"
    # The insulin example has nine activities lacking a location. It must never
    # fill their locations from their gene, function, or causal neighbors.
    if snapshot.stem == "62b4ffe300004795":
        assert scene["unplaced"] == 9
    if snapshot.stem == "59dc728000000351":
        gnas = next(g for g in scene["glyphs"] if g["id"].endswith("59dc728000000359"))
        assert gnas["region"] == "cytoplasmic_surface"
        assert scene["layout"]["positions"][gnas["id"]]["y"] > scene["layout"]["boundaryY"]


@pytest.mark.parametrize("change", ["location", "function", "missing", "edge"])
def test_stale_anchor_or_disconnected_ligand_disables_template(change):
    model = json.loads((FIXTURES / "67c10cc400009089.json").read_text())
    receptor = next(a for a in model["activities"] if a["id"].endswith("67c10cc400009097"))
    if change == "location":
        receptor["occurs_in"]["term"] = "GO:0005634"
    elif change == "function":
        receptor["molecular_function"]["term"] = "GO:0003674"
    elif change == "missing":
        model["activities"].remove(receptor)
    else:
        for a in model["activities"]:
            a["causal_associations"] = []
    assert not compile_scene(model)["available"]


def test_new_and_changed_activities_remain_visible_without_spatial_claims():
    model = json.loads((FIXTURES / "67c10cc400009089.json").read_text())
    a = model["activities"][0]
    a["occurs_in"]["term"] = "GO:0005634"
    model["activities"].append({"id": "new", "occurs_in": {"term": "GO:0005886"}})
    scene = compile_scene(model)
    assert scene["available"]
    assert scene["unplaced"] == 2
    assert scene["violations"] == []
    assert next(g for g in scene["glyphs"] if g["id"] == a["id"])["region"] == "unplaced"


def test_unbound_model_does_not_match_by_gene_or_title():
    model = json.loads((FIXTURES / "67c10cc400009089.json").read_text())
    model["id"] = "gomodel:other"
    assert not compile_scene(model)["available"]


def test_il1_modules_separate_maturation_and_preserve_source_locations():
    model = json.loads((FIXTURES / "59cc772c00000000.json").read_text())
    scene = compile_scene(model)
    assert scene["moduleIssues"] == []
    assert len(scene["modules"]) == 3
    assert len(scene["glyphs"]) == len(model["activities"]) == 9
    assert len(scene["edges"]) == 9
    maturation = next(m for m in scene["modules"] if m["kind"] == "maturation")
    processing = next(g for g in scene["glyphs"] if g["id"] in maturation["members"])
    assert processing["source"]["location"] == "GO:0005829"
    assert processing["region"] == "maturation"
    edge = next(e for e in scene["edges"] if e["source"] == processing["id"])
    assert edge["kind"] == "causal"
    assert edge["assertion"]["predicate"] == "RO:0002629"
    assert "release not represented" in edge["presentation"]["label"]
    assert all(p["y"] < scene["layout"]["boundaryY"] for p in scene["layout"]["routes"][edge["id"]]["points"])
    assert "same cell" in scene["contextNote"]
    assert len([g for g in scene["glyphs"] if g["region"] == "membrane"]) == 2
    for g in scene["glyphs"]:
        if g["source"]["location"] == "GO:0019897":
            assert g["region"] == "cytoplasmic_surface"
            assert g["placement"]["basis"] == "template_evidence"
            assert g["placement"]["references"]
    assert scene["violations"] == []


@pytest.mark.parametrize("fault", ["missing_connection", "changed_coreceptor", "missing_evidence"])
def test_unsupported_modules_cannot_supply_sidedness(fault):
    model = json.loads((FIXTURES / "59cc772c00000000.json").read_text())
    catalog = json.loads(CATALOG.read_text())
    binding = next(b for b in catalog["models"] if b["model"] == model["id"])
    receptor = next(m for m in binding["modules"] if m["kind"] == "receptor_complex")
    if fault == "missing_evidence":
        next(m for m in binding["modules"] if m["kind"] == "signaling_assembly")["evidence"] = []
    elif fault == "changed_coreceptor":
        next(a for a in model["activities"] if a["id"] == receptor["members"][1])["molecular_function"][
            "term"
        ] = "GO:0003674"
    else:
        a = next(a for a in model["activities"] if a["id"] == receptor["members"][0])
        a["causal_associations"] = [
            e for e in a["causal_associations"] if e["downstream_activity"] != receptor["members"][1]
        ]
    scene = compile_scene(model, catalog)
    assert scene["available"]
    assert scene["moduleIssues"]
    assert not any(m["kind"] == "signaling_assembly" for m in scene["modules"])
    peripheral = [g for g in scene["glyphs"] if g["source"]["location"] == "GO:0019897"]
    assert len(peripheral) == 3
    assert all(g["region"] == "peripheral_unspecified" and "placement" not in g for g in peripheral)
    assert scene["violations"] == []

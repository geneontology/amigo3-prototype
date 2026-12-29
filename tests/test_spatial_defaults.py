"""Display defaults are broad contextual conventions, separate from entailment."""

import copy
import json

import pytest

from amigo3.spatial import SpatialLayoutRequest, solve_layout
from tests.test_spatial_matching import ROOT, compile_auto
from tests.test_spatial_matching import pytestmark as pytestmark
from tests.test_spatial_neuronal import inputs


def setup():
    model, _, definition = inputs()
    graph = json.loads((ROOT / "tests/fixtures/spatial-neuronal/transcription-context.json").read_text())
    activity = next(a for a in model["activities"] if a["occurs_in"]["term"] == "GO:0000785")
    return model, graph, definition, activity


def test_real_chromatin_transcription_default_retains_assertions_and_solves():
    model, graph, definition, activity = setup()
    scene = compile_auto(model, graph, definition)
    glyph = next(g for g in scene["glyphs"] if g["id"] == activity["id"])
    assert scene["defaulted"] == 1 and scene["unplaced"] == 0
    assert glyph["region"] == "nucleus"
    assert glyph["source"]["association"] == activity["occurs_in"]
    resolution = glyph["locationResolution"]
    assert resolution["basis"] == "display_default"
    assert resolution["rule"] == "eukaryotic-chromatin-transcription"
    assert resolution["taxon"] == {"id": model["taxon"], "root": "NCBITaxon:2759"}
    assert any(c["term"] == "GO:0045944" and c["path"] == "part_of" for c in resolution["context"])
    assert scene["violations"] == []
    assert len(scene["edges"]) == 4
    result = solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000)
    assert result["status"] == "optimal"


@pytest.mark.parametrize("context", ["transcription", "regulation", "regulator", "polymerase", "nested"])
def test_broad_transcription_context_does_not_require_coactivator_activity(context):
    model, graph, definition, activity = setup()
    activity["molecular_function"]["term"] = "GO:0003674"
    activity.pop("part_of")
    if context in {"transcription", "regulation"}:
        activity["part_of"] = {"term": "GO:0006351" if context == "transcription" else "GO:0006355"}
    elif context == "nested":
        activity["part_of"] = {"term": "GO:9999999", "part_of": {"term": "GO:0006351"}}
    else:
        activity["molecular_function"]["term"] = "GO:0140110" if context == "regulator" else "GO:0003899"
    scene = compile_auto(model, graph, definition)
    assert scene["defaulted"] == 1


@pytest.mark.parametrize(
    "change",
    ["no_context", "bacterial", "unknown_taxon", "no_taxonomy", "wrong_taxonomy", "chromosome", "ambiguous"],
)
def test_insufficient_or_ambiguous_context_does_not_default(change):
    model, graph, definition, activity = setup()
    if change == "no_context":
        activity["molecular_function"]["term"] = "GO:0003674"
        activity.pop("part_of")
    elif change == "bacterial":
        model["taxon"] = "NCBITaxon:2"
        graph["taxon"] = {"id": "NCBITaxon:2", "ancestors": ["NCBITaxon:2"]}
    elif change == "unknown_taxon":
        model.pop("taxon")
    elif change == "no_taxonomy":
        graph.pop("taxon")
    elif change == "wrong_taxonomy":
        model["taxon"] = "NCBITaxon:999999999"
    elif change == "chromosome":
        activity["occurs_in"]["term"] = "GO:0005694"
    else:
        graph["edges"] += [
            {"subject": "GO:0000785", "predicate": "part_of", "object": term}
            for term in ["GO:0005634", "GO:0005576"]
        ]
    scene = compile_auto(model, graph, definition)
    assert scene["defaulted"] == 0
    assert next(g for g in scene["glyphs"] if g["id"] == activity["id"])["region"] == "unplaced"


@pytest.mark.parametrize("nested", [False, True])
def test_explicit_location_beats_the_default(nested):
    model, graph, definition, activity = setup()
    if nested:
        activity["occurs_in"]["part_of"] = {
            "type": "CellularAnatomicalEntityAssociation",
            "term": "GO:0005576",
        }
    else:
        graph["edges"].append({"subject": "GO:0000785", "predicate": "part_of", "object": "GO:0005576"})
    scene = compile_auto(model, graph, definition)
    assert scene["defaulted"] == 0
    assert next(g for g in scene["glyphs"] if g["id"] == activity["id"])["region"] == "extracellular"


def test_rule_uses_chromatin_descendants_and_has_no_model_or_gene_id_binding():
    model, graph, definition, activity = setup()
    model["id"], model["title"] = "unseen-model", "No transcription hint"
    activity["enabled_by"]["term"] = "unknown-gene"
    activity["occurs_in"]["term"] = "GO:9999999"
    graph["edges"].append({"subject": "GO:9999999", "predicate": "is_a", "object": "GO:0000785"})
    assert compile_auto(model, graph, definition)["defaulted"] == 1
    without_defaults = copy.deepcopy(definition)
    without_defaults["display_defaults"] = []
    assert compile_auto(model, graph, without_defaults)["unplaced"] == 1

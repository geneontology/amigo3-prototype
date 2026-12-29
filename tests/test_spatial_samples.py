"""Additional models exercise the existing scene without runtime ID bindings."""

import copy
import shutil

import pytest

from amigo3.spatial import SpatialLayoutRequest, solve_layout
from scripts.spatial_sample_gallery import compile_sample, load_samples, sample_catalog

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node is required")


@pytest.mark.parametrize("index,unplaced", [(0, 0), (1, 1), (2, 5)])
def test_sample_preserves_source_and_solves_with_unsupported_locations_visible(index, unplaced):
    manifest, models = load_samples()
    model = models[index]
    scene = compile_sample(model, sample_catalog(manifest, models))
    assert scene["available"]
    assert scene["modules"] == []
    assert scene["violations"] == []
    assert scene["unplaced"] == unplaced
    assert [g["id"] for g in scene["glyphs"]] == [a["id"] for a in model["activities"]]
    assert [e["assertion"] for e in scene["edges"]] == [
        e for a in model["activities"] for e in a.get("causal_associations", [])
    ]
    assert all(
        g["source"]["association"] == a.get("occurs_in")
        for g, a in zip(scene["glyphs"], model["activities"], strict=True)
    )
    assert (
        solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), timeout_ms=30000)["status"]
        == "optimal"
    )


def test_sample_role_assignment_does_not_depend_on_activity_ids_or_gene_names():
    manifest, models = load_samples()
    original = sample_catalog(manifest, models)
    changed = copy.deepcopy(models)
    for model in changed:
        mapping = {a["id"]: f"anonymous:{i}" for i, a in enumerate(model["activities"])}
        for activity in model["activities"]:
            activity["id"] = mapping[activity["id"]]
            activity.pop("enabled_by", None)
            for edge in activity.get("causal_associations", []):
                edge["downstream_activity"] = mapping[edge["downstream_activity"]]
    actual = sample_catalog(manifest, changed)
    for before, after, model in zip(original["models"], actual["models"], changed, strict=True):
        assert [b["role"] for b in before["bindings"]] == [b["role"] for b in after["bindings"]]
        assert compile_sample(model, actual)["available"]

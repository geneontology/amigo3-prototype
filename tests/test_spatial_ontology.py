"""Only directed typed ancestry may justify a broader display location."""

import copy
import json
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.spatial import SpatialLayoutRequest, solve_layout
from amigo3.spatial_ontology import location_graph
from scripts.spatial_sample_gallery import compile_sample, load_samples, sample_catalog

ROOT = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node is required")


def resolve(term, graph):
    result = subprocess.run(
        ["node", str(ROOT / "tests/js/spatial.cjs"), str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps({"resolveLocation": term, "ontology": graph}),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_actual_chromatin_path_does_not_entail_nucleus():
    manifest, _ = load_samples()
    result = resolve("GO:0000785", manifest["ontology"])
    assert result["region"] == "unplaced"
    assert result["code"] == "no_supported_compartment"
    assert "GO:0005694" in result["reachable_terms"]
    # The same graph contains nuclear chromosome as a descendant of chromosome;
    # following that incoming is_a edge would incorrectly place generic chromatin.
    nuclear = resolve("GO:0000228", manifest["ontology"])
    assert nuclear["region"] == "nucleus"
    assert nuclear["path"][-1]["object"] == "GO:0005634"
    assert all(e["predicate"] in {"is_a", "part_of", "BFO:0000050"} for e in nuclear["path"])


def test_regulation_edges_cannot_supply_containment_and_missing_stays_unknown():
    manifest, _ = load_samples()
    graph = copy.deepcopy(manifest["ontology"])
    graph["edges"].append({"subject": "GO:0000785", "predicate": "regulates", "object": "GO:0005634"})
    assert resolve("GO:0000785", graph)["code"] == "no_supported_compartment"
    assert resolve(None, graph)["region"] == "unplaced"
    assert resolve("GO:9999999", graph)["region"] == "unplaced"
    assert resolve("GO:0000785", None)["region"] == "unplaced"
    assert resolve("GO:0005634", None)["region"] == "nucleus"


def test_incomparable_supported_ancestors_are_reported_as_ambiguous():
    graph = {
        "edges": [
            {"subject": "GO:9999999", "predicate": "part_of", "object": root}
            for root in ["GO:0005634", "GO:0005576"]
        ]
    }
    result = resolve("GO:9999999", graph)
    assert result["region"] == "unplaced"
    assert "incomparable" in result["reason"]


def test_extracted_subgraph_keeps_edge_types_and_restricts_to_ancestors(tmp_path):
    database = tmp_path / "integration.duckdb"
    with duckdb.connect(str(database)) as db:
        db.execute("CREATE TABLE terms(id VARCHAR,label VARCHAR,isa_partof_closure VARCHAR[])")
        db.execute(
            "INSERT INTO terms VALUES ('GO:0000785','chromatin',['GO:0000785','GO:0005694']),('GO:0005694','chromosome',['GO:0005694']),('GO:0000228','nuclear chromosome',['GO:0000228','GO:0005694'])"
        )
        db.execute("CREATE TABLE ontology_edges(subject VARCHAR,predicate VARCHAR,object VARCHAR)")
        db.execute("CREATE TABLE taxa(taxon_id VARCHAR,label VARCHAR,lineage VARCHAR[])")
        db.execute("INSERT INTO taxa VALUES ('NCBITaxon:9606','Human',['NCBITaxon:2759'])")
        db.execute(
            "INSERT INTO ontology_edges VALUES ('GO:0000785','part_of','GO:0005694'),('GO:0000228','is_a','GO:0005694'),('GO:0000785','regulates','GO:0005694')"
        )
    graph = location_graph(database, ["GO:0000785"], "frozen-build")
    assert graph["source"]["build_id"] == "frozen-build"
    assert graph["edges"] == [{"subject": "GO:0000785", "predicate": "part_of", "object": "GO:0005694"}]
    assert {n["id"] for n in graph["nodes"]} == {"GO:0000785", "GO:0005694"}
    assert graph["taxon"] is None
    assert location_graph(database, ["GO:0000785"], "frozen-build", "NCBITaxon:9606")["taxon"] == {
        "id": "NCBITaxon:9606",
        "ancestors": ["NCBITaxon:2759", "NCBITaxon:9606"],
    }
    assert location_graph(database, ["GO:0000785"], "frozen-build", "NCBITaxon:999999999")["taxon"] is None


def test_nested_display_region_is_constrained_and_source_location_is_preserved():
    manifest, models = load_samples()
    scene = compile_sample(models[2], sample_catalog(manifest, models))
    glyph = next(g for g in scene["glyphs"] if g["source"]["location"] == "GO:0005634")
    assert glyph["region"] == "nucleus"
    assert glyph["source"]["association"]["term"] == "GO:0005634"
    region = next(r for r in scene["request"]["regions"] if r["id"] == "nucleus")
    assert region["parent"] == "intracellular"
    region["x"] += 10000
    result = solve_layout(SpatialLayoutRequest.model_validate(scene["request"]))
    assert result["status"] == "unsat"
    assert "nested_region_containment" in result["conflicts"] or "containment" in result["conflicts"]


def test_ontology_api_is_bounded_and_retains_build_provenance(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        response = client.post("/api/spatial/ontology", json={"locations": ["GO:0000785"]})
        assert response.status_code == 200
        assert response.json()["source"]["build_id"]
        build = response.json()["source"]["build_id"]
        pinned = client.post(
            "/api/spatial/ontology",
            json={"locations": ["GO:0000785"], "taxon": "NCBITaxon:9606", "view": build},
        )
        assert pinned.status_code == 200
        assert pinned.json()["source"]["build_id"] == build
        stale = client.post(
            "/api/spatial/ontology",
            json={"locations": ["GO:0000785"], "taxon": "NCBITaxon:9606", "view": "previous-build"},
        )
        assert stale.status_code == 422
        assert stale.json()["detail"] == "Requested view is not this server's pinned build"
        assert response.json()["edges"] == []  # Term absent from the tiny test ontology.
        assert client.post("/api/spatial/ontology", json={"locations": ["anything"]}).status_code == 422
        assert (
            client.post(
                "/api/spatial/ontology", json={"locations": ["GO:0000785"], "taxon": "anything"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/spatial/ontology", json={"locations": ["GO:0000785"], "taxon": "NCBITaxon:9606"}
            ).status_code
            == 200
        )
        assert (
            client.post("/api/spatial/ontology", json={"locations": ["GO:0000785"] * 25}).status_code == 422
        )

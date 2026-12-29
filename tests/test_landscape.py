import doctest
import gzip
import hashlib
import json
import shutil
import sys

import numpy as np
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from amigo3 import landscape as landscape_module
from amigo3.agent_tools import AgentTools
from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.cli import main
from amigo3.landscape import Landscape, compute, embed, project


class HashEmbedder:
    """Deterministic stand-in for a text model: vectors from each text's checksum."""

    name = "test/hash"

    def __init__(self):
        self.embedded = 0

    def __call__(self, texts):
        self.embedded += len(texts)
        return np.array(
            [np.frombuffer(hashlib.sha256(t.encode()).digest(), dtype=np.uint8)[:16] for t in texts],
            dtype=np.float32,
        )


class Refuses:
    name = HashEmbedder.name

    def __call__(self, texts):
        raise AssertionError(f"cache miss for {len(texts)} texts")


@pytest.fixture(scope="module")
def landscape_data(built_data, tmp_path_factory):
    """The shared fixture build, with its landscape computed by the hash embedder."""
    data = tmp_path_factory.mktemp("landscape") / "data"
    shutil.copytree(built_data, data)
    compute(Catalog(data).path, data / "cache" / "embeddings", HashEmbedder())
    return data


def test_landscape_doctests():
    assert doctest.testmod(landscape_module).failed == 0


def test_compute_writes_projection_clusters_and_coverage(landscape_data):
    path = Catalog(landscape_data).path
    terms = pq.read_table(path / "landscape.parquet").to_pylist()
    assert [t["id"] for t in terms] == ["GO:0003674", "GO:0004672", "GO:0016301", "GO:9999999"]
    assert all(-1.0001 <= t[axis] <= 1.0001 for t in terms for axis in ("x", "y", "ax", "ay"))
    assert all(t["cluster"] >= 0 and t["aspect_cluster"] >= 0 for t in terms)
    meta = json.loads((path / "landscape.json").read_text())
    assert meta["model"] == "test/hash" and meta["terms"] == 4
    assert {c["projection"] for c in meta["clusters"]} == {"all", "F"}
    # Clusters are named by the member subsuming most of the others, never by an aspect root.
    assert all("GO:0003674" not in c["naming_terms"] for c in meta["clusters"])
    assert any(c["label"] for c in meta["clusters"])

    found = Landscape.read(path)
    kinase = found.ids.index("GO:0004672")
    human, every = found.metrics("human"), found.metrics("")
    # GENE1 IDA to protein kinase activity; GENE2's NOT annotation is not counted.
    assert human["exp"][kinase] == 1 and human["exp_closure"][kinase] == 1
    root = found.ids.index("GO:0003674")
    assert every["exp_closure"][root] == 1 and every["iea_closure"][root] == 1  # pombe IEA to kinase activity
    # gomodel:test uses protein kinase activity; its ancestors are covered through it.
    assert every["gocams"][kinase] == 1 and every["gocams"][root] == 0 and every["gocams_closure"][root] == 1
    assert human["reviews"][kinase] >= 1 and human["reviews_closure"][root] >= human["reviews"][kinase]
    assert found.metrics("pombe")["gocams_closure"][root] == 0
    with pytest.raises(ValueError, match="Unknown species"):
        found.metrics("dragon")


def test_embeddings_are_cached_by_model_and_text(tmp_path):
    embedder = HashEmbedder()
    first = embed(["a", "b"], tmp_path, embedder)
    again = embed(["b", "a", "c"], tmp_path, embedder)
    assert embedder.embedded == 3
    assert np.allclose(again[0], first[1]) and np.allclose(np.linalg.norm(again, axis=1), 1)
    assert np.allclose(embed(["c"], tmp_path, Refuses()), again[2])


def test_recompute_reuses_cached_embeddings(landscape_data):
    path = Catalog(landscape_data).path
    before = (path / "landscape.parquet").read_bytes()
    compute(path, landscape_data / "cache" / "embeddings", Refuses())
    assert (path / "landscape.parquet").read_bytes() == before


def test_umap_projection_is_deterministic_and_places_extra_points():
    rng = np.random.default_rng(0)
    vectors = rng.normal(size=(60, 8)).astype(np.float32)
    coords, placed = project(vectors, vectors[:3])
    again, _ = project(vectors, vectors[:0])
    assert coords.shape == (60, 2) and placed.shape == (3, 2)
    assert np.allclose(coords, again)
    assert np.isclose(np.abs(coords).max(), 1)


def test_landscape_api_page_and_twin(landscape_data):
    with TestClient(create_app(landscape_data, "duckdb", auth_config=False)) as client:
        summary = client.get("/api/landscape").json()
        assert summary["totals"]["terms"] == 4 and summary["totals"]["gocam_terms"] == 1
        assert summary["species_options"] == ["human", "pombe"]
        assert {o["id"] for o in summary["overlays"]} >= {"gaps", "gocams_closure", "reviews"}
        focus = client.get("/api/landscape", params={"term": "GO:0016301", "projection": "F"}).json()["focus"]
        assert focus["id"] == "GO:0016301" and focus["gocams_closure"] == 1 and len(focus["neighbors"]) == 3
        picked = client.get("/api/landscape", params={"terms": "GO:0004672,GO:0016301,GO:1"}).json()
        assert picked["selection"]["terms"] == 2 and picked["selection"]["unknown"] == ["GO:1"]

        points = client.get("/api/landscape/points")
        assert points.headers["content-encoding"] == "gzip"
        body = points.json()  # The client decodes gzip transparently, as browsers do.
        assert body["ids"][1] == "GO:0004672" and body["aspect"] == "FFFF" and len(body["x"]) == 4
        overlay = client.get("/api/landscape/overlay", params={"species": "human"}).json()
        assert overlay["exp"][1] == 1 and len(overlay["gocams_closure"]) == 4

        page = client.get("/landscape")
        assert 'aria-current="page">Landscape' in page.text and "/landscape-plot.js?v=" in page.text
        twin = client.get("/landscape?projection=F&term=GO:0004672", headers={"accept": "application/json"})
        assert twin.json()["focus"]["id"] == "GO:0004672" and twin.json()["projection"] == "F"
        assert client.get("/api/terms/GO:0004672").json()["has_landscape"] is True


@pytest.mark.parametrize(
    ("path", "params", "detail"),
    [
        ("/api/landscape", {"species": "dragon"}, "Unknown species for the landscape: dragon"),
        ("/api/landscape", {"term": "GO:1"}, "Not a GO term in this build: GO:1"),
        ("/api/landscape/overlay", {"species": "dragon"}, "Unknown species for the landscape: dragon"),
    ],
)
def test_unknown_species_or_term_is_a_request_error(landscape_data, path, params, detail):
    with TestClient(create_app(landscape_data, "duckdb", auth_config=False)) as client:
        response = client.get(path, params=params)
        assert response.status_code == 422 and response.json() == {"detail": detail}


def test_public_view_hides_review_overlays(landscape_data):
    with TestClient(create_app(landscape_data, "duckdb", auth_config=False, profile="public")) as client:
        ids = {o["id"] for o in client.get("/api/landscape?profile=public").json()["overlays"]}
        assert "reviews" not in ids and "projects" not in ids and "gocams_closure" in ids
        focus = client.get("/api/landscape?profile=public&term=GO:0004672").json()["focus"]
        assert "reviews" not in focus and "gocams" in focus


def test_build_without_landscape(built_data):
    with TestClient(create_app(built_data, "duckdb", auth_config=False)) as client:
        assert client.get("/api/landscape").status_code == 404
        assert client.get("/api/terms/GO:0004672").json()["has_landscape"] is False


def test_agent_tool_answers_coverage_questions(landscape_data, tmp_path):
    tools = AgentTools(Catalog(landscape_data).path, tmp_path / "state")
    overall = tools.landscape_coverage()
    assert "clusters" not in overall and overall["totals"]["experimental_terms"] >= 1
    term = tools.landscape_coverage("F", "human", term="GO:0004672")
    assert term["focus"]["exp"] == 1 and term["species"] == "human"
    chosen = tools.landscape_coverage(terms=["GO:0016301", "GO:9999999"])
    assert chosen["selection"]["terms"] == 2


def test_cli_adds_a_landscape_to_the_current_build(built_data, tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    shutil.copytree(built_data, data)
    monkeypatch.setattr(landscape_module, "FastEmbedder", lambda model: HashEmbedder())
    monkeypatch.setattr(sys, "argv", ["amigo3", "--data", str(data), "landscape"])
    main()
    assert "Landscape of 4 terms" in capsys.readouterr().out
    assert (Catalog(data).path / "landscape_counts.parquet").exists()
    assert (data / "cache" / "embeddings" / "test--hash.parquet").exists()


def test_points_payload_is_compact_json(landscape_data):
    found = Landscape.read(Catalog(landscape_data).path)
    body = json.loads(gzip.decompress(found.points_payload()))
    assert set(body) >= {"ids", "labels", "x", "y", "ax", "ay", "cluster", "clusters", "obsolete"}

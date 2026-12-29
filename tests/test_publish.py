"""Publishing a build to Solr: the published pointer and values Solr cannot index."""

import json
import os

import duckdb
import httpx
import pytest

from amigo3.catalog import Catalog
from amigo3.query import Filter, Query
from amigo3.solr import SolrBackend, publish
from amigo3.sources import digest, write_json

BUILD_ID = "180c0de0180c0de0"
LONGEST = 32766  # UTF-8 bytes in one Lucene term


def make_catalog(data, rows):
    """A build of GO terms given as (id, label, subsets)."""
    path = data / "builds" / BUILD_ID
    path.mkdir(parents=True)
    with duckdb.connect(str(path / "integration.duckdb")) as db:
        db.execute("CREATE TABLE terms(id VARCHAR, label VARCHAR, subsets VARCHAR[], search_text VARCHAR)")
        db.executemany("INSERT INTO terms VALUES ($1, $2, $3, $2)", rows)
        db.execute(f"COPY terms TO '{path / 'terms.parquet'}'")
    write_json(
        path / "manifest.json",
        {"counts": {"terms": len(rows)}, "files": {"terms.parquet": digest(path / "terms.parquet")}},
    )
    write_json(data / "current.json", {"build_id": BUILD_ID})
    return Catalog(data)


@pytest.fixture
def solr_cores(monkeypatch):
    """Answer Solr's core status from a dict; any other request is recorded and refused."""
    cores, refused = {}, []
    client = httpx.Client

    def handle(request):
        if request.url.path.endswith("/admin/cores") and request.url.params["action"] == "STATUS":
            return httpx.Response(200, json={"status": cores})
        refused.append(str(request.url))
        return httpx.Response(500)

    monkeypatch.setattr("amigo3.solr.httpx.Client", lambda **_: client(transport=httpx.MockTransport(handle)))
    return cores, refused


def test_republishing_a_published_build_makes_it_current_again(tmp_path, solr_cores):
    cores, refused = solr_cores
    catalog = make_catalog(tmp_path, [("GO:1", "one", [])])
    receipt = {"url": "http://solr", "core": "amigo3_" + BUILD_ID, "build_id": BUILD_ID, "counts": {}}
    write_json(catalog.path / "solr.json", receipt)
    cores["amigo3_" + BUILD_ID] = {}
    # A newer build was published since; `serve` follows this pointer.
    write_json(tmp_path / "published.json", {"build_id": "newer"})
    assert publish(catalog, "http://solr/") == receipt
    assert json.loads((tmp_path / "published.json").read_text()) == receipt
    assert not refused


def test_values_too_long_for_solr_are_named_before_indexing(tmp_path, solr_cores):
    _, refused = solr_cores
    rows = [
        ("GO:1", "x" * LONGEST, ["x" * LONGEST]),
        ("GO:2", "é" * 16384, []),
        ("GO:3", "three", ["short", "x" * 35000]),
        ("GO:4", None, None),
    ]
    with pytest.raises(ValueError) as error:
        publish(make_catalog(tmp_path, rows), "http://solr")
    message = str(error.value)
    assert "32,766 bytes" in message
    assert "terms GO:2 label (32,768 bytes)" in message
    assert "terms GO:3 subsets (35,000 bytes)" in message
    assert "GO:1" not in message
    assert not refused, "Solr was changed before the values were checked"


@pytest.mark.skipif(not os.getenv("AMIGO3_TEST_SOLR"), reason="Set AMIGO3_TEST_SOLR to a local Solr URL")
def test_longest_allowed_value_is_indexed(tmp_path):
    label = "x" * LONGEST
    catalog = make_catalog(tmp_path, [("GO:1", label, [label]), ("GO:2", "two", [])])
    url = os.environ["AMIGO3_TEST_SOLR"]
    publish(catalog, url)
    query = Query(collection="terms", filters=[Filter(id="s", field="subsets", values=[label])])
    result = SolrBackend(catalog, url).query(query)
    assert [hit["id"] for hit in result["hits"]] == ["GO:1"]


@pytest.mark.parametrize(
    "status, fields", [(200, "search_text name_prefix"), (404, "search_text")], ids=["new", "old"]
)
def test_search_adapts_to_the_core_it_finds(tmp_path, monkeypatch, status, fields):
    """A core published by an earlier version has no prefix field, and Solr refuses to search it."""
    requests, client = [], httpx.Client

    def handle(request):
        requests.append(request)
        if "/schema/" in request.url.path:
            return httpx.Response(status, json={})
        return httpx.Response(200, json={"response": {"numFound": 0, "docs": []}, "nextCursorMark": "*"})

    monkeypatch.setattr("amigo3.solr.httpx.Client", lambda **_: client(transport=httpx.MockTransport(handle)))
    backend = SolrBackend(make_catalog(tmp_path, [("GO:1", "one", [])]), "http://solr")
    for search in ("", "on", "one"):
        backend.query(Query(collection="terms", search=search))
    searched = [json.loads(r.content)["params"]["qf"] for r in requests if r.method == "POST"]
    assert searched == ["search_text", fields, fields]
    assert sum("/schema/" in r.url.path for r in requests) == 1  # Asked once.

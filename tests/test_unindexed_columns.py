"""Annotation columns that Solr returns but does not index, listed in search.yaml."""

import os

import httpx
import pytest
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.duck import DuckBackend
from amigo3.query import Query
from amigo3.solr import SolrBackend, publish


@pytest.mark.parametrize(
    "part",
    [
        {"filters": [{"id": "f", "field": "gene_identifiers", "values": ["UniProtKB:P00001"]}]},
        {"filters": [{"id": "f", "field": "gene_name", "op": "exists"}]},
        {"facets": {"f": {"field": "record_fingerprint"}}},
        {"sort": [{"field": "source_line"}]},
        {"breakdowns": {"b": {"field": "gene_name"}}},
        {"histograms": {"h": {"field": "source_line"}}},
    ],
    ids=["filter", "exists", "facet", "sort", "breakdown", "histogram"],
)
def test_unindexed_columns_are_returned_but_not_queried(built_data, part):
    """Solr has no index for them, so DuckDB must refuse them too."""
    client = TestClient(create_app(built_data, "duckdb", auth_config=False))
    response = client.post("/api/query", json={"collection": "annotations", **part})
    assert response.status_code == 422 and "is not indexed" in response.json()["detail"]
    select = ["id", "gene_name", "gene_identifiers", "source_line", "record_fingerprint"]
    hit = client.post("/api/query", json={"collection": "annotations", "select": select}).json()["hits"][0]
    assert set(hit) == set(select) and all(hit.values())


def test_pages_use_no_unindexed_column(built_data):
    collections = Catalog(built_data).collections

    def strings(value):
        if isinstance(value, dict):
            return set(value).union(*map(strings, value.values()))
        if isinstance(value, list):
            return set().union(*map(strings, value))
        return {value} if isinstance(value, str) else set()

    assert not collections["annotations"]["fields"]["gene_name"]["indexed"]
    for name, config in collections.items():
        unindexed = set(config.get("unindexed", []))
        assert unindexed <= set(config["fields"]), name
        used = strings({k: v for k, v in config.items() if k not in ("fields", "unindexed", "hierarchies")})
        assert not used & unindexed, name


@pytest.mark.skipif(not os.getenv("AMIGO3_TEST_SOLR"), reason="Set AMIGO3_TEST_SOLR to a local Solr URL")
def test_solr_returns_unindexed_columns(built_data):
    catalog, url = Catalog(built_data), os.environ["AMIGO3_TEST_SOLR"]
    publish(catalog, url)
    query = Query(collection="annotations", sort="id")
    duck, solr = (engine.query(query)["hits"] for engine in (DuckBackend(catalog), SolrBackend(catalog, url)))
    assert duck == solr and solr[0]["gene_identifiers"]
    core = SolrBackend(catalog, url).base
    found = httpx.get(f"{core}/select", params={"q": "gene_identifiers:*", "rows": 0}).json()
    assert found.get("response", {}).get("numFound", 0) == 0

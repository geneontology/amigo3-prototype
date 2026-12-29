import json
import os
import re
from types import SimpleNamespace

import duckdb
import pytest
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.duck import DuckBackend
from amigo3.query import Facet, Filter, Histogram, Page, Query
from amigo3.solr import SolrBackend, publish


def test_facets_exclude_only_named_filter(built_data):
    backend = DuckBackend(Catalog(built_data))
    query = Query(
        collection="annotations",
        filters=[Filter(id="species", field="species", values=["human"])],
        facets={
            "species": Facet(field="species", exclude_filters=["species"]),
            "evidence": Facet(field="evidence_code"),
        },
    )
    response = backend.query(query)
    assert response["total"] == 3
    assert {b["value"]: b["count"] for b in response["facets"]["species"]["buckets"]} == {
        "human": 3,
        "pombe": 1,
    }
    assert response["facets"]["evidence"]["buckets"] == [{"value": "IDA", "count": 3}]


def test_method_facet_distinguishes_iea_pipelines(built_data):
    catalog = Catalog(built_data)
    assert catalog.collections["annotations"]["fields"]["method"]["facetable"]
    backend = DuckBackend(catalog)
    response = backend.query(
        Query(
            collection="annotations",
            filters=[Filter(id="method", field="method", values=["InterPro2GO"])],
            facets={"method": Facet(field="method", exclude_filters=["method"])},
        )
    )
    assert response["total"] == 1
    assert response["hits"][0]["evidence_code"] == "IEA"
    assert {b["value"]: b["count"] for b in response["facets"]["method"]["buckets"]} == {
        "Literature curation": 3,
        "InterPro2GO": 1,
    }


def test_cursor_bound_to_query_and_build(built_data):
    backend = DuckBackend(Catalog(built_data))
    query = Query(collection="annotations", page=Page(size=1))
    first = backend.query(query)
    query.page.cursor = first["next_cursor"]
    second = backend.query(query)
    assert first["hits"][0]["id"] != second["hits"][0]["id"]
    query.search = "different"
    with pytest.raises(ValueError, match="different query or build"):
        backend.query(query)


def test_annotation_redundancy_facet_and_sort_orders(built_data):
    backend = DuckBackend(Catalog(built_data))
    res = backend.query(
        Query(
            collection="annotations",
            facets={"is_redundant": Facet(field="is_redundant")},
            sort="recommended",
        )
    )
    buckets = {b["value"]: b["count"] for b in res["facets"]["is_redundant"]["buckets"]}
    # GO:0003674 on GENE1 is on isoform UniProtKB:P00001-2 with extensions, so it is not redundant with canonical GO:0004672
    assert buckets == {False: 4}
    # Experimental (IDA) annotations sort ahead of IEA under recommended sort
    assert res["hits"][0]["is_redundant"] is False
    assert res["hits"][0]["evidence_code"] == "IDA"
    assert res["hits"][-1]["evidence_code"] == "IEA"

    # Agreement sort puts ACCEPT ahead of MODIFY and unreviewed
    by_agreement = backend.query(Query(collection="annotations", sort="agreement"))
    assert by_agreement["hits"][0]["review_actions"] == ["ACCEPT"]

    # Term sort orders alphabetically by term_label
    by_term = backend.query(Query(collection="annotations", sort="term"))
    labels = [h["term_label"] for h in by_term["hits"]]
    assert labels == sorted(labels)


def test_api_resolution_provenance_and_validation(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        a = client.get("/api/resolve", params={"identifier": "UniProtKB:Q00001"}).json()
        b = client.get("/api/resolve", params={"identifier": "PomBase:SPTEST.1"}).json()
        assert a["hits"][0]["id"] == b["hits"][0]["id"]
        result = client.post("/api/query", json={"collection": "annotations"}).json()
        row = result["hits"][0]
        provenance = client.get("/api/provenance/" + row["id"])
        assert provenance.status_code == 200
        assert len(provenance.json()["raw_record"].split("\t")) == 17
        assert (
            client.post(
                "/api/query",
                json={"filters": [{"id": "bad", "field": "id; DROP TABLE genes", "values": ["x"]}]},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/query", json={"filters": [{"id": "bad", "field": "has_review", "values": ["false"]}]}
            ).status_code
            == 422
        )
        assert client.post("/api/query", json={"view": "wrong"}).status_code == 422
        assert client.get("/api/records/genes/missing").status_code == 404
        assert client.get("/").status_code == 200


@pytest.mark.skipif(not os.getenv("AMIGO3_TEST_SOLR"), reason="Set AMIGO3_TEST_SOLR to a local Solr URL")
def test_real_solr_parquet_roundtrip_and_facet_parity(built_data):
    catalog = Catalog(built_data)
    url = os.environ["AMIGO3_TEST_SOLR"]
    publish(catalog, url, batch_size=2)
    solr = SolrBackend(catalog, url)
    duck = DuckBackend(catalog)
    requests = [
        Query(
            collection="annotations",
            filters=[Filter(id="species", field="species", values=["human"])],
            facets={
                "species": Facet(field="species", exclude_filters=["species"]),
                "evidence": Facet(field="evidence_code"),
                "method": Facet(field="method"),
            },
        ),
        Query(
            collection="genes",
            filters=[Filter(id="identifier", field="identifiers", values=["UniProtKB:Q00001"])],
        ),
        Query(collection="annotations", filters=[Filter(id="negative", field="negation", values=[True])]),
        Query(
            collection="terms",
            filters=[Filter(id="ancestors", field="isa_partof_closure", values=["GO:0016301"])],
        ),
    ]
    requests.append(
        Query(
            collection="annotations",
            filters=[
                Filter(id="review", field="has_annotation_review", values=[True]),
                Filter(id="action", field="review_actions", values=["ACCEPT"]),
            ],
            facets={
                "actions": Facet(field="review_actions", exclude_filters=["action"]),
                "support": Facet(field="review_has_support"),
            },
        )
    )
    requests.append(
        Query(
            collection="reports",
            search="distinctiveflavorkinase",
            facets={"provider": Facet(field="provider")},
        )
    )
    requests.append(Query(collection="reports", facets={"organism": Facet(field="organism")}))
    requests.append(Query(collection="reports", filters=[Filter(id="model", field="model", op="exists")]))
    requests.append(
        Query(
            collection="projects",
            facets={"maturity": Facet(field="maturity"), "species": Facet(field="project_species")},
        )
    )
    requests.append(
        Query(collection="projects", filters=[Filter(id="tag", field="tags", values=["BIOLOGY_DOMAIN"])])
    )
    requests.append(
        Query(
            collection="rules",
            facets={
                "kind": Facet(field="kind"),
                "review": Facet(field="has_review"),
                "modifier": Facet(field="predicate_modifier"),
            },
        )
    )
    requests.append(
        Query(collection="rules", filters=[Filter(id="modifier", field="predicate_modifier", values=["Not"])])
    )
    requests.extend(
        Query(collection=c, facets={"terms": Facet(field="term_ids")})
        for c in ("gocams", "modules", "families")
    )
    requests.append(
        Query(
            collection="modules",
            filters=[Filter(id="parts", field="part_count", op="between", values=[0, 5])],
            histograms={
                "parts": Histogram(field="part_count", exclude_filters=["parts"]),
                "joint": Histogram(field="variant_count", y_field="realization_count", y_scale="log"),
            },
        )
    )
    for query in requests:
        a, b = solr.query(query), duck.query(query)
        assert a["total"] == b["total"]
        assert a["hits"] == b["hits"]
        assert a["facets"] == b["facets"]
        assert a["histograms"] == b["histograms"]
    query = Query(collection="annotations", page=Page(size=1))
    first = solr.query(query)
    query.page.cursor = first["next_cursor"]
    assert solr.query(query)["hits"][0]["id"] != first["hits"][0]["id"]
    # The last record ends paging on both engines, with no empty page after it.
    for engine in (solr, duck):
        query, served = Query(collection="annotations", page=Page(size=2)), []
        while True:
            result = engine.query(query)
            assert result["hits"]
            served += [hit["id"] for hit in result["hits"]]
            if not result["next_cursor"]:
                break
            query.page.cursor = result["next_cursor"]
        assert len(served) == len(set(served)) == result["total"] == 4
    # A cursor from the other engine is refused, not sent to Solr.
    query = Query(collection="annotations", page=Page(size=1))
    query.page.cursor = duck.query(query)["next_cursor"]
    with pytest.raises(ValueError, match="Invalid Solr cursor"):
        solr.query(query)


@pytest.mark.skipif(not os.getenv("AMIGO3_TEST_SOLR"), reason="Set AMIGO3_TEST_SOLR to a local Solr URL")
@pytest.mark.parametrize(
    "collection, search, expected",
    [
        # The analyzer splits an identifier at its colon; its parts must stay together.
        ("terms", "GO:0016301", ["GO:0016301"]),
        ("genes", "HGNC:2", ["HGNC:2"]),
        ("terms", "GO:0000000", []),
        # Typed operators are words, and no term's text contains them.
        ("terms", "kinase OR molecular", []),
        ("terms", "kinase AND activity", []),
        ("terms", "protein kinase", ["GO:0004672"]),
    ],
)
def test_real_solr_search_keeps_identifiers_whole(built_data, collection, search, expected):
    catalog = Catalog(built_data)
    url = os.environ["AMIGO3_TEST_SOLR"]
    publish(catalog, url, batch_size=2)
    query = Query(collection=collection, search=search, sort="id")
    for engine in (SolrBackend(catalog, url), DuckBackend(catalog)):
        result = engine.query(query)
        assert [hit["id"] for hit in result["hits"]] == expected and result["total"] == len(expected)


def test_not_in_keeps_records_without_a_value(built_data):
    """Solr's (*:* AND -clause) keeps missing values; the local backend must agree."""
    backend = DuckBackend(Catalog(built_data))

    def ids(filters):
        query = Query(collection="go_rules", filters=filters, page={"size": 100})
        return {hit["id"] for hit in backend.query(query)["hits"]}

    unchecked = {h["id"] for h in backend.query(Query(collection="go_rules", page={"size": 100}))["hits"]}
    unchecked -= ids([{"id": "checked", "field": "is_checked", "values": [True]}])
    assert unchecked
    # Unchecked rules have no violation count at all.
    assert unchecked <= ids([{"id": "v", "field": "violation_count", "op": "not_in", "values": [0]}])
    assert not unchecked & ids([{"id": "v", "field": "violation_count", "values": [0]}])

    # The same holds for a NULL scalar or list column, which no published collection has today.
    fields = {"s": {"type": "string", "multivalued": False}, "xs": {"type": "string", "multivalued": True}}
    stub = DuckBackend(SimpleNamespace(collections={"t": {"fields": fields}}))
    with duckdb.connect() as db:
        db.execute("CREATE TABLE t(id VARCHAR, s VARCHAR, xs VARCHAR[], search_text VARCHAR)")
        db.execute(
            "INSERT INTO t VALUES ('null', NULL, NULL, ''), ('x', 'x', ['x'], ''), ('y', 'y', ['y'], '')"
        )
        for field in fields:
            query = SimpleNamespace(
                collection="t",
                search="",
                filters=[SimpleNamespace(id="f", field=field, op="not_in", values=["x"])],
            )
            where, values = stub._where(query)
            assert db.execute(f"SELECT id FROM t WHERE {where} ORDER BY id", values).fetchall() == [
                ("null",),
                ("y",),
            ]


@pytest.mark.parametrize(
    "part",
    [
        {"filters": [{"id": "f", "field": "retired_reason", "op": op, "values": values}]}
        for op, values in (("in", [""]), ("in", ["merged", ""]), ("not_in", [""]), ("eq", [""]))
    ]
    + [
        {"facets": {"f": {"field": "retired_reason", "values": ["merged", ""]}}},
        {"sort": [{"field": "retired_reason", "direction": "desc", "value": ""}]},
    ],
    ids=["in", "in with others", "not_in", "eq", "facet buckets", "sort value"],
)
def test_empty_strings_are_refused_as_values(built_data, part):
    """DuckDB would match blank records and Solr, which does not index empty strings, would not."""
    client = TestClient(create_app(built_data, "duckdb", auth_config=False))
    response = client.post("/api/query", json={"collection": "genes", **part})
    assert response.status_code == 422 and "empty string" in response.json()["detail"]
    if "filters" in part:
        link = client.get(
            "/api/search", params={"collection": "genes", "filters": json.dumps(part["filters"])}
        )
        assert link.status_code == 422 and "empty string" in link.json()["detail"]


def test_an_empty_identifier_is_not_found(built_data):
    """The API looks records up with the same filters, where a missing identifier is no error of ours."""
    app = create_app(built_data, "duckdb", auth_config=False)
    client = TestClient(app, raise_server_exceptions=False)
    failed = {}
    for path, operations in app.openapi()["paths"].items():
        if "get" not in operations:
            continue
        names = [p["name"] for p in operations["get"].get("parameters", []) if p["in"] == "query"]
        url = re.sub(r"\{[^}]*\}", "", path)
        for address in (url, url + "?" + "&".join(f"{name}=" for name in names)):
            status = client.get(address, follow_redirects=False).status_code
            if status >= 500 and status != 503:
                failed[address] = status
    assert failed == {}
    for collection in ("genes", "terms", "annotations"):
        assert client.get(f"/api/records/{collection}/").status_code == 404
    assert client.get("/api/genes/").status_code == client.get("/api/terms/").status_code == 404

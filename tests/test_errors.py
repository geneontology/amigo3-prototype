"""Only errors written for the caller are a 422; anything else is logged and answered with a 500."""

import json
import logging

import httpx
import pytest
from starlette.testclient import TestClient

from amigo3 import api
from amigo3.api import create_app
from amigo3.errors import RequestError


@pytest.fixture
def client(built_data):
    return TestClient(create_app(built_data, "duckdb", auth_config=False), raise_server_exceptions=False)


def fail_with(monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(api, "term_detail", fail)


@pytest.mark.parametrize(
    "error",
    [ValueError("secret detail"), json.JSONDecodeError("secret detail", "", 0), KeyError("secret detail")],
)
def test_internal_errors_are_a_500_without_their_message(client, monkeypatch, error):
    fail_with(monkeypatch, error)
    response = client.get("/api/terms/GO:0004672")
    assert response.status_code == 500
    assert "secret detail" not in response.text
    assert response.json()["detail"].startswith("Internal error")


def test_internal_errors_still_reach_the_server_log(built_data, monkeypatch):
    # The server logs what the application raises; the test client raises it instead.
    fail_with(monkeypatch, ValueError("secret detail"))
    client = TestClient(create_app(built_data, "duckdb", auth_config=False))
    with pytest.raises(ValueError, match="secret detail"):
        client.get("/api/terms/GO:0004672")


def test_request_errors_are_shown_to_the_caller(client, monkeypatch):
    fail_with(monkeypatch, RequestError("Choose a species"))
    response = client.get("/api/terms/GO:0004672")
    assert (response.status_code, response.json()) == (422, {"detail": "Choose a species"})


def test_an_upstream_failure_is_not_blamed_on_solr(client, monkeypatch, caplog):
    fail_with(monkeypatch, httpx.ConnectError("no route to uniprot"))
    with caplog.at_level(logging.ERROR, "amigo3.api"):
        response = client.get("/api/terms/GO:0004672")
    assert response.status_code == 502
    assert "Solr" not in response.text
    assert "no route to uniprot" in caplog.text


@pytest.mark.parametrize(
    "reply", [httpx.ConnectError("refused"), httpx.Response(500), httpx.Response(200, text="<html>")]
)
def test_a_failing_solr_is_a_503(built_data, caplog, reply):
    def answer(request):
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = TestClient(create_app(built_data, "solr", "http://solr.invalid/solr", auth_config=False))
    client.app.state.engine.client = httpx.Client(transport=httpx.MockTransport(answer))
    with caplog.at_level(logging.ERROR, "amigo3.api"):
        response = client.post("/api/query", json={"collection": "genes"})
    assert response.status_code == 503
    assert "Search backend unavailable" in response.json()["detail"]
    assert "Solr query failed" in caplog.text


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("GET", "/api/search?collection=genes&filters=[{}]", None),
        ("GET", "/api/search?collection=genes&sort=nonsense", None),
        ("GET", "/api/search?collection=genes&cursor=nonsense", None),
        ("GET", "/api/gene-reviews?genes=", None),
        ("POST", "/api/query", {"collection": "genes", "select": ["nonsense"]}),
        ("POST", "/api/queries", {"kind": "enrichment", "params": {"genes": "GENE1", "nonsense": 1}}),
        ("POST", "/api/queries", {"kind": "sequences", "params": {"fasta": ""}}),
        ("POST", "/api/enrichment", {"genes": ["GENE1"], "species": "nonsense"}),
        (
            "POST",
            "/api/enrichment",
            {"genes": ["GENE1"], "species": "human", "min_term_size": 9, "max_term_size": 2},
        ),
    ],
)
def test_bad_requests_stay_a_422(client, method, path, body):
    response = client.request(method, path, json=body)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]


def test_text_that_is_not_unicode_is_a_422(client):
    body = '{"collection": "genes", "search": "\\ud800"}'
    response = client.post("/api/query", content=body, headers={"content-type": "application/json"})
    assert response.status_code == 422
    assert "Unicode" in response.json()["detail"]

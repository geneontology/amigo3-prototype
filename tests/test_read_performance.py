"""Work the read side does once per server or per build, not once per request."""

import shutil

import duckdb
import httpx
from starlette.testclient import TestClient

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.chat_tools import DuckTools
from amigo3.db import MEMORY_LIMIT, has_table, held_open, open_build
from amigo3.query import Query
from amigo3.solr import SolrBackend
from amigo3.term_counts import term_annotation_counts


def setting(path, name):
    with open_build(path) as db:
        return db.execute(f"SELECT current_setting('{name}')").fetchone()[0]


def test_precomputed_term_counts_equal_a_scan(built_data, tmp_path):
    path = tmp_path / "old"
    shutil.copytree(Catalog(built_data).path, path)
    with open_build(path) as db:
        terms = [r[0] for r in db.execute("SELECT id FROM terms ORDER BY id").fetchall()]
        stored = {t: term_annotation_counts(db, t) for t in terms}

    with duckdb.connect(str(path / "integration.duckdb")) as db:
        db.execute("DROP TABLE term_annotation_counts")
    with open_build(path) as db:
        assert not has_table(db, "term_annotation_counts")
        assert stored == {t: term_annotation_counts(db, t) for t in terms}
    assert any(c["annotation_count"] > c["direct_annotation_count"] > 0 for c in stored.values())
    assert any(not any(c.values()) for c in stored.values())  # A term with no annotations.


def test_the_build_stays_loaded_with_limited_memory_while_the_server_runs(built_data):
    path = Catalog(built_data).path
    with held_open(path):
        limited = setting(path, "memory_limit")
    unlimited = setting(path, "memory_limit")
    assert limited != unlimited, MEMORY_LIMIT
    with TestClient(create_app(built_data, "duckdb", auth_config=False)) as client:
        assert setting(path, "memory_limit") == limited
        assert client.get("/api/terms/GO:0004672").status_code == 200
        # The agent's SQL tool attaches the same file with its own, smaller limit.
        assert DuckTools(path).query("SELECT count(*) FROM genes")["rows"][0][0] > 0
        assert setting(path, "memory_limit") == limited
    assert setting(path, "memory_limit") == unlimited


def test_solr_queries_share_one_http_client(built_data, monkeypatch):
    clients, posts = [], []
    create = httpx.Client.__init__

    def init(self, *args, **kwargs):
        clients.append(self)
        create(self, *args, **kwargs)

    def post(self, url, json):
        posts.append(self)
        empty = {"response": {"numFound": 0, "docs": []}, "facets": {}, "nextCursorMark": "*"}
        return httpx.Response(200, json=empty, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.Client, "__init__", init)
    monkeypatch.setattr(httpx.Client, "post", post)
    backend = SolrBackend(Catalog(built_data), "http://solr.invalid/solr")
    for _ in range(3):
        backend.query(Query(collection="genes"))
    assert len(posts) == 3
    assert clients == [backend.client] and set(posts) == {backend.client}

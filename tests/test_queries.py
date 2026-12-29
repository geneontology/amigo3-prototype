"""Short query IDs, JSON twins of pages, and the structured digests agents use."""

import json
import random
import re
import shutil
import zlib
from concurrent.futures import ThreadPoolExecutor

import duckdb
import pytest
from fastapi.testclient import TestClient

from amigo3 import api, queries
from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.enrichment import enrich
from amigo3.queries import QueryStore, ResultCache, normalize, query_id
from amigo3.twins import ROUTES

JSON = {"accept": "application/json"}
ENRICHMENT = {"genes": ["GENE1", "GENE2", "GENE3"], "species": "human", "aspect": "F", "min_term_size": 1}


@pytest.fixture
def client(built_data, tmp_path, monkeypatch):
    monkeypatch.setenv("AMIGO3_STATE_DIR", str(tmp_path / "state"))
    with TestClient(create_app(built_data, "duckdb", auth_config=False), follow_redirects=False) as client:
        yield client


def test_same_query_same_id_and_build_carried_alongside(client):
    first = client.post("/api/queries", json={"kind": "enrichment", "params": ENRICHMENT}).json()
    # Order, repeats and display-only fields do not change what was asked.
    shuffled = {**ENRICHMENT, "genes": ["GENE3", "gene1", "GENE2", "GENE1"], "view": "x", "max_results": 7}
    second = client.post("/api/queries", json={"params": shuffled}).json()
    assert first["id"] == second["id"] and re.fullmatch(r"[a-z2-7]{20}", first["id"])
    assert first["url"] == f"/enrichment/q/{first['id']}"
    assert first["created_build"] == first["build_id"]
    stored = client.get(f"/api/queries/{first['id']}").json()
    assert stored["params"] == {
        "genes": ["GENE1", "GENE2", "GENE3"],
        "species": "human",
        "aspect": "F",
        "min_term_size": 1,
    }
    assert client.get("/api/queries/" + "a" * 20).status_code == 404
    bad = client.post("/api/queries", json={"params": {"genes": [], "species": "human"}})
    assert bad.status_code == 422


def test_long_link_redirects_to_short_form_and_both_have_twins(client):
    long = "/enrichment?genes=GENE3,GENE1,GENE2&species=human&aspect=F&min=1&fdr=0.01&show_all=1"
    response = client.get(long)
    assert response.status_code == 303
    short, _, view = response.headers["location"].partition("?")
    assert short == "/enrichment/q/" + query_id("enrichment", normalize("enrichment", ENRICHMENT))
    assert view == "fdr=0.01&show_all=1"
    page = client.get(short)
    assert page.status_code == 200 and "enrichment.js" in page.text
    assert f'<link rel="alternate" type="application/json" href="{short}?format=json">' in page.text
    twin = client.get(short, headers=JSON).json()
    assert twin["query"]["url"] == short and twin["counts"]["population"] == 1
    assert client.get(short + "?format=json").json()["counts"] == twin["counts"]
    # The long form's twin is the same computation, without a redirect.
    assert client.get(long, headers=JSON).json()["query"]["id"] == twin["query"]["id"]
    # Prefill links only fill the form.
    assert client.get("/enrichment?genes=GENE1&species=human&run=0").status_code == 200


def test_every_page_route_has_a_json_twin(client, built_data):
    pages = {
        "/": {"collection": "genes", "q": "GENE1"},
        "/genes/HGNC:1": {},
        "/terms/GO:0004672": {},
        "/gocams/gomodel:test": {},
        "/references/PMID:123": {},
        "/help": {},
        "/help/chat": {},
        "/help/network-enrichment": {},
        "/enrichment": {},
        "/megamodels": {},
        "/predictions": {},
        "/sequences": {},
        "/chat": {},
    }
    covered = set()
    for path, params in pages.items():
        html = client.get(path, params=params)
        assert html.status_code == 200 and html.headers["content-type"].startswith("text/html"), path
        assert html.headers["vary"] == "Accept" and 'type="application/json"' in html.text
        twin = client.get(path, params=params, headers=JSON)
        assert twin.status_code == 200 and twin.headers["content-type"] == "application/json", path
        covered |= {i for i, (pattern, _) in enumerate(ROUTES) if pattern.fullmatch(path)}
    assert client.get("/", params={"q": "GENE1"}, headers=JSON).json()["hits"][0]["id"] == "HGNC:1"
    assert client.get("/help/network-enrichment?format=json").json()["title"] == "Network enrichment help"
    # Every page pattern is exercised here (the query page above).
    assert covered | {0} == set(range(len(ROUTES)))
    # Every HTML page route in the app is covered by a twin pattern.
    routes = [r.path for r in client.app.routes if getattr(r, "include_in_schema", True) is False]
    for path in routes:
        if path.startswith(
            ("/auth", "/help/assets", "/panther", "/api", "/openapi", "/docs", "/redoc")
        ) or path.endswith(".js"):
            continue
        sample = re.sub(r"\{[^}]+\}", "x" if "/q/" not in path else "a" * 20, path)
        assert any(p.fullmatch(sample) for p, _ in ROUTES), path


def test_themes_and_gene_reviews(client):
    record = client.post("/api/queries", json={"params": {**ENRICHMENT, "genes": ["GENE1"]}}).json()
    digest = client.get(f"/api/queries/{record['id']}/themes", params={"threshold": 1}).json()
    assert digest["query"]["id"] == record["id"] and digest["themes"]
    assert {"label", "leading_term", "driver_genes", "terms"} <= digest["themes"][0].keys()
    assert digest["unexplained_study_genes"] == [] and digest["unexplained_gene_annotations"] == {}
    # At a strict threshold nothing passes, so GENE1 is unexplained and its own annotations are listed.
    strict = client.get(f"/api/queries/{record['id']}/themes", params={"threshold": 1e-9}).json()
    assert strict["unexplained_study_genes"] == ["GENE1"]
    assert any(t.startswith("GO:0004672") for t in strict["unexplained_gene_annotations"]["GENE1"])
    reviews = client.get("/api/gene-reviews", params={"genes": "GENE1,NOPE"}).json()
    review = reviews["reviews"][0]
    assert review["symbol"] == "GENE1" and review["description"] == "Frozen review summary."
    assert review["action_counts"] == {"ACCEPT": 1, "MODIFY": 1, "NEW": 1, "REMOVE": 1}
    assert [c["action"] for c in review["changes"]] == ["REMOVE", "MODIFY", "NEW"]
    assert reviews["not_found"] == ["NOPE"]


@pytest.fixture
def edited_client(built_data, tmp_path):
    """The app over a copy of the fixture build, after running some SQL on it."""
    data, clients = tmp_path / "data", []
    shutil.copytree(built_data, data)

    def client(*statements):
        with duckdb.connect(str(Catalog(data).path / "integration.duckdb")) as db:
            for statement in statements:
                db.execute(statement)
        app = create_app(data, "duckdb", auth_config=False, state_dir=tmp_path / "state")
        clients.append(TestClient(app).__enter__())
        return clients[-1]

    yield client
    for opened in clients:
        opened.__exit__(None, None, None)


def test_themes_read_every_term_but_the_result_stays_capped(edited_client):
    # 2,001 more terms with GENE1, so some rank past the 2,000 that /result returns.
    ids = "[format('GO:9{:06d}', i) FOR i IN range(2001)]"
    client = edited_client(
        f"INSERT INTO terms BY NAME SELECT id, 'extra ' || id AS label, 'F' AS aspect FROM (SELECT unnest({ids}) AS id)",
        f"""UPDATE annotations SET isa_partof_closure = list_concat(isa_partof_closure, {ids})
        WHERE gene_id='HGNC:1' AND aspect='F' AND NOT negation""",
    )
    record = client.post("/api/queries", json={"params": {**ENRICHMENT, "genes": ["GENE1"]}}).json()
    result = client.get(f"/api/queries/{record['id']}/result").json()
    assert result["truncated"] and len(result["terms"]) == 2000
    assert result["parameters"]["max_results"] == 2000
    last = "GO:9002000"
    assert last not in {t["id"] for t in result["terms"]}
    digest = client.get(f"/api/queries/{record['id']}/themes", params={"terms": last}).json()
    [term] = digest["requested_terms"]
    assert term["id"] == last and term["label"] == "extra GO:9002000" and "note" not in term
    assert term["rank"] == result["counts"]["terms_with_study_genes"] > 2000
    assert term["genes"] == ["GENE1"]
    # A term with no result is still said to be untested.
    digest = client.get(f"/api/queries/{record['id']}/themes", params={"terms": "GO:0008150"}).json()
    assert digest["requested_terms"][0]["note"].startswith("not tested with study genes")


def test_themes_keep_genes_that_share_a_symbol_apart(edited_client):
    client = edited_client(
        "UPDATE genes SET symbol='MZF1' WHERE id IN ('HGNC:1', 'HGNC:2')",
        "UPDATE annotations SET gene_symbol='MZF1' WHERE gene_id IN ('HGNC:1', 'HGNC:2')",
        # HGNC:1 keeps the kinase annotation; HGNC:2 has its own, in no other gene's terms.
        "INSERT INTO terms BY NAME SELECT 'GO:9000001' AS id, 'extra' AS label, 'F' AS aspect",
        """UPDATE annotations SET aspect='F', negation=false, ontology_class_id='GO:9000001',
        term_label='extra', isa_partof_closure=['GO:9000001'] WHERE gene_id='HGNC:2'""",
        # A background in which one kinase gene in two is unusual enough to pass.
        """INSERT INTO genes BY NAME SELECT 'X:' || i AS id, 'X' || i AS symbol, []::VARCHAR[] AS synonyms,
        ['X:' || i] AS identifiers, 'human' AS species FROM range(100) t(i)""",
        """INSERT INTO annotations BY NAME SELECT 'X:' || i AS gene_id, 'human' AS species, 'F' AS aspect,
        false AS negation, 'IDA' AS evidence_code, ['GO:9000001'] AS isa_partof_closure FROM range(100) t(i)""",
    )
    params = {**ENRICHMENT, "genes": ["HGNC:1", "HGNC:2"]}
    record = client.post("/api/queries", json={"params": params}).json()
    digest = client.get(f"/api/queries/{record['id']}/themes", params={"threshold": 0.2}).json()
    assert digest["themes"][0]["driver_genes"] == ["MZF1 (HGNC:1)"]
    assert digest["unexplained_study_genes"] == ["MZF1 (HGNC:2)"]
    assert digest["unexplained_study_gene_ids"] == ["HGNC:2"]
    annotations = digest["unexplained_gene_annotations"]
    assert set(annotations) == {"MZF1 (HGNC:2)"}
    [annotation] = annotations["MZF1 (HGNC:2)"]
    assert annotation.startswith("GO:9000001 extra")


def test_themes_of_mgsa_resolve_merged_terms(edited_client):
    client = edited_client(
        "INSERT INTO terms BY NAME SELECT 'GO:9000001' AS id, 'extra' AS label, 'F' AS aspect",
        """UPDATE annotations SET isa_partof_closure = list_append(isa_partof_closure, 'GO:9000001')
        WHERE gene_id='HGNC:1' AND aspect='F' AND NOT negation""",
    )
    params = {**ENRICHMENT, "genes": ["GENE1"], "method": "mgsa"}
    record = client.post("/api/queries", json={"params": params}).json()
    result = client.get(f"/api/queries/{record['id']}/result").json()
    [(main, merged)] = [(t, e) for t in result["terms"] for e in t["equivalents"] if e["id"] == "GO:9000001"]
    digest = client.get(f"/api/queries/{record['id']}/themes", params={"terms": merged["id"]}).json()
    [term] = digest["requested_terms"]
    assert term["same_genes_as"] == {"id": main["id"], "label": main["label"]}
    assert term["label"] == "extra" and term["posterior"] == pytest.approx(main["posterior"], abs=1e-4)


@pytest.mark.parametrize("params", [ENRICHMENT, {**ENRICHMENT, "method": "mgsa"}])
def test_stored_enrichment_is_computed_once(client, monkeypatch, params):
    runs = []
    monkeypatch.setattr(api, "enrich", lambda *args: runs.append(args) or enrich(*args))
    query = client.post("/api/queries", json={"params": params}).json()
    first = client.get(f"/api/queries/{query['id']}/result").json()
    assert first["terms"] and first["query"]["id"] == query["id"]
    assert client.get(f"/api/queries/{query['id']}/result").json() == first
    assert client.get(query["url"], headers=JSON).json() == first
    assert len(runs) == 1
    # Themes read every term rather than the capped list, so they have a result of their own.
    themes = client.get(f"/api/queries/{query['id']}/themes").json()
    assert themes["counts"] == first["counts"]
    assert client.get(f"/api/queries/{query['id']}/themes").json() == themes
    assert len(runs) == 2
    other = client.post("/api/queries", json={"params": {**params, "genes": ["GENE1"]}}).json()
    assert client.get(f"/api/queries/{other['id']}/result").json()["counts"]["input"] == 1
    assert len(runs) == 3


def test_result_cache_is_bounded_and_returns_copies():
    text = {n: "".join(random.Random(n).choices("abcdef", k=4000)) for n in range(3)}  # Hardly compressible.
    size = len(zlib.compress(json.dumps({"text": text[0]}).encode(), 1))
    cache, runs = ResultCache(max_bytes=int(2.5 * size)), []

    def get(n):
        return cache.get((n, "build"), lambda: runs.append(n) or {"text": text[n]})

    get(0), get(1)
    get(0)["text"] = "changed by a reader"
    assert get(0) == {"text": text[0]} and runs == [0, 1]
    get(2)  # Room for two: the least recently used, 1, goes.
    assert set(cache.entries) == {(0, "build"), (2, "build")}
    assert cache.size == sum(map(len, cache.entries.values())) <= cache.max_bytes
    get(1)
    assert runs == [0, 1, 2, 1]
    kept = list(cache.entries)
    assert cache.get("too large", lambda: {"text": list(text.values())})["text"][2] == text[2]
    assert list(cache.entries) == kept  # Returned, but not kept at the others' expense.


def test_result_cache_keeps_its_size_right_across_threads():
    cache = ResultCache(max_bytes=2000)

    def read(i):
        n = i % 40
        assert cache.get((n,), lambda: {"n": n, "text": "x" * n}) == {"n": n, "text": "x" * n}

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(read, range(4000)))
    assert 0 < cache.size == sum(map(len, cache.entries.values())) <= 2000


def test_store_limits(tmp_path, monkeypatch):
    store = QueryStore(tmp_path / "q.sqlite")
    monkeypatch.setattr(queries, "NEW_IDS_PER_WINDOW", 1)
    monkeypatch.setattr(queries, "MAX_ROWS", 3)
    for gene in "ABC":
        store.put("enrichment", {"genes": [gene], "species": "human"}, "b", client=gene)
    store.put("enrichment", {"genes": ["A"], "species": "human"}, "b", client="x")  # A repeat is free.
    store.put("enrichment", {"genes": ["D"], "species": "human"}, "b", client="x")
    with pytest.raises(PermissionError):
        store.put("enrichment", {"genes": ["E"], "species": "human"}, "b", client="x")
    # Beyond the cap, the longest-unused entry (B) is forgotten.
    survivors = [g for g in "ABCD" if store.get(query_id("enrichment", {"genes": [g], "species": "human"}))]
    assert survivors == ["A", "C", "D"]
    with pytest.raises(ValueError, match="KB"):
        store.put("enrichment", {"genes": ["x" * 40 + str(i) for i in range(2000)], "species": "human"}, "b")


@pytest.mark.parametrize("collection", ["genes", "terms"])
def test_search_twin_uses_the_pages_recommended_order(client, collection):
    """The page sorts by the recommended preset and leaves it out of its URL."""
    page = client.post("/api/query", json={"collection": collection, "sort": "recommended"}).json()
    by_id = client.post("/api/query", json={"collection": collection}).json()
    assert [h["id"] for h in page["hits"]] != [h["id"] for h in by_id["hits"]]
    for params in ({}, {"sort": "recommended"}):
        twin = client.get("/", params={"collection": collection, **params}, headers=JSON).json()
        assert [h["id"] for h in twin["hits"]] == [h["id"] for h in page["hits"]]
    twin = client.get("/", params={"collection": collection, "sort": "id"}, headers=JSON).json()
    assert [h["id"] for h in twin["hits"]] == [h["id"] for h in by_id["hits"]]


@pytest.mark.parametrize(
    "params, fields",
    [
        ({"collection": "terms"}, [("obsolete", [False])]),
        ({"collection": "terms", "obsolete": "include"}, []),
        (
            {"collection": "terms", "filters": '[{"id":"o","field":"obsolete","values":[true]}]'},
            [("obsolete", [True])],
        ),
        ({"collection": "genes"}, []),
    ],
)
def test_search_twin_leaves_out_obsolete_terms_as_the_page_does(client, monkeypatch, params, fields):
    asked = []
    engine = client.app.state.engine
    monkeypatch.setattr(engine, "query", lambda query: asked.append(query) or {"hits": []})
    assert client.get("/", params=params, headers=JSON).status_code == 200
    assert [(f.field, f.values) for f in asked[0].filters] == fields


def test_search_twin_rejects_filters_that_are_not_a_list(client):
    assert client.get("/", params={"filters": '{"field":"id"}'}, headers=JSON).status_code == 422


def test_storing_a_query_again_keeps_the_build_that_first_stored_it(tmp_path):
    store = QueryStore(tmp_path / "q.sqlite")
    params = {"genes": ["A"], "species": "human"}
    first = store.put("enrichment", params, "old-build")
    again = store.put("enrichment", params, "new-build")
    assert again == first == store.get(first["id"])
    assert again["created_build"] == "old-build"


def test_store_forgets_addresses_with_nothing_in_the_window(tmp_path, monkeypatch):
    store = QueryStore(tmp_path / "q.sqlite")
    clock = [1000.0]
    monkeypatch.setattr(queries.time, "time", lambda: clock[0])
    store.put("enrichment", {"genes": ["A"], "species": "human"}, "b", client="first")
    clock[0] += queries.WINDOW_SECONDS + 1
    store.put("enrichment", {"genes": ["B"], "species": "human"}, "b", client="second")
    assert list(store.recent) == ["second"]

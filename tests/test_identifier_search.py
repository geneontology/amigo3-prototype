"""Identifiers are found bare or prefixed, and an exact name or ID ranks first in any case."""

import hashlib
import os

import duckdb
import httpx
import pytest

from amigo3.catalog import Catalog
from amigo3.duck import DuckBackend
from amigo3.query import Query, Sort
from amigo3.solr import TEXT_TYPE, SolrBackend, publish
from amigo3.sources import digest, write_json

# ID, label and the rest of the searchable text.
RECORDS = [
    ("ComplexPortal:CPX-1", "SMAD2-SMAD3-SMAD4 complex", ""),
    ("FB:FBgn0000014", "abd-A", ""),
    ("GO:0006281", "DNA repair", "PMID:123"),
    ("GO:0140101", "catalytic activity: acting on a tRNA:mRNA duplex", ""),
    ("HGNC:11998", "TP53", "UniProtKB:P04637 ENSEMBL:ENSG00000141510"),
    ("HGNC:11999", "TP53BP1", "binds TP53"),
    ("HGNC:6973", "MDM2", "ubiquitinates TP53"),
    ("PomBase:SPAC1002.03c", "gls2", ""),
    ("SGD:S000000001", "a/b (c)", ""),
    ("SGD:S000000002", "a/b (c) d", ""),
    ("WB:WBGene00000001", "Å*", ""),
    ("WB:WBGene00000002", "å* å*", ""),
]


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    data = tmp_path_factory.mktemp("identifiers")
    build_id = hashlib.sha256(repr(RECORDS).encode()).hexdigest()[:16]
    path = data / "builds" / build_id
    path.mkdir(parents=True)
    with duckdb.connect(str(path / "integration.duckdb")) as db:
        db.execute("CREATE TABLE terms(id VARCHAR, label VARCHAR, aspect VARCHAR, search_text VARCHAR)")
        db.executemany("INSERT INTO terms VALUES ($1, $2, 'P', concat_ws(' ', $1, $2, $3))", RECORDS)
        db.execute(f"COPY terms TO '{path / 'terms.parquet'}'")
    write_json(
        path / "manifest.json",
        {"counts": {"terms": len(RECORDS)}, "files": {"terms.parquet": digest(path / "terms.parquet")}},
    )
    write_json(data / "current.json", {"build_id": build_id})
    return Catalog(data)


@pytest.fixture(scope="module", params=["duckdb", "solr"])
def engine(request, catalog):
    if request.param == "duckdb":
        return DuckBackend(catalog)
    url = os.environ.get("AMIGO3_TEST_SOLR")
    if not url:
        pytest.skip("Set AMIGO3_TEST_SOLR to exercise real Solr")
    publish(catalog, url)
    return SolrBackend(catalog, url)


def search(engine, text, sort="recommended"):
    return [hit["id"] for hit in engine.query(Query(collection="terms", search=text, sort=sort))["hits"]]


@pytest.mark.parametrize(
    "identifier, record",
    [
        ("ComplexPortal:CPX-1", "ComplexPortal:CPX-1"),
        ("FB:FBgn0000014", "FB:FBgn0000014"),
        ("GO:0006281", "GO:0006281"),
        ("PMID:123", "GO:0006281"),
        ("UniProtKB:P04637", "HGNC:11998"),
        ("ENSEMBL:ENSG00000141510", "HGNC:11998"),
        ("PomBase:SPAC1002.03c", "PomBase:SPAC1002.03c"),
        ("SGD:S000000001", "SGD:S000000001"),
        ("WB:WBGene00000001", "WB:WBGene00000001"),
    ],
)
def test_identifiers_are_found_prefixed_and_bare(engine, identifier, record):
    prefix, local = identifier.split(":")
    for typed in (identifier, identifier.lower(), local, local.lower()):
        assert search(engine, typed) == [record], typed
    # The prefix and local part must stay together: neither half alone, nor another prefix, is enough.
    assert search(engine, "XX:" + local) == search(engine, prefix + ":XX") == []


def test_labels_containing_colons_are_found(engine):
    for typed in ("activity: acting", "tRNA:mRNA", "trna:mrna duplex"):
        assert search(engine, typed) == ["GO:0140101"], typed


@pytest.mark.parametrize("typed", ["TP53", "tp53", " Tp53 "])
def test_exact_name_ranks_first_in_any_case(engine, typed):
    assert search(engine, typed) == ["HGNC:11998", "HGNC:6973", "HGNC:11999"]


@pytest.mark.parametrize(
    "typed, first",
    [
        ("hgnc:11998", "HGNC:11998"),
        # Characters with a meaning in Solr queries and regular expressions, and a non-ASCII letter.
        ("A/B (C) D", "SGD:S000000002"),
        ("å*", "WB:WBGene00000001"),
        ("Å* å*", "WB:WBGene00000002"),
    ],
)
def test_exact_match_covers_ids_and_punctuation(engine, typed, first):
    assert search(engine, typed)[:1] == [first]


def test_longest_search_can_be_ranked(engine):
    assert search(engine, "é" * 500) == search(engine, "/*." * 166) == []


def test_requested_sort_values_stay_case_sensitive(engine):
    clause = Sort(field="label", direction="desc", value="tp53")
    assert search(engine, "tp53", [clause])[0] == "HGNC:11998"
    clause = Sort(field="label", direction="desc", value="MDM2")
    assert search(engine, "tp53", [clause])[0] == "HGNC:6973"
    clause = Sort(field="label", direction="desc", value="mdm2")
    assert search(engine, "tp53", [clause])[0] == "HGNC:11998"


@pytest.mark.skipif(not os.getenv("AMIGO3_TEST_SOLR"), reason="Set AMIGO3_TEST_SOLR to a local Solr URL")
def test_republishing_replaces_an_earlier_text_type(catalog):
    """Deleting a build's receipt and publishing again re-indexes its core with the current analysis."""
    url = os.environ["AMIGO3_TEST_SOLR"]
    core = f"{url}/{publish(catalog, url)['core']}"
    old = {**TEXT_TYPE, "analyzer": {k: v for k, v in TEXT_TYPE["analyzer"].items() if k != "charFilters"}}
    httpx.post(f"{core}/schema", json={"replace-field-type": old}, timeout=60).raise_for_status()
    (catalog.path / "solr.json").unlink()
    publish(catalog, url)
    assert search(SolrBackend(catalog, url), "P04637") == ["HGNC:11998"]

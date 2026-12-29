"""DuckDB and Solr answer the same queries alike, over every collection and field."""

import os
from typing import get_args

import duckdb
import pytest

from amigo3.catalog import Catalog
from amigo3.db import open_build
from amigo3.duck import DuckBackend
from amigo3.query import Collection, Facet, Filter, Page, Query, Sort
from amigo3.solr import SolrBackend, publish
from amigo3.sources import digest, write_json

pytestmark = pytest.mark.skipif(
    not os.getenv("AMIGO3_TEST_SOLR"), reason="Set AMIGO3_TEST_SOLR to a local Solr URL"
)


def both_engines(data):
    catalog, url = Catalog(data), os.environ["AMIGO3_TEST_SOLR"]
    publish(catalog, url)
    return DuckBackend(catalog), SolrBackend(catalog, url)


@pytest.fixture(scope="module")
def engines(pattern_data):
    """The one fixture with records in every collection."""
    engines = both_engines(pattern_data)
    # DuckDB reuses a database that is already open, which saves most of the time these many queries take.
    with open_build(engines[0].catalog.path):
        yield engines


def answers(engines, **query):
    query = Query(page=Page(size=100), **query)
    results = [engine.query(query) for engine in engines]
    assert results[0]["total"] <= 100, "Compare whole results, not only the first page"
    return [{k: result[k] for k in ("total", "hits", "facets")} for result in results]


@pytest.mark.parametrize("collection", get_args(Collection))
def test_filters_facets_and_sorts_agree_on_every_field(engines, collection):
    config = engines[0].catalog.collections[collection]
    assert config["count"], "The fixture has no records to compare"
    differ = []

    def compare(kind, field, **query):
        duck, solr = answers(engines, collection=collection, **query)
        if duck != solr:
            differ.append((kind, field))
        return duck

    for field, spec in config["fields"].items():
        if field == "search_text" or not spec["indexed"]:
            continue
        present = compare(
            "present values",
            field,
            filters=[Filter(id="present", field=field, op="exists")],
            facets={"values": Facet(field=field, limit=1000)},
        )
        buckets = present["facets"]["values"]["buckets"]
        sortable = not spec["multivalued"]
        if sortable:
            compare("ascending", field, sort=[Sort(field=field)])
        # Leaving out the commonest value keeps the records that have none.
        compare(
            "without a value, descending" if sortable else "without a value",
            field,
            filters=[Filter(id="other", field=field, op="not_in", values=[b["value"]]) for b in buckets[:1]],
            sort=[Sort(field=field, direction="desc")] if sortable else [],
        )
    assert differ == []


def small_build(data, build_id, rows):
    """A published build with only these genes."""
    path = data / "builds" / build_id
    path.mkdir(parents=True)
    with duckdb.connect(str(path / "integration.duckdb")) as db:
        db.execute("""CREATE TABLE genes(id VARCHAR, symbol VARCHAR, name VARCHAR, species VARCHAR,
            has_review BOOLEAN, annotation_count BIGINT, search_text VARCHAR)""")
        db.executemany("INSERT INTO genes VALUES (?, ?, ?, 'human', ?, ?, ?)", rows)
        db.execute(f"COPY genes TO '{path / 'genes.parquet'}'")
    write_json(
        path / "manifest.json",
        {"counts": {"genes": len(rows)}, "files": {"genes.parquet": digest(path / "genes.parquet")}},
    )
    write_json(data / "current.json", {"build_id": build_id})
    return both_engines(data)


@pytest.fixture(scope="module")
def gaps(tmp_path_factory):
    """Genes with empty and missing values of each type, which the published collections rarely mix."""
    rows = [
        ("X:1", "b", None, True, 3, ""),
        ("X:2", "", None, None, None, ""),
        ("X:3", None, None, False, -1, ""),
        ("X:4", "a", None, None, 0, ""),
        ("X:5", "", None, True, None, ""),
        ("X:6", None, None, False, 0, ""),
    ]
    return small_build(tmp_path_factory.mktemp("gaps"), "205c0de0205c0de0", rows)


@pytest.fixture(scope="module")
def cats(tmp_path_factory):
    names = [
        ("X:1", "CTSB", "cathepsin B", 90),
        ("X:2", "CATG", "cathepsin G", 80),
        ("X:3", "CECR1", "cat eye syndrome candidate", 1),
        ("X:4", "CAT", "catalase", 0),
        ("X:5", "SCAT5", "scatter factor", 70),
        ("X:6", "PIGA", "phosphatidylinositolglycan anchor", 0),
    ]
    rows = [(i, symbol, name, False, count, f"{i} {symbol} {name}") for i, symbol, name, count in names]
    return small_build(tmp_path_factory.mktemp("cats"), "207c0de0207c0de0", rows)


@pytest.mark.parametrize(
    "search, solr_order, only_on_duckdb",
    [
        # The exact symbol, then the whole word, then names that start with it, by annotation count.
        ("cat", "4312", "5"),
        ("CAT eye", "3", ""),
        ("cathep", "12", ""),
        ("syn cat", "3", ""),
        ("X:", "125346", ""),
        ("phosphatidylinositolgly", "6", ""),
    ],
)
def test_whole_words_rank_above_the_start_of_a_word(cats, search, solr_order, only_on_duckdb):
    duck, solr = answers(cats, collection="genes", search=search, sort="recommended")
    found = [[hit["id"].removeprefix("X:") for hit in result["hits"]] for result in (duck, solr)]
    assert "".join(found[1]) == solr_order
    assert "".join(n for n in found[0] if n not in only_on_duckdb) == solr_order
    assert solr["total"] == len(solr_order)


@pytest.mark.parametrize("search, records", [("cat", 4), ("cathep", 2), ("cat eye", 1)])
def test_split_breakdowns_count_what_the_search_found(cats, search, records):
    """Solr counts the cells in a second query, which must find the same records as the first."""
    breakdowns = {"b": {"field": "species", "split_by": "has_review"}}
    query = Query(collection="genes", search=search, breakdowns=breakdowns)
    duck, solr = (engine.query(query)["breakdowns"]["b"] for engine in cats)
    [bucket] = solr["buckets"]
    assert bucket["count"] == records and bucket["segments"] == [{"value": False, "count": records}]
    if search != "cat":  # DuckDB also finds it inside a word.
        assert duck == solr


@pytest.mark.parametrize(
    "field, ascending, descending",
    [
        # Missing and empty strings are one group, last in both directions, in ID order.
        ("symbol", "412356", "142356"),
        ("has_review", "361524", "153624"),
        # A missing number sorts as 0.
        ("annotation_count", "324561", "124563"),
    ],
)
def test_missing_and_empty_values_have_one_place(gaps, field, ascending, descending):
    for direction, expected in (("asc", ascending), ("desc", descending)):
        for result in answers(gaps, collection="genes", sort=[Sort(field=field, direction=direction)]):
            assert [hit["id"] for hit in result["hits"]] == [f"X:{n}" for n in expected]


@pytest.mark.parametrize(
    "search, on_duckdb, on_solr",
    [
        ("kinase", 2, 2),
        ("KINASE Protein", 1, 1),
        ("GO:0016301", 1, 1),
        ("0016301", 1, 1),
        ("kinases", 0, 0),
        # The start of a word in a name or ID.
        ("kin", 2, 2),
        ("GO:001630", 1, 1),
        # Known differences. DuckDB finds any part of a word; Solr only the start of one.
        ("inase", 2, 0),
        ("O:001630", 1, 0),
        # Solr drops punctuation; DuckDB looks for it.
        ("kinase,", 0, 2),
        ('"kinase', 0, 2),
        ("protein-kinase", 0, 1),
        ("kinase / activity", 0, 2),
        # So a search for punctuation alone finds nothing on Solr, and every ID on DuckDB.
        (":", "all", 0),
    ],
)
def test_text_search_differs_only_in_known_ways(engines, search, on_duckdb, on_solr):
    duck, solr = answers(engines, collection="terms", search=search, sort="recommended")
    if on_duckdb == "all":
        on_duckdb = engines[0].catalog.collections["terms"]["count"]
    assert (duck["total"], solr["total"]) == (on_duckdb, on_solr)
    if on_duckdb == on_solr:
        assert duck == solr

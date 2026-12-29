"""Build-time Boolean metadata and its search contract across query backends."""

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.boolean import MAX_VARIABLES, dynamics_metadata
from amigo3.build import build
from amigo3.catalog import Catalog
from amigo3.duck import DuckBackend
from amigo3.query import Query
from amigo3.solr import SolrBackend, publish


def chain(size, *, faulty=False):
    parts = [{"node": {"id": f"v{i}"}} for i in range(size)]
    if faulty:
        parts[-1]["node"]["activation_logic"] = {"element": "missing"}
    return {
        "module": {
            "id": "root",
            "parts": parts,
            "connections": [
                {"source": f"v{i}", "target": f"v{i + 1}", "connection_type": "CAUSES"}
                for i in range(size - 1)
            ],
        }
    }


@pytest.mark.parametrize(
    "size,faulty,status",
    [
        (1, False, "no_signed_connections"),
        (2, False, "simulable"),
        (2, True, "logic_problems"),
        (MAX_VARIABLES, False, "simulable"),
        (MAX_VARIABLES + 1, False, "too_large"),
        (MAX_VARIABLES + 1, True, "too_large"),
    ],
)
def test_dynamics_status_and_size_boundary(size, faulty, status):
    result = dynamics_metadata(chain(size, faulty=faulty))
    assert result == {
        "dynamics_status": status,
        "boolean_variable_count": size if size > 1 else 0,
        "boolean_input_count": 1 if size > 1 else 0,
        "has_boolean_scenarios": False,
        "boolean_scenario_count": 0,
        "expected_attractor_kinds": [],
    }


def test_only_scenarios_shown_by_dynamics_are_counted():
    document = chain(2)
    document["executable_models"] = [
        {
            "id": "boolean",
            "model_type": "BOOLEAN",
            "derivation": "DERIVED_FROM_MODULE",
            "scenarios": [
                {"id": "on", "expected_attractor_kind": "FIXED_POINT"},
                {"id": "off", "expected_attractor_kind": "FIXED_POINT"},
                {"id": "cycle", "expected_attractor_kind": "CYCLIC"},
                {"id": "no_expectation"},
                {"id": "bad_setting", "settings": [{"element": "missing", "active": True}]},
                {"label": "Missing ID"},
            ],
        },
        {"model_type": "ODE", "derivation": "DERIVED_FROM_MODULE", "scenarios": [{"id": "ode"}]},
        {"model_type": "BOOLEAN", "scenarios": [{"id": "not_derived"}]},
        {"model_type": "BOOLEAN", "derivation": "DERIVED_FROM_MODULE", "scenarios": [{"id": "second"}]},
    ]
    result = dynamics_metadata(document)
    assert result["has_boolean_scenarios"] is True
    assert result["boolean_scenario_count"] == 6
    assert result["expected_attractor_kinds"] == ["CYCLIC", "FIXED_POINT"]
    document["executable_models"] = [{"model_type": "BOOLEAN", "derivation": "DERIVED_FROM_MODULE"}]
    assert dynamics_metadata(document)["has_boolean_scenarios"] is False


@pytest.fixture(scope="module")
def dynamics_data(built_data, tmp_path_factory):
    data = tmp_path_factory.mktemp("dynamics-search") / "data"
    shutil.copytree(built_data, data)
    repository = data / "review_repo"
    for name, doc in [("signed", chain(3)), ("faulty", chain(3, faulty=True)), ("large", chain(65))]:
        doc.update(id=f"MODULE:{name}", title=name)
        (repository / f"modules/{name}.yaml").write_text(json.dumps(doc))
    fixtures = Path(__file__).parent / "fixtures" / "boolean"
    for name in ("erk_cascade", "jak_stat_signaling"):
        shutil.copy(fixtures / f"{name}.yaml", repository / f"modules/{name}.yaml")
    build(data, repository=repository)
    return data


def test_dynamics_collection_api(dynamics_data):
    with TestClient(create_app(dynamics_data, "duckdb")) as client:
        config = client.get("/api/collections").json()["collections"]["modules"]
        assert "dynamics_status" in config["facets"]
        assert "boolean_variable_count" in config["range_facets"]
        assert "boolean_scenario_count" in config["range_facets"]
        assert config["fields"]["has_boolean_scenarios"]["type"] == "boolean"
        assert config["fields"]["expected_attractor_kinds"]["multivalued"] is True
        assert "dynamics_status" in config["display_presets"]["dynamics"]["fields"]
        response = client.post("/api/query", json={"collection": "modules", "sort": "curated_dynamics"})
        assert response.status_code == 200, response.text
        hits = response.json()["hits"]
        counts = [row["boolean_scenario_count"] for row in hits]
        assert counts == sorted(counts, reverse=True)
        assert counts[0] > 0 and counts[-1] == 0
        erk = next(row for row in hits if row["id"] == "MODULE:erk_cascade")
        document = yaml.safe_load((dynamics_data / "review_repo/modules/erk_cascade.yaml").read_text())
        assert {k: erk[k] for k in dynamics_metadata(document)} == dynamics_metadata(document)


@pytest.mark.parametrize("backend", ["duckdb", "solr"])
def test_dynamics_filters_facets_ranges_and_sort(dynamics_data, backend):
    if backend == "solr" and not os.getenv("AMIGO3_TEST_SOLR"):
        pytest.skip("Requires real Solr")
    catalog = Catalog(dynamics_data)
    reference = DuckBackend(catalog)
    engine = reference
    if backend == "solr":
        url = os.environ["AMIGO3_TEST_SOLR"]
        publish(catalog, url)
        engine = SolrBackend(catalog, url)
    query = Query.model_validate(
        {
            "collection": "modules",
            "sort": "curated_dynamics",
            "filters": [{"id": "status", "field": "dynamics_status", "op": "in", "values": ["simulable"]}],
            "facets": {
                "status": {"field": "dynamics_status", "exclude_filters": ["status"]},
                "curated": {"field": "has_boolean_scenarios"},
                "expected": {"field": "expected_attractor_kinds"},
            },
            "histograms": {"size": {"field": "boolean_variable_count"}},
        }
    )
    result = engine.query(query)
    assert result["total"] == 3
    assert {b["value"]: b["count"] for b in result["facets"]["status"]["buckets"]} == {
        "simulable": 3,
        "logic_problems": 1,
        "too_large": 1,
        "no_signed_connections": 1,
    }
    assert {b["value"]: b["count"] for b in result["facets"]["curated"]["buckets"]} == {True: 2, False: 1}
    assert {b["value"] for b in result["facets"]["expected"]["buckets"]} == {"FIXED_POINT", "CYCLIC"}
    assert result["histograms"]["size"]["total"] == 3
    for field, values, op in [
        ("has_boolean_scenarios", [True], "in"),
        ("expected_attractor_kinds", ["CYCLIC"], "in"),
        ("boolean_variable_count", [2, 64], "between"),
        ("boolean_input_count", [1], "gte"),
        ("boolean_scenario_count", [1, 100], "between"),
    ]:
        filtered = Query.model_validate(
            {
                "collection": "modules",
                "sort": "boolean_scenarios",
                "filters": [{"id": "f", "field": field, "values": values, "op": op}],
            }
        )
        actual = engine.query(filtered)
        assert actual["total"] > 0
        assert actual["hits"] == reference.query(filtered)["hits"]
    if backend == "solr":
        expected = reference.query(query)
        for key in ("hits", "facets", "histograms"):
            assert result[key] == expected[key]


@pytest.mark.parametrize("name", ["step", "inner"])
def test_module_with_an_id_shared_across_levels_fails_with_its_name(built_data, tmp_path, name):
    """'step' has an annoton with its own ID; 'inner' repeats the ID of the step that holds it."""
    data = tmp_path / "data"
    shutil.copytree(built_data, data)
    step = (
        {"id": "step", "annotons": [{"id": "step", "participant": {}}]}
        if name == "step"
        else {"id": "step", "parts": [{"node": {"id": "inner", "parts": [{"node": {"id": "step"}}]}}]}
    )
    document = chain(3)
    document["id"] = "MODULE:shared_id"
    document["module"]["parts"] += [
        {"node": {"id": "group", "parts": [{"node": step}, {"node": {"id": "x"}}]}}
    ]
    document["module"]["connections"] += [
        {"source": "step", "target": "x", "connection_type": "CAUSES"},
        {"source": "group", "target": "v0", "connection_type": "CAUSES"},
    ]
    repository = data / "review_repo"
    (repository / "modules/shared_id.yaml").write_text(yaml.safe_dump(document))
    with pytest.raises(
        ValueError, match=r"Module MODULE:shared_id .*shares its ID.*\(step > (inner > )?step\)"
    ):
        build(data, repository / "genes", repository)

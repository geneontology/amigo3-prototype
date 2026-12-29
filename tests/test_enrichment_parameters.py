"""Each target × method honours its own parameters, rejects the rest, and reports only what it used."""

import re

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from amigo3.api import create_app
from amigo3.enrichment import METHODS, OPTIONAL_PARAMETERS, TARGETS, EnrichmentRequest

GO_FILTERS = {"aspect", "evidence", "exclude_anti_slim", "exclude_review_flagged"}
NETWORK = {"network_taxon", "network_permutations", "network_seed", "network_alternative"}
# The specification, written out rather than derived from the implementation.
HONOURED = {
    ("go", "hypergeometric"): GO_FILTERS,
    ("go", "mgsa"): GO_FILTERS | {"mgsa_samples_per_term"},
    ("go", "network"): GO_FILTERS | NETWORK,
    ("gocam", "hypergeometric"): set(),
    ("gocam", "mgsa"): {"mgsa_samples_per_term"},
    ("neighborhood", "neighborhood"): NETWORK,
}
IMPOSSIBLE = [(t, m) for t in TARGETS for m in METHODS if (t, m) not in HONOURED]
NON_DEFAULT = {
    "aspect": "F",
    "evidence": "iba",
    "exclude_anti_slim": True,
    "exclude_review_flagged": True,
    "network_taxon": "NCBITaxon:9606",
    "network_permutations": 199,
    "network_seed": 7,
    "network_alternative": "less",
    "mgsa_samples_per_term": 10,
}
CELLS = [(t, m, k) for (t, m) in HONOURED for k in OPTIONAL_PARAMETERS]


def body(target, method, **extra):
    return {"genes": ["GENE1", "GENE2"], "species": "human", "target": target, "method": method, **extra}


@pytest.fixture(scope="module")
def client(megamodel_data):
    return TestClient(create_app(megamodel_data, "duckdb"))


def test_table_covers_every_parameter():
    assert set(NON_DEFAULT) == set(OPTIONAL_PARAMETERS)
    assert len(HONOURED) + len(IMPOSSIBLE) == len(TARGETS) * len(METHODS)


@pytest.mark.parametrize(("target", "method", "key"), CELLS)
def test_request_accepts_only_honoured_parameters(target, method, key):
    if key in HONOURED[target, method]:
        request = EnrichmentRequest(**body(target, method, **{key: NON_DEFAULT[key]}))
        assert getattr(request, key) == NON_DEFAULT[key]
    else:
        with pytest.raises(ValidationError, match=f"{key} does not apply"):
            EnrichmentRequest(**body(target, method, **{key: NON_DEFAULT[key]}))


@pytest.mark.parametrize(("target", "method"), IMPOSSIBLE)
def test_request_rejects_impossible_combinations(target, method):
    with pytest.raises(ValidationError, match="cannot be tested with method"):
        EnrichmentRequest(**body(target, method))


def test_neighborhood_method_implies_its_target():
    assert EnrichmentRequest(genes=["G"], species="human", method="neighborhood").target == "neighborhood"


@pytest.mark.parametrize(("target", "method"), list(HONOURED))
def test_results_report_only_parameters_used(client, target, method):
    honoured = HONOURED[target, method]
    response = client.post(
        "/api/enrichment", json=body(target, method, min_term_size=1, **{k: NON_DEFAULT[k] for k in honoured})
    )
    assert response.status_code == 200, response.text
    parameters = response.json()["parameters"]
    assert set(OPTIONAL_PARAMETERS) & set(parameters) == honoured
    assert {k: parameters[k] for k in honoured} == {k: NON_DEFAULT[k] for k in honoured}
    labels = {"aspect_label", "evidence_label", "exclusions"}
    assert labels <= set(parameters) if target == "go" else not labels & set(parameters)
    assert parameters["target_label"] == TARGETS[target]
    assert parameters["method_label"] == METHODS[method]


REJECTIONS = [
    *(body(t, m) for t, m in IMPOSSIBLE),
    *(body(t, m, **{k: NON_DEFAULT[k]}) for t, m, k in CELLS if k not in HONOURED[t, m]),
    {"genes": ["GENE1"], "species": "human", "target": "go", "method": "neighborhood"},
]


@pytest.mark.parametrize("request_body", REJECTIONS)
@pytest.mark.parametrize("endpoint", ["/api/enrichment", "/api/enrichment/network/edges"])
def test_rejections_share_one_error_shape(client, endpoint, request_body):
    response = client.post(endpoint, json={**request_body, "term_id": "GO:0004672"})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["type"] == "value_error" and error["loc"] == ["body"]
    assert re.search("do(es)? not apply|cannot be tested", error["msg"])

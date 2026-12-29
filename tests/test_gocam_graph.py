from copy import deepcopy

import pytest
from gocam.datamodel import Model
from gocam.utils import IMPLICIT_CAUSAL_ASSOCIATION_CHAINS, model_to_digraph

from amigo3.gocam_graph import activity_graph
from amigo3.metrics import gocam_metrics


def activity(identifier, associations=()):
    return {
        "id": identifier,
        "enabled_by": {"term": "TEST:" + identifier},
        "molecular_associations": list(associations),
    }


@pytest.mark.parametrize("producer,consumer", sorted(IMPLICIT_CAUSAL_ASSOCIATION_CHAINS))
def test_matches_upstream_rules_and_preserves_support(producer, consumer):
    output = {"predicate": producer, "molecule": "m", "evidence": [{"reference": "PMID:1"}]}
    input_ = {"predicate": consumer, "molecule": "m", "evidence": [{"reference": "PMID:2"}]}
    model = {
        "id": "gomodel:test",
        "title": "Test",
        "activities": [activity("a", [output]), activity("b", [input_])],
    }
    original = deepcopy(model)
    graph = activity_graph(model)
    assert {(e["source"], e["target"]) for e in graph["edges"]} == set(
        model_to_digraph(Model.model_validate(model)).edges
    )
    assert graph["edges"][0]["supports"] == [{"molecule": "m", "upstream": output, "downstream": input_}]
    assert not graph["edges"][0]["explicit"]
    assert model == original
    assert gocam_metrics(model)["causal_edge_count"] == 1


def test_deduplication_preserves_predicates_evidence_and_explicit_inferred_overlap():
    a = activity("a", [{"predicate": "RO:0002234", "molecule": "m"}])
    a["causal_associations"] = [
        {"predicate": "RO:0002629", "downstream_activity": "b", "evidence": [{"reference": "PMID:1"}]},
        {"predicate": "RO:0002629", "downstream_activity": "b", "evidence": [{"reference": "PMID:2"}]},
        {"predicate": "RO:0002630", "downstream_activity": "b"},
        {"predicate": "RO:0002629", "downstream_activity": "outside"},
    ]
    b = activity("b", [{"predicate": "RO:0002233", "molecule": "m"}])
    model = {"activities": [a, b]}
    graph = activity_graph(model)
    assert len(graph["edges"]) == 2
    assert graph["edges"][0]["associations"] == a["causal_associations"][:2]
    assert all(e["explicit"] and len(e["supports"]) == 1 for e in graph["edges"])
    assert graph["omitted"][0]["reason"] == "external_target"
    assert gocam_metrics(model)["causal_edge_count"] == 1  # metrics count connected pairs


def test_no_class_matching_self_inference_or_unenabled_inference():
    a = activity(
        "a", [{"predicate": "RO:0002234", "molecule": "m1"}, {"predicate": "RO:0002233", "molecule": "m1"}]
    )
    b = activity("b", [{"predicate": "RO:0002233", "molecule": "m2"}])
    c = {"id": "unenabled", "molecular_associations": [{"predicate": "RO:0002233", "molecule": "m1"}]}
    model = {
        "activities": [a, b, c],
        "molecules": [{"id": "m1", "term": "CHEBI:1"}, {"id": "m2", "term": "CHEBI:1"}],
    }
    assert activity_graph(model)["edges"] == []


def test_duplicate_ids_keep_records_and_report_ambiguous_assertions():
    a = activity("shared", [{"predicate": "RO:0002234", "molecule": "m"}])
    alternative = deepcopy(a)
    alternative["enabled_by"]["term"] = "TEST:alternative"
    b = activity("b", [{"predicate": "RO:0002233", "molecule": "m"}])
    b["causal_associations"] = [{"predicate": "RO:0002629", "downstream_activity": "shared"}]
    graph = activity_graph({"activities": [a, alternative, b]})
    assert len({n["id"] for n in graph["nodes"]}) == 3
    assert graph["duplicate_activity_ids"] == ["shared"]
    assert len(graph["edges"]) == 2
    assert graph["omitted"][0]["reason"] == "ambiguous_target"


def test_multiple_intermediates_share_one_edge_with_all_supports():
    model = {
        "activities": [
            activity("a", [{"predicate": "RO:0002234", "molecule": m} for m in ("m1", "m2")]),
            activity("b", [{"predicate": "RO:0002233", "molecule": m} for m in ("m1", "m2")]),
        ]
    }
    edges = activity_graph(model)["edges"]
    assert len(edges) == 1
    assert [s["molecule"] for s in edges[0]["supports"]] == ["m1", "m2"]

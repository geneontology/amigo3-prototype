"""Constraint-based (FBA) models of modules: solver behaviour, build-time facets, API and chat tool.

Conformance with ai-gene-review is in test_fba_conformance.py; these tests pin the
behaviour that matters biologically and the AmiGO integration around it.
"""

import asyncio
import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.build import build
from amigo3.catalog import Catalog
from amigo3.chat_tools import DuckTools
from amigo3.duck import DuckBackend
from amigo3.fba import PARAMETERS, compile_model, fba_metadata, run_scenario, simulate, translate
from amigo3.query import Query

CASES = Path(__file__).parent / "fixtures" / "fba" / "conformance" / "cases"


def doc(parts, connections, **extra):
    return {
        "id": "MODULE:synthetic",
        "title": "Synthetic",
        "module": {"id": "m", "parts": parts, "connections": connections},
        **extra,
    }


def step(identifier, **extra):
    return {"node": {"id": identifier, "label": identifier, **extra}}


def flow(source, target, kind="PROVIDES_INPUT_FOR"):
    return {"source": source, "target": target, "connection_type": kind}


def fba_model(*scenarios):
    return [
        {
            "id": "m_fba",
            "model_type": "CONSTRAINT_BASED",
            "derivation": "DERIVED_FROM_MODULE",
            "scenarios": list(scenarios),
        }
    ]


def module(name):
    return yaml.safe_load((CASES / name / "module.yaml").read_text())


def test_reconverging_routes_reach_the_optimum():
    """X can use T1 or T2, Y only T2: the optimum sends X to T1 so Y keeps T2."""
    model = compile_model(
        doc(
            [step(n) for n in ("a", "x", "y", "t1", "t2")],
            [flow("a", "x"), flow("a", "y"), flow("x", "t1"), flow("x", "t2"), flow("y", "t2")],
        )
    )
    sim = simulate(model, {"t1": 0.5, "t2": 0.5})
    assert sim["reaction_bounds"]["t1"] == sim["reaction_bounds"]["t2"] == 50.0
    assert sim["total_export_flux"] == 100.0
    assert sim["max_residual"] == 0


@pytest.mark.parametrize(
    "settings,bound",
    [
        ({"iso3": False}, 100.0),
        ({"iso1": False, "iso2": False, "iso3": False}, 0.0),
        ({"iso1": 0.2, "iso2": 0.3, "iso3": False}, 50.0),
    ],
)
def test_isozymes_add_up(settings, bound):
    variants = [{"id": f"iso{i}", "label": f"iso{i}"} for i in (1, 2, 3)]
    model = compile_model(
        doc(
            [step("supply"), step("enzyme", variant_sets=[{"id": "vs", "variants": variants}])],
            [flow("supply", "enzyme")],
        )
    )
    assert model["reactions"][1]["gpr_rule_text"] == "(iso1 | iso2 | iso3)"
    assert simulate(model, settings)["reaction_bounds"]["enzyme"] == bound


def test_competing_inhibition_applies_once():
    """A quarter of the capacity, not a quarter of the step and again of the handoff into it."""
    model = compile_model(
        doc(
            [step(i) for i in ("a", "b", "rival", "rival_end")],
            [flow("a", "b"), flow("rival", "rival_end"), flow("rival", "b", "NEGATIVELY_REGULATES")],
        )
    )
    assert simulate(model)["reaction_fluxes"]["b"] == 25.0
    assert simulate(model, {"rival": False})["reaction_fluxes"]["b"] == 100.0


def test_closed_cycle_is_a_structure_problem():
    cycle = doc([step(n) for n in "abc"], [flow("a", "b"), flow("b", "c"), flow("c", "a")])
    model = compile_model(cycle)
    assert model["entry_reactions"] == [] and len(model["structure_problems"]) == 2
    result = run_scenario(cycle, {"id": "wt", "expected_active": ["a"]})
    assert not result["passed"] and any("no entry reaction" in f for f in result["failures"])


def test_ordering_connections_carry_no_flux():
    model = compile_model(doc([step("a"), step("b")], [flow("a", "b", "PRECEDES")]))
    assert model["ordering_connections"] == [["a", "PRECEDES", "b"]]
    assert model["transitions"] == [] and not any(r["is_flow_stage"] for r in model["reactions"])
    assert (
        fba_metadata(
            {**doc([step("a"), step("b")], [flow("a", "b", "PRECEDES")]), "executable_models": fba_model()}
        )["fba_status"]
        == "no_flow"
    )


def test_removed_connection_makes_the_upstream_step_export():
    """A counterfactual scenario recompiles the network; the cut step becomes a terminal."""
    document = doc(
        [step(n) for n in ("a", "b", "c")],
        [flow("a", "b"), flow("b", "c")],
        executable_models=fba_model(
            {
                "id": "cut",
                "removed_connections": [{"source": "b", "target": "c"}],
                "expected_active": ["b"],
                "expected_inactive": ["c"],
            }
        ),
    )
    result = translate(document)["models"][0]["scenarios"][0]
    assert result["passed"], result["failures"]
    assert result["removed_connections"] == [["b", "c"]]
    assert result["model"]["effective_terminals"] == ["b", "c"]
    assert result["simulation"]["reaction_fluxes"] == {"a": 100.0, "b": 100.0, "c": 0.0}


def test_inhibitor_gates_its_target():
    document = doc(
        [step("a"), step("b"), step("repressor")],
        [flow("a", "b"), {"source": "repressor", "target": "b", "connection_type": "NEGATIVELY_REGULATES"}],
    )
    model = compile_model(document)
    # A pure inhibitor that nothing regulates starts off, so the route flows.
    assert simulate(model)["total_export_flux"] == 100.0
    assert simulate(model, {"repressor": True})["reaction_fluxes"]["b"] == 0.0


@pytest.mark.parametrize(
    "scenario,failure",
    [
        ({"id": "s", "expected_active": ["nope"]}, "expected_active names nope"),
        ({"id": "s", "settings": [{"element": "nope", "active": False}]}, "settings name elements"),
        ({"id": "s", "expected_outcome_order": ["a"]}, "requires at least 2"),
        ({"id": "s", "expected_attractor_kind": "CYCLIC"}, "not supported on CONSTRAINT_BASED"),
        ({"id": "s", "removed_connections": [{"source": "b", "target": "a"}]}, "is not declared"),
        (
            {"id": "s", "settings": [{"element": "a", "active": False}], "expected_active": ["b"]},
            "expected b to carry positive",
        ),
    ],
)
def test_scenario_failures_are_reported(scenario, failure):
    document = doc([step("a"), step("b")], [flow("a", "b")])
    result = run_scenario(document, scenario)
    assert not result["passed"] and any(failure in f for f in result["failures"]), result["failures"]


@pytest.mark.parametrize(
    "name", ["glycerol_metabolism", "alcoholic_fermentation", "pdh_bypass_acetyl_coa_synthesis"]
)
def test_curated_yeast_models_solve(name):
    found = fba_metadata(module(name))
    assert found["has_fba_model"] and found["fba_status"] == "solves"
    assert found["fba_scenarios_passing"] == found["fba_scenario_count"] >= 4


def test_gut2_knockout_reroutes_to_dihydroxyacetone():
    model = compile_model(module("glycerol_metabolism"))
    catabolic = {"g3p_nad_dehydrogenase_step": False}
    assert simulate(model, catabolic)["reaction_fluxes"]["g3p_quinone_dehydrogenase_step"] == 100.0
    ko = simulate(model, {**catabolic, "g3p_quinone_dehydrogenase_step": False})["reaction_fluxes"]
    assert ko["glycerol_kinase_step"] == 0.0 and ko["dihydroxyacetone_kinase_step"] == 100.0


def test_metadata_without_a_model():
    assert fba_metadata(doc([step("a"), step("b")], [flow("a", "b")])) == {
        "has_fba_model": False,
        "fba_status": "no_model",
        "fba_reaction_count": 0,
        "fba_gene_level_count": 0,
        "fba_scenario_count": 0,
        "fba_scenarios_passing": 0,
    }


def test_failing_scenario_sets_status():
    document = doc(
        [step("a"), step("b")],
        [flow("a", "b")],
        executable_models=fba_model({"id": "s", "expected_inactive": ["b"]}),
    )
    found = fba_metadata(document)
    assert (found["fba_status"], found["fba_scenario_count"], found["fba_scenarios_passing"]) == (
        "scenario_failures",
        1,
        0,
    )


@pytest.fixture(scope="module")
def flux_data(built_data, tmp_path_factory):
    data = tmp_path_factory.mktemp("flux") / "data"
    shutil.copytree(built_data, data)
    repository = data / "review_repo"
    for name in ("glycerol_metabolism", "alcoholic_fermentation"):
        shutil.copy(CASES / name / "module.yaml", repository / f"modules/{name}.yaml")
    build(data, repository=repository)
    return data


def test_facets_and_api(flux_data):
    catalog = Catalog(flux_data)
    query = Query.model_validate(
        {
            "collection": "modules",
            "sort": "flux_models",
            "facets": {"fba": {"field": "has_fba_model"}, "status": {"field": "fba_status"}},
            "histograms": {"scenarios": {"field": "fba_scenario_count"}},
        }
    )
    result = DuckBackend(catalog).query(query)
    assert {b["value"]: b["count"] for b in result["facets"]["fba"]["buckets"]}[True] == 2
    assert {b["value"]: b["count"] for b in result["facets"]["status"]["buckets"]}["solves"] == 2
    assert {h["id"] for h in result["hits"][:2]} == {
        "MODULE:glycerol_metabolism",
        "MODULE:alcoholic_fermentation",
    }
    with TestClient(create_app(flux_data, "duckdb")) as client:
        config = client.get("/api/collections").json()["collections"]["modules"]
        assert {"has_fba_model", "fba_status"} <= set(config["facets"])
        assert config["fields"]["has_fba_model"]["type"] == "boolean"
        assert "fba_scenario_count" in config["display_presets"]["dynamics"]["fields"]
        payload = client.get("/api/fba", params={"module": "MODULE:glycerol_metabolism"}).json()
        assert [s["passed"] for s in payload["models"][0]["scenarios"]] == [True] * 5
        assert payload["parameters"] == PARAMETERS
        assert all("_source" not in g for g in payload["model"]["gpr_elements"])
        # Curated participants are listed for each step and gene level, resolved to loaded genes where possible.
        assert payload["members"]["glycerol_kinase_step"][0]["id"].startswith(("UniProtKB:", "SGD:"))
        assert client.get("/api/fba", params={"module": "MODULE:test"}).json()["models"] == []
        assert client.get("/api/fba", params={"module": "MODULE:absent"}).status_code == 404


def test_chat_tool_explains_a_knockout(flux_data):
    tools = DuckTools(Catalog(flux_data).path)
    overview = tools.module_flux("glycerol_metabolism")
    assert overview["reference"] == "unperturbed module" and overview["mass_balanced"]
    assert "gut2_knockout_rerouting" in {s["id"] for s in overview["scenarios"]}
    assert "g3p_quinone_dehydrogenase_step" in {r["id"] for r in overview["elements"]["reactions"]}
    scenario = tools.module_flux("MODULE:glycerol_metabolism", "budding_yeast_g3p_dominant")
    assert scenario["scenario"]["passed"] and scenario["unmet_expectations"] == []
    ko = tools.module_flux(
        "MODULE:glycerol_metabolism", "budding_yeast_g3p_dominant", {"g3p_quinone_dehydrogenase_step": False}
    )
    assert ko["reference"] == "curated scenario"
    top = ko["reactions"][0]
    assert abs(top["flux"] - top["reference_flux"]) == 100.0
    flux = {r["reaction"]: r["flux"] for r in ko["reactions"]}
    assert flux["dihydroxyacetone_kinase_step"] == 100.0 and flux["glycerol_kinase_step"] == 0.0
    # The curated expectation that GUT2 carries flux no longer holds.
    assert any("g3p_quinone_dehydrogenase_step" in f for f in ko["unmet_expectations"])
    for args in [
        ("glycerol_metabolism", "nope"),
        ("glycerol_metabolism", None, {"nope": False}),
        ("glycerol_metabolism", None, {"glycerol_kinase_step": "x"}),
    ]:
        with pytest.raises(ValueError):
            tools.module_flux(*args)


def test_hosted_chat_offers_the_flux_tool(flux_data, tmp_path, monkeypatch):
    from amigo3.chat_access import BudgetLedger, ChatPolicy
    from amigo3.hosted_chat import TOOLS, HostedConfig, HostedRunner

    assert "module_flux" in {t["name"] for t in TOOLS}
    policy = tmp_path / "policy.json"
    policy.write_text(
        ChatPolicy(member_ids=[1], member_daily_cents=500, site_daily_cents=5000).model_dump_json()
    )
    ledger = tmp_path / "spend.sqlite"
    BudgetLedger(ledger)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    async def run():
        async def emit(_):
            pass

        runner = HostedRunner(HostedConfig(ledger=ledger), Catalog(flux_data), policy, 1, emit)
        result = await runner.run_tool(
            "module_flux", {"module": "glycerol_metabolism", "settings": {"glycerol_kinase_step": 0}}
        )
        assert result["module"] == "MODULE:glycerol_metabolism"
        assert json.dumps(result)
        with pytest.raises(ValueError):
            await runner.run_tool("module_flux", {"module": "glycerol_metabolism", "path": "/etc/passwd"})
        await runner.close()

    asyncio.run(run())

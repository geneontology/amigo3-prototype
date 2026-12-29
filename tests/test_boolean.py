"""Module -> Boolean network translation, the browser dynamics engine, and the API."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.boolean import translate

FIXTURES = Path(__file__).parent / "fixtures" / "boolean"
ENGINE = Path(__file__).parents[1] / "src" / "amigo3" / "web" / "boolean-engine.js"


def relay(*connections, parts=("a", "b", "c", "phos")):
    return {
        "module": {
            "id": "m",
            "parts": [{"node": {"id": p, "label": p.upper()}} for p in parts],
            "connections": [{"source": s, "target": t, "connection_type": c} for s, t, c in connections],
        }
    }


def load(name):
    return yaml.safe_load((FIXTURES / f"{name}.yaml").read_text())


@pytest.mark.parametrize("name", ["erk_cascade", "jak_stat_signaling"])
def test_matches_ai_gene_review_translation(name):
    """Modules (aigr 924358b17) translate to what `ai-gene-review module-to-bnet` writes for them.

    JAK-STAT exercises activation_logic and omitted_regulators.
    """
    assert translate(load(name))["bnet"] == (FIXTURES / f"{name}.bnet").read_text().rstrip("\n") + "\n"


def logic_module(**target):
    return {
        "module": {
            "id": "m",
            "parts": [
                {"node": {"id": "a"}},
                {"node": {"id": "b"}},
                {"node": {"id": "mod"}},
                {"node": {"id": "c", **target}},
            ],
            "connections": [
                {"source": "a", "target": "c", "connection_type": "CAUSES"},
                {"source": "b", "target": "c", "connection_type": "CAUSES"},
                {"source": "mod", "target": "c", "connection_type": "POSITIVELY_REGULATES"},
            ],
        }
    }


def test_activation_logic_and_omitted_regulators():
    network = translate(
        logic_module(
            activation_logic={"all_of": [{"element": "a"}, {"element": "b"}]}, omitted_regulators=["mod"]
        )
    )
    c = next(v for v in network["variables"] if v["id"] == "c")
    assert c["rule"] == "a & b" and c["declared_logic"] and c["omitted_regulators"] == ["mod"]
    assert {(e["source"], e["omitted"]) for e in network["edges"]} == {
        ("a", False),
        ("b", False),
        ("mod", True),
    }
    assert network["logic_problems"] == []


def test_inconsistent_activation_logic_keeps_default_rule_and_reports():
    network = translate(logic_module(activation_logic={"element": "a"}))
    c = next(v for v in network["variables"] if v["id"] == "c")
    assert c["rule"] == "(a | b | mod)" and not c["declared_logic"]
    assert any("regulator b is not used" in p for p in network["logic_problems"])


def test_scenarios_carry_settings_removed_edges_and_rules():
    scenarios = {s["id"]: s for s in translate(load("erk_cascade"))["scenarios"]}
    assert len(scenarios) == 6 and all(not s["problems"] for s in scenarios.values())
    cut = scenarios["feedback_cut"]
    assert cut["settings"]["adaptor_recruitment"] == 1 and cut["settings"]["mapk_negative_regulation"] == 0
    assert ["erk_mapk", "raf_map3k"] in [list(e) for e in cut["removed_edges"]]
    assert (
        cut["rules"]["raf_map3k"] == "ras_active & !sprouty_spred_feedback"
        and cut["rules"]["mapk_negative_regulation"] is None
    )
    assert scenarios["sustained_stimulus"]["rules"] is None


def test_default_rules_signs_and_inputs():
    network = translate(
        relay(("a", "b", "CAUSES"), ("b", "c", "POSITIVELY_REGULATES"), ("phos", "c", "NEGATIVELY_REGULATES"))
    )
    variables = {v["id"]: v for v in network["variables"]}
    assert [v["id"] for v in network["variables"]] == ["a", "b", "c", "phos"]
    assert variables["c"]["rule"] == "b & !phos"
    assert variables["a"]["input"] and variables["phos"]["input"] and not variables["b"]["input"]
    assert {(e["source"], e["target"], e["sign"]) for e in network["edges"]} == {
        ("a", "b", "+"),
        ("b", "c", "+"),
        ("phos", "c", "-"),
    }


def test_self_regulation_is_reported_and_has_no_effect():
    network = translate(
        relay(("a", "b", "CAUSES"), ("b", "b", "NEGATIVELY_REGULATES"), ("a", "a", "PART_OF"))
    )
    assert {v["id"]: v["rule"] for v in network["variables"]} == {"a": None, "b": "a"}
    assert network["self_regulation"] == ["b → b (NEGATIVELY_REGULATES)"]
    assert translate(relay(("a", "b", "CAUSES")))["self_regulation"] == []


def test_structural_edges_are_ignored_and_unconnected_modules_are_empty():
    assert translate(relay(("a", "b", "PART_OF")))["variables"] == []


def test_container_flattens_to_entry_and_exit_tiers_and_collects_members():
    gap = {"selector_type": "FAMILY", "gene_product": {"term": {"id": "UniProtKB:P1", "label": "GAP one"}}}
    document = {
        "module": {
            "id": "m",
            "parts": [
                {"node": {"id": "in"}},
                {
                    "node": {
                        "id": "box",
                        "parts": [
                            {"node": {"id": "x"}},
                            {"node": {"id": "y"}},
                            {"node": {"id": "gap", "annotons": [{"id": "g1", "participant": gap}]}},
                        ],
                        "connections": [
                            {"source": "x", "target": "y", "connection_type": "CAUSES"},
                            {"source": "gap", "target": "x", "connection_type": "NEGATIVELY_REGULATES"},
                        ],
                    }
                },
                {"node": {"id": "out"}},
            ],
            "connections": [
                {"source": "in", "target": "box", "connection_type": "CAUSES"},
                {"source": "box", "target": "out", "connection_type": "CAUSES"},
            ],
        }
    }
    network = translate(document)
    rules = {v["id"]: v["rule"] for v in network["variables"]}
    # The GAP tier is neither an entry nor an exit of its bundle.
    assert rules == {"in": None, "x": "in & !gap", "y": "x", "gap": None, "out": "y"}
    assert next(v for v in network["variables"] if v["id"] == "gap")["members"] == ["UniProtKB:P1"]


ENGINE_CHECK = """
const E = require(process.argv[2]);
const fs = require('fs');
const variables = fs.readFileSync(process.argv[3], 'utf8').trim().split('\\n').slice(1).map(line => {
  const [id, rule] = line.split(/,\\s*/); return {id, rule: rule === id ? null : rule};
});
const ids = variables.map(v => v.id), net = {variables};
const run = fixed => { const r = E.attractors(net, fixed); return {r, s: Object.fromEntries(E.summarize(r, ids).map(x => [x.id, x.behaviour]))}; };
const wt = run({adaptor_recruitment: 1, rasgap_step: 0});
const raf = run({adaptor_recruitment: 1, rasgap_step: 0, raf_map3k: 0});
const rest = run({adaptor_recruitment: 0, rasgap_step: 0});
const m = E.model(net, {adaptor_recruitment: 1, rasgap_step: 0});
let s = E.initial(m); const sync = E.step(m, s, 'sync');
console.log(JSON.stringify({
  wt: wt.r.attractors.map(a => [a.states, a.reachable]), wtErk: wt.s.erk_mapk,
  raf: raf.r.attractors.map(a => a.states), rafErk: raf.s.erk_mapk, rafRas: raf.s.ras_active,
  effect: E.effect(E.summarize(wt.r, ids)[ids.indexOf('erk_mapk')], E.summarize(raf.r, ids)[ids.indexOf('erk_mapk')]),
  rest: rest.s.erk_mapk, syncChanged: sync.changed.map(k => ids[k]),
  parse: [E.compile('!(a | b) & 1', {a: 0, b: 1})([0, 0]), E.compile('a & !b', {a: 0, b: 1})([1, 1])],
}));
"""


SCENARIO_CHECK = """
const E = require(process.argv[2]);
const net = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
const ids = net.variables.map(v => v.id), out = {};
for (const sc of net.scenarios) {
  const checks = E.check(E.attractors(E.withRules(net, sc.rules), sc.settings), ids, sc);
  out[sc.id] = checks.filter(c => !c.ok).map(c => c.text).concat(checks.length ? [] : ['no checks']);
}
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("name", ["erk_cascade", "jak_stat_signaling"])
def test_engine_confirms_every_curated_scenario(tmp_path, name):
    """The browser engine agrees with ai-gene-review's validator: every curated scenario holds."""
    script, payload = tmp_path / "check.js", tmp_path / "net.json"
    script.write_text(SCENARIO_CHECK)
    payload.write_text(json.dumps(translate(load(name))))
    out = subprocess.run(
        ["node", str(script), str(ENGINE), str(payload)], check=True, capture_output=True, text=True
    ).stdout
    failures = json.loads(out)
    assert len(failures) == 6 and all(v == [] for v in failures.values()), failures


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_engine_reproduces_the_published_erk_dynamics(tmp_path):
    """ERK with its feedbacks closed: one 94-state cyclic attractor (BOOLEAN_MODELS RESULTS §3a).

    Uses the network RESULTS.md was generated from, which predates the Sprouty/Spred node.
    """
    script = tmp_path / "check.js"
    script.write_text(ENGINE_CHECK)
    out = subprocess.run(
        ["node", str(script), str(ENGINE), str(FIXTURES / "erk_cascade-results-2026-09.bnet")],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    result = json.loads(out)
    assert result["wt"] == [[94, True]] and result["wtErk"] == "cycles"
    assert result["raf"] == [1] and result["rafErk"] == "off" and result["rafRas"] == "on"
    assert result["effect"] == "down" and result["rest"] == "off"
    assert result["syncChanged"] == ["ras_gef_step"]
    assert result["parse"] == [1, 0]


EDGE_CHECK = """
const E = require(process.argv[2]);
const index = {'14_3_3_binding': 0, a: 1};
const chain = Array.from({length: 30}, (_, i) => ({id: 'v' + i, rule: i < 10 ? null : 'v' + (i - 1)}));
const sampled = E.attractors({variables: chain}, Object.fromEntries(chain.slice(0, 10).map(v => [v.id, 1])));
console.log(JSON.stringify({
  digit: [[1, 1], [1, 0], [0, 1]].map(s => E.compile('14_3_3_binding & !a', index)(s)),
  constants: [E.compile('a & 1', index)([0, 1]), E.compile('a | 0', index)([0, 0]), E.compile('!0 & 1', index)([0, 0])],
  model: E.attractors({variables: [{id: '2x', rule: null}, {id: 'y', rule: '2x'}]}, {'2x': 1}).attractors.map(a => a.activity),
  sampled: [sampled.method, sampled.free],
}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_engine_identifiers_constants_and_sampled_free_count(tmp_path):
    """Ids may start with a digit, 0 and 1 stay constants, and a sampled run counts only unclamped steps."""
    script = tmp_path / "check.js"
    script.write_text(EDGE_CHECK)
    out = subprocess.run(
        ["node", str(script), str(ENGINE)], check=True, capture_output=True, text=True
    ).stdout
    result = json.loads(out)
    assert result["digit"] == [0, 1, 0]
    assert result["constants"] == [1, 0, 1]
    assert result["model"] == [[1, 1]]
    # 30 steps with 10 inputs held: 20 are free, which is what the tab reports against the exact limit.
    assert result["sampled"] == ["sampled", 20]


SAMPLED_CHECK = """
const E = require(process.argv[2]);
const chain = source => Array.from({length: 20}, (_, i) => ({id: 'c' + i, rule: i ? 'c' + (i - 1) : source}));
const toggle = x => [{id: 'A' + x, rule: '!B' + x}, {id: 'B' + x, rule: '!A' + x}];
const oscillator = x => [{id: 'p' + x, rule: '!q' + x}, {id: 'q' + x, rule: 'p' + x}];
const run = variables => {
  const result = E.attractors({variables}, {});
  return {method: result.method, free: result.free, states: result.attractors.map(a => a.states),
    reachable: result.attractors.every(a => a.reachable),
    steps: Object.fromEntries(E.summarize(result, variables.map(v => v.id)).map(s => [s.id, s]))};
};
const gate = {id: 'gate', rule: 'p0 & p1 & p2 & p3'};
console.log(JSON.stringify({
  toggle: run([...toggle(''), ...chain('A')]),
  oscillator: run([...oscillator(''), ...chain('p')]),
  fixed: run([{id: 'x', rule: '!y'}, {id: 'y', rule: '0'}, ...chain('x')]),
  both: run([...toggle(''), ...oscillator(''), ...chain('A')]),
  rare: run([...[0, 1, 2, 3].flatMap(oscillator), gate, ...chain('0')]),
  noisy: run([...[0, 1, 2, 3].flatMap(oscillator), gate, ...[0, 1, 2, 3].flatMap(toggle), ...chain('0')]),
}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_sampled_runs_tell_a_switch_from_a_cycle(tmp_path):
    """Above the exact limit, runs that settle differently are separate attractors, not one that cycles."""
    script = tmp_path / "check.js"
    script.write_text(SAMPLED_CHECK)
    out = subprocess.run(
        ["node", str(script), str(ENGINE)], check=True, capture_output=True, text=True
    ).stdout
    result = json.loads(out)
    assert all(r["method"] == "sampled" and r["free"] > 18 and r["reachable"] for r in result.values())

    def behaviour(name, *steps):
        return [result[name]["steps"][s]["behaviour"] for s in steps]

    # A toggle settles in one of two steady states, and so does what it drives.
    assert result["toggle"]["states"] == [1, 1]
    assert behaviour("toggle", "A", "B", "c19") == ["depends"] * 3
    assert result["toggle"]["steps"]["A"]["mean"] == 0.5
    # An oscillator is one attractor, although every run's tail has a slightly different average.
    assert result["oscillator"]["states"] == [None]
    assert behaviour("oscillator", "p", "q", "c0") == ["cycles"] * 3
    assert result["fixed"]["states"] == [1]
    assert behaviour("fixed", "x", "y", "c19") == ["on", "off", "on"]
    assert result["both"]["states"] == [None, None]
    assert behaviour("both", "A", "B", "c19", "p", "q") == ["depends"] * 3 + ["cycles"] * 2
    # A step that is on for about 5% of the time neither splits its attractor nor, next to four
    # toggles (16 attractors), seems to depend on them because its averages straddle the cut-off.
    assert result["rare"]["states"] == [None]
    assert result["noisy"]["states"] == [None] * 16
    assert behaviour("noisy", "gate") == behaviour("rare", "gate")
    assert behaviour("noisy", "A0", "p0") == ["depends", "cycles"]


def test_api_returns_network_with_resolved_members(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        response = client.get("/api/boolean", params={"module": "MODULE:test"})
        assert response.status_code == 200
        body = response.json()
        assert body["module"] == "MODULE:test" and body["variables"] == [] and body["edges"] == []
        assert client.get("/api/boolean", params={"module": "MODULE:missing"}).status_code == 404


def test_one_faulty_declaration_does_not_disable_the_others():
    """Only the faulty element falls back to the default rule; its omitted regulators are no longer drawn as omitted."""
    document = logic_module(activation_logic={"element": "a"}, omitted_regulators=["mod"])
    document["module"]["parts"].append(
        {"node": {"id": "d", "activation_logic": {"all_of": [{"element": "a"}, {"element": "b"}]}}}
    )
    document["module"]["connections"] += [
        {"source": "a", "target": "d", "connection_type": "CAUSES"},
        {"source": "b", "target": "d", "connection_type": "CAUSES"},
    ]
    network = translate(document)
    rules = {v["id"]: v["rule"] for v in network["variables"]}
    assert rules["d"] == "a & b" and rules["c"] == "(a | b | mod)"
    assert not next(v for v in network["variables"] if v["id"] == "c")["declared_logic"]
    assert not any(e["omitted"] for e in network["edges"])
    assert network["logic_problems"] == ["c: regulator b is not used by its activation_logic"]

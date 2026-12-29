"""Run the shared Boolean-model conformance fixtures against this port and the JS engine.

The fixtures are vendored from ai-gene-review (see tests/fixtures/boolean/conformance/
SOURCE.md). The translator port must give the same variables, rules, signed edges and
per-scenario rules; the browser engine must give the same asynchronous attractors,
with inputs free and under every curated scenario.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from amigo3.boolean import compile_network, translate

ROOT = Path(__file__).parent / "fixtures" / "boolean" / "conformance" / "cases"
ENGINE = Path(__file__).parents[1] / "src" / "amigo3" / "web" / "boolean-engine.js"
CASES = sorted(p.name for p in ROOT.iterdir() if (p / "expected.json").exists())


def load(name):
    document = yaml.safe_load((ROOT / name / "module.yaml").read_text())
    return document, json.loads((ROOT / name / "expected.json").read_text())


def test_fixtures_are_present():
    assert len(CASES) >= 12


@pytest.mark.parametrize("name", CASES)
def test_translation_conforms(name):
    document, expected = load(name)
    network = translate(document)
    assert network["logic_problems"] == []
    assert [v["id"] for v in network["variables"]] == expected["variables"]
    assert [v["id"] for v in network["variables"] if v["input"]] == expected["inputs"]
    assert {v["id"]: v["rule"] for v in network["variables"]} == expected["rules"]
    assert (
        sorted([e["source"], e["target"], e["sign"], e["omitted"]] for e in network["edges"])
        == expected["edges"]
    )
    ours = {s["id"]: s for s in network["scenarios"]}
    assert set(ours) == {s["id"] for s in expected["scenarios"]}
    for scenario in expected["scenarios"]:
        mine = ours[scenario["id"]]
        added = [v for v in scenario["variables"] if v not in expected["variables"]]
        if added:
            # The tab cannot draw a scenario that creates steps; it says so.
            assert len(mine["problems"]) == 1 and "cannot draw" in mine["problems"][0], scenario["id"]
        else:
            assert mine["problems"] == [], scenario["id"]
        assert mine["settings"] == {k: int(v) for k, v in scenario["settings"].items()}, scenario["id"]
        assert mine["variables"] == scenario["variables"], scenario["id"]
        rules = mine["rules"] or {v["id"]: v["rule"] for v in network["variables"]}
        assert rules == scenario["rules"], scenario["id"]
        variant = compile_network(document["module"], frozenset(map(tuple, scenario["removed_connections"])))
        edges = sorted([e["source"], e["target"], e["sign"], e["omitted"]] for e in variant["edges"])
        assert edges == scenario["edges"], scenario["id"]


ENGINE_CHECK = """
const E = require(process.argv[2]);
const cases = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
const out = {};
const summarise = (network, fixed) => {
  const ids = network.variables.map(v => v.id);
  const result = E.attractors(network, fixed);
  if (result.method !== 'exact') throw new Error('not exact');
  return result.attractors.map(a => ({
    size: a.states,
    always_on: ids.filter((_, k) => a.activity[k] === 1).sort(),
    always_off: ids.filter((_, k) => a.activity[k] === 0).sort(),
    oscillating: ids.filter((_, k) => a.activity[k] > 0 && a.activity[k] < 1).sort(),
  }));
};
for (const [name, c] of Object.entries(cases)) {
  const ex = c.expected;
  const network = {variables: ex.variables.map(id => ({id, rule: ex.rules[id]}))};
  out[name] = {free: summarise(network, {}), scenarios: {}, tab: {}};
  for (const s of ex.scenarios) {
    // The engine on the scenario's own network.
    const own = {variables: s.variables.map(id => ({id, rule: s.rules[id]}))};
    out[name].scenarios[s.id] = summarise(own, s.settings);
    // The Dynamics tab's way: the base network with the scenario's rules, and any step the
    // scenario disconnects held off, then left out of the comparison.
    if (s.variables.every(id => ex.variables.includes(id))) {
      const orphans = ex.variables.filter(id => !s.variables.includes(id));
      const fixed = {...s.settings, ...Object.fromEntries(orphans.map(id => [id, false]))};
      const drop = list => list.filter(id => !orphans.includes(id));
      out[name].tab[s.id] = summarise(E.withRules(network, s.rules), fixed)
        .map(a => ({...a, always_on: drop(a.always_on), always_off: drop(a.always_off), oscillating: drop(a.oscillating)}));
    }
  }
}
console.log(JSON.stringify(out));
"""


def canonical(attractors):
    return sorted(
        (
            {
                k: sorted(a[k]) if isinstance(a[k], list) else a[k]
                for k in ("size", "always_on", "always_off", "oscillating")
            }
            for a in attractors
        ),
        key=lambda a: (a["size"], a["always_on"], a["always_off"]),
    )


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_engine_attractors_conform(tmp_path):
    """The browser engine, run on the fixture rules, reproduces every expected attractor."""
    cases = {name: {"expected": load(name)[1]} for name in CASES}
    script, payload = tmp_path / "check.js", tmp_path / "cases.json"
    script.write_text(ENGINE_CHECK)
    payload.write_text(json.dumps(cases))
    out = subprocess.run(
        ["node", str(script), str(ENGINE), str(payload)], check=True, capture_output=True, text=True
    ).stdout
    results = json.loads(out)
    for name in CASES:
        expected = cases[name]["expected"]
        assert canonical(results[name]["free"]) == canonical(expected["free_attractors"]), name
        for scenario in expected["scenarios"]:
            got = results[name]["scenarios"][scenario["id"]]
            assert canonical(got) == canonical(scenario["attractors"]), (name, scenario["id"])
            if scenario["id"] in results[name]["tab"]:
                tab = results[name]["tab"][scenario["id"]]
                assert canonical(tab) == canonical(scenario["attractors"]), (name, scenario["id"], "tab")

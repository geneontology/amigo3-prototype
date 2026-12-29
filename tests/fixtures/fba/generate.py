"""Regenerate the FBA conformance fixtures from an ai-gene-review checkout.

Run with ai-gene-review's own environment, from its checkout::

    cd ~/repos/ai-gene-review
    uv run python /path/to/amigo3/tests/fixtures/fba/generate.py /path/to/amigo3/tests/fixtures/fba

It copies each case's module YAML and records what ``ai_gene_review.module_fba``
compiles and solves: the browser model JSON, every curated scenario's result, and
the flux distribution under a knockout, a half and a doubled level of every
reaction and GPR element. ``tests/test_fba_conformance.py`` checks amigo3's port
and browser engine against these.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml
from ai_gene_review.module_fba import (
    _fba_settings,
    _run_fba_scenario_with_sim,
    fba_model_json,
    fba_models,
    module_to_fba,
    simulate_fba,
)

MODULES = ["glycerol_metabolism", "alcoholic_fermentation", "pdh_bypass_acetyl_coa_synthesis"]
# Written by hand in cases/<name>/module.yaml, for rules that no other case has.
SYNTHETIC = ["optional_parts"]
# Boolean conformance modules exercise regulators, gates and activation_logic.
BOOLEAN_CASES = Path(__file__).parent.parent / "boolean" / "conformance" / "cases"


def sim_json(sim):
    return {
        "element_active": sim.element_active,
        "gpr_capacities": sim.gpr_capacities,
        "reaction_bounds": sim.reaction_bounds,
        "reaction_fluxes": sim.reaction_fluxes,
        "transition_fluxes": [t["flux"] for t in sim.transition_fluxes],
        "mass_balance_residuals": sim.mass_balance_residuals,
        "total_uptake_flux": sim.total_uptake_flux,
        "total_export_flux": sim.total_export_flux,
        "converged": sim.converged,
    }


def expected(doc):
    fba = module_to_fba(doc)
    out = {
        "model": fba_model_json(fba),
        "ordering_connections": [list(c) for c in fba.ordering_connections],
        "skipped_connections": [list(c) for c in fba.skipped_connections],
        "structure_problems": fba.structure_problems,
        "invalid_activation_logic": fba.invalid_activation_logic,
        "baseline": sim_json(simulate_fba(fba)),
        "perturbations": [],
        "scenarios": [],
    }
    for element in fba.controllable_ids:
        for level in (False, 0.5, 2.0):
            settings = {element: level}
            out["perturbations"].append({"settings": settings, **sim_json(simulate_fba(fba, settings))})
    out["perturbations"].sort(key=lambda p: json.dumps(p["settings"]))
    for model in fba_models(doc):
        for scenario in model.get("scenarios") or []:
            result, sim, scenario_fba = _run_fba_scenario_with_sim(doc, str(model["id"]), scenario)
            out["scenarios"].append(
                {
                    "model": model["id"],
                    "id": scenario["id"],
                    "passed": result.passed,
                    "failures": result.failures,
                    "settings": _fba_settings(scenario),
                    "removed_connections": [list(p) for p in scenario_fba.removed_connections],
                    "scenario_model": fba_model_json(scenario_fba)
                    if scenario_fba.removed_connections
                    else None,
                    **sim_json(sim),
                }
            )
    return out


def main():
    target = Path(sys.argv[1]) / "conformance" / "cases"
    sources = {name: Path("modules") / f"{name}.yaml" for name in MODULES}
    sources |= {
        p.name: p / "module.yaml" for p in sorted(BOOLEAN_CASES.iterdir()) if (p / "module.yaml").exists()
    }
    sources |= {name: target / name / "module.yaml" for name in SYNTHETIC}
    for name, source in sources.items():
        case = target / name
        case.mkdir(parents=True, exist_ok=True)
        if source.resolve() != (case / "module.yaml").resolve():
            shutil.copy(source, case / "module.yaml")
        doc = yaml.safe_load((case / "module.yaml").read_text())
        (case / "expected.json").write_text(json.dumps(expected(doc), indent=1, sort_keys=True) + "\n")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    print(f"Wrote {len(sources)} cases from ai-gene-review {commit}")


if __name__ == "__main__":
    main()

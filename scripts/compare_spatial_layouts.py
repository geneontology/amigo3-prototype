"""Compare the lane baseline and Z3 on the four frozen GO-CAM examples.

Run `uv run python scripts/compare_spatial_layouts.py --output data/spatial-comparison.json`.
Node runs the same vendored Dagre ordering and routing as the viewer. Both layouts
are checked with the browser's independent spatial validator.
"""

import argparse
import json
import subprocess
from pathlib import Path

from amigo3.spatial import SpatialLayoutRequest, solve_layout

ROOT = Path(__file__).resolve().parents[1]


def scene(model, catalog, positions=None):
    result = subprocess.run(
        ["node", str(ROOT / "tests/js/spatial.cjs"), str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps(
            {"model": model, "catalog": catalog, "positions": positions, "orderFromDagre": True}
        ),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)["scene"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/spatial-comparison.json"))
    args = parser.parse_args()
    catalog = json.loads((ROOT / "src/amigo3/web/assets/spatial-templates.json").read_text())
    rows = []
    for path in sorted((ROOT / "tests/fixtures/spatial").glob("*.json")):
        model = json.loads(path.read_text())
        baseline = scene(model, catalog)
        result = solve_layout(SpatialLayoutRequest.model_validate(baseline["request"]))
        if result["status"] != "optimal":
            raise RuntimeError(f"{model['id']}: {result}")
        solved = scene(model, catalog, result["positions"])
        if baseline["violations"] or solved["violations"]:
            raise RuntimeError(f"Invalid spatial layout: {model['id']}")
        rows.append(
            {
                "model": model["id"],
                "title": model["title"],
                "activities": len(model["activities"]),
                "unplaced": baseline["unplaced"],
                "constraints_valid": True,
                "solver_version": result["solver_version"],
                "template_sha256": result["template_sha256"],
                "elapsed_ms": result["elapsed_ms"],
                "baseline_objectives": result["baseline_objectives"],
                "solver_objectives": result["objectives"],
            }
        )
        print(model["id"], result["status"], f"{result['elapsed_ms']} ms")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {
                "note": "Objectives are lexicographic; elapsed times depend on the machine. Connection length is center-to-center Manhattan distance, not final routed edge length.",
                "models": rows,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()

"""Freeze additional examples and render them without extending the runtime catalog.

uv run python scripts/spatial_sample_gallery.py --freeze-from /path/integration.duckdb
AMIGO3_BROWSER_CHANNEL=chrome uv run python scripts/spatial_sample_gallery.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/spatial-samples"
# Purposeful contrasting examples, not a random or representative corpus sample.
SAMPLES = {
    "62b4ffe300000241": "Extracellular inhibition and branching, with all locations supported",
    "600ced8500002343": "Multiple receptors and chromatin ancestry without nuclear containment",
    "6086f4f200000223": "Coreceptor activity, inhibition, missing locations and a nuclear endpoint",
}
SCENE_TEMPLATE = ROOT / "src/amigo3/web/assets/spatial-scene-template.json"


def configuration():
    return json.loads(SCENE_TEMPLATE.read_text())


def freeze(database):
    import duckdb
    import yaml

    manifest = {
        "build_id": database.parent.name,
        "selection": "purposeful contrast",
        "models": [],
        "role_roots": {r["role"]: r["function_root"] for r in configuration()["role_rules"]},
        "term_roots": {},
    }
    with duckdb.connect(str(database), read_only=True) as db:
        for identifier, reason in SAMPLES.items():
            path, checksum, raw = db.execute(
                "SELECT path,sha256,raw_text FROM knowledge_sources WHERE collection='gocams' AND role='model' AND record_id=?",
                ["gomodel:" + identifier],
            ).fetchone()
            model = yaml.safe_load(raw)
            (FIXTURES / (identifier + ".json")).write_text(
                json.dumps(model, indent=2, ensure_ascii=False) + "\n"
            )
            manifest["models"].append(
                {
                    "id": model["id"],
                    "reason": reason,
                    "source": {"role": "model", "path": path, "sha256": checksum},
                }
            )
            for activity in model["activities"]:
                term = activity["molecular_function"]["term"]
                row = db.execute("SELECT is_a_closure FROM terms WHERE id=?", [term]).fetchone()
                ancestors = {term, *(row[0] or [])} if row else {term}
                manifest["term_roots"][term] = sorted(ancestors & set(manifest["role_roots"].values()))
    from amigo3.spatial_ontology import location_graph

    locations = {
        a.get("occurs_in", {}).get("term")
        for identifier in SAMPLES
        for a in json.loads((FIXTURES / (identifier + ".json")).read_text())["activities"]
    }
    # Include actual nuclear descendants for positive and reverse-traversal regression cases.
    manifest["ontology_test_locations"] = ["GO:0000228", "GO:0005654"]
    manifest["ontology"] = location_graph(
        database, sorted(locations - {None} | set(manifest["ontology_test_locations"])), database.parent.name
    )
    (FIXTURES / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def load_samples():
    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    models = [
        json.loads((FIXTURES / (m["id"].split(":")[1] + ".json")).read_text()) for m in manifest["models"]
    ]
    return manifest, models


def sample_catalog(manifest, models):
    """A deliberately narrow experiment using frozen is_a facts and exact CCs.

    A connected ligand/receptor pair is still required by the scene compiler.
    No gene names, example IDs, extra sidedness or maturation interpretations
    participate in role assignment. These generated bindings stay in the harness.
    """
    catalog = {
        "version": 2,
        "scope": "sample_preview",
        "notice": "Sample preview: roles use frozen GO ancestry and recorded locations. No additional biological interpretation or module grouping is supplied.",
        "models": [],
        "ontology": manifest.get("ontology"),
    }
    definition = configuration()
    sources = {m["id"]: m["source"] for m in manifest["models"]}
    for model in models:
        bindings = []
        for activity in model["activities"]:
            function = activity["molecular_function"]["term"]
            location = activity.get("occurs_in", {}).get("term")
            roots = manifest["term_roots"][function]
            role = next(
                (
                    r["role"]
                    for r in definition["role_rules"]
                    if location == r["location_root"] and r["function_root"] in roots
                ),
                definition["default_role"],
            )
            bindings.append(
                {"activity": activity["id"], "function": function, "location": location, "role": role}
            )
        catalog["models"].append(
            {
                "model": model["id"],
                "label": model["title"].strip(),
                "template": definition["id"],
                "source": sources[model["id"]],
                "bindings": bindings,
            }
        )
    return catalog


def compile_sample(model, catalog):
    result = subprocess.run(
        ["node", str(ROOT / "tests/js/spatial.cjs"), str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps({"model": model, "catalog": catalog, "orderFromDagre": True}),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)["scene"]


def render(output):
    sys.path.insert(0, str(ROOT))
    from playwright.sync_api import sync_playwright

    from amigo3.api import create_app
    from scripts.check_chat_browser import fixture_data
    from tests.browser.conftest import serve

    manifest, models = load_samples()
    catalog = sample_catalog(manifest, models)
    output.mkdir(parents=True, exist_ok=True)
    summaries = []
    with tempfile.TemporaryDirectory(prefix="amigo-spatial-gallery-") as temp:
        app = create_app(fixture_data(Path(temp)), "duckdb")
        with serve(app) as base, sync_playwright() as p:
            browser = p.chromium.launch(channel=os.getenv("AMIGO3_BROWSER_CHANNEL", "chrome"), headless=True)
            for model in models:
                page = browser.new_page(viewport={"width": 1440, "height": 1200}, device_scale_factor=1)
                errors = []
                page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                data = page.request.get(base + "/api/resources/gocams/gomodel:test").json()
                data["record"].update(
                    id=model["id"], label=model["title"].strip(), activity_count=len(model["activities"])
                )
                data["documents"] = {"model": model}
                data["labels"] = {o["id"]: o.get("label", o["id"]) for o in model["objects"]}
                data["sources"] = [next(m["source"] for m in manifest["models"] if m["id"] == model["id"])]
                data["related"], data["processes"], data["gene_links"] = {}, [], {}
                page.route(
                    "**/api/resources/gocams/*", lambda route, _request, data=data: route.fulfill(json=data)
                )
                page.route("**/assets/spatial-templates.json", lambda route: route.fulfill(json=catalog))
                page.goto(base + f"/gocams/{model['id']}?scene=example&layout=spatial&solver=z3#graph")
                canvas = page.locator('#pathway-canvas[data-solver="z3"][data-solver-status="ready"]')
                canvas.wait_for(timeout=20000)
                scene = page.evaluate("document.getElementById('pathway-canvas')._scene")
                assert (
                    page.evaluate(
                        "AmigoSpatial.validate(document.getElementById('pathway-canvas')._scene, document.getElementById('pathway-canvas')._scene.layout)"
                    )
                    == []
                )
                assert len(scene["glyphs"]) == len(model["activities"])
                assert len(scene["edges"]) == sum(
                    len(a.get("causal_associations", [])) for a in model["activities"]
                )
                assert not errors, errors
                if any(d["code"] == "no_supported_compartment" for d in scene["diagnostics"]):
                    assert "no_supported_compartment" in page.locator(".spatial-diagnostics").text_content()
                # Give tall examples enough canvas for legible cards; positions are unchanged.
                height = max(
                    570, int(max(r["y"] + r["height"] / 2 for r in scene["layout"]["regions"]) * 0.9 + 72)
                )
                canvas.evaluate("(el,height)=>{el.style.height=height+'px';el._cy.resize();}", height)
                page.locator("#graph-fit").click()
                page.wait_for_timeout(300)  # Let Cytoscape refresh card textures after the canvas resize.
                identifier = model["id"].split(":")[1]
                page.locator("#pathway-viewer").screenshot(path=str(output / (identifier + ".png")))
                locations = [a.get("occurs_in", {}).get("term") for a in model["activities"]]
                summaries.append(
                    {
                        "model": model["id"],
                        "title": model["title"].strip(),
                        "activities": len(scene["glyphs"]),
                        "edges": len(scene["edges"]),
                        "missing_location": locations.count(None),
                        "unsupported_location": sum(
                            g["region"] == scene["definition"]["unresolved_region"]
                            and bool(g["source"]["location"])
                            for g in scene["glyphs"]
                        ),
                        "unplaced": scene["unplaced"],
                        "diagnostics": scene["diagnostics"],
                        "ontology_placements": [
                            {
                                "activity": g["id"],
                                "region": g["region"],
                                "path": g["locationResolution"]["path"],
                            }
                            for g in scene["glyphs"]
                            if g.get("locationResolution", {}).get("path")
                        ],
                        "solver_status": scene["solver"]["status"],
                        "violations": [],
                        "screenshot": identifier + ".png",
                    }
                )
                print(json.dumps(summaries[-1]))
                if any(g["locationResolution"].get("path") for g in scene["glyphs"]):
                    glyph = next(g for g in scene["glyphs"] if g["locationResolution"].get("path"))
                    page.locator("#graph-activity").select_option(glyph["id"])
                    assert page.locator(".spatial-ontology-path").is_visible()
                    assert "part_of" in page.locator(".spatial-ontology-path").inner_text()
                page.close()
            browser.close()
    (output / "results.json").write_text(json.dumps(summaries, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--freeze-from", type=Path, help="Refresh the frozen sources/GO role ancestry from an existing build"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "docs/images/spatial-samples")
    args = parser.parse_args()
    if args.freeze_from:
        freeze(args.freeze_from)
    else:
        render(args.output)


if __name__ == "__main__":
    main()

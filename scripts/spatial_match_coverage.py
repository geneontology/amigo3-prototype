"""Run the production matcher over a frozen corpus, without layout or ID bindings.

uv run python scripts/spatial_match_coverage.py --database data/builds/BUILD/integration.duckdb --output coverage.json
"""

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import duckdb
import yaml

from amigo3.spatial_ontology import location_graph

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with duckdb.connect(str(args.database), read_only=True) as db:
        rows = db.execute(
            "SELECT raw_text FROM knowledge_sources WHERE collection='gocams' AND role='model' ORDER BY record_id"
        ).fetchall()
        taxa = {
            taxon: {"id": taxon, "ancestors": sorted({taxon, *lineage})}
            for taxon, lineage in db.execute("SELECT taxon_id,lineage FROM taxa").fetchall()
        }
    models = []
    for (raw,) in rows:
        model = yaml.load(raw, Loader=yaml.CSafeLoader)
        models.append(
            {
                "id": model["id"],
                "title": model.get("title"),
                "taxon": model.get("taxon"),
                "activities": [
                    {
                        "id": a["id"],
                        "molecular_function": a.get("molecular_function"),
                        "occurs_in": a.get("occurs_in"),
                        "part_of": a.get("part_of"),
                        "causal_associations": [
                            {"predicate": e["predicate"], "downstream_activity": e["downstream_activity"]}
                            for e in a.get("causal_associations", [])
                        ],
                    }
                    for a in model.get("activities", [])
                ],
            }
        )
    print(f"Loaded {len(models)} models", file=sys.stderr, flush=True)
    terms = set()
    for model in models:
        for activity in model["activities"]:
            for key in ["molecular_function", "occurs_in", "part_of"]:
                association = activity.get(key)
                while association:
                    term = association.get("term", "")
                    if term.startswith("GO:"):
                        terms.add(term)
                    association = association.get("part_of")
    terms = sorted(terms)
    graph = location_graph(args.database, terms, args.database.parent.name)
    print(f"Loaded {len(graph['edges'])} ontology edges", file=sys.stderr, flush=True)
    code = """
const fs=require('fs');global.window={};require(process.argv[1]);
const {models,graph,definition,taxa}=JSON.parse(fs.readFileSync(0,'utf8'));
const adjacency=new Map();for(const e of graph.edges){if(!adjacency.has(e.subject))adjacency.set(e.subject,[]);adjacency.get(e.subject).push(e);}
const results=models.map(model=>{
 const ids=new Set(window.AmigoSpatial.ontologyTerms(model)),queue=[...ids],edges=[];
 for(let i=0;i<queue.length;i++)for(const e of adjacency.get(queue[i]) || []){edges.push(e);if(!ids.has(e.object)){ids.add(e.object);queue.push(e.object);}}
 const ontology={source:graph.source,taxon:taxa[model.taxon],edges,nodes:graph.nodes.filter(n=>ids.has(n.id))};
 const s=window.AmigoSpatial.compile(model,{},ontology,definition);
 return {id:model.id,title:model.title?.trim(),activities:model.activities?.length || 0,
   mode:s.available?s.mode:'unavailable',variant:s.variant?.id,reason:s.reason,unplaced:s.unplaced,defaulted:s.defaulted,
   matches:s.matches?.length,diagnostics:s.diagnostics?.map(d=>d.code)};
});console.log(JSON.stringify(results));
"""
    definition = json.loads((ROOT / "src/amigo3/web/assets/spatial-scene-template.json").read_text())
    run = subprocess.run(
        ["node", "-e", code, str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps({"models": models, "graph": graph, "definition": definition, "taxa": taxa}),
        text=True,
        capture_output=True,
        check=True,
    )
    records = json.loads(run.stdout)
    result = {
        "build_id": args.database.parent.name,
        "scope": "Matching only; does not measure successful routing or solver optimality.",
        "matcher_sha256": hashlib.sha256((ROOT / "src/amigo3/web/spatial.js").read_bytes()).hexdigest(),
        "template_sha256": hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest(),
        "total_models": len(records),
        "counts": dict(Counter(r["mode"] for r in records)),
        "variants": dict(Counter(r["variant"] for r in records if r.get("variant"))),
        "display_default_models": sum(bool(r.get("defaulted")) for r in records),
        "display_default_activities": sum(r.get("defaulted", 0) for r in records),
        "fully_unresolved": sum(
            r.get("unplaced") == r["activities"] for r in records if r["mode"] != "unavailable"
        ),
        "models": records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "models"}, indent=2))


if __name__ == "__main__":
    main()

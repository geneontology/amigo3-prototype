"""Small, composable pipeline commands."""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="AmiGO 3 integration and browser")
    parser.add_argument("--data", type=Path, default=Path("data"))
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch", help="Cache upstream files by checksum")
    fetch.add_argument("--config", type=Path, default=Path("config/sources.yaml"))
    fetch.add_argument("--refresh", action="store_true")
    build = commands.add_parser("build", help="Integrate cached inputs and export Parquet")
    build.add_argument("--reviews", type=Path, help="Optional ai-gene-review genes/ directory")
    build.add_argument(
        "--config", type=Path, default=Path("config/sources.yaml"), help="Must match the last fetch"
    )
    build.add_argument(
        "--external-sets", type=Path, help="Preload configured external GAF sets for comparison"
    )
    build.add_argument(
        "--repository",
        type=Path,
        help="AIGR repository containing genes, modules, gocams and interpro/panther",
    )
    publish = commands.add_parser("publish", help="Load Parquet into a dedicated Solr core")
    publish.add_argument("--solr", default="http://127.0.0.1:8987/solr")
    prune = commands.add_parser("prune", help="Report (or --apply to delete) old builds and Solr cores")
    prune.add_argument(
        "--keep", type=int, default=2, help="Newest complete builds kept besides current/published"
    )
    prune.add_argument("--solr", default="http://127.0.0.1:8987/solr")
    prune.add_argument("--no-solr", action="store_true", help="Leave Solr cores alone")
    prune.add_argument("--apply", action="store_true", help="Delete; without it, only report")
    network = commands.add_parser("gene-network", help="Export the GO-CAM gene network and coverage report")
    network.add_argument("--build-id", help="Read a particular immutable build (default: current build)")
    network.add_argument("--taxon", help="Restrict to an exact model taxon, e.g. NCBITaxon:9606")
    network.add_argument("--summary", action="store_true", help="Only emit coverage and projection policy")
    network.add_argument("--output", type=Path, help="Write JSON to this file (default: stdout)")
    annotate = commands.add_parser(
        "annotate-sequences",
        help="Exact UniProtKB matches, PANTHER family and PAN-GO/InterPro2GO terms for protein FASTA",
    )
    annotate.add_argument("fasta", type=Path, help="Protein FASTA file ('-' reads stdin)")
    annotate.add_argument("--build-id", help="Read a particular immutable build (default: current build)")
    annotate.add_argument(
        "--format", choices=("json", "tsv"), default="json", help="JSON result or a terms TSV"
    )
    annotate.add_argument(
        "--blast", action="store_true", help="Also BLAST new sequences against Swiss-Prot (EBI)"
    )
    annotate.add_argument(
        "--wait",
        type=float,
        default=3600,
        help="Seconds to wait for InterProScan/BLAST jobs (default 3600; 0 reports them as pending)",
    )
    search_data = commands.add_parser(
        "fetch-sequence-data",
        help="Download PANTHER, Pfam and InterPro data for the lean sequence-search backend (about 9 GB)",
    )
    search_data.add_argument(
        "--config", type=Path, default=Path("config/sources.yaml"), help="PANTHER release and PAINT date"
    )
    search_data.add_argument(
        "--dir", type=Path, help="Where to put the data (default: DATA/sequence-search); AMIGO3_SEQUENCE_DATA"
    )
    landscape = commands.add_parser(
        "landscape", help="Embed every GO term, project to 2D and count coverage (docs/landscape.md)"
    )
    landscape.add_argument("--build-id", help="Add the landscape to this build (default: current build)")
    landscape.add_argument("--model", help="fastembed text embedding model (default: BAAI/bge-base-en-v1.5)")
    landscape.add_argument(
        "--cache", type=Path, help="Embedding cache directory (default: <data>/cache/embeddings)"
    )
    serve = commands.add_parser("serve", help="Serve the collection API and browser")
    serve.add_argument("--backend", choices=("solr", "duckdb"), default="solr")
    serve.add_argument("--solr", default="http://127.0.0.1:8987/solr")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8030)
    serve.add_argument(
        "--genesets-url",
        default="https://mygeneset.info/v1",
        help="MyGeneset API for live gene set search; pass '' to disable (bundled examples remain)",
    )
    serve.add_argument("--chat-command", help="Enable local ACP chat, e.g. 'claude-agent-acp' (no shell)")
    serve.add_argument(
        "--profile",
        help="Default view profile, e.g. public or go_central (default: AMIGO3_PROFILE, else public)",
    )
    args = parser.parse_args()
    if args.command == "fetch":
        from amigo3.sources import fetch

        fetch(args.config, args.data, args.refresh)
    elif args.command == "build":
        from amigo3.build import build

        build(args.data, args.reviews, args.repository, args.external_sets, args.config)
    elif args.command == "gene-network":
        from amigo3.catalog import Catalog
        from amigo3.gene_network import gene_network

        try:
            catalog = Catalog(args.data, args.build_id)
            result = gene_network(catalog.path).result(args.taxon, args.summary)
        except ValueError as error:
            parser.error(str(error))
        text = json.dumps({"build_id": catalog.build_id, **result}, indent=2, ensure_ascii=False) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text)
        else:
            print(text, end="")
    elif args.command == "annotate-sequences":
        import os
        import sys

        from amigo3 import sequence_jobs
        from amigo3.catalog import Catalog
        from amigo3.sequences import LookupCache, SequenceServices, annotate, checksum, parse_fasta

        text = sys.stdin.read() if str(args.fasta) == "-" else args.fasta.read_text()
        try:
            sequences = parse_fasta(text)
            catalog = Catalog(args.data, args.build_id)
        except ValueError as error:
            parser.error(str(error))
        state = Path(os.environ.get("AMIGO3_STATE_DIR") or args.data / "state")
        cache, services = LookupCache(state / "sequence-lookups.sqlite"), SequenceServices()
        runner = sequence_jobs.default_runner(state)
        result = annotate(catalog.path, sequences, services, cache, runner, args.blast)
        if not result["complete"] and args.wait > 0:
            # Jobs run in this process, at most a few at a time; progress goes to stderr.
            runner.wait(
                [checksum(s["sequence"]) for s in sequences],
                args.wait,
                lambda pending: print(f"{pending} search job(s) running", file=sys.stderr),
            )
            result = annotate(catalog.path, sequences, services, cache, runner, args.blast)
        if args.format == "tsv":
            from amigo3.sequences import terms_tsv

            print(terms_tsv(result), end="")
        else:
            print(json.dumps({"build_id": catalog.build_id, **result}, indent=2, ensure_ascii=False))
    elif args.command == "fetch-sequence-data":
        from amigo3.sequence_search import fetch as fetch_search_data

        try:
            fetch_search_data(args.config, args.dir or args.data / "sequence-search")
        except ValueError as error:
            parser.error(str(error))
    elif args.command == "prune":
        from amigo3.prune import prune

        if args.keep < 0:
            parser.error("--keep must not be negative")
        result = prune(args.data, None if args.no_solr else args.solr, args.keep, args.apply)
        verb = "Deleted" if args.apply else "Would delete"
        print(f"Keeping builds: {', '.join(result['keep'])}")
        print(
            f"{verb} {len(result['builds'])} builds, {len(result['partial'])} partial builds "
            f"and {len(result['cores'])} Solr cores ({result['bytes'] / 1e9:.1f} GB)"
        )
        for name in result["builds"] + result["partial"]:
            print(f"  build {name}")
        large = {c: b for c, b in result["core_bytes"].items() if b >= 1e6}
        for core, size in large.items():
            print(f"  core {core} ({size / 1e9:.2f} GB)")
        if len(result["cores"]) > len(large):
            print(
                f"  {len(result['cores']) - len(large)} small cores under 1 MB (test and fixture publishes)"
            )
        if not args.apply:
            print("Run with --apply to delete.")
    elif args.command == "landscape":
        from amigo3.catalog import Catalog
        from amigo3.landscape import MODEL, FastEmbedder, compute

        try:
            import fastembed  # noqa: F401
            import umap  # noqa: F401
        except ImportError:
            parser.error("Install landscape dependencies with: uv sync --extra landscape")
        catalog = Catalog(args.data, args.build_id)
        go_plus = [s for s in catalog.manifest["sources"].values() if s["kind"] == "go_plus_json"]
        summary = compute(
            catalog.path,
            args.cache or args.data / "cache" / "embeddings",
            FastEmbedder(args.model or MODEL),
            args.data / go_plus[0]["path"] if go_plus else None,
        )
        print(
            f"Landscape of {summary['terms']:,} terms ({len(summary['clusters'])} clusters) in {catalog.path}"
        )
    elif args.command == "publish":
        from amigo3.catalog import Catalog
        from amigo3.solr import publish

        publish(Catalog(args.data), args.solr)
    elif args.command == "serve":
        import uvicorn

        from amigo3.api import create_app
        from amigo3.genesets import GenesetClient

        command = shlex.split(args.chat_command) if args.chat_command else None
        if args.chat_command:
            if args.host not in {"127.0.0.1", "localhost", "::1"}:
                parser.error("Agent chat currently requires a loopback --host")
            if not command or not shutil.which(command[0]):
                parser.error("Chat agent executable not found; install it first or use an absolute path")
            command[0] = str(Path(shutil.which(command[0])).resolve())
            try:
                import mcp  # noqa: F401
                import websockets  # noqa: F401
            except ImportError:
                parser.error("Install chat dependencies with: uv sync --extra chat")
        uvicorn.run(
            create_app(
                args.data,
                args.backend,
                args.solr,
                chat_command=command,
                genesets=GenesetClient(args.genesets_url),
                profile=args.profile,
            ),
            host=args.host,
            port=args.port,
        )

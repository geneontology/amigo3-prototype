"""Checksum-addressed upstream downloads; rebuilds never silently refresh inputs."""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx
import yaml

from amigo3.panther import bulk_entries

TAXONOMY_URL = "https://rest.uniprot.org/taxonomy/stream?format=json&fields=id,scientific_name,lineage&query="


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    os.replace(temp, path)


def source_entries(config: dict) -> list[dict]:
    """Configured sources, with species taxa, a UniProt taxonomy source for them, and
    a UniProt status check of the GAFs' UniProtKB subjects.

    >>> config = {
    ...     "species": {"fly": {"label": "Fruit fly", "taxon": "NCBITaxon:7227"}},
    ...     "sources": [{"id": "fly_gaf", "kind": "gaf", "species": "fly", "url": "u"}],
    ... }
    >>> fly, taxonomy, status = source_entries(config)
    >>> fly["taxon"]
    'NCBITaxon:7227'
    >>> taxonomy["url"].endswith("tax_id%3A7227")
    True
    >>> status
    {'id': 'uniprot_status', 'kind': 'uniprot_status'}
    """
    species = config["species"]
    entries = [
        {**entry, "taxon": species[entry["species"]]["taxon"]} if "species" in entry else entry
        for entry in config["sources"]
    ]
    # Keep the integration format GAF; QuickGO changes how bytes are fetched,
    # not how annotations are interpreted downstream.
    entries = [
        {**entry, "kind": "gaf", "quickgo": True} if entry["kind"] == "quickgo_gaf" else entry
        for entry in entries
    ]
    # One PANTHER release becomes per-file sources: trees, node IDs, orthologs, one classification per genome.
    entries = [
        part
        for entry in entries
        for part in (
            [
                {**e, "taxon": species[e["species"]]["taxon"]} if "species" in e else e
                for e in bulk_entries(entry, species)
            ]
            if entry.get("kind") == "panther_bulk"
            else [entry]
        )
    ]
    taxa = sorted(
        {s["taxon"] for s in species.values()} | {t for e in entries for t in e.get("allowed_taxa", [])},
        key=lambda t: int(t.removeprefix("NCBITaxon:")),
    )
    query = " OR ".join("tax_id:" + t.removeprefix("NCBITaxon:") for t in taxa)
    taxonomy = {
        "id": "taxonomy",
        "kind": "uniprot_taxonomy",
        "url": TAXONOMY_URL + quote(query),
        "loaded_species": species,
    }
    return [*entries, taxonomy, {"id": "uniprot_status", "kind": "uniprot_status"}]


def stale_sources(entries: list[dict], manifest: dict) -> list[str]:
    """Source IDs whose configuration differs from what was fetched, or that were added or removed.

    >>> entry = {"id": "fly_gaf", "kind": "gaf", "url": "u"}
    >>> stale_sources([entry], {"fly_gaf": {**entry, "sha256": "x"}})
    []
    >>> stale_sources([{**entry, "url": "v"}, {"id": "new", "url": "w"}], {"fly_gaf": entry, "old": {}})
    ['fly_gaf', 'new', 'old']
    """
    configured = {e["id"]: e for e in entries}
    changed = {
        key
        for key, entry in configured.items()
        if key not in manifest or any(manifest[key].get(k) != v for k, v in entry.items())
    }
    return sorted(changed | (manifest.keys() - configured.keys()))


def quickgo_count(url: str) -> int:
    """Check the export limit before downloading; never accept a capped sample."""
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query))
    limit = int(params.pop("downloadLimit"))
    params["limit"] = "1"
    count_url = urlunsplit(
        parts._replace(path=parts.path.replace("/downloadSearch", "/search"), query=urlencode(params))
    )
    response = httpx.get(count_url, headers={"Accept": "application/json"}, timeout=120)
    response.raise_for_status()
    count = response.json()["numberOfHits"]
    if type(count) is not int or not 0 < count <= limit:
        raise ValueError(
            f"QuickGO export has {count} annotations; expected 1..{limit}. Split the source query."
        )
    return count


def fetch(config: Path, data: Path, refresh: bool = False) -> dict:
    entries = source_entries(yaml.safe_load(config.read_text()))
    manifest_path = data / "sources.json"
    previous = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    raw = data / "raw"
    raw.mkdir(parents=True, exist_ok=True)

    def download(entry: dict) -> tuple[str, dict]:
        source_id = entry["id"]
        old = previous.get(source_id)
        if entry.get("kind") == "panther_trees":
            from amigo3.panther import fetch_trees

            if not refresh and old and old["url"] == entry["url"]:
                path = data / old["path"]
                if path.exists() and digest(path) == old["sha256"]:
                    print(f"Cached {source_id}", flush=True)
                    return source_id, {**old, **entry}
            print(f"Fetching {source_id} (trees only; stops before the HMMs)", flush=True)
            return source_id, fetch_trees(entry, data)
        if (
            not refresh
            and old
            and old["url"] == entry["url"]
            and bool(old.get("quickgo")) == bool(entry.get("quickgo"))
        ):
            path = data / old["path"]
            if path.exists() and digest(path) == old["sha256"]:
                print(f"Cached {source_id}", flush=True)
                return source_id, {**old, **entry}
        temp = raw / f"{source_id}.download"
        print(f"Fetching {source_id}", flush=True)
        try:
            expected = quickgo_count(entry["url"]) if entry.get("quickgo") else None
            headers = {"Accept": "text/gaf"} if entry.get("quickgo") else {}
            with httpx.stream(
                "GET", entry["url"], headers=headers, follow_redirects=True, timeout=120
            ) as response:
                response.raise_for_status()
                # Release files are never HTML; a page here is an error or challenge (e.g. Cloudflare).
                if str(entry.get("kind", "")).startswith("panther_") and "html" in response.headers.get(
                    "content-type", ""
                ):
                    raise ValueError(f"{entry['url']} returned an HTML page instead of a PANTHER file")
                with temp.open("wb") as out:
                    for block in response.iter_bytes():
                        out.write(block)
                metadata = {
                    k: response.headers[k] for k in ("etag", "last-modified") if k in response.headers
                }
            if expected is not None:
                with temp.open() as stream:
                    if stream.readline().strip() != "!gaf-version: 2.2":
                        raise ValueError("QuickGO did not return GAF 2.2")
                    actual = sum(1 for line in stream if line.strip() and not line.startswith("!"))
                if actual != expected:
                    raise ValueError(
                        f"QuickGO export count mismatch: expected {expected}, got {actual}; retry fetch"
                    )
                metadata["annotation_count"] = actual
            sha = digest(temp)
            suffix = ".gz" if entry["url"].endswith(".gz") else ".txt"
            path = raw / f"{source_id}-{sha[:16]}{suffix}"
            os.replace(temp, path)
            print(f"Fetched {source_id}: {path.stat().st_size:,} bytes", flush=True)
            return source_id, {
                **entry,
                "sha256": sha,
                "path": str(path.relative_to(data)),
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                **metadata,
            }
        finally:
            temp.unlink(missing_ok=True)

    # The status check reads the GAFs, so it runs after they are downloaded.
    status = [e for e in entries if e["kind"] == "uniprot_status"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        manifest = dict(pool.map(download, [e for e in entries if e["kind"] != "uniprot_status"]))
    # Record the downloads first, so a rerun after a UniProt failure reuses them.
    # The fetch is unfinished until the check is recorded: build --config refuses it.
    write_json(manifest_path, manifest)
    for entry in status:
        from amigo3.uniprot_status import fetch_status

        manifest[entry["id"]] = fetch_status(entry, manifest, previous.get(entry["id"]), data, refresh)
    write_json(manifest_path, manifest)
    return manifest

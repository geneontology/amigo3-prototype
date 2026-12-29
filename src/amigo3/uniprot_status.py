"""Which annotated UniProtKB accessions UniProt has since retired.

GO's GAF and GPI files are snapshots of an older UniProt release. Fetch asks the
current UniProt which of the GAF's UniProtKB subjects are now inactive (deleted,
merged or demerged), so a build keeps their annotations and labels the records
instead of treating them as current proteins.
"""

from __future__ import annotations

import gzip
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

from amigo3.sources import digest, write_json

SEARCH_URL = "https://rest.uniprot.org/uniprotkb/search"
# UniProt rejects queries with more than 100 OR conditions.
BATCH = 100
RETRIES = 10


def gaf_accessions(path: Path) -> list[str]:
    """Distinct UniProtKB subject accessions of a GAF file, sorted; the build validates rows."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return sorted({line.split("\t", 2)[1] for line in stream if line.startswith("UniProtKB\t")})


def status_row(result: dict) -> dict:
    """One inactive UniProt search result as the snapshot stores it.

    >>> status_row({"primaryAccession": "P00001", "inactiveReason": {
    ...     "inactiveReasonType": "DEMERGED", "mergeDemergeTo": ["P99998", "P99999"]}})
    {'reason': 'demerged', 'detail': '', 'replaced_by': ['UniProtKB:P99998', 'UniProtKB:P99999']}
    >>> status_row({"primaryAccession": "Q7KQK5", "inactiveReason": {
    ...     "inactiveReasonType": "DELETED", "deletedReason": "Deleted from sequence source (ENSEMBL)"}})
    {'reason': 'deleted', 'detail': 'Deleted from sequence source (ENSEMBL)', 'replaced_by': []}
    """
    reason = result["inactiveReason"]
    return {
        "reason": reason["inactiveReasonType"].lower(),
        "detail": reason.get("deletedReason", ""),
        "replaced_by": ["UniProtKB:" + a for a in reason.get("mergeDemergeTo", [])],
    }


def inactive(accessions: list[str]) -> tuple[dict[str, dict], str]:
    """Inactive entries among ``accessions`` and the UniProt release that said so."""

    def batch(chunk: list[str]) -> tuple[list[dict], str]:
        query = "(" + " OR ".join(f"accession:{a}" for a in chunk) + ") AND active:false"
        params = {"query": query, "format": "json", "fields": "accession", "size": BATCH}
        response = httpx.get(SEARCH_URL, params=params, timeout=120)
        # UniProt rate-limits bursts; wait as long as it asks, a bounded number of times.
        for _ in range(RETRIES):
            if response.status_code != 429:
                break
            time.sleep(int(response.headers.get("retry-after", "5")))
            response = httpx.get(SEARCH_URL, params=params, timeout=120)
        response.raise_for_status()
        return response.json()["results"], response.headers["x-uniprot-release"]

    chunks = [accessions[i : i + BATCH] for i in range(0, len(accessions), BATCH)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(batch, chunks))
    releases = {release for _, release in answers}
    if len(releases) > 1:
        raise ValueError(f"UniProt changed release during the check ({sorted(releases)}); fetch again")
    found = {r["primaryAccession"]: status_row(r) for results, _ in answers for r in results}
    return found, next(iter(releases), "")


def fetch_status(entry: dict, manifest: dict, previous: dict | None, data: Path, refresh: bool) -> dict:
    """Check every GAF's UniProtKB subjects, reusing results for unchanged GAF bytes."""
    old = {}
    if previous and not refresh:
        path = data / previous["path"]
        if path.exists() and digest(path) == previous["sha256"]:
            old = json.loads(path.read_text())
    snapshot = {}
    for source_id, source in sorted(manifest.items()):
        if source.get("kind") != "gaf":
            continue
        cached = old.get(source_id)
        if cached and cached["gaf_sha256"] == source["sha256"]:
            print(f"Cached UniProt status for {source_id}", flush=True)
            snapshot[source_id] = cached
            continue
        accessions = gaf_accessions(data / source["path"])
        found, release = inactive(accessions) if accessions else ({}, "")
        print(
            f"Checked {source_id}: {len(found):,} of {len(accessions):,} UniProtKB subjects retired",
            flush=True,
        )
        snapshot[source_id] = {
            "gaf_sha256": source["sha256"],
            "checked": len(accessions),
            "uniprot_release": release,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "inactive": found,
        }
    # Checksum-named like downloads, so a refreshed check never rewrites a previous snapshot.
    temp = data / "raw" / f"{entry['id']}.json"
    write_json(temp, snapshot)
    path = temp.with_name(f"{entry['id']}-{digest(temp)[:16]}.json")
    os.replace(temp, path)
    return {**entry, "sha256": digest(path), "path": str(path.relative_to(data))}


def retired_rows(path: Path) -> list[dict]:
    """Build rows: one per retired accession, across all GAFs.

    >>> import tempfile
    >>> with tempfile.TemporaryDirectory() as d:
    ...     p = Path(d) / "s.json"
    ...     _ = p.write_text(json.dumps({"g": {"inactive": {"Q7KQK5": {
    ...         "reason": "deleted", "detail": "x", "replaced_by": []}}}}))
    ...     retired_rows(p)
    [{'id': 'UniProtKB:Q7KQK5', 'retired_reason': 'deleted', 'retired_detail': 'x', 'replaced_by': []}]
    """
    rows = {}
    for source in json.loads(path.read_text()).values():
        for accession, status in source["inactive"].items():
            rows["UniProtKB:" + accession] = {
                "id": "UniProtKB:" + accession,
                "retired_reason": status["reason"],
                "retired_detail": status["detail"],
                "replaced_by": status["replaced_by"],
            }
    return [rows[k] for k in sorted(rows)]

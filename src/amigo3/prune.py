"""Retention for local builds and their Solr cores; a dry run unless asked to delete.

The published and current builds are always kept, plus the newest ``keep``
complete builds. Partial ``.building`` directories are removed only once nothing
in them has changed for an hour, so a running build is never touched. A Solr core is
deleted only with its build: worktrees share one Solr, and a core whose build is not in this
data directory may belong to another worktree's. A server keeps the core it
started with, so the newest builds stay until servers restart on the published one.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import httpx

PREFIX = "amigo3_"
PARTIAL_AGE = 3600


def plan(builds: dict[str, str], cores: list[str], protected: set[str], keep: int) -> dict:
    """Builds and cores to delete, given build creation times and protected build IDs.

    Only the cores of deleted builds go; ``amigo3_x`` has no build here and is left alone.

    >>> plan({"a": "2026-01", "b": "2026-02", "c": "2026-03"}, ["amigo3_a", "amigo3_b", "amigo3_x"], {"a"}, keep=1)
    {'keep': ['a', 'c'], 'builds': ['b'], 'cores': ['amigo3_b']}
    """
    kept = sorted(protected | set(sorted(builds, key=builds.get, reverse=True)[:keep]))
    deleted = sorted(set(builds) - set(kept))
    return {
        "keep": kept,
        "builds": deleted,
        "cores": sorted(c for c in cores if c.removeprefix(PREFIX) in deleted),
    }


def size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def last_change(path: Path) -> float:
    """Newest modification time in a directory; now, if anything in it vanishes while looking."""
    try:
        return max(p.lstat().st_mtime for p in (path, *path.rglob("*")))
    except FileNotFoundError:
        return time.time()


def prune(data: Path, solr: str | None, keep: int = 2, apply: bool = False) -> dict:
    """Report, and with ``apply`` delete, what retention does not keep. ``solr=None`` skips cores."""
    if keep < 0:
        raise ValueError("keep must not be negative")
    protected = {
        json.loads((data / name).read_text())["build_id"]
        for name in ("current.json", "published.json")
        if (data / name).exists()
    }
    root = data / "builds"
    builds = {
        path.name: json.loads((path / "manifest.json").read_text())["created_at"]
        for path in root.iterdir()
        # A build writes its manifest before it is renamed into place; that is still a partial.
        if path.suffix != ".building" and (path / "manifest.json").exists()
    }
    partial = [p for p in root.glob("*.building") if time.time() - last_change(p) > PARTIAL_AGE]
    cores = {}
    if solr:
        status = httpx.get(f"{solr}/admin/cores", params={"action": "STATUS", "wt": "json"}, timeout=60)
        status.raise_for_status()
        cores = {
            name: core.get("index", {}).get("sizeInBytes", 0)
            for name, core in status.json()["status"].items()
            if name.startswith(PREFIX)
        }
    result = plan(builds, list(cores), protected, keep)
    result["partial"] = sorted(p.name for p in partial)
    doomed = [root / b for b in result["builds"]] + partial
    result["bytes"] = sum(size(p) for p in doomed) + sum(cores[c] for c in result["cores"])
    result["core_bytes"] = {c: cores[c] for c in result["cores"]}
    if apply:
        for path in doomed:
            # A core is only planned through its build, so it goes first: if the unload fails,
            # the build is still there and the next run tries again.
            if PREFIX + path.name in result["cores"]:
                response = httpx.get(
                    f"{solr}/admin/cores",
                    params={
                        "action": "UNLOAD",
                        "core": PREFIX + path.name,
                        "deleteInstanceDir": "true",
                        "wt": "json",
                    },
                    timeout=120,
                )
                response.raise_for_status()
            shutil.rmtree(path)
    return result

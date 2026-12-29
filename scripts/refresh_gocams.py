"""Refresh selected AIGR source snapshots by content, even when dates do not change.

Run with ``uv run python scripts/refresh_gocams.py --repository PATH MODEL ... --apply``.
Without --apply this reports changes only. Reviews are never rewritten. Fetch and
validate every response before replacing any file; failed downloads leave the cache alone.
"""

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import yaml

BASE_URL = "https://live-go-cam.geneontology.io/product/yaml/go-cam"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def refresh(repository, identifiers, *, apply=False, base_url=BASE_URL):
    def prepare(identifier):
        identifier = identifier.removeprefix("gomodel:")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
            raise ValueError(f"Invalid model ID: {identifier}")
        path = repository / "gocams" / identifier / f"{identifier}-src.yaml"
        before = path.read_bytes()
        url = f"{base_url.rstrip('/')}/{identifier}.yaml"
        response = httpx.get(url, timeout=60, follow_redirects=True)
        response.raise_for_status()
        after = response.content
        model = yaml.safe_load(after)
        if not isinstance(model, dict) or model.get("id") != f"gomodel:{identifier}":
            raise ValueError(f"Wrong model in {url}")
        activities = model.get("activities")
        if not isinstance(activities, list) or any(
            not isinstance(a, dict) or not a.get("id") for a in activities
        ):
            raise ValueError(f"Invalid activities in {url}")
        entry = {
            "id": model["id"],
            "url": url,
            "path": str(path.relative_to(repository)),
            "before_sha256": sha(before),
            "after_sha256": sha(after),
            "date_modified": model.get("date_modified"),
            "changed": before != after,
        }
        return path, before, after, entry

    with ThreadPoolExecutor(max_workers=8) as pool:
        prepared = list(pool.map(prepare, dict.fromkeys(identifiers)))
    if apply:
        for path, before, _, _ in prepared:
            if path.read_bytes() != before:
                raise ValueError(f"Source changed during refresh: {path}")
        for path, before, after, _ in prepared:
            if before != after:
                temporary = path.with_suffix(".yaml.refresh")
                temporary.write_bytes(after)
                temporary.replace(path)
    return {"applied": apply, "models": [entry for _, _, _, entry in prepared]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--report", type=Path)
    parser.add_argument("models", nargs="+")
    args = parser.parse_args()
    report = refresh(args.repository, args.models, apply=args.apply, base_url=args.base_url)
    output = json.dumps(report, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output)
    print(output, end="")

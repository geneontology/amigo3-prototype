"""Build-time helpers shared by the per-collection loaders."""

from __future__ import annotations

import hashlib
import mimetypes
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

import yaml

from amigo3.parse import normalize_id


def load_table(db, name: str, table, temp: bool = False) -> None:
    """Create ``name`` from an Arrow table, keeping its schema and row order."""
    db.register("arrow_batch", table)
    db.execute(f'CREATE {"TEMP " if temp else ""}TABLE "{name}" AS SELECT * FROM arrow_batch')
    db.unregister("arrow_batch")


def read_verified(path: Path, root: Path, expected: dict[str, str], label: str) -> tuple[str, bytes, str]:
    """Repository-relative path, bytes and checksum of a source that still matches the build inputs."""
    relative = str(path.relative_to(root))
    raw = path.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    if expected.get(relative) != checksum:
        raise ValueError(f"{label} changed during build: {relative}")
    return relative, raw, checksum


def capture_asset(path: Path, *, root, expected, assets: Path, rows: dict, label: str, name: str, role: str):
    """Freeze a verified file as a checksum-addressed asset and describe it for a document."""
    _, raw, checksum = read_verified(path, root, expected, label)
    (assets / checksum).write_bytes(raw)
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    rows[checksum] = (checksum, path.name, media)
    return dict(
        path=name,
        role=role,
        filename=path.name,
        sha256=checksum,
        media_type=media,
        url="/api/report-assets/" + checksum,
        available=True,
    )


def split_frontmatter(raw: str, strict: bool = True) -> tuple[dict, str]:
    """YAML mapping frontmatter and the remaining text; anything else leaves the text whole.

    >>> split_frontmatter("---\\ntitle: A\\n---\\nBody")
    ({'title': 'A'}, 'Body')
    >>> split_frontmatter("---\\n- a\\n---\\nBody")[0]
    {}
    >>> split_frontmatter("---\\n[\\n---\\nBody", strict=False)
    ({}, '---\\n[\\n---\\nBody')
    """
    text = raw.replace("\r\n", "\n").lstrip("\ufeff")
    match = re.match(r"^---\n(.*?)\n---\s*\n", text, re.S)
    if match:
        try:
            metadata = yaml.load(match[1], Loader=yaml.CSafeLoader)
        except yaml.YAMLError:
            if strict:
                raise
            return {}, text
        if isinstance(metadata, dict):
            return metadata, text[match.end() :]
    return {}, text


def split_link(target: str) -> SplitResult:
    """Parts of a link target from repository content; never raises.

    A target that does not parse, such as one with an unbalanced bracket in its host,
    gets the scheme "malformed", so callers treat it as an outside link they do not follow.

    >>> split_link("a/b.html#c").path, split_link("https://[doi.org/10.1/x").scheme
    ('a/b.html', 'malformed')
    """
    try:
        return urlsplit(target)
    except ValueError:
        return SplitResult("malformed", "", "", "", "")


def linked_path(folder: Path, name: str, root: Path) -> Path | None:
    """The resolved path of a name linked from ``folder``, unless it leaves ``root`` or cannot be a path.

    >>> linked_path(Path("/a/b"), "../c.csv", Path("/a")).as_posix()
    '/a/c.csv'
    >>> linked_path(Path("/a/b"), "../../c.csv", Path("/a")), linked_path(Path("/a"), "\\0", Path("/a"))
    (None, None)
    """
    if "\0" in name:
        return None
    path = (folder / name).resolve()
    return path if path.is_relative_to(root.resolve()) else None


def gene_aliases(db) -> defaultdict[str, set[str]]:
    """Normalized identifier to gene IDs, from the integration catalog; multiple candidates stay multiple."""
    aliases = defaultdict(set)
    for gene, identifiers in db.execute("SELECT id, identifiers FROM genes").fetchall():
        for alias in identifiers:
            aliases[normalize_id(alias)].add(gene)
    return aliases

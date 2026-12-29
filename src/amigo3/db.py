"""Read-side access to a published build's immutable integration database."""

from __future__ import annotations

import contextlib

import duckdb

# For all requests together. The deployed container has 3 GB for the whole application.
MEMORY_LIMIT = "1GB"


def open_build(path):
    return duckdb.connect(str(path / "integration.duckdb"), read_only=True)


@contextlib.contextmanager
def held_open(path):
    """Keep the build's database loaded, so that each request's own connection is cheap.

    DuckDB shares one database instance among the connections a process has open to a file
    and drops it with the last of them; opening it again reads the whole catalog. The
    instance also keeps the blocks it has read, so its memory is limited here.
    """
    with open_build(path) as db:
        db.execute(f"SET memory_limit='{MEMORY_LIMIT}'")
        yield


def table_names(db) -> set[str]:
    return {r[0] for r in db.execute("SHOW TABLES").fetchall()}


def has_table(db, name: str) -> bool:
    return name in table_names(db)

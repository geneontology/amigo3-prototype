"""Typed GO ancestry for role and location matching, without model-specific rules."""

from pathlib import Path
from typing import Annotated

import duckdb
from pydantic import BaseModel, ConfigDict, Field

from amigo3.hierarchies import lineage
from amigo3.ontology_graph import HIERARCHY_PREDICATES


class SpatialOntologyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    locations: list[Annotated[str, Field(pattern=r"^GO:\d{7}$")]] = Field(min_length=1, max_length=24)
    taxon: Annotated[str, Field(pattern=r"^NCBITaxon:\d+$")] | None = None
    view: Annotated[str, Field(min_length=1, max_length=240)] | None = None


def location_graph(database: Path, locations: list[str], build_id: str, taxon: str | None = None):
    """Return GO context ancestry and optional pinned taxonomy for display policy."""
    locations = sorted(set(locations))
    with duckdb.connect(str(database), read_only=True) as db:
        ancestors = lineage(db, taxon) if taxon else None
        rows = db.execute(
            "SELECT id, isa_partof_closure FROM terms WHERE id IN (SELECT unnest(?))", [locations]
        ).fetchall()
        identifiers = sorted(set(locations) | {ancestor for _, closure in rows for ancestor in closure or []})
        nodes = (
            db.execute("SELECT id,label FROM terms WHERE id IN (SELECT unnest(?)) ORDER BY id", [identifiers])
            .to_arrow_table()
            .to_pylist()
        )
        edges = (
            db.execute(
                """SELECT DISTINCT subject,predicate,object FROM ontology_edges
            WHERE subject IN (SELECT unnest(?)) AND object IN (SELECT unnest(?))
            AND predicate IN (SELECT unnest(?)) ORDER BY subject,predicate,object""",
                [identifiers, identifiers, HIERARCHY_PREDICATES],
            )
            .to_arrow_table()
            .to_pylist()
        )
    return {
        "source": {"build_id": build_id, "graph": "ontology_edges"},
        "locations": locations,
        "nodes": nodes,
        "edges": edges,
        "taxon": {"id": taxon, "ancestors": sorted(ancestors)} if ancestors else None,
    }

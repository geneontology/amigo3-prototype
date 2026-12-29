"""Read-only, build-pinned DuckDB tools, served to ACP agents over MCP stdio."""

from __future__ import annotations

import argparse
import json
import threading
from pathlib import Path

import duckdb

from amigo3.fba import PARAMETERS, explain

MAX_RESULT_BYTES = 100_000


class DuckTools:
    def __init__(self, build_path: Path, timeout: float = 15):
        self.path = build_path.resolve()
        self.timeout = timeout
        if not (self.path / "integration.duckdb").is_file():
            raise ValueError("No integration.duckdb in the selected build")

    def query(self, sql: str, limit: int = 100) -> dict:
        """Run one SELECT, with bounded results and no external file/network access."""
        if not sql.strip() or len(sql) > 20_000 or not 1 <= limit <= 500:
            raise ValueError("Provide SQL (up to 20,000 characters) and a limit from 1 to 500")
        # A private in-memory connection avoids changing the browser's DuckDB configuration.
        with duckdb.connect(config={"memory_limit": "256MB", "threads": "2"}) as db:
            path = str(self.path / "integration.duckdb").replace("'", "''")
            db.execute(f"ATTACH '{path}' AS snapshot (READ_ONLY)")
            db.execute("USE snapshot")
            db.execute("SET enable_external_access=false")
            db.execute("SET lock_configuration=true")
            statements = db.extract_statements(sql)
            if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
                raise ValueError("Only a single SELECT (including WITH) is allowed")
            timer = threading.Timer(self.timeout, db.interrupt)
            timer.start()
            try:
                cursor = db.execute(sql)
                columns = [{"name": c[0], "type": str(c[1])} for c in cursor.description]
                rows = cursor.fetchmany(limit + 1)
                truncated = len(rows) > limit
                result_rows, size = [], 0
                for row in rows[:limit]:
                    encoded = json.dumps(row, default=str, ensure_ascii=False)
                    size += len(encoded.encode("utf-8"))
                    if size > MAX_RESULT_BYTES:
                        truncated = True
                        break
                    # JSON has no Infinity or NaN (as from 3/0): return them as text, nested ones too.
                    result_rows.append(json.loads(encoded, parse_constant=str))
                return {
                    "build_id": self.path.name,
                    "columns": columns,
                    "rows": result_rows,
                    "returned_rows": len(result_rows),
                    "truncated": truncated,
                    "sql": sql,
                }
            finally:
                timer.cancel()
                timer.join()

    def schema(self, table: str | None = None) -> dict:
        """Discover tables/columns before writing SQL; identifiers are never inferred."""
        if table is None:
            return self.query(
                "SELECT table_name, count(*) AS column_count FROM information_schema.columns "
                "WHERE table_catalog = 'snapshot' GROUP BY table_name ORDER BY table_name",
                limit=500,
            )
        where = "table_catalog = 'snapshot'"
        where += " AND table_name = '" + table.replace("'", "''") + "'"
        return self.query(
            "SELECT table_name, column_name, data_type FROM information_schema.columns WHERE "
            + where
            + " ORDER BY table_name, ordinal_position",
            limit=500,
        )

    def manifest(self) -> dict:
        return json.loads((self.path / "manifest.json").read_text())

    def module_flux(
        self,
        module: str,
        scenario: str | None = None,
        settings: dict[str, bool | float] | None = None,
        uptake_rate: float = PARAMETERS["uptake_rate"],
    ) -> dict:
        """Solve a module's constraint-based (FBA) model under a scenario and/or knockouts."""
        if not 0 <= uptake_rate <= 10_000 or len(settings or {}) > 200:
            raise ValueError("Use an uptake_rate from 0 to 10000 and at most 200 settings")
        for key, value in (settings or {}).items():
            if not isinstance(value, bool) and not (isinstance(value, (int, float)) and 0 <= value <= 100):
                raise ValueError(f"Setting {key!r} must be true, false or a level from 0 to 100")
        identifier = module if module.startswith("MODULE:") else "MODULE:" + module
        return {"build_id": self.path.name, **explain(self.path, identifier, scenario, settings, uptake_rate)}


def create_server(build_path: Path, state_dir: Path | None = None):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    from amigo3.agent_tools import (
        GET_DESCRIPTION,
        LANDSCAPE_DESCRIPTION,
        REVIEWS_DESCRIPTION,
        SEQUENCES_DESCRIPTION,
        THEMES_DESCRIPTION,
        agent_tools,
    )

    tools = DuckTools(build_path)
    server = FastMCP(
        "amigo3-duckdb",
        instructions=(
            "Read the immutable AmiGO build. Prefer the structured tools: enrichment_themes for enrichment "
            "results (pass the query_id from the context), gene_reviews for AI gene reviews, and amigo_get for "
            "any AmiGO page or query ID as JSON. Use database_schema and query_sql for questions they do not "
            "answer: inspect schema first. Results are capped; use SQL aggregation for counts and explicit "
            "ORDER BY/LIMIT/OFFSET for paging. Cite identifiers and build provenance. Keep NOT annotations, "
            "isoforms, evidence codes, and review context distinct; reviews do not replace annotations."
            " For coverage questions (which areas of GO lack GO-CAMs, where a term sits among similar"
            " terms), use landscape_coverage."
            " Before linking query results to UI tools such as enrichment, read ui_skill('ui-links')."
            " For a module with a flux (FBA) model (modules.has_fba_model), module_flux solves a curated"
            " scenario or your knockouts and reports the steady-state fluxes against the reference run."
        ),
    )

    read_only = ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )

    @server.tool(annotations=read_only)
    def ui_skill(name: str = "ui-links") -> str:
        """Read a UI integration skill: ui-links explains enrichment, record and search URLs."""
        if name != "ui-links":
            raise ValueError("Unknown skill; available: ui-links")
        return (Path(__file__).parent / "skills" / "ui-links.md").read_text()

    @server.tool(annotations=read_only)
    def database_schema(table: str | None = None) -> dict:
        """List snapshot table names; pass a table name to discover its columns and types."""
        return tools.schema(table)

    @server.tool(annotations=read_only)
    def query_sql(sql: str, limit: int = 100) -> dict:
        """Execute one read-only SELECT on the pinned build (15s, max 500 rows/100KB).

        Returns columns and row arrays, build ID, SQL, and an explicit truncation flag.
        Files, URLs, extensions, writes, and multiple statements are unavailable.
        """
        return tools.query(sql, limit)

    @server.tool(annotations=read_only)
    def module_flux(
        module: str,
        scenario: str | None = None,
        settings: dict[str, bool | float] | None = None,
        uptake_rate: float = 100.0,
    ) -> dict:
        """Solve a module's steady-state flux (pFBA / E-Flux) model, for modules with has_fba_model.

        module: a module id (MODULE:glycerol_metabolism). scenario: a curated scenario id; omit for
        the unperturbed module. settings: element id -> false (knock out), true, or a level
        (0.5 halves, 2 doubles) on reaction steps or gene levels (isozymes, subunits, variants),
        applied on top of the scenario. Returns fluxes sorted by change against the reference run
        (the scenario when settings add to one, else the unperturbed module), mass balance,
        unmet curated expectations, and the elements and scenarios you can use. Call it once
        without scenario or settings to discover them.
        """
        return tools.module_flux(module, scenario, settings, uptake_rate)

    # Compact JSON text: a returned dict would be pretty-printed, nearly doubling it, and
    # agents set aside tool output beyond about 25k tokens rather than read it.
    def compact(value: dict) -> str:
        return json.dumps(value, separators=(",", ":"), default=str)

    @server.tool(annotations=read_only, description=GET_DESCRIPTION)
    def amigo_get(url_or_id: str) -> str:
        return compact(agent_tools(build_path, state_dir).get(url_or_id))

    @server.tool(annotations=read_only, description=THEMES_DESCRIPTION)
    def enrichment_themes(query: str, threshold: float = 0.05, terms: list[str] | None = None) -> str:
        return compact(agent_tools(build_path, state_dir).enrichment_themes(query, threshold, terms))

    @server.tool(annotations=read_only, description=SEQUENCES_DESCRIPTION)
    def annotate_sequences(fasta: str, blast: bool = False, wait_seconds: float = 0) -> str:
        return compact(agent_tools(build_path, state_dir).annotate_sequences(fasta, blast, wait_seconds))

    @server.tool(annotations=read_only, description=REVIEWS_DESCRIPTION)
    def gene_reviews(genes: list[str], species: str | None = None) -> str:
        return compact(agent_tools(build_path, state_dir).gene_reviews(genes, species))

    @server.tool(annotations=read_only, description=LANDSCAPE_DESCRIPTION)
    def landscape_coverage(
        aspect: str = "all",
        species: str | None = None,
        term: str | None = None,
        terms: list[str] | None = None,
    ) -> str:
        return compact(agent_tools(build_path, state_dir).landscape_coverage(aspect, species, term, terms))

    @server.tool(annotations=read_only)
    def build_manifest() -> dict:
        """Get the pinned build's counts and input provenance, including source checksums."""
        return tools.manifest()

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--state", type=Path, help="Query store directory shared with the AmiGO server")
    args = parser.parse_args()
    create_server(args.build, args.state).run(transport="stdio")


if __name__ == "__main__":
    main()

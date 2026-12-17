"""MCP stdio server exposing the read-only Synapse serverless catalog.

Four read-only metadata tools with no arbitrary SQL execution. Run with
``--demo`` for the deterministic synthetic catalog. Live reads require the
separate SYNAPSE_LIVE_SQL opt-in enforced by the adapter; view SQL reveal
additionally requires SYNAPSE_REVEAL_SQL.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import WithJsonSchema

from . import __version__
from .catalog import (
    LIVE_ALIAS,
    format_catalog_status,
    format_columns_page,
    format_tables_page,
    format_view_definition,
    validate_object_name,
    validate_pagination,
    validate_query_fragment,
    validate_schema,
    validate_table_type,
)
from .contracts import (
    DEFAULT_SYNAPSE_DATABASE,
    SYNAPSE_LIVE_SQL_ENV,
    SYNAPSE_REVEAL_SQL_ENV,
    CatalogSource,
    CatalogUnavailable,
    SourceUnavailable,
    SynapseQueryError,
    live_sql_allowed,
    reveal_sql_allowed,
)
from .demo import DemoCatalog

INSTRUCTIONS = (
    "Read-only Azure Synapse serverless catalog metadata. Use "
    "synapse_catalog_status for source mode and schema object counts, "
    "synapse_tables to list/filter tables and views across BW, IND and "
    "IND_GOLD, synapse_columns for column metadata of one table or view, and "
    "synapse_view_definition for view SQL hash, referenced objects and "
    "opt-in SQL reveal (requires SYNAPSE_REVEAL_SQL=1 plus include_sql=true). "
    "There is no arbitrary SQL execution and no table row data access. "
    "Outside --demo, live reads require SYNAPSE_LIVE_SQL=1; an unavailable "
    "source returns source_unavailable with demo=false and never falls back "
    "to the synthetic demo catalog."
)

SOURCE_UNAVAILABLE_DETAIL = (
    "Live Synapse reads are disabled or unavailable; enable SYNAPSE_LIVE_SQL "
    "or run with --demo."
)
CATALOG_FAILED_DETAIL = "Catalog read failed."
CATALOG_TIMEOUT_DETAIL = "Catalog read timed out."


# Advertise client types without coercing values before domain validation.
_ToolInt = Annotated[Any, WithJsonSchema({"type": "integer"})]
_ToolString = Annotated[Any, WithJsonSchema({"type": "string"})]
_OptionalString = Annotated[Any, WithJsonSchema({"anyOf": [{"type": "string"}, {"type": "null"}]})]
_ToolBool = Annotated[Any, WithJsonSchema({"type": "boolean"})]


def _error_payloads(source: CatalogSource) -> tuple[Callable[[], dict], Callable[[], dict], Callable[[], dict]]:
    demo = bool(source.is_demo)

    def timeout() -> dict:
        return {
            "status": "source_timeout",
            "error": "source_timeout",
            "demo": demo,
            "detail": CATALOG_TIMEOUT_DETAIL,
        }

    def unavailable() -> dict:
        return {
            "status": "source_unavailable",
            "error": "source_unavailable",
            "demo": demo,
            "detail": SOURCE_UNAVAILABLE_DETAIL,
        }

    def failed() -> dict:
        return {
            "status": "source_error",
            "error": "source_error",
            "demo": demo,
            "detail": CATALOG_FAILED_DETAIL,
        }

    return timeout, unavailable, failed


class _UnavailableCatalog:
    """Fallback source when the live adapter cannot be configured."""

    is_demo = False
    server_name = LIVE_ALIAS
    database_name = DEFAULT_SYNAPSE_DATABASE

    def live_available(self) -> bool:
        return False

    def schema_counts(self):
        raise SourceUnavailable()

    def list_tables(self, **kwargs):
        raise SourceUnavailable()

    def list_columns(self, **kwargs):
        raise SourceUnavailable()

    def get_view_definition(self, **kwargs):
        raise SourceUnavailable()


def build_server(
    source: CatalogSource, *, environ: Mapping[str, str] | None = None
) -> MCPServer:
    server = MCPServer(
        name="synapse-reader", version=__version__, instructions=INSTRUCTIONS
    )
    timeout_payload, unavailable_payload, failed_payload = _error_payloads(source)

    def live_enabled() -> bool:
        return live_sql_allowed(environ)

    def reveal_enabled() -> bool:
        return reveal_sql_allowed(environ)

    def gate_open() -> bool:
        return bool(source.is_demo) or source.live_available()

    @server.tool(
        description=(
            "Report read-only Synapse catalog source status, mode, schema "
            "object counts, and live/reveal opt-in switch states."
        )
    )
    def synapse_catalog_status() -> dict:
        if not gate_open():
            return format_catalog_status(
                source=source,
                live_allowed=live_enabled(),
                reveal_allowed=reveal_enabled(),
                counts=None,
                status="source_unavailable",
            )
        try:
            counts = source.schema_counts()
        except TimeoutError:
            return timeout_payload()
        except SourceUnavailable:
            return unavailable_payload()
        except CatalogUnavailable:
            return failed_payload()
        except Exception:
            return failed_payload()
        return format_catalog_status(
            source=source,
            live_allowed=live_enabled(),
            reveal_allowed=reveal_enabled(),
            counts=counts,
            status="ok",
        )

    @server.tool(
        description=(
            "List tables and views across allowed schemas (BW, IND, IND_GOLD) "
            "with optional schema, name substring, table type and pagination."
        )
    )
    def synapse_tables(
        schema: _OptionalString = None,
        query: _OptionalString = None,
        table_type: _ToolString = "ALL",
        page: _ToolInt = 1,
        page_size: _ToolInt = 50,
    ) -> dict:
        try:
            canonical_schema = validate_schema(schema, allow_none=True)
            fragment = validate_query_fragment(query)
            canonical_type = validate_table_type(table_type)
            page_value, size_value = validate_pagination(page, page_size)
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            items, total, has_more = source.list_tables(
                schema=canonical_schema,
                query=fragment,
                table_type=canonical_type,
                page=page_value,
                page_size=size_value,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        except TimeoutError:
            return timeout_payload()
        except SourceUnavailable:
            return unavailable_payload()
        except CatalogUnavailable:
            return failed_payload()
        except Exception:
            return failed_payload()
        return format_tables_page(
            items,
            total=total,
            has_more=has_more,
            page=page_value,
            page_size=size_value,
            schema=canonical_schema,
            query=fragment,
            table_type=canonical_type,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "List paginated column metadata for one table or view in an "
            "allowed schema (default schema IND)."
        )
    )
    def synapse_columns(
        table: _ToolString,
        schema: _ToolString = "IND",
        page: _ToolInt = 1,
        page_size: _ToolInt = 100,
    ) -> dict:
        try:
            canonical_schema = validate_schema(schema)
            table_name = validate_object_name(table, field="table")
            page_value, size_value = validate_pagination(page, page_size)
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            result = source.list_columns(
                schema=canonical_schema,
                table=table_name,
                page=page_value,
                page_size=size_value,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        except TimeoutError:
            return timeout_payload()
        except SourceUnavailable:
            return unavailable_payload()
        except CatalogUnavailable:
            return failed_payload()
        except Exception:
            return failed_payload()
        if result is None:
            return {
                "error": "table_not_found",
                "detail": f"Table {canonical_schema}.{table_name} was not found.",
            }
        columns, total, has_more = result
        return format_columns_page(
            columns,
            schema=canonical_schema,
            table=table_name,
            total=total,
            has_more=has_more,
            page=page_value,
            page_size=size_value,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Inspect one table or view definition: SQL presence, length, "
            "SHA-256, referenced objects, and SQL text only when include_sql "
            "is true AND SYNAPSE_REVEAL_SQL is enabled."
        )
    )
    def synapse_view_definition(
        name: _ToolString,
        schema: _ToolString = "IND",
        include_sql: _ToolBool = False,
    ) -> dict:
        try:
            canonical_schema = validate_schema(schema)
            object_name = validate_object_name(name, field="name")
            if not isinstance(include_sql, bool):
                raise SynapseQueryError(
                    "invalid_include_sql", "include_sql must be a boolean"
                )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            defn = source.get_view_definition(
                schema=canonical_schema, name=object_name
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        except TimeoutError:
            return timeout_payload()
        except SourceUnavailable:
            return unavailable_payload()
        except CatalogUnavailable:
            return failed_payload()
        except Exception:
            return failed_payload()
        if defn is None:
            return {
                "error": "view_not_found",
                "detail": (
                    f"View or table {canonical_schema}.{object_name} was not found."
                ),
            }
        return format_view_definition(
            defn,
            include_sql=include_sql,
            reveal_allowed=reveal_enabled(),
            demo=bool(source.is_demo),
        )

    return server


def _live_source_from_env() -> CatalogSource:
    try:
        from .adapter import SynapseCatalog
    except Exception:
        return _UnavailableCatalog()
    factory = getattr(SynapseCatalog, "from_env", None)
    if not callable(factory):
        return _UnavailableCatalog()
    try:
        candidate = factory()
    except Exception:
        return _UnavailableCatalog()
    return candidate if candidate is not None else _UnavailableCatalog()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="synapse-reader", description=__doc__)
    parser.add_argument(
        "--demo",
        action="store_true",
        help="serve the deterministic synthetic catalog instead of reading Synapse",
    )
    args = parser.parse_args(argv)
    if args.demo:
        build_server(DemoCatalog()).run()
        return 0
    build_server(_live_source_from_env()).run()
    return 0

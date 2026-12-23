"""MCP stdio server exposing the read-only Synapse serverless catalog.

Twenty-five bounded tools with no arbitrary SQL execution: four catalog
metadata tools, four S1 SAP material/order/lot/product evidence tools, four S2
MB51 movement, PT stock, RIM stock, and emitted-label evidence tools, four S3
freshness, PT stock anomaly, emitted-label anomaly, and Shoplogix/SAP PM
downtime diagnostics tools, the local static SQL contract analyzer, two S4
structured incident-memory tools (search and append-only human-confirmed
recording), two S7 local routing-playbook tools (search and append-only
human-confirmed recording), and four S5 Knowledge Graph tools (status, search,
neighbors, and impact traversal). Run with ``--demo`` for the deterministic
synthetic catalog and in-memory demo graph. Live reads require the separate
SYNAPSE_LIVE_SQL opt-in enforced by the adapter; view SQL reveal additionally
requires SYNAPSE_REVEAL_SQL, Shoplogix/SAP PM operational diagnostics
additionally require SYNAPSE_OPERATIONAL_LOGS, the local SQLite
incident-memory store uses SYNAPSE_MEMORY_DB with writes gated by
SYNAPSE_MEMORY_WRITE, the local routing-playbook store uses SYNAPSE_PLAYBOOK_DB
with writes gated by SYNAPSE_PLAYBOOK_WRITE, and Knowledge Graph tools use
SYNAPSE_GRAPH_DB as a read-only SQLite snapshot or current.json pointer
manifest.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from functools import partial, wraps
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations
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
    GraphStoreError,
    GraphValidationError,
    MemoryStoreError,
    MemoryValidationError,
    PlaybookStoreError,
    PlaybookValidationError,
    SourceUnavailable,
    SynapseQueryError,
    live_sql_allowed,
    operational_logs_allowed,
    reveal_sql_allowed,
)
from .demo import DemoCatalog
from .diagnostics import (
    format_downtime_pm_response,
    format_freshness_response,
    format_label_anomalies_response,
    format_stock_anomalies_response,
    validate_downtime_pm_request,
    validate_freshness_datasets,
    validate_label_anomalies_request,
    validate_stock_anomalies_request,
)
from .incident_memory import (
    INCIDENT_MEMORY_WARNING,
    memory_db_path,
    memory_write_allowed,
    parse_record_request,
    parse_search_request,
    revision_to_dict,
    search_demo_memory,
)
from .inventory_labels import (
    analyze_sql_contract,
    format_labels_response,
    format_mb51_response,
    format_pt_stock_response,
    format_rim_stock_response,
    validate_labels_request,
    validate_mb51_request,
    validate_pt_stock_request,
    validate_rim_stock_request,
)
from .kg_model import graph_build_allowed, graph_db_path
from .kg_query import (
    GRAPH_WARNING,
    graph_neighbors,
    graph_search,
    graph_status,
)
from .kg_traversal import graph_impact
from .playbook import (
    PLAYBOOK_WARNING,
    current_graph_hash,
    parse_record_request as parse_playbook_record_request,
    parse_search_request as parse_playbook_search_request,
    playbook_db_path,
    playbook_write_allowed,
    revision_to_dict as playbook_revision_to_dict,
    search_demo_playbook,
)
from .master_trace import (
    DEFAULT_MATERIAL_WINDOW_DAYS,
    PRODUCT_360_MAX_DAYS,
    MAX_MATERIAL_WINDOW_DAYS,
    format_lot_trace_response,
    format_material_master_response,
    format_order_status_response,
    format_product_360_response,
    normalize_sap_material_id,
    validate_date_window,
    validate_iso_date,
    validate_lot_trace_request,
    validate_material_ids,
    validate_order_status_request,
    validate_strict_bool,
)
from .tool_meta import TOOL_HINTS

INSTRUCTIONS = (
    "Read-only Azure Synapse serverless catalog metadata and bounded SAP "
    "evidence tools. Use synapse_catalog_status for source mode and schema "
    "object counts, synapse_tables to list/filter tables and views across BW, "
    "IND and IND_GOLD, synapse_columns for column metadata of one table or "
    "view, and synapse_view_definition for view SQL hash, referenced objects "
    "and opt-in SQL reveal (requires SYNAPSE_REVEAL_SQL=1 plus "
    "include_sql=true). Use synapse_material_master for bounded material "
    "master vs OH08 drift checks, synapse_order_status for order status and "
    "plan compliance (requires order_number, material_id, or an explicit "
    "window of at most 90 days), synapse_lot_trace for bounded PT/accounting/"
    "harvest F5 lot evidence over a required date window of at most 180 days, and synapse_product_360 for one material "
    "cross-source dossier. Use synapse_mb51_movements for bounded MB51 "
    "movement summaries or details (explicit window of at most 90 days for "
    "summary or 31 days for detail plus at least one narrowing filter), "
    "synapse_pt_stock for bounded PT stock snapshots (requires material_id, "
    "lot, plant, or storage_location), synapse_rim_stock for RIM stock with "
    "fail-closed mixed-UOM aggregation (requires material_ids or plant), and "
    "synapse_labels_lookup for emitted-label evidence (requires label_number, "
    "lot, sap_lot, material_id, or work_order plus an explicit half-open "
    "manufacture-date window of at most 180 days). Use synapse_freshness_check "
    "for dataset marker freshness states, synapse_stock_anomalies for bounded "
    "PT stock anomaly codes (requires plant or material_id), "
    "synapse_label_anomalies for bounded emitted-label anomaly codes (requires "
    "plant, material_id, lot, or work_order plus an explicit half-open "
    "manufacture-date window of at most 180 days), and synapse_downtime_pm for "
    "bounded Shoplogix and SAP PM downtime diagnostics (requires an explicit "
    "date window of at most 31 days; user-identity and address fields are "
    "never selected or returned). Use synapse_contract_analyze for local "
    "static SQL contract analysis (read-only check, serverless hygiene "
    "findings, and optional SHA-256 drift) with no database access. Use "
    "synapse_memory_search for bounded prior incident-memory precedent "
    "(latest human-confirmed revisions only; optional case history) and "
    "synapse_memory_record to append structured pending, confirmed, or "
    "rejected revisions (confirmed/rejected require decided_by='human'; raw "
    "logs, free text, SQL, URLs, and tokens are rejected). Use "
    "synapse_playbook_search for local operational routing hints (latest "
    "human-confirmed revisions only) and synapse_playbook_record to append "
    "structured pending, confirmed, or rejected routes; routes never prove "
    "live Synapse state and never authorize automatic SQL execution. There is "
    "no arbitrary SQL execution, no unbounded query, and no user-identity or "
    "PII selection. Outside --demo, live reads require SYNAPSE_LIVE_SQL=1; "
    "Shoplogix and SAP PM downtime diagnostics additionally require "
    "SYNAPSE_OPERATIONAL_LOGS=1; incident memory reads require an absolute "
    "SYNAPSE_MEMORY_DB path and writes additionally require "
    "SYNAPSE_MEMORY_WRITE=1; playbook reads require an absolute "
    "SYNAPSE_PLAYBOOK_DB path and writes additionally require the literal "
    "SYNAPSE_PLAYBOOK_WRITE=1. An unavailable source returns source_unavailable "
    "with demo=false and never falls back to the synthetic demo catalog. For "
    "CLI vs MCP routing, doctor, offline SQL contract gating, and export "
    "recipes (python -B -m synapse_reader.cli), consult the "
    "synapse-cli-vs-mcp and synapse-production-analytics skills."
)

SOURCE_UNAVAILABLE_DETAIL = (
    "Live Synapse reads are disabled or unavailable; enable SYNAPSE_LIVE_SQL "
    "or run with --demo."
)
CATALOG_FAILED_DETAIL = "Catalog read failed."
CATALOG_TIMEOUT_DETAIL = "Catalog read timed out."
MEMORY_UNAVAILABLE_WARNING = (
    "Incident memory store is unavailable; set SYNAPSE_MEMORY_DB to an "
    "absolute SQLite path or run with --demo."
)
MEMORY_SOURCE_ERROR_WARNING = (
    "Incident memory store could not be read safely; verify the configured "
    "database path and file integrity."
)
MEMORY_DEMO_WRITE_WARNING = "Incident memory writes are disabled in --demo mode."
PLAYBOOK_UNAVAILABLE_WARNING = (
    "Playbook store is unavailable; set SYNAPSE_PLAYBOOK_DB to an absolute "
    "SQLite path or run with --demo."
)
PLAYBOOK_SOURCE_ERROR_WARNING = (
    "Playbook store could not be read safely; verify the configured database "
    "path and file integrity."
)
PLAYBOOK_DEMO_WRITE_WARNING = "Playbook writes are disabled in --demo mode."


# Advertise client types without coercing values before domain validation.
_ToolInt = Annotated[Any, WithJsonSchema({"type": "integer"})]
_ToolString = Annotated[Any, WithJsonSchema({"type": "string"})]
_OptionalString = Annotated[Any, WithJsonSchema({"anyOf": [{"type": "string"}, {"type": "null"}]})]
_ToolBool = Annotated[Any, WithJsonSchema({"type": "boolean"})]
_OptionalIds = Annotated[
    Any,
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string"},
                {"type": "array", "items": {"type": "string"}},
                {"type": "null"},
            ]
        }
    ),
]
_ToolIds = Annotated[
    Any,
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string"},
                {"type": "array", "items": {"type": "string"}},
            ]
        }
    ),
]

_ERROR_STATUSES = {
    "source_error",
    "source_timeout",
    "source_unavailable",
    "unavailable",
    "error",
}

SYNAPSE_AUDIT_LOG_ENV = "SYNAPSE_AUDIT_LOG"
_AUDIT_TRUTHY = frozenset({"1", "true", "yes", "on"})

# ponytail: annotations + payload-preserving isError only; add outputSchema/structuredContent only when a typed client requires it


def audit_log_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the local operator explicitly opted in to stderr audit logs."""
    env = os.environ if environ is None else environ
    raw = env.get(SYNAPSE_AUDIT_LOG_ENV)
    return isinstance(raw, str) and raw.strip().lower() in _AUDIT_TRUTHY


def _emit_audit_log(
    tool_name: str, *, is_error: bool, environ: Mapping[str, str] | None = None
) -> None:
    try:
        if not audit_log_enabled(environ):
            return
        safe_tool = tool_name if tool_name in TOOL_HINTS else "unknown"
        line = json.dumps(
            {
                "audit": "tool_result",
                "is_error": is_error,
                "ok": not is_error,
                "tool": safe_tool,
            },
            separators=(",", ":"),
            sort_keys=True,
        )
        stream = sys.stderr
        if stream is None:
            return
        stream.write(line + "\n")
        stream.flush()
    except Exception:
        return


def _annotated_result_impl(fn, *, environ: Mapping[str, str] | None):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        payload = fn(*args, **kwargs)
        is_error = isinstance(payload, dict) and (
            bool(payload.get("error")) or payload.get("status") in _ERROR_STATUSES
        )
        _emit_audit_log(fn.__name__, is_error=is_error, environ=environ)
        if is_error:
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=json.dumps(payload, ensure_ascii=False),
                    )
                ],
                is_error=True,
            )
        return payload

    return wrapper


def _annotated_result(fn, *, environ: Mapping[str, str] | None = None):
    return _annotated_result_impl(fn, environ=environ)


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


def _status_parity(
    environ: Mapping[str, str] | None, *, ok: bool
) -> dict[str, Any]:
    """Safe doctor-parity fields: booleans and version only, never values."""
    from .cli import _store_state

    env = os.environ if environ is None else environ

    def configured(name: str) -> bool:
        raw = env.get(name)
        return isinstance(raw, str) and bool(raw.strip())

    return {
        "version": __version__,
        "ok": bool(ok),
        "gates": {
            "SYNAPSE_LIVE_SQL": live_sql_allowed(environ),
            "SYNAPSE_OPERATIONAL_LOGS": operational_logs_allowed(environ),
            "SYNAPSE_REVEAL_SQL": reveal_sql_allowed(environ),
            "SYNAPSE_MEMORY_WRITE": memory_write_allowed(environ),
            "SYNAPSE_PLAYBOOK_WRITE": playbook_write_allowed(environ),
            "SYNAPSE_GRAPH_BUILD": graph_build_allowed(environ),
            "SYNAPSE_SERVER": configured("SYNAPSE_SERVER"),
            "SYNAPSE_DATABASE": configured("SYNAPSE_DATABASE"),
            "SYNAPSE_ODBC_DRIVER": configured("SYNAPSE_ODBC_DRIVER"),
        },
        "stores": {
            "graph": _store_state(
                "SYNAPSE_GRAPH_DB",
                lambda: graph_db_path(environ),
                environ=env,
            ),
            "memory": _store_state(
                "SYNAPSE_MEMORY_DB",
                lambda: memory_db_path(environ),
                writable=True,
                environ=env,
            ),
            "playbook": _store_state(
                "SYNAPSE_PLAYBOOK_DB",
                lambda: playbook_db_path(environ),
                writable=True,
                environ=env,
            ),
        },
    }


class _UnavailableCatalog:
    """Fallback source when the live adapter cannot be configured."""

    is_demo = False
    server_name = LIVE_ALIAS
    database_name = DEFAULT_SYNAPSE_DATABASE

    def live_available(self) -> bool:
        return False

    def operational_logs_available(self) -> bool:
        return False

    def schema_counts(self):
        raise SourceUnavailable()

    def list_tables(self, **kwargs):
        raise SourceUnavailable()

    def list_columns(self, **kwargs):
        raise SourceUnavailable()

    def get_view_definition(self, **kwargs):
        raise SourceUnavailable()

    def fetch_material_master(self, **kwargs):
        raise SourceUnavailable()

    def fetch_oh08_summary(self, **kwargs):
        raise SourceUnavailable()

    def fetch_order_status(self, **kwargs):
        raise SourceUnavailable()

    def fetch_plan_compliance(self, **kwargs):
        raise SourceUnavailable()

    def fetch_pt_lot_summary(self, **kwargs):
        raise SourceUnavailable()

    def fetch_lot_accounting(self, **kwargs):
        raise SourceUnavailable()

    def fetch_harvest_f5(self, **kwargs):
        raise SourceUnavailable()

    def fetch_mb51_summary(self, **kwargs):
        raise SourceUnavailable()

    def fetch_mb51_detail(self, **kwargs):
        raise SourceUnavailable()

    def fetch_pt_stock(self, **kwargs):
        raise SourceUnavailable()

    def fetch_rim_stock(self, **kwargs):
        raise SourceUnavailable()

    def fetch_emitted_labels(self, **kwargs):
        raise SourceUnavailable()

    def fetch_dataset_freshness(self, **kwargs):
        raise SourceUnavailable()

    def fetch_pt_stock_anomalies(self, **kwargs):
        raise SourceUnavailable()

    def fetch_label_anomalies(self, **kwargs):
        raise SourceUnavailable()

    def fetch_shoplogix_downtime(self, **kwargs):
        raise SourceUnavailable()

    def fetch_sap_pm_orders(self, **kwargs):
        raise SourceUnavailable()

    def fetch_sap_pm_notifications(self, **kwargs):
        raise SourceUnavailable()


def build_server(
    source: CatalogSource, *, environ: Mapping[str, str] | None = None
) -> MCPServer:
    server = MCPServer(
        name="synapse-reader", version=__version__, instructions=INSTRUCTIONS
    )
    timeout_payload, unavailable_payload, failed_payload = _error_payloads(source)
    _annotated_result = partial(_annotated_result_impl, environ=environ)

    def live_enabled() -> bool:
        return live_sql_allowed(environ)

    def reveal_enabled() -> bool:
        return reveal_sql_allowed(environ)

    def gate_open() -> bool:
        return bool(source.is_demo) or source.live_available()

    catalog_source = source

    def operational_gate_open() -> bool:
        if bool(catalog_source.is_demo):
            return True
        if not catalog_source.live_available():
            return False
        probe = getattr(catalog_source, "operational_logs_available", None)
        if not callable(probe):
            return False
        try:
            return bool(probe())
        except Exception:
            return False

    def failure_payload(exc: BaseException) -> dict:
        if isinstance(exc, SynapseQueryError):
            return {"error": exc.code, "detail": str(exc)}
        if isinstance(exc, TimeoutError):
            return timeout_payload()
        if isinstance(exc, SourceUnavailable):
            return unavailable_payload()
        if isinstance(exc, CatalogUnavailable):
            return failed_payload()
        return failed_payload()

    @server.tool(
        description=(
            "Report read-only Synapse catalog source status, mode, schema "
            "object counts, and live/reveal opt-in switch states."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_catalog_status"]),
    )
    @_annotated_result
    def synapse_catalog_status() -> dict:
        if not gate_open():
            payload = format_catalog_status(
                source=source,
                live_allowed=live_enabled(),
                reveal_allowed=reveal_enabled(),
                counts=None,
                status="source_unavailable",
            )
            return {**payload, **_status_parity(environ, ok=False)}
        try:
            counts = source.schema_counts()
        except TimeoutError:
            return {**timeout_payload(), **_status_parity(environ, ok=False)}
        except SourceUnavailable:
            return {**unavailable_payload(), **_status_parity(environ, ok=False)}
        except CatalogUnavailable:
            return {**failed_payload(), **_status_parity(environ, ok=False)}
        except Exception:
            return {**failed_payload(), **_status_parity(environ, ok=False)}
        payload = format_catalog_status(
            source=source,
            live_allowed=live_enabled(),
            reveal_allowed=reveal_enabled(),
            counts=counts,
            status="ok",
        )
        return {**payload, **_status_parity(environ, ok=True)}

    @server.tool(
        description=(
            "List tables and views across allowed schemas (BW, IND, IND_GOLD) "
            "with optional schema, name substring, table type and pagination."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_tables"]),
    )
    @_annotated_result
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
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_columns"]),
    )
    @_annotated_result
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
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_view_definition"]),
    )
    @_annotated_result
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

    @server.tool(
        description=(
            "Compare bounded SAP material master records against OH08 movement "
            "summaries for up to 36 material IDs and report drift findings."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_material_master"]),
    )
    @_annotated_result
    def synapse_material_master(
        material_ids: _ToolIds,
        window_start: _OptionalString = None,
        window_end: _OptionalString = None,
        include_oh08: _ToolBool = True,
    ) -> dict:
        try:
            canonical_ids = validate_material_ids(material_ids)
            oh08_flag = validate_strict_bool(include_oh08, "include_oh08")
            start, end = validate_date_window(
                window_start,
                window_end,
                max_days=MAX_MATERIAL_WINDOW_DAYS,
                default_days=DEFAULT_MATERIAL_WINDOW_DAYS,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            master_records = source.fetch_material_master(material_ids=canonical_ids)
            oh08_records = ()
            if oh08_flag:
                oh08_records = source.fetch_oh08_summary(
                    material_ids=canonical_ids,
                    window_start=start,
                    window_end=end,
                )
        except Exception as exc:
            return failure_payload(exc)
        return format_material_master_response(
            requested_ids=canonical_ids,
            master_records=master_records,
            oh08_records=oh08_records,
            include_oh08=oh08_flag,
            window_start=start,
            window_end=end,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Summarize bounded CO order statuses and plan compliance. Requires "
            "order_number, material_id, or an explicit date window of at most "
            "90 days; unbounded requests are rejected."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_order_status"]),
    )
    @_annotated_result
    def synapse_order_status(
        order_number: _OptionalString = None,
        material_id: _OptionalString = None,
        plant: _OptionalString = None,
        window_start: _OptionalString = None,
        window_end: _OptionalString = None,
        include_plan_compliance: _ToolBool = True,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            filters = validate_order_status_request(
                order_number,
                material_id,
                plant,
                window_start,
                window_end,
                include_plan_compliance,
                max_rows,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            order_records, order_truncated = source.fetch_order_status(
                order_number=filters["order_number"],
                material_id=filters["material_id"],
                plant=filters["plant"],
                window_start=filters["window_start"],
                window_end=filters["window_end"],
                max_rows=filters["max_rows"],
            )
            plan_records = ()
            plan_truncated = False
            if filters["include_plan_compliance"]:
                plan_records, plan_truncated = source.fetch_plan_compliance(
                    order_number=filters["order_number"],
                    material_id=filters["material_id"],
                    plant=filters["plant"],
                    window_start=filters["window_start"],
                    window_end=filters["window_end"],
                    max_rows=filters["max_rows"],
                )
        except Exception as exc:
            return failure_payload(exc)
        return format_order_status_response(
            order_records=order_records,
            plan_records=plan_records,
            filters=filters,
            include_plan_compliance=filters["include_plan_compliance"],
            truncated=order_truncated,
            plan_truncated=plan_truncated,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Trace one bounded lot across PT summary, lot accounting, and "
            "harvest F5 certifications over a required date window of at most "
            "180 days, reporting evidence gaps."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_lot_trace"]),
    )
    @_annotated_result
    def synapse_lot_trace(
        lot: _ToolString,
        window_start: _OptionalString = None,
        window_end: _OptionalString = None,
        include_harvest_f5: _ToolBool = True,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            filters = validate_lot_trace_request(
                lot,
                window_start,
                window_end,
                include_harvest_f5,
                max_rows,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            pt_records, pt_truncated = source.fetch_pt_lot_summary(
                lot=filters["lot"],
                window_start=filters["window_start"],
                window_end=filters["window_end"],
                max_rows=filters["max_rows"],
            )
            accounting_records, acc_truncated = source.fetch_lot_accounting(
                lot=filters["lot"],
                window_start=filters["window_start"],
                window_end=filters["window_end"],
                max_rows=filters["max_rows"],
            )
            harvest_records = ()
            f5_truncated = False
            if filters["include_harvest_f5"]:
                harvest_records, f5_truncated = source.fetch_harvest_f5(
                    lot=filters["lot"],
                    window_start=filters["window_start"],
                    window_end=filters["window_end"],
                    max_rows=filters["max_rows"],
                )
        except Exception as exc:
            return failure_payload(exc)
        return format_lot_trace_response(
            lot=filters["lot"],
            window_start=filters["window_start"],
            window_end=filters["window_end"],
            pt_records=pt_records,
            accounting_records=accounting_records,
            harvest_records=harvest_records,
            include_harvest_f5=filters["include_harvest_f5"],
            pt_truncated=pt_truncated,
            accounting_truncated=acc_truncated,
            harvest_truncated=f5_truncated,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Combine bounded material master, OH08, PT production, and plan "
            "compliance evidence for one material (90-day default and maximum, exclusive end)."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_product_360"]),
    )
    @_annotated_result
    def synapse_product_360(
        material_id: _ToolString,
        window_start: _OptionalString = None,
        window_end: _OptionalString = None,
    ) -> dict:
        try:
            canonical_id = normalize_sap_material_id(material_id)
            start, end = validate_date_window(
                window_start,
                window_end,
                max_days=PRODUCT_360_MAX_DAYS,
                default_days=PRODUCT_360_MAX_DAYS - 1,  # Include today.
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            material_ids = (canonical_id,)
            master_records = source.fetch_material_master(material_ids=material_ids)
            oh08_records = source.fetch_oh08_summary(
                material_ids=material_ids,
                window_start=start,
                window_end=end,
            )
            pt_records, pt_truncated = source.fetch_pt_lot_summary(
                material_id=canonical_id,
                window_start=start,
                window_end=end,
                max_rows=50,
            )
            plan_records, plan_truncated = source.fetch_plan_compliance(
                material_id=canonical_id,
                window_start=start,
                window_end=end,
                max_rows=50,
            )
        except Exception as exc:
            return failure_payload(exc)
        return format_product_360_response(
            material_id=canonical_id,
            window_start=start,
            window_end=end,
            master_records=master_records,
            oh08_records=oh08_records,
            pt_records=pt_records,
            pt_truncated=pt_truncated,
            plan_truncated=plan_truncated,
            plan_records=plan_records,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Summarize or detail bounded MB51 movements with an explicit "
            "window (at most 90 days for summary, 31 days for detail) and at "
            "least one narrowing filter; never returns id_usuario."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_mb51_movements"]),
    )
    @_annotated_result
    def synapse_mb51_movements(
        window_start: _OptionalString,
        window_end: _OptionalString,
        view_scope: _ToolString = "all",
        mode: _ToolString = "summary",
        material_id: _OptionalString = None,
        lot: _OptionalString = None,
        plant: _OptionalString = None,
        storage_location: _OptionalString = None,
        movement_type: _OptionalString = None,
        order_number: _OptionalString = None,
        reservation_id: _OptionalString = None,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            filters = validate_mb51_request(
                view_scope,
                mode,
                window_start,
                window_end,
                material_id,
                lot,
                plant,
                storage_location,
                movement_type,
                order_number,
                reservation_id,
                max_rows,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            if filters["mode"] == "summary":
                records, truncated = source.fetch_mb51_summary(
                    view_scope=filters["view_scope"],
                    window_start=filters["window_start"],
                    window_end=filters["window_end"],
                    material_id=filters["material_id"],
                    lot=filters["lot"],
                    plant=filters["plant"],
                    storage_location=filters["storage_location"],
                    movement_type=filters["movement_type"],
                    order_number=filters["order_number"],
                    reservation_id=filters["reservation_id"],
                    max_rows=filters["max_rows"],
                )
                summary_records, detail_records = records, ()
            else:
                records, truncated = source.fetch_mb51_detail(
                    view_scope=filters["view_scope"],
                    window_start=filters["window_start"],
                    window_end=filters["window_end"],
                    material_id=filters["material_id"],
                    lot=filters["lot"],
                    plant=filters["plant"],
                    storage_location=filters["storage_location"],
                    movement_type=filters["movement_type"],
                    order_number=filters["order_number"],
                    reservation_id=filters["reservation_id"],
                    max_rows=filters["max_rows"],
                )
                summary_records, detail_records = (), records
        except Exception as exc:
            return failure_payload(exc)
        return format_mb51_response(
            mode=filters["mode"],
            view_scope=filters["view_scope"],
            window_start=filters["window_start"],
            window_end=filters["window_end"],
            filters=filters,
            summary_records=summary_records,
            detail_records=detail_records,
            truncated=truncated,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Read bounded PT stock snapshot rows; requires at least one of "
            "material_id, lot, plant, or storage_location and reports "
            "fail-closed mixed-UOM totals."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_pt_stock"]),
    )
    @_annotated_result
    def synapse_pt_stock(
        material_id: _OptionalString = None,
        lot: _OptionalString = None,
        plant: _OptionalString = None,
        storage_location: _OptionalString = None,
        snapshot_date: _OptionalString = None,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            filters = validate_pt_stock_request(
                material_id,
                lot,
                plant,
                storage_location,
                snapshot_date,
                max_rows,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            records, truncated = source.fetch_pt_stock(**filters)
        except Exception as exc:
            return failure_payload(exc)
        return format_pt_stock_response(
            filters=filters,
            records=records,
            truncated=truncated,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Read bounded RIM stock rows; requires material_ids or plant, "
            "validates YYYYMM calmonth, and fails closed on mixed UOM."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_rim_stock"]),
    )
    @_annotated_result
    def synapse_rim_stock(
        material_ids: _OptionalIds = None,
        plant: _OptionalString = None,
        storage_location: _OptionalString = None,
        calmonth: _OptionalString = None,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            filters = validate_rim_stock_request(
                material_ids, plant, storage_location, calmonth, max_rows
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            records, truncated = source.fetch_rim_stock(**filters)
        except Exception as exc:
            return failure_payload(exc)
        return format_rim_stock_response(
            filters=filters,
            records=records,
            truncated=truncated,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Look up bounded emitted-label evidence; requires at least one of "
            "label_number, lot, sap_lot, material_id, or work_order, and an "
            "explicit half-open manufacture-date window of at most 180 days."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_labels_lookup"]),
    )
    @_annotated_result
    def synapse_labels_lookup(
        label_number: _OptionalString = None,
        lot: _OptionalString = None,
        sap_lot: _OptionalString = None,
        material_id: _OptionalString = None,
        work_order: _OptionalString = None,
        plant: _OptionalString = None,
        max_rows: _ToolInt = 50,
        window_start: _OptionalString = None,
        window_end: _OptionalString = None,
    ) -> dict:
        try:
            filters = validate_labels_request(
                label_number,
                lot,
                sap_lot,
                material_id,
                work_order,
                plant,
                max_rows,
                window_start,
                window_end,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            records, truncated = source.fetch_emitted_labels(**filters)
        except Exception as exc:
            return failure_payload(exc)
        return format_labels_response(
            filters=filters,
            records=records,
            truncated=truncated,
            demo=bool(source.is_demo),
            window_start=filters["window_start"],
            window_end=filters["window_end"],
        )

    @server.tool(
        description=(
            "Report bounded dataset marker freshness states (fresh, "
            "stale_warning, stale_critical, future_marker, "
            "empty_or_unavailable) for known datasets."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_freshness_check"]),
    )
    @_annotated_result
    def synapse_freshness_check(
        datasets: _OptionalIds = None,
        reference_date: _OptionalString = None,
    ) -> dict:
        try:
            canonical = validate_freshness_datasets(datasets)
            reference = (
                date.today()
                if reference_date is None
                else validate_iso_date(reference_date, "reference_date")
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        skipped = "shoplogix_paros" in canonical and not operational_gate_open()
        if skipped:
            if datasets is not None:
                return unavailable_payload()
            canonical = tuple(key for key in canonical if key != "shoplogix_paros")
        try:
            records = source.fetch_dataset_freshness(datasets=canonical)
        except Exception as exc:
            return failure_payload(exc)
        result = format_freshness_response(
            records=records,
            reference_date=reference,
            demo=bool(source.is_demo),
        )
        if skipped:
            result["skipped_opt_in_datasets"] = ["shoplogix_paros"]
        return result

    @server.tool(
        description=(
            "Classify bounded PT stock anomaly rows (negative, blocked, "
            "inspection, expired, expiring soon) with fail-closed per-UOM "
            "totals; requires plant or material_id."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_stock_anomalies"]),
    )
    @_annotated_result
    def synapse_stock_anomalies(
        plant: _OptionalString = None,
        material_id: _OptionalString = None,
        snapshot_date: _OptionalString = None,
        expiring_within_days: _ToolInt = 30,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            filters = validate_stock_anomalies_request(
                plant,
                material_id,
                snapshot_date,
                expiring_within_days,
                max_rows,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            records, truncated = source.fetch_pt_stock_anomalies(**filters)
        except Exception as exc:
            return failure_payload(exc)
        return format_stock_anomalies_response(
            records=records,
            filters=filters,
            expiring_within_days=filters["expiring_within_days"],
            truncated=truncated,
            demo=bool(source.is_demo),
        )

    @server.tool(
        description=(
            "Classify bounded emitted-label anomaly rows (restrictions, "
            "missing or invalid weight, status, shipping) and summarize by "
            "anomaly code and material; requires plant, material_id, lot, or "
            "work_order, and an explicit half-open manufacture-date window of "
            "at most 180 days."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_label_anomalies"]),
    )
    @_annotated_result
    def synapse_label_anomalies(
        plant: _OptionalString = None,
        material_id: _OptionalString = None,
        lot: _OptionalString = None,
        work_order: _OptionalString = None,
        max_rows: _ToolInt = 50,
        window_start: _OptionalString = None,
        window_end: _OptionalString = None,
    ) -> dict:
        try:
            filters = validate_label_anomalies_request(
                plant, material_id, lot, work_order, max_rows,
                window_start, window_end,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not gate_open():
            return unavailable_payload()
        try:
            records, truncated = source.fetch_label_anomalies(**filters)
        except Exception as exc:
            return failure_payload(exc)
        return format_label_anomalies_response(
            filters=filters,
            records=records,
            truncated=truncated,
            demo=bool(source.is_demo),
            window_start=filters["window_start"],
            window_end=filters["window_end"],
        )

    @server.tool(
        description=(
            "Summarize bounded Shoplogix downtime and SAP PM orders and "
            "notifications for an explicit half-open window of at most 31 "
            "days. Outside --demo, requires both live SQL and operational log "
            "opt-in; user-identity and address fields are never returned."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_downtime_pm"]),
    )
    @_annotated_result
    def synapse_downtime_pm(
        window_start: _OptionalString,
        window_end: _OptionalString,
        source: _ToolString = "all",
        plant: _OptionalString = None,
        area: _OptionalString = None,
        machine: _OptionalString = None,
        equipment: _OptionalString = None,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            filters = validate_downtime_pm_request(
                window_start,
                window_end,
                source,
                plant,
                area,
                machine,
                equipment,
                max_rows,
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if not operational_gate_open():
            return unavailable_payload()
        try:
            shoplogix_records = ()
            shoplogix_truncated = False
            pm_order_records = ()
            pm_orders_truncated = False
            pm_notification_records = ()
            pm_notifications_truncated = False
            selected = filters["source"]
            if selected in ("all", "shoplogix"):
                shoplogix_records, shoplogix_truncated = (
                    catalog_source.fetch_shoplogix_downtime(
                        window_start=filters["window_start"],
                        window_end=filters["window_end"],
                        plant=filters["plant"],
                        area=filters["area"],
                        machine=filters["machine"],
                        max_rows=filters["max_rows"],
                    )
                )
            if selected in ("all", "pm_orders"):
                pm_order_records, pm_orders_truncated = (
                    catalog_source.fetch_sap_pm_orders(
                        window_start=filters["window_start"],
                        window_end=filters["window_end"],
                        plant=filters["plant"],
                        equipment=filters["equipment"],
                        max_rows=filters["max_rows"],
                    )
                )
            if selected in ("all", "pm_notifications"):
                pm_notification_records, pm_notifications_truncated = (
                    catalog_source.fetch_sap_pm_notifications(
                        window_start=filters["window_start"],
                        window_end=filters["window_end"],
                        plant=filters["plant"],
                        equipment=filters["equipment"],
                        max_rows=filters["max_rows"],
                    )
                )
        except Exception as exc:
            return failure_payload(exc)
        return format_downtime_pm_response(
            shoplogix_records=shoplogix_records,
            pm_order_records=pm_order_records,
            pm_notification_records=pm_notification_records,
            filters=filters,
            truncated=bool(
                shoplogix_truncated
                or pm_orders_truncated
                or pm_notifications_truncated
            ),
            demo=bool(catalog_source.is_demo),
        )

    @server.tool(
        description=(
            "Statically analyze caller-supplied SQL text locally: read-only "
            "check, Serverless hygiene findings, referenced objects, and "
            "optional SHA-256 drift. Never executes SQL or touches the source."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_contract_analyze"]),
    )
    @_annotated_result
    def synapse_contract_analyze(
        sql_text: _ToolString,
        expected_sha256: _OptionalString = None,
    ) -> dict:
        try:
            return analyze_sql_contract(
                sql_text, expected_sha256=expected_sha256
            )
        except SynapseQueryError as exc:
            return {"error": exc.code, "detail": str(exc)}

    def memory_search_unavailable() -> dict:
        return {
            "status": "source_unavailable",
            "error": "source_unavailable",
            "demo": False,
            "items": [],
            "history": [],
            "truncated": False,
            "warning": MEMORY_UNAVAILABLE_WARNING,
        }

    def memory_search_error() -> dict:
        return {
            "status": "source_error",
            "error": "source_error",
            "demo": False,
            "items": [],
            "history": [],
            "truncated": False,
            "warning": MEMORY_SOURCE_ERROR_WARNING,
        }

    def memory_record_unavailable() -> dict:
        return {
            "status": "source_unavailable",
            "error": "source_unavailable",
            "demo": False,
            "warning": MEMORY_UNAVAILABLE_WARNING,
        }

    def memory_record_error() -> dict:
        return {
            "status": "source_error",
            "error": "source_error",
            "demo": False,
            "warning": MEMORY_SOURCE_ERROR_WARNING,
        }

    @server.tool(
        description=(
            "Search bounded prior incident-memory precedent. Returns only "
            "latest human-confirmed revisions as solutions; optional "
            "structured case history requires case_id. Prior memory is "
            "historical precedent only and never proves current root cause."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_memory_search"]),
    )
    @_annotated_result
    def synapse_memory_search(
        case_id: _OptionalString = None,
        component: _OptionalString = None,
        operation: _OptionalString = None,
        error_code: _OptionalString = None,
        include_history: _ToolBool = False,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            request = parse_search_request(
                case_id,
                component,
                operation,
                error_code,
                include_history,
                max_rows,
            )
        except MemoryValidationError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if bool(source.is_demo):
            payload = search_demo_memory(request)
            payload["demo"] = True
            payload["warning"] = INCIDENT_MEMORY_WARNING
            return payload
        try:
            db_path = memory_db_path(environ)
        except MemoryValidationError:
            return memory_search_unavailable()
        if db_path is None:
            return memory_search_unavailable()
        try:
            from .incident_memory_sqlite import search_memory_readonly

            payload = dict(search_memory_readonly(db_path, request))
        except MemoryStoreError:
            return memory_search_error()
        except Exception:
            return memory_search_error()
        payload["demo"] = False
        payload["warning"] = INCIDENT_MEMORY_WARNING
        return payload

    @server.tool(
        description=(
            "Append one structured incident-memory revision (pending, "
            "confirmed, or rejected). Confirmed and rejected revisions require "
            "structured cause_code/resolution_code and decided_by='human'; "
            "raw logs, free text, SQL, URLs, and tokens are rejected. Writes "
            "are refused in --demo and require SYNAPSE_MEMORY_WRITE=1."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_memory_record"]),
    )
    @_annotated_result
    def synapse_memory_record(
        case_id: _ToolString,
        status: _ToolString,
        component: _ToolString,
        operation: _ToolString,
        error_code: _ToolString,
        evidence_ref: _ToolString,
        cause_code: _OptionalString = None,
        resolution_code: _OptionalString = None,
        decided_by: _OptionalString = None,
    ) -> dict:
        try:
            request = parse_record_request(
                case_id,
                status,
                component,
                operation,
                error_code,
                evidence_ref,
                cause_code,
                resolution_code,
                decided_by,
            )
        except MemoryValidationError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if bool(source.is_demo):
            return {
                "status": "source_unavailable",
                "error": "demo_read_only",
                "demo": True,
                "warning": MEMORY_DEMO_WRITE_WARNING,
            }
        try:
            db_path = memory_db_path(environ)
        except MemoryValidationError:
            db_path = None
        if db_path is None or not memory_write_allowed(environ):
            return memory_record_unavailable()
        try:
            from .incident_memory_sqlite import record_memory_revision

            revision = record_memory_revision(db_path, request)
            record_payload = revision_to_dict(revision)
        except MemoryStoreError:
            return memory_record_error()
        except Exception:
            return memory_record_error()
        return {
            "status": "ok",
            "demo": False,
            "record": record_payload,
            "warning": INCIDENT_MEMORY_WARNING,
        }

    def playbook_search_unavailable() -> dict:
        return {
            "status": "source_unavailable",
            "error": "source_unavailable",
            "demo": False,
            "items": [],
            "truncated": False,
            "warning": PLAYBOOK_UNAVAILABLE_WARNING,
        }

    def playbook_search_error() -> dict:
        return {
            "status": "source_error",
            "error": "source_error",
            "demo": False,
            "items": [],
            "truncated": False,
            "warning": PLAYBOOK_SOURCE_ERROR_WARNING,
        }

    def playbook_record_unavailable() -> dict:
        return {
            "status": "source_unavailable",
            "error": "source_unavailable",
            "demo": False,
            "warning": PLAYBOOK_UNAVAILABLE_WARNING,
        }

    def playbook_record_error() -> dict:
        return {
            "status": "source_error",
            "error": "source_error",
            "demo": False,
            "warning": PLAYBOOK_SOURCE_ERROR_WARNING,
        }

    @server.tool(
        description=(
            "Search the local routing playbook for latest human-confirmed "
            "route hints only. Routes are local hints only, never prove live "
            "Synapse state, and never authorize SQL execution. Outside --demo "
            "it requires SYNAPSE_PLAYBOOK_DB; missing or unreadable stores "
            "never fall back to demo data."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_playbook_search"]),
    )
    @_annotated_result
    def synapse_playbook_search(
        term: _OptionalString = None,
        context: _OptionalString = None,
        route_kind: _OptionalString = None,
        max_rows: _ToolInt = 50,
    ) -> dict:
        try:
            request = parse_playbook_search_request(
                term, context, route_kind, max_rows
            )
        except PlaybookValidationError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if bool(source.is_demo):
            payload = dict(search_demo_playbook(request))
            payload["demo"] = True
            payload["warning"] = PLAYBOOK_WARNING
            return payload
        try:
            db_path = playbook_db_path(environ)
        except PlaybookValidationError:
            return playbook_search_unavailable()
        if db_path is None:
            return playbook_search_unavailable()
        try:
            from .playbook_sqlite import search_playbook_readonly

            payload = dict(
                search_playbook_readonly(
                    db_path,
                    request,
                    current_graph_hash=current_graph_hash(environ),
                )
            )
        except PlaybookStoreError:
            return playbook_search_error()
        except Exception:
            return playbook_search_error()
        payload["demo"] = False
        payload["warning"] = PLAYBOOK_WARNING
        return payload

    @server.tool(
        description=(
            "Append one local routing-playbook revision (pending, confirmed, "
            "or rejected). Pending revisions use decided_by 'agent'; "
            "confirmed and rejected revisions require decided_by='human'. Raw "
            "SQL, logs, free text, URLs, and tokens are rejected. Writes are "
            "refused in --demo and require SYNAPSE_PLAYBOOK_DB plus the "
            "literal SYNAPSE_PLAYBOOK_WRITE=1; routes are local hints only "
            "and never prove live Synapse state or authorize SQL execution."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_playbook_record"]),
    )
    @_annotated_result
    def synapse_playbook_record(
        route_key: _ToolString,
        term_code: _ToolString,
        context_code: _ToolString,
        route_kind: _ToolString,
        target_ref: _ToolString,
        evidence_ref: _ToolString,
        status: _ToolString = "pending",
        target_field: _OptionalString = None,
        verified_sql_sha256: _OptionalString = None,
        verified_graph_hash: _OptionalString = None,
        decided_by: _OptionalString = None,
    ) -> dict:
        try:
            request = parse_playbook_record_request(
                route_key,
                term_code,
                context_code,
                route_kind,
                target_ref,
                evidence_ref,
                status,
                target_field,
                verified_sql_sha256,
                verified_graph_hash,
                decided_by,
            )
        except PlaybookValidationError as exc:
            return {"error": exc.code, "detail": str(exc)}
        if bool(source.is_demo):
            return {
                "status": "source_unavailable",
                "error": "demo_read_only",
                "demo": True,
                "warning": PLAYBOOK_DEMO_WRITE_WARNING,
            }
        try:
            db_path = playbook_db_path(environ)
        except PlaybookValidationError:
            db_path = None
        if db_path is None or not playbook_write_allowed(environ):
            return playbook_record_unavailable()
        try:
            from .playbook_sqlite import record_playbook_revision

            revision = record_playbook_revision(db_path, request)
            record_payload = playbook_revision_to_dict(revision)
        except PlaybookStoreError:
            return playbook_record_error()
        except Exception:
            return playbook_record_error()
        return {
            "status": "ok",
            "demo": False,
            "record": record_payload,
            "warning": PLAYBOOK_WARNING,
        }

    def graph_error(code: str, message: str, *, demo: bool) -> dict:
        return {
            "status": "error",
            "error": {"code": code, "message": message},
            "demo": demo,
            "warning": GRAPH_WARNING,
            "warnings": [GRAPH_WARNING],
        }

    def graph_response(payload: dict, *, demo: bool) -> dict:
        result = dict(payload)
        result["demo"] = demo
        result["warning"] = GRAPH_WARNING
        result["warnings"] = [GRAPH_WARNING]
        return result

    def graph_db_path_or_error() -> tuple[Any, dict | None]:
        try:
            return graph_db_path(environ), None
        except GraphValidationError as exc:
            return None, graph_error(exc.code, str(exc), demo=False)

    @server.tool(
        description=(
            "Report the local Knowledge Graph snapshot status, mode, schema "
            "version, graph hash, field count, and node/edge kind counts "
            "without exposing filesystem paths. Read-only; never creates store "
            "files."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_graph_status"]),
    )
    @_annotated_result
    def synapse_graph_status() -> dict:
        demo = bool(source.is_demo)
        if demo:
            return graph_response(
                graph_status(None, demo_mode=True), demo=True
            )
        db_path, error = graph_db_path_or_error()
        if error is not None:
            return error
        try:
            payload = graph_status(db_path, demo_mode=False)
        except GraphValidationError as exc:
            return graph_error(exc.code, str(exc), demo=False)
        except GraphStoreError as exc:
            return graph_error(exc.code, str(exc), demo=False)
        except Exception:
            return graph_error(
                "source_error",
                "Knowledge graph store is unreadable",
                demo=False,
            )
        return graph_response(payload, demo=False)

    @server.tool(
        description=(
            "Search the local Knowledge Graph snapshot for nodes by exact "
            "node_id/name boost and safe FTS5/substring plus indexed field "
            "matching (CamelCase and diacritic-insensitive matched_fields), "
            "with optional kind and schema filters and bounded pagination."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_graph_search"]),
    )
    @_annotated_result
    def synapse_graph_search(
        query: _ToolString,
        kind: _OptionalString = None,
        schema_name: _OptionalString = None,
        max_rows: _ToolInt = 25,
    ) -> dict:
        demo = bool(source.is_demo)
        try:
            if demo:
                payload = graph_search(
                    None,
                    query,
                    kind=kind,
                    schema_name=schema_name,
                    max_rows=max_rows,
                    demo_mode=True,
                )
            else:
                db_path, error = graph_db_path_or_error()
                if error is not None:
                    return error
                payload = graph_search(
                    db_path,
                    query,
                    kind=kind,
                    schema_name=schema_name,
                    max_rows=max_rows,
                    demo_mode=False,
                )
        except GraphValidationError as exc:
            return graph_error(exc.code, str(exc), demo=demo)
        except GraphStoreError as exc:
            return graph_error(exc.code, str(exc), demo=demo)
        except Exception:
            return graph_error(
                "source_error",
                "Knowledge graph store is unreadable",
                demo=demo,
            )
        return graph_response(payload, demo=demo)

    @server.tool(
        description=(
            "List bounded one-hop neighbors of a Knowledge Graph node with "
            "incoming, outgoing, or both directions, optional edge-kind "
            "filter, deterministic ordering, and exact truncation reporting."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_graph_neighbors"]),
    )
    @_annotated_result
    def synapse_graph_neighbors(
        node_id: _ToolString,
        direction: _ToolString = "both",
        edge_kind: _OptionalString = None,
        max_rows: _ToolInt = 50,
    ) -> dict:
        demo = bool(source.is_demo)
        try:
            if demo:
                payload = graph_neighbors(
                    None,
                    node_id,
                    direction=direction,
                    edge_kind=edge_kind,
                    max_rows=max_rows,
                    demo_mode=True,
                )
            else:
                db_path, error = graph_db_path_or_error()
                if error is not None:
                    return error
                payload = graph_neighbors(
                    db_path,
                    node_id,
                    direction=direction,
                    edge_kind=edge_kind,
                    max_rows=max_rows,
                    demo_mode=False,
                )
        except GraphValidationError as exc:
            return graph_error(exc.code, str(exc), demo=demo)
        except GraphStoreError as exc:
            return graph_error(exc.code, str(exc), demo=demo)
        except Exception:
            return graph_error(
                "source_error",
                "Knowledge graph store is unreadable",
                demo=demo,
            )
        return graph_response(payload, demo=demo)

    @server.tool(
        description=(
            "Run bounded, cycle-safe, hub-gated Knowledge Graph impact "
            "traversal (reverse blast radius, forward lineage, both, or "
            "shortest_path with target_node_id), enforcing strict max_nodes "
            "limits and returning confirmed incident hints."
        ),
        annotations=ToolAnnotations(**TOOL_HINTS["synapse_graph_impact"]),
    )
    @_annotated_result
    def synapse_graph_impact(
        node_id: _ToolString,
        mode: _ToolString = "reverse",
        target_node_id: _OptionalString = None,
        max_depth: _ToolInt = 3,
        max_nodes: _ToolInt = 50,
        include_hubs: _ToolBool = False,
    ) -> dict:
        demo = bool(source.is_demo)
        try:
            if demo:
                payload = graph_impact(
                    None,
                    node_id,
                    mode=mode,
                    target_node_id=target_node_id,
                    max_depth=max_depth,
                    max_nodes=max_nodes,
                    include_hubs=include_hubs,
                    demo_mode=True,
                )
            else:
                db_path, error = graph_db_path_or_error()
                if error is not None:
                    return error
                payload = graph_impact(
                    db_path,
                    node_id,
                    mode=mode,
                    target_node_id=target_node_id,
                    max_depth=max_depth,
                    max_nodes=max_nodes,
                    include_hubs=include_hubs,
                    demo_mode=False,
                )
        except GraphValidationError as exc:
            return graph_error(exc.code, str(exc), demo=demo)
        except GraphStoreError as exc:
            return graph_error(exc.code, str(exc), demo=demo)
        except Exception:
            return graph_error(
                "source_error",
                "Knowledge graph store is unreadable",
                demo=demo,
            )
        return graph_response(payload, demo=demo)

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
    from .cli import reconfigure_stdio

    reconfigure_stdio()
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

"""Behavioral tests for the Synapse MCP tool server."""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from synapse_reader import __version__
from synapse_reader.contracts import (
    SYNAPSE_DATABASE_ENV,
    SYNAPSE_GRAPH_BUILD_ENV,
    SYNAPSE_GRAPH_DB_ENV,
    SYNAPSE_LIVE_SQL_ENV,
    SYNAPSE_MEMORY_DB_ENV,
    SYNAPSE_MEMORY_WRITE_ENV,
    SYNAPSE_ODBC_DRIVER_ENV,
    SYNAPSE_OPERATIONAL_LOGS_ENV,
    SYNAPSE_PLAYBOOK_DB_ENV,
    SYNAPSE_PLAYBOOK_WRITE_ENV,
    SYNAPSE_REVEAL_SQL_ENV,
    SYNAPSE_SERVER_ENV,
    CatalogUnavailable,
    ColumnInfo,
    DatasetFreshnessRecord,
    EmittedLabelRecord,
    HarvestF5Record,
    LotAccountingRecord,
    MaterialMasterRecord,
    MemoryRevision,
    MemoryStoreError,
    Oh08SummaryRecord,
    OrderStatusRecord,
    PlanComplianceRecord,
    PtLotSummaryRecord,
    PtStockRecord,
    SapPmNotificationRecord,
    SapPmOrderRecord,
    SchemaObjectCount,
    ShoplogixDowntimeRecord,
    SourceUnavailable,
    TableSummary,
    ViewDefinition,
    live_sql_allowed,
    operational_logs_allowed,
)
from synapse_reader.demo import DemoCatalog
from synapse_reader.server import build_server

EXPECTED_TOOLS = {
    "synapse_catalog_status",
    "synapse_tables",
    "synapse_columns",
    "synapse_view_definition",
    "synapse_material_master",
    "synapse_order_status",
    "synapse_lot_trace",
    "synapse_product_360",
    "synapse_mb51_movements",
    "synapse_pt_stock",
    "synapse_rim_stock",
    "synapse_labels_lookup",
    "synapse_contract_analyze",
    "synapse_freshness_check",
    "synapse_stock_anomalies",
    "synapse_label_anomalies",
    "synapse_downtime_pm",
    "synapse_memory_search",
    "synapse_memory_record",
    "synapse_playbook_search",
    "synapse_playbook_record",
    "synapse_graph_status",
    "synapse_graph_search",
    "synapse_graph_neighbors",
    "synapse_graph_impact",
}


def call_result(server, name: str, arguments: dict | None = None):
    return asyncio.run(server.call_tool(name, arguments or {}))


def call(server, name: str, arguments: dict | None = None) -> dict:
    result = call_result(server, name, arguments)
    return json.loads(result.content[0].text)


class _ForbiddenSource:
    """Fails the test if validation touches the source."""

    is_demo = False
    server_name = "srv"
    database_name = "db"

    def live_available(self) -> bool:
        raise AssertionError("source touched before parameter validation")

    def schema_counts(self):
        raise AssertionError("source touched before parameter validation")

    def list_tables(self, **kwargs):
        raise AssertionError("source touched before parameter validation")

    def list_columns(self, **kwargs):
        raise AssertionError("source touched before parameter validation")

    def get_view_definition(self, **kwargs):
        raise AssertionError("source touched before parameter validation")


class _UnavailableSource:
    is_demo = False
    server_name = "srv"
    database_name = "db"

    def live_available(self) -> bool:
        return False

    def operational_logs_available(self) -> bool:
        return False

    def schema_counts(self):
        raise AssertionError("unavailable source must not be queried")

    def list_tables(self, **kwargs):
        raise AssertionError("unavailable source must not be queried")

    def list_columns(self, **kwargs):
        raise AssertionError("unavailable source must not be queried")

    def get_view_definition(self, **kwargs):
        raise AssertionError("unavailable source must not be queried")


class _AvailableSource:
    is_demo = False
    server_name = "live-synapse"
    database_name = "ondemand"

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def live_available(self) -> bool:
        return True

    def schema_counts(self):
        self.calls.append(("schema_counts",))
        return (SchemaObjectCount(schema="BW", table_type="VIEW", count=1),)

    def list_tables(self, **kwargs):
        self.calls.append(("list_tables", kwargs))
        items = (TableSummary(schema="BW", name="LiveTable", table_type="BASE TABLE"),)
        return items, 1, False

    def list_columns(self, **kwargs):
        self.calls.append(("list_columns", kwargs))
        columns = (
            ColumnInfo(
                position=1,
                name="col",
                data_type="int",
                max_length=None,
                precision=10,
                scale=0,
                nullable=False,
            ),
        )
        return columns, 1, False

    def get_view_definition(self, **kwargs):
        self.calls.append(("get_view_definition", kwargs))
        return ViewDefinition(
            schema=kwargs["schema"],
            name=kwargs["name"],
            table_type="VIEW",
            definition_sql="SELECT 1 FROM [BW].[LiveTable]",
        )


class _RaisingSource:
    is_demo = False
    server_name = "srv"
    database_name = "db"

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def live_available(self) -> bool:
        return True

    def schema_counts(self):
        raise self.exc

    def list_tables(self, **kwargs):
        raise self.exc

    def list_columns(self, **kwargs):
        raise self.exc

    def get_view_definition(self, **kwargs):
        raise self.exc

    def fetch_material_master(self, **kwargs):
        raise self.exc

    def fetch_oh08_summary(self, **kwargs):
        raise self.exc

    def fetch_order_status(self, **kwargs):
        raise self.exc

    def fetch_plan_compliance(self, **kwargs):
        raise self.exc

    def fetch_pt_lot_summary(self, **kwargs):
        raise self.exc

    def fetch_lot_accounting(self, **kwargs):
        raise self.exc

    def fetch_harvest_f5(self, **kwargs):
        raise self.exc

    def fetch_mb51_summary(self, **kwargs):
        raise self.exc

    def fetch_mb51_detail(self, **kwargs):
        raise self.exc

    def fetch_pt_stock(self, **kwargs):
        raise self.exc

    def fetch_rim_stock(self, **kwargs):
        raise self.exc

    def fetch_emitted_labels(self, **kwargs):
        raise self.exc

    def operational_logs_available(self):
        return True

    def fetch_dataset_freshness(self, **kwargs):
        raise self.exc

    def fetch_pt_stock_anomalies(self, **kwargs):
        raise self.exc

    def fetch_label_anomalies(self, **kwargs):
        raise self.exc

    def fetch_shoplogix_downtime(self, **kwargs):
        raise self.exc

    def fetch_sap_pm_orders(self, **kwargs):
        raise self.exc

    def fetch_sap_pm_notifications(self, **kwargs):
        raise self.exc


def test_lists_exactly_the_twenty_five_tools():
    from synapse_reader.tool_meta import TOOL_HINTS

    server = build_server(DemoCatalog())
    tools = asyncio.run(server.list_tools())
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    assert set(TOOL_HINTS) == EXPECTED_TOOLS
    assert len(tools) == 25
    for tool in tools:
        assert tool.description and tool.description.strip()
        assert tool.input_schema["type"] == "object"
        assert tool.annotations is not None
        assert (
            tool.annotations.model_dump(by_alias=True, exclude_none=True)
            == TOOL_HINTS[tool.name]
        )


def test_tool_errors_preserve_payload_and_set_is_error():
    invalid = call_result(
        build_server(_ForbiddenSource()), "synapse_tables", {"schema": "dbo"}
    )
    assert invalid.is_error is True
    assert json.loads(invalid.content[0].text) == {
        "error": "invalid_schema",
        "detail": "schema must be one of: BW, IND, IND_GOLD",
    }

    unavailable = call_result(
        build_server(_UnavailableSource(), environ={}), "synapse_tables", {}
    )
    assert unavailable.is_error is True
    assert json.loads(unavailable.content[0].text) == {
        "status": "source_unavailable",
        "error": "source_unavailable",
        "demo": False,
        "detail": (
            "Live Synapse reads are disabled or unavailable; enable "
            "SYNAPSE_LIVE_SQL or run with --demo."
        ),
    }

    refused = call_result(
        build_server(DemoCatalog()),
        "synapse_memory_record",
        {
            "case_id": "case_synapse_oh08_padding",
            "status": "pending",
            "component": "sap_material",
            "operation": "material_master_lookup",
            "error_code": "missing_oh08_match",
            "evidence_ref": "synapse:oh08:2026-12-15",
        },
    )
    assert refused.is_error is True
    assert json.loads(refused.content[0].text) == {
        "status": "source_unavailable",
        "error": "demo_read_only",
        "demo": True,
        "warning": "Incident memory writes are disabled in --demo mode.",
    }

    graph = call_result(
        build_server(DemoCatalog()), "synapse_graph_search", {"query": ""}
    )
    assert graph.is_error is True
    assert json.loads(graph.content[0].text)["status"] == "error"
    assert json.loads(graph.content[0].text)["error"] == {
        "code": "invalid_query",
        "message": "query must not be empty",
    }

    normal = call_result(build_server(DemoCatalog()), "synapse_catalog_status", {})
    assert normal.is_error is False
    assert json.loads(normal.content[0].text)["status"] == "ok"


def test_catalog_status_demo_reports_breakdown_and_env_switches():
    server = build_server(DemoCatalog(), environ={})
    payload = call(server, "synapse_catalog_status")
    assert payload["status"] == "ok"
    assert payload["mode"] == "demo"
    assert payload["demo"] is True
    assert payload["live_sql_enabled"] is False
    assert payload["reveal_sql_enabled"] is False
    assert payload["server_name"] == "demo-synapse"
    assert payload["database_name"] == "ondemand"
    assert sum(item["count"] for item in payload["schemas"]) == 8
    assert payload["warning"]

    gated = build_server(
        DemoCatalog(),
        environ={SYNAPSE_LIVE_SQL_ENV: "1", SYNAPSE_REVEAL_SQL_ENV: "true"},
    )
    payload = call(gated, "synapse_catalog_status")
    assert payload["live_sql_enabled"] is True
    assert payload["reveal_sql_enabled"] is True


def test_catalog_status_demo_reports_doctor_parity_without_leaking(tmp_path):
    memory_file = tmp_path / "memory.sqlite"
    playbook_file = tmp_path / "playbook.sqlite"
    graph_file = tmp_path / "graph.sqlite"
    for path in (memory_file, playbook_file, graph_file):
        path.write_text("", encoding="utf-8")

    server = build_server(
        DemoCatalog(),
        environ={
            SYNAPSE_LIVE_SQL_ENV: "1",
            SYNAPSE_REVEAL_SQL_ENV: "1",
            SYNAPSE_OPERATIONAL_LOGS_ENV: "1",
            SYNAPSE_MEMORY_WRITE_ENV: "1",
            SYNAPSE_PLAYBOOK_WRITE_ENV: "1",
            SYNAPSE_GRAPH_BUILD_ENV: "1",
            SYNAPSE_SERVER_ENV: "secret-host-xyz.internal",
            SYNAPSE_DATABASE_ENV: "secretdbname",
            SYNAPSE_ODBC_DRIVER_ENV: "SecretDriverName",
            SYNAPSE_MEMORY_DB_ENV: str(memory_file),
            SYNAPSE_PLAYBOOK_DB_ENV: str(playbook_file),
            SYNAPSE_GRAPH_DB_ENV: str(graph_file),
        },
    )
    payload = call(server, "synapse_catalog_status")

    assert payload["status"] == "ok"
    assert payload["mode"] == "demo"
    assert payload["demo"] is True
    assert payload["live_sql_enabled"] is True
    assert payload["reveal_sql_enabled"] is True
    assert sum(item["count"] for item in payload["schemas"]) == 8
    assert payload["version"] == __version__
    assert payload["ok"] is True
    assert payload["gates"] == {
        "SYNAPSE_LIVE_SQL": True,
        "SYNAPSE_OPERATIONAL_LOGS": True,
        "SYNAPSE_REVEAL_SQL": True,
        "SYNAPSE_MEMORY_WRITE": True,
        "SYNAPSE_PLAYBOOK_WRITE": True,
        "SYNAPSE_GRAPH_BUILD": True,
        "SYNAPSE_SERVER": True,
        "SYNAPSE_DATABASE": True,
        "SYNAPSE_ODBC_DRIVER": True,
    }
    for store in ("graph", "memory", "playbook"):
        state = payload["stores"][store]
        assert state["configured"] is True
        assert state["present"] is True
        assert state["readable"] is True
        assert ("writable" in state) is (store != "graph")
        if store != "graph":
            assert state["writable"] is True
    raw = json.dumps(payload)
    for secret in (
        str(tmp_path),
        "secret-host-xyz.internal",
        "secretdbname",
        "SecretDriverName",
    ):
        assert secret not in raw


def test_catalog_status_parity_in_unavailable_and_error_modes():
    unavailable = build_server(_UnavailableSource(), environ={})
    status = call(unavailable, "synapse_catalog_status")
    assert status["status"] == "source_unavailable"
    assert status["demo"] is False
    assert status["mode"] == "unavailable"
    assert status["schemas"] == []
    assert status["version"] == __version__
    assert status["ok"] is False
    assert status["gates"] == {
        "SYNAPSE_LIVE_SQL": False,
        "SYNAPSE_OPERATIONAL_LOGS": False,
        "SYNAPSE_REVEAL_SQL": False,
        "SYNAPSE_MEMORY_WRITE": False,
        "SYNAPSE_PLAYBOOK_WRITE": False,
        "SYNAPSE_GRAPH_BUILD": False,
        "SYNAPSE_SERVER": False,
        "SYNAPSE_DATABASE": False,
        "SYNAPSE_ODBC_DRIVER": False,
    }
    for store in ("graph", "memory", "playbook"):
        state = status["stores"][store]
        assert state["configured"] is False
        assert state["present"] is False
        assert state["readable"] is False

    failing = build_server(
        _RaisingSource(CatalogUnavailable("SECRET-CATALOG-TEXT")),
        environ={SYNAPSE_LIVE_SQL_ENV: "1"},
    )
    error = call(failing, "synapse_catalog_status")
    assert error["status"] == "source_error"
    assert error["error"] == "source_error"
    assert error["demo"] is False
    assert error["detail"] == "Catalog read failed."
    assert error["version"] == __version__
    assert error["ok"] is False
    assert error["gates"]["SYNAPSE_LIVE_SQL"] is True
    assert error["stores"]["memory"]["configured"] is False
    raw = json.dumps(error)
    assert "SECRET" not in raw


def test_tables_demo_lists_filters_and_pages_with_exact_boundaries():
    server = build_server(DemoCatalog())
    payload = call(server, "synapse_tables", {"page": 1, "page_size": 50})
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["total"] == 8
    assert payload["returned"] == 8
    assert payload["has_more"] is False

    filtered = call(
        server,
        "synapse_tables",
        {"schema": "bw", "query": "Stock", "table_type": "view", "page": 1, "page_size": 10},
    )
    assert filtered["schema"] == "BW"
    assert filtered["table_type"] == "VIEW"
    assert filtered["query"] == "Stock"
    assert filtered["total"] == 1
    assert [item["name"] for item in filtered["items"]] == ["vStock_PT_Acuicola_OH20"]

    boundary = call(server, "synapse_tables", {"page": 2, "page_size": 4})
    assert boundary["returned"] == 4
    assert boundary["has_more"] is False
    past = call(server, "synapse_tables", {"page": 3, "page_size": 4})
    assert past["items"] == []
    assert past["has_more"] is False

    hyphen = call(server, "synapse_tables", {"query": "OH08-1"})
    assert [item["full_name"] for item in hyphen["items"]] == [
        "BW.ListaMateriales_OH08-1"
    ]


def test_tables_rejects_invalid_parameters_before_touching_source():
    server = build_server(_ForbiddenSource())
    cases = [
        ({"schema": "dbo"}, "invalid_schema"),
        ({"schema": "BW\x00"}, "invalid_schema"),
        ({"query": "x\x00y"}, "invalid_query"),
        ({"query": "x" * 121}, "invalid_query"),
        ({"table_type": "TABLE"}, "invalid_table_type"),
        ({"page": 0}, "invalid_pagination"),
        ({"page": True}, "invalid_pagination"),
        ({"page": False}, "invalid_pagination"),
        ({"page_size": 101}, "invalid_pagination"),
        ({"page_size": True}, "invalid_pagination"),
    ]
    for arguments, expected_code in cases:
        payload = call(server, "synapse_tables", arguments)
        assert payload == {"error": expected_code, "detail": payload["detail"]}
        assert payload["detail"]


def test_columns_demo_pages_columns_and_rejects_missing_tables():
    server = build_server(DemoCatalog())
    payload = call(
        server,
        "synapse_columns",
        {"schema": "BW", "table": "ListaMateriales_OH08-1", "page": 1, "page_size": 2},
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["schema"] == "BW"
    assert payload["table"] == "ListaMateriales_OH08-1"
    assert payload["returned"] == 2
    assert payload["has_more"] is True

    vmb = call(
        server,
        "synapse_columns",
        {"schema": "ind", "table": "vMB51", "page": 1, "page_size": 100},
    )
    assert vmb["schema"] == "IND"
    assert any(column["name"] == "id_usuario" for column in vmb["columns"])

    missing = call(
        server,
        "synapse_columns",
        {"schema": "BW", "table": "DoesNotExist", "page": 1, "page_size": 10},
    )
    assert missing["error"] == "table_not_found"


def test_columns_rejects_injection_and_invalid_pagination_before_source():
    server = build_server(_ForbiddenSource())
    cases = [
        ({"table": "ListaMateriales;DROP TABLE x"}, "invalid_table"),
        ({"table": "ListaMateriales_OH08-1' --"}, "invalid_table"),
        ({"table": "A" * 129}, "invalid_table"),
        ({"table": "Valid\x00"}, "invalid_table"),
        ({"table": "Valid", "schema": "dbo"}, "invalid_schema"),
        ({"table": "Valid", "page": True}, "invalid_pagination"),
        ({"table": "Valid", "page_size": 101}, "invalid_pagination"),
    ]
    for arguments, expected_code in cases:
        payload = call(server, "synapse_columns", arguments)
        assert payload == {"error": expected_code, "detail": payload["detail"]}


def test_view_definition_demo_hides_sql_by_default_and_ignores_comment_literals():
    server = build_server(DemoCatalog(), environ={})
    payload = call(
        server,
        "synapse_view_definition",
        {"schema": "BW", "name": "vStock_PT_Acuicola_OH20"},
    )
    assert payload["status"] == "ok"
    assert payload["sql_detected"] is True
    assert payload["referenced_objects"] == ["BW.Stock_PT_Acuicola_OH20"]
    assert payload["sql_revealed"] is False
    assert "definition_sql" not in payload
    assert "SELECT" not in json.dumps(payload)
    assert "FakeCommentTable" not in json.dumps(payload)

    view = call(
        server,
        "synapse_view_definition",
        {"schema": "IND", "name": "vListaMateriales_OH08"},
    )
    assert view["referenced_objects"] == ["BW.ListaMateriales_OH08-1"]


def test_view_definition_requires_both_include_sql_and_reveal_env():
    redacted_server = build_server(DemoCatalog(), environ={})
    redacted = call(
        redacted_server,
        "synapse_view_definition",
        {"schema": "BW", "name": "vStock_PT_Acuicola_OH20", "include_sql": True},
    )
    assert redacted["sql_revealed"] is False
    assert redacted["sql_redacted"] is True
    assert redacted["sql_reveal_env"] == SYNAPSE_REVEAL_SQL_ENV
    assert "definition_sql" not in redacted
    assert "SELECT" not in json.dumps(redacted)

    no_request_server = build_server(
        DemoCatalog(), environ={SYNAPSE_REVEAL_SQL_ENV: "1"}
    )
    not_requested = call(
        no_request_server,
        "synapse_view_definition",
        {"schema": "BW", "name": "vStock_PT_Acuicola_OH20", "include_sql": False},
    )
    assert "definition_sql" not in not_requested

    revealed = call(
        no_request_server,
        "synapse_view_definition",
        {"schema": "BW", "name": "vStock_PT_Acuicola_OH20", "include_sql": True},
    )
    assert revealed["sql_revealed"] is True
    assert revealed["sql_redacted"] is False
    assert "BW.FakeCommentTable" in revealed["definition_sql"]
    assert "IND.FakeLiteralTable" in revealed["definition_sql"]
    assert revealed["referenced_objects"] == ["BW.Stock_PT_Acuicola_OH20"]

    base = call(
        no_request_server,
        "synapse_view_definition",
        {"schema": "BW", "name": "InformeStockRIM_OH13", "include_sql": True},
    )
    assert base["sql_detected"] is False
    assert "definition_sql" not in base

    missing = call(
        server_builder := build_server(DemoCatalog()),
        "synapse_view_definition",
        {"schema": "BW", "name": "Missing", "include_sql": False},
    )
    assert server_builder is not None
    assert missing["error"] == "view_not_found"


def test_view_definition_rejects_invalid_parameters_before_source():
    server = build_server(_ForbiddenSource())
    cases = [
        ({"name": "vValid;DROP"}, "invalid_name"),
        ({"name": ""}, "invalid_name"),
        ({"name": "vValid", "schema": "dbo"}, "invalid_schema"),
        ({"name": "vValid", "include_sql": "true"}, "invalid_include_sql"),
        ({"name": "vValid", "include_sql": 1}, "invalid_include_sql"),
        ({"name": "vValid", "include_sql": None}, "invalid_include_sql"),
    ]
    for arguments, expected_code in cases:
        payload = call(server, "synapse_view_definition", arguments)
        assert payload == {"error": expected_code, "detail": payload["detail"]}


def test_non_demo_unavailable_source_never_falls_back_to_demo():
    server = build_server(_UnavailableSource(), environ={})

    status = call(server, "synapse_catalog_status")
    assert status["status"] == "source_unavailable"
    assert status["demo"] is False
    assert status["schemas"] == []
    assert status["mode"] == "unavailable"

    tables = call(server, "synapse_tables", {"page": 1, "page_size": 10})
    assert tables["status"] == "source_unavailable"
    assert tables["demo"] is False
    assert tables["error"] == "source_unavailable"

    columns = call(
        server,
        "synapse_columns",
        {"schema": "BW", "table": "ListaMateriales_OH08-1"},
    )
    assert columns["status"] == "source_unavailable"
    assert columns["demo"] is False

    view = call(
        server,
        "synapse_view_definition",
        {"schema": "BW", "name": "vStock_PT_Acuicola_OH20"},
    )
    assert view["status"] == "source_unavailable"
    assert view["demo"] is False


def test_non_demo_available_source_serves_live_metadata():
    source = _AvailableSource()
    server = build_server(source, environ={SYNAPSE_LIVE_SQL_ENV: "1"})
    status = call(server, "synapse_catalog_status")
    assert status["status"] == "ok"
    assert status["mode"] == "live"
    assert status["demo"] is False
    assert status["live_sql_enabled"] is True
    assert status["server_name"] == "synapse-ondemand"
    assert "live-synapse" not in str(status)

    tables = call(server, "synapse_tables", {"schema": "BW", "page": 1, "page_size": 10})
    assert tables["demo"] is False
    assert tables["items"][0]["full_name"] == "BW.LiveTable"
    assert ("list_tables", {
        "schema": "BW",
        "query": None,
        "table_type": "ALL",
        "page": 1,
        "page_size": 10,
    }) in source.calls

    columns = call(
        server, "synapse_columns", {"schema": "BW", "table": "LiveTable", "page": 1, "page_size": 5}
    )
    assert columns["demo"] is False
    assert columns["columns"][0]["name"] == "col"

    view = call(
        server,
        "synapse_view_definition",
        {"schema": "BW", "name": "LiveView", "include_sql": False},
    )
    assert view["demo"] is False
    assert view["referenced_objects"] == ["BW.LiveTable"]


@pytest.mark.parametrize(
    ("exc", "expected_error"),
    [
        (TimeoutError("SECRET-TIMEOUT-TEXT"), "source_timeout"),
        (SourceUnavailable("SECRET-SOURCE-TEXT"), "source_unavailable"),
        (CatalogUnavailable("SECRET-CATALOG-TEXT"), "source_error"),
        (RuntimeError("SECRET-RUNTIME-TEXT"), "source_error"),
    ],
)
def test_source_failures_are_classified_without_leaking_exception_text(exc, expected_error):
    server = build_server(_RaisingSource(exc))

    status = call(server, "synapse_catalog_status")
    payloads = [status]

    tables = call(server, "synapse_tables")
    payloads.append(tables)
    columns = call(
        server,
        "synapse_columns",
        {"schema": "BW", "table": "ListaMateriales_OH08-1"},
    )
    payloads.append(columns)
    view = call(
        server,
        "synapse_view_definition",
        {"schema": "BW", "name": "vStock_PT_Acuicola_OH20"},
    )
    payloads.append(view)

    for payload in payloads:
        assert payload["error"] == expected_error
        encoded = json.dumps(payload)
        assert "SECRET" not in encoded
        assert "Traceback" not in encoded

    if expected_error == "source_unavailable":
        assert status["status"] == "source_unavailable"
        assert status["demo"] is False
        assert tables["status"] == "source_unavailable"
        assert tables["demo"] is False

    if expected_error == "source_error":
        assert payloads[0]["detail"] == "Catalog read failed."


@pytest.mark.parametrize("page", ["1", 1.0, None, True, False, 0, 1001])
def test_invalid_page_types_reach_domain(page):
    result = call(build_server(DemoCatalog()), "synapse_tables", {"page": page})
    assert result["error"] == "invalid_pagination" and result["detail"]


@pytest.mark.parametrize("tool,args,code", [
    ("synapse_columns", {"table": None}, "invalid_table"),
    ("synapse_columns", {"table": "T", "schema": None}, "invalid_schema"),
    ("synapse_view_definition", {"name": None}, "invalid_name"),
    ("synapse_tables", {"query": 1}, "invalid_query"),
    ("synapse_tables", {"table_type": None}, "invalid_table_type"),
])
def test_string_errors_reach_domain(tool, args, code):
    assert call(build_server(DemoCatalog()), tool, args)["error"] == code


class _TraceForbiddenSource:
    """Fails the test if S1 validation touches the source before rejecting."""

    is_demo = False
    server_name = "srv"
    database_name = "db"

    def __raise(self):
        raise AssertionError("source touched before parameter validation")

    def live_available(self):
        self.__raise()

    def fetch_material_master(self, **kwargs):
        self.__raise()

    def fetch_oh08_summary(self, **kwargs):
        self.__raise()

    def fetch_order_status(self, **kwargs):
        self.__raise()

    def fetch_plan_compliance(self, **kwargs):
        self.__raise()

    def fetch_pt_lot_summary(self, **kwargs):
        self.__raise()

    def fetch_lot_accounting(self, **kwargs):
        self.__raise()

    def fetch_harvest_f5(self, **kwargs):
        self.__raise()


class _TraceAvailableSource:
    is_demo = False
    server_name = "live-synapse"
    database_name = "ondemand"

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def live_available(self) -> bool:
        return True

    def fetch_material_master(self, *, material_ids):
        self.calls.append(("fetch_material_master", {"material_ids": material_ids}))
        return (
            MaterialMasterRecord(
                requested_material=material_ids[0],
                material_id=material_ids[0],
                innova_code="INN-1",
                innova_v1="V1-1",
            ),
        )

    def fetch_oh08_summary(self, *, material_ids, window_start, window_end):
        self.calls.append(
            (
                "fetch_oh08_summary",
                {
                    "material_ids": material_ids,
                    "window_start": window_start,
                    "window_end": window_end,
                },
            )
        )
        return (
            Oh08SummaryRecord(material_id=material_ids[0], movement_count=1),
        )

    def fetch_order_status(self, **kwargs):
        self.calls.append(("fetch_order_status", kwargs))
        return (
            (
                OrderStatusRecord(
                    order_number=kwargs.get("order_number") or "40001234",
                    status="OPEN",
                    budget=10.0,
                    actual=5.0,
                ),
            ),
            False,
        )

    def fetch_plan_compliance(self, **kwargs):
        self.calls.append(("fetch_plan_compliance", kwargs))
        return (
            (
                PlanComplianceRecord(
                    order_number=kwargs.get("order_number"),
                    material_id=kwargs.get("material_id"),
                    plan_kg=10.0,
                    real_kg=5.0,
                ),
            ),
            False,
        )

    def fetch_pt_lot_summary(self, **kwargs):
        self.calls.append(("fetch_pt_lot_summary", kwargs))
        return (
            (
                PtLotSummaryRecord(
                    lot="LOT-1",
                    material_id=kwargs.get("material_id"),
                    total_label_weight=10.0,
                    total_cases=1.0,
                ),
            ),
            False,
        )

    def fetch_lot_accounting(self, *, lot, window_start=None, window_end=None,
                             max_rows=50):
        self.calls.append((
            "fetch_lot_accounting",
            {
                "lot": lot,
                "window_start": window_start,
                "window_end": window_end,
                "max_rows": max_rows,
            },
        ))
        return ((LotAccountingRecord(lot=lot, kilos=10.0, cases=1.0),), False)

    def fetch_harvest_f5(self, *, lot, window_start=None, window_end=None,
                         max_rows=50):
        self.calls.append((
            "fetch_harvest_f5",
            {
                "lot": lot,
                "window_start": window_start,
                "window_end": window_end,
                "max_rows": max_rows,
            },
        ))
        return (
            (HarvestF5Record(record_id=1, lot_traceable=lot, cert_ggn="GGN-1"),),
            False,
        )


def test_material_master_tool_demo_covers_clean_drift_and_unknown_fixtures():
    server = build_server(DemoCatalog())
    clean = call(
        server,
        "synapse_material_master",
        {"material_ids": ["000000000010012345"],
         "window_start": "2026-01-01", "window_end": "2026-04-01"},
    )
    assert clean["status"] == "ok"
    assert clean["demo"] is True
    assert clean["totals"] == {
        "requested": 1,
        "matched_master": 1,
        "matched_oh08": 1,
        "with_findings": 0,
    }
    assert clean["materials"][0]["material_id"] == "10012345"
    assert clean["materials"][0]["findings"] == []
    assert clean["warning"]

    drift = call(server, "synapse_material_master", {"material_ids": "10099999",
         "window_start": "2026-01-01", "window_end": "2026-04-01"})
    assert drift["materials"][0]["findings"] == [
        "missing_innova_mapping",
        "sernapesca_mismatch",
        "standard_mismatch",
    ]

    unknown = call(server, "synapse_material_master", {"material_ids": ["10000000"]})
    assert unknown["status"] == "no_matching_evidence"
    assert unknown["materials"][0]["findings"] == [
        "missing_in_master",
        "missing_in_oh08",
    ]

    without_oh08 = call(
        server,
        "synapse_material_master",
        {"material_ids": "10012345", "include_oh08": False},
    )
    assert "missing_in_oh08" not in without_oh08["materials"][0]["findings"]


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({"material_ids": None}, "invalid_material_id"),
        ({"material_ids": True}, "invalid_material_id"),
        ({"material_ids": 10012345}, "invalid_material_id"),
        ({"material_ids": "0000"}, "invalid_material_id"),
        ({"material_ids": [str(i) for i in range(1, 38)]}, "invalid_material_id"),
        ({"material_ids": "10012345", "include_oh08": "true"}, "invalid_include_oh08"),
        ({"material_ids": "10012345", "include_oh08": 1}, "invalid_include_oh08"),
        ({"material_ids": "10012345", "include_oh08": None}, "invalid_include_oh08"),
        ({"material_ids": "10012345", "window_start": "2026-01-01"}, "invalid_window"),
        (
            {
                "material_ids": "10012345",
                "window_start": "2026-01-01",
                "window_end": "2026-02-30",
            },
            "invalid_date",
        ),
        (
            {
                "material_ids": "10012345",
                "window_start": "2026-01-01",
                "window_end": "2027-02-01",
            },
            "invalid_window",
        ),
    ],
)
def test_material_master_rejects_invalid_inputs_before_source(arguments, expected_code):
    payload = call(
        build_server(_TraceForbiddenSource()), "synapse_material_master", arguments
    )
    assert payload == {"error": expected_code, "detail": payload["detail"]}
    assert payload["detail"]


def test_order_status_tool_demo_summarizes_and_enforces_cost_guards():
    server = build_server(DemoCatalog())
    payload = call(server, "synapse_order_status", {"order_number": "40001234"})
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["total_budget"] == 1000.0
    assert payload["total_actual"] == 250.0
    assert payload["summary_by_status"]["OPEN"]["count"] == 1
    assert payload["total_plan_kg"] == 1000.0
    assert payload["total_real_kg"] == 920.0
    assert payload["compliance_pct"] == 92.0
    assert payload["filters"]["order_number"] == "40001234"
    assert payload["warning"]

    by_material = call(
        server,
        "synapse_order_status",
        {"material_id": "000000000010012345", "plant": "a060"},
    )
    assert by_material["status"] == "ok"
    assert by_material["filters"]["material_id"] == "10012345"
    assert by_material["filters"]["plant"] == "A060"

    truncated = call(
        server,
        "synapse_order_status",
        {"order_number": "40001234", "max_rows": 50},
    )
    assert truncated["truncated"] is False


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({}, "unbounded_query"),
        ({"plant": "A060"}, "unbounded_query"),
        ({"order_number": "40001234", "window_start": "2026-01-01"}, "invalid_window"),
        (
            {
                "order_number": "40001234",
                "window_start": "2026-01-01",
                "window_end": "2026-04-02",
            },
            "invalid_window",
        ),
        ({"order_number": "--"}, "invalid_order_number"),
        ({"order_number": "40001234", "plant": "A-060"}, "invalid_plant"),
        ({"order_number": "40001234", "material_id": "0000"}, "invalid_material_id"),
        (
            {"order_number": "40001234", "include_plan_compliance": "true"},
            "invalid_include_plan_compliance",
        ),
        (
            {"order_number": "40001234", "include_plan_compliance": 1},
            "invalid_include_plan_compliance",
        ),
        ({"order_number": "40001234", "max_rows": "5"}, "invalid_limit"),
        ({"order_number": "40001234", "max_rows": 5.0}, "invalid_limit"),
        ({"order_number": "40001234", "max_rows": True}, "invalid_limit"),
        ({"order_number": "40001234", "max_rows": False}, "invalid_limit"),
        ({"order_number": "40001234", "max_rows": None}, "invalid_limit"),
        ({"order_number": "40001234", "max_rows": 0}, "invalid_limit"),
        ({"order_number": "40001234", "max_rows": 101}, "invalid_limit"),
    ],
)
def test_order_status_rejects_invalid_inputs_before_source(arguments, expected_code):
    payload = call(build_server(_TraceForbiddenSource()), "synapse_order_status", arguments)
    assert payload == {"error": expected_code, "detail": payload["detail"]}


def test_lot_trace_tool_demo_and_validation():
    server = build_server(DemoCatalog())
    window = {"window_start": "2026-01-01", "window_end": "2026-02-01"}
    payload = call(
        server, "synapse_lot_trace", {"lot": "LOT-2026-001", **window}
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["lot"] == "LOT-2026-001"
    assert payload["window_start"] == "2026-01-01"
    assert payload["window_end"] == "2026-02-01"
    assert payload["findings"] == []
    assert payload["pt_total_kilos"] == 1200.0
    assert payload["accounting_total_kilos"] == 1200.0
    assert payload["certifications"]["ggn"] == ["GGN-DEMO-1"]
    assert payload["warning"]

    without_f5 = call(
        server,
        "synapse_lot_trace",
        {"lot": "LOT-2026-001", "include_harvest_f5": False, **window},
    )
    assert without_f5["harvest_f5_records"] == []
    assert "missing_harvest_f5_evidence" not in without_f5["findings"]


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({"lot": None}, "invalid_lot"),
        ({"lot": 1}, "invalid_lot"),
        ({"lot": "--"}, "invalid_lot"),
        ({"lot": "LOT..1"}, "invalid_lot"),
        ({"lot": "x" * 41}, "invalid_lot"),
        ({"lot": "LOT-2026-001"}, "invalid_window"),
        ({"lot": "LOT-2026-001", "window_start": "2026-01-01"}, "invalid_window"),
        ({"lot": "LOT-2026-001", "window_end": "2026-02-01"}, "invalid_window"),
        (
            {
                "lot": "LOT-2026-001",
                "window_start": "2026-01-01",
                "window_end": "2026-07-01",
            },
            "invalid_window",
        ),
        (
            {
                "lot": "LOT-2026-001",
                "window_start": "2026-02-01",
                "window_end": "2026-01-01",
            },
            "invalid_window",
        ),
        (
            {
                "lot": "LOT-2026-001",
                "window_start": "2026-02-30",
                "window_end": "2026-03-01",
            },
            "invalid_date",
        ),
        ({"lot": "LOT-2026-001", "include_harvest_f5": "true"}, "invalid_include_harvest_f5"),
        ({"lot": "LOT-2026-001", "include_harvest_f5": None}, "invalid_include_harvest_f5"),
        ({"lot": "LOT-2026-001", "max_rows": "5"}, "invalid_limit"),
        ({"lot": "LOT-2026-001", "max_rows": True}, "invalid_limit"),
        ({"lot": "LOT-2026-001", "max_rows": 0}, "invalid_limit"),
        ({"lot": "LOT-2026-001", "max_rows": 101}, "invalid_limit"),
    ],
)
def test_lot_trace_rejects_invalid_inputs_before_source(arguments, expected_code):
    payload = call(build_server(_TraceForbiddenSource()), "synapse_lot_trace", arguments)
    assert payload == {"error": expected_code, "detail": payload["detail"]}


def test_product_360_tool_demo_and_validation():
    server = build_server(DemoCatalog())
    payload = call(server, "synapse_product_360", {"material_id": "000000000010012345",
         "window_start": "2026-01-01", "window_end": "2026-04-01"})
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["material_id"] == "10012345"
    assert payload["partial"] is False
    assert payload["missing_sources"] == []
    assert payload["findings"] == []
    assert payload["window_start"]
    assert payload["window_end"]
    assert payload["warning"]

    unknown = call(server, "synapse_product_360", {"material_id": "10000000"})
    assert unknown["status"] == "no_matching_evidence"
    assert unknown["partial"] is True
    assert unknown["missing_sources"] == [
        "master",
        "oh08",
        "pt_production",
        "plan_compliance",
    ]


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({"material_id": None}, "invalid_material_id"),
        ({"material_id": 10012345}, "invalid_material_id"),
        ({"material_id": "0000"}, "invalid_material_id"),
        ({"material_id": "10012345", "window_start": "2026-01-01"}, "invalid_window"),
    ],
)
def test_product_360_rejects_invalid_inputs_before_source(arguments, expected_code):
    payload = call(build_server(_TraceForbiddenSource()), "synapse_product_360", arguments)
    assert payload == {"error": expected_code, "detail": payload["detail"]}


def test_s1_tools_unavailable_source_returns_source_unavailable_without_demo_fallback():
    server = build_server(_UnavailableSource(), environ={})
    payloads = [
        call(server, "synapse_material_master", {"material_ids": "10012345"}),
        call(server, "synapse_order_status", {"order_number": "40001234"}),
        call(server, "synapse_lot_trace", {
            "lot": "LOT-2026-001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        }),
        call(server, "synapse_product_360", {"material_id": "10012345"}),
    ]
    for payload in payloads:
        assert payload["status"] == "source_unavailable"
        assert payload["error"] == "source_unavailable"
        assert payload["demo"] is False


def test_s1_tools_live_available_source_receives_canonical_arguments():
    source = _TraceAvailableSource()
    server = build_server(source, environ={SYNAPSE_LIVE_SQL_ENV: "1"})

    master = call(
        server,
        "synapse_material_master",
        {"material_ids": "000000000010012345"},
    )
    assert master["demo"] is False
    assert ("fetch_material_master", {"material_ids": ("10012345",)}) in source.calls
    assert (
        "fetch_oh08_summary",
        {
            "material_ids": ("10012345",),
            "window_start": master["window_start"],
            "window_end": master["window_end"],
        },
    ) in source.calls

    orders = call(
        server,
        "synapse_order_status",
        {
            "material_id": "000000000010012345",
            "plant": "a060",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "include_plan_compliance": True,
            "max_rows": 10,
        },
    )
    assert orders["demo"] is False
    assert (
        "fetch_order_status",
        {
            "order_number": None,
            "material_id": "10012345",
            "plant": "A060",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "max_rows": 10,
        },
    ) in source.calls
    assert (
        "fetch_plan_compliance",
        {
            "order_number": None,
            "material_id": "10012345",
            "plant": "A060",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "max_rows": 10,
        },
    ) in source.calls

    trace = call(
        server,
        "synapse_lot_trace",
        {
            "lot": "LOT-2026-001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "include_harvest_f5": True,
            "max_rows": 5,
        },
    )
    assert trace["demo"] is False
    assert trace["window_start"] == "2026-01-01"
    assert trace["window_end"] == "2026-02-01"
    assert (
        "fetch_pt_lot_summary",
        {
            "lot": "LOT-2026-001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "max_rows": 5,
        },
    ) in source.calls
    assert (
        "fetch_lot_accounting",
        {
            "lot": "LOT-2026-001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "max_rows": 5,
        },
    ) in source.calls
    assert (
        "fetch_harvest_f5",
        {
            "lot": "LOT-2026-001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "max_rows": 5,
        },
    ) in source.calls

    dossier = call(server, "synapse_product_360", {"material_id": "10012345"})
    assert dossier["demo"] is False
    assert any(
        name == "fetch_pt_lot_summary"
        and kwargs.get("material_id") == "10012345"
        and kwargs.get("max_rows") == 50
        for name, kwargs in source.calls
    )
    assert any(
        name == "fetch_plan_compliance"
        and kwargs.get("material_id") == "10012345"
        and kwargs.get("max_rows") == 50
        for name, kwargs in source.calls
    )


@pytest.mark.parametrize(
    ("exc", "expected_error"),
    [
        (TimeoutError("SECRET-TIMEOUT-TEXT"), "source_timeout"),
        (SourceUnavailable("SECRET-SOURCE-TEXT"), "source_unavailable"),
        (CatalogUnavailable("SECRET-CATALOG-TEXT"), "source_error"),
        (RuntimeError("SECRET-RUNTIME-TEXT"), "source_error"),
    ],
)
def test_s1_tools_source_failures_are_classified_without_leaking_text(
    exc, expected_error
):
    server = build_server(_RaisingSource(exc))
    payloads = [
        call(server, "synapse_material_master", {"material_ids": "10012345"}),
        call(server, "synapse_order_status", {"order_number": "40001234"}),
        call(server, "synapse_lot_trace", {
            "lot": "LOT-2026-001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        }),
        call(server, "synapse_product_360", {"material_id": "10012345"}),
    ]
    for payload in payloads:
        assert payload["error"] == expected_error
        encoded = json.dumps(payload)
        assert "SECRET" not in encoded
        assert "Traceback" not in encoded


def test_product_window_before_source_and_default():
    from datetime import date

    result = call(build_server(_TraceForbiddenSource()), "synapse_product_360",
                  dict(material_id="42", window_start="2026-01-01", window_end="2026-04-02"))
    assert result["error"] == "invalid_window"
    result = call(build_server(DemoCatalog()), "synapse_product_360", {"material_id": "42"})
    assert (date.fromisoformat(result["window_end"]) - date.fromisoformat(result["window_start"])).days == 90


def test_product_partial_despite_all_sources_present():
    class Partial(_TraceAvailableSource):
        def fetch_pt_lot_summary(self, **kwargs):
            return super().fetch_pt_lot_summary(**kwargs)[0], True

        def fetch_plan_compliance(self, **kwargs):
            return super().fetch_plan_compliance(**kwargs)[0], True

    server = build_server(Partial(), environ={SYNAPSE_LIVE_SQL_ENV: "1"})
    result = call(server, "synapse_product_360", {"material_id": "42"})
    assert not result["missing_sources"] and result["partial"] and result["truncated"]
    for key in ("pt_production", "plan_compliance"):
        assert result[key]["truncated"] and key + "_truncated" in result["findings"]
    order = call(server, "synapse_order_status", {"material_id": "42"})
    assert order["plan_truncated"] and order["compliance_pct"] is None

class _S2AvailableSource:
    is_demo = False
    server_name = "live-synapse"
    database_name = "ondemand"

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def live_available(self) -> bool:
        return True

    def fetch_mb51_summary(self, **kwargs):
        from synapse_reader.contracts import Mb51SummaryRecord

        self.calls.append(("fetch_mb51_summary", kwargs))
        return (
            (
                Mb51SummaryRecord(
                    material_id="10012345",
                    movement_type="101",
                    base_uom="KG",
                    movement_count=1,
                    total_base_quantity=10.0,
                ),
            ),
            False,
        )

    def fetch_mb51_detail(self, **kwargs):
        from synapse_reader.contracts import Mb51MovementRecord

        self.calls.append(("fetch_mb51_detail", kwargs))
        return (
            (
                Mb51MovementRecord(
                    document_id="50000001",
                    movement_type="261",
                    material_id="10012345",
                    base_quantity=-5.0,
                    base_uom="KG",
                ),
            ),
            False,
        )

    def fetch_pt_stock(self, **kwargs):
        from synapse_reader.contracts import PtStockRecord

        self.calls.append(("fetch_pt_stock", kwargs))
        return (
            (
                PtStockRecord(
                    material_id="10012345",
                    base_uom="KG",
                    total_stock=10.0,
                    free_stock=10.0,
                ),
            ),
            False,
        )

    def fetch_rim_stock(self, **kwargs):
        from synapse_reader.contracts import RimStockRecord

        self.calls.append(("fetch_rim_stock", kwargs))
        return (
            (
                RimStockRecord(
                    plant="A060",
                    calmonth="202601",
                    material_id="10012345",
                    base_uom="KG",
                    free_stock=10.0,
                    transit_stock=1.0,
                ),
            ),
            False,
        )

    def fetch_emitted_labels(self, **kwargs):
        from synapse_reader.contracts import EmittedLabelRecord

        self.calls.append(("fetch_emitted_labels", kwargs))
        return (
            (
                EmittedLabelRecord(
                    label_number="LBL-1",
                    plant="A060",
                    status="EMITTED",
                    material_id="10012345",
                    net_weight_kg=10.0,
                ),
            ),
            False,
        )


def test_tool_list_contains_twenty_five_tools():
    tools = asyncio.run(build_server(DemoCatalog()).list_tools())
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    assert len(tools) == 25


def test_mb51_tool_demo_summary_detail_hides_id_usuario_and_enforces_cost_guards():
    server = build_server(DemoCatalog())
    summary = call(server, "synapse_mb51_movements", {
        "window_start": "2026-01-01", "window_end": "2026-02-01",
        "plant": "a060", "mode": "summary",
    })
    assert summary["status"] == "ok"
    assert summary["demo"] is True
    assert summary["mode"] == "summary"
    assert summary["filters"]["plant"] == "A060"
    assert summary["summary_by_movement_type"]
    assert "results_truncated" not in summary["findings"]
    assert "id_usuario" not in json.dumps(summary)

    detail = call(server, "synapse_mb51_movements", {
        "window_start": "2026-01-15", "window_end": "2026-02-15",
        "material_id": "00010012345", "mode": "detail", "view_scope": "consumptions",
        "storage_location": "bod-01", "movement_type": "261",
        "order_number": "40001234", "reservation_id": "RES-1001", "max_rows": 1,
    })
    assert detail["status"] == "ok"
    assert detail["mode"] == "detail"
    assert detail["view_scope"] == "consumptions"
    assert detail["filters"]["material_id"] == "10012345"
    assert detail["filters"]["storage_location"] == "BOD-01"
    assert detail["filters"]["movement_type"] == "261"
    assert detail["truncated"] is True
    assert "results_truncated" in detail["findings"]
    assert "id_usuario" not in json.dumps(detail)

    empty = call(server, "synapse_mb51_movements", {
        "window_start": "2026-01-01", "window_end": "2026-02-01",
        "material_id": "10000000",
    })
    assert empty["status"] == "no_matching_evidence"


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({"window_start": None, "window_end": None}, "invalid_window"),
        ({"window_start": "2026-01-01", "window_end": None}, "invalid_window"),
        ({"window_start": "2026-01-01", "window_end": "2026-02-01"}, "unbounded_query"),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-02",
             "material_id": "10012345", "mode": "detail"},
            "invalid_window",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-04-02",
             "material_id": "10012345", "mode": "summary"},
            "invalid_window",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-01",
             "material_id": "10012345", "mode": "brief"},
            "invalid_mode",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-01",
             "material_id": "10012345", "view_scope": "other"},
            "invalid_view_scope",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-01",
             "material_id": "10012345", "storage_location": "BOD--1"},
            "invalid_storage_location",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-01",
             "material_id": "10012345", "movement_type": "10-1"},
            "invalid_movement_type",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-01",
             "material_id": "10012345", "reservation_id": "RES--1"},
            "invalid_reservation_id",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-01",
             "material_id": "10012345", "max_rows": True},
            "invalid_limit",
        ),
    ],
)
def test_mb51_rejects_invalid_inputs_before_source(arguments, expected_code):
    payload = call(build_server(_TraceForbiddenSource()), "synapse_mb51_movements", arguments)
    assert payload == {"error": expected_code, "detail": payload["detail"]}


def test_pt_stock_tool_demo_validation_and_unavailable_gate():
    server = build_server(DemoCatalog())
    payload = call(server, "synapse_pt_stock", {
        "material_id": "00010012345", "lot": "LOT-2026-001", "plant": "a060",
        "storage_location": "bod-01", "snapshot_date": "2026-01-15",
    })
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["filters"]["material_id"] == "10012345"
    assert payload["mixed_uom"] is False
    assert payload["total_stock"] == 1200.0
    assert payload["blocked_stock"] == 20.0
    assert "blocked_stock_present" in payload["findings"]
    assert "inspection_stock_present" in payload["findings"]

    by_plant = call(server, "synapse_pt_stock", {"plant": "a060"})
    assert by_plant["status"] == "ok"

    cases = [
        ({}, "unbounded_query"),
        ({"snapshot_date": "2026-01-15"}, "unbounded_query"),
        ({"material_id": "10012345", "snapshot_date": "2026-02-30"}, "invalid_date"),
        ({"material_id": "10012345", "snapshot_date": "2026-1-1"}, "invalid_date"),
        ({"material_id": "10012345", "max_rows": "5"}, "invalid_limit"),
        ({"material_id": "10012345", "storage_location": "BOD 1"}, "invalid_storage_location"),
    ]
    forbidden = build_server(_TraceForbiddenSource())
    for arguments, expected_code in cases:
        result = call(forbidden, "synapse_pt_stock", arguments)
        assert result == {"error": expected_code, "detail": result["detail"]}

    unavailable = call(
        build_server(_UnavailableSource(), environ={}), "synapse_pt_stock",
        {"material_id": "10012345"},
    )
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["error"] == "source_unavailable"
    assert unavailable["demo"] is False


def test_rim_stock_tool_demo_validation_and_unavailable_gate():
    server = build_server(DemoCatalog())
    payload = call(server, "synapse_rim_stock", {
        "material_ids": ["00010012345"], "plant": "a060",
        "storage_location": "bod-01", "calmonth": "202601",
    })
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["filters"]["material_ids"] == ["10012345"]
    assert payload["materials"]
    assert all(item["unit_conflict"] is False for item in payload["materials"])

    by_plant = call(server, "synapse_rim_stock", {"plant": "A060"})
    assert by_plant["status"] == "ok"
    assert [r["calmonth"] for r in by_plant["materials"]] == ["202602"]

    cases = [
        ({}, "unbounded_query"),
        ({"calmonth": "202601"}, "unbounded_query"),
        ({"plant": "A060", "calmonth": "202613"}, "invalid_calmonth"),
        ({"plant": "A060", "calmonth": "2026-01"}, "invalid_calmonth"),
        ({"plant": "A060", "material_ids": []}, "invalid_material_id"),
        ({"plant": "A060", "material_ids": ["1001"] * 37}, "invalid_material_id"),
        ({"plant": "A060", "max_rows": 0}, "invalid_limit"),
    ]
    forbidden = build_server(_TraceForbiddenSource())
    for arguments, expected_code in cases:
        result = call(forbidden, "synapse_rim_stock", arguments)
        assert result == {"error": expected_code, "detail": result["detail"]}

    unavailable = call(
        build_server(_UnavailableSource(), environ={}), "synapse_rim_stock",
        {"plant": "A060"},
    )
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["error"] == "source_unavailable"
    assert unavailable["demo"] is False


def test_labels_lookup_tool_demo_validation_and_unavailable_gate():
    server = build_server(DemoCatalog())
    payload = call(server, "synapse_labels_lookup", {
        "label_number": "LBL-2026-0001", "plant": "A060",
        "window_start": "2026-01-01", "window_end": "2026-02-01",
    })
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["window_start"] == "2026-01-01"
    assert payload["window_end"] == "2026-02-01"
    assert payload["total_labels"] == 1
    assert payload["total_net_weight_kg"] == 10.0
    assert payload["certifications_present"] == {"global_gap": 1, "asc": 1, "bap": 1}
    assert payload["restrictions_present"] == 1
    assert "restrictions_present" in payload["findings"]

    by_work = call(server, "synapse_labels_lookup", {
        "work_order": "40005678", "lot": "LOT-2026-002",
        "sap_lot": "LOT-2026-002", "material_id": "10099999", "max_rows": 5,
        "window_start": "2026-01-01", "window_end": "2026-02-01",
    })
    assert by_work["status"] == "ok"
    assert by_work["total_net_weight_kg"] == 5.0

    cases = [
        ({}, "unbounded_query"),
        ({"plant": "A060"}, "unbounded_query"),
        ({"label_number": "LBL-1"}, "invalid_window"),
        ({"label_number": "LBL-1", "window_start": "2026-01-01"}, "invalid_window"),
        ({"label_number": "LBL-1", "window_start": "2026-02-01",
          "window_end": "2026-01-01"}, "invalid_window"),
        ({"label_number": "LBL-1", "window_start": "2026-01-01",
          "window_end": "2026-07-01"}, "invalid_window"),
        ({"label_number": "LBL--1"}, "invalid_label_number"),
        ({"label_number": "LBL..1"}, "invalid_label_number"),
        ({"work_order": "WO;1"}, "invalid_order_number"),
        ({"label_number": "LBL-1", "lot": "--"}, "invalid_lot"),
        ({"label_number": "LBL-1", "material_id": "0000"}, "invalid_material_id"),
        ({"label_number": "LBL-1", "plant": "A-060"}, "invalid_plant"),
        ({"label_number": "LBL-1", "max_rows": 101}, "invalid_limit"),
    ]
    forbidden = build_server(_TraceForbiddenSource())
    for arguments, expected_code in cases:
        result = call(forbidden, "synapse_labels_lookup", arguments)
        assert result == {"error": expected_code, "detail": result["detail"]}

    missing_window = call_result(
        forbidden, "synapse_labels_lookup", {"label_number": "LBL-1"}
    )
    assert missing_window.is_error is True

    unavailable = call(
        build_server(_UnavailableSource(), environ={}), "synapse_labels_lookup",
        {"label_number": "LBL-1", "window_start": "2026-01-01",
         "window_end": "2026-02-01"},
    )
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["error"] == "source_unavailable"
    assert unavailable["demo"] is False


def test_contract_analyze_tool_works_locally_without_live_sql_gate():
    server = build_server(_UnavailableSource(), environ={})
    good = (
        "SELECT TOP (5) material_id FROM IND.vMB51 "
        "WHERE material_id = '10012345'"
    )
    payload = call(server, "synapse_contract_analyze", {"sql_text": good})
    assert payload["status"] == "ok"
    assert payload["read_only_safe"] is True
    assert payload["serverless_safe"] is True
    assert payload["referenced_objects"] == ["IND.vMB51"]
    assert payload["sha256_matches"] is None
    assert payload["findings"] == []

    dml = call(server, "synapse_contract_analyze", {
        "sql_text": "DELETE FROM IND.vMB51 WHERE material_id = '1'",
    })
    assert dml["status"] == "ok"
    assert dml["read_only_safe"] is False
    assert "forbidden_write_or_exec_statement" in dml["findings"]

    literal = call(server, "synapse_contract_analyze", {
        "sql_text": (
            "SELECT TOP (5) material_id FROM IND.vMB51 "
            "WHERE note = 'DELETE FROM IND.vMB51; DROP TABLE x'"
        ),
    })
    assert literal["read_only_safe"] is True
    assert literal["findings"] == []

    import hashlib

    drift = call(server, "synapse_contract_analyze", {
        "sql_text": good,
        "expected_sha256": "0" * 64,
    })
    assert drift["sha256_matches"] is False
    assert "sha256_drift" in drift["findings"]
    matched = call(server, "synapse_contract_analyze", {
        "sql_text": good,
        "expected_sha256": hashlib.sha256(good.encode("utf-8")).hexdigest(),
    })
    assert matched["sha256_matches"] is True
    assert matched["sql_sha256"] == hashlib.sha256(good.encode("utf-8")).hexdigest()

    bad = call(server, "synapse_contract_analyze", {"sql_text": ""})
    assert bad["error"] == "invalid_sql_text"
    bad_hash = call(server, "synapse_contract_analyze", {
        "sql_text": good, "expected_sha256": "not-a-hash",
    })
    assert bad_hash["error"] == "invalid_expected_sha256"


def test_s2_tools_live_available_source_receives_canonical_arguments():
    source = _S2AvailableSource()
    server = build_server(source, environ={SYNAPSE_LIVE_SQL_ENV: "1"})

    mb51 = call(server, "synapse_mb51_movements", {
        "window_start": "2026-01-01", "window_end": "2026-02-01",
        "material_id": "00010012345", "plant": "a060", "storage_location": "bod-01",
        "movement_type": "m2a", "reservation_id": "RES-1", "order_number": "40001234",
        "mode": "summary", "view_scope": "all", "max_rows": 10,
    })
    assert mb51["demo"] is False
    assert (
        "fetch_mb51_summary",
        {
            "view_scope": "all",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "material_id": "10012345",
            "lot": None,
            "plant": "A060",
            "storage_location": "BOD-01",
            "movement_type": "M2A",
            "order_number": "40001234",
            "reservation_id": "RES-1",
            "max_rows": 10,
        },
    ) in source.calls

    detail = call(server, "synapse_mb51_movements", {
        "window_start": "2026-01-01", "window_end": "2026-02-01",
        "material_id": "10012345", "mode": "detail",
    })
    assert detail["demo"] is False
    assert any(
        name == "fetch_mb51_detail" and kwargs["material_id"] == "10012345"
        for name, kwargs in source.calls
    )

    pt = call(server, "synapse_pt_stock", {
        "material_id": "00010012345", "snapshot_date": "2026-01-15", "max_rows": 20,
    })
    assert pt["demo"] is False
    assert (
        "fetch_pt_stock",
        {
            "material_id": "10012345",
            "lot": None,
            "plant": None,
            "storage_location": None,
            "snapshot_date": "2026-01-15",
            "max_rows": 20,
        },
    ) in source.calls

    rim = call(server, "synapse_rim_stock", {
        "material_ids": "00010012345", "calmonth": "202601", "max_rows": 15,
    })
    assert rim["demo"] is False
    assert (
        "fetch_rim_stock",
        {
            "material_ids": ("10012345",),
            "plant": None,
            "storage_location": None,
            "calmonth": "202601",
            "max_rows": 15,
        },
    ) in source.calls

    labels = call(server, "synapse_labels_lookup", {
        "label_number": "LBL-1", "material_id": "00010012345",
        "work_order": "WO-1", "plant": "a060", "max_rows": 25,
        "window_start": "2026-01-01", "window_end": "2026-02-01",
    })
    assert labels["demo"] is False
    assert labels["window_start"] == "2026-01-01"
    assert labels["window_end"] == "2026-02-01"
    assert (
        "fetch_emitted_labels",
        {
            "label_number": "LBL-1",
            "lot": None,
            "sap_lot": None,
            "material_id": "10012345",
            "work_order": "WO-1",
            "plant": "A060",
            "max_rows": 25,
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    ) in source.calls


@pytest.mark.parametrize(
    ("exc", "expected_error"),
    [
        (TimeoutError("SECRET-TIMEOUT-TEXT"), "source_timeout"),
        (SourceUnavailable("SECRET-SOURCE-TEXT"), "source_unavailable"),
        (CatalogUnavailable("SECRET-CATALOG-TEXT"), "source_error"),
        (RuntimeError("SECRET-RUNTIME-TEXT"), "source_error"),
    ],
)
def test_s2_tools_source_failures_are_classified_without_leaking_text(
    exc, expected_error
):
    server = build_server(_RaisingSource(exc))
    payloads = [
        call(server, "synapse_mb51_movements", {
            "window_start": "2026-01-01", "window_end": "2026-02-01",
            "material_id": "10012345",
        }),
        call(server, "synapse_pt_stock", {"material_id": "10012345"}),
        call(server, "synapse_rim_stock", {"plant": "A060"}),
        call(server, "synapse_labels_lookup", {
            "label_number": "LBL-1", "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        }),
    ]
    for payload in payloads:
        assert payload["error"] == expected_error
        encoded = json.dumps(payload)
        assert "SECRET" not in encoded
        assert "Traceback" not in encoded


@pytest.mark.parametrize("sql", ["SELECT a INTO dbo.out FROM IND.t",
                                 "SELECT a FROM (SELECT a INTO dbo.out FROM IND.t) q"])
def test_contract_rejects_select_into(sql):
    result = call(build_server(DemoCatalog()), "synapse_contract_analyze", {"sql_text": sql})
    assert not result["read_only_safe"] and not result["serverless_safe"]
    assert {"forbidden_write_or_exec_statement", "non_allowed_schema_reference"} <= set(result["findings"])


@pytest.mark.parametrize("source", ["[dbo].[t]", "IND.t JOIN db.dbo.x ON 1=1",
                                    "IND.t CROSS APPLY dbo.f()", "IND.t, dbo.x"])
def test_contract_reports_unknown_schema(source):
    result = call(build_server(DemoCatalog()), "synapse_contract_analyze",
                  {"sql_text": f"SELECT a FROM {source}"})
    assert "non_allowed_schema_reference" in result["findings"]
    assert not result["serverless_safe"]


class _S3GateSource:
    is_demo = False
    server_name = "live-synapse"
    database_name = "ondemand"

    def __init__(self, environ: dict) -> None:
        self._environ = environ
        self.calls: list[tuple] = []

    def live_available(self) -> bool:
        return live_sql_allowed(self._environ)

    def operational_logs_available(self) -> bool:
        return live_sql_allowed(self._environ) and operational_logs_allowed(
            self._environ
        )

    def fetch_dataset_freshness(self, *, datasets):
        self.calls.append(("fetch_dataset_freshness", {"datasets": datasets}))
        return (
            DatasetFreshnessRecord(
                dataset=datasets[0],
                source_object="IND.vMB51",
                latest_marker="2026-01-31",
                marker_kind="date",
                row_present=True,
            ),
        )

    def fetch_pt_stock_anomalies(self, **kwargs):
        self.calls.append(("fetch_pt_stock_anomalies", kwargs))
        return (
            (
                PtStockRecord(
                    snapshot_date="2026-01-15",
                    material_id="10012345",
                    base_uom="KG",
                    blocked_stock=2.0,
                    total_stock=2.0,
                    expiration_date="2027-01-01",
                ),
            ),
            False,
        )

    def fetch_label_anomalies(self, **kwargs):
        self.calls.append(("fetch_label_anomalies", kwargs))
        return (
            (
                EmittedLabelRecord(
                    label_number="LBL-1",
                    plant="A060",
                    status="OK",
                    material_id="10012345",
                    net_weight_kg=10.0,
                    restrictions=("QUARANTINE",),
                ),
            ),
            False,
        )

    def fetch_shoplogix_downtime(self, **kwargs):
        self.calls.append(("fetch_shoplogix_downtime", kwargs))
        return (
            (
                ShoplogixDowntimeRecord(
                    plant="A060",
                    process_area="FILLET",
                    machine="LINE-01",
                    reason="BLADE_CHANGE",
                    total_duration=12.5,
                    total_occurrences=1,
                ),
            ),
            False,
        )

    def fetch_sap_pm_orders(self, **kwargs):
        self.calls.append(("fetch_sap_pm_orders", kwargs))
        return (
            (
                SapPmOrderRecord(
                    record_id=1,
                    order_number="PM-1001",
                    order_type="PM01",
                    plant="A060",
                    equipment_id="EQ-001",
                    phase="RELEASED",
                ),
            ),
            False,
        )

    def fetch_sap_pm_notifications(self, **kwargs):
        self.calls.append(("fetch_sap_pm_notifications", kwargs))
        return (
            (
                SapPmNotificationRecord(
                    record_id=1,
                    order_number="PM-1001",
                    plant="A060",
                    equipment_id="EQ-001",
                    breakdown=True,
                ),
            ),
            False,
        )


def test_freshness_check_demo_and_validation():
    server = build_server(DemoCatalog())
    payload = call(
        server,
        "synapse_freshness_check",
        {"reference_date": "2026-02-01"},
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert len(payload["datasets"]) == 7
    assert payload["reference_date"] == "2026-02-01"
    assert payload["summary_by_state"]

    subset = call(
        server,
        "synapse_freshness_check",
        {"datasets": ["rim_stock", "vmb51", "rim_stock"], "reference_date": "2026-02-01"},
    )
    assert [item["dataset"] for item in subset["datasets"]] == ["rim_stock", "vmb51"]

    forbidden = build_server(_TraceForbiddenSource())
    cases = [
        ({"datasets": []}, "invalid_datasets"),
        ({"datasets": ["unknown"]}, "invalid_datasets"),
        ({"datasets": "vmb51", "reference_date": "2026-02-30"}, "invalid_date"),
        ({"datasets": "vmb51", "reference_date": 1}, "invalid_date"),
    ]
    for arguments, expected_code in cases:
        result = call(forbidden, "synapse_freshness_check", arguments)
        assert result == {"error": expected_code, "detail": result["detail"]}

    unavailable = call(
        build_server(_UnavailableSource(), environ={}), "synapse_freshness_check", {}
    )
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["error"] == "source_unavailable"
    assert unavailable["demo"] is False


def test_stock_anomalies_tool_demo_and_validation():
    server = build_server(DemoCatalog())
    payload = call(
        server,
        "synapse_stock_anomalies",
        {"plant": "a060", "snapshot_date": "2026-01-15", "expiring_within_days": 30},
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["filters"]["plant"] == "A060"
    assert payload["truncated"] is False
    assert payload["records"]
    assert "blocked_stock" in payload["summary_by_anomaly_code"]
    assert "inspection_stock" in payload["summary_by_anomaly_code"]
    assert payload["anomalous_totals_by_uom"]["KG"]["blocked_stock"] == 20.0

    latest = call(
        server,
        "synapse_stock_anomalies",
        {"material_id": "00010012345", "max_rows": 1},
    )
    assert latest["status"] == "ok"
    assert latest["truncated"] is False
    assert len(latest["records"]) == 1
    assert "results_truncated" not in latest["findings"]

    forbidden = build_server(_TraceForbiddenSource())
    cases = [
        ({}, "unbounded_query"),
        ({"snapshot_date": "2026-01-15"}, "unbounded_query"),
        ({"plant": "A060", "expiring_within_days": True}, "invalid_expiring_days"),
        ({"plant": "A060", "expiring_within_days": 366}, "invalid_expiring_days"),
        ({"plant": "A060", "expiring_within_days": "30"}, "invalid_expiring_days"),
        ({"plant": "A060", "snapshot_date": "2026-02-30"}, "invalid_date"),
        ({"plant": "A060", "max_rows": 0}, "invalid_limit"),
        ({"plant": "A-060"}, "invalid_plant"),
        ({"material_id": "0000"}, "invalid_material_id"),
    ]
    for arguments, expected_code in cases:
        result = call(forbidden, "synapse_stock_anomalies", arguments)
        assert result == {"error": expected_code, "detail": result["detail"]}

    unavailable = call(
        build_server(_UnavailableSource(), environ={}),
        "synapse_stock_anomalies",
        {"plant": "A060"},
    )
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["demo"] is False


def test_label_anomalies_tool_demo_and_validation():
    server = build_server(DemoCatalog())
    payload = call(
        server,
        "synapse_label_anomalies",
        {
            "plant": "a060",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["window_start"] == "2026-01-01"
    assert payload["window_end"] == "2026-02-01"
    assert payload["filters"]["plant"] == "A060"
    assert payload["records"]
    assert payload["summary_by_anomaly_code"]
    assert payload["summary_by_material"]

    by_lot = call(server, "synapse_label_anomalies", {
        "lot": "LOT-2026-0003",
        "window_start": "2026-01-01", "window_end": "2026-02-01",
    })
    assert by_lot["status"] == "no_matching_evidence"

    forbidden = build_server(_TraceForbiddenSource())
    cases = [
        ({}, "unbounded_query"),
        ({"plant": "A060"}, "invalid_window"),
        ({"plant": "A060", "window_start": "2026-01-01"}, "invalid_window"),
        ({"plant": "A060", "window_start": "2026-02-01",
          "window_end": "2026-01-01"}, "invalid_window"),
        ({"plant": "A060", "window_start": "2026-01-01",
          "window_end": "2026-07-01"}, "invalid_window"),
        ({"plant": "A060", "lot": "--"}, "invalid_lot"),
        ({"plant": "A060", "work_order": "WO;1"}, "invalid_order_number"),
        ({"plant": "A060", "material_id": "0000"}, "invalid_material_id"),
        ({"plant": "A-060"}, "invalid_plant"),
        ({"plant": "A060", "max_rows": "5"}, "invalid_limit"),
    ]
    for arguments, expected_code in cases:
        result = call(forbidden, "synapse_label_anomalies", arguments)
        assert result == {"error": expected_code, "detail": result["detail"]}

    missing_window = call_result(
        forbidden, "synapse_label_anomalies", {"plant": "A060"}
    )
    assert missing_window.is_error is True

    unavailable = call(
        build_server(_UnavailableSource(), environ={}),
        "synapse_label_anomalies",
        {
            "plant": "A060",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    )
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["demo"] is False


def test_downtime_pm_demo_and_validation():
    server = build_server(DemoCatalog())
    payload = call(
        server,
        "synapse_downtime_pm",
        {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "plant": "a060",
        },
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["filters"]["plant"] == "A060"
    assert payload["filters"]["source"] == "all"
    assert payload["total_duration"] is not None
    assert payload["total_orders"] >= 1
    assert payload["total_notifications"] >= 1
    assert payload["breakdown_count"] >= 1
    encoded = json.dumps(payload).lower()
    for forbidden_field in ("ernam", "aenam", "mcname1", "mcstreet", "namelist", "user4"):
        assert forbidden_field not in encoded

    shop_only = call(
        server,
        "synapse_downtime_pm",
        {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "source": "shoplogix",
        },
    )
    assert shop_only["status"] == "ok"
    assert shop_only["total_orders"] == 0
    assert shop_only["total_notifications"] == 0

    forbidden = build_server(_TraceForbiddenSource())
    cases = [
        (
            {"window_start": None, "window_end": None},
            "invalid_window",
        ),
        (
            {"window_start": "2026-01-01", "window_end": "2026-02-02"},
            "invalid_window",
        ),
        (
            {
                "window_start": "2026-01-01",
                "window_end": "2026-02-01",
                "source": "bogus",
            },
            "invalid_source",
        ),
        (
            {
                "window_start": "2026-01-01",
                "window_end": "2026-02-01",
                "area": "x;DROP",
            },
            "invalid_area",
        ),
        (
            {
                "window_start": "2026-01-01",
                "window_end": "2026-02-01",
                "machine": "M--1",
            },
            "invalid_machine",
        ),
        (
            {
                "window_start": "2026-01-01",
                "window_end": "2026-02-01",
                "equipment": "EQ--1",
            },
            "invalid_equipment",
        ),
        (
            {
                "window_start": "2026-01-01",
                "window_end": "2026-02-01",
                "max_rows": 101,
            },
            "invalid_limit",
        ),
    ]
    for arguments, expected_code in cases:
        result = call(forbidden, "synapse_downtime_pm", arguments)
        assert result == {"error": expected_code, "detail": result["detail"]}


def test_downtime_pm_dual_gate_requires_live_and_operational_logs():
    window = {"window_start": "2026-01-01", "window_end": "2026-02-01"}
    live_only = {SYNAPSE_LIVE_SQL_ENV: "1"}
    source = _S3GateSource(live_only)
    server = build_server(source, environ=live_only)
    denied = call(server, "synapse_downtime_pm", window)
    assert denied["status"] == "source_unavailable"
    assert denied["error"] == "source_unavailable"
    assert denied["demo"] is False
    assert source.calls == []

    for env in ({}, {SYNAPSE_OPERATIONAL_LOGS_ENV: "1"}):
        denied_source = _S3GateSource(env)
        denied = call(
            build_server(denied_source, environ=env), "synapse_downtime_pm", window
        )
        assert denied["status"] == "source_unavailable"
        assert denied["demo"] is False
        assert denied_source.calls == []

    both = {SYNAPSE_LIVE_SQL_ENV: "1", SYNAPSE_OPERATIONAL_LOGS_ENV: "1"}
    allowed_source = _S3GateSource(both)
    allowed = build_server(allowed_source, environ=both)
    payload = call(allowed, "synapse_downtime_pm", {**window, "source": "all"})
    assert payload["status"] == "ok"
    assert payload["demo"] is False
    assert [name for name, _ in allowed_source.calls] == [
        "fetch_shoplogix_downtime",
        "fetch_sap_pm_orders",
        "fetch_sap_pm_notifications",
    ]

    orders_only_source = _S3GateSource(both)
    orders = call(
        build_server(orders_only_source, environ=both),
        "synapse_downtime_pm",
        {**window, "source": "pm_orders"},
    )
    assert orders["status"] == "ok"
    assert [name for name, _ in orders_only_source.calls] == ["fetch_sap_pm_orders"]

    freshness_source = _S3GateSource(live_only)
    freshness = call(
        build_server(freshness_source, environ=live_only),
        "synapse_freshness_check",
        {"datasets": "vmb51", "reference_date": "2026-02-01"},
    )
    assert freshness["status"] == "ok"
    assert freshness["demo"] is False
    assert ("fetch_dataset_freshness", {"datasets": ("vmb51",)}) in freshness_source.calls


def test_s3_live_available_source_receives_canonical_arguments():
    env = {SYNAPSE_LIVE_SQL_ENV: "1", SYNAPSE_OPERATIONAL_LOGS_ENV: "1"}
    source = _S3GateSource(env)
    server = build_server(source, environ=env)

    stock = call(
        server,
        "synapse_stock_anomalies",
        {
            "plant": "a060",
            "material_id": "00010012345",
            "snapshot_date": "2026-01-15",
            "expiring_within_days": 15,
            "max_rows": 10,
        },
    )
    assert stock["demo"] is False
    assert (
        "fetch_pt_stock_anomalies",
        {
            "plant": "A060",
            "material_id": "10012345",
            "snapshot_date": "2026-01-15",
            "expiring_within_days": 15,
            "max_rows": 10,
        },
    ) in source.calls

    labels = call(
        server,
        "synapse_label_anomalies",
        {
            "plant": "a060",
            "material_id": "00010012345",
            "lot": "LOT-1",
            "work_order": "40001234",
            "max_rows": 15,
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    )
    assert labels["demo"] is False
    assert labels["window_start"] == "2026-01-01"
    assert labels["window_end"] == "2026-02-01"
    assert (
        "fetch_label_anomalies",
        {
            "plant": "A060",
            "material_id": "10012345",
            "lot": "LOT-1",
            "work_order": "40001234",
            "max_rows": 15,
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    ) in source.calls

    downtime = call(
        server,
        "synapse_downtime_pm",
        {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "source": "all",
            "plant": "a060",
            "area": "Fillet Line 1",
            "machine": "M-1",
            "equipment": "EQ-001",
            "max_rows": 20,
        },
    )
    assert downtime["demo"] is False
    assert (
        "fetch_shoplogix_downtime",
        {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "plant": "A060",
            "area": "Fillet Line 1",
            "machine": "M-1",
            "max_rows": 20,
        },
    ) in source.calls
    assert (
        "fetch_sap_pm_orders",
        {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "plant": "A060",
            "equipment": "EQ-001",
            "max_rows": 20,
        },
    ) in source.calls
    assert (
        "fetch_sap_pm_notifications",
        {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "plant": "A060",
            "equipment": "EQ-001",
            "max_rows": 20,
        },
    ) in source.calls


@pytest.mark.parametrize(
    ("exc", "expected_error"),
    [
        (TimeoutError("SECRET-TIMEOUT-TEXT"), "source_timeout"),
        (SourceUnavailable("SECRET-SOURCE-TEXT"), "source_unavailable"),
        (CatalogUnavailable("SECRET-CATALOG-TEXT"), "source_error"),
        (RuntimeError("SECRET-RUNTIME-TEXT"), "source_error"),
    ],
)
def test_s3_tools_source_failures_are_classified_without_leaking_text(
    exc, expected_error
):
    env = {SYNAPSE_LIVE_SQL_ENV: "1", SYNAPSE_OPERATIONAL_LOGS_ENV: "1"}
    server = build_server(_RaisingSource(exc), environ=env)
    payloads = [
        call(server, "synapse_freshness_check", {}),
        call(server, "synapse_stock_anomalies", {"plant": "A060"}),
        call(server, "synapse_label_anomalies", {
            "plant": "A060", "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        }),
        call(
            server,
            "synapse_downtime_pm",
            {"window_start": "2026-01-01", "window_end": "2026-02-01"},
        ),
    ]
    for payload in payloads:
        assert payload["error"] == expected_error
        encoded = json.dumps(payload)
        assert "SECRET" not in encoded
        assert "Traceback" not in encoded


def test_explicit_shoplogix_freshness_denied_without_fetch():
    env = {SYNAPSE_LIVE_SQL_ENV: "1"}
    source = _S3GateSource(env)
    result = call(build_server(source, environ=env), "synapse_freshness_check",
                  {"datasets": ["vmb51", "SHOPLOGIX_PAROS"]})
    assert result["status"] == "source_unavailable" and result["demo"] is False
    assert not source.calls


def test_default_freshness_skips_operational_dataset():
    env = {SYNAPSE_LIVE_SQL_ENV: "1"}
    source = _S3GateSource(env)
    result = call(build_server(source, environ=env), "synapse_freshness_check", {})
    assert result["skipped_opt_in_datasets"] == ["shoplogix_paros"]
    assert source.calls[0][1]["datasets"] == (
        "vmb51", "pt_stock", "rim_stock", "oh08", "pt_consolidado", "plan_compliance"
    )


def _memory_sqlite_fake(*, search_result=None, search_exc=None, record_result=None, record_exc=None):
    import sys
    import types

    module = types.ModuleType("synapse_reader.incident_memory_sqlite")
    module.calls = []

    def search_memory_readonly(db_path, request):
        module.calls.append(("search", db_path, request))
        if search_exc is not None:
            raise search_exc
        return dict(search_result)

    def record_memory_revision(db_path, request):
        module.calls.append(("record", db_path, request))
        if record_exc is not None:
            raise record_exc
        return record_result

    module.search_memory_readonly = search_memory_readonly
    module.record_memory_revision = record_memory_revision
    return module


def _sample_revision():
    return MemoryRevision(
        case_id="case_synapse_oh08_padding",
        revision=1,
        status="pending",
        component="sap_material",
        operation="material_master_lookup",
        error_code="missing_oh08_match",
        evidence_ref="synapse:oh08:2026-12-15",
        cause_code=None,
        resolution_code=None,
        decided_by=None,
        recorded_at="2026-12-15T10:00:00Z",
    )


def test_memory_search_demo_returns_confirmed_latest_revisions_only():
    from synapse_reader.incident_memory import INCIDENT_MEMORY_WARNING

    server = build_server(DemoCatalog(), environ={})
    payload = call(server, "synapse_memory_search", {})
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["warning"] == INCIDENT_MEMORY_WARNING
    assert payload["truncated"] is False
    assert payload["history"] == []
    assert [item["case_id"] for item in payload["items"]] == [
        "case_synapse_oh08_padding",
        "case_synapse_rim_uom_conflict",
    ]
    assert all(item["decided_by"] == "human" for item in payload["items"])

    rejected = call(
        server,
        "synapse_memory_search",
        {"case_id": "case_synapse_label_expiry_rejected"},
    )
    assert rejected["status"] == "no_matching_evidence"
    assert rejected["items"] == []

    history = call(
        server,
        "synapse_memory_search",
        {
            "case_id": "case_synapse_label_expiry_rejected",
            "include_history": True,
        },
    )
    assert history["status"] == "ok"
    assert [entry["status"] for entry in history["history"]] == [
        "pending",
        "rejected",
    ]
    assert history["items"] == []


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({"include_history": "true"}, "invalid_include_history"),
        ({"include_history": 1}, "invalid_include_history"),
        ({"include_history": None}, "invalid_include_history"),
        ({"include_history": True}, "invalid_request"),
        ({"case_id": "bad..case"}, "invalid_case_id"),
        ({"component": "Bad Component"}, "invalid_component"),
        ({"operation": "DROP TABLE"}, "invalid_operation"),
        ({"error_code": "sql;injection"}, "invalid_error_code"),
        ({"max_rows": True}, "invalid_limit"),
        ({"max_rows": 0}, "invalid_limit"),
        ({"max_rows": 201}, "invalid_limit"),
        ({"max_rows": "5"}, "invalid_limit"),
    ],
)
def test_memory_search_rejects_invalid_arguments_before_source(arguments, expected_code):
    payload = call(build_server(_ForbiddenSource()), "synapse_memory_search", arguments)
    assert payload == {"error": expected_code, "detail": payload["detail"]}
    assert payload["detail"]


def test_memory_record_demo_refuses_writes_and_keeps_validation_first():
    from synapse_reader.contracts import SYNAPSE_MEMORY_WRITE_ENV

    server = build_server(
        DemoCatalog(),
        environ={SYNAPSE_MEMORY_DB_ENV: "C:\\data\\memory.db", SYNAPSE_MEMORY_WRITE_ENV: "1"},
    )
    pending = {
        "case_id": "case_synapse_oh08_padding",
        "status": "pending",
        "component": "sap_material",
        "operation": "material_master_lookup",
        "error_code": "missing_oh08_match",
        "evidence_ref": "synapse:oh08:2026-12-15",
    }
    refused = call(server, "synapse_memory_record", pending)
    assert refused["status"] == "source_unavailable"
    assert refused["error"] == "demo_read_only"
    assert refused["demo"] is True
    assert refused["warning"]

    invalid = call(
        server,
        "synapse_memory_record",
        {**pending, "evidence_ref": "https://evil.example/raw"},
    )
    assert invalid["error"] == "invalid_evidence_ref"

    confirmed_agent = call(
        server,
        "synapse_memory_record",
        {
            **pending,
            "status": "confirmed",
            "cause_code": "leading_zero_mismatch",
            "resolution_code": "pad_material_id_18",
            "decided_by": "agent",
        },
    )
    assert confirmed_agent["error"] == "invalid_decided_by"

    pending_with_cause = call(
        server,
        "synapse_memory_record",
        {**pending, "cause_code": "leading_zero_mismatch"},
    )
    assert pending_with_cause["error"] == "invalid_pending_fields"


def test_memory_search_non_demo_requires_valid_db_path_without_demo_fallback():
    server = build_server(_UnavailableSource(), environ={})
    unavailable = call(server, "synapse_memory_search", {})
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["error"] == "source_unavailable"
    assert unavailable["demo"] is False
    assert unavailable["items"] == []
    assert unavailable["history"] == []
    assert unavailable["truncated"] is False
    assert unavailable["warning"]

    for bad in ("relative.db", ":memory:", "file:memory.db", "C:\\data\\..\\x.db", ""):
        invalid = call(
            build_server(_UnavailableSource(), environ={SYNAPSE_MEMORY_DB_ENV: bad}),
            "synapse_memory_search",
            {},
        )
        assert invalid["status"] == "source_unavailable"
        assert invalid["demo"] is False
        assert invalid["items"] == []


def test_memory_record_non_demo_requires_write_gate_and_valid_db_path():
    pending = {
        "case_id": "case_synapse_oh08_padding",
        "status": "pending",
        "component": "sap_material",
        "operation": "material_master_lookup",
        "error_code": "missing_oh08_match",
        "evidence_ref": "synapse:oh08:2026-12-15",
    }
    db_env = {SYNAPSE_MEMORY_DB_ENV: "C:\\data\\memory.db"}
    cases = [
        {},
        {SYNAPSE_MEMORY_WRITE_ENV: "1"},
        db_env,
        {**db_env, SYNAPSE_MEMORY_WRITE_ENV: "0"},
        {
            SYNAPSE_MEMORY_DB_ENV: "relative.db",
            SYNAPSE_MEMORY_WRITE_ENV: "1",
        },
    ]
    for environ in cases:
        payload = call(
            build_server(_UnavailableSource(), environ=environ),
            "synapse_memory_record",
            pending,
        )
        assert payload["status"] == "source_unavailable"
        assert payload["error"] == "source_unavailable"
        assert payload["demo"] is False
        assert payload["warning"]


def test_memory_tools_delegate_outside_demo_and_redact_store_errors(monkeypatch):
    from pathlib import Path

    db_path = Path("C:/data/incident_memory.db")
    environ = {
        SYNAPSE_MEMORY_DB_ENV: str(db_path),
        SYNAPSE_MEMORY_WRITE_ENV: "1",
    }
    result_payload = {
        "status": "ok",
        "items": [{"case_id": "case_1"}],
        "history": [],
        "truncated": True,
    }
    revision = _sample_revision()
    fake = _memory_sqlite_fake(
        search_result=result_payload,
        record_result=revision,
    )
    monkeypatch.setitem(sys.modules, "synapse_reader.incident_memory_sqlite", fake)
    server = build_server(_UnavailableSource(), environ=environ)

    search = call(server, "synapse_memory_search", {"component": "sap_material"})
    assert search["status"] == "ok"
    assert search["demo"] is False
    assert search["items"] == [{"case_id": "case_1"}]
    assert search["truncated"] is True
    assert search["warning"]
    kind, called_path, request = fake.calls[0]
    assert kind == "search"
    assert called_path == db_path
    assert request.component == "sap_material"

    record = call(
        server,
        "synapse_memory_record",
        {
            "case_id": "case_synapse_oh08_padding",
            "status": "pending",
            "component": "sap_material",
            "operation": "material_master_lookup",
            "error_code": "missing_oh08_match",
            "evidence_ref": "synapse:oh08:2026-12-15",
        },
    )
    assert record["status"] == "ok"
    assert record["demo"] is False
    assert record["record"]["case_id"] == "case_synapse_oh08_padding"
    assert record["record"]["status"] == "pending"
    assert record["warning"]
    assert fake.calls[1][0] == "record"
    assert fake.calls[1][1] == db_path

    failing = _memory_sqlite_fake(
        search_exc=MemoryStoreError("source_error", "SECRET-C:\\private\\memory.db"),
        record_exc=MemoryStoreError("source_error", "SECRET-C:\\private\\memory.db"),
    )
    monkeypatch.setitem(sys.modules, "synapse_reader.incident_memory_sqlite", failing)
    failed_server = build_server(_UnavailableSource(), environ=environ)
    failed_search = call(failed_server, "synapse_memory_search", {})
    assert failed_search["status"] == "source_error"
    assert failed_search["demo"] is False
    assert failed_search["items"] == []
    assert failed_search["history"] == []
    assert failed_search["truncated"] is False
    encoded = json.dumps(failed_search)
    assert "SECRET" not in encoded and "private" not in encoded

    failed_record = call(
        failed_server,
        "synapse_memory_record",
        {
            "case_id": "case_synapse_oh08_padding",
            "status": "pending",
            "component": "sap_material",
            "operation": "material_master_lookup",
            "error_code": "missing_oh08_match",
            "evidence_ref": "synapse:oh08:2026-12-15",
        },
    )
    assert failed_record["status"] == "source_error"
    assert failed_record["demo"] is False
    encoded_record = json.dumps(failed_record)
    assert "SECRET" not in encoded_record and "private" not in encoded_record


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({"component": "42"}, "invalid_component"),
        ({"operation": "42"}, "invalid_operation"),
        ({"error_code": "42"}, "invalid_error_code"),
        ({"case_id": "a_"}, "invalid_case_id"),
    ],
)
def test_memory_search_rejects_stricter_identifier_forms(arguments, expected_code):
    payload = call(
        build_server(_ForbiddenSource()), "synapse_memory_search", arguments
    )
    assert payload == {"error": expected_code, "detail": payload["detail"]}
    assert payload["detail"]


@pytest.mark.parametrize(
    "overrides,expected_code",
    [
        ({"component": "42"}, "invalid_component"),
        ({"operation": "42"}, "invalid_operation"),
        ({"error_code": "42"}, "invalid_error_code"),
        ({"case_id": "a_"}, "invalid_case_id"),
        ({"evidence_ref": "a::b"}, "invalid_evidence_ref"),
    ],
)
def test_memory_record_rejects_stricter_identifier_forms(overrides, expected_code):
    pending = {
        "case_id": "case_synapse_oh08_padding",
        "status": "pending",
        "component": "sap_material",
        "operation": "material_master_lookup",
        "error_code": "missing_oh08_match",
        "evidence_ref": "synapse:oh08:2026-12-15",
    }
    server = build_server(DemoCatalog(), environ={})
    payload = call(server, "synapse_memory_record", {**pending, **overrides})
    assert payload["error"] == expected_code
    assert payload["detail"]


def test_memory_record_requires_literal_write_opt_in(tmp_path):
    from synapse_reader.contracts import SYNAPSE_MEMORY_WRITE_ENV

    db_path = tmp_path / "incident_memory.db"
    pending = {
        "case_id": "case_synapse_oh08_padding",
        "status": "pending",
        "component": "sap_material",
        "operation": "material_master_lookup",
        "error_code": "missing_oh08_match",
        "evidence_ref": "synapse:oh08:2026-12-15",
    }
    for raw in ("true", "TRUE", "yes", "on", "2", ""):
        server = build_server(
            _UnavailableSource(),
            environ={
                SYNAPSE_MEMORY_DB_ENV: str(db_path),
                SYNAPSE_MEMORY_WRITE_ENV: raw,
            },
        )
        payload = call(server, "synapse_memory_record", pending)
        assert payload["status"] == "source_unavailable"
        assert payload["error"] == "source_unavailable"
        assert payload["demo"] is False
        assert not db_path.exists()


def test_memory_server_roundtrip_against_real_sqlite(tmp_path):
    import sqlite3
    from contextlib import closing

    from synapse_reader.contracts import SYNAPSE_MEMORY_WRITE_ENV

    db_path = tmp_path / "incident_memory.db"
    environ = {
        SYNAPSE_MEMORY_DB_ENV: str(db_path),
        SYNAPSE_MEMORY_WRITE_ENV: "1",
    }
    server = build_server(_UnavailableSource(), environ=environ)
    pending = {
        "case_id": "case_synapse_oh08_padding",
        "status": "pending",
        "component": "sap_material",
        "operation": "material_master_lookup",
        "error_code": "missing_oh08_match",
        "evidence_ref": "synapse:oh08:2026-12-15",
    }
    recorded = call(server, "synapse_memory_record", pending)
    assert recorded["status"] == "ok"
    assert recorded["demo"] is False
    assert recorded["record"]["case_id"] == "case_synapse_oh08_padding"
    assert recorded["record"]["revision"] == 1
    assert recorded["warning"]
    assert db_path.exists()

    empty = call(server, "synapse_memory_search", {})
    assert empty["status"] == "no_matching_evidence"
    assert empty["items"] == []
    assert empty["history"] == []

    confirmed = call(
        server,
        "synapse_memory_record",
        {
            **pending,
            "status": "confirmed",
            "cause_code": "leading_zero_mismatch",
            "resolution_code": "pad_material_id_18",
            "decided_by": "human",
        },
    )
    assert confirmed["status"] == "ok"
    assert confirmed["record"]["revision"] == 2

    search = call(server, "synapse_memory_search", {"component": "sap_material"})
    assert search["status"] == "ok"
    assert search["demo"] is False
    assert search["items"] == [confirmed["record"]]
    assert search["warning"]

    history = call(
        server,
        "synapse_memory_search",
        {
            "case_id": "case_synapse_oh08_padding",
            "include_history": True,
        },
    )
    assert history["status"] == "ok"
    assert [entry["revision"] for entry in history["history"]] == [1, 2]
    assert [entry["status"] for entry in history["history"]] == [
        "pending",
        "confirmed",
    ]

    tampered_db = tmp_path / "tampered.sqlite"
    tampered_server = build_server(
        _UnavailableSource(),
        environ={
            SYNAPSE_MEMORY_DB_ENV: str(tampered_db),
            SYNAPSE_MEMORY_WRITE_ENV: "1",
        },
    )
    assert call(tampered_server, "synapse_memory_record", pending)["status"] == "ok"
    with closing(sqlite3.connect(tampered_db)) as con, con:
        con.execute("PRAGMA ignore_check_constraints=ON")
        con.execute(
            """INSERT INTO incident_case_revisions VALUES
               ('case_synapse_oh08_padding', 2, 'confirmed', 'sap_material',
                'material_master_lookup', 'missing_oh08_match', 'C:/private/path',
                'leading_zero_mismatch', 'pad_material_id_18', 'human',
                '2026-12-15T10:00:00+00:00')"""
        )
    failed = call(tampered_server, "synapse_memory_search", {})
    assert failed["status"] == "source_error"
    assert failed["demo"] is False
    encoded = json.dumps(failed)
    assert "private" not in encoded
    assert "C:/private" not in encoded


def test_playbook_search_demo_returns_confirmed_synthetic_routes_only():
    from synapse_reader.playbook import PLAYBOOK_WARNING

    server = build_server(DemoCatalog(), environ={})
    payload = call(server, "synapse_playbook_search", {})
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["warning"] == PLAYBOOK_WARNING
    assert payload["truncated"] is False
    assert payload["items"]
    assert all(item["status"] == "confirmed" for item in payload["items"])
    assert all(item["decided_by"] == "human" for item in payload["items"])
    assert all(item["demo"] is True for item in payload["items"])

    filtered = call(
        server,
        "synapse_playbook_search",
        {"context": "catalog"},
    )
    assert filtered["status"] == "ok"
    assert all(item["context_code"] == "catalog" for item in filtered["items"])

    truncated = call(server, "synapse_playbook_search", {"max_rows": 1})
    assert truncated["truncated"] is True
    assert len(truncated["items"]) == 1


@pytest.mark.parametrize(
    "arguments,expected_code",
    [
        ({"term": "Material"}, "invalid_term"),
        ({"term": "DROP TABLE"}, "invalid_term"),
        ({"context": "catalog-x"}, "invalid_context"),
        ({"route_kind": "form"}, "invalid_route_kind"),
        ({"route_kind": "menu_node"}, "invalid_route_kind"),
        ({"max_rows": True}, "invalid_limit"),
        ({"max_rows": 0}, "invalid_limit"),
        ({"max_rows": 201}, "invalid_limit"),
        ({"max_rows": "5"}, "invalid_limit"),
    ],
)
def test_playbook_search_rejects_invalid_arguments_before_source(arguments, expected_code):
    payload = call(build_server(_ForbiddenSource()), "synapse_playbook_search", arguments)
    assert payload == {"error": expected_code, "detail": payload["detail"]}
    assert payload["detail"]


def test_playbook_record_demo_refuses_writes_and_keeps_validation_first():
    server = build_server(
        DemoCatalog(),
        environ={
            SYNAPSE_PLAYBOOK_DB_ENV: "C:\\data\\playbook.db",
            SYNAPSE_PLAYBOOK_WRITE_ENV: "1",
        },
    )
    pending = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }
    refused = call(server, "synapse_playbook_record", pending)
    assert refused["status"] == "source_unavailable"
    assert refused["error"] == "demo_read_only"
    assert refused["demo"] is True
    assert refused["warning"]

    invalid_url = call(
        server,
        "synapse_playbook_record",
        {**pending, "evidence_ref": "https://evil.example/raw"},
    )
    assert invalid_url["error"] == "invalid_evidence_ref"

    invalid_target = call(
        server,
        "synapse_playbook_record",
        {**pending, "target_field": "DROP TABLE x;"},
    )
    assert invalid_target["error"] == "invalid_target_field"

    confirmed_agent = call(
        server,
        "synapse_playbook_record",
        {**pending, "status": "confirmed", "decided_by": "agent"},
    )
    assert confirmed_agent["error"] == "invalid_decided_by"

    pending_human = call(
        server,
        "synapse_playbook_record",
        {**pending, "decided_by": "human"},
    )
    assert pending_human["error"] == "invalid_decided_by"

    invalid_kind = call(
        server,
        "synapse_playbook_record",
        {**pending, "route_kind": "menu_node"},
    )
    assert invalid_kind["error"] == "invalid_route_kind"


def test_playbook_search_non_demo_requires_valid_db_path_without_demo_fallback():
    server = build_server(_UnavailableSource(), environ={})
    unavailable = call(server, "synapse_playbook_search", {})
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["error"] == "source_unavailable"
    assert unavailable["demo"] is False
    assert unavailable["items"] == []
    assert unavailable["truncated"] is False
    assert unavailable["warning"]

    for bad in ("relative.db", ":memory:", "file:memory.db", "C:\\data\\..\\x.db", ""):
        invalid = call(
            build_server(_UnavailableSource(), environ={SYNAPSE_PLAYBOOK_DB_ENV: bad}),
            "synapse_playbook_search",
            {},
        )
        assert invalid["status"] == "source_unavailable"
        assert invalid["demo"] is False
        assert invalid["items"] == []


def test_playbook_record_non_demo_requires_literal_write_gate_and_valid_db_path():
    pending = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }
    db_env = {SYNAPSE_PLAYBOOK_DB_ENV: "C:\\data\\playbook.db"}
    cases = [
        {},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: "1"},
        db_env,
        {**db_env, SYNAPSE_PLAYBOOK_WRITE_ENV: "0"},
        {**db_env, SYNAPSE_PLAYBOOK_WRITE_ENV: "true"},
        {**db_env, SYNAPSE_PLAYBOOK_WRITE_ENV: "yes"},
        {**db_env, SYNAPSE_PLAYBOOK_WRITE_ENV: "on"},
        {**db_env, SYNAPSE_PLAYBOOK_WRITE_ENV: " 1x "},
        {
            SYNAPSE_PLAYBOOK_DB_ENV: "relative.db",
            SYNAPSE_PLAYBOOK_WRITE_ENV: "1",
        },
    ]
    for environ in cases:
        payload = call(
            build_server(_UnavailableSource(), environ=environ),
            "synapse_playbook_record",
            pending,
        )
        assert payload["status"] == "source_unavailable"
        assert payload["error"] == "source_unavailable"
        assert payload["demo"] is False
        assert payload["warning"]


def test_playbook_server_roundtrip_pending_confirm_reject_visibility(tmp_path):
    from synapse_reader.playbook import PLAYBOOK_WARNING

    db_path = tmp_path / "playbook.db"
    environ = {
        SYNAPSE_PLAYBOOK_DB_ENV: str(db_path),
        SYNAPSE_PLAYBOOK_WRITE_ENV: "1",
    }
    server = build_server(_UnavailableSource(), environ=environ)
    base = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }

    missing = call(server, "synapse_playbook_search", {})
    assert missing["status"] == "no_matching_evidence"
    assert missing["demo"] is False
    assert missing["items"] == []
    assert not db_path.exists()

    pending = call(server, "synapse_playbook_record", base)
    assert pending["status"] == "ok"
    assert pending["demo"] is False
    assert pending["warning"] == PLAYBOOK_WARNING
    assert pending["record"]["revision"] == 1
    assert pending["record"]["status"] == "pending"
    assert pending["record"]["decided_by"] == "agent"

    hidden_pending = call(server, "synapse_playbook_search", {"term": "material_id"})
    assert hidden_pending["status"] == "no_matching_evidence"
    assert hidden_pending["items"] == []

    confirmed = call(
        server,
        "synapse_playbook_record",
        {
            **base,
            "status": "confirmed",
            "decided_by": "human",
            "target_field": "Material_Id",
            "verified_graph_hash": "A" * 64,
        },
    )
    assert confirmed["status"] == "ok"
    assert confirmed["record"]["revision"] == 2
    assert confirmed["record"]["verified_graph_hash"] == "a" * 64

    visible = call(server, "synapse_playbook_search", {"term": "material_id"})
    assert visible["status"] == "ok"
    assert visible["demo"] is False
    assert visible["truncated"] is False
    assert visible["warning"] == PLAYBOOK_WARNING
    assert len(visible["items"]) == 1
    item = visible["items"][0]
    assert item["route_key"] == "material_id_column"
    assert item["revision"] == 2
    assert item["status"] == "confirmed"
    assert item["target_field"] == "Material_Id"
    assert item["snapshot_status"] == "unverified"
    assert item["stale"] is False
    assert item["demo"] is False

    rejected = call(
        server,
        "synapse_playbook_record",
        {**base, "status": "rejected", "decided_by": "human"},
    )
    assert rejected["record"]["revision"] == 3
    hidden_rejected = call(server, "synapse_playbook_search", {})
    assert hidden_rejected["status"] == "no_matching_evidence"
    assert hidden_rejected["items"] == []


def test_playbook_search_store_errors_are_redacted(tmp_path):
    from synapse_reader.contracts import PlaybookStoreError

    corrupt_db = tmp_path / "corrupt.sqlite"
    corrupt_db.write_bytes(b"not a database")
    server = build_server(
        _UnavailableSource(),
        environ={SYNAPSE_PLAYBOOK_DB_ENV: str(corrupt_db)},
    )
    failed = call(server, "synapse_playbook_search", {})
    assert failed["status"] == "source_error"
    assert failed["error"] == "source_error"
    assert failed["demo"] is False
    assert failed["items"] == []
    assert failed["warning"]
    encoded = json.dumps(failed)
    assert str(corrupt_db) not in encoded
    assert "corrupt.sqlite" not in encoded

    import types

    fake = types.ModuleType("synapse_reader.playbook_sqlite")

    def broken(db_path, request, *, current_graph_hash=None):
        raise PlaybookStoreError("source_error", "SECRET-C:\\private\\playbook.db")

    def broken_record(db_path, request):
        raise PlaybookStoreError("source_error", "SECRET-C:\\private\\playbook.db")

    fake.search_playbook_readonly = broken
    fake.record_playbook_revision = broken_record
    original = sys.modules.get("synapse_reader.playbook_sqlite")
    sys.modules["synapse_reader.playbook_sqlite"] = fake
    try:
        failing_server = build_server(
            _UnavailableSource(),
            environ={
                SYNAPSE_PLAYBOOK_DB_ENV: str(tmp_path / "playbook.db"),
                SYNAPSE_PLAYBOOK_WRITE_ENV: "1",
            },
        )
        failed_search = call(failing_server, "synapse_playbook_search", {})
        assert failed_search["status"] == "source_error"
        assert "SECRET" not in json.dumps(failed_search)
        failed_record = call(
            failing_server,
            "synapse_playbook_record",
            {
                "route_key": "material_id_column",
                "term_code": "material_id",
                "context_code": "catalog",
                "route_kind": "view_column",
                "target_ref": "synapse:view:IND.vMB51",
                "evidence_ref": "synapse:contract:sha256",
            },
        )
        assert failed_record["status"] == "source_error"
        assert "SECRET" not in json.dumps(failed_record)
    finally:
        if original is None:
            sys.modules.pop("synapse_reader.playbook_sqlite", None)
        else:
            sys.modules["synapse_reader.playbook_sqlite"] = original


def test_playbook_store_errors_from_tampered_db_are_redacted(tmp_path):
    db_path = tmp_path / "playbook.db"
    environ = {
        SYNAPSE_PLAYBOOK_DB_ENV: str(db_path),
        SYNAPSE_PLAYBOOK_WRITE_ENV: "1",
    }
    server = build_server(_UnavailableSource(), environ=environ)
    base = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }
    import sqlite3
    from contextlib import closing

    assert call(server, "synapse_playbook_record", base)["status"] == "ok"
    with closing(sqlite3.connect(db_path)) as con, con:
        con.execute("PRAGMA ignore_check_constraints=ON")
        con.execute(
            """INSERT INTO playbook_route_revisions VALUES
               ('material_id_column', 2, 'confirmed', 'material_id', 'catalog',
                'view_column', 'synapse:view:IND.vMB51', NULL, NULL, NULL,
                'C:/private/path', 'human', '2026-12-18T00:00:00+00:00')"""
        )
    failed = call(server, "synapse_playbook_search", {})
    assert failed["status"] == "source_error"
    assert failed["demo"] is False
    assert "private" not in json.dumps(failed)


def _write_graph_snapshot(out_dir):
    from synapse_reader import kg_model as model
    from synapse_reader import kg_sqlite as sqlite_store

    nodes = (
        model.GraphNode(
            "schema:BW", "schema", "BW", None, "Synapse schema BW",
            (("object_count", "1"),),
        ),
        model.GraphNode(
            "table:BW.Target", "table", "Target", "BW",
            "BASE TABLE in schema BW: Target with 1 columns",
            (("object_type", "BASE TABLE"), ("column_count", "1")),
        ),
        model.GraphNode(
            "view:IND.Target", "view", "Target", "IND",
            "VIEW in schema IND: Target with 1 columns",
            (("object_type", "VIEW"), ("column_count", "1")),
        ),
        model.GraphNode(
            "domain_key:sap_material", "domain_key", "sap_material", None,
            model.DOMAIN_KEYS["sap_material"],
        ),
        model.GraphNode(
            "incident_hint:case_demo", "incident_hint", "case_demo", None,
            "Confirmed incident hint: rim_stock/rim_stock_lookup",
            (("component", "rim_stock"),),
        ),
    )
    edges = (
        model.GraphEdge("table:BW.Target", "schema:BW", "belongs_to_schema", "exact", ""),
        model.GraphEdge(
            "table:BW.Target", "domain_key:sap_material", "has_join_key", "exact",
            "columns=material_id",
        ),
        model.GraphEdge(
            "view:IND.Target", "table:BW.Target", "view_over_object", "exact",
            "sql_definition",
        ),
        model.GraphEdge(
            "table:BW.Target", "incident_hint:case_demo", "has_incident_hint", "hint",
            "evidence_ref=kg:table:BW.Target",
        ),
    )
    fields = (
        model.ObjectField(
            "table:BW.Target", "FechaProcesoLote", "catalog_column", ""
        ),
        model.ObjectField(
            "view:IND.Target", "CódigoPlanta", "sql_select", ""
        ),
    )
    meta = model.GraphSnapshotMeta(
        schema_version=model.SCHEMA_VERSION,
        graph_hash=model.canonical_graph_hash(nodes, edges, fields),
        built_at="2026-01-01T00:00:00+00:00",
        source_mode="live",
        node_count=len(nodes),
        edge_count=len(edges),
        counts_by_node_kind={
            kind: sum(1 for node in nodes if node.kind == kind)
            for kind in model.NODE_KINDS
        },
        counts_by_edge_kind={
            kind: sum(1 for edge in edges if edge.kind == kind)
            for kind in model.EDGE_KINDS
        },
    )
    sqlite_path, manifest_path = sqlite_store.write_graph_snapshot(
        out_dir, nodes, edges, meta, fields=fields
    )
    return sqlite_path, manifest_path, meta


def test_graph_tools_demo_mode_return_snapshot_plus_search_neighbors_and_impact():
    from synapse_reader.kg_query import GRAPH_WARNING

    server = build_server(DemoCatalog(), environ={})
    status = call(server, "synapse_graph_status", {})
    assert status["status"] == "ok"
    assert status["mode"] == "demo"
    assert status["demo"] is True
    assert status["source_mode"] == "demo"
    assert status["node_count"] > 0
    assert status["field_count"] > 0
    assert status["warnings"] == [GRAPH_WARNING]
    assert status["warning"] == GRAPH_WARNING

    search = call(server, "synapse_graph_search", {"query": "vMB51"})
    assert search["status"] == "ok"
    assert search["demo"] is True
    assert search["items"]
    assert search["items"][0]["node_id"] == "view:IND.vMB51"
    assert search["items"][0]["matched_fields"] == []
    assert search["warnings"]

    field_search = call(
        server, "synapse_graph_search", {"query": "fecha proceso lote"}
    )
    assert field_search["status"] == "ok"
    assert field_search["demo"] is True
    view_hit = next(
        item for item in field_search["items"]
        if item["node_id"] == "view:IND.vZPR_CONSULTA_ETIQ_N"
    )
    assert {
        "name": "FechaProcesoLote",
        "source": "catalog_column",
    } in view_hit["matched_fields"]

    neighbors = call(
        server,
        "synapse_graph_neighbors",
        {"node_id": "table:BW.ListaMateriales_OH08-1", "direction": "out"},
    )
    assert neighbors["status"] == "ok"
    assert neighbors["demo"] is True
    assert neighbors["node"]["node_id"] == "table:BW.ListaMateriales_OH08-1"
    assert neighbors["neighbors"]

    impact = call(
        server,
        "synapse_graph_impact",
        {
            "node_id": "table:BW.ListaMateriales_OH08-1",
            "mode": "reverse",
            "max_depth": 2,
        },
    )
    assert impact["status"] == "ok"
    assert impact["demo"] is True
    assert impact["warnings"]
    node_ids = {node["node_id"] for node in impact["nodes"]}
    assert "view:IND.vListaMateriales_OH08" in node_ids


def test_graph_tools_live_not_configured_and_not_built(tmp_path):
    unconfigured = build_server(_UnavailableSource(), environ={})
    assert call(unconfigured, "synapse_graph_status", {})["status"] == "not_configured"
    search = call(unconfigured, "synapse_graph_search", {"query": "Target"})
    assert search["status"] == "not_configured"
    assert search["demo"] is False
    assert search["items"] == []
    assert search["warnings"]
    neighbors = call(
        unconfigured,
        "synapse_graph_neighbors",
        {"node_id": "table:BW.Target"},
    )
    assert neighbors["status"] == "not_configured"
    assert neighbors["neighbors"] == []
    impact = call(
        unconfigured,
        "synapse_graph_impact",
        {"node_id": "table:BW.Target"},
    )
    assert impact["status"] == "not_configured"
    assert impact["nodes"] == []

    missing = tmp_path / "missing.sqlite"
    not_built = build_server(
        _UnavailableSource(),
        environ={SYNAPSE_GRAPH_DB_ENV: str(missing)},
    )
    status = call(not_built, "synapse_graph_status", {})
    assert status["status"] == "not_built"
    assert status["configured"] is True
    assert status["built"] is False
    assert status["demo"] is False
    assert call(not_built, "synapse_graph_search", {"query": "Target"})["status"] == "not_built"
    assert call(
        not_built, "synapse_graph_neighbors", {"node_id": "table:BW.Target"}
    )["status"] == "not_built"
    assert call(
        not_built, "synapse_graph_impact", {"node_id": "table:BW.Target"}
    )["status"] == "not_built"
    assert not missing.exists()


def test_graph_tools_roundtrip_real_snapshot_via_manifest_and_sqlite(tmp_path):
    out_dir = tmp_path / "graph-store"
    sqlite_path, manifest_path, meta = _write_graph_snapshot(out_dir)
    for configured in (manifest_path, sqlite_path):
        server = build_server(
            _UnavailableSource(),
            environ={SYNAPSE_GRAPH_DB_ENV: str(configured)},
        )
        status = call(server, "synapse_graph_status", {})
        assert status["status"] == "ok"
        assert status["mode"] == "live"
        assert status["configured"] is True
        assert status["built"] is True
        assert status["graph_hash"] == meta.graph_hash
        assert status["field_count"] == 2
        assert status["demo"] is False
        encoded = json.dumps(status)
        assert str(out_dir) not in encoded
        assert configured.name not in encoded

        search = call(server, "synapse_graph_search", {"query": "Target"})
        assert search["status"] == "ok"
        assert search["demo"] is False
        assert {item["node_id"] for item in search["items"]} == {
            "table:BW.Target", "view:IND.Target",
        }
        field_search = call(
            server, "synapse_graph_search", {"query": "fecha proceso lote"}
        )
        assert field_search["status"] == "ok"
        target_hit = field_search["items"][0]
        assert target_hit["node_id"] == "table:BW.Target"
        assert target_hit["matched_fields"] == [
            {"name": "FechaProcesoLote", "source": "catalog_column"}
        ]
        accented = call(
            server, "synapse_graph_search", {"query": "codigo planta"}
        )
        assert accented["status"] == "ok"
        assert accented["items"][0]["matched_fields"] == [
            {"name": "CódigoPlanta", "source": "sql_select"}
        ]

        neighbors = call(
            server,
            "synapse_graph_neighbors",
            {"node_id": "table:BW.Target", "direction": "both"},
        )
        assert neighbors["status"] == "ok"
        assert neighbors["node"]["node_id"] == "table:BW.Target"
        assert neighbors["neighbors"]

        impact = call(
            server,
            "synapse_graph_impact",
            {"node_id": "table:BW.Target", "mode": "reverse", "max_depth": 1},
        )
        assert impact["status"] == "ok"
        assert [hint["node_id"] for hint in impact["incident_hints"]] == [
            "incident_hint:case_demo"
        ]
        ids = {node["node_id"] for node in impact["nodes"]}
        assert "view:IND.Target" in ids


@pytest.mark.parametrize(
    "tool,arguments,code",
    [
        ("synapse_graph_search", {"query": ""}, "invalid_query"),
        ("synapse_graph_search", {"query": "Target", "kind": "bad"}, "invalid_kind"),
        ("synapse_graph_search", {"query": "Target", "schema_name": "dbo"}, "invalid_schema"),
        ("synapse_graph_search", {"query": "Target", "max_rows": "5"}, "invalid_max_rows"),
        ("synapse_graph_search", {"query": "Target", "max_rows": 1.0}, "invalid_max_rows"),
        ("synapse_graph_search", {"query": "Target", "max_rows": True}, "invalid_max_rows"),
        ("synapse_graph_search", {"query": "Target", "max_rows": None}, "invalid_max_rows"),
        ("synapse_graph_neighbors", {"node_id": "table:BW.Target", "direction": "sideways"}, "invalid_direction"),
        ("synapse_graph_neighbors", {"node_id": "table:BW.Target", "edge_kind": "bad"}, "invalid_edge_kind"),
        ("synapse_graph_neighbors", {"node_id": "table:BW.Target", "max_rows": "1"}, "invalid_max_rows"),
        ("synapse_graph_neighbors", {"node_id": ""}, "invalid_node_id"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "mode": "sideways"}, "invalid_mode"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "mode": "reverse", "target_node_id": "table:BW.Other"}, "invalid_target_node_id"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "mode": "shortest_path"}, "invalid_target_node_id"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "max_depth": True}, "invalid_max_depth"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "max_depth": 7}, "invalid_max_depth"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "max_depth": "3"}, "invalid_max_depth"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "max_nodes": "50"}, "invalid_max_nodes"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "max_nodes": 0}, "invalid_max_nodes"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "include_hubs": "true"}, "invalid_include_hubs"),
        ("synapse_graph_impact", {"node_id": "table:BW.Target", "include_hubs": 1}, "invalid_include_hubs"),
    ],
)
def test_graph_tools_reject_invalid_arguments_with_typed_error_envelopes(tool, arguments, code):
    payload = call(
        build_server(_ForbiddenSource(), environ={}), tool, arguments
    )
    assert payload["status"] == "error"
    assert payload["error"]["code"] == code
    assert isinstance(payload["error"]["message"], str) and payload["error"]["message"]
    assert payload["demo"] is False
    assert payload["warnings"]


def test_graph_tools_redact_invalid_path_and_corrupt_store_errors(tmp_path):
    invalid_env = build_server(
        _UnavailableSource(),
        environ={SYNAPSE_GRAPH_DB_ENV: "relative.sqlite"},
    )
    payload = call(invalid_env, "synapse_graph_status", {})
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "invalid_graph_path"
    assert "relative.sqlite" not in json.dumps(payload)
    assert payload["warnings"]

    broken = tmp_path / "private-secret-dir" / "broken.sqlite"
    broken.parent.mkdir()
    broken.write_bytes(b"not a database")
    corrupt_env = build_server(
        _UnavailableSource(),
        environ={SYNAPSE_GRAPH_DB_ENV: str(broken)},
    )
    for tool, arguments in (
        ("synapse_graph_status", {}),
        ("synapse_graph_search", {"query": "Target"}),
        ("synapse_graph_neighbors", {"node_id": "table:BW.Target"}),
        ("synapse_graph_impact", {"node_id": "table:BW.Target"}),
    ):
        failed = call(corrupt_env, tool, arguments)
        assert failed["status"] == "error"
        assert failed["error"]["code"] == "source_error"
        assert failed["error"]["message"] == "Knowledge graph store is unreadable"
        assert failed["warnings"]
        encoded = json.dumps(failed)
        assert "private-secret-dir" not in encoded
        assert "broken.sqlite" not in encoded

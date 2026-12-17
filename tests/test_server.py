"""Behavioral tests for the Synapse MCP tool server."""

from __future__ import annotations

import asyncio
import json

import pytest

from synapse_reader.contracts import (
    SYNAPSE_LIVE_SQL_ENV,
    SYNAPSE_REVEAL_SQL_ENV,
    CatalogUnavailable,
    ColumnInfo,
    SchemaObjectCount,
    SourceUnavailable,
    TableSummary,
    ViewDefinition,
)
from synapse_reader.demo import DemoCatalog
from synapse_reader.server import build_server

EXPECTED_TOOLS = {
    "synapse_catalog_status",
    "synapse_tables",
    "synapse_columns",
    "synapse_view_definition",
}


def call(server, name: str, arguments: dict | None = None) -> dict:
    result = asyncio.run(server.call_tool(name, arguments or {}))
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


def test_lists_exactly_the_four_read_only_catalog_tools():
    server = build_server(DemoCatalog())
    tools = asyncio.run(server.list_tools())
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.description and tool.description.strip()
        assert tool.input_schema["type"] == "object"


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

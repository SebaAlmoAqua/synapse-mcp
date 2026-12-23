"""Behavioral tests for the opt-in redacted stderr audit log."""

from __future__ import annotations

import asyncio
import io
import json
import sys

import pytest

from synapse_reader.demo import DemoCatalog
from synapse_reader.server import build_server

AUDIT_ENV = "SYNAPSE_AUDIT_LOG"


def call_result(server, name: str, arguments: dict | None = None):
    return asyncio.run(server.call_tool(name, arguments or {}))


class _BrokenStderr:
    def write(self, _text: str) -> None:
        raise OSError("stderr unavailable")

    def flush(self) -> None:
        raise OSError("stderr unavailable")


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {AUDIT_ENV: ""},
        {AUDIT_ENV: "   "},
        {AUDIT_ENV: "0"},
        {AUDIT_ENV: "false"},
        {AUDIT_ENV: "no"},
        {AUDIT_ENV: "off"},
    ],
)
def test_audit_disabled_by_default_and_falsy_values_emit_nothing(monkeypatch, environ):
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    server = build_server(DemoCatalog(), environ=environ)
    call_result(server, "synapse_tables", {"schema": "BW", "query": "Stock"})
    assert stream.getvalue() == ""


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", " On "])
def test_audit_truthy_values_enable_log(monkeypatch, value):
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    server = build_server(DemoCatalog(), environ={AUDIT_ENV: value})
    call_result(server, "synapse_tables", {"schema": "BW", "query": "Stock"})
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["tool"] == "synapse_tables"


def test_audit_enabled_logs_safe_metadata_and_preserves_payload(monkeypatch):
    secret_query = "SECRET-TOKEN /etc/passwd C:\\private"
    arguments = {"schema": "BW", "query": secret_query}
    baseline = call_result(
        build_server(DemoCatalog(), environ={}), "synapse_tables", arguments
    )
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    audited = call_result(
        build_server(DemoCatalog(), environ={AUDIT_ENV: "1"}),
        "synapse_tables",
        arguments,
    )
    assert audited.content[0].text == baseline.content[0].text
    lines = [line for line in stream.getvalue().splitlines() if line]
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry == {
        "audit": "tool_result",
        "is_error": False,
        "ok": True,
        "tool": "synapse_tables",
    }
    stderr = stream.getvalue()
    assert secret_query not in stderr
    assert "SECRET-TOKEN" not in stderr
    assert "passwd" not in stderr


def test_audit_enabled_reports_error_state_without_exception_text(monkeypatch):
    arguments = {"schema": "dbo"}
    baseline = call_result(
        build_server(DemoCatalog(), environ={}), "synapse_tables", arguments
    )
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    invalid = call_result(
        build_server(DemoCatalog(), environ={AUDIT_ENV: "true"}),
        "synapse_tables",
        arguments,
    )
    assert invalid.content[0].text == baseline.content[0].text
    payload = json.loads(invalid.content[0].text)
    assert payload["error"] == "invalid_schema"
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry == {
        "audit": "tool_result",
        "is_error": True,
        "ok": False,
        "tool": "synapse_tables",
    }
    stderr = stream.getvalue()
    assert "invalid_schema" not in stderr
    assert payload["detail"] not in stderr


def test_audit_never_logs_raw_sql(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    server = build_server(DemoCatalog(), environ={AUDIT_ENV: "1"})
    call_result(
        server,
        "synapse_contract_analyze",
        {"sql_text": "SELECT 'TOP_SECRET_LITERAL' AS value"},
    )
    stderr = stream.getvalue()
    assert "TOP_SECRET_LITERAL" not in stderr
    assert len(stderr.splitlines()) == 1


def test_audit_stderr_failure_never_changes_tool_result(monkeypatch):
    arguments = {"schema": "BW", "query": "Stock"}
    baseline = call_result(
        build_server(DemoCatalog(), environ={}), "synapse_tables", arguments
    )
    monkeypatch.setattr(sys, "stderr", _BrokenStderr())
    result = call_result(
        build_server(DemoCatalog(), environ={AUDIT_ENV: "yes"}),
        "synapse_tables",
        arguments,
    )
    assert result.content[0].text == baseline.content[0].text


def test_audit_handles_missing_stderr(monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    result = call_result(
        build_server(DemoCatalog(), environ={AUDIT_ENV: "1"}),
        "synapse_tables",
        {"schema": "BW", "query": "Stock"},
    )
    assert json.loads(result.content[0].text)

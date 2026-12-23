"""Behavioral tests for the standalone ``synapse`` argparse CLI."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOOD_SQL = "SELECT TOP (5) material_id FROM IND.vMB51 WHERE material_id = '1'"

_ISOLATION_WRAPPER = (
    "import sys\n"
    "from synapse_reader import cli\n"
    "rc = cli.main(sys.argv[1:])\n"
    "assert 'mcp' not in sys.modules, 'mcp imported'\n"
    "assert 'synapse_reader.server' not in sys.modules, 'server imported'\n"
    "sys.stderr.write('__ISOLATED__\\n')\n"
    "raise SystemExit(rc)\n"
)


def _env(**overrides: object) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("SYNAPSE_")
    }
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update({key: str(value) for key, value in overrides.items()})
    return env


def _run_cli(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "synapse_reader.cli", *args],
        cwd=ROOT,
        env=env or _env(),
        input=input_text if input_text is not None else "",
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _run_isolated(
    args: list[str], *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-c", _ISOLATION_WRAPPER, *args],
        cwd=ROOT,
        env=env or _env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _assert_isolated(proc: subprocess.CompletedProcess[str]) -> None:
    assert "__ISOLATED__" in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr


def test_cli_module_exists_and_imports_cleanly():
    import importlib

    importlib.import_module("synapse_reader.cli")


def test_pyproject_declares_synapse_console_script_and_dependencies():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["build-system"]["requires"] == ["setuptools>=68"]
    assert data["build-system"]["build-backend"] == "setuptools.build_meta"
    project = data["project"]
    assert project["name"] == "synapse-reader"
    assert project["dynamic"] == ["version"]
    assert project["requires-python"] == ">=3.11"
    assert set(project["dependencies"]) == {"mcp==2.1.1", "pyodbc==5.3.0"}
    assert project["optional-dependencies"]["test"] == ["pytest==9.1.1"]
    assert project["scripts"]["synapse"] == "synapse_reader.cli:main"
    setuptools = data["tool"]["setuptools"]
    assert setuptools["packages"]["find"]["include"] == ["synapse_reader*"]
    assert setuptools["dynamic"]["version"]["attr"] == "synapse_reader.__version__"


def test_help_describe_doctor_and_analyze_never_import_mcp_or_server(tmp_path):
    help_proc = _run_isolated(["--help"])
    assert help_proc.returncode == 0
    assert "usage" in help_proc.stdout.lower()
    _assert_isolated(help_proc)

    describe_proc = _run_isolated(["--describe"])
    assert describe_proc.returncode == 0
    describe = json.loads(describe_proc.stdout)
    assert describe["schema"] == "reader.cli/v1"
    assert describe["tool"] == "synapse"
    assert len(describe["commands"]) == 25
    _assert_isolated(describe_proc)

    doctor_proc = _run_isolated(["--demo", "doctor"])
    assert doctor_proc.returncode == 0
    doctor = json.loads(doctor_proc.stdout)
    assert doctor["schema"] == "reader.doctor/v1"
    assert doctor["mode"] == "demo"
    _assert_isolated(doctor_proc)

    sql_file = tmp_path / "query.sql"
    sql_file.write_text(GOOD_SQL, encoding="utf-8")
    analyze_proc = _run_isolated(["analyze", "--sql-file", str(sql_file)])
    assert analyze_proc.returncode == 0
    analysis = json.loads(analyze_proc.stdout)
    assert analysis["status"] == "ok"
    assert analysis["read_only_safe"] is True
    _assert_isolated(analyze_proc)


def test_describe_commands_and_annotations_match_server_tools():
    from synapse_reader import __version__
    from synapse_reader.demo import DemoCatalog
    from synapse_reader.server import build_server

    proc = _run_cli(["--describe"])
    assert proc.returncode == 0, proc.stderr
    described = json.loads(proc.stdout)
    assert described["schema"] == "reader.cli/v1"
    assert described["tool"] == "synapse"
    assert described["version"] == __version__

    tools = asyncio.run(build_server(DemoCatalog()).list_tools())
    assert len(tools) == 25
    expected = {
        tool.name: tool.annotations.model_dump(by_alias=True, exclude_none=True)
        for tool in tools
    }
    actual = {
        command["name"]: command["annotations"]
        for command in described["commands"]
    }
    assert actual == expected
    assert len(actual) == 25
    assert "readOnlyHint" in actual["synapse_tables"]


def test_call_demo_tables_parity_alias_arguments_file_and_arg_flags(tmp_path):
    from synapse_reader.demo import DemoCatalog
    from synapse_reader.server import build_server

    server_result = asyncio.run(
        build_server(DemoCatalog()).call_tool("synapse_tables", {"schema": "IND"})
    )
    server_text = server_result.content[0].text

    full_proc = _run_cli(
        [
            "--demo",
            "call",
            "synapse_tables",
            "--arguments",
            '{"schema": "IND"}',
        ]
    )
    assert full_proc.returncode == 0, full_proc.stderr
    assert full_proc.stdout.rstrip("\n") == server_text

    alias_proc = _run_cli(
        ["--demo", "call", "tables", "--arguments", '{"schema": "IND"}']
    )
    assert alias_proc.returncode == 0, alias_proc.stderr
    assert alias_proc.stdout.rstrip("\n") == server_text

    args_file = tmp_path / "args.json"
    args_file.write_text('{"schema": "IND"}', encoding="utf-8")
    file_proc = _run_cli(
        ["--demo", "call", "tables", "--arguments-file", str(args_file)]
    )
    assert file_proc.returncode == 0, file_proc.stderr
    assert file_proc.stdout.rstrip("\n") == server_text

    arg_proc = _run_cli(
        [
            "--demo",
            "call",
            "tables",
            "--arg",
            "schema=IND",
            "--arg",
            "page=1",
            "--arg",
            "page_size=1",
        ]
    )
    assert arg_proc.returncode == 0, arg_proc.stderr
    payload = json.loads(arg_proc.stdout)
    assert payload["schema"] == "IND"
    assert payload["page_size"] == 1
    assert payload["has_more"] is True


def test_call_exit_codes_map_policy_validation_and_source_failures():
    demo_record = _run_cli(
        [
            "--demo",
            "call",
            "synapse_memory_record",
            "--arguments",
            json.dumps(
                {
                    "case_id": "case_synapse_oh08_padding",
                    "status": "pending",
                    "component": "sap_material",
                    "operation": "material_master_lookup",
                    "error_code": "missing_oh08_match",
                    "evidence_ref": "synapse:oh08:2026-12-15",
                }
            ),
        ]
    )
    assert demo_record.returncode == 3, demo_record.stderr
    demo_payload = json.loads(demo_record.stdout)
    assert demo_payload["error"] == "demo_read_only"

    invalid_schema = _run_cli(
        ["--demo", "call", "tables", "--arguments", '{"schema": "dbo"}']
    )
    assert invalid_schema.returncode == 2, invalid_schema.stderr
    assert json.loads(invalid_schema.stdout)["error"] == "invalid_schema"

    unknown_tool = _run_cli(["--demo", "call", "not_a_tool"])
    assert unknown_tool.returncode == 2, unknown_tool.stderr
    assert "error" in json.loads(unknown_tool.stdout)

    bad_json = _run_cli(
        ["--demo", "call", "tables", "--arguments", "{not-json"]
    )
    assert bad_json.returncode == 2, bad_json.stderr
    assert json.loads(bad_json.stdout)["error"].startswith("invalid_")

    live_unconfigured = _run_cli(["call", "synapse_catalog_status"])
    assert live_unconfigured.returncode == 1, live_unconfigured.stderr
    live_payload = json.loads(live_unconfigured.stdout)
    assert live_payload["status"] == "source_unavailable"
    assert live_payload["demo"] is False


def test_analyze_valid_invalid_expected_hash_and_stdin(tmp_path):
    sql_file = tmp_path / "query.sql"
    sql_file.write_text(GOOD_SQL, encoding="utf-8")
    expected_sha = hashlib.sha256(GOOD_SQL.encode("utf-8")).hexdigest()

    proc = _run_cli(
        [
            "analyze",
            "--sql-file",
            str(sql_file),
            "--expected-sha256",
            expected_sha,
        ]
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "ok"
    assert payload["sha256_matches"] is True
    assert payload["findings"] == []

    drift = _run_cli(
        [
            "analyze",
            "--sql-file",
            str(sql_file),
            "--expected-sha256",
            "0" * 64,
        ]
    )
    assert drift.returncode == 0
    drift_payload = json.loads(drift.stdout)
    assert drift_payload["sha256_matches"] is False
    assert "sha256_drift" in drift_payload["findings"]

    bad_hash = _run_cli(
        ["analyze", "--sql-file", str(sql_file), "--expected-sha256", "xyz"]
    )
    assert bad_hash.returncode == 2, bad_hash.stderr
    assert json.loads(bad_hash.stdout)["error"] == "invalid_expected_sha256"

    empty_file = tmp_path / "empty.sql"
    empty_file.write_text("   \n", encoding="utf-8")
    bad_sql = _run_cli(["analyze", "--sql-file", str(empty_file)])
    assert bad_sql.returncode == 2, bad_sql.stderr
    assert json.loads(bad_sql.stdout)["error"] == "invalid_sql_text"

    stdin_proc = _run_cli(["analyze", "--sql-file", "-"], input_text=GOOD_SQL)
    assert stdin_proc.returncode == 0, stdin_proc.stderr
    stdin_payload = json.loads(stdin_proc.stdout)
    assert stdin_payload["status"] == "ok"
    assert stdin_payload["sql_sha256"] == expected_sha


def test_formats_jsonl_csv_table_and_compact_json():
    base_args = [
        "--demo",
        "call",
        "synapse_tables",
        "--arguments",
        '{"schema": "IND"}',
    ]
    json_proc = _run_cli(base_args)
    assert json_proc.returncode == 0
    payload = json.loads(json_proc.stdout)
    item_count = len(payload["items"])
    assert item_count >= 1

    jsonl_proc = _run_cli(["--format", "jsonl", *base_args])
    assert jsonl_proc.returncode == 0, jsonl_proc.stderr
    lines = [line for line in jsonl_proc.stdout.splitlines() if line.strip()]
    assert len(lines) == item_count
    rows = [json.loads(line) for line in lines]
    assert [row["name"] for row in rows] == [
        item["name"] for item in payload["items"]
    ]

    csv_proc = _run_cli(["--format", "csv", *base_args])
    assert csv_proc.returncode == 0, csv_proc.stderr
    reader = csv.DictReader(io.StringIO(csv_proc.stdout))
    csv_rows = list(reader)
    assert reader.fieldnames is not None
    for field in ("schema", "name", "full_name", "table_type"):
        assert field in reader.fieldnames
    assert [row["name"] for row in csv_rows] == [
        item["name"] for item in payload["items"]
    ]

    table_proc = _run_cli(["--format", "table", *base_args])
    assert table_proc.returncode == 0, table_proc.stderr
    table_lines = table_proc.stdout.splitlines()
    assert len(table_lines) == item_count + 2
    for field in ("schema", "name", "full_name", "table_type"):
        assert field in table_lines[0]
    for item in payload["items"]:
        assert item["name"] in table_proc.stdout

    compact_proc = _run_cli(["--compact", *base_args])
    assert compact_proc.returncode == 0, compact_proc.stderr
    compact_text = compact_proc.stdout.rstrip("\n")
    assert "\n" not in compact_text
    assert json.loads(compact_text) == payload


def test_format_payload_pure_renderers():
    from synapse_reader.cli import format_payload

    payload = {
        "items": [{"a": 1, "b": "x"}],
        "records": [{"ignored": True}],
    }
    assert format_payload(payload, "jsonl") == '{"a":1,"b":"x"}'
    assert format_payload({"status": "ok"}, "jsonl") == '{"status":"ok"}'
    assert format_payload(payload, "json") == json.dumps(
        payload, indent=2, ensure_ascii=False
    )
    assert format_payload(payload, "json", compact=True) == json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    )


def test_doctor_reports_env_booleans_without_leaking_values_or_paths(tmp_path):
    memory_file = tmp_path / "memory.sqlite"
    playbook_file = tmp_path / "playbook.sqlite"
    graph_file = tmp_path / "graph.sqlite"
    for path in (memory_file, playbook_file, graph_file):
        path.write_text("", encoding="utf-8")

    env = _env(
        SYNAPSE_LIVE_SQL="1",
        SYNAPSE_OPERATIONAL_LOGS="1",
        SYNAPSE_REVEAL_SQL="1",
        SYNAPSE_MEMORY_WRITE="1",
        SYNAPSE_PLAYBOOK_WRITE="1",
        SYNAPSE_GRAPH_BUILD="1",
        SYNAPSE_SERVER="secret-host-xyz.internal",
        SYNAPSE_DATABASE="secretdbname",
        SYNAPSE_ODBC_DRIVER="SecretDriverName",
        SYNAPSE_MEMORY_DB=str(memory_file),
        SYNAPSE_PLAYBOOK_DB=str(playbook_file),
        SYNAPSE_GRAPH_DB=str(graph_file),
    )
    proc = _run_cli(["doctor"], env=env)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["schema"] == "reader.doctor/v1"
    assert payload["tool"] == "synapse"
    assert payload["mode"] == "live"
    assert payload["ok"] is True
    assert payload["python"]
    assert payload["platform"]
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
        assert payload["stores"][store]["configured"] is True
        assert payload["stores"][store]["present"] is True
        assert payload["stores"][store]["readable"] is True
    assert payload["stores"]["memory"]["writable"] is True
    assert payload["stores"]["playbook"]["writable"] is True
    assert isinstance(payload["checks"], list)
    assert payload["checks"]

    raw = proc.stdout
    for secret in (
        str(tmp_path),
        "secret-host-xyz.internal",
        "secretdbname",
        "SecretDriverName",
    ):
        assert secret not in raw

    unconfigured = _run_cli(["doctor"])
    assert unconfigured.returncode == 1, unconfigured.stderr
    plain = json.loads(unconfigured.stdout)
    assert plain["mode"] == "unconfigured"
    assert plain["ok"] is False
    assert all(value is False for value in plain["gates"].values())
    for store in ("graph", "memory", "playbook"):
        assert plain["stores"][store]["configured"] is False
        assert plain["stores"][store]["present"] is False
        assert plain["stores"][store]["readable"] is False

    demo = _run_cli(["--demo", "doctor"])
    assert demo.returncode == 0, demo.stderr
    demo_payload = json.loads(demo.stdout)
    assert demo_payload["mode"] == "demo"
    assert demo_payload["ok"] is True
    assert all(value is False for value in demo_payload["gates"].values())


def test_kg_build_subcommand_delegates_remainder(tmp_path):
    out_dir = tmp_path / "kg-out"
    proc = _run_cli(["kg-build", "--demo", "--out-dir", str(out_dir)])
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "ok"
    assert payload["node_count"] > 0
    assert list(out_dir.glob("synapse-graph-v1-*.sqlite"))
    assert (out_dir / "current.json").exists()


def test_help_exposes_no_secret_or_connection_flags():
    top = _run_cli(["--help"])
    assert top.returncode == 0, top.stderr
    call = _run_cli(["call", "--help"])
    assert call.returncode == 0, call.stderr
    combined = (top.stdout + call.stdout).lower()
    for forbidden in ("--password", "--token", "--connection-string"):
        assert forbidden not in combined


def test_reconfigure_stdio_is_importable_and_idempotent():
    from synapse_reader.cli import reconfigure_stdio

    reconfigure_stdio()
    reconfigure_stdio()


def test_version_flag_prints_package_version_without_subcommand():
    from synapse_reader import __version__

    proc = _run_isolated(["--version"])
    assert proc.returncode == 0, proc.stderr
    assert __version__ in proc.stdout
    _assert_isolated(proc)

    with_flags = _run_isolated(["--demo", "--compact", "--version"])
    assert with_flags.returncode == 0, with_flags.stderr
    assert __version__ in with_flags.stdout
    _assert_isolated(with_flags)


def test_describe_exposes_tool_properties_and_required_from_server_schemas():
    from synapse_reader.demo import DemoCatalog
    from synapse_reader.server import build_server

    proc = _run_isolated(["--describe"])
    assert proc.returncode == 0, proc.stderr
    _assert_isolated(proc)
    described = json.loads(proc.stdout)

    tools = asyncio.run(build_server(DemoCatalog()).list_tools())
    server_schemas = {
        tool.name: (tool.description, tool.input_schema) for tool in tools
    }
    assert len(described["commands"]) == 25
    for command in described["commands"]:
        description, schema = server_schemas[command["name"]]
        assert command["description"] == description
        assert command["properties"] == schema["properties"]
        assert command["required"] == schema.get("required", [])

    columns = next(
        command
        for command in described["commands"]
        if command["name"] == "synapse_columns"
    )
    assert columns["properties"]["table"]["type"] == "string"
    assert columns["required"] == ["table"]


def test_call_tool_help_prints_name_description_and_parameters_without_mcp():
    proc = _run_isolated(["call", "columns", "--help"])
    assert proc.returncode == 0, proc.stderr
    _assert_isolated(proc)
    text = proc.stdout
    assert "synapse_columns" in text
    assert "List paginated column metadata" in text
    assert "table" in text
    assert "required" in text.lower()

    full_proc = _run_isolated(["call", "synapse_graph_status", "--help"])
    assert full_proc.returncode == 0, full_proc.stderr
    _assert_isolated(full_proc)
    assert "synapse_graph_status" in full_proc.stdout
    assert "Knowledge Graph snapshot status" in full_proc.stdout

    unknown = _run_cli(["call", "not_a_tool", "--help"])
    assert unknown.returncode == 2, unknown.stderr
    assert json.loads(unknown.stdout)["error"] == "invalid_tool"

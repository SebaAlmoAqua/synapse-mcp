"""Minimal standalone argparse CLI for the read-only Synapse MCP tools.

Stdlib-only at import time: neither ``mcp`` nor ``synapse_reader.server`` is
imported until a subcommand that actually needs the server runtime runs.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import csv
import io
import json
import os
import pathlib
import platform
import sys
from collections.abc import Mapping

_POLICY_ERRORS = frozenset(
    {
        "execution_disabled",
        "catalog_unavailable",
        "memory_write_disabled",
        "demo_read_only",
    }
)
_VALIDATION_ERRORS = frozenset(
    {"unsafe_statement", "unbounded_query", "missing_filter"}
)
_ROW_KEYS = (
    "items",
    "events",
    "records",
    "rows",
    "nodes",
    "edges",
    "materials",
    "columns",
    "cases",
    "datasets",
    "checks",
    "routes",
    "tables",
)


def reconfigure_stdio() -> None:
    """Best-effort UTF-8 stdio on Windows without breaking replaced streams."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def _write(text: str) -> None:
    if not text:
        text = "\n"
    elif not text.endswith("\n"):
        text += "\n"
    sys.stdout.write(text)


def _rows_for(payload: object) -> list[dict] | None:
    if not isinstance(payload, dict):
        return None
    for key in _ROW_KEYS:
        value = payload.get(key)
        if isinstance(value, list) and all(
            isinstance(item, dict) for item in value
        ):
            return value
    return None


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    return str(value)


def _tabular_rows(payload: object) -> list[dict]:
    rows = _rows_for(payload)
    if rows is not None:
        return rows
    if isinstance(payload, list):
        if all(isinstance(item, dict) for item in payload):
            return list(payload)
        return [{"value": _cell(item)} for item in payload]
    if isinstance(payload, dict):
        return [payload]
    return [{"value": _cell(payload)}]


def _headers_for(rows: list[dict]) -> list[str]:
    headers: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            name = str(key)
            if name not in seen:
                seen.add(name)
                headers.append(name)
    return headers


def _render_jsonl(payload: object) -> str:
    rows = _rows_for(payload)
    if rows is None:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return "\n".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        for row in rows
    )


def _render_csv(payload: object) -> str:
    rows = _tabular_rows(payload)
    headers = _headers_for(rows)
    if not rows or not headers:
        return ""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_cell(row.get(key)) for key in headers])
    return buffer.getvalue().rstrip("\n")


def _render_table(payload: object) -> str:
    rows = _tabular_rows(payload)
    headers = _headers_for(rows)
    if not rows or not headers:
        return ""
    matrix = [headers] + [
        [_cell(row.get(key)) for key in headers] for row in rows
    ]
    widths = [
        max(len(row[index]) for row in matrix)
        for index in range(len(headers))
    ]

    def render(row: list[str]) -> str:
        return "  ".join(
            value.ljust(widths[index]) for index, value in enumerate(row)
        ).rstrip()

    lines = [render(headers), render(["-" * width for width in widths])]
    lines.extend(render(row) for row in matrix[1:])
    return "\n".join(lines)


def format_payload(
    payload: object, fmt: str = "json", *, compact: bool = False
) -> str:
    """Render a tool payload as JSON, JSONL, CSV, or fixed-width text."""
    if fmt == "jsonl":
        return _render_jsonl(payload)
    if fmt == "csv":
        return _render_csv(payload)
    if fmt == "table":
        return _render_table(payload)
    if compact:
        return json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        )
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _emit_error(code: str, detail: str, *, compact: bool = False) -> None:
    payload = {"error": code, "detail": detail}
    _write(format_payload(payload, "json", compact=compact))


def _extract_json_schema(node: ast.expr) -> dict | None:
    if not isinstance(node, ast.Subscript):
        return None
    parts = node.slice.elts if isinstance(node.slice, ast.Tuple) else []
    for part in parts:
        if not isinstance(part, ast.Call) or not part.args:
            continue
        func = part.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else ""
        )
        if name != "WithJsonSchema":
            continue
        try:
            schema = ast.literal_eval(part.args[0])
        except (ValueError, SyntaxError):
            return None
        if isinstance(schema, dict):
            return schema
    return None


def _tool_schemas() -> dict[str, dict]:
    """Read parameter schemas from server.py without importing MCP/pydantic."""
    source = pathlib.Path(__file__).with_name("server.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    annotations: dict[str, dict] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id.startswith("_"):
            schema = _extract_json_schema(node.value)
            if schema is not None:
                annotations[target.id] = schema
    schemas: dict[str, dict] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith(
            "synapse_"
        ):
            continue
        description = ""
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            for keyword in decorator.keywords:
                if keyword.arg == "description":
                    description = ast.literal_eval(keyword.value)
        args = node.args.args
        defaults = node.args.defaults
        first_default = len(args) - len(defaults)
        properties: dict[str, dict] = {}
        required: list[str] = []
        for index, arg in enumerate(args):
            annotation = arg.annotation
            name = annotation.id if isinstance(annotation, ast.Name) else ""
            prop = dict(annotations.get(name, {}))
            if index < first_default:
                required.append(arg.arg)
            else:
                prop["default"] = ast.literal_eval(
                    defaults[index - first_default]
                )
            prop["title"] = arg.arg.replace("_", " ").title()
            properties[arg.arg] = prop
        schemas[node.name] = {
            "description": description,
            "properties": properties,
            "required": required,
        }
    return schemas


def _describe_payload() -> dict:
    from . import __version__
    from .tool_meta import TOOL_HINTS

    schemas = _tool_schemas()
    commands = []
    for name, annotations in TOOL_HINTS.items():
        alias = name[len("synapse_"):] if name.startswith("synapse_") else name
        schema = schemas.get(name, {})
        commands.append(
            {
                "name": name,
                "alias": alias,
                "description": schema.get("description", ""),
                "annotations": dict(annotations),
                "properties": schema.get("properties", {}),
                "required": schema.get("required", []),
            }
        )
    return {
        "schema": "reader.cli/v1",
        "tool": "synapse",
        "version": __version__,
        "commands": commands,
    }


def _store_state(
    env_name: str,
    resolver,
    *,
    writable: bool = False,
    environ: Mapping[str, str] | None = None,
) -> dict[str, bool]:
    source = os.environ if environ is None else environ
    raw = source.get(env_name)
    configured = isinstance(raw, str) and bool(raw.strip())
    path = None
    if configured:
        try:
            path = resolver()
        except Exception:
            path = None
    present = False
    readable = False
    if path is not None:
        try:
            present = bool(path.exists())
            readable = bool(present and os.access(path, os.R_OK))
        except (OSError, ValueError):
            present = False
            readable = False
    state = {
        "configured": configured,
        "present": present,
        "readable": readable,
    }
    if writable:
        can_write = False
        if path is not None and present:
            try:
                can_write = bool(os.access(path, os.W_OK))
            except (OSError, ValueError):
                can_write = False
        state["writable"] = can_write
    return state


def _doctor_payload(demo: bool) -> dict:
    from . import __version__
    from .contracts import (
        live_sql_allowed,
        operational_logs_allowed,
        reveal_sql_allowed,
    )
    from .incident_memory import memory_db_path, memory_write_allowed
    from .kg_model import graph_build_allowed, graph_db_path
    from .playbook import playbook_db_path, playbook_write_allowed

    gates = {
        "SYNAPSE_LIVE_SQL": live_sql_allowed(),
        "SYNAPSE_OPERATIONAL_LOGS": operational_logs_allowed(),
        "SYNAPSE_REVEAL_SQL": reveal_sql_allowed(),
        "SYNAPSE_MEMORY_WRITE": memory_write_allowed(),
        "SYNAPSE_PLAYBOOK_WRITE": playbook_write_allowed(),
        "SYNAPSE_GRAPH_BUILD": graph_build_allowed(),
        "SYNAPSE_SERVER": bool(
            os.environ.get("SYNAPSE_SERVER", "").strip()
        ),
        "SYNAPSE_DATABASE": bool(
            os.environ.get("SYNAPSE_DATABASE", "").strip()
        ),
        "SYNAPSE_ODBC_DRIVER": bool(
            os.environ.get("SYNAPSE_ODBC_DRIVER", "").strip()
        ),
    }
    if demo:
        mode = "demo"
    elif gates["SYNAPSE_LIVE_SQL"]:
        mode = "live"
    else:
        mode = "unconfigured"
    ok = mode != "unconfigured"
    stores = {
        "graph": _store_state("SYNAPSE_GRAPH_DB", graph_db_path),
        "memory": _store_state(
            "SYNAPSE_MEMORY_DB", memory_db_path, writable=True
        ),
        "playbook": _store_state(
            "SYNAPSE_PLAYBOOK_DB", playbook_db_path, writable=True
        ),
    }
    checks = [
        {
            "name": "python_3_11_or_newer",
            "ok": sys.version_info >= (3, 11),
        },
        {"name": "mode_configured", "ok": ok},
    ]
    return {
        "schema": "reader.doctor/v1",
        "tool": "synapse",
        "version": __version__,
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()}".strip(),
        "mode": mode,
        "ok": ok,
        "gates": gates,
        "stores": stores,
        "checks": checks,
    }


def _read_input_file(path: str) -> str:
    if path == "-":
        buffer = getattr(sys.stdin, "buffer", None)
        if buffer is not None:
            return buffer.read().decode("utf-8")
        return sys.stdin.read()
    return pathlib.Path(path).read_text(encoding="utf-8")


def _run_doctor(args: argparse.Namespace) -> int:
    payload = _doctor_payload(bool(args.demo))
    _write(format_payload(payload, args.format, compact=args.compact))
    return 0 if payload.get("ok") else 1


def _run_analyze(args: argparse.Namespace) -> int:
    from .contracts import SynapseQueryError
    from .inventory_labels import analyze_sql_contract

    try:
        sql_text = _read_input_file(args.sql_file)
    except (OSError, UnicodeError):
        _emit_error(
            "invalid_sql_file",
            "SQL file could not be read as UTF-8 text",
            compact=args.compact,
        )
        return 2
    try:
        payload = analyze_sql_contract(
            sql_text, expected_sha256=args.expected_sha256
        )
    except SynapseQueryError as exc:
        _emit_error(exc.code, str(exc), compact=args.compact)
        return 2
    _write(format_payload(payload, args.format, compact=args.compact))
    return 0 if payload.get("status") == "ok" else 1


def _resolve_tool_name(name: str) -> str | None:
    from .tool_meta import TOOL_HINTS

    if name in TOOL_HINTS:
        return name
    candidate = f"synapse_{name}"
    if candidate in TOOL_HINTS:
        return candidate
    return None


def _parse_scalar(value: str) -> object:
    text = value.strip()
    if text == "":
        return ""
    try:
        return json.loads(text)
    except ValueError:
        return value


def _parse_call_arguments(
    args: argparse.Namespace,
) -> tuple[dict | None, str | None]:
    if args.arguments is not None:
        try:
            parsed = json.loads(args.arguments)
        except ValueError:
            return None, "arguments must be valid JSON"
        if not isinstance(parsed, dict):
            return None, "arguments JSON must be an object"
        return parsed, None
    if args.arguments_file is not None:
        try:
            text = _read_input_file(args.arguments_file)
        except (OSError, UnicodeError):
            return None, "arguments file could not be read as UTF-8 text"
        try:
            parsed = json.loads(text)
        except ValueError:
            return None, "arguments file must contain valid JSON"
        if not isinstance(parsed, dict):
            return None, "arguments JSON must be an object"
        return parsed, None
    if args.arg:
        result: dict[str, object] = {}
        for item in args.arg:
            if "=" not in item:
                return None, "--arg must use KEY=VALUE syntax"
            key, value = item.split("=", 1)
            key = key.strip()
            if not key:
                return None, "--arg requires a non-empty key"
            result[key] = _parse_scalar(value)
        return result, None
    return {}, None


def _payload_error_code(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if isinstance(error, str) and error:
        return error
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str) and code:
            return code
    return None


def _exit_code_for(payload: object, is_error: bool) -> int:
    code = _payload_error_code(payload)
    if code is not None:
        if code in _POLICY_ERRORS:
            return 3
        if code.startswith("invalid_") or code in _VALIDATION_ERRORS:
            return 2
        return 1
    if is_error or (isinstance(payload, dict) and "error" in payload):
        return 1
    return 0


def _run_call(args: argparse.Namespace) -> int:
    resolved = _resolve_tool_name(args.tool_name)
    if resolved is None:
        _emit_error(
            "invalid_tool",
            f"unknown tool: {args.tool_name}",
            compact=args.compact,
        )
        return 2
    parsed_args, detail = _parse_call_arguments(args)
    if parsed_args is None:
        _emit_error(
            "invalid_arguments",
            detail or "arguments must be a JSON object",
            compact=args.compact,
        )
        return 2
    try:
        # ponytail: lazy server dispatch avoids duplicating 25 handlers and keeps CLI/MCP 100% in sync; extract service layer only if startup budget requires it
        from .adapter import SynapseCatalog
        from .demo import DemoCatalog
        from .server import build_server

        if args.demo:
            source = DemoCatalog()
        else:
            try:
                source = SynapseCatalog.from_env()
            except Exception:
                from .server import _UnavailableCatalog

                source = _UnavailableCatalog()
        server = build_server(source)
        result = asyncio.run(server.call_tool(resolved, parsed_args))
        payload = json.loads(result.content[0].text)
    except Exception:
        print("error: unexpected internal error", file=sys.stderr)
        return 4
    _write(format_payload(payload, args.format, compact=args.compact))
    return _exit_code_for(payload, bool(getattr(result, "is_error", False)))


def _build_parser() -> argparse.ArgumentParser:
    from . import __version__

    parser = argparse.ArgumentParser(
        prog="synapse",
        description=(
            "Standalone read-only CLI for the Synapse MCP catalog and "
            "bounded SAP evidence tools."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"synapse {__version__}",
        help="print the package version and exit",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="use the deterministic synthetic demo catalog",
    )
    parser.add_argument(
        "--format",
        choices=("json", "jsonl", "table", "csv"),
        default="json",
        help="output format (default: json)",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="emit compact JSON when --format json",
    )
    parser.add_argument(
        "--describe",
        action="store_true",
        help="print the CLI and tool catalog as JSON without importing MCP",
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser(
        "doctor",
        help="report local configuration diagnostics without network access",
    )

    analyze = subparsers.add_parser(
        "analyze",
        help="statically analyze SQL text locally without executing it",
    )
    analyze.add_argument(
        "--sql-file",
        required=True,
        help="path to a UTF-8 SQL file, or - for stdin",
    )
    analyze.add_argument(
        "--expected-sha256",
        default=None,
        help="optional expected 64-character SHA-256 digest",
    )

    kg_build = subparsers.add_parser(
        "kg-build",
        help="delegate to synapse_reader.kg_build for local graph snapshots",
    )
    kg_build.add_argument(
        "remainder",
        nargs=argparse.REMAINDER,
        help="arguments forwarded to synapse_reader.kg_build.main",
    )

    call = subparsers.add_parser(
        "call",
        help="invoke one validated MCP tool and print its payload",
    )
    call.add_argument("tool_name", help="full tool name or prefix-stripped alias")
    source = call.add_mutually_exclusive_group()
    source.add_argument(
        "--arguments",
        default=None,
        help="tool arguments as a JSON object string",
    )
    source.add_argument(
        "--arguments-file",
        default=None,
        help="path to a UTF-8 JSON arguments file, or - for stdin",
    )
    source.add_argument(
        "--arg",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="single tool argument; repeatable, value parsed as JSON or text",
    )
    return parser


def _split_kg_build(
    tokens: list[str],
) -> tuple[list[str], list[str]] | None:
    """Split global prefix from verbatim kg-build remainder args."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--format":
            index += 2
            continue
        if token.startswith("--format="):
            index += 1
            continue
        if token in ("--demo", "--compact", "--describe", "--version"):
            index += 1
            continue
        if token == "kg-build":
            return tokens[: index + 1], tokens[index + 1 :]
        return None
    return None


def _help_tool_name(tokens: list[str]) -> str | None:
    if "--help" not in tokens:
        return None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--format":
            index += 2
            continue
        if token.startswith("--format=") or token in (
            "--demo",
            "--compact",
            "--describe",
            "--version",
        ):
            index += 1
            continue
        break
    if index >= len(tokens) or tokens[index] != "call":
        return None
    rest = tokens[index + 1 :]
    if len(rest) < 2 or rest[0].startswith("-") or "--help" not in rest[1:]:
        return None
    return rest[0]


def _schema_type_label(schema: dict) -> str:
    if isinstance(schema.get("type"), str):
        return schema["type"]
    variants = schema.get("anyOf")
    if isinstance(variants, list):
        names = [
            str(item.get("type", "any"))
            for item in variants
            if isinstance(item, dict)
        ]
        if names:
            return " | ".join(names)
    return "any"


def _format_tool_help(name: str, schema: dict) -> str:
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    lines = [name, "", schema.get("description", ""), "", "Parameters:"]
    if properties:
        for param, prop in properties.items():
            flags = ["required" if param in required else "optional"]
            if "default" in prop:
                flags.append(f"default: {json.dumps(prop['default'])}")
            detail = ", ".join([_schema_type_label(prop), *flags])
            lines.append(f"  {param} ({detail})")
    else:
        lines.append("  none")
    lines.extend(["", "Required: " + (", ".join(required) or "none")])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    reconfigure_stdio()
    tokens = list(sys.argv[1:] if argv is None else argv)
    help_tool = _help_tool_name(tokens)
    if help_tool is not None:
        resolved = _resolve_tool_name(help_tool)
        if resolved is None:
            _emit_error(
                "invalid_tool",
                f"unknown tool: {help_tool}",
                compact="--compact" in tokens,
            )
            return 2
        _write(_format_tool_help(resolved, _tool_schemas().get(resolved, {})))
        return 0
    kg_remainder: list[str] | None = None
    parse_tokens = tokens
    split = _split_kg_build(tokens)
    if split is not None:
        parse_tokens, kg_remainder = split
    parser = _build_parser()
    try:
        args = parser.parse_args(parse_tokens)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 2
    if args.describe:
        payload = _describe_payload()
        _write(format_payload(payload, "json", compact=args.compact))
        return 0
    if args.command is None:
        parser.print_help()
        return 2
    if args.command == "doctor":
        return _run_doctor(args)
    if args.command == "analyze":
        return _run_analyze(args)
    if args.command == "kg-build":
        from .kg_build import main as kg_build_main

        remainder = kg_remainder if kg_remainder is not None else args.remainder
        try:
            return int(kg_build_main(remainder) or 0)
        except SystemExit as exc:
            code = exc.code
            return code if isinstance(code, int) else 2
    if args.command == "call":
        return _run_call(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

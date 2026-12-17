"""Pure Synapse catalog validation, reference extraction, and response views.

Zero database, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Sequence

from .contracts import (
    ALLOWED_SCHEMAS,
    ALLOWED_TABLE_TYPES,
    SYNAPSE_REVEAL_SQL_ENV,
    CatalogSource,
    ColumnInfo,
    SchemaObjectCount,
    SynapseQueryError,
    TableSummary,
    ViewDefinition,
)

MAX_OBJECT_NAME_LENGTH = 128
MAX_QUERY_LENGTH = 120
MAX_PAGE = 1000
DEFAULT_MAX_PAGE_SIZE = 100

CATALOG_WARNING = (
    "Read-only Synapse serverless catalog metadata only; no arbitrary SQL "
    "execution and no table data is returned."
)

_OBJECT_NAME_RE = re.compile(r"^[A-Za-z0-9_ -]+$")
DEMO_ALIAS = "demo-synapse"
LIVE_ALIAS = "synapse-ondemand"


def _has_control(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def validate_schema(schema: object, *, allow_none: bool = False) -> str | None:
    """Validate and canonicalize an allowed Synapse schema name."""
    if schema is None:
        if allow_none:
            return None
        raise SynapseQueryError("invalid_schema", "schema is required")
    if not isinstance(schema, str) or not schema.isascii() or not schema.strip() or _has_control(schema):
        raise SynapseQueryError("invalid_schema", "schema must be an allowed schema name")
    canonical = schema.upper()
    if canonical not in ALLOWED_SCHEMAS:
        raise SynapseQueryError(
            "invalid_schema",
            f"schema must be one of: {', '.join(ALLOWED_SCHEMAS)}",
        )
    return canonical


def validate_object_name(name: object, field: str = "table") -> str:
    """Validate a table, view, or column object name without SQL metacharacters."""
    code = f"invalid_{field}"
    if not isinstance(name, str):
        raise SynapseQueryError(code, f"{field} must be a string")
    if not name or not name.strip():
        raise SynapseQueryError(code, f"{field} must not be empty")
    if len(name) > MAX_OBJECT_NAME_LENGTH:
        raise SynapseQueryError(
            code, f"{field} must be at most {MAX_OBJECT_NAME_LENGTH} characters"
        )
    if _has_control(name):
        raise SynapseQueryError(code, f"{field} must not contain control characters")
    if name != name.strip():
        raise SynapseQueryError(
            code, f"{field} must not have leading or trailing whitespace"
        )
    if "--" in name or not _OBJECT_NAME_RE.match(name):
        raise SynapseQueryError(code, f"{field} contains invalid characters")
    return name


def validate_table_type(table_type: object) -> str:
    """Validate a table-type filter against the allowed catalog types."""
    if (
        not isinstance(table_type, str)
        or not table_type.isascii()
        or _has_control(table_type)
        or table_type.upper() not in ALLOWED_TABLE_TYPES
    ):
        raise SynapseQueryError(
            "invalid_table_type",
            f"table_type must be one of: {', '.join(ALLOWED_TABLE_TYPES)}",
        )
    return table_type.upper()


def validate_query_fragment(query: object) -> str | None:
    """Validate an optional free-text name filter fragment."""
    if query is None:
        return None
    if not isinstance(query, str) or _has_control(query):
        raise SynapseQueryError("invalid_query", "query must be a text string")
    stripped = query.strip()
    if not stripped:
        return None
    if len(stripped) > MAX_QUERY_LENGTH:
        raise SynapseQueryError(
            "invalid_query",
            f"query must be at most {MAX_QUERY_LENGTH} characters",
        )
    return stripped


def validate_pagination(
    page: object, page_size: object, *, max_page_size: int = DEFAULT_MAX_PAGE_SIZE
) -> tuple[int, int]:
    """Validate one-based pagination values, rejecting booleans and out-of-range ints."""
    if (
        isinstance(page, bool)
        or not isinstance(page, int)
        or not 1 <= page <= MAX_PAGE
    ):
        raise SynapseQueryError(
            "invalid_pagination", f"page must be an integer between 1 and {MAX_PAGE}"
        )
    if (
        isinstance(page_size, bool)
        or not isinstance(page_size, int)
        or not 1 <= page_size <= max_page_size
    ):
        raise SynapseQueryError(
            "invalid_pagination",
            f"page_size must be an integer between 1 and {max_page_size}",
        )
    return page, page_size


_TOKEN = re.compile(
    r"(?P<space>\s+|--[^\r\n]*)|(?P<block>/\*)|"
    r"(?P<word>[\w@$#]+)|(?P<quote>['\"\[])|(?P<symbol>.)"
)
_COMMENT_MARK = re.compile(r"/\*|\*/")


def _sql_tokens(sql: str):
    """Keep quoted identifiers atomic and distinguish keywords from their text."""
    pos = 0
    while pos < len(sql):
        match = _TOKEN.match(sql, pos)
        kind, value = match.lastgroup, match.group()
        pos = match.end()
        if kind == "space":
            continue
        if kind == "block":
            depth = 1
            for mark in _COMMENT_MARK.finditer(sql, pos):
                depth += 1 if mark.group() == "/*" else -1
                if not depth:
                    pos = mark.end()
                    break
            else:
                return
            continue
        if kind == "quote":
            close = "]" if value == "[" else value
            start = pos
            while True:
                end = sql.find(close, pos)
                if end < 0:
                    return
                pos = end + 1
                if not sql.startswith(close, pos):
                    break
                pos += 1
            if value == "'":
                yield "literal", ""
            else:
                yield "identifier", sql[start:end].replace(close * 2, close)
        else:
            yield kind, value


def extract_sql_references(sql_text: str) -> list[str]:
    """Collect allowed two- and three-part names, including inside subqueries."""
    if not isinstance(sql_text, str):
        return []
    tokens = list(_sql_tokens(sql_text))
    references: set[str] = set()
    for index, (kind, word) in enumerate(tokens):
        if kind != "word" or word.upper() not in {"FROM", "JOIN", "APPLY"}:
            continue
        pos = index + 1
        parts = []
        while pos < len(tokens) and tokens[pos][0] in {"word", "identifier"}:
            parts.append(tokens[pos][1])
            pos += 1
            if pos == len(tokens) or tokens[pos] != ("symbol", "."):
                if len(parts) in (2, 3):
                    schema, name = parts[-2:]
                    if schema.isascii() and schema.upper() in ALLOWED_SCHEMAS and name:
                        references.add(f"{schema.upper()}.{name}")
                break
            if len(parts) == 3:
                break
            pos += 1
    return sorted(references)


def format_catalog_status(
    *,
    source: CatalogSource,
    live_allowed: bool,
    reveal_allowed: bool,
    counts: Sequence[SchemaObjectCount] | None,
    status: str = "ok",
) -> dict[str, Any]:
    """Shape a read-only catalog status payload."""
    if source.is_demo:
        mode = "demo"
    elif not source.live_available():
        mode = "unavailable"
    else:
        mode = "live"
    if status == "source_unavailable":
        mode = "unavailable"
    return {
        "status": status,
        "mode": mode,
        "demo": bool(source.is_demo),
        "live_sql_enabled": bool(live_allowed),
        "reveal_sql_enabled": bool(reveal_allowed),
        "server_name": DEMO_ALIAS if source.is_demo else LIVE_ALIAS,
        "database_name": source.database_name,
        "schemas": [
            {
                "schema": item.schema,
                "table_type": item.table_type,
                "count": item.count,
            }
            for item in (counts or ())
        ],
        "warning": CATALOG_WARNING,
    }


def format_tables_page(
    items: Sequence[TableSummary],
    *,
    total: int,
    has_more: bool,
    page: int,
    page_size: int,
    schema: str | None,
    query: str | None,
    table_type: str,
    demo: bool,
) -> dict[str, Any]:
    """Shape a paginated table listing."""
    return {
        "status": "ok",
        "demo": bool(demo),
        "page": page,
        "page_size": page_size,
        "schema": schema,
        "query": query,
        "table_type": table_type,
        "items": [
            {
                "schema": item.schema,
                "name": item.name,
                "full_name": f"{item.schema}.{item.name}",
                "table_type": item.table_type,
            }
            for item in items
        ],
        "returned": len(items),
        "total": total,
        "has_more": bool(has_more),
    }


def format_columns_page(
    items: Sequence[ColumnInfo],
    *,
    schema: str,
    table: str,
    total: int,
    has_more: bool,
    page: int,
    page_size: int,
    demo: bool,
) -> dict[str, Any]:
    """Shape a paginated column metadata listing."""
    return {
        "status": "ok",
        "demo": bool(demo),
        "schema": schema,
        "table": table,
        "full_name": f"{schema}.{table}",
        "page": page,
        "page_size": page_size,
        "columns": [
            {
                "position": column.position,
                "name": column.name,
                "data_type": column.data_type,
                "max_length": column.max_length,
                "precision": column.precision,
                "scale": column.scale,
                "nullable": column.nullable,
            }
            for column in items
        ],
        "returned": len(items),
        "total": total,
        "has_more": bool(has_more),
    }


def format_view_definition(
    defn: ViewDefinition,
    *,
    include_sql: bool,
    reveal_allowed: bool,
    demo: bool,
) -> dict[str, Any]:
    """Shape view metadata, revealing SQL only with both request and env opt-in."""
    sql_text = (
        defn.definition_sql
        if defn.table_type == "VIEW"
        and isinstance(defn.definition_sql, str)
        and defn.definition_sql.strip()
        else None
    )
    has_sql = sql_text is not None
    payload: dict[str, Any] = {
        "status": "ok",
        "demo": bool(demo),
        "schema": defn.schema,
        "name": defn.name,
        "full_name": f"{defn.schema}.{defn.name}",
        "table_type": defn.table_type,
        "sql_detected": has_sql,
        "sql_length": len(sql_text) if has_sql else 0,
        "sql_sha256": (
            hashlib.sha256(sql_text.encode("utf-8")).hexdigest() if has_sql else None
        ),
        "referenced_objects": extract_sql_references(sql_text) if has_sql else [],
    }
    if has_sql and include_sql and reveal_allowed:
        payload["sql_revealed"] = True
        payload["sql_redacted"] = False
        payload["definition_sql"] = sql_text
    elif has_sql and include_sql:
        payload["sql_revealed"] = False
        payload["sql_redacted"] = True
        payload["sql_reveal_env"] = SYNAPSE_REVEAL_SQL_ENV
    else:
        payload["sql_revealed"] = False
        payload["sql_redacted"] = False
    return payload

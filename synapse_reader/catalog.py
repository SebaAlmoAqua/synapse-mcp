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
_UNTERMINATED_CONSTRUCTS = {
    "'": "single_quoted_literal",
    '"': "double_quoted_identifier",
    "[": "bracketed_identifier",
}


class SqlTokenizationError(ValueError):
    """Raised when SQL tokenization hits an unterminated construct."""

    def __init__(self, construct: str):
        super().__init__(f"unterminated {construct}")
        self.construct = construct


def _sql_tokens(sql: str):
    """Keep quoted identifiers atomic and fail closed on unterminated input."""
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
                raise SqlTokenizationError("block_comment")
            continue
        if kind == "quote":
            close = "]" if value == "[" else value
            start = pos
            while True:
                end = sql.find(close, pos)
                if end < 0:
                    raise SqlTokenizationError(_UNTERMINATED_CONSTRUCTS[value])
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


def sql_sha256(sql_text: str) -> str:
    """Return the lowercase SHA-256 hex digest of exact UTF-8 SQL text."""
    return hashlib.sha256(sql_text.encode("utf-8")).hexdigest()


_SELECT_STOP_WORDS = frozenset(
    {
        "FROM", "INTO", "WHERE", "GROUP", "HAVING", "ORDER",
        "UNION", "EXCEPT", "INTERSECT", "FOR", "OPTION",
    }
)
_ALIAS_FORBIDDEN_WORDS = frozenset(
    {
        "SELECT", "WITH", "TOP", "CASE", "END", "NULL", "TRUE", "FALSE",
        "AND", "OR", "NOT", "IS", "IN", "LIKE", "BETWEEN", "THEN", "ELSE",
        "WHEN", "OVER", "ASC", "DESC", "COLLATE", "AS", "FROM", "WHERE",
        "GROUP", "HAVING", "ORDER", "UNION", "JOIN", "ON", "BY", "INTO",
        "EXCEPT", "INTERSECT", "FOR", "OPTION", "APPLY", "CROSS", "OUTER",
        "INNER", "LEFT", "RIGHT", "FULL", "ALL", "DISTINCT", "EXISTS",
    }
)
_NON_EXPR_END_WORDS = frozenset(
    {
        "AND", "OR", "NOT", "AS", "CASE", "WHEN", "THEN", "ELSE", "IS",
        "IN", "LIKE", "BETWEEN", "OVER", "COLLATE", "DISTINCT", "ALL",
        "CAST", "CONVERT", "FROM", "BY", "ON",
    }
)
_SAFE_COLUMN_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ -]*$")


def _safe_column_name(value: str) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if (
        not name
        or len(name) > MAX_OBJECT_NAME_LENGTH
        or "--" in name
        or not _SAFE_COLUMN_NAME.fullmatch(name)
    ):
        return None
    return name


def _skip_balanced_parens(tokens, index: int) -> int:
    if index >= len(tokens) or tokens[index] != ("symbol", "("):
        return index
    depth = 1
    cursor = index + 1
    while cursor < len(tokens) and depth > 0:
        if tokens[cursor] == ("symbol", "("):
            depth += 1
        elif tokens[cursor] == ("symbol", ")"):
            depth -= 1
        cursor += 1
    return cursor


def _alias_name(token) -> str | None:
    kind, value = token
    if kind == "identifier":
        return _safe_column_name(value)
    if kind == "word":
        if value[:1].isdigit() or value.upper() in _ALIAS_FORBIDDEN_WORDS:
            return None
        return _safe_column_name(value)
    return None


def _identifier_part(token) -> bool:
    kind, value = token
    if kind == "identifier":
        return bool(value.strip())
    if kind == "word":
        return (
            not value[:1].isdigit()
            and value.upper() not in _ALIAS_FORBIDDEN_WORDS
        )
    return False


def _is_wildcard_item(item) -> bool:
    if len(item) == 1 and item[0] == ("symbol", "*"):
        return True
    if len(item) >= 3 and item[-1] == ("symbol", "*") and item[-2] == ("symbol", "."):
        prefix = item[:-2]
        if len(prefix) % 2 == 1:
            for idx, token in enumerate(prefix):
                if idx % 2 == 0 and not _identifier_part(token):
                    return False
                if idx % 2 == 1 and token != ("symbol", "."):
                    return False
            return True
    return False


def _qualified_column_name(item) -> str | None:
    if not item or len(item) % 2 == 0:
        return None
    for idx, token in enumerate(item):
        if idx % 2 == 0 and not _identifier_part(token):
            return None
        if idx % 2 == 1 and token != ("symbol", "."):
            return None
    kind, value = item[-1]
    return _safe_column_name(value)


def _can_end_expression(token) -> bool:
    kind, value = token
    if token == ("symbol", ")"):
        return True
    if kind in {"identifier", "literal"}:
        return True
    if kind == "word":
        return value.upper() == "END" or value.upper() not in _NON_EXPR_END_WORDS
    return False


def _classify_projection_item(item) -> str | None:
    if not item or _is_wildcard_item(item):
        return None
    if len(item) >= 3 and item[1] == ("symbol", "="):
        alias = _alias_name(item[0])
        if alias:
            return alias
    if (
        len(item) >= 3
        and item[-2][0] == "word"
        and item[-2][1].upper() == "AS"
    ):
        alias = _alias_name(item[-1])
        if alias:
            return alias
    column = _qualified_column_name(item)
    if column:
        return column
    if len(item) >= 2 and _can_end_expression(item[-2]):
        return _alias_name(item[-1])
    return None


def extract_select_columns(sql_text: str) -> list[str]:
    """Return ordered, unique, safe output column names of a top-level SELECT.

    Contract: resolves plain or qualified column names and explicit, implicit,
    or assignment aliases of the outer projection (WITH CTE and UNION first
    branch). Wildcards (`*`, `alias.*`), expressions without a resolvable
    alias, non-SELECT statements, and malformed SQL are omitted, so the result
    never invents names or emits raw SQL fragments.
    """
    if not isinstance(sql_text, str) or not sql_text.strip():
        return []
    try:
        tokens = list(_sql_tokens(sql_text))
    except SqlTokenizationError:
        return []
    if not tokens:
        return []
    index = 0
    length = len(tokens)
    while index < length and tokens[index] == ("symbol", ";"):
        index += 1

    if index < length and tokens[index][0] == "word" and tokens[index][1].upper() == "WITH":
        index += 1
        while index < length:
            if tokens[index][0] not in {"word", "identifier"}:
                return []
            index += 1
            if index < length and tokens[index] == ("symbol", "("):
                index = _skip_balanced_parens(tokens, index)
            if not (
                index < length
                and tokens[index][0] == "word"
                and tokens[index][1].upper() == "AS"
            ):
                return []
            index += 1
            if index >= length or tokens[index] != ("symbol", "("):
                return []
            index = _skip_balanced_parens(tokens, index)
            if index < length and tokens[index] == ("symbol", ","):
                index += 1
                continue
            break

    if (
        index + 1 < length
        and tokens[index] == ("symbol", "(")
        and tokens[index + 1][0] == "word"
        and tokens[index + 1][1].upper() == "SELECT"
    ):
        index += 1

    if not (
        index < length
        and tokens[index][0] == "word"
        and tokens[index][1].upper() == "SELECT"
    ):
        return []
    index += 1

    while index < length and tokens[index][0] == "word":
        upper = tokens[index][1].upper()
        if upper in {"DISTINCT", "ALL"}:
            index += 1
            continue
        if upper == "TOP":
            index += 1
            if index < length and tokens[index] == ("symbol", "("):
                index = _skip_balanced_parens(tokens, index)
            elif index < length and tokens[index][0] in {"word", "identifier"}:
                index += 1
            if (
                index < length
                and tokens[index][0] == "word"
                and tokens[index][1].upper() == "PERCENT"
            ):
                index += 1
            if (
                index + 1 < length
                and tokens[index][0] == "word"
                and tokens[index][1].upper() == "WITH"
                and tokens[index + 1][0] == "word"
                and tokens[index + 1][1].upper() == "TIES"
            ):
                index += 2
            continue
        break

    items: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    paren_depth = 0
    case_depth = 0
    while index < length:
        token = tokens[index]
        if paren_depth == 0 and case_depth == 0:
            if token in {("symbol", ";"), ("symbol", ")")}:
                break
            if token[0] == "word" and token[1].upper() in _SELECT_STOP_WORDS:
                break
            if token == ("symbol", ","):
                items.append(current)
                current = []
                index += 1
                continue
        if token == ("symbol", "("):
            paren_depth += 1
        elif token == ("symbol", ")"):
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0 and token[0] == "word":
            upper = token[1].upper()
            if upper == "CASE":
                case_depth += 1
            elif upper == "END" and case_depth > 0:
                case_depth -= 1
        current.append(token)
        index += 1
    if current or items:
        items.append(current)

    names: list[str] = []
    seen: set[str] = set()
    for item in items:
        name = _classify_projection_item(item)
        if name is None:
            continue
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            names.append(name)
    return names


def extract_sql_references(sql_text: str) -> list[str]:
    """Collect allowed two- and three-part names, including inside subqueries."""
    if not isinstance(sql_text, str):
        return []
    tokens = []
    try:
        for token in _sql_tokens(sql_text):
            tokens.append(token)
    except SqlTokenizationError:
        pass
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
        "sql_sha256": sql_sha256(sql_text) if has_sql else None,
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

"""Read-only Knowledge Graph queries, validators, and in-memory demo graph."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .contracts import ALLOWED_SCHEMAS, GraphStoreError, GraphValidationError
from .kg_model import (
    CONFIDENCE_LEVELS,
    EDGE_KINDS,
    FIELD_SOURCES,
    MAX_OBJECT_FIELDS_PER_NODE,
    NODE_KINDS,
    GraphEdge,
    GraphNode,
    GraphSnapshotMeta,
    query_field_tokens,
)
from .kg_sqlite import open_graph_readonly

DEMO_BUILT_AT = "2026-12-17T00:00:00Z"
DEFAULT_SEARCH_MAX_ROWS = 25
DEFAULT_NEIGHBORS_MAX_ROWS = 50
MAX_QUERY_LENGTH = 120
MAX_NODE_ID_LENGTH = 180
MAX_ROWS_LIMIT = 200
MAX_MATCHED_FIELDS = 10
FIELD_TABLES = frozenset({"kg_object_fields", "kg_object_fields_fts"})
_FIELD_SOURCE_RANK = {
    source: index for index, source in enumerate(FIELD_SOURCES)
}
DIRECTIONS = ("in", "out", "both")
GRAPH_WARNING = (
    "Structural Knowledge Graph edges reflect catalog metadata, naming "
    "conventions, and confirmed incident precedents; they do not verify live "
    "rows or prove a current runtime relationship or root cause."
)
GRAPH_STORE_UNREADABLE = "Knowledge graph store is unreadable"

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def _has_control(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def validate_query(query: object) -> str:
    """Validate a bounded free-text Knowledge Graph search query."""
    if not isinstance(query, str) or _has_control(query):
        raise GraphValidationError(
            "invalid_query", "query must be a text string without control characters"
        )
    stripped = query.strip()
    if not stripped:
        raise GraphValidationError("invalid_query", "query must not be empty")
    if len(stripped) > MAX_QUERY_LENGTH:
        raise GraphValidationError(
            "invalid_query",
            f"query must be at most {MAX_QUERY_LENGTH} characters",
        )
    return stripped


def validate_node_kind(kind: object) -> str | None:
    """Validate an optional Knowledge Graph node-kind filter."""
    if kind is None:
        return None
    if not isinstance(kind, str) or kind not in NODE_KINDS:
        raise GraphValidationError(
            "invalid_kind", f"kind must be one of: {', '.join(NODE_KINDS)}"
        )
    return kind


def validate_schema_name(schema_name: object) -> str | None:
    """Validate and canonicalize an optional allowed Synapse schema filter."""
    if schema_name is None:
        return None
    if (
        not isinstance(schema_name, str)
        or not schema_name.isascii()
        or _has_control(schema_name)
        or not schema_name.strip()
    ):
        raise GraphValidationError(
            "invalid_schema",
            f"schema_name must be one of: {', '.join(ALLOWED_SCHEMAS)}",
        )
    canonical = schema_name.upper()
    if canonical not in ALLOWED_SCHEMAS:
        raise GraphValidationError(
            "invalid_schema",
            f"schema_name must be one of: {', '.join(ALLOWED_SCHEMAS)}",
        )
    return canonical


def validate_node_id(
    node_id: object,
    *,
    field: str = "node_id",
    code: str = "invalid_node_id",
) -> str:
    """Validate a strict Knowledge Graph node identifier."""
    if not isinstance(node_id, str) or _has_control(node_id):
        raise GraphValidationError(
            code, f"{field} must be a text string without control characters"
        )
    if not node_id.strip():
        raise GraphValidationError(code, f"{field} must not be empty")
    if len(node_id) > MAX_NODE_ID_LENGTH:
        raise GraphValidationError(
            code, f"{field} must be at most {MAX_NODE_ID_LENGTH} characters"
        )
    return node_id


def validate_direction(direction: object) -> str:
    """Validate a neighbor traversal direction."""
    if not isinstance(direction, str) or direction not in DIRECTIONS:
        raise GraphValidationError(
            "invalid_direction",
            f"direction must be one of: {', '.join(DIRECTIONS)}",
        )
    return direction


def validate_edge_kind(edge_kind: object) -> str | None:
    """Validate an optional Knowledge Graph edge-kind filter."""
    if edge_kind is None:
        return None
    if not isinstance(edge_kind, str) or edge_kind not in EDGE_KINDS:
        raise GraphValidationError(
            "invalid_edge_kind",
            f"edge_kind must be one of: {', '.join(EDGE_KINDS)}",
        )
    return edge_kind


def validate_max_rows(max_rows: object) -> int:
    """Validate a strict bounded row limit, rejecting booleans and floats."""
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS_LIMIT:
        raise GraphValidationError(
            "invalid_max_rows",
            f"max_rows must be an integer between 1 and {MAX_ROWS_LIMIT}",
        )
    return max_rows


def _build_fts5_match_expr(query: str) -> str:
    """Build a safe FTS5 MATCH expression from quoted literal tokens."""
    tokens = _FTS_TOKEN_RE.findall(query)
    quoted = ['"' + token.replace('"', '""') + '"' for token in tokens]
    return " AND ".join(quoted)


def _build_field_fts5_match_expr(query: str) -> str:
    """Build a safe field FTS5 MATCH expression from normalized tokens."""
    tokens = query_field_tokens(query)
    quoted = ['"' + token.replace('"', '""') + '"' for token in tokens]
    return " AND ".join(quoted)


@lru_cache(maxsize=1)
def _demo_graph_inputs():
    from .kg_build import build_demo_graph_inputs

    return build_demo_graph_inputs()


@lru_cache(maxsize=1)
def _demo_object_fields():
    from .kg_build import build_object_fields

    return build_object_fields(_demo_graph_inputs())


@lru_cache(maxsize=1)
def _demo_graph_snapshot() -> tuple[
    tuple[GraphNode, ...], tuple[GraphEdge, ...], GraphSnapshotMeta
]:
    from .kg_build import build_graph

    return build_graph(_demo_graph_inputs(), built_at=DEMO_BUILT_AT)


@dataclass(frozen=True)
class GraphData:
    """In-memory read-only view used by traversal and demo queries."""

    mode: str
    meta: dict[str, Any]
    nodes: dict[str, dict[str, Any]]
    edges: tuple[dict[str, Any], ...]
    fields: tuple[dict[str, Any], ...] = ()


def _attributes_dict(attributes: object) -> dict[str, str]:
    return {key: value for key, value in attributes}  # type: ignore[misc]


def _node_payload(
    node_id: str,
    kind: str,
    name: str,
    schema_name: str | None,
    summary: str,
    attributes: dict[str, str],
) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "kind": kind,
        "name": name,
        "schema_name": schema_name,
        "summary": summary,
        "attributes": attributes,
    }


def _node_from_graph_node(node: GraphNode) -> dict[str, Any]:
    return _node_payload(
        node.node_id,
        node.kind,
        node.name,
        node.schema_name,
        node.summary,
        _attributes_dict(node.attributes),
    )


def _decode_attributes(raw: object) -> dict[str, str]:
    if not isinstance(raw, str):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE) from None
    if not isinstance(parsed, list):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    attributes: dict[str, str] = {}
    for item in parsed:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], str)
        ):
            raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
        attributes[item[0]] = item[1]
    return attributes


def _node_from_row(row: Any) -> dict[str, Any]:
    node_id, kind, name, schema_name, summary, attributes_json = row
    if not all(isinstance(value, str) for value in (node_id, kind, name, summary)):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    if kind not in NODE_KINDS:
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    if schema_name is not None and not isinstance(schema_name, str):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    return _node_payload(
        node_id,
        kind,
        name,
        schema_name,
        summary,
        _decode_attributes(attributes_json),
    )


def _edge_from_row(row: Any) -> dict[str, Any]:
    source_id, target_id, kind, confidence, detail = row
    if not all(
        isinstance(value, str)
        for value in (source_id, target_id, kind, confidence, detail)
    ):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    if kind not in EDGE_KINDS or confidence not in CONFIDENCE_LEVELS:
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    return {
        "source_id": source_id,
        "target_id": target_id,
        "kind": kind,
        "confidence": confidence,
        "detail": detail,
    }


def _meta_text(meta: dict[str, str], key: str) -> str:
    value = meta.get(key)
    if not isinstance(value, str) or not value:
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    return value


def _meta_int(meta: dict[str, str], key: str) -> int:
    raw = _meta_text(meta, key)
    try:
        value = int(raw)
    except ValueError:
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE) from None
    if value < 0:
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    return value


def _parse_counts(raw: object, kinds: tuple[str, ...]) -> dict[str, int]:
    if not isinstance(raw, str):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE) from None
    if not isinstance(parsed, dict):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    counts: dict[str, int] = {}
    for kind in kinds:
        value = parsed.get(kind, 0)
        if type(value) is not int or value < 0:
            raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
        counts[kind] = value
    if any(key not in kinds for key in parsed):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    return counts


def _meta_fields(meta: dict[str, str]) -> dict[str, Any]:
    return {
        "schema_version": _meta_text(meta, "schema_version"),
        "graph_hash": _meta_text(meta, "graph_hash"),
        "built_at": _meta_text(meta, "built_at"),
        "source_mode": _meta_text(meta, "source_mode"),
        "node_count": _meta_int(meta, "node_count"),
        "edge_count": _meta_int(meta, "edge_count"),
        "counts_by_node_kind": _parse_counts(
            meta.get("counts_by_node_kind"), NODE_KINDS
        ),
        "counts_by_edge_kind": _parse_counts(
            meta.get("counts_by_edge_kind"), EDGE_KINDS
        ),
    }


@lru_cache(maxsize=1)
def _field_from_row(row: Any) -> dict[str, Any]:
    node_id, field_name, field_source, search_text = row
    if not all(
        isinstance(value, str)
        for value in (node_id, field_name, field_source, search_text)
    ):
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    if field_source not in _FIELD_SOURCE_RANK:
        raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
    return {
        "node_id": node_id,
        "name": field_name,
        "source": field_source,
        "search_text": search_text,
    }


def _format_matched_fields(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: dict[tuple[str, str], dict[str, str]] = {}
    for entry in entries:
        name = entry.get("name")
        source = entry.get("source")
        if not isinstance(name, str) or not isinstance(source, str):
            continue
        key = (name.casefold(), source)
        if key not in deduped:
            deduped[key] = {"name": name, "source": source}
    ordered = sorted(
        deduped.values(),
        key=lambda item: (
            _FIELD_SOURCE_RANK.get(item["source"], len(_FIELD_SOURCE_RANK)),
            item["name"].casefold(),
            item["name"],
        ),
    )
    return ordered[:MAX_MATCHED_FIELDS]


@lru_cache(maxsize=1)
def _demo_graph_data() -> GraphData:
    nodes, edges, meta = _demo_graph_snapshot()
    fields = tuple(
        {
            "node_id": field.node_id,
            "name": field.field_name,
            "source": field.field_source,
            "search_text": field.search_text,
        }
        for field in _demo_object_fields()
    )
    meta_fields = {
        "schema_version": meta.schema_version,
        "graph_hash": meta.graph_hash,
        "built_at": meta.built_at,
        "source_mode": meta.source_mode,
        "node_count": meta.node_count,
        "edge_count": meta.edge_count,
        "field_count": len(fields),
        "counts_by_node_kind": dict(meta.counts_by_node_kind),
        "counts_by_edge_kind": dict(meta.counts_by_edge_kind),
    }
    node_map = {node.node_id: _node_from_graph_node(node) for node in nodes}
    edge_list = tuple(
        {
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "kind": edge.kind,
            "confidence": edge.confidence,
            "detail": edge.detail,
        }
        for edge in edges
    )
    return GraphData("demo", meta_fields, node_map, edge_list, fields)


def _table_names(con: sqlite3.Connection, names: frozenset[str]) -> set[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN (%s)"
        % ",".join("?" for _ in names),
        tuple(sorted(names)),
    ).fetchall()
    return {row[0] for row in rows if isinstance(row[0], str)}


def _load_live_fields(con: sqlite3.Connection) -> tuple[dict[str, Any], ...]:
    if not FIELD_TABLES <= _table_names(con, FIELD_TABLES):
        return ()
    rows = con.execute(
        "SELECT node_id, field_name, field_source, search_text "
        "FROM kg_object_fields ORDER BY node_id, field_name, field_source"
    ).fetchall()
    return tuple(_field_from_row(row) for row in rows)


def _load_live_graph_data(db_path: Path) -> GraphData | None:
    with open_graph_readonly(db_path) as opened:
        if opened is None:
            return None
        con, _sqlite_path, meta_raw = opened
        meta = _meta_fields(meta_raw)
        node_map: dict[str, dict[str, Any]] = {}
        for row in con.execute(
            "SELECT node_id, kind, name, schema_name, summary, attributes_json "
            "FROM kg_nodes ORDER BY node_id"
        ).fetchall():
            node = _node_from_row(row)
            node_map[node["node_id"]] = node
        edge_list = tuple(
            _edge_from_row(row)
            for row in con.execute(
                "SELECT source_id, target_id, kind, confidence, detail "
                "FROM kg_edges ORDER BY source_id, target_id, kind"
            ).fetchall()
        )
        fields = _load_live_fields(con)
        meta["field_count"] = len(fields)
        return GraphData("live", meta, node_map, edge_list, fields)


def load_graph_data(
    db_path: Path | None, *, demo_mode: bool = False
) -> tuple[str, GraphData | None]:
    """Resolve the active graph into memory without creating files."""
    if demo_mode:
        return "ok", _demo_graph_data()
    if db_path is None:
        return "not_configured", None
    if not isinstance(db_path, Path):
        raise GraphValidationError(
            "invalid_graph_path", "graph database path must be a Path"
        )
    data = _load_live_graph_data(db_path)
    if data is None:
        return "not_built", None
    return "ok", data


def graph_status(
    db_path: Path | None, *, demo_mode: bool = False
) -> dict[str, Any]:
    """Report Knowledge Graph snapshot metadata without leaking paths."""
    if demo_mode:
        meta = _demo_graph_data().meta
        return {
            "status": "ok",
            "mode": "demo",
            "demo": True,
            "configured": True,
            "built": True,
            **meta,
        }
    if db_path is None:
        return {
            "status": "not_configured",
            "mode": "live",
            "demo": False,
            "configured": False,
            "built": False,
            "field_count": 0,
        }
    if not isinstance(db_path, Path):
        raise GraphValidationError(
            "invalid_graph_path", "graph database path must be a Path"
        )
    with open_graph_readonly(db_path) as opened:
        if opened is None:
            return {
                "status": "not_built",
                "mode": "live",
                "demo": False,
                "configured": True,
                "built": False,
                "field_count": 0,
            }
        con, _sqlite_path, meta_raw = opened
        meta = _meta_fields(meta_raw)
        field_count = 0
        if "kg_object_fields" in _table_names(con, FIELD_TABLES):
            row = con.execute(
                "SELECT COUNT(*) FROM kg_object_fields"
            ).fetchone()
            if row is None or type(row[0]) is not int or row[0] < 0:
                raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
            field_count = row[0]
        meta["field_count"] = field_count
        node_counts = {kind: 0 for kind in NODE_KINDS}
        for row in con.execute(
            "SELECT kind, COUNT(*) FROM kg_nodes GROUP BY kind"
        ).fetchall():
            kind, count = row[0], row[1]
            if kind not in node_counts or type(count) is not int:
                raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
            node_counts[kind] = count
        edge_counts = {kind: 0 for kind in EDGE_KINDS}
        for row in con.execute(
            "SELECT kind, COUNT(*) FROM kg_edges GROUP BY kind"
        ).fetchall():
            kind, count = row[0], row[1]
            if kind not in edge_counts or type(count) is not int:
                raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
            edge_counts[kind] = count
        meta["counts_by_node_kind"] = node_counts
        meta["counts_by_edge_kind"] = edge_counts
        return {
            "status": "ok",
            "mode": "live",
            "demo": False,
            "configured": True,
            "built": True,
            **meta,
        }


def _matching_fields_for_node(
    fields_by_node: dict[str, list[dict[str, Any]]],
    node_id: str,
    query_tokens: tuple[str, ...],
) -> list[dict[str, Any]]:
    if not query_tokens:
        return []
    matched: list[dict[str, Any]] = []
    for field in fields_by_node.get(node_id, ()):
        search_text = field.get("search_text")
        if not isinstance(search_text, str):
            continue
        field_tokens = set(search_text.split())
        if all(token in field_tokens for token in query_tokens):
            matched.append({"name": field["name"], "source": field["source"]})
    return _format_matched_fields(matched)


def _search_in_memory(
    data: GraphData,
    query: str,
    kind: str | None,
    schema_name: str | None,
) -> list[dict[str, Any]]:
    query_cf = query.casefold()
    query_tokens = query_field_tokens(query)
    fields_by_node: dict[str, list[dict[str, Any]]] = {}
    for field in data.fields:
        fields_by_node.setdefault(field["node_id"], []).append(field)
    ranked: list[tuple[int, dict[str, Any]]] = []
    for node in data.nodes.values():
        if kind is not None and node["kind"] != kind:
            continue
        if schema_name is not None and node["schema_name"] != schema_name:
            continue
        matched_fields = _matching_fields_for_node(
            fields_by_node, node["node_id"], query_tokens
        )
        if node["node_id"] == query:
            score = 0
        elif node["name"].casefold() == query_cf:
            score = 1
        else:
            haystacks = (
                node["node_id"],
                node["name"],
                node["summary"],
                node["schema_name"] or "",
            )
            if not any(query_cf in value.casefold() for value in haystacks):
                if not matched_fields:
                    continue
            score = 2
        ranked.append((score, {**node, "matched_fields": matched_fields}))
    ranked.sort(key=lambda pair: (pair[0], pair[1]["node_id"]))
    return [node for _, node in ranked]


def _merge_candidate(
    candidates: dict[str, tuple[int, dict[str, Any]]],
    node: dict[str, Any],
    score: int,
) -> None:
    node_id = node["node_id"]
    current = candidates.get(node_id)
    if current is None or (score, node_id) < (current[0], node_id):
        candidates[node_id] = (score, node)


def _search_sqlite(
    con: sqlite3.Connection,
    query: str,
    kind: str | None,
    schema_name: str | None,
    max_rows: int,
) -> tuple[list[dict[str, Any]], bool]:
    fetch_limit = max_rows + 1
    filter_clauses: list[str] = []
    filter_params: list[Any] = []
    if kind is not None:
        filter_clauses.append("kind = ?")
        filter_params.append(kind)
    if schema_name is not None:
        filter_clauses.append("schema_name = ?")
        filter_params.append(schema_name)
    filter_sql = (
        " AND " + " AND ".join(filter_clauses) if filter_clauses else ""
    )
    columns = "node_id, kind, name, schema_name, summary, attributes_json"
    candidates: dict[str, tuple[int, dict[str, Any]]] = {}

    exact_rows = con.execute(
        f"SELECT {columns} FROM kg_nodes "
        f"WHERE (node_id = ? OR LOWER(name) = LOWER(?)){filter_sql} "
        f"ORDER BY node_id LIMIT ?",
        [query, query, *filter_params, fetch_limit],
    ).fetchall()
    for row in exact_rows:
        node = _node_from_row(row)
        if node["node_id"] == query:
            score = 0
        elif node["name"].casefold() == query.casefold():
            score = 1
        else:
            score = 2
        _merge_candidate(candidates, node, score)

    fts_expr = _build_fts5_match_expr(query)
    if fts_expr:
        fts_clauses = [
            "n.node_id IN (SELECT node_id FROM kg_nodes_fts WHERE kg_nodes_fts MATCH ?)"
        ]
        fts_params: list[Any] = [fts_expr]
        if kind is not None:
            fts_clauses.append("n.kind = ?")
            fts_params.append(kind)
        if schema_name is not None:
            fts_clauses.append("n.schema_name = ?")
            fts_params.append(schema_name)
        fts_sql = (
            f"SELECT n.{columns.replace(', ', ', n.')} FROM kg_nodes n "
            f"WHERE {' AND '.join(fts_clauses)} ORDER BY n.node_id LIMIT ?"
        )
        try:
            fts_rows = con.execute(fts_sql, [*fts_params, fetch_limit]).fetchall()
        except sqlite3.OperationalError:
            fts_rows = []
        for row in fts_rows:
            _merge_candidate(candidates, _node_from_row(row), 2)

    substring_params = [query, query, query, query]
    substring_sql = (
        f"SELECT {columns} FROM kg_nodes WHERE ("
        "INSTR(LOWER(name), LOWER(?)) > 0 OR "
        "INSTR(LOWER(node_id), LOWER(?)) > 0 OR "
        "INSTR(LOWER(summary), LOWER(?)) > 0 OR "
        "INSTR(LOWER(COALESCE(schema_name, '')), LOWER(?)) > 0"
        f"){filter_sql} ORDER BY node_id LIMIT ?"
    )
    for row in con.execute(
        substring_sql, [*substring_params, *filter_params, fetch_limit]
    ).fetchall():
        _merge_candidate(candidates, _node_from_row(row), 2)

    field_matches: dict[str, list[dict[str, Any]]] = {}
    if FIELD_TABLES <= _table_names(con, FIELD_TABLES):
        field_expr = _build_field_fts5_match_expr(query)
        if field_expr:
            field_clauses = ["kg_object_fields_fts MATCH ?"]
            field_params: list[Any] = [field_expr]
            if kind is not None:
                field_clauses.append("n.kind = ?")
                field_params.append(kind)
            if schema_name is not None:
                field_clauses.append("n.schema_name = ?")
                field_params.append(schema_name)
            field_limit = max_rows * MAX_OBJECT_FIELDS_PER_NODE + 1
            field_sql = (
                f"SELECT n.{columns.replace(', ', ', n.')}, "
                "kg_object_fields_fts.field_name, "
                "kg_object_fields_fts.field_source "
                "FROM kg_object_fields_fts "
                "JOIN kg_nodes n ON n.node_id = kg_object_fields_fts.node_id "
                f"WHERE {' AND '.join(field_clauses)} "
                "ORDER BY n.node_id, kg_object_fields_fts.field_name, "
                "kg_object_fields_fts.field_source LIMIT ?"
            )
            for row in con.execute(
                field_sql, [*field_params, field_limit]
            ).fetchall():
                node = _node_from_row(row[:6])
                field_name, field_source = row[6], row[7]
                if (
                    not isinstance(field_name, str)
                    or field_source not in _FIELD_SOURCE_RANK
                ):
                    raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
                field_matches.setdefault(node["node_id"], []).append(
                    {"name": field_name, "source": field_source}
                )
                _merge_candidate(candidates, node, 2)

    ordered = sorted(
        candidates.values(), key=lambda pair: (pair[0], pair[1]["node_id"])
    )
    truncated = len(ordered) > max_rows
    items: list[dict[str, Any]] = []
    for _, node in ordered[:max_rows]:
        node_id = node["node_id"]
        matched_fields = _format_matched_fields(
            field_matches.get(node_id, [])
        )
        items.append({**node, "matched_fields": matched_fields})
    return items, truncated


def graph_search(
    db_path: Path | None,
    query: object,
    *,
    kind: object = None,
    schema_name: object = None,
    max_rows: object = DEFAULT_SEARCH_MAX_ROWS,
    demo_mode: bool = False,
) -> dict[str, Any]:
    """Search Knowledge Graph nodes with exact-first ranking and safe filters."""
    normalized_query = validate_query(query)
    normalized_kind = validate_node_kind(kind)
    normalized_schema = validate_schema_name(schema_name)
    limit = validate_max_rows(max_rows)
    base: dict[str, Any] = {
        "query": normalized_query,
        "kind": normalized_kind,
        "schema_name": normalized_schema,
    }
    if demo_mode:
        data = _demo_graph_data()
        found = _search_in_memory(
            data, normalized_query, normalized_kind, normalized_schema
        )
        truncated = len(found) > limit
        items = found[:limit]
        return {
            "status": "ok" if items else "no_matching_evidence",
            "mode": "demo",
            "demo": True,
            **base,
            "items": items,
            "returned": len(items),
            "truncated": truncated,
        }
    if db_path is None:
        return {
            "status": "not_configured",
            "mode": "live",
            "demo": False,
            **base,
            "items": [],
            "returned": 0,
            "truncated": False,
        }
    if not isinstance(db_path, Path):
        raise GraphValidationError(
            "invalid_graph_path", "graph database path must be a Path"
        )
    with open_graph_readonly(db_path) as opened:
        if opened is None:
            return {
                "status": "not_built",
                "mode": "live",
                "demo": False,
                **base,
                "items": [],
                "returned": 0,
                "truncated": False,
            }
        con, _sqlite_path, _meta = opened
        items, truncated = _search_sqlite(
            con, normalized_query, normalized_kind, normalized_schema, limit
        )
    return {
        "status": "ok" if items else "no_matching_evidence",
        "mode": "live",
        "demo": False,
        **base,
        "items": items,
        "returned": len(items),
        "truncated": truncated,
    }


def _neighbor_entry(
    direction: str,
    edge: dict[str, Any],
    neighbor: dict[str, Any],
) -> dict[str, Any]:
    return {
        "direction": direction,
        "edge_kind": edge["kind"],
        "confidence": edge["confidence"],
        "detail": edge["detail"],
        "neighbor": neighbor,
    }


def _neighbors_in_memory(
    data: GraphData,
    node_id: str,
    direction: str,
    edge_kind: str | None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for edge in data.edges:
        if edge_kind is not None and edge["kind"] != edge_kind:
            continue
        if direction in ("out", "both") and edge["source_id"] == node_id:
            neighbor = data.nodes.get(edge["target_id"])
            if neighbor is not None:
                entries.append(_neighbor_entry("out", edge, neighbor))
        if direction in ("in", "both") and edge["target_id"] == node_id:
            neighbor = data.nodes.get(edge["source_id"])
            if neighbor is not None:
                entries.append(_neighbor_entry("in", edge, neighbor))
    entries.sort(
        key=lambda entry: (
            entry["direction"],
            entry["edge_kind"],
            entry["neighbor"]["node_id"],
        )
    )
    return entries


def _neighbors_sqlite(
    con: sqlite3.Connection,
    node_id: str,
    direction: str,
    edge_kind: str | None,
    max_rows: int,
) -> list[dict[str, Any]]:
    fetch_limit = max_rows + 1
    raw: list[tuple[str, str, str, str, str]] = []
    if direction in ("out", "both"):
        sql = "SELECT target_id, kind, confidence, detail FROM kg_edges WHERE source_id = ?"
        params: list[Any] = [node_id]
        if edge_kind is not None:
            sql += " AND kind = ?"
            params.append(edge_kind)
        sql += " ORDER BY kind, target_id LIMIT ?"
        params.append(fetch_limit)
        for row in con.execute(sql, params).fetchall():
            raw.append(("out", row[1], row[0], row[2], row[3]))
    if direction in ("in", "both"):
        sql = "SELECT source_id, kind, confidence, detail FROM kg_edges WHERE target_id = ?"
        params = [node_id]
        if edge_kind is not None:
            sql += " AND kind = ?"
            params.append(edge_kind)
        sql += " ORDER BY kind, source_id LIMIT ?"
        params.append(fetch_limit)
        for row in con.execute(sql, params).fetchall():
            raw.append(("in", row[1], row[0], row[2], row[3]))
    raw.sort(key=lambda item: (item[0], item[1], item[2]))
    entries: list[dict[str, Any]] = []
    for direction_value, kind_value, neighbor_id, confidence, detail in raw:
        if not all(
            isinstance(value, str)
            for value in (direction_value, kind_value, neighbor_id, confidence, detail)
        ):
            raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
        if kind_value not in EDGE_KINDS or confidence not in CONFIDENCE_LEVELS:
            raise GraphStoreError("source_error", GRAPH_STORE_UNREADABLE)
        row = con.execute(
            "SELECT node_id, kind, name, schema_name, summary, attributes_json "
            "FROM kg_nodes WHERE node_id = ?",
            (neighbor_id,),
        ).fetchone()
        if row is None:
            continue
        edge = {
            "kind": kind_value,
            "confidence": confidence,
            "detail": detail,
        }
        entries.append(_neighbor_entry(direction_value, edge, _node_from_row(row)))
    return entries


def graph_neighbors(
    db_path: Path | None,
    node_id: object,
    *,
    direction: object = "both",
    edge_kind: object = None,
    max_rows: object = DEFAULT_NEIGHBORS_MAX_ROWS,
    demo_mode: bool = False,
) -> dict[str, Any]:
    """List bounded one-hop neighbors of one Knowledge Graph node."""
    normalized_node_id = validate_node_id(node_id)
    normalized_direction = validate_direction(direction)
    normalized_edge_kind = validate_edge_kind(edge_kind)
    limit = validate_max_rows(max_rows)
    base: dict[str, Any] = {
        "node_id": normalized_node_id,
        "direction": normalized_direction,
        "edge_kind": normalized_edge_kind,
    }
    if demo_mode:
        data = _demo_graph_data()
        node = data.nodes.get(normalized_node_id)
        if node is None:
            return {
                "status": "not_found",
                "mode": "demo",
                "demo": True,
                **base,
                "node": None,
                "neighbors": [],
                "returned": 0,
                "truncated": False,
            }
        entries = _neighbors_in_memory(
            data, normalized_node_id, normalized_direction, normalized_edge_kind
        )
        truncated = len(entries) > limit
        entries = entries[:limit]
        return {
            "status": "ok",
            "mode": "demo",
            "demo": True,
            **base,
            "node": node,
            "neighbors": entries,
            "returned": len(entries),
            "truncated": truncated,
        }
    if db_path is None:
        return {
            "status": "not_configured",
            "mode": "live",
            "demo": False,
            **base,
            "node": None,
            "neighbors": [],
            "returned": 0,
            "truncated": False,
        }
    if not isinstance(db_path, Path):
        raise GraphValidationError(
            "invalid_graph_path", "graph database path must be a Path"
        )
    with open_graph_readonly(db_path) as opened:
        if opened is None:
            return {
                "status": "not_built",
                "mode": "live",
                "demo": False,
                **base,
                "node": None,
                "neighbors": [],
                "returned": 0,
                "truncated": False,
            }
        con, _sqlite_path, _meta = opened
        row = con.execute(
            "SELECT node_id, kind, name, schema_name, summary, attributes_json "
            "FROM kg_nodes WHERE node_id = ?",
            (normalized_node_id,),
        ).fetchone()
        if row is None:
            return {
                "status": "not_found",
                "mode": "live",
                "demo": False,
                **base,
                "node": None,
                "neighbors": [],
                "returned": 0,
                "truncated": False,
            }
        node = _node_from_row(row)
        entries = _neighbors_sqlite(
            con,
            normalized_node_id,
            normalized_direction,
            normalized_edge_kind,
            limit,
        )
    truncated = len(entries) > limit
    entries = entries[:limit]
    return {
        "status": "ok",
        "mode": "live",
        "demo": False,
        **base,
        "node": node,
        "neighbors": entries,
        "returned": len(entries),
        "truncated": truncated,
    }

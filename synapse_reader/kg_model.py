"""Pure domain types, path gates, and canonical IDs for the Knowledge Graph.

Zero SQLite, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .contracts import (
    SYNAPSE_GRAPH_BUILD_ENV,
    SYNAPSE_GRAPH_DB_ENV,
    ColumnInfo,
    GraphValidationError,
    MemoryRevision,
    MemoryValidationError,
    TableSummary,
    ViewDefinition,
)
from .incident_memory import validate_store_path_str

SCHEMA_VERSION = "1.1"
READABLE_SCHEMA_VERSIONS = frozenset({"1.0", "1.1"})
FIELD_SOURCES = ("catalog_column", "sql_select")
MAX_FIELD_NAME_LENGTH = 128
MAX_OBJECT_FIELDS_PER_NODE = 64
MAX_GRAPH_OBJECT_FIELDS = 5000
SENSITIVE_FIELD_NAMES = frozenset(
    {
        "id_usuario",
        "usuario",
        "nombre_usuario",
        "ernam",
        "aenam",
        "mcname1",
        "mcstreet",
        "namelist",
        "user4",
    }
)
NODE_KINDS = ("schema", "table", "view", "domain_key", "incident_hint")
EDGE_KINDS = (
    "belongs_to_schema",
    "view_over_object",
    "has_join_key",
    "has_incident_hint",
)
CONFIDENCE_LEVELS = ("exact", "inferred", "hint")
DOMAIN_KEYS: dict[str, str] = {
    "sap_material": "SAP material identifier shared across BW and IND objects.",
    "innova_code": "Innova product/material code used by Marel Innova.",
    "traceable_lot": "Traceable production lot used by Innova and labels.",
    "sap_lot": "SAP lot identifier used by MB51 movements and stock.",
    "plant": "SAP plant or center code.",
    "storage_location": "SAP storage location or warehouse code.",
    "production_order": "SAP production or process order number.",
    "reservation": "SAP reservation identifier.",
    "sernapesca": "SERNAPESCA regulatory certification code.",
    "f5_harvest": "Harvest F5 record identifier.",
    "shoplogix_machine": "Shoplogix machine or production line identifier.",
}


@dataclass(frozen=True)
class GraphNode:
    node_id: str
    kind: str
    name: str
    schema_name: str | None = None
    summary: str = ""
    attributes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class GraphEdge:
    source_id: str
    target_id: str
    kind: str
    confidence: str = "exact"
    detail: str = ""


@dataclass(frozen=True)
class ObjectField:
    node_id: str
    field_name: str
    field_source: str
    search_text: str = ""


def is_sensitive_field_name(name: object) -> bool:
    """True for user-identity or address fields that must never be indexed."""
    if not isinstance(name, str):
        return False
    lowered = name.strip().casefold()
    return lowered in SENSITIVE_FIELD_NAMES or lowered.startswith("addr")


def sanitize_field_name(raw: object) -> str | None:
    """Return a bounded, single-line safe display field name or None."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.replace("\u00a0", " ").strip()
    if not cleaned or len(cleaned) > MAX_FIELD_NAME_LENGTH:
        return None
    if not (cleaned[0].isalnum() or cleaned[0] == "_"):
        return None
    for ch in cleaned:
        if ch in " _-":
            continue
        if ch.isalnum():
            continue
        return None
    return cleaned


def _normalized_field_tokens(value: object) -> tuple[str, ...]:
    if not isinstance(value, str):
        return ()
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", stripped)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    tokens: list[str] = []
    seen: set[str] = set()
    for token in re.findall(r"[A-Za-z0-9]+", spaced):
        lowered = token.casefold()
        if lowered not in seen:
            seen.add(lowered)
            tokens.append(lowered)
    return tuple(tokens)


def field_search_text(field_name: object) -> str:
    """Return deterministic diacritic-free split and compact search tokens."""
    tokens = _normalized_field_tokens(field_name)
    if not tokens:
        return ""
    compact = "".join(tokens)
    ordered = list(tokens)
    if compact not in tokens:
        ordered.append(compact)
    return " ".join(ordered)


def query_field_tokens(query: object) -> tuple[str, ...]:
    """Tokenize a caller query for CamelCase and diacritic-insensitive fields."""
    return _normalized_field_tokens(query)


def canonical_object_fields(
    fields: Sequence[object],
    *,
    allowed_node_ids: frozenset[str] | None = None,
) -> tuple[ObjectField, ...]:
    """Validate, deduplicate, order, and bound indexed object fields."""
    chosen: dict[tuple[str, str], ObjectField] = {}
    source_rank = {source: index for index, source in enumerate(FIELD_SOURCES)}
    for field in fields:
        if not isinstance(field, ObjectField):
            continue
        if not isinstance(field.node_id, str):
            continue
        node_id = field.node_id.strip()
        if not node_id or len(node_id) > 180:
            continue
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in node_id):
            continue
        if allowed_node_ids is not None and node_id not in allowed_node_ids:
            continue
        source = field.field_source
        if not isinstance(source, str) or source not in source_rank:
            continue
        name = sanitize_field_name(field.field_name)
        if name is None or is_sensitive_field_name(name):
            continue
        record = ObjectField(
            node_id, name, source, field_search_text(name)
        )
        key = (node_id, name.casefold())
        existing = chosen.get(key)
        if existing is None or (
            (source_rank[source], name)
            < (source_rank[existing.field_source], existing.field_name)
        ):
            chosen[key] = record
    ordered = sorted(
        chosen.values(),
        key=lambda item: (
            item.node_id,
            item.field_name.casefold(),
            item.field_name,
            source_rank[item.field_source],
        ),
    )
    bounded: list[ObjectField] = []
    per_node: dict[str, int] = {}
    for field in ordered:
        if len(bounded) >= MAX_GRAPH_OBJECT_FIELDS:
            break
        if per_node.get(field.node_id, 0) >= MAX_OBJECT_FIELDS_PER_NODE:
            continue
        per_node[field.node_id] = per_node.get(field.node_id, 0) + 1
        bounded.append(field)
    return tuple(bounded)


@dataclass(frozen=True)
class ObjectColumns:
    schema: str
    name: str
    columns: tuple[ColumnInfo, ...]


@dataclass(frozen=True)
class GraphInputs:
    objects: tuple[TableSummary, ...]
    object_columns: tuple[ObjectColumns, ...] = ()
    view_definitions: tuple[ViewDefinition, ...] = ()
    incident_hints: tuple[MemoryRevision, ...] = ()
    source_mode: str = "live"


@dataclass(frozen=True)
class GraphSnapshotMeta:
    schema_version: str
    graph_hash: str
    built_at: str
    source_mode: str
    node_count: int
    edge_count: int
    counts_by_node_kind: dict[str, int]
    counts_by_edge_kind: dict[str, int]


def schema_node_id(schema: str) -> str:
    return f"schema:{schema}"


def object_node_id(schema: str, name: str, table_type: str = "BASE TABLE") -> str:
    kind = "view" if str(table_type).upper() == "VIEW" else "table"
    return f"{kind}:{schema}.{name}"


def domain_key_node_id(key: str) -> str:
    return f"domain_key:{key}"


def incident_hint_node_id(case_id: str) -> str:
    return f"incident_hint:{case_id}"


def graph_build_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the operator explicitly opted in with the literal '1'."""
    source = os.environ if environ is None else environ
    raw = source.get(SYNAPSE_GRAPH_BUILD_ENV)
    return isinstance(raw, str) and raw.strip() == "1"


def validate_graph_path_str(raw: object) -> Path:
    """Validate a Knowledge Graph store path string before filesystem access."""
    try:
        return validate_store_path_str(raw)
    except MemoryValidationError:
        raise GraphValidationError(
            "invalid_graph_path",
            "SYNAPSE_GRAPH_DB must be a safe absolute filesystem path",
        ) from None


def graph_db_path(environ: Mapping[str, str] | None = None) -> Path | None:
    """Resolve SYNAPSE_GRAPH_DB to a validated absolute path when configured."""
    source = os.environ if environ is None else environ
    raw = source.get(SYNAPSE_GRAPH_DB_ENV)
    if raw is None:
        return None
    return validate_graph_path_str(raw)


def canonical_graph_hash(
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    fields: Sequence[ObjectField] = (),
) -> str:
    """Deterministic SHA-256 digest over canonically ordered graph data."""
    node_payload = [
        {
            "node_id": node.node_id,
            "kind": node.kind,
            "name": node.name,
            "schema_name": node.schema_name,
            "summary": node.summary,
            "attributes": sorted(
                [first, second] for first, second in node.attributes
            ),
        }
        for node in sorted(nodes, key=lambda item: item.node_id)
    ]
    edge_payload = [
        {
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "kind": edge.kind,
            "confidence": edge.confidence,
            "detail": edge.detail,
        }
        for edge in sorted(
            edges, key=lambda item: (item.source_id, item.target_id, item.kind)
        )
    ]
    field_payload = [
        {
            "node_id": field.node_id,
            "field_name": field.field_name,
            "field_source": field.field_source,
            "search_text": field.search_text,
        }
        for field in canonical_object_fields(fields)
    ]
    payload: dict[str, object] = {"edges": edge_payload, "nodes": node_payload}
    if field_payload:
        payload["fields"] = field_payload
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

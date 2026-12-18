"""Pure domain types, path gates, and canonical IDs for the Knowledge Graph.

Zero SQLite, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import hashlib
import json
import os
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

SCHEMA_VERSION = "1.0"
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
    nodes: Sequence[GraphNode], edges: Sequence[GraphEdge]
) -> str:
    """Deterministic SHA-256 digest over canonically ordered nodes and edges."""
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
    encoded = json.dumps(
        {"edges": edge_payload, "nodes": node_payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

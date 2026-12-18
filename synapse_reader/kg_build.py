"""Multi-signal pure Knowledge Graph builder and gated build CLI."""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from .catalog import extract_select_columns, extract_sql_references
from .contracts import (
    ALLOWED_SCHEMAS,
    CatalogUnavailable,
    ColumnInfo,
    GraphStoreError,
    GraphValidationError,
    MemoryRevision,
    SourceUnavailable,
    TableSummary,
    ViewDefinition,
    live_sql_allowed,
)
from .kg_model import (
    CONFIDENCE_LEVELS,
    DOMAIN_KEYS,
    EDGE_KINDS,
    GraphEdge,
    GraphInputs,
    GraphNode,
    GraphSnapshotMeta,
    NODE_KINDS,
    ObjectField,
    SCHEMA_VERSION,
    canonical_graph_hash,
    canonical_object_fields,
    domain_key_node_id,
    is_sensitive_field_name,
    graph_build_allowed,
    incident_hint_node_id,
    object_node_id,
    schema_node_id,
    validate_graph_path_str,
)
from .kg_sqlite import write_graph_snapshot

COLUMNS_SAMPLE_LIMIT = 12
_SCHEMA_ORDER = {schema: index for index, schema in enumerate(ALLOWED_SCHEMAS)}
_ALLOWED_SCHEMAS = frozenset(ALLOWED_SCHEMAS)
_SENSITIVE_COLUMNS = frozenset(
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
_EVIDENCE_OBJECT_RE = re.compile(
    r"^kg:(view|table):([A-Za-z0-9_]+)\.([A-Za-z0-9_ -]+)$"
)
_VIEW_HEADER_RE = re.compile(r"^\s*CREATE\s+(?:OR\s+ALTER\s+)?VIEW\b", re.IGNORECASE)
_VIEW_AS_RE = re.compile(r"\bAS\b", re.IGNORECASE)

_EXACT_JOIN_KEYS: dict[str, str] = {
    "material_id": "sap_material",
    "material": "sap_material",
    "sap_material": "sap_material",
    "sap_material_id": "sap_material",
    "material_sap": "sap_material",
    "codigo_material": "sap_material",
    "codigo_sap": "sap_material",
    "codigo_sap_material": "sap_material",
    "innova_code": "innova_code",
    "codigo_innova": "innova_code",
    "traceable_lot": "traceable_lot",
    "lot_traceable": "traceable_lot",
    "lote_trazable": "traceable_lot",
    "lot_trazable": "traceable_lot",
    "lote_traceable": "traceable_lot",
    "sap_lot": "sap_lot",
    "lote_sap": "sap_lot",
    "lote": "sap_lot",
    "lot": "sap_lot",
    "numero_de_lote": "sap_lot",
    "numero_lote": "sap_lot",
    "plant": "plant",
    "planta": "plant",
    "centro": "plant",
    "plant_sap": "plant",
    "planta_sap": "plant",
    "plant_code": "plant",
    "storage_location": "storage_location",
    "almacen": "storage_location",
    "bodega": "storage_location",
    "storage_loc": "storage_location",
    "production_order": "production_order",
    "orden_produccion": "production_order",
    "orden_de_produccion": "production_order",
    "orden_fabricacion": "production_order",
    "reservation": "reservation",
    "reserva": "reservation",
    "reservation_id": "reservation",
    "reservation_item": "reservation",
    "reserva_id": "reservation",
    "sernapesca": "sernapesca",
    "sernapesca_code": "sernapesca",
    "codigo_sernapesca": "sernapesca",
    "f5_harvest": "f5_harvest",
    "harvest_f5": "f5_harvest",
    "f5_number": "f5_harvest",
    "numero_f5": "f5_harvest",
    "shoplogix_machine": "shoplogix_machine",
    "machine": "shoplogix_machine",
    "machine_id": "shoplogix_machine",
    "maquina": "shoplogix_machine",
    "equipo": "shoplogix_machine",
}

_COMPONENT_TARGETS: dict[str, tuple[str, ...]] = {
    "sap_material": ("domain_key:sap_material",),
    "rim_stock": ("view:IND.vStockRIM", "domain_key:sap_material"),
    "pt_stock": ("view:IND.vStockPT", "domain_key:sap_material"),
    "emitted_labels": ("view:IND.vZPR_CONSULTA_ETIQ_N",),
    "mb51": ("view:IND.vMB51",),
    "order_status": ("view:BW.vStatusOrdenesCO_OH14_V2",),
    "shoplogix": ("domain_key:shoplogix_machine",),
}


def _is_sensitive_column(name: str) -> bool:
    return is_sensitive_field_name(name)


def normalize_column_name(name: str) -> str:
    """Normalize a column name for structural SAP/Innova join-key matching."""
    decomposed = unicodedata.normalize("NFKD", name)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = stripped.casefold()
    collapsed = re.sub(r"[\s\-]+", "_", lowered)
    cleaned = re.sub(r"[^a-z0-9_]+", "_", collapsed)
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned.strip("_")


def column_join_key(name: str) -> str | None:
    """Map a structural column name to one canonical domain join key."""
    normalized = normalize_column_name(name)
    if not normalized:
        return None
    if normalized in _EXACT_JOIN_KEYS:
        return _EXACT_JOIN_KEYS[normalized]
    if "innova" in normalized:
        return "innova_code"
    if "sernapesca" in normalized:
        return "sernapesca"
    if "shoplogix" in normalized:
        return "shoplogix_machine"
    if "trazable" in normalized or (
        "traceable" in normalized and "lot" in normalized
    ):
        return "traceable_lot"
    tokens = normalized.split("_")
    if "f5" in tokens:
        return "f5_harvest"
    if "sap" in tokens and "material" in tokens:
        return "sap_material"
    if "reservation" in normalized or "reserva" in normalized:
        return "reservation"
    if "production" in normalized and "order" in normalized:
        return "production_order"
    if "orden" in normalized and (
        "produccion" in normalized or "fabricacion" in normalized
    ):
        return "production_order"
    if "storage" in normalized and "location" in normalized:
        return "storage_location"
    if "plant" in tokens:
        return "plant"
    if "machine" in normalized or "maquina" in normalized:
        return "shoplogix_machine"
    return None


def _object_id(obj: TableSummary) -> str:
    return object_node_id(obj.schema, obj.name, obj.table_type)


def _collect_objects(
    objects: Sequence[TableSummary],
) -> dict[tuple[str, str], TableSummary]:
    filtered: list[TableSummary] = []
    for item in objects:
        schema = item.schema.upper() if isinstance(item.schema, str) else ""
        if schema not in _ALLOWED_SCHEMAS:
            continue
        if not isinstance(item.name, str) or not item.name:
            continue
        filtered.append(TableSummary(schema, item.name, item.table_type))
    filtered.sort(
        key=lambda item: (
            _SCHEMA_ORDER.get(item.schema, len(ALLOWED_SCHEMAS)),
            item.name.casefold(),
            item.name,
        )
    )
    by_key: dict[tuple[str, str], TableSummary] = {}
    for item in filtered:
        by_key.setdefault((item.schema, item.name.casefold()), item)
    return by_key


def _collect_columns(
    object_columns: Sequence[Any],
    object_by_key: dict[tuple[str, str], TableSummary],
) -> dict[tuple[str, str], tuple[ColumnInfo, ...]]:
    raw: dict[tuple[str, str], list[tuple[ColumnInfo, ...]]] = defaultdict(list)
    for entry in object_columns:
        schema = entry.schema.upper() if isinstance(entry.schema, str) else ""
        if schema not in _ALLOWED_SCHEMAS or not isinstance(entry.name, str):
            continue
        key = (schema, entry.name.casefold())
        if key not in object_by_key:
            continue
        columns = tuple(
            sorted(
                entry.columns,
                key=lambda column: (column.position, column.name.casefold(), column.name),
            )
        )
        raw[key].append(columns)
    resolved: dict[tuple[str, str], tuple[ColumnInfo, ...]] = {}
    for key, candidates in raw.items():
        resolved[key] = min(
            candidates,
            key=lambda columns: tuple(
                (column.position, column.name, column.data_type) for column in columns
            ),
        )
    return resolved


def _latest_confirmed_hints(
    hints: Sequence[MemoryRevision],
) -> dict[str, MemoryRevision]:
    eligible = [
        revision
        for revision in hints
        if getattr(revision, "status", None) == "confirmed"
        and getattr(revision, "decided_by", None) == "human"
        and isinstance(getattr(revision, "case_id", None), str)
        and revision.case_id
    ]
    eligible.sort(
        key=lambda revision: (
            revision.case_id,
            revision.revision,
            revision.recorded_at,
            revision.component,
            revision.operation,
            revision.error_code,
            revision.evidence_ref,
        )
    )
    latest: dict[str, MemoryRevision] = {}
    for revision in eligible:
        current = latest.get(revision.case_id)
        if current is None or (revision.revision, revision.recorded_at) > (
            current.revision,
            current.recorded_at,
        ):
            latest[revision.case_id] = revision
    return latest


def _view_select_columns(sql_text: str) -> list[str]:
    """Resolve SELECT projection names from raw SELECT or CREATE VIEW SQL."""
    columns = extract_select_columns(sql_text)
    if columns or not _VIEW_HEADER_RE.search(sql_text):
        return columns
    match = _VIEW_AS_RE.search(sql_text)
    if match is None:
        return []
    return extract_select_columns(sql_text[match.end():])


def build_object_fields(inputs: GraphInputs) -> tuple[ObjectField, ...]:
    """Index bounded safe table/view fields from catalog and view SQL."""
    object_by_key = _collect_objects(inputs.objects)
    column_map = _collect_columns(inputs.object_columns, object_by_key)
    candidates: list[ObjectField] = []
    for key, obj in sorted(
        object_by_key.items(),
        key=lambda pair: (_SCHEMA_ORDER[pair[1].schema], pair[1].name.casefold()),
    ):
        node_id = _object_id(obj)
        for column in column_map.get(key, ()):
            if _is_sensitive_column(column.name):
                continue
            candidates.append(
                ObjectField(node_id, column.name, "catalog_column", "")
            )

    definitions: list[tuple[tuple[int, str, str, str], TableSummary, str]] = []
    for definition in inputs.view_definitions:
        schema = (
            definition.schema.upper() if isinstance(definition.schema, str) else ""
        )
        if schema not in _ALLOWED_SCHEMAS or not isinstance(definition.name, str):
            continue
        key = (schema, definition.name.casefold())
        obj = object_by_key.get(key)
        if obj is None or obj.table_type != "VIEW":
            continue
        sql_text = definition.definition_sql
        if not isinstance(sql_text, str) or not sql_text.strip():
            continue
        definitions.append(
            (
                (_SCHEMA_ORDER[schema], obj.name.casefold(), obj.name, sql_text),
                obj,
                sql_text,
            )
        )
    definitions.sort(key=lambda item: item[0])
    for _, obj, sql_text in definitions:
        node_id = _object_id(obj)
        for raw_name in _view_select_columns(sql_text):
            if _is_sensitive_column(raw_name):
                continue
            candidates.append(
                ObjectField(node_id, raw_name, "sql_select", "")
            )
    return canonical_object_fields(candidates)


def build_graph(
    inputs: GraphInputs, *, built_at: str | None = None
) -> tuple[tuple[GraphNode, ...], tuple[GraphEdge, ...], GraphSnapshotMeta]:
    """Build a deterministic structural graph from catalog metadata signals."""
    object_by_key = _collect_objects(inputs.objects)
    column_map = _collect_columns(inputs.object_columns, object_by_key)
    fields = build_object_fields(inputs)

    nodes: dict[str, GraphNode] = {}
    edges: dict[tuple[str, str, str], GraphEdge] = {}

    def add_edge(
        source_id: str,
        target_id: str,
        kind: str,
        confidence: str = "exact",
        detail: str = "",
    ) -> None:
        if kind not in EDGE_KINDS or confidence not in CONFIDENCE_LEVELS:
            return
        if not source_id or not target_id or source_id == target_id:
            return
        key = (source_id, target_id, kind)
        if key not in edges:
            edges[key] = GraphEdge(source_id, target_id, kind, confidence, detail)

    # Signal 1: allowed schemas, objects, and schema ownership edges.
    object_ids: dict[tuple[str, str], str] = {}
    schema_counts: dict[str, int] = defaultdict(int)
    for key, obj in object_by_key.items():
        node_id = _object_id(obj)
        object_ids[key] = node_id
        schema_counts[obj.schema] += 1
        columns = column_map.get(key, ())
        sample = [
            column.name
            for column in columns
            if not _is_sensitive_column(column.name)
        ][:COLUMNS_SAMPLE_LIMIT]
        summary = (
            f"{obj.table_type} in schema {obj.schema}: {obj.name} "
            f"with {len(columns)} columns"
        )
        attributes = (
            ("object_type", obj.table_type),
            ("column_count", str(len(columns))),
            ("columns_sample", ",".join(sample)),
        )
        nodes[node_id] = GraphNode(
            node_id,
            "view" if obj.table_type == "VIEW" else "table",
            obj.name,
            obj.schema,
            summary,
            attributes,
        )
    for schema in sorted(schema_counts, key=lambda name: _SCHEMA_ORDER[name]):
        node_id = schema_node_id(schema)
        nodes[node_id] = GraphNode(
            node_id,
            "schema",
            schema,
            None,
            f"Synapse schema {schema}",
            (("object_count", str(schema_counts[schema])),),
        )
    for key, obj in sorted(
        object_by_key.items(),
        key=lambda pair: (_SCHEMA_ORDER[pair[1].schema], pair[1].name.casefold()),
    ):
        add_edge(
            object_ids[key],
            schema_node_id(obj.schema),
            "belongs_to_schema",
            "exact",
            "",
        )

    # Signal 2: SQL view lineage when the catalog exposes view definitions.
    exact_view_pairs: set[tuple[str, str]] = set()
    definitions: list[tuple[tuple[int, str, str, str], TableSummary, ViewDefinition]] = []
    for definition in inputs.view_definitions:
        schema = (
            definition.schema.upper() if isinstance(definition.schema, str) else ""
        )
        if schema not in _ALLOWED_SCHEMAS or not isinstance(definition.name, str):
            continue
        key = (schema, definition.name.casefold())
        obj = object_by_key.get(key)
        if obj is None or obj.table_type != "VIEW":
            continue
        sql_text = definition.definition_sql
        signature = sql_text if isinstance(sql_text, str) else ""
        definitions.append(
            ((_SCHEMA_ORDER[schema], obj.name.casefold(), obj.name, signature), obj, definition)
        )
    definitions.sort(key=lambda item: item[0])
    for _, obj, definition in definitions:
        sql_text = definition.definition_sql
        if not isinstance(sql_text, str) or not sql_text.strip():
            continue
        source_id = _object_id(obj)
        for reference in extract_sql_references(sql_text):
            if "." not in reference:
                continue
            ref_schema, ref_name = reference.split(".", 1)
            target = object_by_key.get((ref_schema.upper(), ref_name.casefold()))
            if target is None:
                continue
            target_id = _object_id(target)
            if target_id == source_id:
                continue
            add_edge(source_id, target_id, "view_over_object", "exact", "sql_definition")
            exact_view_pairs.add((source_id, target_id))

    # Signal 3: canonical naming lineage when view SQL is unavailable.
    def resolve_named(preferred_schema: str, target_name: str) -> TableSummary | None:
        candidate = object_by_key.get((preferred_schema, target_name.casefold()))
        if candidate is not None:
            return candidate
        for schema in ALLOWED_SCHEMAS:
            candidate = object_by_key.get((schema, target_name.casefold()))
            if candidate is not None:
                return candidate
        return None

    for key, obj in sorted(
        object_by_key.items(),
        key=lambda pair: (_SCHEMA_ORDER[pair[1].schema], pair[1].name.casefold()),
    ):
        if obj.table_type != "VIEW":
            continue
        source_id = _object_id(obj)
        name = obj.name
        name_cf = name.casefold()
        candidates: list[str] = []
        if name_cf.startswith("v") and len(name) > 1:
            base = name[1:]
            candidates.append(base)
            candidates.append(base + "_HST")
            if base.casefold().endswith("_hst") and len(base) > 4:
                candidates.append(base[:-4])
        if name_cf.startswith("vmb51") and len(name) > 5:
            primary = object_by_key.get(("IND", "vmb51"))
            fallback = object_by_key.get(("IND", "mb51"))
            target = primary if primary is not None else fallback
            if target is not None:
                target_id = _object_id(target)
                if target_id != source_id:
                    add_edge(
                        source_id,
                        target_id,
                        "view_over_object",
                        "inferred",
                        "naming_convention",
                    )
        seen_candidates: set[str] = set()
        for candidate_name in candidates:
            folded = candidate_name.casefold()
            if not candidate_name or folded in seen_candidates:
                continue
            seen_candidates.add(folded)
            target = resolve_named(obj.schema, candidate_name)
            if target is None:
                continue
            target_id = _object_id(target)
            if target_id == source_id or (source_id, target_id) in exact_view_pairs:
                continue
            add_edge(
                source_id,
                target_id,
                "view_over_object",
                "inferred",
                "naming_convention",
            )

    # Signal 4: structural SAP/Innova join keys from catalog columns.
    referenced_keys: set[str] = set()
    for key, obj in sorted(
        object_by_key.items(),
        key=lambda pair: (_SCHEMA_ORDER[pair[1].schema], pair[1].name.casefold()),
    ):
        columns = column_map.get(key, ())
        if not columns:
            continue
        matched: dict[str, set[str]] = defaultdict(set)
        for column in columns:
            join_key = column_join_key(column.name)
            if join_key is None or join_key not in DOMAIN_KEYS:
                continue
            matched[join_key].add(column.name)
        for join_key in sorted(matched):
            referenced_keys.add(join_key)
            names = ",".join(sorted(matched[join_key]))
            add_edge(
                _object_id(obj),
                domain_key_node_id(join_key),
                "has_join_key",
                "exact",
                f"columns={names}",
            )
    for join_key in sorted(referenced_keys):
        node_id = domain_key_node_id(join_key)
        nodes[node_id] = GraphNode(
            node_id,
            "domain_key",
            join_key,
            None,
            DOMAIN_KEYS[join_key],
        )

    # Signal 5: S4 confirmed human incident hints bridge.
    known_node_ids = set(nodes) | set(object_ids.values())
    for case_id, revision in sorted(_latest_confirmed_hints(inputs.incident_hints).items()):
        hint_id = incident_hint_node_id(case_id)
        nodes[hint_id] = GraphNode(
            hint_id,
            "incident_hint",
            case_id,
            None,
            (
                f"Confirmed incident hint: {revision.component}/{revision.operation} "
                f"({revision.error_code}) -> {revision.cause_code} via {revision.resolution_code}"
            ),
            (
                ("revision", str(revision.revision)),
                ("component", revision.component),
                ("operation", revision.operation),
                ("error_code", revision.error_code),
                ("cause_code", revision.cause_code or ""),
                ("resolution_code", revision.resolution_code or ""),
                ("evidence_ref", revision.evidence_ref),
            ),
        )
        sources: list[tuple[str, str]] = []
        match = _EVIDENCE_OBJECT_RE.fullmatch(revision.evidence_ref)
        if match is not None:
            kind, schema, name = match.group(1), match.group(2).upper(), match.group(3)
            target = object_by_key.get((schema, name.casefold()))
            if target is not None and schema in _ALLOWED_SCHEMAS:
                target_id = _object_id(target)
                if target_id in known_node_ids:
                    sources.append((target_id, f"evidence_ref={revision.evidence_ref}"))
        for component_target in _COMPONENT_TARGETS.get(revision.component, ()):
            if component_target in known_node_ids:
                sources.append((component_target, f"component={revision.component}"))
        seen_sources: set[str] = set()
        for source_id, detail in sources:
            if source_id in seen_sources:
                continue
            seen_sources.add(source_id)
            add_edge(source_id, hint_id, "has_incident_hint", "hint", detail)

    ordered_nodes = tuple(sorted(nodes.values(), key=lambda node: node.node_id))
    ordered_edges = tuple(
        sorted(
            edges.values(),
            key=lambda edge: (edge.source_id, edge.target_id, edge.kind),
        )
    )
    counts_by_node_kind = {
        kind: sum(1 for node in ordered_nodes if node.kind == kind)
        for kind in NODE_KINDS
    }
    counts_by_edge_kind = {
        kind: sum(1 for edge in ordered_edges if edge.kind == kind)
        for kind in EDGE_KINDS
    }
    timestamp = (
        built_at
        if built_at is not None
        else datetime.now(timezone.utc).isoformat()
    )
    meta = GraphSnapshotMeta(
        schema_version=SCHEMA_VERSION,
        graph_hash=canonical_graph_hash(ordered_nodes, ordered_edges, fields),
        built_at=timestamp,
        source_mode=inputs.source_mode,
        node_count=len(ordered_nodes),
        edge_count=len(ordered_edges),
        counts_by_node_kind=counts_by_node_kind,
        counts_by_edge_kind=counts_by_edge_kind,
    )
    return ordered_nodes, ordered_edges, meta


def build_demo_graph_inputs() -> GraphInputs:
    """Build deterministic demo inputs from DemoCatalog and demo memory revisions."""
    from .demo import DemoCatalog
    from .incident_memory import _DEMO_REVISIONS
    from .kg_sql_loader import load_live_graph_inputs

    base = load_live_graph_inputs(DemoCatalog())
    return replace(
        base,
        incident_hints=tuple(_DEMO_REVISIONS),
        source_mode="demo",
    )


def _print_summary(sqlite_path: str, manifest_path: str, meta: GraphSnapshotMeta) -> None:
    print(
        json.dumps(
            {
                "status": "ok",
                "sqlite_file": sqlite_path,
                "manifest_file": manifest_path,
                "graph_hash": meta.graph_hash,
                "node_count": meta.node_count,
                "edge_count": meta.edge_count,
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="synapse_reader.kg_build",
        description="Build a Synapse structural Knowledge Graph SQLite snapshot.",
    )
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--memory-db", default=None)
    args = parser.parse_args(argv)

    if args.demo:
        try:
            out_dir = validate_graph_path_str(args.out_dir)
            inputs = build_demo_graph_inputs()
            fields = build_object_fields(inputs)
            nodes, edges, meta = build_graph(
                inputs, built_at=datetime.now(timezone.utc).isoformat()
            )
            sqlite_path, manifest_path = write_graph_snapshot(
                out_dir, nodes, edges, meta, fields=fields
            )
            _print_summary(str(sqlite_path), str(manifest_path), meta)
            return 0
        except (GraphValidationError, GraphStoreError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1

    if not graph_build_allowed():
        print(
            "error: live knowledge graph build requires SYNAPSE_GRAPH_BUILD=1",
            file=sys.stderr,
        )
        return 2
    if not live_sql_allowed():
        print(
            "error: live knowledge graph build requires SYNAPSE_LIVE_SQL=1",
            file=sys.stderr,
        )
        return 2

    try:
        out_dir = validate_graph_path_str(args.out_dir)
        memory_db = (
            validate_graph_path_str(args.memory_db)
            if args.memory_db is not None
            else None
        )
        from .adapter import SynapseCatalog
        from .kg_sql_loader import load_live_graph_inputs

        catalog = SynapseCatalog.from_env()
        inputs = load_live_graph_inputs(catalog, memory_db=memory_db)
        fields = build_object_fields(inputs)
        nodes, edges, meta = build_graph(
            inputs, built_at=datetime.now(timezone.utc).isoformat()
        )
        sqlite_path, manifest_path = write_graph_snapshot(
            out_dir, nodes, edges, meta, fields=fields
        )
        _print_summary(str(sqlite_path), str(manifest_path), meta)
        return 0
    except (
        GraphValidationError,
        GraphStoreError,
        CatalogUnavailable,
        SourceUnavailable,
        TimeoutError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

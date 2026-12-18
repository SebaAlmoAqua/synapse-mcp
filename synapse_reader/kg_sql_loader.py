"""Catalog-only read-only loader for Knowledge Graph metadata inputs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .contracts import (
    ALLOWED_SCHEMAS,
    CatalogSource,
    ColumnInfo,
    TableSummary,
    ViewDefinition,
)
from .incident_memory_sqlite import load_confirmed_incident_hints
from .kg_model import GraphInputs, ObjectColumns

MAX_GRAPH_OBJECTS = 2000
MAX_GRAPH_COLUMNS_PER_OBJECT = 256
MAX_GRAPH_VIEW_DEFINITIONS = 2000
PAGE_SIZE = 100
_COLUMN_PAGE_SIZE = 100
_SCHEMA_ORDER = {schema: index for index, schema in enumerate(ALLOWED_SCHEMAS)}
_ALLOWED_SCHEMAS = frozenset(ALLOWED_SCHEMAS)


def _schema_key(schema: str) -> int:
    return _SCHEMA_ORDER.get(schema, len(ALLOWED_SCHEMAS))


def _paginate_columns(catalog: Any, obj: TableSummary) -> tuple[ColumnInfo, ...]:
    columns: list[ColumnInfo] = []
    page = 1
    while True:
        result = catalog.list_columns(
            schema=obj.schema,
            table=obj.name,
            page=page,
            page_size=_COLUMN_PAGE_SIZE,
        )
        if result is None:
            return ()
        items, _total, has_more = result
        columns.extend(items)
        if len(columns) >= MAX_GRAPH_COLUMNS_PER_OBJECT:
            return tuple(columns[:MAX_GRAPH_COLUMNS_PER_OBJECT])
        if not has_more or not items:
            break
        page += 1
        if page > (MAX_GRAPH_COLUMNS_PER_OBJECT // _COLUMN_PAGE_SIZE) + 2:
            break
    return tuple(columns)


def _paginate_catalog(
    catalog: CatalogSource,
) -> tuple[tuple[TableSummary, ...], tuple[ObjectColumns, ...], tuple[ViewDefinition, ...]]:
    objects: list[TableSummary] = []
    seen: set[tuple[str, str]] = set()
    for schema in ALLOWED_SCHEMAS:
        page = 1
        while len(objects) < MAX_GRAPH_OBJECTS:
            items, _total, has_more = catalog.list_tables(
                schema=schema,
                table_type="ALL",
                page=page,
                page_size=PAGE_SIZE,
            )
            for item in items:
                if len(objects) >= MAX_GRAPH_OBJECTS:
                    break
                canonical_schema = (
                    item.schema.upper() if isinstance(item.schema, str) else ""
                )
                if canonical_schema not in _ALLOWED_SCHEMAS:
                    continue
                if not isinstance(item.name, str) or not item.name:
                    continue
                key = (canonical_schema, item.name.casefold())
                if key in seen:
                    continue
                seen.add(key)
                objects.append(
                    TableSummary(canonical_schema, item.name, item.table_type)
                )
            if not has_more or not items:
                break
            page += 1
            if page > (MAX_GRAPH_OBJECTS // PAGE_SIZE) + 2:
                break
        if len(objects) >= MAX_GRAPH_OBJECTS:
            break
    objects.sort(
        key=lambda item: (_schema_key(item.schema), item.name.casefold(), item.name)
    )

    object_columns: list[ObjectColumns] = []
    view_definitions: list[ViewDefinition] = []
    for obj in objects:
        columns = _paginate_columns(catalog, obj)
        if columns:
            object_columns.append(ObjectColumns(obj.schema, obj.name, columns))
        if (
            obj.table_type == "VIEW"
            and len(view_definitions) < MAX_GRAPH_VIEW_DEFINITIONS
        ):
            definition = catalog.get_view_definition(
                schema=obj.schema, name=obj.name
            )
            if definition is not None and str(definition.table_type).upper() == "VIEW":
                sql_text = (
                    definition.definition_sql
                    if isinstance(definition.definition_sql, str)
                    else None
                )
                view_definitions.append(
                    ViewDefinition(obj.schema, obj.name, "VIEW", sql_text)
                )
    view_definitions.sort(
        key=lambda item: (_schema_key(item.schema), item.name.casefold(), item.name)
    )
    return tuple(objects), tuple(object_columns), tuple(view_definitions)


def load_live_graph_inputs(
    catalog: CatalogSource, *, memory_db: Path | None = None
) -> GraphInputs:
    """Load graph metadata from any CatalogSource without touching business data."""
    source_mode = "demo" if bool(getattr(catalog, "is_demo", False)) else "live"
    fetch = getattr(catalog, "fetch_catalog_graph_metadata", None)
    if callable(fetch):
        metadata = fetch()
        if isinstance(metadata, GraphInputs):
            objects = metadata.objects
            object_columns = metadata.object_columns
            view_definitions = metadata.view_definitions
        else:
            objects, object_columns, view_definitions = metadata
    else:
        objects, object_columns, view_definitions = _paginate_catalog(catalog)
    hints = (
        load_confirmed_incident_hints(memory_db)
        if memory_db is not None
        else ()
    )
    return GraphInputs(
        objects=tuple(objects),
        object_columns=tuple(object_columns),
        view_definitions=tuple(view_definitions),
        incident_hints=tuple(hints),
        source_mode=source_mode,
    )

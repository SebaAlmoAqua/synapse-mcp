"""Deterministic synthetic Synapse catalog for offline demos and tests.

All metadata is synthetic and contains no secrets, credentials, or row data.
"""

from __future__ import annotations

from .catalog import (
    DEMO_ALIAS, validate_object_name, validate_pagination, validate_query_fragment,
    validate_schema, validate_table_type,
)
from .contracts import (
    ALLOWED_SCHEMAS,
    ColumnInfo,
    SchemaObjectCount,
    TableSummary,
    ViewDefinition,
)

_SCHEMA_ORDER = {schema: index for index, schema in enumerate(ALLOWED_SCHEMAS)}
_TYPE_ORDER = {"BASE TABLE": 0, "VIEW": 1}

_COLUMNS: dict[tuple[str, str], tuple[ColumnInfo, ...]] = {
    ("BW", "ListaMateriales_OH08-1"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "codigo_material", "nvarchar", 50, None, None, False),
        ColumnInfo(3, "descripcion", "nvarchar", 200, None, None, True),
        ColumnInfo(4, "familia_sap", "nvarchar", 40, None, None, True),
        ColumnInfo(5, "activo", "bit", None, None, None, False),
    ),
    ("BW", "vStock_PT_Acuicola_OH20"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "codigo_material", "nvarchar", 50, None, None, False),
        ColumnInfo(3, "stock_pt", "numeric", None, 18, 2, True),
        ColumnInfo(4, "planta", "nvarchar", 10, None, None, True),
        ColumnInfo(5, "fecha_snapshot", "datetime2", None, None, 0, False),
    ),
    ("BW", "InformeStockRIM_OH13"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "codigo_material", "nvarchar", 50, None, None, False),
        ColumnInfo(3, "bodega", "nvarchar", 20, None, None, True),
        ColumnInfo(4, "stock_kg", "numeric", None, 18, 3, True),
    ),
    ("IND", "consolidadoMaterialesXLS"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "codigo_material", "nvarchar", 50, None, None, False),
        ColumnInfo(3, "descripcion", "nvarchar", 200, None, None, True),
        ColumnInfo(4, "centro", "nvarchar", 10, None, None, True),
        ColumnInfo(5, "id_usuario", "nvarchar", 50, None, None, True),
    ),
    ("IND", "vListaMateriales_OH08"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "codigo_material", "nvarchar", 50, None, None, False),
        ColumnInfo(3, "descripcion", "nvarchar", 200, None, None, True),
    ),
    ("IND", "vMB51"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "codigo_material", "nvarchar", 50, None, None, False),
        ColumnInfo(3, "centro", "nvarchar", 10, None, None, True),
        ColumnInfo(4, "id_usuario", "nvarchar", 50, None, None, True),
    ),
    ("IND", "vZPR_CONSULTA_ETIQ_N"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "codigo_material", "nvarchar", 50, None, None, False),
        ColumnInfo(3, "descripcion", "nvarchar", 200, None, None, True),
        ColumnInfo(4, "centro", "nvarchar", 10, None, None, True),
    ),
    ("IND_GOLD", "SHOPLOGIX_FACT_PAROS"): (
        ColumnInfo(1, "material_id", "int", None, 10, 0, False),
        ColumnInfo(2, "linea", "nvarchar", 40, None, None, False),
        ColumnInfo(3, "fecha_paro", "datetime2", None, None, 0, False),
        ColumnInfo(4, "minutos_paro", "numeric", None, 10, 2, True),
        ColumnInfo(5, "motivo", "nvarchar", 120, None, None, True),
    ),
}

_VIEWS: dict[tuple[str, str], str] = {
    ("BW", "vStock_PT_Acuicola_OH20"): (
        "CREATE VIEW [BW].[vStock_PT_Acuicola_OH20] AS\n"
        "SELECT s.material_id, s.codigo_material, s.stock_pt, s.planta\n"
        "FROM [BW].[Stock_PT_Acuicola_OH20] AS s\n"
        "-- legacy reference removed: FROM BW.FakeCommentTable\n"
        "/* obsolete join: FROM BW.FakeBlockTable */\n"
        "WHERE s.descripcion <> 'IND.FakeLiteralTable'"
    ),
    ("IND", "vListaMateriales_OH08"): (
        "CREATE VIEW [IND].[vListaMateriales_OH08] AS\n"
        "SELECT l.material_id, l.codigo_material, l.descripcion\n"
        "FROM [BW].[ListaMateriales_OH08-1] AS l"
    ),
    ("IND", "vMB51"): (
        "CREATE VIEW [IND].[vMB51] AS\n"
        "SELECT c.material_id, c.codigo_material, c.centro, c.id_usuario\n"
        "FROM [IND].[consolidadoMaterialesXLS] AS c"
    ),
    ("IND", "vZPR_CONSULTA_ETIQ_N"): (
        "CREATE VIEW [IND].[vZPR_CONSULTA_ETIQ_N] AS\n"
        "SELECT m.material_id, m.codigo_material, m.descripcion\n"
        "FROM [IND].[vListaMateriales_OH08] AS m\n"
        "JOIN [IND].[consolidadoMaterialesXLS] AS c ON c.material_id = m.material_id"
    ),
    ("IND_GOLD", "SHOPLOGIX_FACT_PAROS"): (
        "CREATE VIEW [IND_GOLD].[SHOPLOGIX_FACT_PAROS] AS\n"
        "SELECT p.material_id, p.linea, p.fecha_paro, p.minutos_paro\n"
        "FROM [IND].[vMB51] AS p"
    ),
}

_OBJECTS: tuple[TableSummary, ...] = tuple(sorted(
    (
        TableSummary(schema, name, "BASE TABLE" if (schema, name) not in _VIEWS else "VIEW")
        for schema, name in _COLUMNS
    ),
    key=lambda item: (_SCHEMA_ORDER[item.schema], item.name.casefold()),
))

_OBJECT_LOOKUP: dict[tuple[str, str], TableSummary] = {
    (item.schema, item.name.casefold()): item for item in _OBJECTS
}


class DemoCatalog:
    """Deterministic in-memory catalog implementing the CatalogSource port."""

    is_demo = True
    server_name = DEMO_ALIAS
    database_name = "ondemand"

    def live_available(self) -> bool:
        return True

    def schema_counts(self) -> tuple[SchemaObjectCount, ...]:
        counts: dict[tuple[str, str], int] = {}
        for item in _OBJECTS:
            key = (item.schema, item.table_type)
            counts[key] = counts.get(key, 0) + 1
        ordered = sorted(
            counts.items(),
            key=lambda pair: (
                _SCHEMA_ORDER[pair[0][0]],
                _TYPE_ORDER.get(pair[0][1], 99),
            ),
        )
        return tuple(
            SchemaObjectCount(schema=schema, table_type=table_type, count=count)
            for (schema, table_type), count in ordered
        )

    def list_tables(
        self,
        *,
        schema: str | None = None,
        query: str | None = None,
        table_type: str = "ALL",
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[tuple[TableSummary, ...], int, bool]:
        canonical_schema = validate_schema(schema, allow_none=True)
        fragment = validate_query_fragment(query)
        canonical_type = validate_table_type(table_type)
        page_value, size_value = validate_pagination(page, page_size)
        matching = [
            item
            for item in _OBJECTS
            if (canonical_schema is None or item.schema == canonical_schema)
            and (canonical_type == "ALL" or item.table_type == canonical_type)
            and (
                fragment is None
                or fragment.casefold() in item.name.casefold()
            )
        ]
        total = len(matching)
        offset = (page_value - 1) * size_value
        visible = tuple(matching[offset : offset + size_value])
        has_more = offset + len(visible) < total
        return visible, total, has_more

    def list_columns(
        self,
        *,
        schema: str,
        table: str,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[tuple[ColumnInfo, ...], int, bool] | None:
        canonical_schema = validate_schema(schema)
        table_name = validate_object_name(table, field="table")
        page_value, size_value = validate_pagination(page, page_size)
        item = _OBJECT_LOOKUP.get((canonical_schema, table_name.casefold()))
        if item is None:
            return None
        columns = _COLUMNS[(item.schema, item.name)]
        total = len(columns)
        offset = (page_value - 1) * size_value
        visible = columns[offset : offset + size_value]
        has_more = offset + len(visible) < total
        return visible, total, has_more

    def get_view_definition(
        self, *, schema: str, name: str
    ) -> ViewDefinition | None:
        canonical_schema = validate_schema(schema)
        object_name = validate_object_name(name, field="name")
        item = _OBJECT_LOOKUP.get((canonical_schema, object_name.casefold()))
        if item is None:
            return None
        return ViewDefinition(
            schema=item.schema,
            name=item.name,
            table_type=item.table_type,
            definition_sql=_VIEWS.get((item.schema, item.name)),
        )

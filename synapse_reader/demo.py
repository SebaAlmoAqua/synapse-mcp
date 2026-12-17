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
    HarvestF5Record,
    LotAccountingRecord,
    MaterialMasterRecord,
    Oh08SummaryRecord,
    OrderStatusRecord,
    PlanComplianceRecord,
    PtLotSummaryRecord,
    SchemaObjectCount,
    TableSummary,
    ViewDefinition,
)
from .master_trace import (
    MAX_MATERIAL_WINDOW_DAYS,
    MAX_ORDER_WINDOW_DAYS,
    MAX_ROWS_LIMIT,
    normalize_sap_material_id,
    validate_date_window,
    validate_lot_code,
    validate_material_ids,
    validate_max_rows,
    validate_order_number,
    validate_plant_code,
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

_MASTER_FIXTURES: tuple[MaterialMasterRecord, ...] = (
    MaterialMasterRecord(
        requested_material="10012345",
        material_id="10012345",
        created_at="2026-01-01",
        market="US",
        client="DEMO-CLIENT",
        description="Frozen Salmon Fillet 10 oz",
        innova_code="INN-10012345",
        innova_v1="V1-10012345",
        innova_correlative="1",
        box_type="BOX-10",
        shelf_life_days=365,
        standard="STANDARD-A",
        status="ACTIVE",
        net_weight=10.0,
        gross_weight=10.5,
        sernapesca_code="SERNAPESCA-01",
        net_weight_range="8-12",
        min_units=1,
        avg_units=1,
        max_units=1,
        validated_flag="Y",
        enabled_plant="A060",
    ),
    MaterialMasterRecord(
        requested_material="10099999",
        material_id="10099999",
        created_at="2026-02-01",
        market="EU",
        client="DEMO-CLIENT-B",
        description="Smoked Salmon Portions",
        innova_code=None,
        innova_v1=None,
        innova_correlative=None,
        box_type="BOX-5",
        shelf_life_days=180,
        standard="STANDARD-OLD",
        status="REVIEW",
        net_weight=5.0,
        gross_weight=5.25,
        sernapesca_code="SERNAPESCA-02",
        net_weight_range="4-6",
        min_units=1,
        avg_units=1,
        max_units=1,
        validated_flag="N",
        enabled_plant="A060",
    ),
)

_OH08_FIXTURES: tuple[Oh08SummaryRecord, ...] = (
    Oh08SummaryRecord(
        material_id="10012345",
        movement_count=5,
        posting_date_min="2026-01-01",
        posting_date_max="2026-01-31",
        material_text="Frozen Salmon Fillet 10 oz",
        quality="A",
        calibre="10OZ",
        box_type="BOX-10",
        presentation_type="CARTON",
        sernapesca_code="SERNAPESCA-01",
        standard="STANDARD-A",
    ),
    Oh08SummaryRecord(
        material_id="10099999",
        movement_count=3,
        posting_date_min="2026-01-05",
        posting_date_max="2026-02-15",
        material_text="Smoked Salmon Portions",
        quality="B",
        calibre="5OZ",
        box_type="BOX-5",
        presentation_type="CARTON",
        sernapesca_code="SERNAPESCA-99",
        standard="STANDARD-NEW",
    ),
)

_ORDER_FIXTURES: tuple[OrderStatusRecord, ...] = (
    OrderStatusRecord(
        order_number="40001234",
        order_text="Frozen Salmon Order",
        order_class="CO",
        external_order="EXT-40001234",
        plant="A060",
        plant_text="Plant A060",
        material_id="10012345",
        material_text="Frozen Salmon Fillet 10 oz",
        status="OPEN",
        status_text="Open",
        created_date="2026-01-05",
        posting_date="2026-01-10",
        currency="USD",
        base_uom="KG",
        budget=1000.0,
        actual=250.0,
        committed=100.0,
        assigned=0.0,
        available=650.0,
        quantity=500.0,
    ),
    OrderStatusRecord(
        order_number="40005678",
        order_text="Smoked Salmon Order",
        order_class="CO",
        external_order="EXT-40005678",
        plant="A060",
        plant_text="Plant A060",
        material_id="10099999",
        material_text="Smoked Salmon Portions",
        status="CLOSED",
        status_text="Closed",
        created_date="2026-01-06",
        posting_date="2026-01-12",
        currency="USD",
        base_uom="KG",
        budget=500.0,
        actual=480.0,
        committed=0.0,
        assigned=0.0,
        available=20.0,
        quantity=200.0,
    ),
)

_PLAN_FIXTURES: tuple[PlanComplianceRecord, ...] = (
    PlanComplianceRecord(
        order_number="40001234",
        material_id="10012345",
        material_text="Frozen Salmon Fillet 10 oz",
        plant="A060",
        plant_text="Plant A060",
        quality="A",
        calibre="10OZ",
        market="US",
        posting_date_min="2026-01-01",
        posting_date_max="2026-01-31",
        plan_kg=1000.0,
        real_kg=920.0,
        plan_cases=100.0,
        real_cases=92.0,
        row_count=5,
    ),
    PlanComplianceRecord(
        order_number="40005678",
        material_id="10099999",
        material_text="Smoked Salmon Portions",
        plant="A060",
        plant_text="Plant A060",
        quality="B",
        calibre="5OZ",
        market="EU",
        posting_date_min="2026-01-06",
        posting_date_max="2026-02-15",
        plan_kg=300.0,
        real_kg=150.0,
        plan_cases=30.0,
        real_cases=15.0,
        row_count=2,
    ),
)

_PT_FIXTURES: tuple[PtLotSummaryRecord, ...] = (
    PtLotSummaryRecord(
        lot="LOT-2026-001",
        material_id="10012345",
        material_text="Frozen Salmon Fillet 10 oz",
        plant_sap="A060",
        elaboration_plant="A060",
        product="Frozen Salmon Fillet",
        quality="A",
        calibre="10OZ",
        box_type="BOX-10",
        cmv="CMV-A",
        movement_type="101",
        lot_type="PT",
        species="Salmo salar",
        re_lot=None,
        farm_center="CENTRO-01",
        cages="J-01,J-02",
        posting_date_min="2026-01-10",
        posting_date_max="2026-01-11",
        total_label_weight=1200.0,
        total_cases=120.0,
        row_count=4,
    ),
    PtLotSummaryRecord(
        lot="LOT-2026-002",
        material_id="10099999",
        material_text="Smoked Salmon Portions",
        plant_sap="A060",
        elaboration_plant="A060",
        product="Smoked Salmon Portions",
        quality="B",
        calibre="5OZ",
        box_type="BOX-5",
        cmv="CMV-B",
        movement_type="101",
        lot_type="PT",
        species="Salmo salar",
        re_lot=None,
        farm_center="CENTRO-02",
        cages="J-03",
        posting_date_min="2026-01-18",
        posting_date_max="2026-01-19",
        total_label_weight=600.0,
        total_cases=60.0,
        row_count=2,
    ),
)

_ACCOUNTING_FIXTURES: tuple[LotAccountingRecord, ...] = (
    LotAccountingRecord(
        lot="LOT-2026-001",
        plant_sap="A060",
        product="Frozen Salmon Fillet",
        accounting_code="ACC-001",
        lot_type="PT",
        min_date="2026-01-10",
        max_date="2026-01-11",
        lot_created_date="2026-01-10",
        posting_date="2026-01-11",
        label_date="2026-01-11",
        kilos=1200.0,
        cases=120.0,
    ),
    LotAccountingRecord(
        lot="LOT-2026-002",
        plant_sap="A060",
        product="Smoked Salmon Portions",
        accounting_code="ACC-002",
        lot_type="PT",
        min_date="2026-01-18",
        max_date="2026-01-19",
        lot_created_date="2026-01-18",
        posting_date="2026-01-19",
        label_date="2026-01-19",
        kilos=600.0,
        cases=60.0,
    ),
)

_HARVEST_F5_FIXTURES: tuple[HarvestF5Record, ...] = (
    HarvestF5Record(
        record_id=1,
        lot_traceable="LOT-2026-001",
        lot_type="PT",
        elaboration_plant="A060",
        species="Salmo salar",
        product="Frozen Salmon Fillet",
        farm_center="CENTRO-01",
        cages="J-01,J-02",
        f5_number="F5-2026-001",
        harvest_date="2026-01-05",
        plant_intake_date="2026-01-06",
        origin_lots="ORIGIN-01",
        cert_ggn="GGN-DEMO-1",
        cert_asc="ASC-DEMO-1",
        cert_bap="BAP-DEMO-1",
        quality="A",
        calibre="10OZ",
        pieces=2400.0,
        kilos=1200.0,
        yield_pct=75.0,
    ),
    HarvestF5Record(
        record_id=2,
        lot_traceable="LOT-2026-002",
        lot_type="PT",
        elaboration_plant="A060",
        species="Salmo salar",
        product="Smoked Salmon Portions",
        farm_center="CENTRO-02",
        cages="J-03",
        f5_number="F5-2026-002",
        harvest_date="2026-01-12",
        plant_intake_date="2026-01-13",
        origin_lots="ORIGIN-02",
        cert_ggn="GGN-DEMO-2",
        cert_asc=None,
        cert_bap="BAP-DEMO-2",
        quality="B",
        calibre="5OZ",
        pieces=1200.0,
        kilos=600.0,
        yield_pct=78.0,
    ),
)


def _canonical_material_or_none(value: object) -> str | None:
    if value is None:
        return None
    try:
        return normalize_sap_material_id(value)
    except Exception:
        return None


def _record_material_matches(record_material: object, expected: str) -> bool:
    return _canonical_material_or_none(record_material) == expected


def _in_window(start, end, first, last=None):
    """Match single postings or overlapping fixture ranges against [start, end)."""
    if start is None:
        return True
    return first is not None and first < end and (last or first) >= start


def _bounded(records: list, max_rows: int) -> tuple[tuple, bool]:
    truncated = len(records) > max_rows
    return tuple(records[:max_rows]), truncated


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

    def fetch_material_master(
        self, *, material_ids: tuple[str, ...]
    ) -> tuple[MaterialMasterRecord, ...]:
        canonical_ids = validate_material_ids(material_ids)
        requested = set(canonical_ids)
        return tuple(
            record
            for record in _MASTER_FIXTURES
            if record.material_id in requested
        )

    def fetch_oh08_summary(
        self,
        *,
        material_ids: tuple[str, ...],
        window_start: str,
        window_end: str,
    ) -> tuple[Oh08SummaryRecord, ...]:
        canonical_ids = validate_material_ids(material_ids)
        validate_date_window(
            window_start,
            window_end,
            max_days=MAX_MATERIAL_WINDOW_DAYS,
            default_days=None,
        )
        requested = set(canonical_ids)
        return tuple(
            record
            for record in _OH08_FIXTURES
            if record.material_id in requested
            and _in_window(window_start, window_end, record.posting_date_min, record.posting_date_max)
        )

    def fetch_order_status(
        self,
        *,
        order_number: str | None = None,
        material_id: str | None = None,
        plant: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[OrderStatusRecord, ...], bool]:
        order_code = validate_order_number(order_number)
        material_code = (
            None if material_id is None else normalize_sap_material_id(material_id)
        )
        plant_code = validate_plant_code(plant)
        validate_date_window(
            window_start,
            window_end,
            max_days=MAX_ORDER_WINDOW_DAYS,
            default_days=None,
        )
        limit = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
        matched: list[OrderStatusRecord] = []
        for record in _ORDER_FIXTURES:
            if not _in_window(window_start, window_end, record.posting_date):
                continue
            if order_code is not None and record.order_number != order_code:
                continue
            if material_code is not None and not _record_material_matches(
                record.material_id, material_code
            ):
                continue
            if plant_code is not None and (record.plant or "").upper() != plant_code:
                continue
            matched.append(record)
        matched.sort(key=lambda item: (item.posting_date or "", item.order_number), reverse=True)
        return _bounded(matched, limit)

    def fetch_plan_compliance(
        self,
        *,
        order_number: str | None = None,
        material_id: str | None = None,
        plant: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[PlanComplianceRecord, ...], bool]:
        order_code = validate_order_number(order_number)
        material_code = (
            None if material_id is None else normalize_sap_material_id(material_id)
        )
        plant_code = validate_plant_code(plant)
        validate_date_window(
            window_start,
            window_end,
            max_days=MAX_ORDER_WINDOW_DAYS,
            default_days=None,
        )
        limit = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
        matched: list[PlanComplianceRecord] = []
        for record in _PLAN_FIXTURES:
            if not _in_window(window_start, window_end, record.posting_date_min, record.posting_date_max):
                continue
            if order_code is not None and record.order_number != order_code:
                continue
            if material_code is not None and not _record_material_matches(
                record.material_id, material_code
            ):
                continue
            if plant_code is not None and (record.plant or "").upper() != plant_code:
                continue
            matched.append(record)
        matched.sort(key=lambda item: (item.posting_date_max or "", item.order_number or ""),
                     reverse=True)
        return _bounded(matched, limit)

    def fetch_pt_lot_summary(
        self,
        *,
        lot: str | None = None,
        material_id: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[PtLotSummaryRecord, ...], bool]:
        lot_code = None if lot is None else validate_lot_code(lot)
        material_code = (
            None if material_id is None else normalize_sap_material_id(material_id)
        )
        validate_date_window(
            window_start,
            window_end,
            max_days=MAX_MATERIAL_WINDOW_DAYS,
            default_days=None,
        )
        limit = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
        matched = [
            record
            for record in _PT_FIXTURES
            if (lot_code is None or record.lot == lot_code)
            and _in_window(window_start, window_end, record.posting_date_min, record.posting_date_max)
            and (
                material_code is None
                or _record_material_matches(record.material_id, material_code)
            )
        ]
        matched.sort(key=lambda item: (item.posting_date_max or "", item.lot), reverse=True)
        return _bounded(matched, limit)

    def fetch_lot_accounting(
        self, *, lot: str, max_rows: int = 50
    ) -> tuple[tuple[LotAccountingRecord, ...], bool]:
        lot_code = validate_lot_code(lot)
        limit = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
        matched = [
            record for record in _ACCOUNTING_FIXTURES if record.lot == lot_code
        ]
        matched.sort(key=lambda item: (item.min_date or "", item.posting_date or ""))
        return _bounded(matched, limit)

    def fetch_harvest_f5(
        self, *, lot: str, max_rows: int = 50
    ) -> tuple[tuple[HarvestF5Record, ...], bool]:
        lot_code = validate_lot_code(lot)
        limit = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
        matched = [
            record for record in _HARVEST_F5_FIXTURES if record.lot_traceable == lot_code
        ]
        matched.sort(
            key=lambda item: (item.harvest_date or "", item.record_id or 0)
        )
        return _bounded(matched, limit)

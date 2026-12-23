"""Deterministic synthetic Synapse catalog for offline demos and tests.

All metadata is synthetic and contains no secrets, credentials, or row data.
"""

from __future__ import annotations

from collections import defaultdict
from typing import NamedTuple

from .catalog import (
    DEMO_ALIAS, validate_object_name, validate_pagination, validate_query_fragment,
    validate_schema, validate_table_type,
)
from .contracts import (
    ALLOWED_SCHEMAS,
    ColumnInfo,
    DatasetFreshnessRecord,
    EmittedLabelRecord,
    HarvestF5Record,
    LotAccountingRecord,
    MaterialMasterRecord,
    Mb51MovementRecord,
    Mb51SummaryRecord,
    Oh08SummaryRecord,
    OrderStatusRecord,
    PlanComplianceRecord,
    PtLotSummaryRecord,
    PtStockRecord,
    RimStockRecord,
    SapPmNotificationRecord,
    SapPmOrderRecord,
    SchemaObjectCount,
    ShoplogixDowntimeRecord,
    SynapseQueryError,
    TableSummary,
    ViewDefinition,
)
from .diagnostics import (
    classify_label_anomaly_codes,
    classify_stock_anomaly_codes,
    validate_downtime_pm_request,
    validate_freshness_datasets,
    validate_label_anomalies_request,
    validate_stock_anomalies_request,
)
from .inventory_labels import (
    validate_labels_request,
    validate_mb51_request,
    validate_pt_stock_request,
    validate_rim_stock_request,
)
from .master_trace import (
    MAX_ROWS_LIMIT,
    normalize_sap_material_id,
    validate_lot_trace_request,
    validate_material_ids,
    validate_max_rows,
    validate_oh08_window,
    validate_order_status_request,
    validate_pt_lot_summary_request,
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
        ColumnInfo(5, "FechaProcesoLote", "datetime2", None, None, 0, True),
        ColumnInfo(6, "CódigoPlanta", "nvarchar", 20, None, None, True),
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


_MB51_DETAIL_FIXTURES: tuple[Mb51MovementRecord, ...] = (
    Mb51MovementRecord(
        document_id="50000001",
        item_position="0001",
        fiscal_year="2026",
        movement_type="101",
        material_id="10012345",
        material_description="Frozen Salmon Fillet 10 oz",
        plant="A060",
        storage_location="BOD-01",
        lot="LOT-2026-001",
        purchase_order="PO-1001",
        production_order="40001234",
        reservation_id="RES-1001",
        reservation_item="1",
        posting_date="2026-01-10",
        document_date="2026-01-09",
        entry_time="08:15:00",
        base_quantity=1200.0,
        base_uom="KG",
        entry_quantity=1200.0,
        entry_uom="KG",
        local_amount=120000.0,
        currency="USD",
        document_reference="MB51-DEMO-1",
    ),
    Mb51MovementRecord(
        document_id="50000002",
        item_position="0001",
        fiscal_year="2026",
        movement_type="261",
        material_id="10012345",
        material_description="Frozen Salmon Fillet 10 oz",
        plant="A060",
        storage_location="BOD-01",
        lot="LOT-2026-001",
        production_order="40001234",
        reservation_id="RES-1001",
        reservation_item="1",
        posting_date="2026-01-15",
        document_date="2026-01-14",
        entry_time="10:30:00",
        base_quantity=-50.0,
        base_uom="KG",
        entry_quantity=-50.0,
        entry_uom="KG",
        local_amount=-5000.0,
        currency="USD",
        document_reference="MB51-DEMO-2",
    ),
    Mb51MovementRecord(
        document_id="50000003",
        item_position="0001",
        fiscal_year="2026",
        movement_type="101",
        material_id="10099999",
        material_description="Smoked Salmon Portions",
        plant="A061",
        storage_location="BOD-02",
        lot="LOT-2026-002",
        purchase_order="PO-2001",
        production_order="40005678",
        reservation_id="RES-2001",
        posting_date="2026-01-20",
        document_date="2026-01-19",
        entry_time="09:00:00",
        base_quantity=600.0,
        base_uom="KG",
        entry_quantity=600.0,
        entry_uom="KG",
        local_amount=60000.0,
        currency="USD",
        document_reference="MB51-DEMO-3",
    ),
    Mb51MovementRecord(
        document_id="50000004",
        item_position="0002",
        fiscal_year="2026",
        movement_type="311",
        material_id="10012345",
        material_description="Frozen Salmon Fillet 10 oz",
        plant="A060",
        storage_location="BOD-02",
        lot="LOT-2026-001",
        posting_date="2026-01-31",
        document_date="2026-01-30",
        entry_time="14:45:00",
        base_quantity=100.0,
        base_uom="KG",
        entry_quantity=100.0,
        entry_uom="KG",
        local_amount=10000.0,
        currency="USD",
        document_reference="MB51-DEMO-4",
    ),
    Mb51MovementRecord(
        document_id="50000005",
        item_position="0001",
        fiscal_year="2026",
        movement_type="261",
        material_id="10012345",
        material_description="Frozen Salmon Fillet 10 oz",
        plant="A060",
        storage_location="BOD-01",
        lot="LOT-2026-001",
        production_order="40001234",
        reservation_id="RES-1001",
        posting_date="2026-02-01",
        document_date="2026-01-31",
        entry_time="07:20:00",
        base_quantity=-20.0,
        base_uom="KG",
        entry_quantity=-20.0,
        entry_uom="KG",
        local_amount=-2000.0,
        currency="USD",
        document_reference="MB51-DEMO-5",
    ),
)

_PT_STOCK_FIXTURES: tuple[PtStockRecord, ...] = (
    PtStockRecord(
        snapshot_date="2026-01-15",
        plant="A060",
        plant_text="Plant A060",
        storage_location="BOD-01",
        storage_location_text="Cold Storage 1",
        material_id="10012345",
        material_text="Frozen Salmon Fillet 10 oz",
        lot="LOT-2026-001",
        lot_status="UNRESTRICTED",
        lot_status_text="Unrestricted",
        manufacture_date="2026-01-03",
        expiration_date="2027-01-03",
        remaining_shelf_life="352",
        shelf_life_class="A",
        quality="A",
        calibre_quality="10OZ",
        cut="FILLET",
        market="US",
        species="Salmo salar",
        base_uom="KG",
        total_stock=1200.0,
        free_stock=1000.0,
        inspection_stock=150.0,
        transit_stock=30.0,
        blocked_stock=20.0,
        total_cases=120.0,
        inspection_cases=15.0,
        transit_cases=3.0,
        blocked_cases=2.0,
    ),
    PtStockRecord(
        snapshot_date="2026-01-16",
        plant="A060",
        plant_text="Plant A060",
        storage_location="BOD-02",
        storage_location_text="Cold Storage 2",
        material_id="10099999",
        material_text="Smoked Salmon Portions",
        lot="LOT-2026-002",
        lot_status="UNRESTRICTED",
        lot_status_text="Unrestricted",
        manufacture_date="2026-01-05",
        expiration_date="2026-07-04",
        remaining_shelf_life="169",
        shelf_life_class="B",
        quality="B",
        calibre_quality="5OZ",
        cut="PORTION",
        market="EU",
        species="Salmo salar",
        base_uom="KG",
        total_stock=600.0,
        free_stock=600.0,
        inspection_stock=0.0,
        transit_stock=0.0,
        blocked_stock=0.0,
        total_cases=60.0,
        inspection_cases=0.0,
        transit_cases=0.0,
        blocked_cases=0.0,
    ),
    PtStockRecord(
        snapshot_date="2026-01-20",
        plant="A061",
        plant_text="Plant A061",
        storage_location="BOD-01",
        storage_location_text="Cold Storage 1",
        material_id="10012345",
        material_text="Frozen Salmon Fillet 10 oz",
        lot="LOT-2026-003",
        lot_status="RESTRICTED",
        lot_status_text="Restricted",
        manufacture_date="2026-01-08",
        expiration_date="2027-01-08",
        remaining_shelf_life="353",
        shelf_life_class="A",
        quality="A",
        calibre_quality="10OZ",
        cut="FILLET",
        market="US",
        species="Salmo salar",
        base_uom="KG",
        total_stock=100.0,
        free_stock=0.0,
        inspection_stock=0.0,
        transit_stock=0.0,
        blocked_stock=100.0,
        total_cases=10.0,
        inspection_cases=0.0,
        transit_cases=0.0,
        blocked_cases=10.0,
    ),
)

_RIM_STOCK_FIXTURES: tuple[RimStockRecord, ...] = (
    RimStockRecord(
        plant="A060",
        calmonth="202601",
        storage_location="BOD-01",
        material_id="10012345",
        description="Frozen Salmon Fillet 10 oz",
        base_uom="KG",
        free_stock=900.0,
        transit_stock=50.0,
    ),
    RimStockRecord(
        plant="A060",
        calmonth="202601",
        storage_location="BOD-02",
        material_id="10012345",
        description="Frozen Salmon Fillet 10 oz",
        base_uom="KG",
        free_stock=300.0,
        transit_stock=10.0,
    ),
    RimStockRecord(
        plant="A061",
        calmonth="202601",
        storage_location="BOD-01",
        material_id="10099999",
        description="Smoked Salmon Portions",
        base_uom="KG",
        free_stock=400.0,
        transit_stock=0.0,
    ),
    RimStockRecord(
        plant="A060",
        calmonth="202602",
        storage_location="BOD-01",
        material_id="10099999",
        description="Smoked Salmon Portions",
        base_uom="KG",
        free_stock=200.0,
        transit_stock=5.0,
    ),
)

_EMITTED_LABEL_FIXTURES: tuple[EmittedLabelRecord, ...] = (
    EmittedLabelRecord(
        label_number="LBL-2026-0001",
        plant="A060",
        status="EMITTED",
        material_id="10012345",
        material_text="Frozen Salmon Fillet 10 oz",
        manufacture_date="2026-01-03",
        expiration_date="2027-01-03",
        net_weight_kg=10.0,
        traceable_lot="LOT-2026-001",
        sap_lot="LOT-2026-001",
        elaboration_plant="A060",
        farm_center="CENTRO-01",
        cages="J-01,J-02",
        cert_global_gap="GGN-DEMO-1",
        cert_asc="ASC-DEMO-1",
        cert_bap="BAP-DEMO-1",
        restrictions=("RESTRICTED-MARKET",),
        transport_number="TR-001",
        work_order="40001234",
        shipping_status="PENDING",
        outer_packaging_code="BOX-10",
        units_per_pack="10",
        sales_order="SO-1001",
        po_reference="PO-1001",
        eligible_markets=("Chile", "EE.UU."),
    ),
    EmittedLabelRecord(
        label_number="LBL-2026-0002",
        plant="A060",
        status="EMITTED",
        material_id="10099999",
        material_text="Smoked Salmon Portions",
        manufacture_date="2026-01-05",
        expiration_date="2026-07-04",
        net_weight_kg=5.0,
        traceable_lot="LOT-2026-002",
        sap_lot="LOT-2026-002",
        elaboration_plant="A060",
        farm_center="CENTRO-02",
        cages="J-03",
        cert_global_gap="GGN-DEMO-2",
        cert_asc=None,
        cert_bap="BAP-DEMO-2",
        restrictions=(),
        transport_number="TR-002",
        work_order="40005678",
        shipping_status="SHIPPED",
        outer_packaging_code="BOX-5",
        units_per_pack="5",
        sales_order="SO-1002",
        po_reference="PO-1002",
        eligible_markets=("Japón", "Chile"),
    ),
    EmittedLabelRecord(
        label_number="LBL-2026-0003",
        plant="A061",
        status="VOID",
        material_id="10012345",
        material_text="Frozen Salmon Fillet 10 oz",
        manufacture_date="2026-01-08",
        expiration_date="2027-01-08",
        net_weight_kg=None,
        traceable_lot="LOT-2026-003",
        sap_lot="LOT-2026-003",
        elaboration_plant="A061",
        farm_center="CENTRO-03",
        cages="J-04",
        cert_global_gap=None,
        cert_asc=None,
        cert_bap=None,
        restrictions=("QUARANTINE",),
        transport_number="TR-003",
        work_order="40007890",
        shipping_status=None,
        outer_packaging_code="BOX-10",
        units_per_pack="10",
        sales_order="SO-1003",
        po_reference="PO-1003",
        eligible_markets=(),
    ),
)

_MB51_SCOPE_TYPES = {
    "consumptions": frozenset({"201", "221", "231", "261", "262"}),
    "receipts": frozenset({"101", "501"}),
    "transfers": frozenset({"311", "321", "415"}),
}

_FRESHNESS_FIXTURES: tuple[DatasetFreshnessRecord, ...] = (
    DatasetFreshnessRecord(
        dataset="vmb51",
        source_object="IND.vMB51",
        latest_marker="2026-01-31",
        marker_kind="date",
        row_present=True,
    ),
    DatasetFreshnessRecord(
        dataset="pt_stock",
        source_object="BW.vStock_PT_Acuicola_OH20",
        latest_marker="2026-01-20",
        marker_kind="date",
        row_present=True,
    ),
    DatasetFreshnessRecord(
        dataset="rim_stock",
        source_object="BW.InformeStockRIM_OH13",
        latest_marker="202602",
        marker_kind="calmonth",
        row_present=True,
    ),
    DatasetFreshnessRecord(
        dataset="oh08",
        source_object="BW.ListaMateriales_OH08-1",
        latest_marker="2026-02-15",
        marker_kind="date",
        row_present=True,
    ),
    DatasetFreshnessRecord(
        dataset="pt_consolidado",
        source_object="IND.consolidadoMaterialesXLS",
        latest_marker="2026-02-15",
        marker_kind="date",
        row_present=True,
    ),
    DatasetFreshnessRecord(
        dataset="plan_compliance",
        source_object="IND.vPlanCompliance",
        latest_marker="2026-02-10",
        marker_kind="date",
        row_present=True,
    ),
    DatasetFreshnessRecord(
        dataset="shoplogix_paros",
        source_object="IND_GOLD.SHOPLOGIX_FACT_PAROS",
        latest_marker="2026-02-14",
        marker_kind="date",
        row_present=True,
    ),
)
_FRESHNESS_BY_DATASET = {
    record.dataset: record for record in _FRESHNESS_FIXTURES
}

class _DowntimeEvent(NamedTuple):
    day: str
    plant: str
    area: str
    machine: str
    category: str
    reason: str
    duration: float


_SHOPLOGIX_EVENTS = (
    _DowntimeEvent("2026-01-10", "A060", "FILLET", "LINE-01", "UNPLANNED", "BLADE_CHANGE", 20),
    _DowntimeEvent("2026-01-12", "A060", "FILLET", "LINE-01", "UNPLANNED", "BLADE_CHANGE", 25),
    _DowntimeEvent("2026-01-15", "A060", "FILLET", "LINE-01", "UNPLANNED", "CONVEYOR_JAM", 15),
    _DowntimeEvent("2026-01-20", "A061", "PACK", "LINE-02", "PLANNED", "CONVEYOR_JAM", 30),
)

_SAP_PM_ORDER_FIXTURES: tuple[SapPmOrderRecord, ...] = (
    SapPmOrderRecord(
        record_id=1,
        order_number="PM-1001",
        order_type="PM01",
        plant="A060",
        equipment_id="EQ-001",
        equipment_text="Fillet Line 1",
        short_text="Preventive maintenance",
        phase="RELEASED",
        system_status="REL",
        start_date="2026-01-10",
        finish_date="2026-01-11",
        work_center="WC-01",
        activity_type="MAINT",
    ),
    SapPmOrderRecord(
        record_id=2,
        order_number="PM-1002",
        order_type="PM02",
        plant="A061",
        equipment_id="EQ-002",
        equipment_text="Packing Line 2",
        short_text="Corrective maintenance",
        phase="CLOSED",
        system_status="CLSD",
        start_date="2026-01-20",
        finish_date="2026-01-22",
        work_center="WC-02",
        activity_type="MAINT",
    ),
)

_SAP_PM_NOTIFICATION_FIXTURES: tuple[SapPmNotificationRecord, ...] = (
    SapPmNotificationRecord(
        record_id=1,
        order_number="PM-1001",
        plant="A060",
        equipment_id="EQ-001",
        equipment_text="Fillet Line 1",
        work_center="WC-01",
        created_date="2026-01-12",
        malfunction_start="2026-01-10",
        malfunction_end="2026-01-12",
        downtime_raw="2.5",
        breakdown=True,
        system_status="OPEN",
        damage_text="Blade wear",
        cause_group_text="Wear",
    ),
    SapPmNotificationRecord(
        record_id=2,
        order_number="PM-1002",
        plant="A061",
        equipment_id="EQ-002",
        equipment_text="Packing Line 2",
        work_center="WC-02",
        created_date="2026-01-21",
        malfunction_start="2026-01-20",
        malfunction_end="2026-01-21",
        downtime_raw="1.0",
        breakdown=False,
        system_status="CLOSED",
        damage_text="Sensor adjustment",
        cause_group_text="Adjustment",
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

    def operational_logs_available(self) -> bool:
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
        start, end = validate_oh08_window(window_start, window_end)
        requested = set(canonical_ids)
        return tuple(
            record
            for record in _OH08_FIXTURES
            if record.material_id in requested
            and _in_window(start, end, record.posting_date_min, record.posting_date_max)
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
        request = validate_order_status_request(
            order_number,
            material_id,
            plant,
            window_start,
            window_end,
            max_rows=max_rows,
        )
        order_code = request["order_number"]
        material_code = request["material_id"]
        plant_code = request["plant"]
        matched: list[OrderStatusRecord] = []
        for record in _ORDER_FIXTURES:
            if not _in_window(
                request["window_start"], request["window_end"], record.posting_date
            ):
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
        return _bounded(matched, request["max_rows"])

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
        request = validate_order_status_request(
            order_number,
            material_id,
            plant,
            window_start,
            window_end,
            max_rows=max_rows,
        )
        order_code = request["order_number"]
        material_code = request["material_id"]
        plant_code = request["plant"]
        matched: list[PlanComplianceRecord] = []
        for record in _PLAN_FIXTURES:
            if not _in_window(
                request["window_start"], request["window_end"],
                record.posting_date_min, record.posting_date_max,
            ):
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
        return _bounded(matched, request["max_rows"])

    def fetch_pt_lot_summary(
        self,
        *,
        lot: str | None = None,
        material_id: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[PtLotSummaryRecord, ...], bool]:
        request = validate_pt_lot_summary_request(
            lot, material_id, window_start, window_end, max_rows
        )
        lot_code = request["lot"]
        material_code = request["material_id"]
        matched = [
            record
            for record in _PT_FIXTURES
            if (lot_code is None or record.lot == lot_code)
            and _in_window(
                request["window_start"], request["window_end"],
                record.posting_date_min, record.posting_date_max,
            )
            and (
                material_code is None
                or _record_material_matches(record.material_id, material_code)
            )
        ]
        matched.sort(key=lambda item: (item.posting_date_max or "", item.lot), reverse=True)
        return _bounded(matched, request["max_rows"])

    def fetch_lot_accounting(
        self,
        *,
        lot: str,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[LotAccountingRecord, ...], bool]:
        request = validate_lot_trace_request(
            lot, window_start, window_end, max_rows=max_rows
        )
        matched = [
            record
            for record in _ACCOUNTING_FIXTURES
            if record.lot == request["lot"]
            and _in_window(
                request["window_start"],
                request["window_end"],
                record.posting_date,
            )
        ]
        matched.sort(key=lambda item: (item.min_date or "", item.posting_date or ""))
        return _bounded(matched, request["max_rows"])

    def fetch_harvest_f5(
        self,
        *,
        lot: str,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[HarvestF5Record, ...], bool]:
        request = validate_lot_trace_request(
            lot, window_start, window_end, max_rows=max_rows
        )
        matched = [
            record
            for record in _HARVEST_F5_FIXTURES
            if record.lot_traceable == request["lot"]
            and _in_window(
                request["window_start"],
                request["window_end"],
                record.harvest_date,
            )
        ]
        matched.sort(
            key=lambda item: (item.harvest_date or "", item.record_id or 0)
        )
        return _bounded(matched, request["max_rows"])

    def _mb51_detail_rows(
        self,
        *,
        view_scope: str,
        window_start: str,
        window_end: str,
        material_id: str | None,
        lot: str | None,
        plant: str | None,
        storage_location: str | None,
        movement_type: str | None,
        order_number: str | None,
        reservation_id: str | None,
        mode: str,
        max_rows: int,
    ) -> list[Mb51MovementRecord]:
        request = validate_mb51_request(
            view_scope, mode, window_start, window_end, material_id, lot, plant,
            storage_location, movement_type, order_number, reservation_id, max_rows,
        )
        scope = request["view_scope"]
        start, end = request["window_start"], request["window_end"]
        material_code = request["material_id"]
        lot_code = request["lot"]
        plant_code = request["plant"]
        storage_code = request["storage_location"]
        movement_code = request["movement_type"]
        order_code = request["order_number"]
        reservation_code = request["reservation_id"]
        matched: list[Mb51MovementRecord] = []
        for record in _MB51_DETAIL_FIXTURES:
            movement = (record.movement_type or "").strip().upper()
            if scope != "all" and movement not in _MB51_SCOPE_TYPES[scope]:
                continue
            if not _in_window(start, end, record.posting_date):
                continue
            if material_code is not None and not _record_material_matches(
                record.material_id, material_code
            ):
                continue
            if lot_code is not None and record.lot != lot_code:
                continue
            if plant_code is not None and (record.plant or "").upper() != plant_code:
                continue
            if (
                storage_code is not None
                and (record.storage_location or "").upper() != storage_code
            ):
                continue
            if movement_code is not None and movement != movement_code:
                continue
            if order_code is not None and order_code != record.production_order:
                continue
            if (
                reservation_code is not None
                and record.reservation_id != reservation_code
            ):
                continue
            matched.append(record)
        matched.sort(
            key=lambda item: (
                item.posting_date or "",
                item.document_id or "",
                item.item_position or "",
            ),
            reverse=True,
        )
        return matched

    def fetch_mb51_detail(
        self,
        *,
        view_scope: str,
        window_start: str,
        window_end: str,
        material_id: str | None = None,
        lot: str | None = None,
        plant: str | None = None,
        storage_location: str | None = None,
        movement_type: str | None = None,
        order_number: str | None = None,
        reservation_id: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[Mb51MovementRecord, ...], bool]:
        limit = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
        matched = self._mb51_detail_rows(
            mode="detail", max_rows=max_rows,
            view_scope=view_scope,
            window_start=window_start,
            window_end=window_end,
            material_id=material_id,
            lot=lot,
            plant=plant,
            storage_location=storage_location,
            movement_type=movement_type,
            order_number=order_number,
            reservation_id=reservation_id,
        )
        return _bounded(matched, limit)

    def fetch_mb51_summary(
        self,
        *,
        view_scope: str,
        window_start: str,
        window_end: str,
        material_id: str | None = None,
        lot: str | None = None,
        plant: str | None = None,
        storage_location: str | None = None,
        movement_type: str | None = None,
        order_number: str | None = None,
        reservation_id: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[Mb51SummaryRecord, ...], bool]:
        limit = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
        rows = self._mb51_detail_rows(
            mode="summary", max_rows=max_rows,
            view_scope=view_scope,
            window_start=window_start,
            window_end=window_end,
            material_id=material_id,
            lot=lot,
            plant=plant,
            storage_location=storage_location,
            movement_type=movement_type,
            order_number=order_number,
            reservation_id=reservation_id,
        )
        groups: dict[tuple, list[Mb51MovementRecord]] = {}
        for record in rows:
            key = (
                record.material_id,
                record.material_description,
                record.plant,
                record.storage_location,
                record.movement_type,
                record.base_uom,
            )
            groups.setdefault(key, []).append(record)
        summaries: list[Mb51SummaryRecord] = []
        for key, group in groups.items():
            quantities = [
                record.base_quantity
                for record in group
                if record.base_quantity is not None
            ]
            amounts = [
                record.local_amount
                for record in group
                if record.local_amount is not None
            ]
            dates = [
                date
                for record in group
                if (date := record.posting_date) is not None
            ]
            summaries.append(
                Mb51SummaryRecord(
                    material_id=key[0],
                    material_description=key[1],
                    plant=key[2],
                    storage_location=key[3],
                    movement_type=key[4],
                    base_uom=key[5],
                    movement_count=len(group),
                    total_base_quantity=sum(quantities) if quantities else None,
                    total_local_amount=sum(amounts) if amounts else None,
                    posting_date_min=min(dates) if dates else None,
                    posting_date_max=max(dates) if dates else None,
                )
            )
        summaries.sort(
            key=lambda item: (
                item.posting_date_max or "",
                item.material_id or "",
                item.movement_type or "",
                item.storage_location or "",
            ),
            reverse=True,
        )
        return _bounded(summaries, limit)

    def fetch_pt_stock(
        self,
        *,
        material_id: str | None = None,
        lot: str | None = None,
        plant: str | None = None,
        storage_location: str | None = None,
        snapshot_date: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[PtStockRecord, ...], bool]:
        request = validate_pt_stock_request(material_id, lot, plant, storage_location,
                                            snapshot_date, max_rows)
        material_code = request["material_id"]
        lot_code = request["lot"]
        plant_code = request["plant"]
        storage_code = request["storage_location"]
        snapshot = request["snapshot_date"]
        limit = request["max_rows"]
        matched = [
            record
            for record in _PT_STOCK_FIXTURES
            if (
                material_code is None
                or _record_material_matches(record.material_id, material_code)
            )
            and (lot_code is None or record.lot == lot_code)
            and (plant_code is None or (record.plant or "").upper() == plant_code)
            and (
                storage_code is None
                or (record.storage_location or "").upper() == storage_code
            )
            and (snapshot is None or record.snapshot_date == snapshot)
        ]
        matched.sort(
            key=lambda item: (
                item.snapshot_date or "",
                item.material_id or "",
                item.lot or "",
            ),
            reverse=True,
        )
        return _bounded(matched, limit)

    def fetch_rim_stock(
        self,
        *,
        material_ids: tuple[str, ...] = (),
        plant: str | None = None,
        storage_location: str | None = None,
        calmonth: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[RimStockRecord, ...], bool]:
        request = validate_rim_stock_request(
            None if material_ids == () else material_ids, plant, storage_location, calmonth, max_rows
        )
        requested = set(request["material_ids"])
        plant_code = request["plant"]
        storage_code = request["storage_location"]
        month_code = request["calmonth"]
        limit = request["max_rows"]
        latest = {}
        if month_code is None:
            for row in _RIM_STOCK_FIXTURES:
                if row.plant and row.calmonth:
                    latest[row.plant] = max(latest.get(row.plant, ""), row.calmonth)
        matched = [
            record
            for record in _RIM_STOCK_FIXTURES
            if (
                not requested
                or _canonical_material_or_none(record.material_id) in requested
            )
            and (plant_code is None or (record.plant or "").upper() == plant_code)
            and (
                storage_code is None
                or (record.storage_location or "").upper() == storage_code
            )
            and record.calmonth is not None
            and record.calmonth == (month_code or latest.get(record.plant))
        ]
        matched.sort(
            key=lambda item: (
                item.calmonth or "",
                item.plant or "",
                item.material_id or "",
                item.storage_location or "",
            ),
            reverse=True,
        )
        return _bounded(matched, limit)

    def fetch_emitted_labels(
        self,
        *,
        label_number: str | None = None,
        lot: str | None = None,
        sap_lot: str | None = None,
        material_id: str | None = None,
        work_order: str | None = None,
        plant: str | None = None,
        max_rows: int = 50,
        window_start: str | None = None,
        window_end: str | None = None,
    ) -> tuple[tuple[EmittedLabelRecord, ...], bool]:
        request = validate_labels_request(
            label_number, lot, sap_lot, material_id, work_order, plant,
            max_rows, window_start, window_end,
        )
        label_code = request["label_number"]
        lot_code = request["lot"]
        sap_code = request["sap_lot"]
        material_code = request["material_id"]
        work_code = request["work_order"]
        plant_code = request["plant"]
        limit = request["max_rows"]
        matched = [
            record
            for record in _EMITTED_LABEL_FIXTURES
            if (label_code is None or record.label_number == label_code)
            and (lot_code is None or record.traceable_lot == lot_code)
            and (sap_code is None or record.sap_lot == sap_code)
            and (
                material_code is None
                or _record_material_matches(record.material_id, material_code)
            )
            and (work_code is None or record.work_order == work_code)
            and (plant_code is None or (record.plant or "").upper() == plant_code)
            and _in_window(
                request["window_start"], request["window_end"],
                record.manufacture_date,
            )
        ]
        matched.sort(key=lambda item: item.label_number or "")
        return _bounded(matched, limit)

    def fetch_dataset_freshness(
        self, *, datasets: tuple[str, ...] = ()
    ) -> tuple[DatasetFreshnessRecord, ...]:
        canonical = validate_freshness_datasets(datasets)
        return tuple(_FRESHNESS_BY_DATASET[name] for name in canonical)

    def fetch_pt_stock_anomalies(
        self,
        *,
        plant: str | None = None,
        material_id: str | None = None,
        snapshot_date: str | None = None,
        expiring_within_days: int = 30,
        max_rows: int = 50,
    ) -> tuple[tuple[PtStockRecord, ...], bool]:
        request = validate_stock_anomalies_request(
            plant,
            material_id,
            snapshot_date,
            expiring_within_days,
            max_rows,
        )
        material_code = request["material_id"]
        plant_code = request["plant"]
        snapshot = request["snapshot_date"] or max(
            (row.snapshot_date for row in _PT_STOCK_FIXTURES if row.snapshot_date), default=None
        )
        limit = request["max_rows"]
        window = request["expiring_within_days"]
        matched = [
            record
            for record in _PT_STOCK_FIXTURES
            if (
                material_code is None
                or _record_material_matches(record.material_id, material_code)
            )
            and (plant_code is None or (record.plant or "").upper() == plant_code)
            and snapshot is not None and record.snapshot_date == snapshot
            and classify_stock_anomaly_codes(
                record, expiring_within_days=window
            )
        ]
        matched.sort(key=lambda row: (
            row.blocked_stock is None, -(row.blocked_stock or 0),
            row.inspection_stock is None, -(row.inspection_stock or 0),
            row.expiration_date or "", row.material_id or "", row.lot or "",
            row.plant or "", row.storage_location or "",
        ))
        return _bounded(matched, limit)

    def fetch_label_anomalies(
        self,
        *,
        plant: str | None = None,
        material_id: str | None = None,
        lot: str | None = None,
        work_order: str | None = None,
        max_rows: int = 50,
        window_start: str | None = None,
        window_end: str | None = None,
    ) -> tuple[tuple[EmittedLabelRecord, ...], bool]:
        request = validate_label_anomalies_request(
            plant, material_id, lot, work_order, max_rows,
            window_start, window_end,
        )
        plant_code = request["plant"]
        material_code = request["material_id"]
        lot_code = request["lot"]
        work_code = request["work_order"]
        limit = request["max_rows"]
        matched = [
            record
            for record in _EMITTED_LABEL_FIXTURES
            if (lot_code is None or record.traceable_lot == lot_code)
            and (
                material_code is None
                or _record_material_matches(record.material_id, material_code)
            )
            and (work_code is None or record.work_order == work_code)
            and (plant_code is None or (record.plant or "").upper() == plant_code)
            and _in_window(
                request["window_start"], request["window_end"],
                record.manufacture_date,
            )
            and classify_label_anomaly_codes(record)
        ]
        # Stable sorts apply the least significant SQL ordering keys first.
        matched.sort(key=lambda row: (row.material_id or "", row.plant or ""))
        matched.sort(key=lambda row: (row.manufacture_date or "", row.label_number or ""), reverse=True)
        return _bounded(matched, limit)

    def fetch_shoplogix_downtime(
        self,
        *,
        window_start: str,
        window_end: str,
        plant: str | None = None,
        area: str | None = None,
        machine: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[ShoplogixDowntimeRecord, ...], bool]:
        request = validate_downtime_pm_request(
            window_start,
            window_end,
            "shoplogix",
            plant,
            area,
            machine,
            None,
            max_rows,
        )
        limit = request["max_rows"]
        groups = defaultdict(list)
        for event in _SHOPLOGIX_EVENTS:
            if not _in_window(request["window_start"], request["window_end"], event.day):
                continue
            if any((request[key] or "").lower() not in value.lower() for key, value in (
                ("plant", event.plant), ("area", event.area), ("machine", event.machine)
            )):
                continue
            key = (event.plant, event.area, event.machine, event.category, event.reason)
            groups[key].append(event)
        matched = [
            ShoplogixDowntimeRecord(
                *key,
                total_duration=sum(event.duration for event in events),
                total_occurrences=len(events),
                date_min=min(event.day for event in events),
                date_max=max(event.day for event in events),
            )
            for key, events in groups.items()
        ]
        matched.sort(
            key=lambda item: (
                item.total_duration is None,
                -(item.total_duration or 0.0),
                -(item.total_occurrences or 0),
                item.plant or "",
                item.process_area or "",
                item.machine or "",
                item.reason or "",
                item.downtime_category or "",
            )
        )
        return _bounded(matched, limit)

    def fetch_sap_pm_orders(
        self,
        *,
        window_start: str,
        window_end: str,
        plant: str | None = None,
        equipment: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[SapPmOrderRecord, ...], bool]:
        request = validate_downtime_pm_request(
            window_start,
            window_end,
            "pm_orders",
            plant,
            None,
            None,
            equipment,
            max_rows,
        )
        plant_code = request["plant"]
        equipment_code = request["equipment"]
        limit = request["max_rows"]
        matched = [
            record
            for record in _SAP_PM_ORDER_FIXTURES
            if _in_window(
                request["window_start"],
                request["window_end"],
                record.start_date,
            )
            and (plant_code is None or (record.plant or "").upper() == plant_code)
            and (
                equipment_code is None
                or (record.equipment_id or "").casefold()
                == equipment_code.casefold()
            )
        ]
        matched.sort(
            key=lambda item: (item.start_date or "", item.record_id or 0),
            reverse=True,
        )
        return _bounded(matched, limit)

    def fetch_sap_pm_notifications(
        self,
        *,
        window_start: str,
        window_end: str,
        plant: str | None = None,
        equipment: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[SapPmNotificationRecord, ...], bool]:
        request = validate_downtime_pm_request(
            window_start,
            window_end,
            "pm_notifications",
            plant,
            None,
            None,
            equipment,
            max_rows,
        )
        plant_code = request["plant"]
        equipment_code = request["equipment"]
        limit = request["max_rows"]
        matched = [
            record
            for record in _SAP_PM_NOTIFICATION_FIXTURES
            if _in_window(
                request["window_start"],
                request["window_end"],
                record.created_date,
            )
            and (plant_code is None or (record.plant or "").upper() == plant_code)
            and (
                equipment_code is None
                or (record.equipment_id or "").casefold()
                == equipment_code.casefold()
            )
        ]
        matched.sort(
            key=lambda item: (item.created_date or "", item.record_id or 0),
            reverse=True,
        )
        return _bounded(matched, limit)

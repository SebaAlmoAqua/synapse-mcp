"""Shared hexagonal ports, env gates, and typed contracts for synapse_reader.

Zero database, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Protocol, runtime_checkable

DEFAULT_SYNAPSE_SERVER = "synw-prd-datalake-eus2-ondemand"
DEFAULT_SYNAPSE_DATABASE = "ondemand"
DEFAULT_SYNAPSE_ENDPOINT = f"{DEFAULT_SYNAPSE_SERVER}.sql.azuresynapse.net"

SYNAPSE_LIVE_SQL_ENV = "SYNAPSE_LIVE_SQL"
SYNAPSE_REVEAL_SQL_ENV = "SYNAPSE_REVEAL_SQL"
SYNAPSE_OPERATIONAL_LOGS_ENV = "SYNAPSE_OPERATIONAL_LOGS"
SYNAPSE_MEMORY_DB_ENV = "SYNAPSE_MEMORY_DB"
SYNAPSE_MEMORY_WRITE_ENV = "SYNAPSE_MEMORY_WRITE"
SYNAPSE_PLAYBOOK_DB_ENV = "SYNAPSE_PLAYBOOK_DB"
SYNAPSE_PLAYBOOK_WRITE_ENV = "SYNAPSE_PLAYBOOK_WRITE"
SYNAPSE_GRAPH_DB_ENV = "SYNAPSE_GRAPH_DB"
SYNAPSE_GRAPH_BUILD_ENV = "SYNAPSE_GRAPH_BUILD"
SYNAPSE_SERVER_ENV = "SYNAPSE_SERVER"
SYNAPSE_DATABASE_ENV = "SYNAPSE_DATABASE"
SYNAPSE_ODBC_DRIVER_ENV = "SYNAPSE_ODBC_DRIVER"

ALLOWED_SCHEMAS = ("BW", "IND", "IND_GOLD")
ALLOWED_TABLE_TYPES = ("ALL", "BASE TABLE", "VIEW")

FRESHNESS_DATASETS = (
    "vmb51",
    "pt_stock",
    "rim_stock",
    "oh08",
    "pt_consolidado",
    "plan_compliance",
    "shoplogix_paros",
)
DOWNTIME_PM_SOURCES = ("all", "shoplogix", "pm_orders", "pm_notifications")
DOWNTIME_PM_MAX_DAYS = 31

MB51_VIEW_SCOPES = {
    "all": "[IND].[vMB51]",
    "consumptions": "[IND].[vMB51Consumos]",
    "receipts": "[IND].[vMB51Ingresos]",
    "transfers": "[IND].[vMB51Traspasos]",
}
MB51_MODES = ("summary", "detail")
MB51_SUMMARY_MAX_DAYS = 90
MB51_DETAIL_MAX_DAYS = 31
KEY_LABEL_MARKETS = (
    "Chile",
    "EE.UU.",
    "Japón",
    "China",
    "Brasil",
    "Federación Rusa",
    "Canadá",
    "Mexico",
    "Reino Unido",
    "Corea del Sur",
)

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _truthy_env(
    name: str, environ: Mapping[str, str] | None = None
) -> bool:
    source = os.environ if environ is None else environ
    raw = source.get(name)
    return isinstance(raw, str) and raw.strip().lower() in _TRUTHY


def live_sql_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the local operator explicitly opted in to live Synapse reads."""
    return _truthy_env(SYNAPSE_LIVE_SQL_ENV, environ)


def reveal_sql_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the local operator explicitly opted in to view SQL reveal."""
    return _truthy_env(SYNAPSE_REVEAL_SQL_ENV, environ)


def operational_logs_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the local operator explicitly opted in to Shoplogix/SAP PM reads."""
    return _truthy_env(SYNAPSE_OPERATIONAL_LOGS_ENV, environ)


class SynapseQueryError(ValueError):
    """Typed rejection for invalid caller-supplied query parameters."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(detail)


class SourceUnavailable(RuntimeError):
    """Raised when live Synapse reads are disabled or unavailable."""

    def __init__(self, code: str = "source_unavailable", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class CatalogUnavailable(RuntimeError):
    """Redacted transport, auth, endpoint, or query failure."""

    def __init__(self, code: str = "catalog_unavailable", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class MemoryValidationError(ValueError):
    """Typed rejection for invalid structured incident-memory input."""

    def __init__(self, code: str = "invalid_request", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class MemoryStoreError(RuntimeError):
    """Redacted SQLite incident-memory store I/O or integrity failure."""

    def __init__(self, code: str = "source_error", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class PlaybookValidationError(ValueError):
    """Typed rejection for invalid local playbook input."""

    def __init__(self, code: str = "invalid_request", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class PlaybookStoreError(RuntimeError):
    """Redacted SQLite playbook store I/O or integrity failure."""

    def __init__(self, code: str = "source_error", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class GraphValidationError(ValueError):
    """Typed rejection for invalid Knowledge Graph request or path parameters."""

    def __init__(self, code: str = "invalid_request", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class GraphStoreError(RuntimeError):
    """Redacted SQLite Knowledge Graph store I/O, integrity, or build failure."""

    def __init__(self, code: str = "source_error", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


@dataclass(frozen=True)
class MemorySearchRequest:
    case_id: str | None = None
    component: str | None = None
    operation: str | None = None
    error_code: str | None = None
    include_history: bool = False
    max_rows: int = 50


@dataclass(frozen=True)
class MemoryRecordRequest:
    case_id: str
    status: str
    component: str
    operation: str
    error_code: str
    evidence_ref: str
    cause_code: str | None = None
    resolution_code: str | None = None
    decided_by: str | None = None


@dataclass(frozen=True)
class MemoryRevision:
    case_id: str
    revision: int
    status: str
    component: str
    operation: str
    error_code: str
    evidence_ref: str
    cause_code: str | None
    resolution_code: str | None
    decided_by: str | None
    recorded_at: str


@dataclass(frozen=True)
class PlaybookSearchRequest:
    term: str | None = None
    context: str | None = None
    route_kind: str | None = None
    max_rows: int = 50


@dataclass(frozen=True)
class PlaybookRecordRequest:
    route_key: str
    term_code: str
    context_code: str
    route_kind: str
    target_ref: str
    evidence_ref: str
    status: str = "pending"
    target_field: str | None = None
    verified_sql_sha256: str | None = None
    verified_graph_hash: str | None = None
    decided_by: str | None = None


@dataclass(frozen=True)
class PlaybookRevision:
    route_key: str
    revision: int
    status: str
    term_code: str
    context_code: str
    route_kind: str
    target_ref: str
    target_field: str | None
    verified_sql_sha256: str | None
    verified_graph_hash: str | None
    evidence_ref: str
    decided_by: str
    recorded_at: str


@dataclass(frozen=True)
class TableSummary:
    schema: str
    name: str
    table_type: str


@dataclass(frozen=True)
class ColumnInfo:
    position: int
    name: str
    data_type: str
    max_length: int | None
    precision: int | None
    scale: int | None
    nullable: bool


@dataclass(frozen=True)
class ViewDefinition:
    schema: str
    name: str
    table_type: str
    definition_sql: str | None


@dataclass(frozen=True)
class SchemaObjectCount:
    schema: str
    table_type: str
    count: int


@dataclass(frozen=True)
class MaterialMasterRecord:
    requested_material: str
    material_id: str | None
    created_at: str | None = None
    market: str | None = None
    client: str | None = None
    description: str | None = None
    innova_code: str | None = None
    innova_v1: str | None = None
    innova_correlative: str | None = None
    box_type: str | None = None
    shelf_life_days: float | int | None = None
    standard: str | None = None
    status: str | None = None
    net_weight: float | int | None = None
    gross_weight: float | int | None = None
    sernapesca_code: str | None = None
    net_weight_range: str | None = None
    min_units: float | int | None = None
    avg_units: float | int | None = None
    max_units: float | int | None = None
    validated_flag: str | None = None
    enabled_plant: str | None = None


@dataclass(frozen=True)
class Oh08SummaryRecord:
    material_id: str
    movement_count: int
    posting_date_min: str | None = None
    posting_date_max: str | None = None
    material_text: str | None = None
    quality: str | None = None
    calibre: str | None = None
    box_type: str | None = None
    presentation_type: str | None = None
    sernapesca_code: str | None = None
    standard: str | None = None


@dataclass(frozen=True)
class OrderStatusRecord:
    order_number: str
    order_text: str | None = None
    order_class: str | None = None
    external_order: str | None = None
    plant: str | None = None
    plant_text: str | None = None
    material_id: str | None = None
    material_text: str | None = None
    status: str | None = None
    status_text: str | None = None
    created_date: str | None = None
    posting_date: str | None = None
    currency: str | None = None
    base_uom: str | None = None
    budget: float | None = None
    actual: float | None = None
    committed: float | None = None
    assigned: float | None = None
    available: float | None = None
    quantity: float | None = None


@dataclass(frozen=True)
class PlanComplianceRecord:
    order_number: str | None
    material_id: str | None
    material_text: str | None = None
    plant: str | None = None
    plant_text: str | None = None
    quality: str | None = None
    calibre: str | None = None
    market: str | None = None
    posting_date_min: str | None = None
    posting_date_max: str | None = None
    plan_kg: float | None = None
    real_kg: float | None = None
    plan_cases: float | None = None
    real_cases: float | None = None
    row_count: int = 0


@dataclass(frozen=True)
class PtLotSummaryRecord:
    lot: str
    material_id: str | None = None
    material_text: str | None = None
    plant_sap: str | None = None
    elaboration_plant: str | None = None
    product: str | None = None
    quality: str | None = None
    calibre: str | None = None
    box_type: str | None = None
    cmv: str | None = None
    movement_type: str | None = None
    lot_type: str | None = None
    species: str | None = None
    re_lot: str | None = None
    farm_center: str | None = None
    cages: str | None = None
    posting_date_min: str | None = None
    posting_date_max: str | None = None
    total_label_weight: float | None = None
    total_cases: float | None = None
    row_count: int = 0


@dataclass(frozen=True)
class LotAccountingRecord:
    lot: str
    plant_sap: str | None = None
    product: str | None = None
    accounting_code: str | None = None
    lot_type: str | None = None
    min_date: str | None = None
    max_date: str | None = None
    lot_created_date: str | None = None
    posting_date: str | None = None
    label_date: str | None = None
    kilos: float | None = None
    cases: float | None = None


@dataclass(frozen=True)
class HarvestF5Record:
    record_id: int | None
    lot_traceable: str | None = None
    lot_type: str | None = None
    elaboration_plant: str | None = None
    species: str | None = None
    product: str | None = None
    farm_center: str | None = None
    cages: str | None = None
    f5_number: str | None = None
    harvest_date: str | None = None
    plant_intake_date: str | None = None
    origin_lots: str | None = None
    cert_ggn: str | None = None
    cert_asc: str | None = None
    cert_bap: str | None = None
    quality: str | None = None
    calibre: str | None = None
    pieces: float | None = None
    kilos: float | None = None
    yield_pct: float | None = None


@dataclass(frozen=True)
class Mb51MovementRecord:
    document_id: str | None = None
    item_position: str | None = None
    fiscal_year: str | None = None
    movement_type: str | None = None
    material_id: str | None = None
    material_description: str | None = None
    plant: str | None = None
    storage_location: str | None = None
    lot: str | None = None
    delivery_id: str | None = None
    purchase_order: str | None = None
    production_order: str | None = None
    reservation_id: str | None = None
    reservation_item: str | None = None
    posting_date: str | None = None
    document_date: str | None = None
    entry_time: str | None = None
    base_quantity: float | None = None
    base_uom: str | None = None
    entry_quantity: float | None = None
    entry_uom: str | None = None
    local_amount: float | None = None
    currency: str | None = None
    document_reference: str | None = None


@dataclass(frozen=True)
class Mb51SummaryRecord:
    material_id: str | None = None
    material_description: str | None = None
    plant: str | None = None
    storage_location: str | None = None
    movement_type: str | None = None
    base_uom: str | None = None
    movement_count: int = 0
    total_base_quantity: float | None = None
    total_local_amount: float | None = None
    posting_date_min: str | None = None
    posting_date_max: str | None = None


@dataclass(frozen=True)
class PtStockRecord:
    snapshot_date: str | None = None
    plant: str | None = None
    plant_text: str | None = None
    storage_location: str | None = None
    storage_location_text: str | None = None
    material_id: str | None = None
    material_text: str | None = None
    lot: str | None = None
    lot_status: str | None = None
    lot_status_text: str | None = None
    manufacture_date: str | None = None
    expiration_date: str | None = None
    remaining_shelf_life: str | None = None
    shelf_life_class: str | None = None
    quality: str | None = None
    calibre_quality: str | None = None
    cut: str | None = None
    market: str | None = None
    species: str | None = None
    base_uom: str | None = None
    total_stock: float | None = None
    free_stock: float | None = None
    inspection_stock: float | None = None
    transit_stock: float | None = None
    blocked_stock: float | None = None
    total_cases: float | None = None
    inspection_cases: float | None = None
    transit_cases: float | None = None
    blocked_cases: float | None = None


@dataclass(frozen=True)
class RimStockRecord:
    plant: str | None = None
    calmonth: str | None = None
    storage_location: str | None = None
    material_id: str | None = None
    description: str | None = None
    base_uom: str | None = None
    free_stock: float | None = None
    transit_stock: float | None = None


@dataclass(frozen=True)
class EmittedLabelRecord:
    label_number: str | None = None
    plant: str | None = None
    status: str | None = None
    material_id: str | None = None
    material_text: str | None = None
    manufacture_date: str | None = None
    expiration_date: str | None = None
    net_weight_kg: float | None = None
    traceable_lot: str | None = None
    sap_lot: str | None = None
    elaboration_plant: str | None = None
    farm_center: str | None = None
    cages: str | None = None
    cert_global_gap: str | None = None
    cert_asc: str | None = None
    cert_bap: str | None = None
    restrictions: tuple[str, ...] = ()
    transport_number: str | None = None
    work_order: str | None = None
    shipping_status: str | None = None
    outer_packaging_code: str | None = None
    units_per_pack: str | None = None
    sales_order: str | None = None
    po_reference: str | None = None
    eligible_markets: tuple[str, ...] = ()


@dataclass(frozen=True)
class DatasetFreshnessRecord:
    dataset: str
    source_object: str
    latest_marker: str | None = None
    marker_kind: str = "date"
    row_present: bool = False
    failure_code: str | None = None


@dataclass(frozen=True)
class ShoplogixDowntimeRecord:
    plant: str | None = None
    process_area: str | None = None
    machine: str | None = None
    downtime_category: str | None = None
    reason: str | None = None
    total_duration: float | None = None
    total_occurrences: int = 0
    date_min: str | None = None
    date_max: str | None = None


@dataclass(frozen=True)
class SapPmOrderRecord:
    record_id: int | None = None
    order_number: str | None = None
    order_type: str | None = None
    plant: str | None = None
    equipment_id: str | None = None
    equipment_text: str | None = None
    short_text: str | None = None
    phase: str | None = None
    system_status: str | None = None
    start_date: str | None = None
    finish_date: str | None = None
    work_center: str | None = None
    activity_type: str | None = None


@dataclass(frozen=True)
class SapPmNotificationRecord:
    record_id: int | None = None
    order_number: str | None = None
    plant: str | None = None
    equipment_id: str | None = None
    equipment_text: str | None = None
    work_center: str | None = None
    created_date: str | None = None
    malfunction_start: str | None = None
    malfunction_end: str | None = None
    downtime_raw: str | None = None
    breakdown: bool | None = None
    system_status: str | None = None
    damage_text: str | None = None
    cause_group_text: str | None = None


@runtime_checkable
class CatalogSource(Protocol):
    """Read-only catalog port implemented by DemoCatalog and SynapseCatalog."""

    is_demo: bool
    server_name: str
    database_name: str

    def live_available(self) -> bool: ...

    def schema_counts(self) -> tuple[SchemaObjectCount, ...]: ...

    def list_tables(
        self,
        *,
        schema: str | None = None,
        query: str | None = None,
        table_type: str = "ALL",
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[tuple[TableSummary, ...], int, bool]: ...

    def list_columns(
        self,
        *,
        schema: str,
        table: str,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[tuple[ColumnInfo, ...], int, bool] | None: ...

    def get_view_definition(
        self, *, schema: str, name: str
    ) -> ViewDefinition | None: ...

    def fetch_material_master(
        self, *, material_ids: tuple[str, ...]
    ) -> tuple[MaterialMasterRecord, ...]: ...

    def fetch_oh08_summary(
        self,
        *,
        material_ids: tuple[str, ...],
        window_start: str,
        window_end: str,
    ) -> tuple[Oh08SummaryRecord, ...]: ...

    def fetch_order_status(
        self,
        *,
        order_number: str | None = None,
        material_id: str | None = None,
        plant: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[OrderStatusRecord, ...], bool]: ...

    def fetch_plan_compliance(
        self,
        *,
        order_number: str | None = None,
        material_id: str | None = None,
        plant: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[PlanComplianceRecord, ...], bool]: ...

    def fetch_pt_lot_summary(
        self,
        *,
        lot: str | None = None,
        material_id: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[PtLotSummaryRecord, ...], bool]: ...

    def fetch_lot_accounting(
        self,
        *,
        lot: str,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[LotAccountingRecord, ...], bool]: ...

    def fetch_harvest_f5(
        self,
        *,
        lot: str,
        window_start: str | None = None,
        window_end: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[HarvestF5Record, ...], bool]: ...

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
    ) -> tuple[tuple[Mb51SummaryRecord, ...], bool]: ...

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
    ) -> tuple[tuple[Mb51MovementRecord, ...], bool]: ...

    def fetch_pt_stock(
        self,
        *,
        material_id: str | None = None,
        lot: str | None = None,
        plant: str | None = None,
        storage_location: str | None = None,
        snapshot_date: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[PtStockRecord, ...], bool]: ...

    def fetch_rim_stock(
        self,
        *,
        material_ids: tuple[str, ...] = (),
        plant: str | None = None,
        storage_location: str | None = None,
        calmonth: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[RimStockRecord, ...], bool]: ...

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
        window_start: str,
        window_end: str,
    ) -> tuple[tuple[EmittedLabelRecord, ...], bool]: ...

    def operational_logs_available(self) -> bool: ...

    def fetch_dataset_freshness(
        self, *, datasets: tuple[str, ...]
    ) -> tuple[DatasetFreshnessRecord, ...]: ...

    def fetch_pt_stock_anomalies(
        self,
        *,
        plant: str | None = None,
        material_id: str | None = None,
        snapshot_date: str | None = None,
        expiring_within_days: int = 30,
        max_rows: int = 50,
    ) -> tuple[tuple[PtStockRecord, ...], bool]: ...

    def fetch_label_anomalies(
        self,
        *,
        plant: str | None = None,
        material_id: str | None = None,
        lot: str | None = None,
        work_order: str | None = None,
        max_rows: int = 50,
        window_start: str,
        window_end: str,
    ) -> tuple[tuple[EmittedLabelRecord, ...], bool]: ...

    def fetch_shoplogix_downtime(
        self,
        *,
        window_start: str,
        window_end: str,
        plant: str | None = None,
        area: str | None = None,
        machine: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[ShoplogixDowntimeRecord, ...], bool]: ...

    def fetch_sap_pm_orders(
        self,
        *,
        window_start: str,
        window_end: str,
        plant: str | None = None,
        equipment: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[SapPmOrderRecord, ...], bool]: ...

    def fetch_sap_pm_notifications(
        self,
        *,
        window_start: str,
        window_end: str,
        plant: str | None = None,
        equipment: str | None = None,
        max_rows: int = 50,
    ) -> tuple[tuple[SapPmNotificationRecord, ...], bool]: ...

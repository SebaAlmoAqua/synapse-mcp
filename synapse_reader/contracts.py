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
SYNAPSE_SERVER_ENV = "SYNAPSE_SERVER"
SYNAPSE_DATABASE_ENV = "SYNAPSE_DATABASE"
SYNAPSE_ODBC_DRIVER_ENV = "SYNAPSE_ODBC_DRIVER"

ALLOWED_SCHEMAS = ("BW", "IND", "IND_GOLD")
ALLOWED_TABLE_TYPES = ("ALL", "BASE TABLE", "VIEW")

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
        self, *, lot: str, max_rows: int = 50
    ) -> tuple[tuple[LotAccountingRecord, ...], bool]: ...

    def fetch_harvest_f5(
        self, *, lot: str, max_rows: int = 50
    ) -> tuple[tuple[HarvestF5Record, ...], bool]: ...

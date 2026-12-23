"""Pure S1 validation and response views for SAP master, orders, and lot trace.

Zero database, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date, timedelta
from typing import Any

from .contracts import (
    HarvestF5Record,
    LotAccountingRecord,
    MaterialMasterRecord,
    Oh08SummaryRecord,
    OrderStatusRecord,
    PlanComplianceRecord,
    PtLotSummaryRecord,
    SynapseQueryError,
)

MAX_MATERIAL_IDS = 36
MAX_MATERIAL_WINDOW_DAYS = 366
MAX_PT_LOT_WINDOW_DAYS = 180
MAX_LOT_WINDOW_DAYS = MAX_PT_LOT_WINDOW_DAYS
DEFAULT_MATERIAL_WINDOW_DAYS = 30
MAX_ORDER_WINDOW_DAYS = 90
PRODUCT_360_MAX_DAYS = MAX_ORDER_WINDOW_DAYS
MAX_ROWS_LIMIT = 100
RECENT_PT_ROWS = 10

MATERIAL_MASTER_WARNING = (
    "Read-only bounded SAP material lookup; findings are evidence checks only "
    "and never modify master data."
)
ORDER_STATUS_WARNING = (
    "Read-only bounded order and plan compliance lookup; totals are evidence "
    "summaries only."
)
LOT_TRACE_WARNING = (
    "Read-only bounded lot trace lookup; summaries are informational and do "
    "not certify compliance."
)
PRODUCT_360_WARNING = (
    "Read-only bounded single-material dossier combining available sources; "
    "missing_sources marks evidence that was not found."
)
NO_MATCHING_EVIDENCE_WARNING = (
    "No matching evidence found within the requested bounded scope."
)

_DIGITS_RE = re.compile(r"[0-9]{1,18}")
_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_ORDER_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_PLANT_RE = re.compile(r"[A-Za-z0-9]{1,16}")
_LOT_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")


def normalize_sap_material_id(value: object) -> str:
    """Validate a SAP material ID string and return its canonical unpadded form."""
    if not isinstance(value, str):
        raise SynapseQueryError(
            "invalid_material_id",
            "material_id must be a string of 1 to 18 ASCII digits",
        )
    stripped = value.strip()
    if not _DIGITS_RE.fullmatch(stripped):
        raise SynapseQueryError(
            "invalid_material_id",
            "material_id must be a string of 1 to 18 ASCII digits",
        )
    canonical = stripped.lstrip("0")
    if not canonical:
        raise SynapseQueryError(
            "invalid_material_id", "material_id must not be all zeros"
        )
    return canonical


def pad_sap_material_id(canonical_id: str) -> str:
    """Zero-pad a material ID to 18 characters for SAP BW/OH08 matching."""
    return normalize_sap_material_id(canonical_id).zfill(18)


def validate_material_ids(
    values: object, *, max_items: int = MAX_MATERIAL_IDS
) -> tuple[str, ...]:
    """Validate one ID string or a bounded sequence of ID strings, deduplicating."""
    if isinstance(values, str):
        return (normalize_sap_material_id(values),)
    if (
        isinstance(values, (bytes, bytearray))
        or not isinstance(values, Sequence)
        or isinstance(values, (dict, set, frozenset))
    ):
        raise SynapseQueryError(
            "invalid_material_id",
            "material_ids must be a string or a list of material ID strings",
        )
    items = list(values)
    if not items:
        raise SynapseQueryError(
            "invalid_material_id", "material_ids must not be empty"
        )
    if len(items) > max_items:
        raise SynapseQueryError(
            "invalid_material_id",
            f"material_ids must contain at most {max_items} items",
        )
    seen: set[str] = set()
    canonical_ids: list[str] = []
    for item in items:
        canonical = normalize_sap_material_id(item)
        if canonical not in seen:
            seen.add(canonical)
            canonical_ids.append(canonical)
    return tuple(canonical_ids)


def validate_iso_date(value: object, field: str) -> date:
    """Validate a strict ASCII ISO calendar date string."""
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        raise SynapseQueryError(
            "invalid_date", f"{field} must be an ISO date (YYYY-MM-DD)"
        )
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise SynapseQueryError(
            "invalid_date", f"{field} is not a valid calendar date"
        ) from None


def validate_date_window(
    window_start: object,
    window_end: object,
    *,
    max_days: int,
    default_days: int | None = None,
    reference_date: date | None = None,
) -> tuple[str, str] | tuple[None, None]:
    """Validate a half-open date window, optionally deriving a default window."""
    if window_start is None and window_end is None:
        if default_days is None:
            return (None, None)
        if type(default_days) is not int or default_days < 0:
            raise SynapseQueryError(
                "invalid_window", "default_days must be a non-negative integer"
            )
        reference = reference_date or date.today()
        start = reference - timedelta(days=default_days)
        end = reference + timedelta(days=1)
        if (end - start).days > max_days:
            raise SynapseQueryError(
                "invalid_window",
                f"date window must be at most {max_days} days",
            )
        return start.isoformat(), end.isoformat()
    if window_start is None or window_end is None:
        raise SynapseQueryError(
            "invalid_window",
            "Both window_start and window_end are required when filtering by date",
        )
    start_date = validate_iso_date(window_start, "window_start")
    end_date = validate_iso_date(window_end, "window_end")
    if start_date >= end_date:
        raise SynapseQueryError(
            "invalid_window", "window_start must be before window_end"
        )
    if (end_date - start_date).days > max_days:
        raise SynapseQueryError(
            "invalid_window", f"date window must be at most {max_days} days"
        )
    return start_date.isoformat(), end_date.isoformat()


def _required_date_window(
    window_start: object,
    window_end: object,
    *,
    max_days: int,
    detail: str,
) -> tuple[str, str]:
    start, end = validate_date_window(
        window_start, window_end, max_days=max_days, default_days=None
    )
    if start is None:
        raise SynapseQueryError("invalid_window", detail)
    return start, end


def validate_oh08_window(
    window_start: object, window_end: object
) -> tuple[str, str]:
    """Validate the required bounded OH08 date window."""
    start, end = validate_date_window(
        window_start,
        window_end,
        max_days=MAX_MATERIAL_WINDOW_DAYS,
        default_days=None,
    )
    if start is None:
        raise SynapseQueryError("invalid_window", "OH08 requires a date window")
    return start, end


def validate_pt_lot_summary_request(
    lot: object = None,
    material_id: object = None,
    window_start: object = None,
    window_end: object = None,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate PT lot summary filters and enforce the serverless cost guard."""
    lot_code = validate_lot_code(lot) if lot is not None else None
    if lot_code is None and (material_id is None or window_start is None):
        raise SynapseQueryError(
            "missing_filter", "Lot or material with date window required"
        )
    material_code = (
        None if material_id is None else normalize_sap_material_id(material_id)
    )
    start, end = _required_date_window(
        window_start,
        window_end,
        max_days=MAX_PT_LOT_WINDOW_DAYS,
        detail="Both window_start and window_end are required for PT lot summary",
    )
    rows = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
    return {
        "lot": lot_code,
        "material_id": material_code,
        "window_start": start,
        "window_end": end,
        "max_rows": rows,
    }


def validate_lot_trace_request(
    lot: object,
    window_start: object = None,
    window_end: object = None,
    include_harvest_f5: object = True,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate one lot-trace request with a mandatory bounded date window."""
    lot_code = validate_lot_code(lot)
    harvest_flag = validate_strict_bool(include_harvest_f5, "include_harvest_f5")
    rows = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
    start, end = _required_date_window(
        window_start,
        window_end,
        max_days=MAX_LOT_WINDOW_DAYS,
        detail="Both window_start and window_end are required for lot trace",
    )
    return {
        "lot": lot_code,
        "window_start": start,
        "window_end": end,
        "include_harvest_f5": harvest_flag,
        "max_rows": rows,
    }


def validate_order_number(value: object) -> str | None:
    """Validate an optional SAP order number."""
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or "--" in value
        or not _ORDER_RE.fullmatch(value)
    ):
        raise SynapseQueryError(
            "invalid_order_number",
            "order_number must be 1 to 32 ASCII letters, digits, underscores or hyphens",
        )
    return value


def validate_plant_code(value: object) -> str | None:
    """Validate an optional plant code and canonicalize it to uppercase."""
    if value is None:
        return None
    if not isinstance(value, str) or not _PLANT_RE.fullmatch(value):
        raise SynapseQueryError(
            "invalid_plant", "plant must be 1 to 16 ASCII letters or digits"
        )
    return value.upper()


def validate_lot_code(value: object) -> str:
    """Validate a required lot code."""
    if (
        not isinstance(value, str)
        or "--" in value
        or ".." in value
        or not _LOT_RE.fullmatch(value)
    ):
        raise SynapseQueryError(
            "invalid_lot",
            "lot must be 1 to 40 ASCII letters, digits, dots, underscores or hyphens",
        )
    return value


def validate_max_rows(value: object, *, limit: int = MAX_ROWS_LIMIT) -> int:
    """Validate a strict integer row cap within the allowed bounds."""
    if type(value) is not int or not 1 <= value <= limit:
        raise SynapseQueryError(
            "invalid_limit", f"max_rows must be an integer between 1 and {limit}"
        )
    return value


def validate_strict_bool(value: object, field: str) -> bool:
    """Validate a strict boolean flag."""
    if not isinstance(value, bool):
        raise SynapseQueryError(f"invalid_{field}", f"{field} must be a boolean")
    return value


def validate_order_status_request(
    order_number: object = None,
    material_id: object = None,
    plant: object = None,
    window_start: object = None,
    window_end: object = None,
    include_plan_compliance: object = True,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate order-status filters and enforce the serverless cost guard."""
    order_code = validate_order_number(order_number)
    material_code = (
        None if material_id is None else normalize_sap_material_id(material_id)
    )
    plant_code = validate_plant_code(plant)
    plan_flag = validate_strict_bool(include_plan_compliance, "include_plan_compliance")
    rows = validate_max_rows(max_rows, limit=MAX_ROWS_LIMIT)
    start, end = validate_date_window(
        window_start,
        window_end,
        max_days=MAX_ORDER_WINDOW_DAYS,
        default_days=None,
    )
    if order_code is None and material_code is None and not (start and end):
        raise SynapseQueryError(
            "unbounded_query",
            "Provide order_number, material_id, or an explicit bounded date window",
        )
    return {
        "order_number": order_code,
        "material_id": material_code,
        "plant": plant_code,
        "window_start": start,
        "window_end": end,
        "include_plan_compliance": plan_flag,
        "max_rows": rows,
    }


def _normalize_material_or_none(value: object) -> str | None:
    if value is None:
        return None
    try:
        return normalize_sap_material_id(value)
    except SynapseQueryError:
        return None


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _code_values(
    records: Sequence[Any], attribute: str, *, casefold: bool = False
) -> set[str]:
    values: set[str] = set()
    for record in records:
        raw = getattr(record, attribute, None)
        if isinstance(raw, str):
            stripped = raw.strip()
            if stripped:
                values.add(stripped.casefold() if casefold else stripped.upper())
    return values


def _all_missing_innova(records: Sequence[MaterialMasterRecord]) -> bool:
    return bool(records) and all(
        _is_blank(record.innova_code) and _is_blank(record.innova_v1)
        for record in records
    )


def _merge_oh08(records: Sequence[Oh08SummaryRecord]) -> list[Oh08SummaryRecord]:
    groups: dict[str, list[Oh08SummaryRecord]] = {}
    for row in records:
        key = _normalize_material_or_none(row.material_id)
        if key:
            groups.setdefault(key, []).append(row)
    merged = []
    for key, rows in groups.items():
        metadata = {}
        for row in rows:
            for field, value in asdict(row).items():
                if field not in {"material_id", "movement_count", "posting_date_min", "posting_date_max"} and not _is_blank(value):
                    metadata.setdefault(field, value)
        merged.append(Oh08SummaryRecord(
            material_id=key,
            movement_count=sum(row.movement_count for row in rows),
            posting_date_min=min((r.posting_date_min for r in rows if r.posting_date_min), default=None),
            posting_date_max=max((r.posting_date_max for r in rows if r.posting_date_max), default=None),
            **metadata,
        ))
    return merged


def format_material_master_response(
    *,
    requested_ids: Sequence[str],
    master_records: Sequence[MaterialMasterRecord],
    oh08_records: Sequence[Oh08SummaryRecord],
    include_oh08: bool,
    window_start: str | None,
    window_end: str | None,
    demo: bool,
) -> dict[str, Any]:
    """Shape a bounded material master vs OH08 evidence response."""
    requested = tuple(
        dict.fromkeys(
            normalize_sap_material_id(value) for value in requested_ids
        )
    )
    master_by_id: dict[str, list[MaterialMasterRecord]] = {}
    for record in master_records:
        if record.material_id is None:
            continue
        key = _normalize_material_or_none(record.requested_material)
        if key is None:
            key = _normalize_material_or_none(record.material_id)
        if key is not None:
            master_by_id.setdefault(key, []).append(record)
    oh08_by_id: dict[str, list[Oh08SummaryRecord]] = {}
    for record in _merge_oh08(oh08_records):
        key = _normalize_material_or_none(record.material_id)
        if key is not None:
            oh08_by_id.setdefault(key, []).append(record)

    materials: list[dict[str, Any]] = []
    matched_master = 0
    matched_oh08 = 0
    with_findings = 0
    has_evidence = False
    for material_id in requested:
        master_rows = master_by_id.get(material_id, [])
        oh08_rows = oh08_by_id.get(material_id, [])
        if master_rows or oh08_rows:
            has_evidence = True
        master_hit = any(row.material_id is not None for row in master_rows)
        oh08_hit = bool(oh08_rows)
        if master_hit:
            matched_master += 1
        if oh08_hit:
            matched_oh08 += 1
        findings: list[str] = []
        if not master_hit:
            findings.append("missing_in_master")
        if include_oh08 and not oh08_rows:
            findings.append("missing_in_oh08")
        if _all_missing_innova(master_rows):
            findings.append("missing_innova_mapping")
        master_codes = _code_values(master_rows, "sernapesca_code")
        oh08_codes = _code_values(oh08_rows, "sernapesca_code")
        if master_codes and oh08_codes and master_codes != oh08_codes:
            findings.append("sernapesca_mismatch")
        master_standards = _code_values(master_rows, "standard", casefold=True)
        oh08_standards = _code_values(oh08_rows, "standard", casefold=True)
        if (
            master_standards
            and oh08_standards
            and master_standards != oh08_standards
        ):
            findings.append("standard_mismatch")
        if findings:
            with_findings += 1
        materials.append(
            {
                "material_id": material_id,
                "master_records": [asdict(row) for row in master_rows],
                "oh08_records": [asdict(row) for row in oh08_rows],
                "findings": findings,
            }
        )
    status = "ok" if has_evidence else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "include_oh08": bool(include_oh08),
        "window_start": window_start,
        "window_end": window_end,
        "materials": materials,
        "totals": {
            "requested": len(requested),
            "matched_master": matched_master,
            "matched_oh08": matched_oh08,
            "with_findings": with_findings,
        },
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else MATERIAL_MASTER_WARNING
        ),
    }


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _sum_numeric(records: Sequence[Any], attribute: str) -> float | None:
    values = [n for row in records if (n := _finite_float(getattr(row, attribute))) is not None]
    try:
        return math.fsum(values) if values else None
    except OverflowError:
        return None


def _compliance_pct(plan_kg: float | None, real_kg: float | None) -> float | None:
    if plan_kg is None or real_kg is None or plan_kg <= 0:
        return None
    return _finite_float(round(real_kg / plan_kg * 100, 2))


def format_order_status_response(
    *,
    order_records: Sequence[OrderStatusRecord],
    plan_records: Sequence[PlanComplianceRecord],
    filters: dict[str, Any],
    include_plan_compliance: bool,
    plan_truncated: bool = False,
    truncated: bool,
    demo: bool,
) -> dict[str, Any]:
    """Shape a bounded order status and plan compliance response."""
    groups: dict[str, list[OrderStatusRecord]] = {}
    for record in order_records:
        raw_status = record.status
        status_key = (
            raw_status.strip()
            if isinstance(raw_status, str) and raw_status.strip()
            else "unknown"
        )
        groups.setdefault(status_key, []).append(record)
    summary_by_status = {
        key: {"count": len(rows), "budget": _sum_numeric(rows, "budget"),
              "actual": _sum_numeric(rows, "actual")}
        for key, rows in sorted(groups.items())
    }

    total_budget = _sum_numeric(order_records, "budget")
    total_actual = _sum_numeric(order_records, "actual")
    total_plan_kg = _sum_numeric(plan_records, "plan_kg")
    total_real_kg = _sum_numeric(plan_records, "real_kg")
    status = "ok" if (order_records or plan_records) else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "filters": dict(filters),
        "include_plan_compliance": bool(include_plan_compliance),
        "truncated": truncated or plan_truncated,
        "plan_truncated": plan_truncated,
        "summary_by_status": summary_by_status,
        "total_budget": total_budget,
        "total_actual": total_actual,
        "total_plan_kg": total_plan_kg,
        "total_real_kg": total_real_kg,
        "compliance_pct": None if plan_truncated else _compliance_pct(total_plan_kg, total_real_kg),
        "orders": [asdict(record) for record in order_records],
        "plan_compliance": [asdict(record) for record in plan_records],
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else ORDER_STATUS_WARNING
        ),
    }


def _unique_text_values(records: Sequence[Any], attribute: str) -> list[str]:
    values: set[str] = set()
    for record in records:
        raw = getattr(record, attribute, None)
        if isinstance(raw, str):
            stripped = raw.strip()
            if stripped:
                values.add(stripped)
    return sorted(values)


def _unique_cages(records: Sequence[Any]) -> list[str]:
    values: set[str] = set()
    for record in records:
        raw = getattr(record, "cages", None)
        if isinstance(raw, str):
            for part in raw.split(","):
                stripped = part.strip()
                if stripped:
                    values.add(stripped)
    return sorted(values)


def format_lot_trace_response(
    *,
    lot: str,
    window_start: str | None = None,
    window_end: str | None = None,
    pt_records: Sequence[PtLotSummaryRecord],
    accounting_records: Sequence[LotAccountingRecord],
    harvest_records: Sequence[HarvestF5Record],
    include_harvest_f5: bool,
    truncated: bool = False,
    pt_truncated: bool = False,
    accounting_truncated: bool = False,
    harvest_truncated: bool = False,
    demo: bool,
) -> dict[str, Any]:
    """Shape a bounded lot trace response across PT, accounting, and F5 harvest."""
    pt_total_kilos = _sum_numeric(pt_records, "total_label_weight")
    pt_total_cases = _sum_numeric(pt_records, "total_cases")
    accounting_total_kilos = _sum_numeric(accounting_records, "kilos")
    accounting_total_cases = _sum_numeric(accounting_records, "cases")
    combined_for_origin = [*pt_records, *harvest_records]
    farm_centers = _unique_text_values(combined_for_origin, "farm_center")
    cages = _unique_cages(combined_for_origin)
    certifications = {
        "ggn": _unique_text_values(harvest_records, "cert_ggn"),
        "asc": _unique_text_values(harvest_records, "cert_asc"),
        "bap": _unique_text_values(harvest_records, "cert_bap"),
    }
    findings: list[str] = []
    if not pt_records:
        findings.append("missing_pt_evidence")
    if not accounting_records:
        findings.append("missing_accounting_evidence")
    if include_harvest_f5 and not harvest_records:
        findings.append("missing_harvest_f5_evidence")
    incomplete = truncated or pt_truncated or accounting_truncated
    if incomplete:
        findings.append("incomplete_evidence_variance_suppressed")
    elif (
        pt_total_kilos is not None
        and accounting_total_kilos is not None
        and abs(pt_total_kilos - accounting_total_kilos) > 1.0
    ):
        findings.append("kilos_variance_pt_vs_accounting")
    status = (
        "ok"
        if (pt_records or accounting_records or harvest_records)
        else "no_matching_evidence"
    )
    return {
        "status": status,
        "demo": bool(demo),
        "lot": lot,
        "window_start": window_start,
        "window_end": window_end,
        "include_harvest_f5": bool(include_harvest_f5),
        "truncated": incomplete or harvest_truncated,
        "pt_total_kilos": pt_total_kilos,
        "pt_total_cases": pt_total_cases,
        "accounting_total_kilos": accounting_total_kilos,
        "accounting_total_cases": accounting_total_cases,
        "certifications": certifications,
        "farm_centers": farm_centers,
        "cages": cages,
        "pt_records": [asdict(record) for record in pt_records],
        "accounting_records": [asdict(record) for record in accounting_records],
        "harvest_f5_records": [asdict(record) for record in harvest_records],
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else LOT_TRACE_WARNING
        ),
    }


def format_product_360_response(
    *,
    material_id: str,
    window_start: str | None,
    window_end: str | None,
    master_records: Sequence[MaterialMasterRecord],
    oh08_records: Sequence[Oh08SummaryRecord],
    pt_records: Sequence[PtLotSummaryRecord],
    plan_records: Sequence[PlanComplianceRecord],
    demo: bool,
    pt_truncated: bool = False,
    plan_truncated: bool = False,
) -> dict[str, Any]:
    """Shape a bounded single-material cross-source dossier."""
    canonical_id = normalize_sap_material_id(material_id)
    master_records = [r for r in master_records if r.material_id is not None]
    oh08_records = _merge_oh08(oh08_records)
    pt_total_kilos = _sum_numeric(pt_records, "total_label_weight")
    pt_total_cases = _sum_numeric(pt_records, "total_cases")
    distinct_lots = sorted(
        {
            record.lot.strip()
            for record in pt_records
            if isinstance(record.lot, str) and record.lot.strip()
        }
    )
    recent_pt = sorted(
        pt_records,
        key=lambda record: (
            record.posting_date_max or "",
            record.posting_date_min or "",
            record.lot or "",
        ),
        reverse=True,
    )[:RECENT_PT_ROWS]
    total_plan_kg = _sum_numeric(plan_records, "plan_kg")
    total_real_kg = _sum_numeric(plan_records, "real_kg")

    missing_sources: list[str] = []
    findings: list[str] = []
    if pt_truncated:
        findings.append("pt_production_truncated")
    if plan_truncated:
        findings.append("plan_compliance_truncated")
    if not master_records:
        missing_sources.append("master")
        findings.append("missing_master")
    if not oh08_records:
        missing_sources.append("oh08")
        findings.append("missing_oh08")
    if not pt_records:
        missing_sources.append("pt_production")
        findings.append("missing_pt_production")
    if not plan_records:
        missing_sources.append("plan_compliance")
        findings.append("missing_plan_compliance")

    if _all_missing_innova(master_records):
        findings.append("missing_innova_mapping")
    master_codes = _code_values(master_records, "sernapesca_code")
    oh08_codes = _code_values(oh08_records, "sernapesca_code")
    if master_codes and oh08_codes and master_codes != oh08_codes:
        findings.append("sernapesca_mismatch")
    master_standards = _code_values(master_records, "standard", casefold=True)
    oh08_standards = _code_values(oh08_records, "standard", casefold=True)
    if master_standards and oh08_standards and master_standards != oh08_standards:
        findings.append("standard_mismatch")

    has_evidence = bool(master_records or oh08_records or pt_records or plan_records)
    status = "ok" if has_evidence else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "material_id": canonical_id,
        "window_start": window_start,
        "window_end": window_end,
        "master": {
            "present": bool(master_records),
            "records": [asdict(record) for record in master_records],
        },
        "oh08": {
            "present": bool(oh08_records),
            "records": [asdict(record) for record in oh08_records],
        },
        "pt_production": {
            "present": bool(pt_records),
            "truncated": pt_truncated,
            "record_count": len(pt_records),
            "total_kilos": pt_total_kilos,
            "total_cases": pt_total_cases,
            "distinct_lots": distinct_lots,
            "recent_rows": [asdict(record) for record in recent_pt],
        },
        "plan_compliance": {
            "present": bool(plan_records),
            "truncated": plan_truncated,
            "record_count": len(plan_records),
            "total_plan_kg": total_plan_kg,
            "total_real_kg": total_real_kg,
            "compliance_pct": None if plan_truncated else _compliance_pct(total_plan_kg, total_real_kg),
            "records": [asdict(record) for record in plan_records],
        },
        "missing_sources": missing_sources,
        "truncated": pt_truncated or plan_truncated,
        "partial": bool(missing_sources) or pt_truncated or plan_truncated,
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else PRODUCT_360_WARNING
        ),
    }

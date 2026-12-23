"""Pure S3 diagnostics validators, analyzers, and response formatters.

Zero database, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date
from typing import Any

from .contracts import (
    DOWNTIME_PM_MAX_DAYS,
    DOWNTIME_PM_SOURCES,
    FRESHNESS_DATASETS,
    DatasetFreshnessRecord,
    EmittedLabelRecord,
    PtStockRecord,
    SapPmNotificationRecord,
    SapPmOrderRecord,
    ShoplogixDowntimeRecord,
    SynapseQueryError,
)
from .inventory_labels import (
    _PT_TOTAL_FIELDS,
    _has_restrictions,
    _nonblank_text,
    _sum_attr,
    _uom_key,
    validate_label_window,
)
from .master_trace import (
    NO_MATCHING_EVIDENCE_WARNING,
    _finite_float,
    normalize_sap_material_id,
    validate_date_window,
    validate_iso_date,
    validate_lot_code,
    validate_max_rows,
    validate_order_number,
    validate_plant_code,
)

FRESHNESS_WARNING = (
    "Read-only bounded dataset freshness check; marker ages are evidence "
    "hints only and never certify data completeness."
)
STOCK_ANOMALIES_WARNING = (
    "Read-only bounded PT stock anomaly scan; anomaly codes are evidence "
    "hints only and mixed base UOM is suppressed."
)
LABEL_ANOMALIES_WARNING = (
    "Read-only bounded emitted-label anomaly scan; anomaly codes are "
    "evidence hints only and do not certify compliance."
)
DOWNTIME_PM_WARNING = (
    "Read-only bounded Shoplogix and SAP PM diagnostic summary; totals "
    "exclude user-identity fields and are evidence summaries only."
)

MAX_FRESHNESS_DAYS = 365
_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_ISO_DATETIME_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})?)?"
)
_CALMONTH_RE = re.compile(r"[0-9]{6}")
_EQUIPMENT_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")
_FORBIDDEN_TEXT_TOKENS = ("--", ";", "'", '"', "/*", "*/")

AFFIRMATIVE_LABEL_STATUSES = frozenset(
    {
        "ok",
        "emitida",
        "impresa",
        "vigente",
        "activo",
        "activa",
        "released",
        "completed",
        "valid",
        "normal",
    }
)
SHIPPING_PENDING_TOKENS = ("pend", "err", "rechaz", "bloq", "hold", "fail")

_STOCK_FIELDS = (
    "total_stock",
    "free_stock",
    "inspection_stock",
    "transit_stock",
    "blocked_stock",
)
_TOP_DOWNTIME_ITEMS = 5

_PII_KEYS = frozenset(
    {
        "ernam",
        "aenam",
        "addrnumber",
        "mcname1",
        "mcstreet",
        "namelist",
        "user4",
        "id_usuario",
        "nombre_usuario",
        "usuario",
    }
)


def _is_ascii_text(value: object) -> bool:
    return isinstance(value, str) and value.isascii()


def validate_freshness_datasets(datasets: object) -> tuple[str, ...]:
    """Validate freshness dataset names and return canonical unique order."""
    if datasets is None:
        return FRESHNESS_DATASETS
    if isinstance(datasets, str):
        items: list[object] = [datasets]
    elif isinstance(datasets, (bytes, bytearray)) or not isinstance(
        datasets, (list, tuple)
    ):
        raise SynapseQueryError(
            "invalid_datasets",
            "datasets must be a dataset name or a list of dataset names",
        )
    else:
        items = list(datasets)
    if not items:
        raise SynapseQueryError(
            "invalid_datasets", "datasets must contain at least one dataset"
        )
    seen: set[str] = set()
    canonical: list[str] = []
    for item in items:
        if not _is_ascii_text(item) or not item:
            raise SynapseQueryError(
                "invalid_datasets",
                f"datasets must use ASCII names from: {', '.join(FRESHNESS_DATASETS)}",
            )
        lowered = item.lower()
        if lowered not in FRESHNESS_DATASETS:
            raise SynapseQueryError(
                "invalid_datasets",
                f"datasets must use names from: {', '.join(FRESHNESS_DATASETS)}",
            )
        if lowered not in seen:
            seen.add(lowered)
            canonical.append(lowered)
    return tuple(canonical)


def validate_expiring_days(value: object) -> int:
    """Validate a strict integer expiring-soon window from 0 to 365 days."""
    if type(value) is not int or not 0 <= value <= MAX_FRESHNESS_DAYS:
        raise SynapseQueryError(
            "invalid_expiring_days",
            f"expiring_within_days must be an integer between 0 and {MAX_FRESHNESS_DAYS}",
        )
    return value


def validate_downtime_pm_source(value: object) -> str:
    """Validate a downtime/PM source selector and return its canonical name."""
    if not _is_ascii_text(value) or not value:
        raise SynapseQueryError(
            "invalid_source",
            f"source must be one of: {', '.join(DOWNTIME_PM_SOURCES)}",
        )
    canonical = value.lower()
    if canonical not in DOWNTIME_PM_SOURCES:
        raise SynapseQueryError(
            "invalid_source",
            f"source must be one of: {', '.join(DOWNTIME_PM_SOURCES)}",
        )
    return canonical


def validate_filter_text(
    value: object, field: str, *, max_len: int = 80
) -> str | None:
    """Validate optional free-text filter without SQL-injection characters."""
    if value is None:
        return None
    if not _is_ascii_text(value):
        raise SynapseQueryError(
            f"invalid_{field}",
            f"{field} must be ASCII text",
        )
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise SynapseQueryError(
            f"invalid_{field}", f"{field} must not contain control characters"
        )
    stripped = value.strip()
    if not stripped or len(stripped) > max_len:
        raise SynapseQueryError(
            f"invalid_{field}",
            f"{field} must be 1 to {max_len} characters",
        )
    for token in _FORBIDDEN_TEXT_TOKENS:
        if token in stripped:
            raise SynapseQueryError(
                f"invalid_{field}", f"{field} contains forbidden characters"
            )
    return stripped


def validate_equipment_id(value: object) -> str | None:
    """Validate an optional SAP equipment identifier."""
    if value is None:
        return None
    if (
        not _is_ascii_text(value)
        or "--" in value
        or ".." in value
        or not _EQUIPMENT_RE.fullmatch(value)
    ):
        raise SynapseQueryError(
            "invalid_equipment",
            "equipment must be 1 to 40 ASCII letters, digits, dots, underscores or hyphens",
        )
    return value


def validate_stock_anomalies_request(
    plant: object = None,
    material_id: object = None,
    snapshot_date: object = None,
    expiring_within_days: object = 30,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate PT stock anomaly filters and enforce the serverless cost guard."""
    plant_code = validate_plant_code(plant)
    material_code = (
        None if material_id is None else normalize_sap_material_id(material_id)
    )
    snapshot = (
        None
        if snapshot_date is None
        else validate_iso_date(snapshot_date, "snapshot_date").isoformat()
    )
    days = validate_expiring_days(expiring_within_days)
    rows = validate_max_rows(max_rows)
    if plant_code is None and material_code is None:
        raise SynapseQueryError(
            "unbounded_query",
            "Provide plant or material_id for PT stock anomaly queries",
        )
    return {
        "plant": plant_code,
        "material_id": material_code,
        "snapshot_date": snapshot,
        "expiring_within_days": days,
        "max_rows": rows,
    }


def validate_label_anomalies_request(
    plant: object = None,
    material_id: object = None,
    lot: object = None,
    work_order: object = None,
    max_rows: object = 50,
    window_start: object = None,
    window_end: object = None,
) -> dict[str, Any]:
    """Validate emitted-label anomaly filters and enforce the cost guard."""
    plant_code = validate_plant_code(plant)
    material_code = (
        None if material_id is None else normalize_sap_material_id(material_id)
    )
    lot_code = None if lot is None else validate_lot_code(lot)
    work_code = validate_order_number(work_order)
    rows = validate_max_rows(max_rows)
    if all(
        value is None for value in (plant_code, material_code, lot_code, work_code)
    ):
        raise SynapseQueryError(
            "unbounded_query",
            "Provide at least one label anomaly filter: plant, material_id, lot, or work_order",
        )
    start, end = validate_label_window(window_start, window_end)
    return {
        "plant": plant_code,
        "material_id": material_code,
        "lot": lot_code,
        "work_order": work_code,
        "max_rows": rows,
        "window_start": start,
        "window_end": end,
    }


def validate_downtime_pm_request(
    window_start: object = None,
    window_end: object = None,
    source: object = "all",
    plant: object = None,
    area: object = None,
    machine: object = None,
    equipment: object = None,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate downtime/PM filters and enforce the explicit window cap."""
    canonical_source = validate_downtime_pm_source(source)
    start, end = validate_date_window(
        window_start,
        window_end,
        max_days=DOWNTIME_PM_MAX_DAYS,
        default_days=None,
    )
    if start is None or end is None:
        raise SynapseQueryError(
            "invalid_window",
            "window_start and window_end are required for downtime/PM queries",
        )
    plant_code = validate_plant_code(plant)
    area_text = validate_filter_text(area, "area")
    machine_text = validate_filter_text(machine, "machine")
    equipment_code = validate_equipment_id(equipment)
    rows = validate_max_rows(max_rows)
    return {
        "window_start": start,
        "window_end": end,
        "source": canonical_source,
        "plant": plant_code,
        "area": area_text,
        "machine": machine_text,
        "equipment": equipment_code,
        "max_rows": rows,
    }


def _parse_date_marker(value: object) -> date | None:
    if not _is_ascii_text(value) or not _ISO_DATETIME_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_calmonth_marker(value: object) -> tuple[int, int] | None:
    if not _is_ascii_text(value) or not _CALMONTH_RE.fullmatch(value):
        return None
    year = int(value[:4])
    month = int(value[4:])
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        return None
    return year, month


def _freshness_entry(
    record: DatasetFreshnessRecord, reference_date: date
) -> dict[str, Any]:
    marker = record.latest_marker
    kind = (record.marker_kind or "date").strip().lower()
    failure_code = getattr(record, "failure_code", None)
    state = "unavailable" if failure_code else "empty_or_unavailable"
    age_days: int | None = None
    if failure_code:
        pass
    elif record.row_present and isinstance(marker, str) and marker:
        if kind == "calmonth":
            parsed = _parse_calmonth_marker(marker)
            if parsed is not None:
                year, month = parsed
                delta = (reference_date.year * 12 + reference_date.month) - (
                    year * 12 + month
                )
                if delta < 0:
                    state = "future_marker"
                    age_days = 0
                else:
                    state = (
                        "fresh"
                        if delta <= 1
                        else "stale_warning"
                        if delta == 2
                        else "stale_critical"
                    )
                    age_days = (reference_date - date(year, month, 1)).days
        else:
            marker_date = _parse_date_marker(marker)
            if marker_date is not None:
                delta_days = (reference_date - marker_date).days
                if delta_days < 0:
                    state = "future_marker"
                    age_days = 0
                else:
                    state = (
                        "fresh"
                        if delta_days <= 2
                        else "stale_warning"
                        if delta_days <= 7
                        else "stale_critical"
                    )
                    age_days = delta_days
    entry = {
        "dataset": record.dataset,
        "source_object": record.source_object,
        "latest_marker": marker,
        "marker_kind": record.marker_kind,
        "row_present": bool(record.row_present),
        "state": state,
        "age_days": age_days,
    }
    if failure_code:
        entry["failure_code"] = failure_code
    return entry


def format_freshness_response(
    *,
    records: Sequence[DatasetFreshnessRecord],
    reference_date: date,
    demo: bool,
) -> dict[str, Any]:
    """Shape a dataset freshness response with deterministic staleness states."""
    entries = [_freshness_entry(record, reference_date) for record in records]
    counts: dict[str, int] = {}
    has_present = False
    for entry in entries:
        counts[entry["state"]] = counts.get(entry["state"], 0) + 1
        if entry["state"] not in ("empty_or_unavailable", "unavailable"):
            has_present = True
    summary_by_state = {
        state: {"count": counts[state]} for state in sorted(counts)
    }
    status = "ok" if has_present else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "reference_date": reference_date.isoformat(),
        "datasets": entries,
        "summary_by_state": summary_by_state,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else FRESHNESS_WARNING
        ),
    }


def _parse_iso_date_like(value: object) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    if not _ISO_DATE_RE.fullmatch(value[:10]):
        return None
    if len(value) > 10 and value[10] not in ("T", " "):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def classify_stock_anomaly_codes(
    record: PtStockRecord, *, expiring_within_days: int
) -> list[str]:
    """Return deterministic anomaly codes for one PT stock row."""
    codes: list[str] = []
    if any(
        (number := _finite_float(getattr(record, field, None))) is not None
        and number < 0
        for field in _STOCK_FIELDS
    ):
        codes.append("negative_stock")
    blocked = _finite_float(record.blocked_stock)
    if blocked is not None and blocked > 0:
        codes.append("blocked_stock")
    inspection = _finite_float(record.inspection_stock)
    if inspection is not None and inspection > 0:
        codes.append("inspection_stock")
    snapshot = _parse_iso_date_like(record.snapshot_date)
    expiration = _parse_iso_date_like(record.expiration_date)
    if snapshot is not None and expiration is not None:
        remaining = (expiration - snapshot).days
        if remaining < 0:
            codes.append("expired")
        elif remaining <= expiring_within_days:
            codes.append("expiring_soon")
    return codes


def format_stock_anomalies_response(
    *,
    records: Sequence[PtStockRecord],
    filters: dict,
    expiring_within_days: int,
    truncated: bool,
    demo: bool,
) -> dict[str, Any]:
    """Shape a PT stock anomaly response with fail-closed per-UOM totals."""
    anomaly_records: list[dict[str, Any]] = []
    groups: dict[str, list[PtStockRecord]] = {}
    code_counts: dict[str, int] = {}
    missing_uom_rows = 0
    for record in records:
        codes = classify_stock_anomaly_codes(
            record, expiring_within_days=expiring_within_days
        )
        if not codes:
            continue
        unit = _uom_key(record.base_uom)
        if unit is None:
            missing_uom_rows += 1
            codes.append("missing_base_uom")
        else:
            groups.setdefault(unit, []).append(record)
        for code in codes:
            code_counts[code] = code_counts.get(code, 0) + 1
        entry = asdict(record)
        entry["anomaly_codes"] = codes
        anomaly_records.append(entry)
    summary_by_code = {
        code: {"count": code_counts[code]} for code in sorted(code_counts)
    }
    totals_by_uom = {
        unit: {
            "count": len(rows),
            **{field: _sum_attr(rows, field) for field in _PT_TOTAL_FIELDS},
        }
        for unit, rows in sorted(groups.items())
    }
    findings: list[str] = []
    if missing_uom_rows:
        findings.append("missing_base_uom")
    if truncated:
        findings.append("results_truncated")
    status = "ok" if anomaly_records else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "filters": dict(filters),
        "expiring_within_days": expiring_within_days,
        "truncated": bool(truncated),
        "total_anomalies": len(anomaly_records),
        "summary_by_anomaly_code": summary_by_code,
        "missing_uom_rows": missing_uom_rows,
        "anomalous_totals_by_uom": totals_by_uom,
        "records": anomaly_records,
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else STOCK_ANOMALIES_WARNING
        ),
    }


def classify_label_anomaly_codes(record: EmittedLabelRecord) -> list[str]:
    """Return deterministic anomaly codes for one emitted label."""
    codes: list[str] = []
    if _has_restrictions(record):
        codes.append("label_restricted")
    weight = _finite_float(record.net_weight_kg)
    if weight is None or weight <= 0:
        codes.append("label_missing_or_invalid_weight")
    raw_status = _nonblank_text(record.status)
    if (
        raw_status is not None
        and raw_status.casefold() not in AFFIRMATIVE_LABEL_STATUSES
    ):
        codes.append("label_status_anomaly")
    shipping = _nonblank_text(record.shipping_status)
    if shipping is not None:
        lowered = shipping.casefold()
        if any(
            token in lowered for token in SHIPPING_PENDING_TOKENS
        ):
            codes.append("label_shipping_pending")
    return codes


def format_label_anomalies_response(
    *,
    records: Sequence[EmittedLabelRecord],
    filters: dict,
    truncated: bool,
    demo: bool,
    window_start: str | None = None,
    window_end: str | None = None,
) -> dict[str, Any]:
    """Shape an emitted-label anomaly response."""
    anomaly_records: list[dict[str, Any]] = []
    code_counts: dict[str, int] = {}
    material_counts: dict[str, int] = {}
    for record in records:
        codes = classify_label_anomaly_codes(record)
        if not codes:
            continue
        for code in codes:
            code_counts[code] = code_counts.get(code, 0) + 1
        material_key = _nonblank_text(record.material_id) or "unknown"
        material_counts[material_key] = material_counts.get(material_key, 0) + 1
        entry = asdict(record)
        entry["anomaly_codes"] = codes
        anomaly_records.append(entry)
    findings: list[str] = []
    if truncated:
        findings.append("results_truncated")
    status = "ok" if anomaly_records else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "window_start": window_start,
        "window_end": window_end,
        "filters": dict(filters),
        "truncated": bool(truncated),
        "total_anomalies": len(anomaly_records),
        "summary_by_anomaly_code": {
            code: {"count": code_counts[code]} for code in sorted(code_counts)
        },
        "summary_by_material": {
            key: {"count": material_counts[key]}
            for key in sorted(material_counts)
        },
        "records": anomaly_records,
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else LABEL_ANOMALIES_WARNING
        ),
    }


def _is_pii_key(key: object) -> bool:
    lowered = str(key).lower()
    return lowered in _PII_KEYS or lowered.startswith("addr")


def _strip_pii_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_pii_fields(item)
            for key, item in value.items()
            if not _is_pii_key(key)
        }
    if isinstance(value, (list, tuple)):
        return [_strip_pii_fields(item) for item in value]
    return value


def _count_map(records: Sequence[Any], attribute: str) -> dict[str, dict[str, int]]:
    counts: dict[str, int] = {}
    for record in records:
        key = _nonblank_text(getattr(record, attribute, None)) or "unknown"
        counts[key] = counts.get(key, 0) + 1
    return {key: {"count": counts[key]} for key in sorted(counts)}


def _sum_occurrences(records: Sequence[Any]) -> int:
    total = 0
    for record in records:
        value = getattr(record, "total_occurrences", 0)
        if type(value) is int:
            total += value
    return total


def _top_grouped(
    records: Sequence[Any], attribute: str, label_key: str
) -> list[dict[str, Any]]:
    groups: dict[str, list[Any]] = {}
    for record in records:
        key = _nonblank_text(getattr(record, attribute, None)) or "unknown"
        groups.setdefault(key, []).append(record)
    items = [
        {
            label_key: key,
            "total_duration": _sum_attr(rows, "total_duration"),
            "total_occurrences": _sum_occurrences(rows),
        }
        for key, rows in groups.items()
    ]
    items.sort(
        key=lambda item: (
            item["total_duration"] is None,
            -(item["total_duration"] or 0.0),
            item[label_key],
        )
    )
    return items[:_TOP_DOWNTIME_ITEMS]


def format_downtime_pm_response(
    *,
    shoplogix_records: Sequence[ShoplogixDowntimeRecord],
    pm_order_records: Sequence[SapPmOrderRecord],
    pm_notification_records: Sequence[SapPmNotificationRecord],
    filters: dict,
    truncated: bool,
    demo: bool,
) -> dict[str, Any]:
    """Shape a bounded Shoplogix and SAP PM diagnostic response."""
    findings: list[str] = []
    if truncated:
        findings.append("results_truncated")
    has_evidence = bool(
        shoplogix_records or pm_order_records or pm_notification_records
    )
    status = "ok" if has_evidence else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "filters": dict(filters),
        "truncated": bool(truncated),
        "total_duration": _sum_attr(shoplogix_records, "total_duration"),
        "total_occurrences": _sum_occurrences(shoplogix_records),
        "top_machines": _top_grouped(shoplogix_records, "machine", "machine"),
        "top_reasons": _top_grouped(shoplogix_records, "reason", "reason"),
        "total_orders": len(pm_order_records),
        "summary_by_type": _count_map(pm_order_records, "order_type"),
        "summary_by_phase": _count_map(pm_order_records, "phase"),
        "total_notifications": len(pm_notification_records),
        "breakdown_count": sum(
            1
            for record in pm_notification_records
            if getattr(record, "breakdown", None) is True
        ),
        "summary_by_equipment": _count_map(
            pm_notification_records, "equipment_id"
        ),
        "shoplogix_records": [
            _strip_pii_fields(asdict(record)) for record in shoplogix_records
        ],
        "pm_order_records": [
            _strip_pii_fields(asdict(record)) for record in pm_order_records
        ],
        "pm_notification_records": [
            _strip_pii_fields(asdict(record))
            for record in pm_notification_records
        ],
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else DOWNTIME_PM_WARNING
        ),
    }

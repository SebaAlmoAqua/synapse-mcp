"""Pure S2 validation, response views, and SQL contract guard.

Zero database, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from .catalog import (
    SqlTokenizationError,
    _sql_tokens,
    extract_select_columns,
    extract_sql_references,
    sql_sha256,
)
from .contracts import (
    ALLOWED_SCHEMAS,
    MB51_DETAIL_MAX_DAYS,
    MB51_MODES,
    MB51_SUMMARY_MAX_DAYS,
    MB51_VIEW_SCOPES,
    EmittedLabelRecord,
    Mb51MovementRecord,
    Mb51SummaryRecord,
    PtStockRecord,
    RimStockRecord,
    SynapseQueryError,
)
from .master_trace import (
    NO_MATCHING_EVIDENCE_WARNING,
    _finite_float,
    normalize_sap_material_id,
    validate_date_window,
    validate_iso_date,
    validate_lot_code,
    validate_material_ids,
    validate_max_rows,
    validate_order_number,
    validate_plant_code,
)

MAX_SQL_TEXT_LENGTH = 100_000
MAX_LABELS_WINDOW_DAYS = 180

_STORAGE_RE = re.compile(r"[A-Za-z0-9_-]{1,16}")
_MOVEMENT_RE = re.compile(r"[A-Za-z0-9]{1,8}")
_RESERVATION_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_CALMONTH_RE = re.compile(r"[0-9]{6}")
_LABEL_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")
_SHA256_RE = re.compile(r"[0-9A-Fa-f]{64}")

MB51_WARNING = (
    "Read-only bounded MB51 movement evidence; summaries group by movement "
    "type and base UOM and never sum across mixed units."
)
PT_STOCK_WARNING = (
    "Read-only bounded PT stock snapshot evidence; totals are evidence "
    "summaries only and mixed base UOM is suppressed."
)
RIM_STOCK_WARNING = (
    "Read-only bounded RIM stock evidence; totals suppress blank UOM rows "
    "and fail closed on mixed base UOM."
)
LABELS_WARNING = (
    "Read-only bounded emitted-label evidence; summaries are informational "
    "and do not certify shipping or market eligibility."
)
SQL_CONTRACT_WARNING = (
    "Static lexical SQL contract analysis only; it does not execute or parse "
    "the query and does not prove semantic or live-database safety."
)

_PII_COLUMNS = frozenset({"id_usuario", "nombre_usuario", "usuario"})
_FORBIDDEN_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "MERGE",
        "DROP",
        "ALTER",
        "CREATE",
        "TRUNCATE",
        "EXEC",
        "EXECUTE",
        "GRANT",
        "REVOKE",
        "OPENROWSET",
        "OPENQUERY",
        "OPENDATASOURCE",
        "DENY",
        "DBCC",
        "BACKUP",
        "RESTORE",
        "WAITFOR",
    }
)
_PT_TOTAL_FIELDS = (
    "total_stock",
    "free_stock",
    "inspection_stock",
    "transit_stock",
    "blocked_stock",
    "total_cases",
    "blocked_cases",
    "inspection_cases",
    "transit_cases",
)


def _is_ascii_str(value: object) -> bool:
    return isinstance(value, str) and value.isascii()


def validate_mb51_view_scope(value: object) -> str:
    """Validate an MB51 view scope against the allowed scope map."""
    if not _is_ascii_str(value) or not value:
        raise SynapseQueryError(
            "invalid_view_scope",
            f"view_scope must be one of: {', '.join(MB51_VIEW_SCOPES)}",
        )
    canonical = value.lower()
    if canonical not in MB51_VIEW_SCOPES:
        raise SynapseQueryError(
            "invalid_view_scope",
            f"view_scope must be one of: {', '.join(MB51_VIEW_SCOPES)}",
        )
    return canonical


def validate_mb51_mode(value: object) -> str:
    """Validate an MB51 mode against the allowed mode tuple."""
    if not _is_ascii_str(value) or not value:
        raise SynapseQueryError(
            "invalid_mode", f"mode must be one of: {', '.join(MB51_MODES)}"
        )
    canonical = value.lower()
    if canonical not in MB51_MODES:
        raise SynapseQueryError(
            "invalid_mode", f"mode must be one of: {', '.join(MB51_MODES)}"
        )
    return canonical


def validate_storage_location(value: object) -> str | None:
    """Validate an optional storage location and canonicalize it to uppercase."""
    if value is None:
        return None
    if (
        not _is_ascii_str(value)
        or "--" in value
        or not _STORAGE_RE.fullmatch(value)
    ):
        raise SynapseQueryError(
            "invalid_storage_location",
            "storage_location must be 1 to 16 ASCII letters, digits, underscores or hyphens",
        )
    return value.upper()


def validate_movement_type(value: object) -> str | None:
    """Validate an optional movement type and canonicalize it to uppercase."""
    if value is None:
        return None
    if not _is_ascii_str(value) or not _MOVEMENT_RE.fullmatch(value):
        raise SynapseQueryError(
            "invalid_movement_type",
            "movement_type must be 1 to 8 ASCII letters or digits",
        )
    return value.upper()


def validate_reservation_id(value: object) -> str | None:
    """Validate an optional reservation identifier."""
    if value is None:
        return None
    if (
        not _is_ascii_str(value)
        or "--" in value
        or not _RESERVATION_RE.fullmatch(value)
    ):
        raise SynapseQueryError(
            "invalid_reservation_id",
            "reservation_id must be 1 to 32 ASCII letters, digits, underscores or hyphens",
        )
    return value


def validate_calmonth(value: object) -> str | None:
    """Validate an optional YYYYMM calendar month within 2000-01 to 2100-12."""
    if value is None:
        return None
    if not _is_ascii_str(value) or not _CALMONTH_RE.fullmatch(value):
        raise SynapseQueryError("invalid_calmonth", "calmonth must be YYYYMM")
    year = int(value[:4])
    month = int(value[4:])
    if not 2000 <= year <= 2100 or not 1 <= month <= 12:
        raise SynapseQueryError(
            "invalid_calmonth", "calmonth must be between 200001 and 210012"
        )
    return value


def validate_label_number(value: object) -> str | None:
    """Validate an optional label number."""
    if value is None:
        return None
    if (
        not _is_ascii_str(value)
        or "--" in value
        or ".." in value
        or not _LABEL_RE.fullmatch(value)
    ):
        raise SynapseQueryError(
            "invalid_label_number",
            "label_number must be 1 to 40 ASCII letters, digits, dots, underscores or hyphens",
        )
    return value


def validate_mb51_request(
    view_scope: object = "all",
    mode: object = "summary",
    window_start: object = None,
    window_end: object = None,
    material_id: object = None,
    lot: object = None,
    plant: object = None,
    storage_location: object = None,
    movement_type: object = None,
    order_number: object = None,
    reservation_id: object = None,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate MB51 filters and enforce the serverless cost guards."""
    scope = validate_mb51_view_scope(view_scope)
    canonical_mode = validate_mb51_mode(mode)
    max_days = (
        MB51_DETAIL_MAX_DAYS if canonical_mode == "detail" else MB51_SUMMARY_MAX_DAYS
    )
    start, end = validate_date_window(
        window_start, window_end, max_days=max_days, default_days=None
    )
    if start is None or end is None:
        raise SynapseQueryError(
            "invalid_window",
            "window_start and window_end are required for MB51 queries",
        )
    material_code = (
        None if material_id is None else normalize_sap_material_id(material_id)
    )
    lot_code = None if lot is None else validate_lot_code(lot)
    plant_code = validate_plant_code(plant)
    storage_code = validate_storage_location(storage_location)
    movement_code = validate_movement_type(movement_type)
    order_code = validate_order_number(order_number)
    reservation_code = validate_reservation_id(reservation_id)
    rows = validate_max_rows(max_rows)
    if all(
        value is None
        for value in (
            material_code,
            lot_code,
            plant_code,
            storage_code,
            movement_code,
            order_code,
            reservation_code,
        )
    ):
        raise SynapseQueryError(
            "unbounded_query",
            "Provide at least one MB51 filter: material_id, lot, plant, "
            "storage_location, movement_type, order_number, or reservation_id",
        )
    return {
        "view_scope": scope,
        "mode": canonical_mode,
        "window_start": start,
        "window_end": end,
        "material_id": material_code,
        "lot": lot_code,
        "plant": plant_code,
        "storage_location": storage_code,
        "movement_type": movement_code,
        "order_number": order_code,
        "reservation_id": reservation_code,
        "max_rows": rows,
    }


def validate_pt_stock_request(
    material_id: object = None,
    lot: object = None,
    plant: object = None,
    storage_location: object = None,
    snapshot_date: object = None,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate PT stock filters and enforce the serverless cost guard."""
    material_code = (
        None if material_id is None else normalize_sap_material_id(material_id)
    )
    lot_code = None if lot is None else validate_lot_code(lot)
    plant_code = validate_plant_code(plant)
    storage_code = validate_storage_location(storage_location)
    snapshot = (
        None
        if snapshot_date is None
        else validate_iso_date(snapshot_date, "snapshot_date").isoformat()
    )
    rows = validate_max_rows(max_rows)
    if all(
        value is None
        for value in (material_code, lot_code, plant_code, storage_code)
    ):
        raise SynapseQueryError(
            "unbounded_query",
            "Provide at least one PT stock filter: material_id, lot, plant, or storage_location",
        )
    return {
        "material_id": material_code,
        "lot": lot_code,
        "plant": plant_code,
        "storage_location": storage_code,
        "snapshot_date": snapshot,
        "max_rows": rows,
    }


def validate_rim_stock_request(
    material_ids: object = None,
    plant: object = None,
    storage_location: object = None,
    calmonth: object = None,
    max_rows: object = 50,
) -> dict[str, Any]:
    """Validate RIM stock filters and enforce the serverless cost guard."""
    canonical_ids = (
        () if material_ids is None else validate_material_ids(material_ids, max_items=36)
    )
    plant_code = validate_plant_code(plant)
    storage_code = validate_storage_location(storage_location)
    month_code = validate_calmonth(calmonth)
    rows = validate_max_rows(max_rows)
    if not canonical_ids and plant_code is None:
        raise SynapseQueryError(
            "unbounded_query",
            "Provide material_ids or plant for RIM stock queries",
        )
    return {
        "material_ids": canonical_ids,
        "plant": plant_code,
        "storage_location": storage_code,
        "calmonth": month_code,
        "max_rows": rows,
    }


def validate_label_window(
    window_start: object, window_end: object
) -> tuple[str, str]:
    """Validate the required bounded half-open manufacture-date window."""
    start, end = validate_date_window(
        window_start,
        window_end,
        max_days=MAX_LABELS_WINDOW_DAYS,
        default_days=None,
    )
    if start is None or end is None:
        raise SynapseQueryError(
            "invalid_window",
            "window_start and window_end are required for emitted-label queries",
        )
    return start, end


def validate_labels_request(
    label_number: object = None,
    lot: object = None,
    sap_lot: object = None,
    material_id: object = None,
    work_order: object = None,
    plant: object = None,
    max_rows: object = 50,
    window_start: object = None,
    window_end: object = None,
) -> dict[str, Any]:
    """Validate emitted-label filters and enforce the serverless cost guard."""
    label_code = validate_label_number(label_number)
    lot_code = None if lot is None else validate_lot_code(lot)
    sap_lot_code = None if sap_lot is None else validate_lot_code(sap_lot)
    material_code = (
        None if material_id is None else normalize_sap_material_id(material_id)
    )
    work_code = validate_order_number(work_order)
    plant_code = validate_plant_code(plant)
    rows = validate_max_rows(max_rows)
    if all(
        value is None
        for value in (
            label_code,
            lot_code,
            sap_lot_code,
            material_code,
            work_code,
        )
    ):
        raise SynapseQueryError(
            "unbounded_query",
            "Provide at least one label filter: label_number, lot, sap_lot, "
            "material_id, or work_order",
        )
    start, end = validate_label_window(window_start, window_end)
    return {
        "label_number": label_code,
        "lot": lot_code,
        "sap_lot": sap_lot_code,
        "material_id": material_code,
        "work_order": work_code,
        "plant": plant_code,
        "max_rows": rows,
        "window_start": start,
        "window_end": end,
    }


def _nonblank_text(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _uom_key(value: object) -> str | None:
    text = _nonblank_text(value)
    return text.upper() if text is not None else None


def _sum_values(values: Sequence[float | None]) -> float | None:
    finite = [value for value in values if value is not None]
    if not finite:
        return None
    try:
        return math.fsum(finite)
    except OverflowError:
        return None


def _finite_values(records: Sequence[Any], attribute: str) -> list[float]:
    values: list[float] = []
    for record in records:
        number = _finite_float(getattr(record, attribute, None))
        if number is not None:
            values.append(number)
    return values


def _sum_attr(records: Sequence[Any], attribute: str) -> float | None:
    return _sum_values(_finite_values(records, attribute))


def _has_positive(records: Sequence[Any], attribute: str) -> bool:
    return any(
        number > 0 for number in _finite_values(records, attribute)
    )


def format_mb51_response(
    *,
    mode: str,
    view_scope: str,
    window_start: str,
    window_end: str,
    filters: dict[str, Any],
    summary_records: Sequence[Mb51SummaryRecord],
    detail_records: Sequence[Mb51MovementRecord],
    truncated: bool,
    demo: bool,
) -> dict[str, Any]:
    """Shape a bounded MB51 movement response without user-identity fields."""
    selected: Sequence[Any] = (
        summary_records if mode == "summary" else detail_records
    )
    groups: dict[str, dict[str, list[Any]]] = {}
    for record in selected:
        movement_key = _nonblank_text(getattr(record, "movement_type", None)) or "unknown"
        uom_key = _uom_key(getattr(record, "base_uom", None)) or "unknown"
        groups.setdefault(movement_key, {}).setdefault(uom_key, []).append(record)

    summary_by_movement_type: dict[str, dict[str, dict[str, Any]]] = {}
    for movement_key in sorted(groups):
        summary_by_movement_type[movement_key] = {}
        for uom_key in sorted(groups[movement_key]):
            rows = groups[movement_key][uom_key]
            if mode == "summary":
                count = sum(
                    int(row.movement_count)
                    for row in rows
                    if isinstance(getattr(row, "movement_count", None), int)
                    and not isinstance(row.movement_count, bool)
                )
                quantities = [
                    _finite_float(row.total_base_quantity) for row in rows
                ]
                amounts = [_finite_float(row.total_local_amount) for row in rows]
            else:
                count = len(rows)
                quantities = [_finite_float(row.base_quantity) for row in rows]
                amounts = [_finite_float(row.local_amount) for row in rows]
            summary_by_movement_type[movement_key][uom_key] = {
                "count": count,
                "total_base_quantity": _sum_values(quantities),
                "total_local_amount": _sum_values(amounts),
            }

    findings: list[str] = []
    if truncated:
        findings.append("results_truncated")
    status = "ok" if selected else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "mode": mode,
        "view_scope": view_scope,
        "window_start": window_start,
        "window_end": window_end,
        "filters": dict(filters),
        "truncated": bool(truncated),
        "summary_by_movement_type": summary_by_movement_type,
        "summary_records": [asdict(record) for record in summary_records],
        "detail_records": [asdict(record) for record in detail_records],
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING if status == "no_matching_evidence" else MB51_WARNING
        ),
    }


def _pt_totals(rows: Sequence[PtStockRecord]) -> dict[str, float | None]:
    return {field: _sum_attr(rows, field) for field in _PT_TOTAL_FIELDS}


def format_pt_stock_response(
    *,
    filters: dict[str, Any],
    records: Sequence[PtStockRecord],
    truncated: bool,
    demo: bool,
) -> dict[str, Any]:
    """Shape a PT stock snapshot response with fail-closed mixed-UOM totals."""
    groups: dict[str, list[PtStockRecord]] = {}
    missing = 0
    for record in records:
        unit = _uom_key(record.base_uom)
        if unit is None:
            missing += 1
        else:
            groups.setdefault(unit, []).append(record)
    mixed = len(groups) > 1
    totals_by_uom = {unit: _pt_totals(groups[unit]) for unit in sorted(groups)}
    totals = (next(iter(totals_by_uom.values())) if len(groups) == 1
              else {field: None for field in _PT_TOTAL_FIELDS})

    findings: list[str] = []
    if missing:
        findings.append("missing_base_uom")
    if _has_positive(records, "blocked_stock"):
        findings.append("blocked_stock_present")
    if _has_positive(records, "inspection_stock"):
        findings.append("inspection_stock_present")
    if mixed:
        findings.append("mixed_base_uom")
    if truncated:
        findings.append("results_truncated")

    status = "ok" if records else "no_matching_evidence"
    payload: dict[str, Any] = {
        "status": status,
        "demo": bool(demo),
        "filters": dict(filters),
        "truncated": bool(truncated),
        "mixed_uom": mixed,
    }
    payload.update(totals)
    payload.update(
        {
            "missing_uom_rows": missing,
            "totals_by_uom": totals_by_uom,
            "records": [asdict(record) for record in records],
            "findings": findings,
            "warning": (
                NO_MATCHING_EVIDENCE_WARNING
                if status == "no_matching_evidence"
                else PT_STOCK_WARNING
            ),
        }
    )
    return payload


def format_rim_stock_response(
    *,
    filters: dict[str, Any],
    records: Sequence[RimStockRecord],
    truncated: bool,
    demo: bool,
) -> dict[str, Any]:
    """Shape a RIM stock response with per-material, plant and month fail-closed UOM totals."""
    groups: dict[tuple[str, str | None, str | None], list[RimStockRecord]] = {}
    for record in records:
        key = (_nonblank_text(record.material_id) or "unknown", record.plant, record.calmonth)
        groups.setdefault(key, []).append(record)

    materials: list[dict[str, Any]] = []
    mixed_found = False
    for key in sorted(groups, key=lambda parts: tuple(part or "" for part in parts)):
        material_key, plant, month = key
        rows = groups[key]
        surviving = [row for row in rows if _uom_key(row.base_uom) is not None]
        surviving_uoms = sorted(
            {uom for row in surviving if (uom := _uom_key(row.base_uom)) is not None}
        )
        unit_conflict = len(surviving_uoms) > 1
        if unit_conflict:
            mixed_found = True
            base_uom = None
            free_stock = None
            transit_stock = None
        elif len(surviving_uoms) == 1:
            base_uom = surviving_uoms[0]
            free_stock = _sum_attr(surviving, "free_stock")
            transit_stock = _sum_attr(surviving, "transit_stock")
        else:
            base_uom = None
            free_stock = None
            transit_stock = None
        description = next(
            (
                text
                for row in rows
                if (text := _nonblank_text(row.description)) is not None
            ),
            None,
        )
        materials.append(
            {
                "material_id": material_key,
                "plant": plant,
                "calmonth": month,
                "description": description,
                "base_uom": base_uom,
                "free_stock": free_stock,
                "transit_stock": transit_stock,
                "unit_conflict": unit_conflict,
                "row_count": len(rows),
            }
        )

    findings: list[str] = []
    if mixed_found:
        findings.append("mixed_base_uom")
    if truncated:
        findings.append("results_truncated")
    status = "ok" if records else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "filters": dict(filters),
        "truncated": bool(truncated),
        "materials": materials,
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else RIM_STOCK_WARNING
        ),
    }


def _count_summary(
    records: Sequence[EmittedLabelRecord], attribute: str
) -> dict[str, dict[str, int]]:
    counts: dict[str, int] = {}
    for record in records:
        key = _nonblank_text(getattr(record, attribute, None)) or "unknown"
        counts[key] = counts.get(key, 0) + 1
    return {key: {"count": counts[key]} for key in sorted(counts)}


def _has_restrictions(record: EmittedLabelRecord) -> bool:
    return any(
        isinstance(item, str) and item.strip() for item in (record.restrictions or ())
    )


def format_labels_response(
    *,
    filters: dict[str, Any],
    records: Sequence[EmittedLabelRecord],
    truncated: bool,
    demo: bool,
    window_start: str | None = None,
    window_end: str | None = None,
) -> dict[str, Any]:
    """Shape a bounded emitted-label lookup response."""
    total_net_weight = _sum_attr(records, "net_weight_kg")
    certifications_present = {
        "global_gap": sum(
            1 for record in records if _nonblank_text(record.cert_global_gap)
        ),
        "asc": sum(1 for record in records if _nonblank_text(record.cert_asc)),
        "bap": sum(1 for record in records if _nonblank_text(record.cert_bap)),
    }
    restrictions_count = sum(1 for record in records if _has_restrictions(record))
    markets: set[str] = set()
    for record in records:
        for market in record.eligible_markets or ():
            if isinstance(market, str) and market.strip():
                markets.add(market.strip())

    findings: list[str] = []
    if restrictions_count:
        findings.append("restrictions_present")
    if any(_finite_float(record.net_weight_kg) is None for record in records):
        findings.append("missing_net_weight")
    if truncated:
        findings.append("results_truncated")

    status = "ok" if records else "no_matching_evidence"
    return {
        "status": status,
        "demo": bool(demo),
        "window_start": window_start,
        "window_end": window_end,
        "filters": dict(filters),
        "truncated": bool(truncated),
        "total_labels": len(records),
        "total_net_weight_kg": total_net_weight,
        "summary_by_status": _count_summary(records, "status"),
        "summary_by_shipping_status": _count_summary(records, "shipping_status"),
        "certifications_present": certifications_present,
        "restrictions_present": restrictions_count,
        "eligible_markets": sorted(markets),
        "records": [asdict(record) for record in records],
        "findings": findings,
        "warning": (
            NO_MATCHING_EVIDENCE_WARNING
            if status == "no_matching_evidence"
            else LABELS_WARNING
        ),
    }


def _sql_levels(tokens):
    """Keep nested queries independent; represent parenthesized expressions as one token."""
    levels = [[]]
    stack = [levels[0]]
    for kind, value in tokens:
        if kind == "symbol" and value == "(":
            stack[-1].append(("group", "()"))
            levels.append([])
            stack.append(levels[-1])
        elif kind == "symbol" and value == ")" and len(stack) > 1:
            stack.pop()
        else:
            stack[-1].append((kind, value.upper() if kind == "word" else value))
    return levels


def _multiple_statements(tokens, outer):
    if ("symbol", ";") in tokens[:-1]:
        return True
    selected = False
    for i, token in enumerate(outer):
        if token == ("word", "WITH") and i and outer[i + 1:i + 2] != [("group", "()")]:
            return True
        if token == ("word", "SELECT"):
            if selected and outer[i - 1] not in {
                ("word", "UNION"), ("word", "INTERSECT"), ("word", "EXCEPT")
            } and outer[i - 2:i] != [("word", "UNION"), ("word", "ALL")]:
                return True
            selected = True
    return False


def _projection_star(level):
    projecting = False
    for i, token in enumerate(level):
        if token == ("word", "SELECT"):
            projecting = True
            start = i + 1
            if start < len(level) and level[start] in {("word", "DISTINCT"), ("word", "ALL")}:
                start += 1
            if start < len(level) and level[start] == ("word", "TOP"):
                start += 2
        elif token == ("word", "FROM"):
            projecting = False
        elif projecting and token == ("symbol", "*"):
            if i == start or level[i - 1] in {("symbol", ","), ("symbol", ".")}:
                return True
    return False


def _disallowed_table_reference(level, start):
    """Fail closed on malformed or disallowed dotted table references."""
    if start >= len(level):
        return False
    if level[start] == ("symbol", "."):
        return True
    if level[start][0] not in {"word", "identifier"}:
        return False
    parts = []
    pos = start
    while True:
        if pos >= len(level) or level[pos][0] not in {"word", "identifier"}:
            return True
        parts.append(level[pos][1])
        pos += 1
        if pos >= len(level) or level[pos] != ("symbol", "."):
            break
        pos += 1
        if pos >= len(level) or level[pos] == ("symbol", "."):
            return True
    if len(parts) > 3:
        return True
    return len(parts) >= 2 and parts[-2].upper() not in ALLOWED_SCHEMAS


def _has_disallowed_schema(level):
    in_from = False
    for i, (kind, value) in enumerate(level):
        if kind == "word" and value in {"WHERE", "GROUP", "ORDER", "HAVING", "SELECT", "UNION"}:
            in_from = False
        if kind == "word" and value in {"FROM", "JOIN", "APPLY", "INTO"}:
            in_from = value != "INTO"
        elif not (in_from and (kind, value) == ("symbol", ",")):
            continue
        if _disallowed_table_reference(level, i + 1):
            return True
    return False


def analyze_sql_contract(
    sql_text: object, *, expected_sha256: object = None
) -> dict[str, Any]:
    """Statically analyze SQL text without executing or parsing it."""
    if (
        not isinstance(sql_text, str)
        or not sql_text.strip()
        or len(sql_text) > MAX_SQL_TEXT_LENGTH
        or "\x00" in sql_text
    ):
        raise SynapseQueryError(
            "invalid_sql_text",
            f"sql_text must be a non-empty string of at most {MAX_SQL_TEXT_LENGTH} characters without NUL bytes",
        )
    expected: str | None = None
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _SHA256_RE.fullmatch(
            expected_sha256
        ):
            raise SynapseQueryError(
                "invalid_expected_sha256",
                "expected_sha256 must be a 64-character hexadecimal SHA-256 string",
            )
        expected = expected_sha256.lower()

    tokens = []
    malformed_tokens = False
    try:
        for token in _sql_tokens(sql_text):
            tokens.append(token)
    except SqlTokenizationError:
        malformed_tokens = True
    words = [value.upper() for kind, value in tokens if kind == "word"]
    findings: list[str] = []
    if malformed_tokens:
        findings.append("unterminated_sql_token")

    levels = _sql_levels(tokens)
    multiple_statements = _multiple_statements(tokens, levels[0])
    if any(_has_disallowed_schema(level) for level in levels):
        findings.append("non_allowed_schema_reference")
    if multiple_statements:
        findings.append("multiple_statements")

    forbidden = "INTO" in words or any(word in _FORBIDDEN_KEYWORDS for word in words)
    if forbidden:
        findings.append("forbidden_write_or_exec_statement")

    first_token = tokens[0] if tokens else None
    starts_read_only = (
        first_token is not None
        and first_token[0] == "word"
        and first_token[1].upper() in {"SELECT", "WITH"}
    )
    if not starts_read_only and not forbidden:
        findings.append("not_read_only_select")
    read_only_safe = (
        not malformed_tokens
        and not multiple_statements
        and not forbidden
        and starts_read_only
    )

    has_like = any(word == "LIKE" for word in words)
    has_escape = any(word == "ESCAPE" for word in words)
    if has_like and has_escape:
        findings.append("forbidden_like_escape")

    if any(
        kind in {"word", "identifier"} and value.casefold() in _PII_COLUMNS
        for kind, value in tokens
    ):
        findings.append("forbidden_pii_column")

    if "WHERE" not in words:
        findings.append("missing_where_clause")

    has_group_by = any(
        words[index] == "GROUP" and words[index + 1] == "BY"
        for index in range(len(words) - 1)
    )
    if "TOP" not in words and "FETCH" not in words and not has_group_by:
        findings.append("missing_row_cap_or_group_by")

    if any(_projection_star(level) for level in levels):
        findings.append("select_star_warning")

    sha256 = sql_sha256(sql_text)
    sha256_matches: bool | None = None
    if expected is not None:
        sha256_matches = sha256 == expected
        if not sha256_matches:
            findings.append("sha256_drift")

    serverless_safe = (
        read_only_safe
        and "non_allowed_schema_reference" not in findings
        and "forbidden_like_escape" not in findings
        and "forbidden_pii_column" not in findings
        and "missing_where_clause" not in findings
        and "missing_row_cap_or_group_by" not in findings
        and "select_star_warning" not in findings
    )
    return {
        "status": "ok",
        "read_only_safe": read_only_safe,
        "serverless_safe": serverless_safe,
        "sql_length": len(sql_text),
        "sql_sha256": sha256,
        "sha256_matches": sha256_matches,
        "referenced_objects": extract_sql_references(sql_text),
        "output_columns": extract_select_columns(sql_text),
        "findings": findings,
        "warning": SQL_CONTRACT_WARNING,
    }

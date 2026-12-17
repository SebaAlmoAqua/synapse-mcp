"""Pure S4 incident-memory validation, env helpers, and deterministic demo store.

Zero SQLite, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from .contracts import (
    SYNAPSE_MEMORY_DB_ENV,
    SYNAPSE_MEMORY_WRITE_ENV,
    MemoryRecordRequest,
    MemoryRevision,
    MemorySearchRequest,
    MemoryValidationError,
)

HUMAN_DECISION = "human"
RECORD_STATUSES = ("pending", "confirmed", "rejected")
DEFAULT_SEARCH_LIMIT = 50
MAX_SEARCH_LIMIT = 200
INCIDENT_MEMORY_WARNING = (
    "Prior Synapse incident memory is historical precedent only and never proves "
    "the root cause of a current anomaly; only human-confirmed latest revisions "
    "are listed as solutions."
)

_CODE_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
_CASE_ID_RE = re.compile(r"[A-Za-z0-9]+(?:[_.:-][A-Za-z0-9]+)*")
_EVIDENCE_REF_RE = re.compile(r"[A-Za-z0-9]+(?:[_.:-][A-Za-z0-9]+)*")
_PATH_SEPARATOR_RE = re.compile(r"[\\/]+")
_DRIVE_PREFIX_RE = re.compile(r"[A-Za-z]:[\\/]")


def memory_write_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the operator explicitly opted in with the literal '1'."""
    source = os.environ if environ is None else environ
    raw = source.get(SYNAPSE_MEMORY_WRITE_ENV)
    return isinstance(raw, str) and raw.strip() == "1"


def validate_store_path_str(raw: object) -> Path:
    """Validate a configured store path string before any filesystem access."""
    if not isinstance(raw, str):
        raise MemoryValidationError(
            "invalid_db_path", "SYNAPSE_MEMORY_DB must be an absolute path"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise MemoryValidationError(
            "invalid_db_path",
            "SYNAPSE_MEMORY_DB must not contain control characters",
        )
    stripped = raw.strip()
    if not stripped:
        raise MemoryValidationError(
            "invalid_db_path", "SYNAPSE_MEMORY_DB must not be empty"
        )
    lowered = stripped.lower()
    if lowered == ":memory:" or lowered.startswith("file:"):
        raise MemoryValidationError(
            "invalid_db_path",
            "SYNAPSE_MEMORY_DB must be a filesystem path, not an in-memory or URI path",
        )
    if "?" in stripped or "#" in stripped:
        raise MemoryValidationError(
            "invalid_db_path", "SYNAPSE_MEMORY_DB must not contain '?' or '#'"
        )
    if stripped.startswith("\\\\") or stripped.startswith("//"):
        raise MemoryValidationError(
            "invalid_db_path",
            "SYNAPSE_MEMORY_DB must not be a UNC or device namespace path",
        )
    if ".." in _PATH_SEPARATOR_RE.split(stripped):
        raise MemoryValidationError(
            "invalid_db_path",
            "SYNAPSE_MEMORY_DB must not contain path traversal segments",
        )
    drive_prefix = _DRIVE_PREFIX_RE.match(stripped)
    remainder = stripped[drive_prefix.end():] if drive_prefix else stripped
    if ":" in remainder:
        raise MemoryValidationError(
            "invalid_db_path",
            "SYNAPSE_MEMORY_DB must not be drive-relative or use alternate data streams",
        )
    candidate = Path(stripped)
    anchor = candidate.anchor
    if anchor.startswith("\\\\") or anchor.startswith("//"):
        raise MemoryValidationError(
            "invalid_db_path",
            "SYNAPSE_MEMORY_DB must not be a UNC or device namespace path",
        )
    if not candidate.is_absolute():
        raise MemoryValidationError(
            "invalid_db_path", "SYNAPSE_MEMORY_DB must be an absolute path"
        )
    return candidate


def memory_db_path(environ: Mapping[str, str] | None = None) -> Path | None:
    """Resolve SYNAPSE_MEMORY_DB to an absolute path or reject it."""
    source = os.environ if environ is None else environ
    raw = source.get(SYNAPSE_MEMORY_DB_ENV)
    if raw is None:
        return None
    return validate_store_path_str(raw)


def validate_code(field: str, value: object) -> str:
    """Validate a strict lowercase snake_case structured code."""
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not 1 <= len(value) <= 40
        or _CODE_RE.fullmatch(value) is None
    ):
        raise MemoryValidationError(
            f"invalid_{field}",
            f"{field} must be a lowercase snake_case ASCII code of 1 to 40 characters",
        )
    return value


def validate_case_id(value: object) -> str:
    """Validate a strict opaque incident case identifier."""
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not 1 <= len(value) <= 64
        or ".." in value
        or "--" in value
        or _CASE_ID_RE.fullmatch(value) is None
    ):
        raise MemoryValidationError(
            "invalid_case_id",
            "case_id must be a 1 to 64 character ASCII identifier without '..' or '--'",
        )
    return value


def validate_evidence_ref(value: object) -> str:
    """Validate a strict opaque evidence reference."""
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not 1 <= len(value) <= 128
        or ".." in value
        or "--" in value
        or "://" in value
        or _EVIDENCE_REF_RE.fullmatch(value) is None
    ):
        raise MemoryValidationError(
            "invalid_evidence_ref",
            "evidence_ref must be a 1 to 128 character opaque ASCII reference without URLs, '..' or '--'",
        )
    return value


def parse_search_request(
    case_id: object = None,
    component: object = None,
    operation: object = None,
    error_code: object = None,
    include_history: object = False,
    max_rows: object = DEFAULT_SEARCH_LIMIT,
) -> MemorySearchRequest:
    """Validate structured incident-memory search filters."""
    if type(include_history) is not bool:
        raise MemoryValidationError(
            "invalid_include_history", "include_history must be a boolean"
        )
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_SEARCH_LIMIT:
        raise MemoryValidationError(
            "invalid_limit",
            f"max_rows must be an integer between 1 and {MAX_SEARCH_LIMIT}",
        )
    canonical_case = None if case_id is None else validate_case_id(case_id)
    canonical_component = (
        None if component is None else validate_code("component", component)
    )
    canonical_operation = (
        None if operation is None else validate_code("operation", operation)
    )
    canonical_error = (
        None if error_code is None else validate_code("error_code", error_code)
    )
    if include_history and canonical_case is None:
        raise MemoryValidationError(
            "invalid_request", "include_history requires case_id"
        )
    return MemorySearchRequest(
        case_id=canonical_case,
        component=canonical_component,
        operation=canonical_operation,
        error_code=canonical_error,
        include_history=include_history,
        max_rows=max_rows,
    )


def parse_record_request(
    case_id: object,
    status: object,
    component: object,
    operation: object,
    error_code: object,
    evidence_ref: object,
    cause_code: object = None,
    resolution_code: object = None,
    decided_by: object = None,
) -> MemoryRecordRequest:
    """Validate an append-only incident-memory revision request."""
    canonical_case = validate_case_id(case_id)
    if (
        not isinstance(status, str)
        or not status.isascii()
        or status not in RECORD_STATUSES
    ):
        raise MemoryValidationError(
            "invalid_status",
            "status must be one of: pending, confirmed, rejected",
        )
    canonical_component = validate_code("component", component)
    canonical_operation = validate_code("operation", operation)
    canonical_error = validate_code("error_code", error_code)
    canonical_ref = validate_evidence_ref(evidence_ref)
    if status == "pending":
        if (
            cause_code is not None
            or resolution_code is not None
            or decided_by is not None
        ):
            raise MemoryValidationError(
                "invalid_pending_fields",
                "pending records must not include cause_code, resolution_code, or decided_by",
            )
        canonical_cause = None
        canonical_resolution = None
        canonical_decider = None
    else:
        canonical_cause = validate_code("cause_code", cause_code)
        canonical_resolution = validate_code("resolution_code", resolution_code)
        if decided_by != HUMAN_DECISION:
            raise MemoryValidationError(
                "invalid_decided_by",
                "confirmed or rejected records require decided_by 'human'",
            )
        canonical_decider = HUMAN_DECISION
    return MemoryRecordRequest(
        case_id=canonical_case,
        status=status,
        component=canonical_component,
        operation=canonical_operation,
        error_code=canonical_error,
        evidence_ref=canonical_ref,
        cause_code=canonical_cause,
        resolution_code=canonical_resolution,
        decided_by=canonical_decider,
    )


def validate_record_request(request: object) -> MemoryRecordRequest:
    """Validate an already-constructed record request against the domain contract."""
    if not isinstance(request, MemoryRecordRequest):
        raise MemoryValidationError(
            "invalid_request", "A memory record request is required"
        )
    return parse_record_request(
        request.case_id,
        request.status,
        request.component,
        request.operation,
        request.error_code,
        request.evidence_ref,
        request.cause_code,
        request.resolution_code,
        request.decided_by,
    )


def validate_search_request(request: object) -> MemorySearchRequest:
    """Validate an already-constructed search request against the domain contract."""
    if not isinstance(request, MemorySearchRequest):
        raise MemoryValidationError(
            "invalid_request", "A memory search request is required"
        )
    return parse_search_request(
        request.case_id,
        request.component,
        request.operation,
        request.error_code,
        request.include_history,
        request.max_rows,
    )


def validate_stored_revision(
    data: Mapping[str, Any], *, require_confirmed: bool = False
) -> MemoryRevision:
    """Validate one persisted revision mapping against the pure domain contract."""
    if not isinstance(data, Mapping):
        raise MemoryValidationError("invalid_record", "Stored revision is invalid")
    case_id = validate_case_id(data.get("case_id"))
    revision_number = data.get("revision")
    if type(revision_number) is not int or revision_number < 1:
        raise MemoryValidationError(
            "invalid_revision", "revision must be a positive integer"
        )
    status = data.get("status")
    if (
        not isinstance(status, str)
        or not status.isascii()
        or status not in RECORD_STATUSES
    ):
        raise MemoryValidationError(
            "invalid_status", "status must be one of: pending, confirmed, rejected"
        )
    component = validate_code("component", data.get("component"))
    operation = validate_code("operation", data.get("operation"))
    error_code = validate_code("error_code", data.get("error_code"))
    evidence_ref = validate_evidence_ref(data.get("evidence_ref"))
    cause_code = data.get("cause_code")
    resolution_code = data.get("resolution_code")
    decided_by = data.get("decided_by")
    if status == "pending":
        if (
            cause_code is not None
            or resolution_code is not None
            or decided_by is not None
        ):
            raise MemoryValidationError(
                "invalid_pending_fields",
                "pending records must not include cause_code, resolution_code, or decided_by",
            )
    else:
        cause_code = validate_code("cause_code", cause_code)
        resolution_code = validate_code("resolution_code", resolution_code)
        if decided_by != HUMAN_DECISION:
            raise MemoryValidationError(
                "invalid_decided_by",
                "confirmed or rejected records require decided_by 'human'",
            )
    recorded_at = data.get("recorded_at")
    if (
        not isinstance(recorded_at, str)
        or not recorded_at
        or not recorded_at.isascii()
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in recorded_at)
    ):
        raise MemoryValidationError(
            "invalid_recorded_at", "recorded_at must be an ASCII ISO-8601 timestamp"
        )
    try:
        datetime.fromisoformat(recorded_at)
    except ValueError:
        raise MemoryValidationError(
            "invalid_recorded_at", "recorded_at must be an ASCII ISO-8601 timestamp"
        ) from None
    if require_confirmed and (
        status != "confirmed" or decided_by != HUMAN_DECISION
    ):
        raise MemoryValidationError(
            "invalid_status",
            "Only human-confirmed revisions can be listed as solutions",
        )
    return MemoryRevision(
        case_id,
        revision_number,
        status,
        component,
        operation,
        error_code,
        evidence_ref,
        cause_code,
        resolution_code,
        decided_by,
        recorded_at,
    )


def revision_to_dict(revision: MemoryRevision) -> dict[str, Any]:
    """Serialize one memory revision to a plain JSON-compatible mapping."""
    return {
        "case_id": revision.case_id,
        "revision": revision.revision,
        "status": revision.status,
        "component": revision.component,
        "operation": revision.operation,
        "error_code": revision.error_code,
        "evidence_ref": revision.evidence_ref,
        "cause_code": revision.cause_code,
        "resolution_code": revision.resolution_code,
        "decided_by": revision.decided_by,
        "recorded_at": revision.recorded_at,
    }


_DEMO_REVISIONS: tuple[MemoryRevision, ...] = (
    MemoryRevision(
        case_id="case_synapse_oh08_padding",
        revision=1,
        status="pending",
        component="sap_material",
        operation="material_master_lookup",
        error_code="missing_oh08_match",
        evidence_ref="synapse:oh08:2026-12-10",
        cause_code=None,
        resolution_code=None,
        decided_by=None,
        recorded_at="2026-12-10T09:15:00Z",
    ),
    MemoryRevision(
        case_id="case_synapse_oh08_padding",
        revision=2,
        status="confirmed",
        component="sap_material",
        operation="material_master_lookup",
        error_code="missing_oh08_match",
        evidence_ref="synapse:material_master:10012345",
        cause_code="leading_zero_mismatch",
        resolution_code="pad_material_id_18",
        decided_by=HUMAN_DECISION,
        recorded_at="2026-12-10T10:00:00Z",
    ),
    MemoryRevision(
        case_id="case_synapse_rim_uom_conflict",
        revision=1,
        status="confirmed",
        component="rim_stock",
        operation="rim_stock_lookup",
        error_code="mixed_base_uom",
        evidence_ref="kg:view:IND.vStockRIM",
        cause_code="mixed_uom_rows",
        resolution_code="suppress_cross_uom_total",
        decided_by=HUMAN_DECISION,
        recorded_at="2026-12-12T14:30:00Z",
    ),
    MemoryRevision(
        case_id="case_synapse_label_expiry_rejected",
        revision=1,
        status="pending",
        component="emitted_labels",
        operation="labels_lookup",
        error_code="missing_net_weight",
        evidence_ref="synapse:labels:2026-12-14",
        cause_code=None,
        resolution_code=None,
        decided_by=None,
        recorded_at="2026-12-14T07:45:00Z",
    ),
    MemoryRevision(
        case_id="case_synapse_label_expiry_rejected",
        revision=2,
        status="rejected",
        component="emitted_labels",
        operation="labels_lookup",
        error_code="missing_net_weight",
        evidence_ref="synapse:labels:2026-12-14",
        cause_code="label_template_missing_weight",
        resolution_code="ignore_label_rows",
        decided_by=HUMAN_DECISION,
        recorded_at="2026-12-14T08:00:00Z",
    ),
)


def search_demo_memory(request: MemorySearchRequest) -> dict[str, Any]:
    """Return deterministic synthetic precedent memory for --demo and tests."""
    latest_by_case: dict[str, MemoryRevision] = {}
    for revision in _DEMO_REVISIONS:
        current = latest_by_case.get(revision.case_id)
        if current is None or revision.revision > current.revision:
            latest_by_case[revision.case_id] = revision
    confirmed = [
        latest_by_case[case_id]
        for case_id in sorted(latest_by_case)
        if latest_by_case[case_id].status == "confirmed"
        and (request.case_id is None or case_id == request.case_id)
        and (
            request.component is None
            or latest_by_case[case_id].component == request.component
        )
        and (
            request.operation is None
            or latest_by_case[case_id].operation == request.operation
        )
        and (
            request.error_code is None
            or latest_by_case[case_id].error_code == request.error_code
        )
    ]
    truncated = len(confirmed) > request.max_rows
    items = [revision_to_dict(rev) for rev in confirmed[: request.max_rows]]
    history: list[dict[str, Any]] = []
    history_truncated = False
    if request.include_history and request.case_id is not None:
        ordered_history = sorted(
            (r for r in _DEMO_REVISIONS if r.case_id == request.case_id),
            key=lambda r: r.revision,
        )
        history_truncated = len(ordered_history) > MAX_SEARCH_LIMIT
        history = [
            revision_to_dict(rev)
            for rev in ordered_history[-MAX_SEARCH_LIMIT:]
        ]
    return {
        "status": "ok" if items or history else "no_matching_evidence",
        "items": items,
        "history": history,
        "truncated": truncated or history_truncated,
    }

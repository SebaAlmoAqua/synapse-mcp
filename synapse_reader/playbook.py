"""Pure S7 local routing-playbook validation, env helpers, and demo store.

Routes are local operational routing hints only: they never prove live Synapse
state and never authorize automatic SQL execution. Zero SQLite write, network,
subprocess, or filesystem write I/O lives here; graph hash reads are read-only.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from .contracts import (
    SYNAPSE_PLAYBOOK_DB_ENV,
    SYNAPSE_PLAYBOOK_WRITE_ENV,
    MemoryValidationError,
    PlaybookRecordRequest,
    PlaybookRevision,
    PlaybookSearchRequest,
    PlaybookValidationError,
)
from .incident_memory import validate_evidence_ref, validate_store_path_str
from .kg_model import graph_db_path
from .kg_query import graph_status

HUMAN_DECISION = "human"
AGENT_DECISION = "agent"
ROUTE_STATUSES = ("pending", "confirmed", "rejected")
ROUTE_KINDS = (
    "view_column",
    "table_column",
    "catalog_object",
    "domain_key",
    "table_lookup",
)
DEFAULT_SEARCH_LIMIT = 50
MAX_SEARCH_LIMIT = 200
PLAYBOOK_WARNING = (
    "The Synapse playbook routes are local operational routing hints only; "
    "they never prove live Synapse state and never authorize automatic SQL "
    "execution."
)

_MAX_ROUTE_CODE_LENGTH = 64
_MAX_CONTEXT_CODE_LENGTH = 40
_MAX_TARGET_FIELD_LENGTH = 80
_CODE_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
_TARGET_FIELD_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ -]{0,79}")
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")


def playbook_write_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the operator explicitly opted in with the literal '1'."""
    source = os.environ if environ is None else environ
    raw = source.get(SYNAPSE_PLAYBOOK_WRITE_ENV)
    return isinstance(raw, str) and raw.strip() == "1"


def playbook_db_path(environ: Mapping[str, str] | None = None) -> Path | None:
    """Resolve SYNAPSE_PLAYBOOK_DB to an absolute path or reject it."""
    source = os.environ if environ is None else environ
    raw = source.get(SYNAPSE_PLAYBOOK_DB_ENV)
    if raw is None:
        return None
    try:
        return validate_store_path_str(raw)
    except MemoryValidationError:
        raise PlaybookValidationError(
            "invalid_db_path",
            "SYNAPSE_PLAYBOOK_DB must be a safe absolute filesystem path",
        ) from None


def validate_playbook_code(
    field: str, value: object, *, max_length: int = _MAX_ROUTE_CODE_LENGTH
) -> str:
    """Validate a strict lowercase snake_case ASCII code without normalization."""
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not 1 <= len(value) <= max_length
        or _CODE_RE.fullmatch(value) is None
    ):
        raise PlaybookValidationError(
            f"invalid_{field}",
            f"{field} must be a lowercase snake_case ASCII code of 1 to "
            f"{max_length} characters",
        )
    return value


def validate_route_kind(value: object) -> str:
    """Validate the closed Synapse route-kind enum."""
    if not isinstance(value, str) or value not in ROUTE_KINDS:
        raise PlaybookValidationError(
            "invalid_route_kind",
            "route_kind must be one of: " + ", ".join(ROUTE_KINDS),
        )
    return value


def _validate_ref(field: str, value: object, *, max_length: int = 128) -> str:
    try:
        validated = validate_evidence_ref(value)
    except MemoryValidationError:
        validated = None
    if validated is None or len(validated) > max_length:
        raise PlaybookValidationError(
            f"invalid_{field}",
            f"{field} must be a 1 to {max_length} character opaque ASCII "
            "reference without URLs, '..' or '--'",
        )
    return validated


def validate_target_ref(value: object) -> str:
    return _validate_ref("target_ref", value)


def validate_evidence_ref_field(value: object) -> str:
    return _validate_ref("evidence_ref", value)


def validate_route_field(value: object) -> str | None:
    """Validate an optional single safe target field identifier."""
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or len(value) > _MAX_TARGET_FIELD_LENGTH
        or value.strip() != value
        or "--" in value
        or ".." in value
        or _TARGET_FIELD_RE.fullmatch(value) is None
    ):
        raise PlaybookValidationError(
            "invalid_target_field",
            "target_field must be a single safe ASCII identifier of 1 to 80 characters",
        )
    return value


def validate_sql_sha256(value: object) -> str | None:
    """Validate and lowercase-normalize an optional SQL SHA-256 digest."""
    if value is None:
        return None
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise PlaybookValidationError(
            "invalid_verified_sql_sha256",
            "verified_sql_sha256 must be a 64-character hex SHA-256 digest",
        )
    return value.lower()


def validate_graph_hash(value: object) -> str | None:
    """Validate and lowercase-normalize an optional Knowledge Graph hash."""
    if value is None:
        return None
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise PlaybookValidationError(
            "invalid_verified_graph_hash",
            "verified_graph_hash must be a 64-character hex digest",
        )
    return value.lower()


def parse_search_request(
    term: object = None,
    context: object = None,
    route_kind: object = None,
    max_rows: object = DEFAULT_SEARCH_LIMIT,
) -> PlaybookSearchRequest:
    """Validate structured playbook search filters before any I/O."""
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_SEARCH_LIMIT:
        raise PlaybookValidationError(
            "invalid_limit",
            f"max_rows must be an integer between 1 and {MAX_SEARCH_LIMIT}",
        )
    canonical_term = (
        None
        if term is None
        else validate_playbook_code("term", term, max_length=_MAX_ROUTE_CODE_LENGTH)
    )
    canonical_context = (
        None
        if context is None
        else validate_playbook_code(
            "context", context, max_length=_MAX_CONTEXT_CODE_LENGTH
        )
    )
    canonical_kind = None if route_kind is None else validate_route_kind(route_kind)
    return PlaybookSearchRequest(
        term=canonical_term,
        context=canonical_context,
        route_kind=canonical_kind,
        max_rows=max_rows,
    )


def _validate_status(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.isascii()
        or value not in ROUTE_STATUSES
    ):
        raise PlaybookValidationError(
            "invalid_status",
            "status must be one of: pending, confirmed, rejected",
        )
    return value


def _resolve_decision(value: object) -> str:
    if value is None:
        return AGENT_DECISION
    if not isinstance(value, str) or value not in (AGENT_DECISION, HUMAN_DECISION):
        raise PlaybookValidationError(
            "invalid_decided_by",
            "decided_by must be 'agent' or 'human'",
        )
    return value


def parse_record_request(
    route_key: object,
    term_code: object,
    context_code: object,
    route_kind: object,
    target_ref: object,
    evidence_ref: object,
    status: object = "pending",
    target_field: object = None,
    verified_sql_sha256: object = None,
    verified_graph_hash: object = None,
    decided_by: object = None,
) -> PlaybookRecordRequest:
    """Validate an append-only playbook route revision request."""
    canonical_route_key = validate_playbook_code("route_key", route_key)
    canonical_term_code = validate_playbook_code("term_code", term_code)
    canonical_context_code = validate_playbook_code(
        "context_code", context_code, max_length=_MAX_CONTEXT_CODE_LENGTH
    )
    canonical_kind = validate_route_kind(route_kind)
    canonical_target_ref = validate_target_ref(target_ref)
    canonical_evidence_ref = validate_evidence_ref_field(evidence_ref)
    canonical_target_field = validate_route_field(target_field)
    canonical_sql_sha = validate_sql_sha256(verified_sql_sha256)
    canonical_graph_hash = validate_graph_hash(verified_graph_hash)
    canonical_status = _validate_status(status)
    decision = AGENT_DECISION if decided_by is None else decided_by
    if not isinstance(decision, str) or decision not in (
        AGENT_DECISION,
        HUMAN_DECISION,
    ):
        raise PlaybookValidationError(
            "invalid_decided_by",
            "decided_by must be 'agent' or 'human'",
        )
    if canonical_status == "pending":
        if decision != AGENT_DECISION:
            raise PlaybookValidationError(
                "invalid_decided_by",
                "pending routes must be recorded with decided_by 'agent'",
            )
        canonical_decider = AGENT_DECISION
    else:
        if decision != HUMAN_DECISION:
            raise PlaybookValidationError(
                "invalid_decided_by",
                "confirmed or rejected routes require decided_by 'human'",
            )
        canonical_decider = HUMAN_DECISION
    return PlaybookRecordRequest(
        route_key=canonical_route_key,
        term_code=canonical_term_code,
        context_code=canonical_context_code,
        route_kind=canonical_kind,
        target_ref=canonical_target_ref,
        evidence_ref=canonical_evidence_ref,
        status=canonical_status,
        target_field=canonical_target_field,
        verified_sql_sha256=canonical_sql_sha,
        verified_graph_hash=canonical_graph_hash,
        decided_by=canonical_decider,
    )


def validate_record_request(request: object) -> PlaybookRecordRequest:
    """Validate an already-constructed record request against the contract."""
    if not isinstance(request, PlaybookRecordRequest):
        raise PlaybookValidationError(
            "invalid_request", "A playbook record request is required"
        )
    return parse_record_request(
        request.route_key,
        request.term_code,
        request.context_code,
        request.route_kind,
        request.target_ref,
        request.evidence_ref,
        request.status,
        request.target_field,
        request.verified_sql_sha256,
        request.verified_graph_hash,
        request.decided_by,
    )


def validate_search_request(request: object) -> PlaybookSearchRequest:
    """Validate an already-constructed search request against the contract."""
    if not isinstance(request, PlaybookSearchRequest):
        raise PlaybookValidationError(
            "invalid_request", "A playbook search request is required"
        )
    return parse_search_request(
        request.term, request.context, request.route_kind, request.max_rows
    )


def validate_stored_revision(
    data: Mapping[str, Any], *, require_confirmed: bool = False
) -> PlaybookRevision:
    """Validate one persisted revision mapping against the pure contract."""
    if not isinstance(data, Mapping):
        raise PlaybookValidationError("invalid_record", "Stored revision is invalid")
    route_key = validate_playbook_code("route_key", data.get("route_key"))
    revision_number = data.get("revision")
    if type(revision_number) is not int or revision_number < 1:
        raise PlaybookValidationError(
            "invalid_revision", "revision must be a positive integer"
        )
    status = _validate_status(data.get("status"))
    term_code = validate_playbook_code("term_code", data.get("term_code"))
    context_code = validate_playbook_code(
        "context_code",
        data.get("context_code"),
        max_length=_MAX_CONTEXT_CODE_LENGTH,
    )
    route_kind = validate_route_kind(data.get("route_kind"))
    target_ref = validate_target_ref(data.get("target_ref"))
    target_field = validate_route_field(data.get("target_field"))
    sql_sha = validate_sql_sha256(data.get("verified_sql_sha256"))
    graph_hash = validate_graph_hash(data.get("verified_graph_hash"))
    evidence_ref = validate_evidence_ref_field(data.get("evidence_ref"))
    decided_by = data.get("decided_by")
    if status == "pending":
        if decided_by != AGENT_DECISION:
            raise PlaybookValidationError(
                "invalid_decided_by",
                "pending routes must be recorded with decided_by 'agent'",
            )
    else:
        if decided_by != HUMAN_DECISION:
            raise PlaybookValidationError(
                "invalid_decided_by",
                "confirmed or rejected routes require decided_by 'human'",
            )
    recorded_at = data.get("recorded_at")
    if (
        not isinstance(recorded_at, str)
        or not recorded_at
        or not recorded_at.isascii()
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in recorded_at)
    ):
        raise PlaybookValidationError(
            "invalid_recorded_at", "recorded_at must be an ASCII ISO-8601 timestamp"
        )
    try:
        datetime.fromisoformat(recorded_at)
    except ValueError:
        raise PlaybookValidationError(
            "invalid_recorded_at", "recorded_at must be an ASCII ISO-8601 timestamp"
        ) from None
    if require_confirmed and status != "confirmed":
        raise PlaybookValidationError(
            "invalid_status",
            "Only human-confirmed revisions can be listed as routes",
        )
    return PlaybookRevision(
        route_key=route_key,
        revision=revision_number,
        status=status,
        term_code=term_code,
        context_code=context_code,
        route_kind=route_kind,
        target_ref=target_ref,
        target_field=target_field,
        verified_sql_sha256=sql_sha,
        verified_graph_hash=graph_hash,
        evidence_ref=evidence_ref,
        decided_by=decided_by,
        recorded_at=recorded_at,
    )


def revision_to_dict(revision: PlaybookRevision) -> dict[str, Any]:
    """Serialize one playbook revision to a plain JSON-compatible mapping."""
    return {
        "route_key": revision.route_key,
        "revision": revision.revision,
        "status": revision.status,
        "term_code": revision.term_code,
        "context_code": revision.context_code,
        "route_kind": revision.route_kind,
        "target_ref": revision.target_ref,
        "target_field": revision.target_field,
        "verified_sql_sha256": revision.verified_sql_sha256,
        "verified_graph_hash": revision.verified_graph_hash,
        "evidence_ref": revision.evidence_ref,
        "decided_by": revision.decided_by,
        "recorded_at": revision.recorded_at,
    }


def playbook_snapshot_status(
    verified_graph_hash: str | None, current_graph_hash: str | None
) -> str:
    """Compare a route's verified graph hash with the active graph hash."""
    if verified_graph_hash is None or current_graph_hash is None:
        return "unverified"
    if verified_graph_hash.strip().lower() == current_graph_hash.strip().lower():
        return "current"
    return "stale"


def current_graph_hash(environ: Mapping[str, str] | None = None) -> str | None:
    """Read the active graph hash read-only; any failure yields None."""
    try:
        db_path = graph_db_path(environ)
        if db_path is None:
            return None
        status = graph_status(db_path, demo_mode=False)
        if not isinstance(status, Mapping):
            return None
        value = status.get("graph_hash")
        if not isinstance(value, str):
            return None
        normalized = value.strip().lower()
        return normalized if _SHA256_RE.fullmatch(normalized) else None
    except Exception:
        return None


def route_matches(
    item: Mapping[str, Any],
    *,
    term: str | None,
    context: str | None,
    route_kind: str | None,
) -> bool:
    """Apply deterministic route filters, including target_field compact match."""
    if context is not None and item["context_code"] != context:
        return False
    if route_kind is not None and item["route_kind"] != route_kind:
        return False
    if term is not None:
        term_code = item["term_code"]
        matched = (
            term_code == term
            or term in term_code.split("_")
            or term_code.startswith(term)
        )
        if not matched:
            target_field = item.get("target_field")
            if isinstance(target_field, str):
                compact_term = term.replace("_", "")
                compact_field = re.sub(r"[^a-z0-9]+", "", target_field.lower())
                matched = bool(compact_term) and compact_term in compact_field
        if not matched:
            return False
    return True


_DEMO_RECORDED_AT = "2026-01-01T00:00:00+00:00"
_DEMO_ROUTE_DEFINITIONS = (
    (
        "material_id_column",
        "material_id",
        "catalog",
        "view_column",
        "synapse:view:IND.vListaMateriales_OH08",
        "Material_Id",
        "synapse:contract:sha256",
    ),
    (
        "plant_code_column",
        "plant_code",
        "catalog",
        "table_column",
        "synapse:table:IND.consolidadoMaterialesXLS",
        "Plant_Code",
        "synapse:material_master:10012345",
    ),
    (
        "oh08_table_lookup",
        "movement_type",
        "inventory",
        "table_lookup",
        "synapse:table:BW.ListaMateriales_OH08-1",
        None,
        "synapse:contract:sha256",
    ),
    (
        "stock_rule_domain_key",
        "stock_rule",
        "diagnostics",
        "domain_key",
        "kg:domain_key:stock_rule",
        None,
        "kg:view:IND.vStockRIM",
    ),
)


def demo_playbook_routes() -> tuple[dict[str, Any], ...]:
    """Return deterministic synthetic confirmed routes for --demo and tests."""
    routes = []
    for (
        route_key,
        term_code,
        context_code,
        route_kind,
        target_ref,
        target_field,
        evidence_ref,
    ) in _DEMO_ROUTE_DEFINITIONS:
        routes.append(
            {
                "route_key": route_key,
                "revision": 1,
                "status": "confirmed",
                "term_code": term_code,
                "context_code": context_code,
                "route_kind": route_kind,
                "target_ref": target_ref,
                "target_field": target_field,
                "verified_sql_sha256": None,
                "verified_graph_hash": None,
                "evidence_ref": evidence_ref,
                "decided_by": HUMAN_DECISION,
                "recorded_at": _DEMO_RECORDED_AT,
                "snapshot_status": "unverified",
                "stale": False,
                "demo": True,
            }
        )
    routes.sort(key=lambda item: item["route_key"])
    return tuple(routes)


def search_demo_playbook(request: PlaybookSearchRequest) -> dict[str, Any]:
    """Return deterministic synthetic confirmed playbook routes for --demo."""
    validated = validate_search_request(request)
    matched = [
        dict(item)
        for item in demo_playbook_routes()
        if route_matches(
            item,
            term=validated.term,
            context=validated.context,
            route_kind=validated.route_kind,
        )
    ]
    truncated = len(matched) > validated.max_rows
    return {
        "status": "ok" if matched else "no_matching_evidence",
        "items": matched[: validated.max_rows],
        "truncated": truncated,
        "demo": True,
    }

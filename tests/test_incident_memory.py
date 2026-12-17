"""Behavioral tests for the pure S4 incident-memory domain.

Zero filesystem, database, or network I/O is exercised here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from synapse_reader.contracts import (
    SYNAPSE_MEMORY_DB_ENV,
    SYNAPSE_MEMORY_WRITE_ENV,
    MemoryRevision,
    MemoryValidationError,
)
from synapse_reader.incident_memory import (
    DEFAULT_SEARCH_LIMIT,
    HUMAN_DECISION,
    INCIDENT_MEMORY_WARNING,
    MAX_SEARCH_LIMIT,
    RECORD_STATUSES,
    memory_db_path,
    memory_write_allowed,
    parse_record_request,
    parse_search_request,
    revision_to_dict,
    search_demo_memory,
    validate_case_id,
    validate_code,
    validate_evidence_ref,
)


def test_constants_expose_documented_domain_contract():
    assert HUMAN_DECISION == "human"
    assert RECORD_STATUSES == ("pending", "confirmed", "rejected")
    assert DEFAULT_SEARCH_LIMIT == 50
    assert MAX_SEARCH_LIMIT == 200
    assert "historical precedent only" in INCIDENT_MEMORY_WARNING
    assert "root cause" in INCIDENT_MEMORY_WARNING


def test_memory_write_allowed_requires_literal_one():
    assert memory_write_allowed({SYNAPSE_MEMORY_WRITE_ENV: "1"}) is True
    assert memory_write_allowed({SYNAPSE_MEMORY_WRITE_ENV: " 1 "}) is True


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {SYNAPSE_MEMORY_WRITE_ENV: ""},
        {SYNAPSE_MEMORY_WRITE_ENV: "0"},
        {SYNAPSE_MEMORY_WRITE_ENV: "2"},
        {SYNAPSE_MEMORY_WRITE_ENV: "01"},
        {SYNAPSE_MEMORY_WRITE_ENV: "true"},
        {SYNAPSE_MEMORY_WRITE_ENV: "TRUE"},
        {SYNAPSE_MEMORY_WRITE_ENV: " yes "},
        {SYNAPSE_MEMORY_WRITE_ENV: "on"},
        {SYNAPSE_MEMORY_WRITE_ENV: "false"},
        {SYNAPSE_MEMORY_WRITE_ENV: "enabled"},
        {SYNAPSE_MEMORY_WRITE_ENV: None},
        {SYNAPSE_MEMORY_WRITE_ENV: 1},
    ],
)
def test_memory_write_allowed_rejects_non_literal_or_non_string(environ):
    assert memory_write_allowed(environ) is False


def test_memory_db_path_returns_none_when_unset():
    assert memory_db_path({}) is None
    assert memory_db_path({SYNAPSE_MEMORY_DB_ENV: None}) is None


def test_memory_db_path_accepts_absolute_path(tmp_path):
    target = str(tmp_path / "incident_memory.db")
    resolved = memory_db_path({SYNAPSE_MEMORY_DB_ENV: target})
    assert resolved == Path(target)
    assert resolved.is_absolute()


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        ":memory:",
        " :memory: ",
        "FILE:memory.db",
        "file:C:/temp/memory.db",
        "relative.db",
        "relative/memory.db",
        "C:relative.db",
        "C:\\data\\..\\memory.db",
        "C:/data/../memory.db",
        "..\\memory.db",
        "../memory.db",
        "C:\\data\\memory\x00.db",
        "C:\\data\\memory\x1f.db",
        "C:\\data\\memory\x7f.db",
        "\\\\server\\share\\a.db",
        "//server/share/a.db",
        "\\\\?\\C:\\a.db",
        "\\\\.\\C:\\a.db",
        "//?/C:/a.db",
        "//./C:/a.db",
        "C:\\tmp\\a.db:stream",
        "C:/tmp/a.db:stream",
        "C:\\tmp\\a?.db",
        "C:\\tmp\\a#b.db",
    ],
)
def test_memory_db_path_rejects_unsafe_or_relative_values(raw):
    with pytest.raises(MemoryValidationError) as excinfo:
        memory_db_path({SYNAPSE_MEMORY_DB_ENV: raw})
    assert excinfo.value.code == "invalid_db_path"
    assert str(excinfo.value)


def test_validate_store_path_str_rejects_non_string_and_unsafe_values(tmp_path):
    from synapse_reader.incident_memory import validate_store_path_str

    for value in (None, 123, b"C:/a.db", Path("C:/a.db"), "", "   "):
        with pytest.raises(MemoryValidationError) as excinfo:
            validate_store_path_str(value)
        assert excinfo.value.code == "invalid_db_path"

    for value in (
        "\\\\server\\share\\a.db",
        "//server/share/a.db",
        "\\\\?\\C:\\a.db",
        "\\\\.\\C:\\a.db",
        "C:relative.db",
        "C:\\tmp\\a.db:stream",
        "C:\\tmp\\a?.db",
        "C:\\tmp\\a#b.db",
        "C:/tmp/../a.db",
        ":memory:",
        "file:C:/tmp/a.db",
    ):
        with pytest.raises(MemoryValidationError) as excinfo:
            validate_store_path_str(value)
        assert excinfo.value.code == "invalid_db_path"

    accepted = tmp_path / "memory.db"
    assert validate_store_path_str(str(accepted)) == accepted


def test_validate_code_accepts_lowercase_snake_case_codes():
    assert validate_code("component", "sap_material") == "sap_material"
    assert validate_code("cause_code", "leading_zero_mismatch_1") == (
        "leading_zero_mismatch_1"
    )
    assert validate_code("error_code", "a") == "a"
    assert validate_code("error_code", "a" * 40) == "a" * 40


@pytest.mark.parametrize(
    "value",
    [
        None,
        123,
        True,
        b"bytes",
        [],
        {},
        "",
        "Upper",
        "with space",
        "_leading",
        "trailing_",
        "double__underscore",
        "42",
        "1code",
        "dash-code",
        "dot.code",
        "semi;DROP TABLE x",
        "select * from users",
        "https://evil.example/x",
        "user@example.com",
        "caf\u00e9",
        "a" * 41,
    ],
)
def test_validate_code_rejects_free_text_sql_pii_urls_and_bad_shape(value):
    with pytest.raises(MemoryValidationError) as excinfo:
        validate_code("cause_code", value)
    assert excinfo.value.code == "invalid_cause_code"


def test_validate_case_id_accepts_structured_ids():
    assert validate_case_id("case_synapse_oh08_padding") == (
        "case_synapse_oh08_padding"
    )
    assert validate_case_id("SYNAPSE-OH08.1:v2") == "SYNAPSE-OH08.1:v2"
    assert validate_case_id("a") == "a"
    assert validate_case_id("A" * 64) == "A" * 64


@pytest.mark.parametrize(
    "value",
    [
        None,
        42,
        "",
        "_leading",
        "-leading",
        ".leading",
        "a_",
        "_a",
        "a:",
        "has space",
        "bad..id",
        "bad--id",
        "semi;DROP",
        "https://evil.example",
        "user@example.com",
        "caf\u00e9",
        "A" * 65,
    ],
)
def test_validate_case_id_rejects_unsafe_values(value):
    with pytest.raises(MemoryValidationError) as excinfo:
        validate_case_id(value)
    assert excinfo.value.code == "invalid_case_id"


def test_validate_evidence_ref_accepts_opaque_refs():
    assert validate_evidence_ref("kg:view:IND.vMB51") == "kg:view:IND.vMB51"
    assert validate_evidence_ref("synapse:oh08:2026-12-15") == (
        "synapse:oh08:2026-12-15"
    )
    assert validate_evidence_ref("a") == "a"
    assert validate_evidence_ref("A" * 128) == "A" * 128


@pytest.mark.parametrize(
    "value",
    [
        None,
        1,
        "",
        "has space",
        "https://evil.example/path",
        "ftp://host/file",
        "bad..ref",
        "bad--ref",
        "a::b",
        "a.",
        "semi;DROP",
        "user@example.com",
        "raw log line: 2026-12-15 ERROR",
        "caf\u00e9",
        "A" * 129,
    ],
)
def test_validate_evidence_ref_rejects_urls_spaces_pii_and_traversal(value):
    with pytest.raises(MemoryValidationError) as excinfo:
        validate_evidence_ref(value)
    assert excinfo.value.code == "invalid_evidence_ref"


def test_parse_search_request_defaults_and_optional_filters():
    default = parse_search_request()
    assert default.case_id is None
    assert default.component is None
    assert default.operation is None
    assert default.error_code is None
    assert default.include_history is False
    assert default.max_rows == DEFAULT_SEARCH_LIMIT

    filtered = parse_search_request(
        case_id="case_synapse_oh08_padding",
        component="sap_material",
        operation="material_master_lookup",
        error_code="missing_oh08_match",
        include_history=True,
        max_rows=MAX_SEARCH_LIMIT,
    )
    assert filtered.case_id == "case_synapse_oh08_padding"
    assert filtered.component == "sap_material"
    assert filtered.operation == "material_master_lookup"
    assert filtered.error_code == "missing_oh08_match"
    assert filtered.include_history is True
    assert filtered.max_rows == 200


@pytest.mark.parametrize("value", [1, 0, "true", "false", None, [], {}])
def test_parse_search_request_rejects_non_bool_include_history(value):
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_search_request(include_history=value)
    assert excinfo.value.code == "invalid_include_history"


@pytest.mark.parametrize("value", [True, False, 0, 201, -1, 1.5, "50", None])
def test_parse_search_request_rejects_invalid_max_rows(value):
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_search_request(max_rows=value)
    assert excinfo.value.code == "invalid_limit"


def test_parse_search_request_requires_case_id_for_history():
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_search_request(include_history=True)
    assert excinfo.value.code == "invalid_request"
    assert "case_id" in str(excinfo.value)

    with pytest.raises(MemoryValidationError) as excinfo:
        parse_search_request(include_history=True, case_id=None)
    assert excinfo.value.code == "invalid_request"


def test_parse_search_request_validates_optional_filters():
    cases = [
        ({"case_id": "bad..id"}, "invalid_case_id"),
        ({"component": "Bad Code"}, "invalid_component"),
        ({"operation": "DROP TABLE"}, "invalid_operation"),
        ({"error_code": "sql;injection"}, "invalid_error_code"),
    ]
    for kwargs, expected_code in cases:
        with pytest.raises(MemoryValidationError) as excinfo:
            parse_search_request(**kwargs)
        assert excinfo.value.code == expected_code


def test_parse_record_request_accepts_pending_without_decision_fields():
    request = parse_record_request(
        "case_synapse_oh08_padding",
        "pending",
        "sap_material",
        "material_master_lookup",
        "missing_oh08_match",
        "synapse:oh08:2026-12-15",
    )
    assert request.case_id == "case_synapse_oh08_padding"
    assert request.status == "pending"
    assert request.component == "sap_material"
    assert request.operation == "material_master_lookup"
    assert request.error_code == "missing_oh08_match"
    assert request.evidence_ref == "synapse:oh08:2026-12-15"
    assert request.cause_code is None
    assert request.resolution_code is None
    assert request.decided_by is None


@pytest.mark.parametrize("field", ["cause_code", "resolution_code", "decided_by"])
def test_parse_record_request_rejects_pending_with_decision_fields(field):
    values = {
        "cause_code": "leading_zero_mismatch",
        "resolution_code": "pad_material_id_18",
        "decided_by": "human",
    }
    kwargs = {field: values[field]}
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_record_request(
            "case_synapse_oh08_padding",
            "pending",
            "sap_material",
            "material_master_lookup",
            "missing_oh08_match",
            "synapse:oh08:2026-12-15",
            **kwargs,
        )
    assert excinfo.value.code == "invalid_pending_fields"


@pytest.mark.parametrize("status", ["confirmed", "rejected"])
def test_parse_record_request_accepts_human_decided_statuses(status):
    request = parse_record_request(
        "case_synapse_oh08_padding",
        status,
        "sap_material",
        "material_master_lookup",
        "missing_oh08_match",
        "kg:view:IND.vMB51",
        cause_code="leading_zero_mismatch",
        resolution_code="pad_material_id_18",
        decided_by="human",
    )
    assert request.status == status
    assert request.cause_code == "leading_zero_mismatch"
    assert request.resolution_code == "pad_material_id_18"
    assert request.decided_by == "human"


@pytest.mark.parametrize("status", ["confirmed", "rejected"])
@pytest.mark.parametrize("decided_by", [None, "", "agent", "ai", "auto", "HUMAN", "bot"])
def test_parse_record_request_rejects_non_human_decisions(status, decided_by):
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_record_request(
            "case_synapse_oh08_padding",
            status,
            "sap_material",
            "material_master_lookup",
            "missing_oh08_match",
            "kg:view:IND.vMB51",
            cause_code="leading_zero_mismatch",
            resolution_code="pad_material_id_18",
            decided_by=decided_by,
        )
    assert excinfo.value.code == "invalid_decided_by"


@pytest.mark.parametrize("status", ["confirmed", "rejected"])
@pytest.mark.parametrize("field", ["cause_code", "resolution_code"])
def test_parse_record_request_requires_structured_codes_for_decisions(status, field):
    kwargs = {
        "cause_code": "leading_zero_mismatch",
        "resolution_code": "pad_material_id_18",
        "decided_by": "human",
    }
    kwargs[field] = None
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_record_request(
            "case_synapse_oh08_padding",
            status,
            "sap_material",
            "material_master_lookup",
            "missing_oh08_match",
            "kg:view:IND.vMB51",
            **kwargs,
        )
    assert excinfo.value.code == f"invalid_{field}"


@pytest.mark.parametrize("status", [None, "", "approved", "CONFIRMED", "human", 1])
def test_parse_record_request_rejects_invalid_status(status):
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_record_request(
            "case_synapse_oh08_padding",
            status,
            "sap_material",
            "material_master_lookup",
            "missing_oh08_match",
            "kg:view:IND.vMB51",
        )
    assert excinfo.value.code == "invalid_status"


def test_parse_record_request_rejects_invalid_evidence_and_codes():
    with pytest.raises(MemoryValidationError) as excinfo:
        parse_record_request(
            "case_synapse_oh08_padding",
            "pending",
            "sap_material",
            "material_master_lookup",
            "missing_oh08_match",
            "https://evil.example/raw",
        )
    assert excinfo.value.code == "invalid_evidence_ref"

    with pytest.raises(MemoryValidationError) as excinfo:
        parse_record_request(
            "case_synapse_oh08_padding",
            "pending",
            "SAP Material",
            "material_master_lookup",
            "missing_oh08_match",
            "kg:view:IND.vMB51",
        )
    assert excinfo.value.code == "invalid_component"


def test_revision_to_dict_serializes_all_fields():
    revision = MemoryRevision(
        case_id="case_synapse_oh08_padding",
        revision=2,
        status="confirmed",
        component="sap_material",
        operation="material_master_lookup",
        error_code="missing_oh08_match",
        evidence_ref="synapse:oh08:2026-12-15",
        cause_code="leading_zero_mismatch",
        resolution_code="pad_material_id_18",
        decided_by="human",
        recorded_at="2026-12-15T10:00:00Z",
    )
    assert revision_to_dict(revision) == {
        "case_id": "case_synapse_oh08_padding",
        "revision": 2,
        "status": "confirmed",
        "component": "sap_material",
        "operation": "material_master_lookup",
        "error_code": "missing_oh08_match",
        "evidence_ref": "synapse:oh08:2026-12-15",
        "cause_code": "leading_zero_mismatch",
        "resolution_code": "pad_material_id_18",
        "decided_by": "human",
        "recorded_at": "2026-12-15T10:00:00Z",
    }


def test_search_demo_memory_lists_only_latest_confirmed_cases():
    result = search_demo_memory(parse_search_request())
    assert result["status"] == "ok"
    assert result["truncated"] is False
    assert result["history"] == []
    case_ids = [item["case_id"] for item in result["items"]]
    assert case_ids == [
        "case_synapse_oh08_padding",
        "case_synapse_rim_uom_conflict",
    ]
    for item in result["items"]:
        assert item["status"] == "confirmed"
        assert item["decided_by"] == HUMAN_DECISION
        assert item["cause_code"]
        assert item["resolution_code"]
    assert "case_synapse_label_expiry_rejected" not in case_ids

    oh08 = next(
        item
        for item in result["items"]
        if item["case_id"] == "case_synapse_oh08_padding"
    )
    assert oh08["revision"] == 2
    assert oh08["cause_code"] == "leading_zero_mismatch"


def test_search_demo_memory_filters_by_structured_fields():
    by_component = search_demo_memory(parse_search_request(component="rim_stock"))
    assert [item["case_id"] for item in by_component["items"]] == [
        "case_synapse_rim_uom_conflict"
    ]
    assert by_component["status"] == "ok"

    by_operation = search_demo_memory(
        parse_search_request(operation="material_master_lookup")
    )
    assert [item["case_id"] for item in by_operation["items"]] == [
        "case_synapse_oh08_padding"
    ]

    by_error = search_demo_memory(parse_search_request(error_code="mixed_base_uom"))
    assert [item["case_id"] for item in by_error["items"]] == [
        "case_synapse_rim_uom_conflict"
    ]

    by_case = search_demo_memory(
        parse_search_request(case_id="case_synapse_oh08_padding")
    )
    assert [item["case_id"] for item in by_case["items"]] == [
        "case_synapse_oh08_padding"
    ]

    missing = search_demo_memory(
        parse_search_request(case_id="case_synapse_unknown")
    )
    assert missing == {
        "status": "no_matching_evidence",
        "items": [],
        "history": [],
        "truncated": False,
    }


def test_search_demo_memory_rejected_latest_revision_hidden_from_items():
    rejected = search_demo_memory(
        parse_search_request(case_id="case_synapse_label_expiry_rejected")
    )
    assert rejected["status"] == "no_matching_evidence"
    assert rejected["items"] == []
    assert rejected["history"] == []

    history = search_demo_memory(
        parse_search_request(
            case_id="case_synapse_label_expiry_rejected",
            include_history=True,
        )
    )
    assert history["status"] == "ok"
    assert history["items"] == []
    assert [entry["revision"] for entry in history["history"]] == [1, 2]
    assert [entry["status"] for entry in history["history"]] == [
        "pending",
        "rejected",
    ]
    assert history["history"][1]["decided_by"] == HUMAN_DECISION


def test_search_demo_memory_history_returns_all_revisions_in_order():
    result = search_demo_memory(
        parse_search_request(
            case_id="case_synapse_oh08_padding",
            include_history=True,
        )
    )
    assert result["status"] == "ok"
    assert len(result["items"]) == 1
    assert result["items"][0]["revision"] == 2
    assert [entry["revision"] for entry in result["history"]] == [1, 2]
    assert [entry["status"] for entry in result["history"]] == [
        "pending",
        "confirmed",
    ]
    assert result["history"][0]["decided_by"] is None
    assert result["history"][1]["decided_by"] == HUMAN_DECISION


def test_search_demo_memory_reports_exact_truncation():
    truncated = search_demo_memory(parse_search_request(max_rows=1))
    assert truncated["status"] == "ok"
    assert truncated["truncated"] is True
    assert len(truncated["items"]) == 1

    exact = search_demo_memory(parse_search_request(max_rows=2))
    assert exact["truncated"] is False
    assert len(exact["items"]) == 2


def test_search_demo_memory_is_deterministic():
    request = parse_search_request(include_history=False)
    assert search_demo_memory(request) == search_demo_memory(request)


def test_search_demo_memory_history_caps_to_newest_200_ascending(monkeypatch):
    import synapse_reader.incident_memory as memory

    revisions = tuple(
        MemoryRevision(
            case_id="case_1",
            revision=index,
            status="pending",
            component="reader",
            operation="lookup",
            error_code="timeout",
            evidence_ref="ref_1",
            cause_code=None,
            resolution_code=None,
            decided_by=None,
            recorded_at="2026-01-01T00:00:00+00:00",
        )
        for index in range(1, 202)
    )
    monkeypatch.setattr(memory, "_DEMO_REVISIONS", revisions)
    result = memory.search_demo_memory(
        memory.parse_search_request(case_id="case_1", include_history=True)
    )
    assert result["truncated"] is True
    assert len(result["history"]) == 200
    assert [entry["revision"] for entry in result["history"]] == list(range(2, 202))

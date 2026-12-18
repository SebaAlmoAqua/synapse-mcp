"""Behavioral tests for the pure S7 local routing-playbook domain."""

from __future__ import annotations

from pathlib import Path

import pytest

from synapse_reader.contracts import (
    SYNAPSE_GRAPH_DB_ENV,
    SYNAPSE_PLAYBOOK_DB_ENV,
    SYNAPSE_PLAYBOOK_WRITE_ENV,
    PlaybookRecordRequest,
    PlaybookSearchRequest,
    PlaybookValidationError,
)
from synapse_reader.playbook import (
    AGENT_DECISION,
    DEFAULT_SEARCH_LIMIT,
    HUMAN_DECISION,
    MAX_SEARCH_LIMIT,
    PLAYBOOK_WARNING,
    ROUTE_KINDS,
    ROUTE_STATUSES,
    current_graph_hash,
    demo_playbook_routes,
    parse_record_request,
    parse_search_request,
    playbook_db_path,
    playbook_snapshot_status,
    playbook_write_allowed,
    revision_to_dict,
    search_demo_playbook,
    validate_graph_hash,
    validate_route_field,
    validate_route_kind,
    validate_sql_sha256,
)

SHA_A = "a" * 64
SHA_B = "b" * 64


def test_constants_expose_documented_domain_contract():
    assert HUMAN_DECISION == "human"
    assert AGENT_DECISION == "agent"
    assert ROUTE_STATUSES == ("pending", "confirmed", "rejected")
    assert DEFAULT_SEARCH_LIMIT == 50
    assert MAX_SEARCH_LIMIT == 200
    assert ROUTE_KINDS == (
        "view_column",
        "table_column",
        "catalog_object",
        "domain_key",
        "table_lookup",
    )
    assert "local" in PLAYBOOK_WARNING
    assert "never prove live Synapse state" in PLAYBOOK_WARNING
    assert "SQL execution" in PLAYBOOK_WARNING


def test_playbook_write_allowed_requires_literal_one():
    assert playbook_write_allowed({SYNAPSE_PLAYBOOK_WRITE_ENV: "1"}) is True
    assert playbook_write_allowed({SYNAPSE_PLAYBOOK_WRITE_ENV: " 1 "}) is True


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: ""},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: "0"},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: "true"},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: "TRUE"},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: " yes "},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: "on"},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: "enabled"},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: None},
        {SYNAPSE_PLAYBOOK_WRITE_ENV: 1},
    ],
)
def test_playbook_write_allowed_rejects_non_literal_or_non_string(environ):
    assert playbook_write_allowed(environ) is False


def test_playbook_db_path_returns_none_when_unset():
    assert playbook_db_path({}) is None
    assert playbook_db_path({SYNAPSE_PLAYBOOK_DB_ENV: None}) is None


def test_playbook_db_path_accepts_absolute_path(tmp_path):
    target = str(tmp_path / "playbook.db")
    resolved = playbook_db_path({SYNAPSE_PLAYBOOK_DB_ENV: target})
    assert resolved == Path(target)
    assert resolved.is_absolute()


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        ":memory:",
        "file:memory.db",
        "relative.db",
        "relative/playbook.db",
        "C:relative.db",
        "C:\\data\\..\\playbook.db",
        "\\\\server\\share\\a.db",
        "\\\\?\\C:\\a.db",
        "C:\\tmp\\a.db:stream",
        "C:\\tmp\\a?.db",
        "C:\\tmp\\a#b.db",
        "C:\\tmp\\a\x00.db",
    ],
)
def test_playbook_db_path_rejects_unsafe_or_relative_values(raw):
    with pytest.raises(PlaybookValidationError) as excinfo:
        playbook_db_path({SYNAPSE_PLAYBOOK_DB_ENV: raw})
    assert excinfo.value.code == "invalid_db_path"


@pytest.mark.parametrize(
    "field",
    ["route_key", "term_code", "context_code"],
)
def test_codes_accept_strict_lowercase_snake_case(field):
    kwargs = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
    }
    assert parse_search_request(term="material_id").term == "material_id"
    assert parse_search_request(context="catalog").context == "catalog"
    request = parse_record_request(
        **{
            **kwargs,
            "route_kind": "view_column",
            "target_ref": "synapse:view:IND.vMB51",
            "evidence_ref": "synapse:contract:sha256",
        }
    )
    assert getattr(request, field) == kwargs[field]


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
        "dash-code",
        "dot.code",
        "semi;DROP TABLE x",
        "select * from users",
        "https://evil.example/x",
        "user@example.com",
        "caf\u00e9",
        "a" * 65,
    ],
)
def test_record_codes_reject_bad_shape_free_text_sql_and_pii(value):
    for field in ("route_key", "term_code", "context_code"):
        kwargs = {
            "route_key": "material_id_column",
            "term_code": "material_id",
            "context_code": "catalog",
            "route_kind": "view_column",
            "target_ref": "synapse:view:IND.vMB51",
            "evidence_ref": "synapse:contract:sha256",
        }
        kwargs[field] = value
        with pytest.raises(PlaybookValidationError) as excinfo:
            parse_record_request(**kwargs)
        assert excinfo.value.code == f"invalid_{field}"


def test_context_code_length_is_bounded():
    base = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }
    assert (
        parse_record_request(context_code="c" * 40, **base).context_code
        == "c" * 40
    )
    with pytest.raises(PlaybookValidationError) as excinfo:
        parse_record_request(context_code="c" * 41, **base)
    assert excinfo.value.code == "invalid_context_code"
    with pytest.raises(PlaybookValidationError) as excinfo:
        parse_record_request(context_code="Upper", **base)
    assert excinfo.value.code == "invalid_context_code"


def test_route_kind_is_closed_synapse_enum():
    for kind in ROUTE_KINDS:
        assert validate_route_kind(kind) == kind
    for bad in (
        None,
        1,
        "",
        "form",
        "menu_node",
        "report_column",
        "shift_profile",
        "VIEW_COLUMN",
        "view_column ",
    ):
        with pytest.raises(PlaybookValidationError) as excinfo:
            validate_route_kind(bad)
        assert excinfo.value.code == "invalid_route_kind"
    with pytest.raises(PlaybookValidationError) as excinfo:
        parse_search_request(route_kind="menu_node")
    assert excinfo.value.code == "invalid_route_kind"


@pytest.mark.parametrize("field", ["target_ref", "evidence_ref"])
def test_refs_accept_opaque_refs(field):
    base = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }
    base[field] = "synapse:view:IND.vMB51"
    request = parse_record_request(**base)
    assert getattr(request, field) == "synapse:view:IND.vMB51"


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
def test_refs_reject_urls_spaces_pii_traversal_sql_and_long_values(value):
    for field in ("target_ref", "evidence_ref"):
        kwargs = {
            "route_key": "material_id_column",
            "term_code": "material_id",
            "context_code": "catalog",
            "route_kind": "view_column",
            "target_ref": "synapse:view:IND.vMB51",
            "evidence_ref": "synapse:contract:sha256",
        }
        kwargs[field] = value
        with pytest.raises(PlaybookValidationError) as excinfo:
            parse_record_request(**kwargs)
        assert excinfo.value.code == f"invalid_{field}"


def test_target_field_accepts_strict_single_identifiers():
    assert validate_route_field(None) is None
    for value in ("Material_Id", "OH08 1", "vStock-PT", "a", "A" * 80):
        assert validate_route_field(value) == value


@pytest.mark.parametrize(
    "value",
    [
        1,
        True,
        [],
        "",
        "   ",
        " leading",
        "trailing ",
        "a" * 81,
        "a;b",
        "a'b",
        'a"b',
        "[col]",
        "DROP TABLE x;",
        "x--comment",
        "a..b",
        "col = 1",
        "col/1",
        "col\n2",
        "caf\u00e9",
        "user@example.com",
    ],
)
def test_target_field_rejects_unsafe_and_non_single_identifier_values(value):
    with pytest.raises(PlaybookValidationError) as excinfo:
        validate_route_field(value)
    assert excinfo.value.code == "invalid_target_field"


def test_optional_hashes_are_lowercase_normalized_64_hex():
    assert validate_sql_sha256(None) is None
    assert validate_graph_hash(None) is None
    assert validate_sql_sha256("A" * 64) == SHA_A
    assert validate_graph_hash("B" * 64) == SHA_B
    assert validate_sql_sha256(SHA_A) == SHA_A
    for bad in ("", "a" * 63, "a" * 65, "g" * 64, " " + SHA_A, 123, True, b"a" * 64):
        with pytest.raises(PlaybookValidationError) as excinfo:
            validate_sql_sha256(bad)
        assert excinfo.value.code == "invalid_verified_sql_sha256"
        with pytest.raises(PlaybookValidationError) as excinfo:
            validate_graph_hash(bad)
        assert excinfo.value.code == "invalid_verified_graph_hash"


def test_parse_search_request_defaults_and_validation():
    default = parse_search_request()
    assert default.term is None
    assert default.context is None
    assert default.route_kind is None
    assert default.max_rows == DEFAULT_SEARCH_LIMIT
    assert default == PlaybookSearchRequest()

    filtered = parse_search_request(
        term="material", context="catalog", route_kind="table_lookup", max_rows=MAX_SEARCH_LIMIT
    )
    assert filtered == PlaybookSearchRequest(
        term="material", context="catalog", route_kind="table_lookup", max_rows=MAX_SEARCH_LIMIT
    )

    for field, value in (
        ("term", "Material"),
        ("term", "DROP TABLE"),
        ("context", "catalog-x"),
        ("context", "c" * 41),
        ("route_kind", "form"),
    ):
        kwargs = {field: value}
        with pytest.raises(PlaybookValidationError) as excinfo:
            parse_search_request(**kwargs)
        assert excinfo.value.code == f"invalid_{field}"

    for value in (True, False, 0, 201, -1, 1.5, "50", None):
        with pytest.raises(PlaybookValidationError) as excinfo:
            parse_search_request(max_rows=value)
        assert excinfo.value.code == "invalid_limit"


def test_parse_record_request_defaults_pending_to_agent():
    request = parse_record_request(
        "material_id_column",
        "material_id",
        "catalog",
        "view_column",
        "synapse:view:IND.vMB51",
        "synapse:contract:sha256",
    )
    assert isinstance(request, PlaybookRecordRequest)
    assert request.status == "pending"
    assert request.decided_by == AGENT_DECISION
    assert request.target_field is None
    assert request.verified_sql_sha256 is None
    assert request.verified_graph_hash is None


def test_record_status_and_decision_rules():
    base = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }
    assert parse_record_request(**base, decided_by="agent").decided_by == AGENT_DECISION
    for bad in ("human", "ai", "auto", "HUMAN", 1, True):
        with pytest.raises(PlaybookValidationError) as excinfo:
            parse_record_request(**base, status="pending", decided_by=bad)
        assert excinfo.value.code == "invalid_decided_by"

    for status in ("confirmed", "rejected"):
        ok = parse_record_request(
            **base,
            status=status,
            decided_by="human",
            target_field="Material_Id",
            verified_sql_sha256="A" * 64,
            verified_graph_hash="B" * 64,
        )
        assert ok.status == status
        assert ok.decided_by == HUMAN_DECISION
        assert ok.target_field == "Material_Id"
        assert ok.verified_sql_sha256 == SHA_A
        assert ok.verified_graph_hash == SHA_B
        for bad in (None, "", "agent", "ai", "auto", "HUMAN", "bot", 1, True):
            with pytest.raises(PlaybookValidationError) as excinfo:
                parse_record_request(**base, status=status, decided_by=bad)
            assert excinfo.value.code == "invalid_decided_by"

    for bad in (None, "", "approved", "CONFIRMED", "human", 1, True, "pending "):
        with pytest.raises(PlaybookValidationError) as excinfo:
            parse_record_request(**base, status=bad)
        assert excinfo.value.code == "invalid_status"


def test_record_validation_rejects_coerced_types():
    base = {
        "route_key": "material_id_column",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "evidence_ref": "synapse:contract:sha256",
    }
    for field, bad in (
        ("route_key", 1),
        ("term_code", None),
        ("context_code", True),
        ("route_kind", 1),
        ("target_ref", 1),
        ("evidence_ref", ["x"]),
        ("target_field", 1),
        ("verified_sql_sha256", 1),
        ("verified_graph_hash", True),
    ):
        with pytest.raises(PlaybookValidationError) as excinfo:
            parse_record_request(**{**base, field: bad})
        assert excinfo.value.code == f"invalid_{field}"


def test_revision_to_dict_serializes_all_fields():
    request = parse_record_request(
        "material_id_column",
        "material_id",
        "catalog",
        "view_column",
        "synapse:view:IND.vMB51",
        "synapse:contract:sha256",
        status="confirmed",
        decided_by="human",
        target_field="Material_Id",
        verified_sql_sha256=SHA_A,
        verified_graph_hash=SHA_B,
    )
    from synapse_reader.contracts import PlaybookRevision

    revision = PlaybookRevision(
        route_key=request.route_key,
        revision=2,
        status=request.status,
        term_code=request.term_code,
        context_code=request.context_code,
        route_kind=request.route_kind,
        target_ref=request.target_ref,
        target_field=request.target_field,
        verified_sql_sha256=request.verified_sql_sha256,
        verified_graph_hash=request.verified_graph_hash,
        evidence_ref=request.evidence_ref,
        decided_by=request.decided_by,
        recorded_at="2026-12-18T10:00:00+00:00",
    )
    assert revision_to_dict(revision) == {
        "route_key": "material_id_column",
        "revision": 2,
        "status": "confirmed",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "target_field": "Material_Id",
        "verified_sql_sha256": SHA_A,
        "verified_graph_hash": SHA_B,
        "evidence_ref": "synapse:contract:sha256",
        "decided_by": "human",
        "recorded_at": "2026-12-18T10:00:00+00:00",
    }


def test_snapshot_status_compares_verified_and_current_hashes():
    assert playbook_snapshot_status(None, SHA_A) == "unverified"
    assert playbook_snapshot_status(SHA_A, None) == "unverified"
    assert playbook_snapshot_status(None, None) == "unverified"
    assert playbook_snapshot_status(SHA_A, SHA_A) == "current"
    assert playbook_snapshot_status(SHA_A, "A" * 64) == "current"
    assert playbook_snapshot_status(SHA_A, SHA_B) == "stale"


def test_current_graph_hash_reads_readonly_and_never_raises(tmp_path, monkeypatch):
    import synapse_reader.playbook as playbook

    assert current_graph_hash({}) is None
    missing = tmp_path / "graph" / "current.json"
    assert current_graph_hash({SYNAPSE_GRAPH_DB_ENV: str(missing)}) is None
    assert not missing.parent.exists()

    calls = []

    class FakeGraphStatus:
        @staticmethod
        def status(db_path, *, demo_mode):
            calls.append((db_path, demo_mode))
            return {"graph_hash": SHA_A.upper()}

    monkeypatch.setattr(playbook, "graph_db_path", lambda env: tmp_path / "graph.sqlite")
    monkeypatch.setattr(playbook, "graph_status", FakeGraphStatus.status)
    assert current_graph_hash({}) == SHA_A

    def broken(db_path, *, demo_mode):
        raise RuntimeError("SECRET-C:\\private\\graph.sqlite")

    monkeypatch.setattr(playbook, "graph_status", broken)
    assert current_graph_hash({}) is None

    monkeypatch.setattr(
        playbook,
        "graph_status",
        lambda db_path, *, demo_mode: {"graph_hash": "not-a-hash"},
    )
    assert current_graph_hash({}) is None


def test_demo_playbook_routes_are_deterministic_confirmed_and_demo_marked():
    routes = demo_playbook_routes()
    assert routes
    assert [item["route_key"] for item in routes] == sorted(
        item["route_key"] for item in routes
    )
    for item in routes:
        assert item["status"] == "confirmed"
        assert item["decided_by"] == HUMAN_DECISION
        assert item["demo"] is True
        assert item["snapshot_status"] == "unverified"
        assert item["stale"] is False
        assert item["route_kind"] in ROUTE_KINDS
    assert demo_playbook_routes() == routes


def test_search_demo_playbook_filters_truncates_and_marks_demo():
    result = search_demo_playbook(parse_search_request())
    assert result["status"] == "ok"
    assert result["demo"] is True
    assert result["truncated"] is False
    assert result["items"] == [dict(item) for item in demo_playbook_routes()]

    by_context = search_demo_playbook(parse_search_request(context="catalog"))
    assert by_context["status"] == "ok"
    assert by_context["items"]
    assert all(item["context_code"] == "catalog" for item in by_context["items"])

    by_kind = search_demo_playbook(parse_search_request(route_kind="table_column"))
    assert by_kind["items"]
    assert all(item["route_kind"] == "table_column" for item in by_kind["items"])

    missing = search_demo_playbook(parse_search_request(term="nonexistent_term"))
    assert missing["status"] == "no_matching_evidence"
    assert missing["items"] == []
    assert missing["truncated"] is False

    truncated = search_demo_playbook(parse_search_request(max_rows=1))
    assert truncated["truncated"] is True
    assert len(truncated["items"]) == 1

"""Isolated behavioral tests for the append-only playbook ledger."""

from __future__ import annotations

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from synapse_reader.contracts import (
    PlaybookRecordRequest,
    PlaybookRevision,
    PlaybookSearchRequest,
    PlaybookStoreError,
    PlaybookValidationError,
)

SHA_A = "a" * 64
SHA_B = "b" * 64
PENDING = PlaybookRecordRequest(
    "material_id_column",
    "material_id",
    "catalog",
    "view_column",
    "synapse:view:IND.vMB51",
    "synapse:contract:sha256",
)
CONFIRMED = replace(PENDING, status="confirmed", decided_by="human")
EMPTY = {"status": "no_matching_evidence", "items": [], "truncated": False}


@pytest.fixture
def db(tmp_path):
    return tmp_path / "playbook_1" / "data.sqlite"


def test_missing_read_creates_nothing(db):
    from synapse_reader import playbook_sqlite

    assert playbook_sqlite.search_playbook_readonly(db, PlaybookSearchRequest()) == EMPTY
    assert not db.parent.exists()


def assert_unsafe(path, message="Unsafe playbook store path"):
    from synapse_reader import playbook_sqlite

    for func, args in (
        (playbook_sqlite.search_playbook_readonly, (PlaybookSearchRequest(),)),
        (playbook_sqlite.record_playbook_revision, (PENDING,)),
    ):
        with pytest.raises(PlaybookStoreError) as exc:
            func(path, *args)
        assert exc.value.code == "source_error"
        assert str(exc.value) == message


def test_rejected_paths(tmp_path):
    assert_unsafe(tmp_path, "Playbook store path is not a file")
    for path in (
        str(tmp_path),
        type(tmp_path)("relative"),
        tmp_path / ".." / "x",
        tmp_path / ":memory:",
        tmp_path / "file:test",
        tmp_path / "x\0y",
        tmp_path / "data.sqlite:stream",
        tmp_path / "a?b.sqlite",
        tmp_path / "a#b.sqlite",
        type(tmp_path)("C:relative.db"),
    ):
        assert_unsafe(path)


def test_unsafe_path_forms_rejected_before_any_filesystem_access(monkeypatch):
    def guard(*args, **kwargs):
        raise AssertionError("filesystem access on rejected path")

    monkeypatch.setattr(os, "lstat", guard)
    monkeypatch.setattr(Path, "lstat", guard)
    monkeypatch.setattr(Path, "is_symlink", guard)
    if hasattr(os.path, "isjunction"):
        monkeypatch.setattr(os.path, "isjunction", guard)

    rejected = (
        type(Path("C:/a.db"))("\\\\server\\share\\a.db"),
        type(Path("C:/a.db"))("//server/share/a.db"),
        type(Path("C:/a.db"))("\\\\?\\C:\\a.db"),
        type(Path("C:/a.db"))("C:relative.db"),
        type(Path("C:/a.db"))("C:\\tmp\\a.db:stream"),
        type(Path("C:/a.db"))("C:\\tmp\\a?.db"),
        type(Path("C:/a.db"))("C:\\tmp\\a#b.db"),
    )
    for path in rejected:
        assert_unsafe(path)


@pytest.mark.parametrize("target", [True, False])
def test_junction(tmp_path, db, monkeypatch, target):
    db.parent.mkdir()
    db.touch()
    blocked = db if target else tmp_path
    monkeypatch.setattr(os.path, "isjunction", lambda path: path == blocked, raising=False)
    assert_unsafe(db)


@pytest.mark.parametrize("target", [True, False])
def test_symlink(tmp_path, db, target):
    real = tmp_path / "real"
    real.mkdir()
    (real / "data.sqlite").touch()
    try:
        if target:
            db.parent.mkdir()
            db.symlink_to(real / db.name)
        else:
            db.parent.symlink_to(real, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Cannot create symlinks: {error.errno}")
    assert_unsafe(db)


@pytest.mark.parametrize(
    "request_value",
    [
        None,
        replace(PENDING, route_key="Material_Id"),
        replace(PENDING, route_key="a" * 65),
        replace(PENDING, term_code="material-id"),
        replace(PENDING, context_code="catalog.xml"),
        replace(PENDING, route_kind="form"),
        replace(PENDING, target_ref="https://evil.example/x"),
        replace(PENDING, target_ref="bad--ref"),
        replace(PENDING, evidence_ref="bad..ref"),
        replace(PENDING, target_field="DROP TABLE x;"),
        replace(PENDING, target_field="a'b"),
        replace(PENDING, verified_sql_sha256="zz"),
        replace(PENDING, verified_graph_hash="nothex"),
        replace(PENDING, decided_by="human"),
        replace(PENDING, status="invalid"),
        replace(CONFIRMED, decided_by="agent"),
        replace(CONFIRMED, decided_by=None),
        replace(CONFIRMED, status="pending", decided_by="human"),
        replace(CONFIRMED, verified_sql_sha256="A" * 63),
    ],
)
def test_invalid_write_before_disk(db, request_value):
    from synapse_reader import playbook_sqlite

    with pytest.raises(PlaybookValidationError):
        playbook_sqlite.record_playbook_revision(db, request_value)
    assert not db.parent.exists()


@pytest.mark.parametrize(
    "value",
    [
        None,
        PlaybookSearchRequest(term="Upper"),
        PlaybookSearchRequest(route_kind="form"),
        PlaybookSearchRequest(context="c" * 41),
        *[PlaybookSearchRequest(max_rows=n) for n in (0, 201, True, 1.5, "5", None)],
    ],
)
def test_invalid_search(db, value):
    from synapse_reader import playbook_sqlite

    with pytest.raises(PlaybookValidationError):
        playbook_sqlite.search_playbook_readonly(db, value)


def test_lifecycle_pending_confirmed_rejected_latest_wins(db):
    from synapse_reader import playbook_sqlite

    write = playbook_sqlite.record_playbook_revision
    read = playbook_sqlite.search_playbook_readonly

    first = write(db, PENDING)
    assert isinstance(first, PlaybookRevision)
    assert first.revision == 1
    assert first.decided_by == "agent"
    assert read(db, PlaybookSearchRequest()) == EMPTY

    second = write(db, CONFIRMED)
    assert second.revision == 2
    visible = read(db, PlaybookSearchRequest())
    assert visible["status"] == "ok"
    assert [item["revision"] for item in visible["items"]] == [2]
    assert visible["items"][0]["status"] == "confirmed"
    assert visible["items"][0]["decided_by"] == "human"
    assert visible["items"][0]["demo"] is False

    pending_again = write(db, PENDING)
    assert pending_again.revision == 3
    assert read(db, PlaybookSearchRequest()) == EMPTY

    confirmed_again = write(db, CONFIRMED)
    assert confirmed_again.revision == 4
    assert [item["revision"] for item in read(db, PlaybookSearchRequest())["items"]] == [4]

    rejected = write(db, replace(CONFIRMED, status="rejected"))
    assert rejected.revision == 5
    assert read(db, PlaybookSearchRequest()) == EMPTY
    assert list(db.parent.iterdir()) == [db]


def test_revision_allocates_per_route_key(db):
    from synapse_reader import playbook_sqlite

    write = playbook_sqlite.record_playbook_revision
    other = replace(PENDING, route_key="material_plant_column")
    assert write(db, PENDING).revision == 1
    assert write(db, other).revision == 1
    assert write(db, CONFIRMED).revision == 2
    assert write(db, replace(CONFIRMED, route_key="material_plant_column")).revision == 2


def test_filters_ordering_limit_truncation_and_term_matching(db):
    from synapse_reader import playbook_sqlite

    write = playbook_sqlite.record_playbook_revision
    read = playbook_sqlite.search_playbook_readonly
    routes = (
        ("material_id_column", "material_id", "catalog", "view_column", None),
        ("plant_code_column", "plant_code", "inventory", "table_column", "Plant_Code"),
        ("mb51_movement_table", "movement_type", "catalog", "table_lookup", None),
        ("stock_rule_key", "stock_rule", "diagnostics", "domain_key", "StockRuleKey"),
    )
    for route_key, term_code, context, kind, target_field in routes:
        write(
            db,
            replace(
                CONFIRMED,
                route_key=route_key,
                term_code=term_code,
                context_code=context,
                route_kind=kind,
                target_field=target_field,
            ),
        )

    all_items = read(db, PlaybookSearchRequest())
    assert [item["route_key"] for item in all_items["items"]] == sorted(
        route_key for route_key, *_ in routes
    )
    assert all_items["truncated"] is False

    limited = read(db, PlaybookSearchRequest(max_rows=2))
    assert limited["truncated"] is True
    assert len(limited["items"]) == 2
    assert [item["route_key"] for item in limited["items"]] == sorted(
        route_key for route_key, *_ in routes
    )[:2]

    exact_count = read(db, PlaybookSearchRequest(max_rows=4))
    assert exact_count["truncated"] is False

    # exact code
    assert [i["route_key"] for i in read(db, PlaybookSearchRequest(term="material_id"))["items"]] == [
        "material_id_column"
    ]
    # token inside snake_case
    assert "material_id_column" in [
        i["route_key"] for i in read(db, PlaybookSearchRequest(term="id"))["items"]
    ]
    # prefix
    assert "material_id_column" in [
        i["route_key"] for i in read(db, PlaybookSearchRequest(term="mat"))["items"]
    ]
    assert "plant_code_column" in [
        i["route_key"] for i in read(db, PlaybookSearchRequest(term="pl"))["items"]
    ]
    # compact match against target_field lowercase alnum
    compact = read(db, PlaybookSearchRequest(term="plant_code"))
    assert [i["route_key"] for i in compact["items"]] == ["plant_code_column"]
    assert [i["route_key"] for i in read(db, PlaybookSearchRequest(term="stock_rule_key"))["items"]] == [
        "stock_rule_key"
    ]
    assert [i["route_key"] for i in read(db, PlaybookSearchRequest(term="stockrulekey"))["items"]] == [
        "stock_rule_key"
    ]

    by_context = read(db, PlaybookSearchRequest(context="catalog"))
    assert {i["route_key"] for i in by_context["items"]} == {
        "material_id_column",
        "mb51_movement_table",
    }
    by_kind = read(db, PlaybookSearchRequest(route_kind="domain_key"))
    assert [i["route_key"] for i in by_kind["items"]] == ["stock_rule_key"]
    none = read(db, PlaybookSearchRequest(term="does_not_exist"))
    assert none == {
        "status": "no_matching_evidence",
        "items": [],
        "truncated": False,
    }


def test_snapshot_staleness_status_in_search(db):
    from synapse_reader import playbook_sqlite

    write = playbook_sqlite.record_playbook_revision
    read = playbook_sqlite.search_playbook_readonly
    write(db, replace(CONFIRMED, route_key="verified_current", verified_graph_hash=SHA_A))
    write(db, replace(CONFIRMED, route_key="verified_stale", verified_graph_hash=SHA_B))
    write(db, replace(CONFIRMED, route_key="unverified", verified_graph_hash=None))

    items = {i["route_key"]: i for i in read(db, PlaybookSearchRequest(), current_graph_hash=SHA_A)["items"]}
    assert items["verified_current"]["snapshot_status"] == "current"
    assert items["verified_current"]["stale"] is False
    assert items["verified_stale"]["snapshot_status"] == "stale"
    assert items["verified_stale"]["stale"] is True
    assert items["unverified"]["snapshot_status"] == "unverified"
    assert items["unverified"]["stale"] is False

    no_graph = {
        i["route_key"]: i
        for i in read(db, PlaybookSearchRequest(), current_graph_hash=None)["items"]
    }
    assert all(i["snapshot_status"] == "unverified" for i in no_graph.values())
    assert all(i["stale"] is False for i in no_graph.values())

    # uppercase current hash still compares case-insensitively
    upper = {
        i["route_key"]: i
        for i in read(db, PlaybookSearchRequest(), current_graph_hash="A" * 64)["items"]
    }
    assert upper["verified_current"]["snapshot_status"] == "current"


@pytest.mark.parametrize("content", [b"", b"not a database"])
def test_unreadable_store_is_redacted(db, content):
    from synapse_reader import playbook_sqlite

    db.parent.mkdir()
    db.write_bytes(content)
    with pytest.raises(PlaybookStoreError) as error:
        playbook_sqlite.search_playbook_readonly(db, PlaybookSearchRequest())
    assert error.value.code == "source_error"
    assert str(error.value) == "Playbook store is unreadable"
    assert str(db) not in str(error.value)
    assert db.read_bytes() == content


def test_database_guards_and_journal_mode(db):
    from synapse_reader import playbook_sqlite

    playbook_sqlite.record_playbook_revision(db, PENDING)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        for sql in (
            "UPDATE playbook_route_revisions SET status='pending'",
            "DELETE FROM playbook_route_revisions",
            "INSERT OR REPLACE INTO playbook_route_revisions "
            "SELECT * FROM playbook_route_revisions",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="playbook revisions are append-only"):
                con.execute(sql)
        for route_kind in ("form", "menu_node", "report_column"):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                con.execute(
                    """INSERT INTO playbook_route_revisions VALUES
                    ('route_2', 1, 'pending', 'term', 'ctx', ?, 'ref:1', NULL,
                     NULL, NULL, 'ev:1', 'agent', '2026-01-01T00:00:00+00:00')""",
                    (route_kind,),
                )
        for status, actor in (("confirmed", "agent"), ("pending", "human"), ("rejected", "")):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                con.execute(
                    """INSERT INTO playbook_route_revisions VALUES
                    ('route_2', 1, ?, 'term', 'ctx', 'view_column', 'ref:1', NULL,
                     NULL, NULL, 'ev:1', ?, '2026-01-01T00:00:00+00:00')""",
                    (status, actor),
                )
        for bad_sha in ("A" * 64, "a" * 63, "g" * 64):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                con.execute(
                    """INSERT INTO playbook_route_revisions VALUES
                    ('route_2', 1, 'pending', 'term', 'ctx', 'view_column', 'ref:1', NULL,
                     ?, NULL, 'ev:1', 'agent', '2026-01-01T00:00:00+00:00')""",
                    (bad_sha,),
                )


def test_schema_is_without_rowid_and_blocks_rowid_replace(db):
    from synapse_reader import playbook_sqlite

    playbook_sqlite.record_playbook_revision(db, PENDING)
    with closing(sqlite3.connect(db)) as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("SELECT rowid FROM playbook_route_revisions LIMIT 0")
        with pytest.raises(sqlite3.IntegrityError, match="playbook revisions are append-only"):
            con.execute(
                """REPLACE INTO playbook_route_revisions VALUES
                   ('material_id_column', 1, 'pending', 'material_id', 'catalog',
                    'view_column', 'synapse:view:IND.vMB51', NULL, NULL, NULL,
                    'synapse:contract:sha256', 'agent', '2026-01-01T00:00:00+00:00')"""
            )
        rows = con.execute(
            "SELECT route_key, revision FROM playbook_route_revisions"
        ).fetchall()
    assert rows == [("material_id_column", 1)]


def test_legacy_rowid_table_fails_closed(tmp_path):
    from synapse_reader import playbook_sqlite

    legacy = tmp_path / "legacy.sqlite"
    with closing(sqlite3.connect(legacy)) as con, con:
        con.executescript(
            """
            CREATE TABLE playbook_route_revisions (
                route_key TEXT NOT NULL,
                revision INTEGER NOT NULL,
                status TEXT NOT NULL,
                term_code TEXT NOT NULL,
                context_code TEXT NOT NULL,
                route_kind TEXT NOT NULL,
                target_ref TEXT NOT NULL,
                target_field TEXT,
                verified_sql_sha256 TEXT,
                verified_graph_hash TEXT,
                evidence_ref TEXT NOT NULL,
                decided_by TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (route_key, revision)
            );
            INSERT INTO playbook_route_revisions VALUES
                ('material_id_column', 1, 'confirmed', 'material_id', 'catalog',
                 'view_column', 'synapse:view:IND.vMB51', NULL, NULL, NULL,
                 'synapse:contract:sha256', 'human', '2026-01-01T00:00:00+00:00');
            """
        )
    for func, args in (
        (playbook_sqlite.search_playbook_readonly, (PlaybookSearchRequest(),)),
        (playbook_sqlite.record_playbook_revision, (CONFIRMED,)),
    ):
        with pytest.raises(PlaybookStoreError) as error:
            func(legacy, *args)
        assert error.value.code == "source_error"
        assert str(error.value) in {
            "Playbook store is unreadable",
            "Playbook store is unwritable",
        }
        assert str(tmp_path) not in str(error.value)
    with closing(sqlite3.connect(legacy)) as con:
        assert con.execute(
            "SELECT COUNT(*) FROM playbook_route_revisions"
        ).fetchone()[0] == 1


def test_non_json_storage_is_redacted(db):
    from synapse_reader import playbook_sqlite

    playbook_sqlite.record_playbook_revision(db, CONFIRMED)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute(
            """INSERT INTO playbook_route_revisions
            SELECT route_key, 2, status, term_code, context_code, route_kind,
                   X'00', target_field, verified_sql_sha256, verified_graph_hash,
                   evidence_ref, decided_by, recorded_at
            FROM playbook_route_revisions"""
        )
    with pytest.raises(PlaybookStoreError, match="Playbook store is unreadable"):
        playbook_sqlite.search_playbook_readonly(db, PlaybookSearchRequest())


@pytest.mark.parametrize(
    "overrides,leaked",
    [
        ({"evidence_ref": "C:/private/path"}, "private"),
        ({"decided_by": "ai"}, "ai"),
        ({"recorded_at": "not-a-timestamp"}, "not-a-timestamp"),
        ({"term_code": "Bad Code"}, "Bad Code"),
        ({"route_key": "a_"}, "a_"),
        ({"route_kind": "form"}, "form"),
        ({"target_ref": "bad--ref"}, "bad--ref"),
    ],
)
def test_tampered_latest_row_fails_closed_without_leaking(db, overrides, leaked):
    from synapse_reader import playbook_sqlite

    playbook_sqlite.record_playbook_revision(db, PENDING)
    row = {
        "route_key": "material_id_column",
        "revision": 2,
        "status": "confirmed",
        "term_code": "material_id",
        "context_code": "catalog",
        "route_kind": "view_column",
        "target_ref": "synapse:view:IND.vMB51",
        "target_field": None,
        "verified_sql_sha256": None,
        "verified_graph_hash": None,
        "evidence_ref": "synapse:contract:sha256",
        "decided_by": "human",
        "recorded_at": "2026-01-01T00:00:00+00:00",
    }
    row.update(overrides)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("PRAGMA ignore_check_constraints=ON")
        con.execute(
            """INSERT INTO playbook_route_revisions VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            tuple(row.values()),
        )
    with pytest.raises(PlaybookStoreError) as error:
        playbook_sqlite.search_playbook_readonly(db, PlaybookSearchRequest())
    assert error.value.code == "source_error"
    assert str(error.value) == "Playbook store is unreadable"
    assert leaked not in str(error.value)
    assert str(db) not in str(error.value)


def test_failed_append_releases_lock_and_preserves_history(db):
    from synapse_reader import playbook_sqlite

    first = playbook_sqlite.record_playbook_revision(db, PENDING)
    with closing(sqlite3.connect(db)) as con:
        con.execute(
            """CREATE TRIGGER fail_once BEFORE INSERT ON playbook_route_revisions
               BEGIN SELECT RAISE(ABORT, 'sensitive detail'); END"""
        )
    with pytest.raises(PlaybookStoreError) as error:
        playbook_sqlite.record_playbook_revision(db, CONFIRMED)
    assert "sensitive" not in str(error.value)
    with closing(sqlite3.connect(db)) as con:
        con.execute("DROP TRIGGER fail_once")
    second = playbook_sqlite.record_playbook_revision(db, CONFIRMED)
    assert second.revision == 2
    assert first.revision == 1
    assert [i["revision"] for i in playbook_sqlite.search_playbook_readonly(db, PlaybookSearchRequest())["items"]] == [2]


def test_recorded_with_custom_clock_is_utc_iso(db):
    from synapse_reader import playbook_sqlite

    stamp = datetime(2026, 1, 1, 3, tzinfo=timezone(timedelta(hours=3)))
    revision = playbook_sqlite.record_playbook_revision(
        db, CONFIRMED, now=lambda: stamp
    )
    assert revision.recorded_at == "2026-01-01T00:00:00+00:00"


def test_sequential_threaded_revision_allocation(db):
    from synapse_reader import playbook_sqlite

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = pool.map(
            lambda _: playbook_sqlite.record_playbook_revision(db, PENDING),
            range(12),
        )
        assert sorted(row.revision for row in rows) == list(range(1, 13))

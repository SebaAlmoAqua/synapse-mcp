"""Isolated behavioral tests for the incident revision ledger."""

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from synapse_reader.contracts import (
    MemoryRecordRequest, MemoryRevision, MemorySearchRequest, MemoryStoreError,
    MemoryValidationError,
)

PENDING = MemoryRecordRequest("case-1", "pending", "reader", "lookup", "timeout", "ref-1")
CONFIRMED = replace(PENDING, status="confirmed", cause_code="busy",
                    resolution_code="retry", decided_by="human")
EMPTY = dict(status="no_matching_evidence", items=[], history=[], truncated=False)


@pytest.fixture
def db(tmp_path):
    return tmp_path / "ledger_1" / "data.sqlite"


@pytest.fixture
def store():
    from synapse_reader import incident_memory_sqlite
    return incident_memory_sqlite


def test_missing_read_creates_nothing(db, store):
    assert store.search_memory_readonly(db, MemorySearchRequest()) == EMPTY
    assert store.load_confirmed_incident_hints(db) == ()
    assert not db.parent.exists()


def assert_unsafe(store, path, message="Unsafe memory store path"):
    for func, args in [(store.search_memory_readonly, (MemorySearchRequest(),)),
                       (store.record_memory_revision, (PENDING,)),
                       (store.load_confirmed_incident_hints, ())]:
        with pytest.raises(MemoryStoreError) as exc:
            func(path, *args)
        assert exc.value.code == "source_error"
        assert str(exc.value) == message


def test_rejected_paths(tmp_path, store):
    assert_unsafe(store, tmp_path, "Memory store path is not a file")
    for path in (str(tmp_path), type(tmp_path)("relative"), tmp_path / ".." / "x",
                 tmp_path / ":memory:", tmp_path / "file:test", tmp_path / "x\0y",
                 tmp_path / "data.sqlite:stream", tmp_path / "a?b.sqlite",
                 tmp_path / "a#b.sqlite", type(tmp_path)("C:relative.db")):
        assert_unsafe(store, path)


def test_unsafe_path_forms_rejected_before_any_filesystem_access(store, monkeypatch):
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
        type(Path("C:/a.db"))("\\\\.\\C:\\a.db"),
        type(Path("C:/a.db"))("//?/C:/a.db"),
        type(Path("C:/a.db"))("//./C:/a.db"),
        type(Path("C:/a.db"))("C:relative.db"),
        type(Path("C:/a.db"))("C:\\tmp\\a.db:stream"),
        type(Path("C:/a.db"))("C:\\tmp\\a?.db"),
        type(Path("C:/a.db"))("C:\\tmp\\a#b.db"),
    )
    for path in rejected:
        assert_unsafe(store, path)


@pytest.mark.parametrize("target", [True, False])
def test_junction(tmp_path, db, monkeypatch, store, target):
    db.parent.mkdir()
    db.touch()
    blocked = db if target else tmp_path
    monkeypatch.setattr(os.path, "isjunction", lambda path: path == blocked, raising=False)
    assert_unsafe(store, db)


@pytest.mark.parametrize("target", [True, False])
def test_symlink(tmp_path, db, store, target):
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
    assert_unsafe(store, db)


@pytest.mark.parametrize("request_value", [
    replace(PENDING, case_id="bad..id"), replace(PENDING, case_id="a" * 65),
    replace(PENDING, evidence_ref="bad--ref"), replace(PENDING, operation="Upper"),
    replace(CONFIRMED, cause_code="bad__code"), replace(PENDING, error_code="a" * 41),
    None, replace(PENDING, cause_code="busy"), replace(PENDING, decided_by="human"),
    replace(CONFIRMED, decided_by="ai"), replace(CONFIRMED, resolution_code=None),
    replace(CONFIRMED, status="invalid"), replace(PENDING, component="free text"),
    replace(PENDING, evidence_ref="select * from incidents"), replace(PENDING, case_id=""),
    replace(PENDING, component="42"), replace(PENDING, error_code="42"),
    replace(PENDING, operation="42"), replace(PENDING, case_id="a_"),
    replace(PENDING, evidence_ref="a::b"),
])
def test_invalid_write_before_disk(db, store, request_value):
    with pytest.raises(MemoryValidationError):
        store.record_memory_revision(db, request_value)
    assert not db.parent.exists()


@pytest.mark.parametrize("value", [None, MemorySearchRequest(include_history=True),
                                   *[MemorySearchRequest(max_rows=n) for n in (0, 201, True, 1.5)],
                                   MemorySearchRequest(component="42"),
                                   MemorySearchRequest(case_id="a_")])
def test_invalid_search(db, store, value):
    with pytest.raises(MemoryValidationError):
        store.search_memory_readonly(db, value)


def test_lifecycle(db, store):
    write = store.record_memory_revision
    read = store.search_memory_readonly
    search = MemorySearchRequest(case_id="case-1", include_history=True)
    first = write(db, PENDING)
    assert read(db, MemorySearchRequest()) == EMPTY
    second = write(db, CONFIRMED)
    assert isinstance(second, MemoryRevision)
    assert read(db, search)["items"] == [asdict(second)]
    assert store.load_confirmed_incident_hints(db) == (second,)
    third = write(db, replace(CONFIRMED, status="rejected"))
    assert [first.revision, second.revision, third.revision] == [1, 2, 3]
    assert read(db, search) == dict(status="ok", items=[], truncated=False,
                                    history=list(map(asdict, (first, second, third))))
    assert read(db, MemorySearchRequest()) == EMPTY
    assert store.load_confirmed_incident_hints(db) == ()
    assert list(db.parent.iterdir()) == [db]


def test_order_filters_and_limits(db, store):
    stamp = datetime(2026, 1, 1, 3, tzinfo=timezone(timedelta(hours=3)))
    for i in (2, 1, 3):
        store.record_memory_revision(db, replace(CONFIRMED, case_id=f"case-{i}"),
                                     now=lambda: stamp + timedelta(days=int(i == 3)))
    def read(**filters):
        return store.search_memory_readonly(db, MemorySearchRequest(**filters))

    result = read(max_rows=2)
    assert result["truncated"]
    assert [item["case_id"] for item in result["items"]] == ["case-3", "case-1"]
    assert result["items"][0]["recorded_at"] == "2026-01-02T00:00:00+00:00"
    assert not read(max_rows=3)["truncated"]
    assert len(read(case_id="case-1", component="reader", operation="lookup",
                    error_code="timeout")["items"]) == 1
    for field in ("case_id", "component", "operation", "error_code"):
        assert read(**{field: "absent"}) == EMPTY
    assert [r.case_id for r in store.load_confirmed_incident_hints(db, limit=1)] == ["case-3"]
    store.record_memory_revision(db, replace(PENDING, component="other"))
    assert read(case_id="case-1", component="reader") == EMPTY


@pytest.mark.parametrize("content", [b"", b"not a database"])
def test_unreadable(db, store, content):
    db.parent.mkdir()
    db.write_bytes(content)
    for func, args in [(store.search_memory_readonly, (MemorySearchRequest(),)),
                       (store.load_confirmed_incident_hints, ())]:
        with pytest.raises(MemoryStoreError) as error:
            func(db, *args)
        assert str(error.value) == "Incident memory store is unreadable"
        assert db.read_bytes() == content


def test_database_guards(db, store):
    store.record_memory_revision(db, PENDING)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        for sql in ("UPDATE incident_case_revisions SET status='pending'",
                    "DELETE FROM incident_case_revisions",
                    "INSERT OR REPLACE INTO incident_case_revisions SELECT * FROM incident_case_revisions"):
            with pytest.raises(sqlite3.IntegrityError, match="incident revisions are append-only"):
                con.execute(sql)
        for status, cause, resolution, actor in [("confirmed", "busy", "retry", "ai"),
                                                  ("confirmed", "busy", "retry", None),
                                                  ("pending", "busy", None, None)]:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                con.execute("""INSERT INTO incident_case_revisions VALUES
                    ('case-1', 2, ?, 'reader', 'lookup', 'timeout', 'ref', ?, ?, ?, 'now')""",
                            (status, cause, resolution, actor))


def test_history_cap(db, store):
    store.record_memory_revision(db, PENDING)
    with closing(sqlite3.connect(db)) as con, con:
        con.executemany("""INSERT INTO incident_case_revisions
            SELECT case_id, ?, status, component, operation, error_code, evidence_ref,
                   cause_code, resolution_code, decided_by, recorded_at
            FROM incident_case_revisions WHERE revision=1""", [(i,) for i in range(2, 202)])
    result = store.search_memory_readonly(db, MemorySearchRequest(case_id="case-1", include_history=True))
    assert result["truncated"] is True
    assert len(result["history"]) == 200
    assert [r["revision"] for r in result["history"]] == list(range(2, 202))


def test_concurrent_revision_allocation(db, store):
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = pool.map(lambda _: store.record_memory_revision(db, PENDING), range(12))
        assert sorted(row.revision for row in rows) == list(range(1, 13))


def test_non_json_storage_is_redacted(db, store):
    store.record_memory_revision(db, CONFIRMED)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("""INSERT INTO incident_case_revisions
            SELECT case_id, 2, status, component, operation, error_code, X'00',
                   cause_code, resolution_code, decided_by, recorded_at
            FROM incident_case_revisions""")
    with pytest.raises(MemoryStoreError, match="Incident memory store is unreadable"):
        store.search_memory_readonly(db, MemorySearchRequest())
    with pytest.raises(MemoryStoreError, match="Incident memory store is unreadable"):
        store.load_confirmed_incident_hints(db)


def test_failed_append_releases_lock_and_preserves_history(db, store):
    first = store.record_memory_revision(db, PENDING)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("""CREATE TRIGGER fail_once BEFORE INSERT ON incident_case_revisions
                       BEGIN SELECT RAISE(ABORT, 'sensitive detail'); END""")
    with pytest.raises(MemoryStoreError) as error:
        store.record_memory_revision(db, CONFIRMED)
    assert "sensitive" not in str(error.value)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("DROP TRIGGER fail_once")
    second = store.record_memory_revision(db, CONFIRMED)
    assert second.revision == 2
    search = MemorySearchRequest(case_id="case-1", include_history=True)
    assert store.search_memory_readonly(db, search)["history"] == [asdict(first), asdict(second)]


def test_store_schema_is_without_rowid_and_blocks_rowid_replace(db, store):
    store.record_memory_revision(db, PENDING)
    with closing(sqlite3.connect(db)) as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("SELECT rowid FROM incident_case_revisions LIMIT 0")
        with pytest.raises(sqlite3.IntegrityError, match="incident revisions are append-only"):
            con.execute(
                """REPLACE INTO incident_case_revisions VALUES
                   ('case-1', 1, 'pending', 'reader', 'lookup', 'timeout', 'ref-1',
                    NULL, NULL, NULL, '2026-01-01T00:00:00+00:00')"""
            )
        with pytest.raises(sqlite3.OperationalError):
            con.execute(
                """INSERT OR REPLACE INTO incident_case_revisions
                   (rowid, case_id, revision, status, component, operation, error_code,
                    evidence_ref, cause_code, resolution_code, decided_by, recorded_at)
                   VALUES (1, 'case-1', 2, 'pending', 'reader', 'lookup', 'timeout',
                           'ref-1', NULL, NULL, NULL, '2026-01-01T00:00:00+00:00')"""
            )
        rows = con.execute(
            "SELECT case_id, revision FROM incident_case_revisions"
        ).fetchall()
    assert rows == [("case-1", 1)]


def test_legacy_rowid_table_fails_closed(tmp_path, store):
    legacy = tmp_path / "legacy.sqlite"
    with closing(sqlite3.connect(legacy)) as con, con:
        con.executescript(
            """
            CREATE TABLE incident_case_revisions (
                case_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                status TEXT NOT NULL,
                component TEXT NOT NULL,
                operation TEXT NOT NULL,
                error_code TEXT NOT NULL,
                evidence_ref TEXT NOT NULL,
                cause_code TEXT,
                resolution_code TEXT,
                decided_by TEXT,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (case_id, revision)
            );
            INSERT INTO incident_case_revisions VALUES
                ('case-1', 1, 'confirmed', 'reader', 'lookup', 'timeout',
                 'ref-1', 'busy', 'retry', 'human', '2026-01-01T00:00:00+00:00');
            """
        )
    allowed_messages = {
        "Incident memory store is unreadable",
        "Incident memory store is unwritable",
    }
    for func, args in (
        (store.search_memory_readonly, (MemorySearchRequest(),)),
        (store.load_confirmed_incident_hints, ()),
        (store.record_memory_revision, (CONFIRMED,)),
    ):
        with pytest.raises(MemoryStoreError) as error:
            func(legacy, *args)
        assert error.value.code == "source_error"
        assert str(error.value) in allowed_messages
        assert str(tmp_path) not in str(error.value)
    with closing(sqlite3.connect(legacy)) as con:
        count = con.execute(
            "SELECT COUNT(*) FROM incident_case_revisions"
        ).fetchone()[0]
    assert count == 1


def _tamper_insert(db, values):
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("PRAGMA ignore_check_constraints=ON")
        con.execute(
            """INSERT INTO incident_case_revisions VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            values,
        )


@pytest.mark.parametrize(
    "overrides,leaked",
    [
        ({"evidence_ref": "C:/private/path"}, "private"),
        ({"decided_by": "ai"}, "ai"),
        ({"recorded_at": "not-a-timestamp"}, "not-a-timestamp"),
        ({"recorded_at": "2026-01-01T00:00:00Z\x07"}, "2026-01-01"),
        ({"component": "Bad Code"}, "Bad Code"),
        ({"case_id": "a_"}, "a_"),
    ],
)
def test_tampered_latest_row_fails_closed_without_leaking(db, store, overrides, leaked):
    store.record_memory_revision(db, PENDING)
    row = {
        "case_id": "case-1",
        "revision": 2,
        "status": "confirmed",
        "component": "reader",
        "operation": "lookup",
        "error_code": "timeout",
        "evidence_ref": "ref-1",
        "cause_code": "busy",
        "resolution_code": "retry",
        "decided_by": "human",
        "recorded_at": "2026-01-01T00:00:00+00:00",
    }
    row.update(overrides)
    _tamper_insert(db, tuple(row.values()))

    calls = (
        (store.search_memory_readonly, (MemorySearchRequest(),)),
        (store.load_confirmed_incident_hints, ()),
    )
    for func, args in calls:
        with pytest.raises(MemoryStoreError) as error:
            func(db, *args)
        assert error.value.code == "source_error"
        assert str(error.value) == "Incident memory store is unreadable"
        assert leaked not in str(error.value)
        assert str(db) not in str(error.value)

    if row["case_id"] == "case-1":
        with pytest.raises(MemoryStoreError) as error:
            store.search_memory_readonly(
                db, MemorySearchRequest(case_id="case-1", include_history=True)
            )
        assert str(error.value) == "Incident memory store is unreadable"


def test_tampered_history_row_fails_closed_without_leaking(db, store):
    store.record_memory_revision(db, PENDING)
    _tamper_insert(
        db,
        (
            "case-1", 2, "pending", "reader", "lookup", "timeout",
            "C:/private/path", None, None, None,
            "2026-01-01T00:00:00+00:00",
        ),
    )
    store.record_memory_revision(db, CONFIRMED)
    assert store.search_memory_readonly(db, MemorySearchRequest())["history"] == []
    assert len(store.load_confirmed_incident_hints(db)) == 1
    with pytest.raises(MemoryStoreError) as error:
        store.search_memory_readonly(
            db, MemorySearchRequest(case_id="case-1", include_history=True)
        )
    assert error.value.code == "source_error"
    assert str(error.value) == "Incident memory store is unreadable"
    assert "private" not in str(error.value)

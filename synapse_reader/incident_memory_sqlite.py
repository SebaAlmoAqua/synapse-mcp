"""Local append-only incident ledger. Searches never initialize storage."""

import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contracts import (
    MemoryRecordRequest, MemoryRevision, MemorySearchRequest, MemoryStoreError,
    MemoryValidationError,
)
from .incident_memory import (
    revision_to_dict, validate_record_request, validate_search_request,
    validate_stored_revision, validate_store_path_str,
)

_FIELDS = """case_id, revision, status, component, operation, error_code,
             evidence_ref, cause_code, resolution_code, decided_by, recorded_at"""
_FILTERS = ("case_id", "component", "operation", "error_code")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS incident_case_revisions (
    case_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'rejected')),
    component TEXT NOT NULL,
    operation TEXT NOT NULL,
    error_code TEXT NOT NULL,
    evidence_ref TEXT NOT NULL,
    cause_code TEXT,
    resolution_code TEXT,
    decided_by TEXT,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (case_id, revision),
    CHECK (
        (status = 'pending' AND cause_code IS NULL AND resolution_code IS NULL
            AND decided_by IS NULL)
        OR (status IN ('confirmed', 'rejected') AND cause_code IS NOT NULL
            AND resolution_code IS NOT NULL AND decided_by IS NOT NULL AND decided_by = 'human')
    )
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS incident_no_update BEFORE UPDATE ON incident_case_revisions
BEGIN SELECT RAISE(ABORT, 'incident revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS incident_no_delete BEFORE DELETE ON incident_case_revisions
BEGIN SELECT RAISE(ABORT, 'incident revisions are append-only'); END;
-- REPLACE can bypass delete triggers when recursive triggers are disabled.
CREATE TRIGGER IF NOT EXISTS incident_no_replace BEFORE INSERT ON incident_case_revisions
WHEN EXISTS (SELECT 1 FROM incident_case_revisions
             WHERE case_id = NEW.case_id AND revision = NEW.revision)
BEGIN SELECT RAISE(ABORT, 'incident revisions are append-only'); END;
CREATE INDEX IF NOT EXISTS incident_latest ON incident_case_revisions(case_id, revision DESC);
CREATE INDEX IF NOT EXISTS incident_filters
    ON incident_case_revisions(status, component, operation, error_code);
"""


def _unsafe_path() -> MemoryStoreError:
    return MemoryStoreError("source_error", "Unsafe memory store path")


def _validate_store_path(db_path: Path) -> bool:
    """Inspect ancestors before descendants, without resolving away links."""
    if not isinstance(db_path, Path):
        raise _unsafe_path()
    try:
        validate_store_path_str(str(db_path))
    except MemoryValidationError:
        raise _unsafe_path() from None
    isjunction = getattr(os.path, "isjunction", None)
    for path in (*reversed(db_path.parents), db_path):
        if path.is_symlink() or (isjunction and isjunction(path)):
            raise _unsafe_path()
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return False
        if path == db_path:
            if not stat.S_ISREG(mode):
                raise MemoryStoreError("source_error", "Memory store path is not a file")
        elif not stat.S_ISDIR(mode):
            raise _unsafe_path()
    return True


def _table_exists(db: sqlite3.Connection) -> bool:
    return db.execute(
        """SELECT 1 FROM sqlite_master WHERE type='table'
           AND name='incident_case_revisions'"""
    ).fetchone() is not None


def _require_without_rowid(db: sqlite3.Connection, message: str) -> None:
    try:
        db.execute("SELECT rowid FROM incident_case_revisions LIMIT 0")
    except sqlite3.OperationalError as error:
        if "no such column: rowid" in str(error):
            return
        raise
    raise MemoryStoreError("source_error", message)


def _revision_row(cursor: sqlite3.Cursor, values: tuple[Any, ...]) -> sqlite3.Row:
    # SQLite permits binary values in TEXT columns even with a valid schema.
    if any(isinstance(value, bytes) for value in values):
        raise MemoryStoreError("source_error", "Incident memory store is unreadable")
    return sqlite3.Row(cursor, values)


def _validated_revisions(
    rows: list[sqlite3.Row], *, require_confirmed: bool
) -> list[MemoryRevision]:
    revisions: list[MemoryRevision] = []
    for row in rows:
        try:
            revisions.append(
                validate_stored_revision(
                    dict(row), require_confirmed=require_confirmed
                )
            )
        except MemoryValidationError:
            raise MemoryStoreError(
                "source_error", "Incident memory store is unreadable"
            ) from None
    return revisions


@contextmanager
def _reader(db_path: Path) -> Iterator[sqlite3.Connection | None]:
    try:
        if not _validate_store_path(db_path):
            yield None
            return
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5.0)) as db:
            db.row_factory = _revision_row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if not _table_exists(db):
                raise MemoryStoreError("source_error", "Incident memory store is unreadable")
            _require_without_rowid(db, "Incident memory store is unreadable")
            yield db
    except (OSError, sqlite3.Error, UnicodeError):
        raise MemoryStoreError("source_error", "Incident memory store is unreadable") from None


def _latest(db: sqlite3.Connection, limit: int,
            request: MemorySearchRequest | None = None) -> list[sqlite3.Row]:
    filters = {key: getattr(request, key) for key in _FILTERS
               if request is not None and getattr(request, key) is not None}
    predicates = "".join(f" AND {key} = ?" for key in filters)
    return db.execute(f"""
        WITH latest AS (
            SELECT case_id, MAX(revision) AS revision
            FROM incident_case_revisions GROUP BY case_id
        )
        SELECT {_FIELDS} FROM incident_case_revisions JOIN latest USING (case_id, revision)
        WHERE status = 'confirmed' {predicates}
        ORDER BY recorded_at DESC, case_id ASC LIMIT ?
    """, (*filters.values(), limit)).fetchall()


def search_memory_readonly(db_path: Path, request: MemorySearchRequest) -> dict[str, Any]:
    validate_search_request(request)
    with _reader(db_path) as db:
        latest: list[MemoryRevision] = []
        history: list[MemoryRevision] = []
        history_truncated = False
        if db:
            latest = _validated_revisions(
                _latest(db, request.max_rows + 1, request), require_confirmed=True
            )
            if request.include_history:
                raw_history = _validated_revisions(
                    db.execute(f"""
                        SELECT {_FIELDS} FROM incident_case_revisions
                        WHERE case_id = ? ORDER BY revision DESC LIMIT 201
                    """, (request.case_id,)).fetchall(),
                    require_confirmed=False,
                )
                history_truncated = len(raw_history) > 200
                history = list(reversed(raw_history[:200]))
        return {
            "status": "ok" if latest or history else "no_matching_evidence",
            "items": [revision_to_dict(row) for row in latest[:request.max_rows]],
            "history": [revision_to_dict(row) for row in history],
            "truncated": len(latest) > request.max_rows or history_truncated,
        }


def load_confirmed_incident_hints(db_path: Path, *, limit: int = 500) -> tuple[MemoryRevision, ...]:
    if type(limit) is not int or not 1 <= limit <= 2**63 - 1:
        raise MemoryValidationError()
    with _reader(db_path) as db:
        if not db:
            return ()
        return tuple(_validated_revisions(_latest(db, limit), require_confirmed=True))


def record_memory_revision(
    db_path: Path, request: MemoryRecordRequest, *, now: Callable[[], datetime] | None = None,
) -> MemoryRevision:
    validate_record_request(request)
    try:
        _validate_store_path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        _validate_store_path(db_path)
        with closing(sqlite3.connect(db_path, isolation_level=None, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            if _table_exists(db):
                _require_without_rowid(db, "Incident memory store is unwritable")
            db.executescript(_SCHEMA)
            with db:
                db.execute("BEGIN IMMEDIATE")
                revision = db.execute("""
                    SELECT COALESCE(MAX(revision), 0) + 1 FROM incident_case_revisions
                    WHERE case_id = ?
                """, (request.case_id,)).fetchone()[0]
                timestamp = (now() if now else datetime.now(timezone.utc)).astimezone(timezone.utc)
                row = MemoryRevision(
                    request.case_id, revision, request.status, request.component, request.operation,
                    request.error_code, request.evidence_ref, request.cause_code,
                    request.resolution_code, request.decided_by, timestamp.isoformat(),
                )
                db.execute(f"""INSERT INTO incident_case_revisions ({_FIELDS})
                               VALUES (:case_id, :revision, :status, :component, :operation,
                                       :error_code, :evidence_ref, :cause_code, :resolution_code,
                                       :decided_by, :recorded_at)""", vars(row))
            return row
    except (OSError, sqlite3.Error, UnicodeError):
        raise MemoryStoreError("source_error", "Incident memory store is unwritable") from None

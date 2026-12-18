"""Local append-only playbook ledger. Searches never initialize storage."""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contracts import (
    MemoryValidationError,
    PlaybookRecordRequest,
    PlaybookRevision,
    PlaybookSearchRequest,
    PlaybookStoreError,
    PlaybookValidationError,
)
from .incident_memory import validate_store_path_str
from .playbook import (
    playbook_snapshot_status,
    revision_to_dict,
    route_matches,
    validate_record_request,
    validate_search_request,
    validate_stored_revision,
)

_FIELDS = """route_key, revision, status, term_code, context_code, route_kind,
             target_ref, target_field, verified_sql_sha256, verified_graph_hash,
             evidence_ref, decided_by, recorded_at"""
_SCHEMA = """
CREATE TABLE IF NOT EXISTS playbook_route_revisions (
    route_key TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'rejected')),
    term_code TEXT NOT NULL,
    context_code TEXT NOT NULL,
    route_kind TEXT NOT NULL CHECK (
        route_kind IN (
            'view_column', 'table_column', 'catalog_object', 'domain_key',
            'table_lookup'
        )
    ),
    target_ref TEXT NOT NULL,
    target_field TEXT,
    verified_sql_sha256 TEXT,
    verified_graph_hash TEXT,
    evidence_ref TEXT NOT NULL,
    decided_by TEXT NOT NULL CHECK (decided_by IN ('agent', 'human')),
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (route_key, revision),
    CHECK (
        (status = 'pending' AND decided_by = 'agent')
        OR (status IN ('confirmed', 'rejected') AND decided_by = 'human')
    ),
    CHECK (
        verified_sql_sha256 IS NULL
        OR (length(verified_sql_sha256) = 64
            AND verified_sql_sha256 NOT GLOB '*[^0-9a-f]*')
    ),
    CHECK (
        verified_graph_hash IS NULL
        OR (length(verified_graph_hash) = 64
            AND verified_graph_hash NOT GLOB '*[^0-9a-f]*')
    )
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS playbook_no_update BEFORE UPDATE ON playbook_route_revisions
BEGIN SELECT RAISE(ABORT, 'playbook revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS playbook_no_delete BEFORE DELETE ON playbook_route_revisions
BEGIN SELECT RAISE(ABORT, 'playbook revisions are append-only'); END;
-- REPLACE can bypass delete triggers when recursive triggers are disabled.
CREATE TRIGGER IF NOT EXISTS playbook_no_replace BEFORE INSERT ON playbook_route_revisions
WHEN EXISTS (SELECT 1 FROM playbook_route_revisions
             WHERE route_key = NEW.route_key AND revision = NEW.revision)
BEGIN SELECT RAISE(ABORT, 'playbook revisions are append-only'); END;
CREATE INDEX IF NOT EXISTS playbook_latest
    ON playbook_route_revisions(route_key, revision DESC);
CREATE INDEX IF NOT EXISTS playbook_filters
    ON playbook_route_revisions(status, context_code, route_kind);
"""


def _unsafe_path() -> PlaybookStoreError:
    return PlaybookStoreError("source_error", "Unsafe playbook store path")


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
                raise PlaybookStoreError(
                    "source_error", "Playbook store path is not a file"
                )
        elif not stat.S_ISDIR(mode):
            raise _unsafe_path()
    return True


def _table_exists(db: sqlite3.Connection) -> bool:
    return db.execute(
        """SELECT 1 FROM sqlite_master WHERE type='table'
           AND name='playbook_route_revisions'"""
    ).fetchone() is not None


def _require_without_rowid(db: sqlite3.Connection, message: str) -> None:
    try:
        db.execute("SELECT rowid FROM playbook_route_revisions LIMIT 0")
    except sqlite3.OperationalError as error:
        if "no such column: rowid" in str(error):
            return
        raise
    raise PlaybookStoreError("source_error", message)


def _revision_row(cursor: sqlite3.Cursor, values: tuple[Any, ...]) -> sqlite3.Row:
    # SQLite permits binary values in TEXT columns even with a valid schema.
    if any(isinstance(value, bytes) for value in values):
        raise PlaybookStoreError("source_error", "Playbook store is unreadable")
    return sqlite3.Row(cursor, values)


def _validated_revisions(
    rows: list[sqlite3.Row], *, require_confirmed: bool
) -> list[PlaybookRevision]:
    revisions: list[PlaybookRevision] = []
    for row in rows:
        try:
            revisions.append(
                validate_stored_revision(
                    dict(row), require_confirmed=require_confirmed
                )
            )
        except PlaybookValidationError:
            raise PlaybookStoreError(
                "source_error", "Playbook store is unreadable"
            ) from None
    return revisions


@contextmanager
def _reader(db_path: Path) -> Iterator[sqlite3.Connection | None]:
    try:
        if not _validate_store_path(db_path):
            yield None
            return
        with closing(
            sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5.0)
        ) as db:
            db.row_factory = _revision_row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if not _table_exists(db):
                raise PlaybookStoreError(
                    "source_error", "Playbook store is unreadable"
                )
            _require_without_rowid(db, "Playbook store is unreadable")
            yield db
    except (OSError, sqlite3.Error, UnicodeError):
        raise PlaybookStoreError(
            "source_error", "Playbook store is unreadable"
        ) from None


def _latest_confirmed(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute(
        f"""
        WITH latest AS (
            SELECT route_key, MAX(revision) AS revision
            FROM playbook_route_revisions GROUP BY route_key
        )
        SELECT {_FIELDS} FROM playbook_route_revisions
        JOIN latest USING (route_key, revision)
        WHERE status = 'confirmed'
        ORDER BY route_key ASC
        """
    ).fetchall()


def search_playbook_readonly(
    db_path: Path,
    request: PlaybookSearchRequest,
    *,
    current_graph_hash: str | None = None,
) -> dict[str, Any]:
    """Search latest human-confirmed routes without creating the store."""
    validated = validate_search_request(request)
    with _reader(db_path) as db:
        revisions: list[PlaybookRevision] = []
        if db is not None:
            revisions = _validated_revisions(
                _latest_confirmed(db), require_confirmed=True
            )
    matched: list[dict[str, Any]] = []
    for revision in revisions:
        item = revision_to_dict(revision)
        snapshot_status = playbook_snapshot_status(
            revision.verified_graph_hash, current_graph_hash
        )
        item["snapshot_status"] = snapshot_status
        item["stale"] = snapshot_status == "stale"
        item["demo"] = False
        if route_matches(
            item,
            term=validated.term,
            context=validated.context,
            route_kind=validated.route_kind,
        ):
            matched.append(item)
    truncated = len(matched) > validated.max_rows
    return {
        "status": "ok" if matched else "no_matching_evidence",
        "items": matched[: validated.max_rows],
        "truncated": truncated,
    }


def record_playbook_revision(
    db_path: Path,
    request: PlaybookRecordRequest,
    *,
    now: Callable[[], datetime] | None = None,
) -> PlaybookRevision:
    """Append one validated playbook route revision with atomic numbering."""
    validated = validate_record_request(request)
    try:
        _validate_store_path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        _validate_store_path(db_path)
        with closing(
            sqlite3.connect(db_path, isolation_level=None, timeout=5.0)
        ) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            if _table_exists(db):
                _require_without_rowid(db, "Playbook store is unwritable")
            db.executescript(_SCHEMA)
            with db:
                db.execute("BEGIN IMMEDIATE")
                revision = db.execute(
                    """
                    SELECT COALESCE(MAX(revision), 0) + 1
                    FROM playbook_route_revisions WHERE route_key = ?
                    """,
                    (validated.route_key,),
                ).fetchone()[0]
                timestamp = (
                    now() if now else datetime.now(timezone.utc)
                ).astimezone(timezone.utc)
                row = PlaybookRevision(
                    route_key=validated.route_key,
                    revision=revision,
                    status=validated.status,
                    term_code=validated.term_code,
                    context_code=validated.context_code,
                    route_kind=validated.route_kind,
                    target_ref=validated.target_ref,
                    target_field=validated.target_field,
                    verified_sql_sha256=validated.verified_sql_sha256,
                    verified_graph_hash=validated.verified_graph_hash,
                    evidence_ref=validated.evidence_ref,
                    decided_by=validated.decided_by,
                    recorded_at=timestamp.isoformat(),
                )
                db.execute(
                    f"""INSERT INTO playbook_route_revisions ({_FIELDS})
                        VALUES (:route_key, :revision, :status, :term_code,
                                :context_code, :route_kind, :target_ref,
                                :target_field, :verified_sql_sha256,
                                :verified_graph_hash, :evidence_ref,
                                :decided_by, :recorded_at)""",
                    vars(row),
                )
            return row
    except (OSError, sqlite3.Error, UnicodeError):
        raise PlaybookStoreError(
            "source_error", "Playbook store is unwritable"
        ) from None

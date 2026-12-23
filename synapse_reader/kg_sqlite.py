"""Windows-safe immutable-generation SQLite storage for the Knowledge Graph."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from .contracts import GraphStoreError, GraphValidationError
from .kg_model import (
    GraphEdge,
    GraphNode,
    GraphSnapshotMeta,
    ObjectField,
    READABLE_SCHEMA_VERSIONS,
    canonical_object_fields,
    graph_db_path,
    validate_graph_path_str,
)

MAX_MANIFEST_BYTES = 64 * 1024
_BASE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_PUBLISH_LOCK_NAME = ".synapse-graph-publish.lock"
_LOCK_RETRY_SECONDS = 0.05
_LOCK_TIMEOUT_SECONDS = 30.0
_LOCK_STALE_SECONDS = 300.0
_DB_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.sqlite$")
_REQUIRED_TABLES = frozenset({"kg_meta", "kg_nodes", "kg_edges", "kg_nodes_fts"})
_FIELD_TABLES = frozenset({"kg_object_fields", "kg_object_fields_fts"})

_SCHEMA = """
CREATE TABLE kg_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE kg_nodes (
    node_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    schema_name TEXT,
    summary TEXT NOT NULL,
    attributes_json TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE kg_edges (
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    confidence TEXT NOT NULL,
    detail TEXT NOT NULL,
    PRIMARY KEY (source_id, target_id, kind)
) WITHOUT ROWID;
CREATE VIRTUAL TABLE kg_nodes_fts USING fts5(
    node_id UNINDEXED, kind UNINDEXED, name, schema_name, summary
);
CREATE TABLE kg_object_fields (
    node_id TEXT NOT NULL,
    field_name TEXT NOT NULL,
    field_source TEXT NOT NULL,
    search_text TEXT NOT NULL,
    PRIMARY KEY (node_id, field_name)
) WITHOUT ROWID;
CREATE VIRTUAL TABLE kg_object_fields_fts USING fts5(
    node_id UNINDEXED, field_name, field_source UNINDEXED, search_text,
    tokenize='unicode61 remove_diacritics 2'
);
CREATE INDEX kg_nodes_kind_name ON kg_nodes(kind, name);
CREATE INDEX kg_nodes_schema_kind ON kg_nodes(schema_name, kind);
CREATE INDEX kg_edges_target_kind ON kg_edges(target_id, kind);
CREATE INDEX kg_edges_source_kind ON kg_edges(source_id, kind);
CREATE INDEX kg_object_fields_source ON kg_object_fields(field_source);
"""


def _validate_path_tree(path: Path, *, message: str, expect: str = "any") -> bool:
    """Validate a path string and inspect existing components without resolving links."""
    if not isinstance(path, Path):
        raise GraphStoreError("source_error", message)
    try:
        validate_graph_path_str(str(path))
    except GraphValidationError:
        raise GraphStoreError("source_error", message) from None
    isjunction = getattr(os.path, "isjunction", None)
    try:
        for component in (*reversed(path.parents), path):
            if component.is_symlink() or (
                isjunction is not None and isjunction(component)
            ):
                raise GraphStoreError("source_error", message)
            try:
                mode = component.lstat().st_mode
            except FileNotFoundError:
                return False
            if component == path:
                if expect == "dir" and not stat.S_ISDIR(mode):
                    raise GraphStoreError("source_error", message)
                if expect == "file" and not stat.S_ISREG(mode):
                    raise GraphStoreError("source_error", message)
                if expect == "any" and not (
                    stat.S_ISREG(mode) or stat.S_ISDIR(mode)
                ):
                    raise GraphStoreError("source_error", message)
            elif not stat.S_ISDIR(mode):
                raise GraphStoreError("source_error", message)
    except OSError:
        raise GraphStoreError("source_error", message) from None
    return True


def _sidecars(path: Path) -> tuple[Path, ...]:
    return tuple(
        path.with_name(path.name + suffix)
        for suffix in ("", "-journal", "-wal", "-shm")
    )


def _cleanup(paths: Sequence[Path]) -> None:
    for path in paths:
        try:
            path.unlink()
        except OSError:
            pass


# ponytail: quick_check enforced on write only; add read-side check if corruption budget requires it
def _quick_check_database(connection: sqlite3.Connection) -> list[tuple[str, ...]]:
    """Run PRAGMA quick_check before publishing a temp snapshot."""
    rows = [tuple(row) for row in connection.execute("PRAGMA quick_check").fetchall()]
    if rows != [("ok",)]:
        raise GraphStoreError("source_error", "Knowledge graph store is unwritable")
    return rows


def _replace_atomically(src: Path, dst: Path, retries: int = 5) -> None:
    """Retry os.replace on transient Windows PermissionError locks."""
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= retries:
                raise
            time.sleep(0.05 * (attempt + 1))


def _direct_generation_name(out_dir: Path) -> str | None:
    """Name of a generation explicitly referenced by SYNAPSE_GRAPH_DB, if local."""
    try:
        configured = graph_db_path()
    except GraphValidationError:
        return None
    if configured is None:
        return None
    try:
        if configured.resolve().parent != out_dir.resolve():
            return None
    except OSError:
        return None
    return configured.name


def _prune_obsolete_generations(
    out_dir: Path, base_name: str, keep_name: str
) -> None:
    """Best-effort removal of stale matching generation files; never follows links."""
    pattern = re.compile(rf"^{re.escape(base_name)}-v1-[0-9a-f]{{16}}\.sqlite$")
    isjunction = getattr(os.path, "isjunction", None)
    keep = {keep_name}
    direct = _direct_generation_name(out_dir)
    if direct is not None:
        keep.add(direct)
    try:
        entries = list(out_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name in keep or pattern.fullmatch(entry.name) is None:
            continue
        try:
            if entry.is_symlink() or (isjunction is not None and isjunction(entry)):
                continue
            if not stat.S_ISREG(entry.lstat().st_mode):
                continue
            entry.unlink()
        except OSError:
            continue


def _meta_rows(meta: GraphSnapshotMeta) -> tuple[tuple[str, str], ...]:
    return (
        ("schema_version", meta.schema_version),
        ("graph_hash", meta.graph_hash),
        ("built_at", meta.built_at),
        ("source_mode", meta.source_mode),
        ("node_count", str(meta.node_count)),
        ("edge_count", str(meta.edge_count)),
        (
            "counts_by_node_kind",
            json.dumps(meta.counts_by_node_kind, sort_keys=True, separators=(",", ":")),
        ),
        (
            "counts_by_edge_kind",
            json.dumps(meta.counts_by_edge_kind, sort_keys=True, separators=(",", ":")),
        ),
    )


def _acquire_publish_lock(out_dir: Path, message: str) -> Path:
    lock_path = out_dir / _PUBLISH_LOCK_NAME
    deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
    while True:
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            # ponytail: age-based stale-lock recovery; switch to OS locks if multi-host
            try:
                stale = time.time() - lock_path.stat().st_mtime > _LOCK_STALE_SECONDS
            except OSError:
                stale = False
            if stale:
                try:
                    lock_path.unlink()
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise GraphStoreError("source_error", message)
            time.sleep(_LOCK_RETRY_SECONDS)
            continue
        except OSError:
            raise GraphStoreError("source_error", message) from None
        os.close(descriptor)
        return lock_path


def _release_publish_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink()
    except OSError:
        pass


def write_graph_snapshot(
    out_dir: Path,
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    meta: GraphSnapshotMeta,
    fields: Sequence[ObjectField] = (),
    *,
    base_name: str = "synapse-graph",
) -> tuple[Path, Path]:
    """Write one immutable SQLite generation and atomically publish its manifest."""
    message = "Knowledge graph store is unwritable"
    if not isinstance(base_name, str) or _BASE_NAME_RE.fullmatch(base_name) is None:
        raise GraphStoreError("source_error", message)
    if (
        not isinstance(meta, GraphSnapshotMeta)
        or not isinstance(meta.schema_version, str)
        or meta.schema_version not in READABLE_SCHEMA_VERSIONS
    ):
        raise GraphStoreError("source_error", message)
    temp_paths: list[Path] = []
    lock_path: Path | None = None
    try:
        if not isinstance(out_dir, Path):
            raise GraphStoreError("source_error", message)
        if not _validate_path_tree(out_dir, message=message, expect="any"):
            out_dir.mkdir(parents=True, exist_ok=True)
        _validate_path_tree(out_dir, message=message, expect="dir")
        sqlite_path = out_dir / f"{base_name}-v1-{meta.graph_hash[:16]}.sqlite"
        manifest_path = out_dir / "current.json"
        _validate_path_tree(sqlite_path, message=message, expect="file")
        _validate_path_tree(manifest_path, message=message, expect="file")
        lock_path = _acquire_publish_lock(out_dir, message)

        temp_sqlite = out_dir / f".{base_name}-{uuid.uuid4().hex}.tmp.sqlite"
        temp_manifest = out_dir / f".current-{uuid.uuid4().hex}.tmp"
        temp_paths.extend(_sidecars(temp_sqlite))
        temp_paths.append(temp_manifest)

        with closing(
            sqlite3.connect(temp_sqlite, isolation_level=None, timeout=5.0)
        ) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript(_SCHEMA)
            db.execute("BEGIN")
            db.executemany(
                "INSERT INTO kg_meta (key, value) VALUES (?, ?)", _meta_rows(meta)
            )
            node_rows = [
                (
                    node.node_id,
                    node.kind,
                    node.name,
                    node.schema_name,
                    node.summary,
                    json.dumps(
                        [[first, second] for first, second in node.attributes],
                        ensure_ascii=True,
                        separators=(",", ":"),
                    ),
                )
                for node in sorted(nodes, key=lambda item: item.node_id)
            ]
            db.executemany(
                "INSERT INTO kg_nodes (node_id, kind, name, schema_name, summary, "
                "attributes_json) VALUES (?, ?, ?, ?, ?, ?)",
                node_rows,
            )
            edge_rows = [
                (edge.source_id, edge.target_id, edge.kind, edge.confidence, edge.detail)
                for edge in sorted(
                    edges,
                    key=lambda item: (item.source_id, item.target_id, item.kind),
                )
            ]
            db.executemany(
                "INSERT INTO kg_edges (source_id, target_id, kind, confidence, detail) "
                "VALUES (?, ?, ?, ?, ?)",
                edge_rows,
            )
            db.execute(
                "INSERT INTO kg_nodes_fts (node_id, kind, name, schema_name, summary) "
                "SELECT node_id, kind, name, COALESCE(schema_name, ''), summary "
                "FROM kg_nodes ORDER BY node_id"
            )
            allowed_node_ids = frozenset(node.node_id for node in nodes)
            canonical_fields = canonical_object_fields(
                fields, allowed_node_ids=allowed_node_ids
            )
            field_rows = [
                (
                    field.node_id,
                    field.field_name,
                    field.field_source,
                    field.search_text,
                )
                for field in canonical_fields
            ]
            db.executemany(
                "INSERT INTO kg_object_fields "
                "(node_id, field_name, field_source, search_text) "
                "VALUES (?, ?, ?, ?)",
                field_rows,
            )
            db.executemany(
                "INSERT INTO kg_object_fields_fts "
                "(node_id, field_name, field_source, search_text) "
                "VALUES (?, ?, ?, ?)",
                field_rows,
            )
            db.execute("COMMIT")
            _quick_check_database(db)

        _cleanup([path for path in temp_paths if path != temp_sqlite and path != temp_manifest])
        _replace_atomically(temp_sqlite, sqlite_path)

        manifest = {
            "schema_version": meta.schema_version,
            "db_file": sqlite_path.name,
            "graph_hash": meta.graph_hash,
            "built_at": meta.built_at,
            "source_mode": meta.source_mode,
            "node_count": meta.node_count,
            "edge_count": meta.edge_count,
        }
        with open(temp_manifest, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(manifest, ensure_ascii=True, separators=(",", ":")))
            handle.flush()
            os.fsync(handle.fileno())
        _replace_atomically(temp_manifest, manifest_path)
        _prune_obsolete_generations(out_dir, base_name, sqlite_path.name)
        return sqlite_path, manifest_path
    except GraphStoreError:
        _cleanup(temp_paths)
        raise
    except (OSError, sqlite3.Error, TypeError, ValueError):
        _cleanup(temp_paths)
        raise GraphStoreError("source_error", message) from None
    finally:
        if lock_path is not None:
            _release_publish_lock(lock_path)


def _valid_db_filename(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.isascii()
        and len(value) <= 128
        and ".." not in value
        and _DB_FILE_RE.fullmatch(value) is not None
    )


def _read_manifest(manifest_path: Path, message: str) -> dict[str, Any]:
    try:
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise GraphStoreError("source_error", message)
        data = json.loads(manifest_path.read_bytes().decode("utf-8"))
    except GraphStoreError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise GraphStoreError("source_error", message) from None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("schema_version"), str)
        or data.get("schema_version") not in READABLE_SCHEMA_VERSIONS
    ):
        raise GraphStoreError("source_error", message)
    if not _valid_db_filename(data.get("db_file")):
        raise GraphStoreError("source_error", message)
    if not isinstance(data.get("graph_hash"), str):
        raise GraphStoreError("source_error", message)
    return data


def resolve_graph_sqlite_path(
    configured_path: Path,
) -> tuple[Path, dict[str, Any] | None] | None:
    """Resolve a direct SQLite path or pointer manifest without creating files."""
    message = "Knowledge graph store is unreadable"
    if not isinstance(configured_path, Path):
        raise GraphStoreError("source_error", message)
    suffix = configured_path.suffix.lower()
    if suffix not in (".json", ".sqlite"):
        raise GraphStoreError("source_error", message)
    exists = _validate_path_tree(configured_path, message=message, expect="file")
    if not exists:
        return None
    if suffix == ".sqlite":
        return configured_path, None
    manifest = _read_manifest(configured_path, message)
    target = configured_path.parent / manifest["db_file"]
    if not _validate_path_tree(target, message=message, expect="file"):
        raise GraphStoreError("source_error", message)
    return target, manifest


def _strict_row(cursor: sqlite3.Cursor, values: tuple[Any, ...]) -> sqlite3.Row:
    if any(isinstance(value, (bytes, bytearray)) for value in values):
        raise GraphStoreError("source_error", "Knowledge graph store is unreadable")
    return sqlite3.Row(cursor, values)


def _read_meta(db: sqlite3.Connection) -> dict[str, str]:
    meta: dict[str, str] = {}
    for row in db.execute("SELECT key, value FROM kg_meta").fetchall():
        key, value = row[0], row[1]
        if not isinstance(key, str) or not isinstance(value, str):
            raise GraphStoreError("source_error", "Knowledge graph store is unreadable")
        meta[key] = value
    return meta


@contextmanager
def open_graph_readonly(
    configured_path: Path,
) -> Iterator[tuple[sqlite3.Connection, Path, dict[str, Any]] | None]:
    """Yield a validated read-only graph connection, never creating files."""
    message = "Knowledge graph store is unreadable"
    resolved = resolve_graph_sqlite_path(configured_path)
    if resolved is None:
        yield None
        return
    sqlite_path, manifest = resolved
    try:
        uri = f"{sqlite_path.as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as db:
            db.row_factory = _strict_row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            present = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if not _REQUIRED_TABLES <= present:
                raise GraphStoreError("source_error", message)
            meta = _read_meta(db)
            version = meta.get("schema_version")
            if not isinstance(version, str) or version not in READABLE_SCHEMA_VERSIONS:
                raise GraphStoreError("source_error", message)
            if version == "1.1" and not _FIELD_TABLES <= present:
                raise GraphStoreError("source_error", message)
            if manifest is not None:
                if manifest.get("schema_version") != version:
                    raise GraphStoreError("source_error", message)
                expected_hash = manifest.get("graph_hash")
                if not isinstance(expected_hash, str) or meta.get("graph_hash") != expected_hash:
                    raise GraphStoreError("source_error", message)
            yield db, sqlite_path, meta
    except GraphStoreError:
        raise
    except (OSError, sqlite3.Error, UnicodeError, ValueError, TypeError):
        raise GraphStoreError("source_error", message) from None

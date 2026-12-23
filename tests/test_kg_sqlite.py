"""Behavioral tests for the Windows-safe immutable Knowledge Graph store."""

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from synapse_reader import kg_model as model
from synapse_reader import kg_sqlite as store
from synapse_reader.contracts import SYNAPSE_GRAPH_DB_ENV, GraphStoreError

UNWRITABLE = "Knowledge graph store is unwritable"
UNREADABLE = "Knowledge graph store is unreadable"


def sample_graph():
    nodes = (
        model.GraphNode("schema:BW", "schema", "BW", None, "Synapse schema BW", (("object_count", "1"),)),
        model.GraphNode(
            "table:BW.Items", "table", "Items", "BW",
            "BASE TABLE BW.Items with 1 columns",
            (("object_type", "BASE TABLE"), ("column_count", "1"), ("columns_sample", "material_id")),
        ),
        model.GraphNode(
            "domain_key:sap_material", "domain_key", "sap_material", None,
            model.DOMAIN_KEYS["sap_material"],
        ),
    )
    edges = (
        model.GraphEdge("table:BW.Items", "schema:BW", "belongs_to_schema", "exact", ""),
        model.GraphEdge(
            "table:BW.Items", "domain_key:sap_material", "has_join_key", "exact",
            "columns=material_id",
        ),
    )
    meta = model.GraphSnapshotMeta(
        schema_version=model.SCHEMA_VERSION,
        graph_hash=model.canonical_graph_hash(nodes, edges),
        built_at="2026-01-01T00:00:00+00:00",
        source_mode="demo",
        node_count=len(nodes),
        edge_count=len(edges),
        counts_by_node_kind={"schema": 1, "table": 1, "view": 0, "domain_key": 1, "incident_hint": 0},
        counts_by_edge_kind={
            "belongs_to_schema": 1, "view_over_object": 0,
            "has_join_key": 1, "has_incident_hint": 0,
        },
    )
    return nodes, edges, meta


def write_sample(out_dir):
    nodes, edges, meta = sample_graph()
    sqlite_path, manifest_path = store.write_graph_snapshot(out_dir, nodes, edges, meta)
    return nodes, edges, meta, sqlite_path, manifest_path


def test_write_creates_generation_manifest_and_no_sidecars(tmp_path):
    nodes, edges, meta, sqlite_path, manifest_path = write_sample(tmp_path / "data" / "graph")
    assert sqlite_path.name == f"synapse-graph-v1-{meta.graph_hash[:16]}.sqlite"
    assert manifest_path.name == "current.json" and manifest_path.parent == sqlite_path.parent
    assert sorted(p.name for p in sqlite_path.parent.iterdir()) == ["current.json", sqlite_path.name]
    manifest = json.loads(manifest_path.read_bytes().decode("utf-8"))
    assert manifest == {
        "schema_version": "1.1",
        "db_file": sqlite_path.name,
        "graph_hash": meta.graph_hash,
        "built_at": meta.built_at,
        "source_mode": meta.source_mode,
        "node_count": meta.node_count,
        "edge_count": meta.edge_count,
    }
    with closing(sqlite3.connect(sqlite_path)) as con:
        assert con.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        for table in (
            "kg_meta", "kg_nodes", "kg_edges", "kg_nodes_fts",
            "kg_object_fields", "kg_object_fields_fts",
        ):
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?", (table,)
            ).fetchone()
            assert row is not None, table
        for table in ("kg_meta", "kg_nodes", "kg_edges"):
            with pytest.raises(sqlite3.OperationalError):
                con.execute(f"SELECT rowid FROM {table} LIMIT 0")
        assert con.execute("SELECT COUNT(*) FROM kg_nodes").fetchone()[0] == len(nodes)
        assert con.execute("SELECT COUNT(*) FROM kg_edges").fetchone()[0] == len(edges)
        assert con.execute("SELECT COUNT(*) FROM kg_object_fields").fetchone()[0] == 0
        hit = con.execute(
            "SELECT node_id FROM kg_nodes_fts WHERE kg_nodes_fts MATCH 'Items'"
        ).fetchall()
        assert hit == [("table:BW.Items",)]
        attrs = con.execute(
            "SELECT attributes_json FROM kg_nodes WHERE node_id = 'table:BW.Items'"
        ).fetchone()[0]
        assert json.loads(attrs) == [
            ["object_type", "BASE TABLE"], ["column_count", "1"], ["columns_sample", "material_id"],
        ]
        indexes = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        )}
        fts_sql = con.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'kg_object_fields_fts'"
        ).fetchone()[0]
        assert "unicode61" in fts_sql and "remove_diacritics 2" in fts_sql
    assert {"kg_nodes_kind_name", "kg_nodes_schema_kind", "kg_edges_target_kind", "kg_edges_source_kind"} <= indexes


def next_generation():
    nodes, edges, meta = sample_graph()
    new_nodes = nodes + (model.GraphNode("schema:IND", "schema", "IND", None, "Synapse schema IND"),)
    new_meta = replace(
        meta,
        graph_hash=model.canonical_graph_hash(new_nodes, edges),
        built_at="2026-01-02T00:00:00+00:00",
        source_mode="live",
        node_count=len(new_nodes),
        counts_by_node_kind={"schema": 2, "table": 1, "view": 0, "domain_key": 1, "incident_hint": 0},
    )
    return new_nodes, edges, new_meta


def test_write_replaces_manifest_and_prunes_previous_generation(tmp_path):
    out = tmp_path / "graph"
    _, _, meta, first_sqlite, manifest_path = write_sample(out)
    new_nodes, new_edges, new_meta = next_generation()
    second_sqlite, second_manifest = store.write_graph_snapshot(
        out, new_nodes, new_edges, new_meta
    )
    assert second_sqlite != first_sqlite and not first_sqlite.exists()
    assert second_manifest == manifest_path
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["graph_hash"] == new_meta.graph_hash
    assert sorted(p.name for p in out.iterdir()) == sorted(
        ["current.json", second_sqlite.name]
    )


def test_write_prunes_only_stale_matching_generation_files(tmp_path):
    out = tmp_path / "graph"
    _, _, _, first_sqlite, _ = write_sample(out)
    unrelated = (
        out / "notes.txt",
        out / "other-graph-v1-0123456789abcdef.sqlite",
        out / "synapse-graph-v1-nothex.sqlite",
        out / "synapse-graph-v1-0123456789abcdef.sqlite.bak",
        out / "synapse-graph-v2-0123456789abcdef.sqlite",
    )
    for path in unrelated:
        path.write_text("keep", encoding="utf-8")
    matching_dir = out / "synapse-graph-v1-aaaaaaaaaaaaaaaa.sqlite"
    matching_dir.mkdir()
    new_nodes, new_edges, new_meta = next_generation()
    second_sqlite, _ = store.write_graph_snapshot(out, new_nodes, new_edges, new_meta)
    assert not first_sqlite.exists()
    assert second_sqlite.exists()
    assert matching_dir.is_dir()
    for path in unrelated:
        assert path.exists(), path.name


def test_write_prune_skips_matching_symlink_generation(tmp_path):
    out = tmp_path / "graph"
    _, _, _, _, _ = write_sample(out)
    target = tmp_path / "target.sqlite"
    target.write_text("keep", encoding="utf-8")
    linked = out / "synapse-graph-v1-bbbbbbbbbbbbbbbb.sqlite"
    try:
        linked.symlink_to(target)
    except OSError as error:
        pytest.skip(f"Cannot create symlinks: {error.errno}")
    new_nodes, new_edges, new_meta = next_generation()
    store.write_graph_snapshot(out, new_nodes, new_edges, new_meta)
    assert linked.is_symlink()
    assert target.read_text(encoding="utf-8") == "keep"


def test_write_prune_preserves_direct_graph_path_generation(tmp_path, monkeypatch):
    out = tmp_path / "graph"
    _, _, _, first_sqlite, _ = write_sample(out)
    monkeypatch.setenv(SYNAPSE_GRAPH_DB_ENV, str(first_sqlite))
    new_nodes, new_edges, new_meta = next_generation()
    second_sqlite, _ = store.write_graph_snapshot(out, new_nodes, new_edges, new_meta)
    assert second_sqlite != first_sqlite
    assert first_sqlite.exists()
    assert second_sqlite.exists()


def test_write_graph_snapshot_serializes_overlapping_publishes(tmp_path, monkeypatch):
    import threading
    import time

    out = tmp_path / "graph"
    real_quick_check = store._quick_check_database
    guard = threading.Lock()
    active = 0
    max_active = 0

    def slow_quick_check(db):
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.2)
            return real_quick_check(db)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(store, "_quick_check_database", slow_quick_check)
    barrier = threading.Barrier(2)
    errors = []

    def run(meta):
        try:
            barrier.wait(timeout=5)
            nodes, edges, _ = sample_graph()
            store.write_graph_snapshot(out, nodes, edges, meta)
        except BaseException as exc:
            errors.append(exc)

    nodes, edges, first_meta = sample_graph()
    _, _, second_meta = next_generation()
    threads = [
        threading.Thread(target=run, args=(meta,))
        for meta in (first_meta, second_meta)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert max_active == 1
    manifest_path = out / "current.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert (out / manifest["db_file"]).is_file()


def test_prune_cleanup_failure_does_not_fail_publish(tmp_path, monkeypatch):
    out = tmp_path / "graph"
    _, _, _, first_sqlite, manifest_path = write_sample(out)
    new_nodes, new_edges, new_meta = next_generation()
    real_unlink = Path.unlink

    def locked(self, *args, **kwargs):
        if self == first_sqlite:
            raise PermissionError("sharing violation")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    second_sqlite, second_manifest = store.write_graph_snapshot(
        out, new_nodes, new_edges, new_meta
    )
    assert second_sqlite.exists()
    assert second_manifest == manifest_path
    assert first_sqlite.exists()
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["graph_hash"] == new_meta.graph_hash
    assert sorted(p.name for p in out.iterdir()) == sorted(
        ["current.json", first_sqlite.name, second_sqlite.name]
    )


@pytest.mark.parametrize(
    "raw",
    [
        "relative.sqlite",
        ":memory:",
        "file:graph.sqlite",
        "\\\\server\\share\\graph.sqlite",
        "//server/share/graph.sqlite",
        "\\\\?\\C:\\graph.sqlite",
        "\\\\.\\C:\\graph.sqlite",
        "C:relative.sqlite",
        "C:\\tmp\\graph.sqlite:stream",
        "C:\\tmp\\graph?.sqlite",
        "C:\\tmp\\graph#.sqlite",
        "C:\\tmp\\..\\graph.sqlite",
        "C:\\tmp\\graph\x00.sqlite",
    ],
)
def test_write_rejects_unsafe_or_relative_out_dir(tmp_path, raw):
    nodes, edges, meta = sample_graph()
    with pytest.raises(GraphStoreError) as exc:
        store.write_graph_snapshot(Path(raw), nodes, edges, meta)
    assert exc.value.code == "source_error"
    assert str(exc.value) == UNWRITABLE


def test_write_rejects_unsafe_forms_before_filesystem_access(monkeypatch):
    def guard(*args, **kwargs):
        raise AssertionError("filesystem access on rejected path")

    monkeypatch.setattr(os, "lstat", guard)
    monkeypatch.setattr(Path, "lstat", guard)
    monkeypatch.setattr(Path, "is_symlink", guard)
    if hasattr(os.path, "isjunction"):
        monkeypatch.setattr(os.path, "isjunction", guard)
    nodes, edges, meta = sample_graph()
    rejected = (
        Path("relative.sqlite"),
        Path("\\\\server\\share\\graph"),
        Path("\\\\?\\C:\\graph"),
        Path("C:relative"),
        Path("C:\\tmp\\graph:stream"),
        Path("C:\\tmp\\graph?x"),
    )
    for path in rejected:
        with pytest.raises(GraphStoreError) as exc:
            store.write_graph_snapshot(path, nodes, edges, meta)
        assert str(exc.value) == UNWRITABLE


@pytest.mark.parametrize("target", [True, False])
def test_write_and_read_block_junctions(tmp_path, monkeypatch, target):
    nodes, edges, meta = sample_graph()
    out = tmp_path / "graph"
    if target:
        out.mkdir()
    blocked = out if target else tmp_path
    monkeypatch.setattr(os.path, "isjunction", lambda path: path == blocked, raising=False)
    with pytest.raises(GraphStoreError) as exc:
        store.write_graph_snapshot(out, nodes, edges, meta)
    assert str(exc.value) == UNWRITABLE
    assert not (out / "current.json").exists()


def test_reader_blocks_symlinks_when_supported(tmp_path):
    out = tmp_path / "graph"
    _, _, _, sqlite_path, manifest_path = write_sample(out)
    real = tmp_path / "real"
    real.mkdir()
    try:
        linked = out / "linked.sqlite"
        linked.symlink_to(sqlite_path)
    except OSError as error:
        pytest.skip(f"Cannot create symlinks: {error.errno}")
    with pytest.raises(GraphStoreError) as exc:
        store.resolve_graph_sqlite_path(linked)
    assert str(exc.value) == UNREADABLE
    assert not manifest_path.with_name("linked.json").exists()


def test_write_cleans_temp_files_on_failure(tmp_path, monkeypatch):
    out = tmp_path / "graph"
    nodes, edges, meta = sample_graph()

    def fail_connect(*args, **kwargs):
        raise sqlite3.OperationalError("sensitive detail")

    monkeypatch.setattr(store.sqlite3, "connect", fail_connect)
    with pytest.raises(GraphStoreError) as exc:
        store.write_graph_snapshot(out, nodes, edges, meta)
    assert str(exc.value) == UNWRITABLE
    assert "sensitive" not in str(exc.value)
    assert list(out.iterdir()) == []


def test_resolve_missing_returns_none_without_creating_files(tmp_path):
    missing = tmp_path / "nested" / "graph.sqlite"
    assert store.resolve_graph_sqlite_path(missing) is None
    assert not missing.parent.exists()
    assert store.resolve_graph_sqlite_path(tmp_path / "nested" / "current.json") is None
    assert not (tmp_path / "nested").exists()


def test_reader_opens_manifest_and_direct_sqlite_readonly(tmp_path):
    out = tmp_path / "graph"
    nodes, edges, meta, sqlite_path, manifest_path = write_sample(out)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    resolved = store.resolve_graph_sqlite_path(manifest_path)
    assert resolved == (sqlite_path, manifest)
    assert store.resolve_graph_sqlite_path(sqlite_path) == (sqlite_path, None)
    before = {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in out.iterdir()
    }
    with store.open_graph_readonly(manifest_path) as opened:
        assert opened is not None
        con, path, opened_meta = opened
        assert path == sqlite_path
        assert opened_meta["schema_version"] == "1.1"
        assert opened_meta["graph_hash"] == meta.graph_hash
        rows = con.execute(
            "SELECT node_id FROM kg_nodes ORDER BY node_id"
        ).fetchall()
        assert [row[0] for row in rows] == sorted(node.node_id for node in nodes)
        with pytest.raises(sqlite3.OperationalError):
            con.execute("DELETE FROM kg_nodes")
    with store.open_graph_readonly(sqlite_path) as opened:
        assert opened is not None
        con, path, opened_meta = opened
        assert path == sqlite_path
        assert opened_meta["schema_version"] == "1.1"
        assert opened_meta["graph_hash"] == meta.graph_hash
    after = {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in out.iterdir()
    }
    assert before == after


def test_reader_missing_manifest_yields_none(tmp_path):
    out = tmp_path / "graph"
    write_sample(out)
    missing = out / "absent.sqlite"
    with store.open_graph_readonly(missing) as opened:
        assert opened is None
    assert not missing.exists()


def _rewrite_manifest(manifest_path, mutate):
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    mutate(data)
    manifest_path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    "db_file",
    [
        "../escape.sqlite", "sub/file.sqlite", "sub\\file.sqlite", "C:/file.sqlite",
        "file.sqlite:ads", "file?.sqlite", "file#.sqlite", "..", "", "file.db",
        "nonascii-\u00e9.sqlite", "file\x00.sqlite", ".hidden.sqlite", 123,
    ],
)
def test_reader_rejects_unsafe_manifest_db_file(tmp_path, db_file):
    out = tmp_path / "graph"
    _, _, _, _, manifest_path = write_sample(out)
    _rewrite_manifest(manifest_path, lambda data: data.__setitem__("db_file", db_file))
    with pytest.raises(GraphStoreError) as exc:
        store.resolve_graph_sqlite_path(manifest_path)
    assert exc.value.code == "source_error"
    assert str(exc.value) == UNREADABLE
    assert str(out) not in str(exc.value)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.__setitem__("schema_version", "2.0"),
        lambda data: data.__setitem__("graph_hash", "0" * 64),
        lambda data: data.pop("graph_hash"),
        lambda data: data.__setitem__("graph_hash", None),
        lambda data: data.pop("db_file"),
        lambda data: data.__setitem__("db_file", "missing.sqlite"),
    ],
)
def test_reader_rejects_bad_manifest_or_hash_mismatch(tmp_path, mutate):
    out = tmp_path / "graph"
    _, _, _, _, manifest_path = write_sample(out)
    _rewrite_manifest(manifest_path, mutate)
    with pytest.raises(GraphStoreError) as exc:
        with store.open_graph_readonly(manifest_path) as opened:
            if opened is not None:
                opened[0].execute("SELECT 1 FROM kg_nodes").fetchall()
    assert str(exc.value) == UNREADABLE


def test_reader_rejects_oversized_and_corrupt_manifest(tmp_path):
    out = tmp_path / "graph"
    _, _, _, sqlite_path, manifest_path = write_sample(out)
    manifest_path.write_bytes(b"{" + b" " * (64 * 1024) + b"}")
    with pytest.raises(GraphStoreError) as exc:
        store.resolve_graph_sqlite_path(manifest_path)
    assert str(exc.value) == UNREADABLE
    manifest_path.write_bytes(b"not json")
    with pytest.raises(GraphStoreError) as exc:
        with store.open_graph_readonly(manifest_path) as opened:
            if opened is not None:
                opened[0].execute("SELECT 1 FROM kg_nodes").fetchall()
    assert str(exc.value) == UNREADABLE


@pytest.mark.parametrize("content", [b"", b"not a database"])
def test_reader_rejects_corrupt_database_without_modifying(tmp_path, content):
    target = tmp_path / "graph.sqlite"
    target.write_bytes(content)
    with pytest.raises(GraphStoreError) as exc:
        with store.open_graph_readonly(target) as opened:
            if opened is not None:
                opened[0].execute("SELECT 1 FROM kg_nodes").fetchall()
    assert str(exc.value) == UNREADABLE
    assert target.read_bytes() == content


def test_reader_verifies_required_tables_and_rejects_binary_text(tmp_path):
    out = tmp_path / "graph"
    _, _, _, sqlite_path, manifest_path = write_sample(out)
    with closing(sqlite3.connect(sqlite_path)) as con, con:
        con.execute(
            "UPDATE kg_nodes SET name = X'00' WHERE node_id = 'table:BW.Items'"
        )
    with pytest.raises(GraphStoreError) as exc:
        with store.open_graph_readonly(manifest_path) as opened:
            if opened is not None:
                opened[0].execute("SELECT name FROM kg_nodes").fetchall()
    assert str(exc.value) == UNREADABLE

    broken = tmp_path / "broken.sqlite"
    with closing(sqlite3.connect(broken)) as con, con:
        con.execute("CREATE TABLE kg_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID")
        con.execute("INSERT INTO kg_meta VALUES ('schema_version', '1.0')")
    with pytest.raises(GraphStoreError) as exc:
        with store.open_graph_readonly(broken) as opened:
            if opened is not None:
                opened[0].execute("SELECT 1 FROM kg_nodes").fetchall()
    assert str(exc.value) == UNREADABLE


def test_write_with_object_fields_roundtrip_precedence_and_fts(tmp_path):
    nodes, edges, meta = sample_graph()
    fields = (
        model.ObjectField("table:BW.Items", "FechaProcesoLote", "catalog_column", ""),
        model.ObjectField("table:BW.Items", "CódigoPlanta", "sql_select", ""),
        model.ObjectField("table:BW.Items", "material_id", "sql_select", ""),
        model.ObjectField("table:BW.Items", "material_id", "catalog_column", ""),
        model.ObjectField("table:BW.Items", "bad;drop", "catalog_column", ""),
        model.ObjectField("table:BW.Missing", "GhostField", "catalog_column", ""),
    )
    meta = replace(
        meta, graph_hash=model.canonical_graph_hash(nodes, edges, fields)
    )
    sqlite_path, _ = store.write_graph_snapshot(
        tmp_path / "graph", nodes, edges, meta, fields=fields
    )
    with store.open_graph_readonly(sqlite_path) as opened:
        assert opened is not None
        con, _, _ = opened
        rows = [
            tuple(row)
            for row in con.execute(
                "SELECT node_id, field_name, field_source, search_text "
                "FROM kg_object_fields ORDER BY node_id, field_name"
            ).fetchall()
        ]
        assert rows == [
            (
                "table:BW.Items", "CódigoPlanta", "sql_select",
                "codigo planta codigoplanta",
            ),
            (
                "table:BW.Items", "FechaProcesoLote", "catalog_column",
                "fecha proceso lote fechaprocesolote",
            ),
            (
                "table:BW.Items", "material_id", "catalog_column",
                "material id materialid",
            ),
        ]
        assert "bad" not in json.dumps(rows)
        assert "GhostField" not in json.dumps(rows)
        hit = [
            tuple(row)
            for row in con.execute(
                "SELECT node_id FROM kg_object_fields_fts "
                "WHERE kg_object_fields_fts MATCH ?",
                ('"fecha" AND "proceso" AND "lote"',),
            ).fetchall()
        ]
        assert hit == [("table:BW.Items",)]
        accent = [
            tuple(row)
            for row in con.execute(
                "SELECT node_id FROM kg_object_fields_fts "
                "WHERE kg_object_fields_fts MATCH '\"codigo\"'"
            ).fetchall()
        ]
        assert accent == [("table:BW.Items",)]
        assert sqlite_path.name.endswith(f"{meta.graph_hash[:16]}.sqlite")


def test_write_rejects_unknown_schema_version(tmp_path):
    nodes, edges, meta = sample_graph()
    bad = replace(meta, schema_version="9.9")
    with pytest.raises(GraphStoreError) as exc:
        store.write_graph_snapshot(tmp_path / "graph", nodes, edges, bad)
    assert exc.value.code == "source_error"
    assert not (tmp_path / "graph").exists()


def test_reader_rejects_unknown_manifest_and_db_schema_versions(tmp_path):
    out = tmp_path / "graph"
    _, _, _, sqlite_path, manifest_path = write_sample(out)
    _rewrite_manifest(manifest_path, lambda data: data.__setitem__("schema_version", "1.2"))
    with pytest.raises(GraphStoreError) as exc:
        store.resolve_graph_sqlite_path(manifest_path)
    assert str(exc.value) == UNREADABLE

    _rewrite_manifest(manifest_path, lambda data: data.__setitem__("schema_version", "1.1"))
    with closing(sqlite3.connect(sqlite_path)) as con, con:
        con.execute("UPDATE kg_meta SET value = '9.9' WHERE key = 'schema_version'")
    with pytest.raises(GraphStoreError) as exc:
        with store.open_graph_readonly(manifest_path) as opened:
            if opened is not None:
                opened[0].execute("SELECT 1 FROM kg_nodes").fetchall()
    assert str(exc.value) == UNREADABLE


def test_reader_accepts_legacy_v10_snapshot_without_field_tables(tmp_path):
    out = tmp_path / "legacy"
    out.mkdir()
    nodes = (
        model.GraphNode("table:BW.Legacy", "table", "Legacy", "BW", "legacy table", ()),
    )
    edges = ()
    digest = model.canonical_graph_hash(nodes, edges)
    sqlite_path = out / "legacy.sqlite"
    with closing(sqlite3.connect(sqlite_path)) as con, con:
        con.executescript(
            """
            CREATE TABLE kg_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
            CREATE TABLE kg_nodes (
                node_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
                schema_name TEXT, summary TEXT NOT NULL, attributes_json TEXT NOT NULL
            ) WITHOUT ROWID;
            CREATE TABLE kg_edges (
                source_id TEXT NOT NULL, target_id TEXT NOT NULL, kind TEXT NOT NULL,
                confidence TEXT NOT NULL, detail TEXT NOT NULL,
                PRIMARY KEY (source_id, target_id, kind)
            ) WITHOUT ROWID;
            CREATE VIRTUAL TABLE kg_nodes_fts USING fts5(
                node_id UNINDEXED, kind UNINDEXED, name, schema_name, summary
            );
            """
        )
        node_counts = {kind: 0 for kind in model.NODE_KINDS}
        node_counts["table"] = 1
        edge_counts = {kind: 0 for kind in model.EDGE_KINDS}
        con.executemany(
            "INSERT INTO kg_meta VALUES (?, ?)",
            [
                ("schema_version", "1.0"),
                ("graph_hash", digest),
                ("built_at", "2026-01-01T00:00:00+00:00"),
                ("source_mode", "demo"),
                ("node_count", "1"),
                ("edge_count", "0"),
                ("counts_by_node_kind", json.dumps(node_counts)),
                ("counts_by_edge_kind", json.dumps(edge_counts)),
            ],
        )
        con.execute(
            "INSERT INTO kg_nodes VALUES (?, ?, ?, ?, ?, ?)",
            ("table:BW.Legacy", "table", "Legacy", "BW", "legacy table", "[]"),
        )
        con.execute(
            "INSERT INTO kg_nodes_fts (node_id, kind, name, schema_name, summary) "
            "VALUES (?, ?, ?, ?, ?)",
            ("table:BW.Legacy", "table", "Legacy", "BW", "legacy table"),
        )
    manifest_path = out / "current.json"
    manifest = {
        "schema_version": "1.0",
        "db_file": sqlite_path.name,
        "graph_hash": digest,
        "built_at": "2026-01-01T00:00:00+00:00",
        "source_mode": "demo",
        "node_count": 1,
        "edge_count": 0,
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    for configured in (manifest_path, sqlite_path):
        with store.open_graph_readonly(configured) as opened:
            assert opened is not None
            con, path, meta = opened
            assert path == sqlite_path
            assert meta["schema_version"] == "1.0"
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            assert "kg_object_fields" not in tables


def test_reader_rejects_v11_snapshot_missing_field_tables(tmp_path):
    out = tmp_path / "legacy"
    out.mkdir()
    nodes = (
        model.GraphNode("table:BW.Legacy", "table", "Legacy", "BW", "legacy table", ()),
    )
    edges = ()
    digest = model.canonical_graph_hash(nodes, edges)
    sqlite_path = out / "broken.sqlite"
    with closing(sqlite3.connect(sqlite_path)) as con, con:
        con.executescript(
            """
            CREATE TABLE kg_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
            CREATE TABLE kg_nodes (
                node_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
                schema_name TEXT, summary TEXT NOT NULL, attributes_json TEXT NOT NULL
            ) WITHOUT ROWID;
            CREATE TABLE kg_edges (
                source_id TEXT NOT NULL, target_id TEXT NOT NULL, kind TEXT NOT NULL,
                confidence TEXT NOT NULL, detail TEXT NOT NULL,
                PRIMARY KEY (source_id, target_id, kind)
            ) WITHOUT ROWID;
            CREATE VIRTUAL TABLE kg_nodes_fts USING fts5(
                node_id UNINDEXED, kind UNINDEXED, name, schema_name, summary
            );
            """
        )
        node_counts = {kind: 0 for kind in model.NODE_KINDS}
        node_counts["table"] = 1
        edge_counts = {kind: 0 for kind in model.EDGE_KINDS}
        con.executemany(
            "INSERT INTO kg_meta VALUES (?, ?)",
            [
                ("schema_version", "1.1"),
                ("graph_hash", digest),
                ("built_at", "2026-01-01T00:00:00+00:00"),
                ("source_mode", "demo"),
                ("node_count", "1"),
                ("edge_count", "0"),
                ("counts_by_node_kind", json.dumps(node_counts)),
                ("counts_by_edge_kind", json.dumps(edge_counts)),
            ],
        )
    with pytest.raises(GraphStoreError) as exc:
        with store.open_graph_readonly(sqlite_path) as opened:
            if opened is not None:
                opened[0].execute("SELECT 1 FROM kg_nodes").fetchall()
    assert str(exc.value) == UNREADABLE


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)


class _FakeConnection:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, statement):
        assert statement == "PRAGMA quick_check"
        return _FakeCursor(self._rows)


def test_quick_check_database_accepts_ok_result(tmp_path):
    with closing(sqlite3.connect(tmp_path / "ok.sqlite")) as con:
        assert store._quick_check_database(con) == [("ok",)]


@pytest.mark.parametrize(
    "rows",
    [
        [("*** in database main ***",)],
        [("ok",), ("corrupt detail",)],
        [],
    ],
)
def test_quick_check_database_rejects_non_ok_with_redacted_error(rows):
    with pytest.raises(GraphStoreError) as exc:
        store._quick_check_database(_FakeConnection(rows))
    assert exc.value.code == "source_error"
    assert str(exc.value) == UNWRITABLE
    assert "corrupt" not in str(exc.value)


def test_write_quick_check_failure_cleans_temp_files(tmp_path, monkeypatch):
    out = tmp_path / "graph"
    nodes, edges, meta = sample_graph()

    def corrupt(_db):
        raise GraphStoreError("source_error", UNWRITABLE)

    monkeypatch.setattr(store, "_quick_check_database", corrupt)
    with pytest.raises(GraphStoreError) as exc:
        store.write_graph_snapshot(out, nodes, edges, meta)
    assert exc.value.code == "source_error"
    assert str(exc.value) == UNWRITABLE
    assert list(out.iterdir()) == []


def test_write_retries_transient_os_replace_permission_errors(tmp_path, monkeypatch):
    out = tmp_path / "graph"
    nodes, edges, meta = sample_graph()
    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst):
        attempts["count"] += 1
        if attempts["count"] <= 2:
            raise PermissionError("sharing violation")
        return real_replace(src, dst)

    sleeps = []
    monkeypatch.setattr(store.os, "replace", flaky_replace)
    monkeypatch.setattr(store.time, "sleep", sleeps.append)
    sqlite_path, manifest_path = store.write_graph_snapshot(out, nodes, edges, meta)
    assert attempts["count"] == 4
    assert len(sleeps) == 2
    assert sqlite_path.exists()
    assert manifest_path.exists()
    assert sorted(p.name for p in out.iterdir()) == sorted(
        ["current.json", sqlite_path.name]
    )


def test_write_cleans_temp_files_when_replace_keeps_failing(tmp_path, monkeypatch):
    out = tmp_path / "graph"
    nodes, edges, meta = sample_graph()

    def locked(src, dst):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(store.os, "replace", locked)
    monkeypatch.setattr(store.time, "sleep", lambda _: None)
    with pytest.raises(GraphStoreError) as exc:
        store.write_graph_snapshot(out, nodes, edges, meta)
    assert str(exc.value) == UNWRITABLE
    assert "sharing" not in str(exc.value)
    assert list(out.iterdir()) == []

"""Behavioral tests for read-only Knowledge Graph queries."""

from __future__ import annotations

import json

import pytest

from synapse_reader import kg_model as model
from synapse_reader import kg_query
from synapse_reader import kg_sqlite
from synapse_reader.contracts import ALLOWED_SCHEMAS, GraphValidationError


def _nodes_and_edges():
    nodes = (
        model.GraphNode(
            "schema:BW", "schema", "BW", None, "Synapse schema BW",
            (("object_count", "1"),),
        ),
        model.GraphNode(
            "schema:IND", "schema", "IND", None, "Synapse schema IND",
            (("object_count", "2"),),
        ),
        model.GraphNode(
            "table:BW.ListaMateriales_OH08-1",
            "table",
            "ListaMateriales_OH08-1",
            "BW",
            "BASE TABLE in schema BW: ListaMateriales_OH08-1 with 5 columns",
            (
                ("object_type", "BASE TABLE"),
                ("column_count", "5"),
                ("columns_sample", "material_id,codigo_material"),
            ),
        ),
        model.GraphNode(
            "view:IND.vListaMateriales_OH08",
            "view",
            "vListaMateriales_OH08",
            "IND",
            "VIEW in schema IND: vListaMateriales_OH08 with 3 columns",
            (("object_type", "VIEW"), ("column_count", "3")),
        ),
        model.GraphNode(
            "view:IND.vMB51",
            "view",
            "vMB51",
            "IND",
            "VIEW in schema IND: vMB51 with 4 columns",
            (("object_type", "VIEW"), ("column_count", "4")),
        ),
        model.GraphNode(
            "domain_key:sap_material",
            "domain_key",
            "sap_material",
            None,
            model.DOMAIN_KEYS["sap_material"],
        ),
    )
    edges = (
        model.GraphEdge(
            "table:BW.ListaMateriales_OH08-1", "schema:BW",
            "belongs_to_schema", "exact", "",
        ),
        model.GraphEdge(
            "view:IND.vListaMateriales_OH08", "schema:IND",
            "belongs_to_schema", "exact", "",
        ),
        model.GraphEdge(
            "view:IND.vMB51", "schema:IND", "belongs_to_schema", "exact", "",
        ),
        model.GraphEdge(
            "view:IND.vListaMateriales_OH08",
            "table:BW.ListaMateriales_OH08-1",
            "view_over_object",
            "exact",
            "sql_definition",
        ),
        model.GraphEdge(
            "view:IND.vMB51", "domain_key:sap_material",
            "has_join_key", "exact", "columns=material_id",
        ),
    )
    meta = model.GraphSnapshotMeta(
        schema_version=model.SCHEMA_VERSION,
        graph_hash=model.canonical_graph_hash(nodes, edges),
        built_at="2026-12-17T00:00:00Z",
        source_mode="live",
        node_count=len(nodes),
        edge_count=len(edges),
        counts_by_node_kind={
            "schema": 2, "table": 1, "view": 2, "domain_key": 1,
            "incident_hint": 0,
        },
        counts_by_edge_kind={
            "belongs_to_schema": 3, "view_over_object": 1,
            "has_join_key": 1, "has_incident_hint": 0,
        },
    )
    return nodes, edges, meta


def _write_snapshot(tmp_path, name="graph"):
    out_dir = tmp_path / name
    nodes, edges, meta = _nodes_and_edges()
    sqlite_path, manifest_path = kg_sqlite.write_graph_snapshot(
        out_dir, nodes, edges, meta
    )
    return out_dir, nodes, edges, meta, sqlite_path, manifest_path


def test_demo_graph_status_returns_deterministic_in_memory_snapshot():
    first = kg_query.graph_status(None, demo_mode=True)
    second = kg_query.graph_status(None, demo_mode=True)
    assert first == second
    assert first["status"] == "ok"
    assert first["mode"] == "demo"
    assert first["source_mode"] == "demo"
    assert first["built_at"] == "2026-12-17T00:00:00Z"
    assert first["schema_version"] == model.SCHEMA_VERSION
    assert first["node_count"] == sum(first["counts_by_node_kind"].values())
    assert first["edge_count"] == sum(first["counts_by_edge_kind"].values())
    assert set(first["counts_by_node_kind"]) == set(model.NODE_KINDS)
    assert set(first["counts_by_edge_kind"]) == set(model.EDGE_KINDS)
    assert first["node_count"] > 0 and first["edge_count"] > 0
    assert kg_query._demo_graph_snapshot() is kg_query._demo_graph_snapshot()


def test_graph_status_live_not_configured_and_not_built_without_creating_files(tmp_path):
    payload = kg_query.graph_status(None)
    assert payload["status"] == "not_configured"
    assert payload["mode"] == "live"
    assert payload["configured"] is False
    assert payload["built"] is False
    assert payload["demo"] is False
    missing = tmp_path / "nested" / "secret" / "graph.sqlite"
    missing_payload = kg_query.graph_status(missing)
    assert missing_payload["status"] == "not_built"
    assert missing_payload["mode"] == "live"
    assert missing_payload["configured"] is True
    assert missing_payload["built"] is False
    assert missing_payload["demo"] is False
    assert not missing.parent.exists()
    assert list(tmp_path.iterdir()) == []


def test_graph_status_live_snapshot_reads_meta_and_never_leaks_os_path(tmp_path):
    out_dir, _, _, meta, sqlite_path, manifest_path = _write_snapshot(
        tmp_path, "secret-private-graph-location"
    )
    for configured in (manifest_path, sqlite_path):
        payload = kg_query.graph_status(configured)
        assert payload["status"] == "ok"
        assert payload["mode"] == "live"
        assert payload["configured"] is True
        assert payload["built"] is True
        assert payload["schema_version"] == meta.schema_version
        assert payload["graph_hash"] == meta.graph_hash
        assert payload["built_at"] == meta.built_at
        assert payload["source_mode"] == "live"
        assert payload["node_count"] == meta.node_count
        assert payload["edge_count"] == meta.edge_count
        assert payload["counts_by_node_kind"] == meta.counts_by_node_kind
        assert payload["counts_by_edge_kind"] == meta.counts_by_edge_kind
        encoded = json.dumps(payload)
        assert "secret-private-graph-location" not in encoded
        assert str(tmp_path) not in encoded
        assert sqlite_path.name not in encoded
    assert sorted(path.name for path in out_dir.iterdir()) == sorted(
        ["current.json", sqlite_path.name]
    )


def test_demo_search_exact_match_ranks_first_and_returns_node_fields():
    payload = kg_query.graph_search(None, "vMB51", demo_mode=True)
    assert payload["status"] == "ok"
    assert payload["truncated"] is False
    assert payload["items"]
    top = payload["items"][0]
    assert top["node_id"] == "view:IND.vMB51"
    assert top["kind"] == "view"
    assert top["name"] == "vMB51"
    assert top["schema_name"] == "IND"
    assert isinstance(top["summary"], str) and top["summary"]
    assert isinstance(top["attributes"], dict)
    assert top["attributes"]["object_type"] == "VIEW"

    by_id = kg_query.graph_search(None, "view:IND.vMB51", demo_mode=True)
    assert by_id["items"][0]["node_id"] == "view:IND.vMB51"

    no_match = kg_query.graph_search(
        None, "zzz-no-such-node", demo_mode=True
    )
    assert no_match["status"] == "no_matching_evidence"
    assert no_match["items"] == []
    assert no_match["truncated"] is False


def test_search_special_characters_never_crash_live(tmp_path):
    _, _, _, _, _, manifest_path = _write_snapshot(tmp_path)
    self_hit = kg_query.graph_search(manifest_path, "OH08-1")
    assert self_hit["status"] == "ok"
    assert any(
        item["node_id"] == "table:BW.ListaMateriales_OH08-1"
        for item in self_hit["items"]
    )
    queries = (
        "OR",
        "NOT",
        "NEAR",
        "*",
        '"',
        "(",
        ")",
        ":",
        'vMB51" OR "x',
        "ListaMateriales_OH08-1 OR NOT NEAR *",
        "---",
        '"***"',
        "name:value",
    )
    for query in queries:
        result = kg_query.graph_search(manifest_path, query)
        assert result["status"] in ("ok", "no_matching_evidence")
        assert isinstance(result["items"], list)
        assert isinstance(result["truncated"], bool)


def test_search_supports_kind_schema_filters_and_lookahead_truncation(tmp_path):
    _, _, _, _, _, manifest_path = _write_snapshot(tmp_path)
    filtered = kg_query.graph_search(
        manifest_path, "IND", kind="view", schema_name="ind"
    )
    assert filtered["status"] == "ok"
    assert filtered["items"]
    assert all(item["kind"] == "view" for item in filtered["items"])
    assert all(item["schema_name"] == "IND" for item in filtered["items"])

    bw_only = kg_query.graph_search(manifest_path, "IND", schema_name="BW")
    assert bw_only["status"] in ("ok", "no_matching_evidence")
    assert all(item["schema_name"] == "BW" for item in bw_only["items"])

    truncated = kg_query.graph_search(manifest_path, "IND", max_rows=1)
    assert truncated["status"] == "ok"
    assert truncated["truncated"] is True
    assert len(truncated["items"]) == 1

    full = kg_query.graph_search(manifest_path, "IND", max_rows=10)
    assert full["truncated"] is False
    assert len(full["items"]) >= 1

    demo_filtered = kg_query.graph_search(
        None, "IND", kind="view", schema_name="IND", demo_mode=True
    )
    assert demo_filtered["status"] == "ok"
    assert demo_filtered["items"]
    assert all(item["kind"] == "view" for item in demo_filtered["items"])


def test_neighbors_directions_edge_kind_filter_and_sorting(tmp_path):
    _, _, _, _, _, manifest_path = _write_snapshot(tmp_path)
    node_id = "table:BW.ListaMateriales_OH08-1"

    outgoing = kg_query.graph_neighbors(manifest_path, node_id, direction="out")
    assert outgoing["status"] == "ok"
    assert outgoing["truncated"] is False
    assert outgoing["node"]["node_id"] == node_id
    assert len(outgoing["neighbors"]) == 1
    out_entry = outgoing["neighbors"][0]
    assert out_entry["direction"] == "out"
    assert out_entry["edge_kind"] == "belongs_to_schema"
    assert out_entry["neighbor"]["node_id"] == "schema:BW"
    assert out_entry["neighbor"]["kind"] == "schema"
    assert isinstance(out_entry["neighbor"]["attributes"], dict)

    incoming = kg_query.graph_neighbors(manifest_path, node_id, direction="in")
    assert incoming["status"] == "ok"
    assert [entry["neighbor"]["node_id"] for entry in incoming["neighbors"]] == [
        "view:IND.vListaMateriales_OH08"
    ]
    assert incoming["neighbors"][0]["edge_kind"] == "view_over_object"
    assert incoming["neighbors"][0]["confidence"] == "exact"
    assert incoming["neighbors"][0]["detail"] == "sql_definition"

    both = kg_query.graph_neighbors(manifest_path, node_id, direction="both")
    assert [
        (entry["direction"], entry["edge_kind"], entry["neighbor"]["node_id"])
        for entry in both["neighbors"]
    ] == [
        ("in", "view_over_object", "view:IND.vListaMateriales_OH08"),
        ("out", "belongs_to_schema", "schema:BW"),
    ]

    filtered = kg_query.graph_neighbors(
        manifest_path, node_id, direction="both", edge_kind="view_over_object"
    )
    assert [entry["edge_kind"] for entry in filtered["neighbors"]] == [
        "view_over_object"
    ]

    no_edges = kg_query.graph_neighbors(
        manifest_path, node_id, direction="out", edge_kind="view_over_object"
    )
    assert no_edges["status"] == "ok"
    assert no_edges["neighbors"] == []
    assert no_edges["truncated"] is False


def test_neighbors_not_found_and_truncation(tmp_path):
    _, _, _, _, _, manifest_path = _write_snapshot(tmp_path)
    missing = kg_query.graph_neighbors(
        manifest_path, "table:IND.DoesNotExist", direction="both"
    )
    assert missing["status"] == "not_found"
    assert missing["node"] is None
    assert missing["neighbors"] == []
    assert missing["truncated"] is False

    nodes = (
        model.GraphNode("schema:IND", "schema", "IND", None, "Synapse schema IND"),
        model.GraphNode("table:IND.Target", "table", "Target", "IND", "Target"),
        model.GraphNode("view:IND.vA", "view", "vA", "IND", "A"),
        model.GraphNode("view:IND.vB", "view", "vB", "IND", "B"),
        model.GraphNode("view:IND.vC", "view", "vC", "IND", "C"),
    )
    edges = tuple(
        model.GraphEdge(f"view:IND.v{name}", "table:IND.Target", "view_over_object")
        for name in ("A", "B", "C")
    )
    meta = model.GraphSnapshotMeta(
        model.SCHEMA_VERSION,
        model.canonical_graph_hash(nodes, edges),
        "2026-12-17T00:00:00Z",
        "live",
        len(nodes),
        len(edges),
        {"schema": 1, "table": 1, "view": 3, "domain_key": 0, "incident_hint": 0},
        {"belongs_to_schema": 0, "view_over_object": 3, "has_join_key": 0, "has_incident_hint": 0},
    )
    _, mini_manifest = kg_sqlite.write_graph_snapshot(tmp_path / "mini", nodes, edges, meta)
    truncated = kg_query.graph_neighbors(
        mini_manifest, "table:IND.Target", direction="in", max_rows=2
    )
    assert truncated["status"] == "ok"
    assert truncated["truncated"] is True
    assert [entry["neighbor"]["node_id"] for entry in truncated["neighbors"]] == [
        "view:IND.vA",
        "view:IND.vB",
    ]


def test_neighbors_live_not_configured_and_not_built(tmp_path):
    unconfigured = kg_query.graph_neighbors(None, "table:IND.Target")
    assert unconfigured["status"] == "not_configured"
    assert unconfigured["node"] is None
    assert unconfigured["neighbors"] == []
    assert unconfigured["truncated"] is False
    missing = tmp_path / "missing" / "graph.sqlite"
    payload = kg_query.graph_neighbors(missing, "table:IND.Target")
    assert payload["status"] == "not_built"
    assert payload["node"] is None
    assert payload["neighbors"] == []
    assert payload["truncated"] is False
    assert not missing.parent.exists()


@pytest.mark.parametrize(
    "arguments,code",
    [
        ({"query": ""}, "invalid_query"),
        ({"query": "   "}, "invalid_query"),
        ({"query": "bad\x00query"}, "invalid_query"),
        ({"query": "x" * 121}, "invalid_query"),
        ({"query": 123}, "invalid_query"),
        ({"query": "vMB51", "kind": "bogus"}, "invalid_kind"),
        ({"query": "vMB51", "schema_name": "dbo"}, "invalid_schema"),
        ({"query": "vMB51", "schema_name": " BW"}, "invalid_schema"),
        ({"query": "vMB51", "max_rows": True}, "invalid_max_rows"),
        ({"query": "vMB51", "max_rows": "1"}, "invalid_max_rows"),
        ({"query": "vMB51", "max_rows": 1.0}, "invalid_max_rows"),
        ({"query": "vMB51", "max_rows": None}, "invalid_max_rows"),
        ({"query": "vMB51", "max_rows": 0}, "invalid_max_rows"),
        ({"query": "vMB51", "max_rows": 201}, "invalid_max_rows"),
    ],
)
def test_graph_search_validates_before_access(arguments, code):
    with pytest.raises(GraphValidationError) as exc:
        kg_query.graph_search(None, **arguments, demo_mode=True)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "node_id,direction,edge_kind,max_rows,code",
    [
        ("", "both", None, 50, "invalid_node_id"),
        ("   ", "both", None, 50, "invalid_node_id"),
        ("bad\x00id", "both", None, 50, "invalid_node_id"),
        ("x" * 181, "both", None, 50, "invalid_node_id"),
        ("table:BW.X", "sideways", None, 50, "invalid_direction"),
        ("table:BW.X", "both", "bogus", 50, "invalid_edge_kind"),
        ("table:BW.X", "both", None, True, "invalid_max_rows"),
        ("table:BW.X", "both", None, 0, "invalid_max_rows"),
        ("table:BW.X", "both", None, 201, "invalid_max_rows"),
    ],
)
def test_graph_neighbors_validates_before_access(node_id, direction, edge_kind, max_rows, code):
    with pytest.raises(GraphValidationError) as exc:
        kg_query.graph_neighbors(
            None,
            node_id,
            direction=direction,
            edge_kind=edge_kind,
            max_rows=max_rows,
            demo_mode=True,
        )
    assert exc.value.code == code


def test_validate_schema_accepts_allowed_case_insensitively():
    for schema in ALLOWED_SCHEMAS:
        assert kg_query.validate_schema_name(schema.lower()) == schema
        assert kg_query.validate_schema_name(None) is None


def test_build_fts5_match_expr_quotes_tokens_and_ignores_operators():
    assert kg_query._build_fts5_match_expr("OH08-1") == '"OH08-1"'
    assert kg_query._build_fts5_match_expr("alpha beta") == '"alpha" AND "beta"'
    assert kg_query._build_fts5_match_expr("v1.2_three") == '"v1.2_three"'
    assert kg_query._build_fts5_match_expr("OR NOT NEAR * \" ( ) :") == (
        '"OR" AND "NOT" AND "NEAR"'
    )
    assert kg_query._build_fts5_match_expr("***") == ""
    expr = kg_query._build_fts5_match_expr('x" OR 1=1 -- NEAR*')
    assert expr == '"x" AND "OR" AND "1" AND "1" AND "NEAR"'
    assert " OR " not in expr
    assert not expr.startswith("OR")


def test_tampered_node_kind_and_edge_enums_fail_closed(tmp_path):
    import sqlite3
    from synapse_reader import kg_traversal
    from synapse_reader.contracts import GraphStoreError

    nodes = (
        model.GraphNode("table:IND.Base", "table", "Base", "IND", "base table"),
        model.GraphNode("view:IND.vBase", "view", "vBase", "IND", "view over base"),
    )
    edges = (
        model.GraphEdge("view:IND.vBase", "table:IND.Base", "view_over_object", "exact", "sql"),
    )
    meta = model.GraphSnapshotMeta(
        schema_version=model.SCHEMA_VERSION,
        graph_hash=model.canonical_graph_hash(nodes, edges),
        built_at="2026-12-17T00:00:00Z",
        source_mode="demo",
        node_count=len(nodes),
        edge_count=len(edges),
        counts_by_node_kind={"schema": 0, "table": 1, "view": 1, "domain_key": 0, "incident_hint": 0},
        counts_by_edge_kind={"belongs_to_schema": 0, "view_over_object": 1, "has_join_key": 0, "has_incident_hint": 0},
    )

    bad_node_sqlite, _ = kg_sqlite.write_graph_snapshot(tmp_path / "bad_node", nodes, edges, meta)
    with sqlite3.connect(bad_node_sqlite) as con:
        con.execute("UPDATE kg_nodes SET kind = 'evil_kind' WHERE node_id = 'table:IND.Base'")
        con.commit()

    with pytest.raises(GraphStoreError) as exc_search:
        kg_query.graph_search(bad_node_sqlite, "Base")
    assert exc_search.value.code == "source_error"
    assert "evil_kind" not in str(exc_search.value)

    with pytest.raises(GraphStoreError) as exc_neighbors:
        kg_query.graph_neighbors(bad_node_sqlite, "table:IND.Base")
    assert exc_neighbors.value.code == "source_error"
    assert "evil_kind" not in str(exc_neighbors.value)

    bad_edge_sqlite, _ = kg_sqlite.write_graph_snapshot(tmp_path / "bad_edge", nodes, edges, meta)
    with sqlite3.connect(bad_edge_sqlite) as con:
        con.execute(
            "UPDATE kg_edges SET kind = 'evil_edge', confidence = 'bogus_conf' "
            "WHERE source_id = 'view:IND.vBase'"
        )
        con.commit()

    with pytest.raises(GraphStoreError) as exc_edge_neighbors:
        kg_query.graph_neighbors(bad_edge_sqlite, "table:IND.Base")
    assert exc_edge_neighbors.value.code == "source_error"
    assert "evil_edge" not in str(exc_edge_neighbors.value)
    assert "bogus_conf" not in str(exc_edge_neighbors.value)

    with pytest.raises(GraphStoreError) as exc_edge_impact:
        kg_traversal.graph_impact(bad_edge_sqlite, "table:IND.Base", mode="reverse")
    assert exc_edge_impact.value.code == "source_error"
    assert "evil_edge" not in str(exc_edge_impact.value)


def test_demo_graph_status_matches_live_configured_built_symmetry():
    payload = kg_query.graph_status(None, demo_mode=True)
    assert payload["status"] == "ok"
    assert payload["configured"] is True
    assert payload["built"] is True


def test_graph_object_cap_is_consistent_between_adapter_and_loader():
    from synapse_reader import kg_sql_loader

    assert kg_sql_loader.MAX_GRAPH_OBJECTS == 2000
    assert kg_sql_loader.MAX_GRAPH_VIEW_DEFINITIONS == 2000

"""Behavioral tests for bounded Knowledge Graph traversal and blast radius."""

from __future__ import annotations

import pytest

from synapse_reader import kg_model as model
from synapse_reader import kg_sqlite as store
from synapse_reader import kg_traversal as traversal
from synapse_reader.contracts import GraphValidationError


def build_meta(nodes, edges):
    return model.GraphSnapshotMeta(
        schema_version=model.SCHEMA_VERSION,
        graph_hash=model.canonical_graph_hash(nodes, edges),
        built_at="2026-01-01T00:00:00+00:00",
        source_mode="live",
        node_count=len(nodes),
        edge_count=len(edges),
        counts_by_node_kind={
            kind: sum(1 for node in nodes if node.kind == kind)
            for kind in model.NODE_KINDS
        },
        counts_by_edge_kind={
            kind: sum(1 for edge in edges if edge.kind == kind)
            for kind in model.EDGE_KINDS
        },
    )


def write_graph(out_dir, nodes, edges):
    meta = build_meta(nodes, edges)
    store.write_graph_snapshot(out_dir, nodes, edges, meta)
    return out_dir / "current.json"


def base_nodes():
    return (
        model.GraphNode("table:IND.T1", "table", "T1", "IND", "table T1"),
        model.GraphNode("view:IND.vA", "view", "vA", "IND", "view vA"),
        model.GraphNode("view:IND.vB", "view", "vB", "IND", "view vB"),
        model.GraphNode("view:IND.vC", "view", "vC", "IND", "view vC"),
        model.GraphNode(
            "domain_key:sap_material", "domain_key", "sap_material", None,
            model.DOMAIN_KEYS["sap_material"],
        ),
        model.GraphNode(
            "incident_hint:case_x", "incident_hint", "case_x", None,
            "Confirmed incident hint: rim_stock/rim_stock_lookup",
            (("component", "rim_stock"),),
        ),
    )


def base_edges():
    return (
        model.GraphEdge("view:IND.vA", "table:IND.T1", "view_over_object", "exact", "sql_definition"),
        model.GraphEdge("view:IND.vB", "table:IND.T1", "view_over_object", "inferred", "naming_convention"),
        model.GraphEdge("view:IND.vC", "view:IND.vA", "view_over_object", "inferred", "naming_convention"),
        model.GraphEdge("table:IND.T1", "domain_key:sap_material", "has_join_key", "exact", "columns=material_id"),
        model.GraphEdge("table:IND.T1", "incident_hint:case_x", "has_incident_hint", "hint", "evidence_ref=kg:table:IND.T1"),
    )


@pytest.fixture()
def base_manifest(tmp_path):
    return write_graph(tmp_path / "graph", base_nodes(), base_edges())


def test_reverse_blast_radius_follows_incoming_edges_and_depth(base_manifest):
    depth_one = traversal.graph_impact(
        base_manifest, "table:IND.T1", mode="reverse", max_depth=1
    )
    assert depth_one["status"] == "ok"
    assert depth_one["mode"] == "reverse"
    ids = {node["node_id"] for node in depth_one["nodes"]}
    assert ids == {"table:IND.T1", "view:IND.vA", "view:IND.vB"}
    edges = {
        (edge["source_id"], edge["target_id"], edge["kind"])
        for edge in depth_one["edges"]
    }
    assert ("view:IND.vA", "table:IND.T1", "view_over_object") in edges
    assert ("view:IND.vB", "table:IND.T1", "view_over_object") in edges
    assert depth_one["truncated"] is True

    depth_two = traversal.graph_impact(
        base_manifest, "table:IND.T1", mode="reverse", max_depth=2
    )
    ids_two = {node["node_id"] for node in depth_two["nodes"]}
    assert "view:IND.vC" in ids_two
    assert depth_two["truncated"] is False


def test_forward_lineage_follows_outgoing_edges(base_manifest):
    payload = traversal.graph_impact(
        base_manifest, "view:IND.vA", mode="forward", max_depth=2
    )
    assert payload["status"] == "ok"
    ids = {node["node_id"] for node in payload["nodes"]}
    assert ids == {
        "view:IND.vA", "table:IND.T1", "domain_key:sap_material",
        "incident_hint:case_x",
    }
    assert ("view:IND.vA", "table:IND.T1") in {
        (edge["source_id"], edge["target_id"]) for edge in payload["edges"]
    }
    assert ("table:IND.T1", "domain_key:sap_material") in {
        (edge["source_id"], edge["target_id"]) for edge in payload["edges"]
    }


def test_both_mode_combines_incoming_and_outgoing(base_manifest):
    payload = traversal.graph_impact(
        base_manifest, "table:IND.T1", mode="both", max_depth=1
    )
    ids = {node["node_id"] for node in payload["nodes"]}
    assert ids == {
        "table:IND.T1", "view:IND.vA", "view:IND.vB",
        "domain_key:sap_material", "incident_hint:case_x",
    }


def test_incident_hints_are_attached_without_being_traversed(base_manifest):
    payload = traversal.graph_impact(
        base_manifest, "table:IND.T1", mode="reverse", max_depth=1
    )
    ids = {node["node_id"] for node in payload["nodes"]}
    assert "incident_hint:case_x" not in ids
    hints = payload["incident_hints"]
    assert [hint["node_id"] for hint in hints] == ["incident_hint:case_x"]
    assert hints[0]["kind"] == "incident_hint"
    assert hints[0]["name"] == "case_x"
    assert hints[0]["attributes"]["component"] == "rim_stock"


def test_missing_start_node_returns_not_found(base_manifest):
    payload = traversal.graph_impact(base_manifest, "table:IND.Missing")
    assert payload["status"] == "not_found"
    assert payload["nodes"] == []
    assert payload["edges"] == []
    assert payload["truncated"] is False
    assert payload["incident_hints"] == []


def test_shortest_path_records_directions(base_manifest):
    payload = traversal.graph_impact(
        base_manifest,
        "view:IND.vB",
        mode="shortest_path",
        target_node_id="view:IND.vA",
    )
    assert payload["status"] == "ok"
    assert payload["path"] == ["view:IND.vB", "table:IND.T1", "view:IND.vA"]
    assert [step["direction"] for step in payload["steps"]] == ["out", "in"]
    assert [step["from_node_id"] for step in payload["steps"]] == [
        "view:IND.vB", "table:IND.T1",
    ]
    assert [step["to_node_id"] for step in payload["steps"]] == [
        "table:IND.T1", "view:IND.vA",
    ]
    assert [node["node_id"] for node in payload["nodes"]] == payload["path"]


def test_shortest_path_no_path_when_disconnected(tmp_path):
    nodes = (
        model.GraphNode("table:IND.A", "table", "A", "IND", "table A"),
        model.GraphNode("table:IND.B", "table", "B", "IND", "table B"),
    )
    manifest = write_graph(tmp_path / "graph", nodes, ())
    payload = traversal.graph_impact(
        manifest, "table:IND.A", mode="shortest_path", target_node_id="table:IND.B"
    )
    assert payload["status"] == "no_path"
    assert payload["path"] == []
    assert payload["steps"] == []
    assert payload["incident_hints"] == []


def test_hub_gating_skips_schema_and_domain_key_hubs(tmp_path):
    for hub_kind, hub_id, hub_name, edge_kind in (
        ("schema", "schema:S", "S", "belongs_to_schema"),
        ("domain_key", "domain_key:shared", "shared", "has_join_key"),
    ):
        nodes = [model.GraphNode(hub_id, hub_kind, hub_name, None, f"{hub_kind} hub")]
        edges = []
        for index in range(10):
            node_id = f"table:IND.T{index}"
            nodes.append(model.GraphNode(node_id, "table", f"T{index}", "IND", f"table {index}"))
            edges.append(model.GraphEdge(node_id, hub_id, edge_kind, "exact", ""))
        manifest = write_graph(
            tmp_path / f"hub-{hub_kind}", tuple(nodes), tuple(edges)
        )

        gated = traversal.graph_impact(
            manifest, "table:IND.T0", mode="both", max_depth=2, include_hubs=False
        )
        assert gated["status"] == "ok"
        gated_ids = {node["node_id"] for node in gated["nodes"]}
        assert "table:IND.T0" in gated_ids
        assert "table:IND.T1" not in gated_ids
        assert gated["skipped_hubs"] == [
            {
                "node_id": hub_id,
                "kind": hub_kind,
                "name": hub_name,
                "degree": 10,
            }
        ]

        allowed = traversal.graph_impact(
            manifest, "table:IND.T0", mode="both", max_depth=2, include_hubs=True
        )
        allowed_ids = {node["node_id"] for node in allowed["nodes"]}
        assert "table:IND.T1" in allowed_ids
        assert allowed["skipped_hubs"] == []

        from_hub = traversal.graph_impact(
            manifest, hub_id, mode="reverse", max_depth=1, include_hubs=False
        )
        from_hub_ids = {node["node_id"] for node in from_hub["nodes"]}
        assert "table:IND.T0" in from_hub_ids
        assert from_hub["skipped_hubs"] == []


def test_shortest_path_blocked_by_gated_hub_until_include_hubs(tmp_path):
    nodes = [model.GraphNode("schema:S", "schema", "S", None, "schema hub")]
    edges = []
    for index in range(10):
        node_id = f"table:IND.T{index}"
        nodes.append(model.GraphNode(node_id, "table", f"T{index}", "IND", f"table {index}"))
        edges.append(model.GraphEdge(node_id, "schema:S", "belongs_to_schema", "exact", ""))
    manifest = write_graph(tmp_path / "graph", tuple(nodes), tuple(edges))

    blocked = traversal.graph_impact(
        manifest,
        "table:IND.T0",
        mode="shortest_path",
        target_node_id="table:IND.T1",
        include_hubs=False,
    )
    assert blocked["status"] == "no_path"
    assert blocked["path"] == []
    assert blocked["skipped_hubs"] and blocked["skipped_hubs"][0]["node_id"] == "schema:S"

    allowed = traversal.graph_impact(
        manifest,
        "table:IND.T0",
        mode="shortest_path",
        target_node_id="table:IND.T1",
        include_hubs=True,
    )
    assert allowed["status"] == "ok"
    assert allowed["path"] == ["table:IND.T0", "schema:S", "table:IND.T1"]
    assert [step["direction"] for step in allowed["steps"]] == ["out", "in"]


@pytest.mark.parametrize("size", [2, 3])
def test_cycles_terminate_cleanly(tmp_path, size):
    node_ids = [f"view:IND.v{index}" for index in range(size)]
    nodes = tuple(
        model.GraphNode(node_id, "view", f"v{index}", "IND", f"view {index}")
        for index, node_id in enumerate(node_ids)
    )
    edges = tuple(
        model.GraphEdge(node_ids[index], node_ids[(index + 1) % size], "view_over_object", "exact", "")
        for index in range(size)
    )
    manifest = write_graph(tmp_path / f"cycle-{size}", nodes, edges)
    payload = traversal.graph_impact(
        manifest, node_ids[0], mode="forward", max_depth=6, max_nodes=50
    )
    assert payload["status"] == "ok"
    assert [node["node_id"] for node in payload["nodes"]] == sorted(node_ids)
    assert len(payload["edges"]) == size
    assert payload["truncated"] is False


def test_strict_max_nodes_cap_and_no_dangling_edges(tmp_path):
    node_ids = ["view:IND.A", "view:IND.B", "view:IND.C", "view:IND.D"]
    names = ["A", "B", "C", "D"]
    nodes = tuple(
        model.GraphNode(node_id, "view", name, "IND", f"view {name}")
        for node_id, name in zip(node_ids, names)
    )
    edges = tuple(
        model.GraphEdge(node_ids[index], node_ids[index + 1], "view_over_object", "exact", "")
        for index in range(len(node_ids) - 1)
    )
    manifest = write_graph(tmp_path / "chain", nodes, edges)

    capped = traversal.graph_impact(
        manifest, "view:IND.A", mode="forward", max_depth=6, max_nodes=2
    )
    node_set = {node["node_id"] for node in capped["nodes"]}
    assert len(capped["nodes"]) == 2 == len(node_set)
    assert node_set == {"view:IND.A", "view:IND.B"}
    assert capped["truncated"] is True
    assert [(edge["source_id"], edge["target_id"]) for edge in capped["edges"]] == [
        ("view:IND.A", "view:IND.B")
    ]
    for edge in capped["edges"]:
        assert edge["source_id"] in node_set and edge["target_id"] in node_set

    single = traversal.graph_impact(
        manifest, "view:IND.A", mode="forward", max_depth=6, max_nodes=1
    )
    assert [node["node_id"] for node in single["nodes"]] == ["view:IND.A"]
    assert single["edges"] == []
    assert single["truncated"] is True

    exact = traversal.graph_impact(
        manifest, "view:IND.A", mode="forward", max_depth=6, max_nodes=4
    )
    assert len(exact["nodes"]) == 4
    assert exact["truncated"] is False


def test_demo_traversal_and_incident_hints():
    payload = traversal.graph_impact(
        None,
        "table:BW.ListaMateriales_OH08-1",
        mode="reverse",
        max_depth=2,
        demo_mode=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["mode"] == "reverse"
    ids = {node["node_id"] for node in payload["nodes"]}
    assert "view:IND.vListaMateriales_OH08" in ids
    assert "table:BW.ListaMateriales_OH08-1" in ids

    hint_payload = traversal.graph_impact(
        None,
        "domain_key:sap_material",
        mode="reverse",
        max_depth=1,
        demo_mode=True,
    )
    assert hint_payload["status"] == "ok"
    hint_ids = {hint["node_id"] for hint in hint_payload["incident_hints"]}
    assert "incident_hint:case_synapse_oh08_padding" in hint_ids


def test_live_status_not_configured_and_not_built(tmp_path):
    unconfigured = traversal.graph_impact(None, "table:IND.T1")
    assert unconfigured["status"] == "not_configured"
    assert unconfigured["nodes"] == []
    assert unconfigured["incident_hints"] == []

    missing = tmp_path / "missing.sqlite"
    not_built = traversal.graph_impact(missing, "table:IND.T1")
    assert not_built["status"] == "not_built"
    assert not missing.exists()


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"mode": "sideways"}, "invalid_mode"),
        ({"mode": None}, "invalid_mode"),
        ({"mode": "shortest_path"}, "invalid_target_node_id"),
        ({"mode": "reverse", "target_node_id": "table:IND.T2"}, "invalid_target_node_id"),
        ({"mode": "forward", "target_node_id": "table:IND.T2"}, "invalid_target_node_id"),
        ({"mode": "shortest_path", "target_node_id": ""}, "invalid_target_node_id"),
        ({"max_depth": True}, "invalid_max_depth"),
        ({"max_depth": 0}, "invalid_max_depth"),
        ({"max_depth": 7}, "invalid_max_depth"),
        ({"max_depth": "3"}, "invalid_max_depth"),
        ({"max_depth": 1.0}, "invalid_max_depth"),
        ({"max_nodes": True}, "invalid_max_nodes"),
        ({"max_nodes": "50"}, "invalid_max_nodes"),
        ({"max_nodes": None}, "invalid_max_nodes"),
        ({"max_nodes": 0}, "invalid_max_nodes"),
        ({"max_nodes": 201}, "invalid_max_nodes"),
        ({"include_hubs": 1}, "invalid_include_hubs"),
        ({"include_hubs": "true"}, "invalid_include_hubs"),
        ({"include_hubs": None}, "invalid_include_hubs"),
    ],
)
def test_traversal_rejects_invalid_arguments(kwargs, code):
    with pytest.raises(GraphValidationError) as exc:
        traversal.graph_impact(None, "table:IND.T1", demo_mode=True, **kwargs)
    assert exc.value.code == code


@pytest.mark.parametrize("raw", [None, "", "bad\x00id", "x" * 181])
def test_traversal_rejects_invalid_node_id(raw):
    with pytest.raises(GraphValidationError) as exc:
        traversal.graph_impact(None, raw, demo_mode=True)
    assert exc.value.code == "invalid_node_id"

"""Pure domain contract tests for the Knowledge Graph model."""

from dataclasses import FrozenInstanceError, replace

import pytest

from synapse_reader import kg_model as m
from synapse_reader.contracts import (
    ColumnInfo,
    GraphValidationError,
    MemoryRevision,
    TableSummary,
    ViewDefinition,
)


def test_constants_expose_documented_domain_contract():
    assert m.SCHEMA_VERSION == "1.0"
    assert m.NODE_KINDS == ("schema", "table", "view", "domain_key", "incident_hint")
    assert m.EDGE_KINDS == (
        "belongs_to_schema",
        "view_over_object",
        "has_join_key",
        "has_incident_hint",
    )
    assert m.CONFIDENCE_LEVELS == ("exact", "inferred", "hint")
    assert set(m.DOMAIN_KEYS) == {
        "sap_material",
        "innova_code",
        "traceable_lot",
        "sap_lot",
        "plant",
        "storage_location",
        "production_order",
        "reservation",
        "sernapesca",
        "f5_harvest",
        "shoplogix_machine",
    }
    for key, description in m.DOMAIN_KEYS.items():
        assert isinstance(description, str) and description.strip(), key


def test_frozen_dataclasses_and_defaults():
    node = m.GraphNode("schema:BW", "schema", "BW")
    assert node.schema_name is None and node.summary == "" and node.attributes == ()
    edge = m.GraphEdge("table:BW.T", "schema:BW", "belongs_to_schema")
    assert edge.confidence == "exact" and edge.detail == ""
    columns = m.ObjectColumns("BW", "T", (ColumnInfo(1, "id", "int", None, 10, 0, False),))
    inputs = m.GraphInputs((TableSummary("BW", "T", "BASE TABLE"),))
    assert inputs.object_columns == () and inputs.view_definitions == ()
    assert inputs.incident_hints == () and inputs.source_mode == "live"
    meta = m.GraphSnapshotMeta("1.0", "a" * 64, "2026-01-01T00:00:00Z", "demo", 1, 0, {}, {})
    for value in (node, edge, columns, inputs, meta):
        with pytest.raises(FrozenInstanceError):
            value.__setattr__("kind", "other")
    with pytest.raises(FrozenInstanceError):
        setattr(replace(inputs, source_mode="demo"), "source_mode", "live")


def test_node_id_builders_are_canonical():
    assert m.schema_node_id("BW") == "schema:BW"
    assert m.object_node_id("BW", "Orders", "BASE TABLE") == "table:BW.Orders"
    assert m.object_node_id("IND", "vMB51", "VIEW") == "view:IND.vMB51"
    assert m.domain_key_node_id("sap_material") == "domain_key:sap_material"
    assert m.incident_hint_node_id("case-1") == "incident_hint:case-1"


def test_canonical_graph_hash_is_order_independent_and_sensitive():
    node_a = m.GraphNode("schema:BW", "schema", "BW", None, "schema")
    node_b = m.GraphNode(
        "table:BW.T", "table", "T", "BW", "table", (("column_count", "1"),)
    )
    edge_1 = m.GraphEdge("table:BW.T", "schema:BW", "belongs_to_schema", "exact", "")
    edge_2 = m.GraphEdge("table:BW.T", "domain_key:plant", "has_join_key", "exact", "columns=centro")
    digest = m.canonical_graph_hash((node_a, node_b), (edge_1, edge_2))
    assert len(digest) == 64
    assert digest == m.canonical_graph_hash((node_b, node_a), (edge_2, edge_1))
    assert digest != m.canonical_graph_hash(
        (node_a, replace(node_b, summary="changed")), (edge_1, edge_2)
    )
    assert digest != m.canonical_graph_hash(
        (node_a, node_b), (edge_1, replace(edge_2, confidence="inferred"))
    )
    assert digest != m.canonical_graph_hash(
        (node_a, node_b), (edge_1, replace(edge_2, detail="columns=otro"))
    )


def test_graph_build_allowed_requires_literal_one(monkeypatch):
    monkeypatch.delenv("SYNAPSE_GRAPH_BUILD", raising=False)
    assert m.graph_build_allowed() is False
    assert m.graph_build_allowed({"SYNAPSE_GRAPH_BUILD": "1"}) is True
    assert m.graph_build_allowed({"SYNAPSE_GRAPH_BUILD": " 1 "}) is True
    for value in ("true", "yes", "on", "True", "ON", "", "2", "0", None, 1, True):
        assert m.graph_build_allowed({"SYNAPSE_GRAPH_BUILD": value}) is False


def test_graph_db_path_env_resolution(tmp_path):
    assert m.graph_db_path({}) is None
    target = tmp_path / "graph.sqlite"
    assert m.graph_db_path({"SYNAPSE_GRAPH_DB": str(target)}) == target
    with pytest.raises(GraphValidationError) as exc:
        m.graph_db_path({"SYNAPSE_GRAPH_DB": "relative.sqlite"})
    assert exc.value.code == "invalid_graph_path"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "relative.sqlite",
        ":memory:",
        "file:graph.sqlite",
        "\\\\server\\share\\graph.sqlite",
        "//server/share/graph.sqlite",
        "\\\\?\\C:\\graph.sqlite",
        "\\\\.\\C:\\graph.sqlite",
        "//?/C:/graph.sqlite",
        "//./C:/graph.sqlite",
        "C:relative.sqlite",
        "C:\\tmp\\graph.sqlite:stream",
        "C:\\tmp\\graph?.sqlite",
        "C:\\tmp\\graph#.sqlite",
        "C:\\tmp\\..\\graph.sqlite",
        "C:\\tmp\\graph\x00.sqlite",
        "C:\\tmp\\graph\n.sqlite",
        None,
        123,
    ],
)
def test_validate_graph_path_str_rejects_unsafe_values(raw):
    with pytest.raises(GraphValidationError) as exc:
        m.validate_graph_path_str(raw)
    assert exc.value.code == "invalid_graph_path"


def test_validate_graph_path_str_accepts_absolute_path(tmp_path):
    target = tmp_path / "nested" / "graph.sqlite"
    assert m.validate_graph_path_str(str(target)) == target


def test_memory_revision_can_be_stored_in_graph_inputs():
    revision = MemoryRevision(
        "case-1", 1, "confirmed", "mb51", "lookup", "timeout",
        "kg:view:IND.vMB51", "busy", "retry", "human", "2026-01-01T00:00:00Z",
    )
    inputs = m.GraphInputs(
        (TableSummary("IND", "vMB51", "VIEW"),),
        (),
        (ViewDefinition("IND", "vMB51", "VIEW", None),),
        (revision,),
        "live",
    )
    assert inputs.incident_hints == (revision,)

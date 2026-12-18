"""Behavioral tests for the multi-signal Knowledge Graph builder and CLI."""

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from synapse_reader import kg_build as builder
from synapse_reader import kg_model as model
from synapse_reader import kg_sqlite
from synapse_reader.contracts import (
    ColumnInfo,
    MemoryRevision,
    TableSummary,
    ViewDefinition,
)


def col(position, name):
    return ColumnInfo(position, name, "nvarchar", 50, None, None, True)


def base_inputs():
    objects = (
        TableSummary("BW", "StockRIM", "BASE TABLE"),
        TableSummary("IND", "vStockRIM", "VIEW"),
        TableSummary("IND", "BaseTable", "BASE TABLE"),
        TableSummary("BW", "BaseTable", "BASE TABLE"),
        TableSummary("IND", "BaseTable_HST", "BASE TABLE"),
        TableSummary("IND", "vBaseTable", "VIEW"),
        TableSummary("IND", "vBaseTable_HST", "VIEW"),
        TableSummary("IND", "vMB51", "VIEW"),
        TableSummary("IND", "MB51", "BASE TABLE"),
        TableSummary("IND", "vMB51Consumos", "VIEW"),
        TableSummary("IND", "vZPR_CONSULTA_ETIQ_N", "VIEW"),
        TableSummary("IND", "vMB51Log", "VIEW"),
        TableSummary("IND_GOLD", "SHOPLOGIX_FACT_PAROS", "VIEW"),
        TableSummary("BW", "vStatusOrdenesCO_OH14_V2", "VIEW"),
        TableSummary("dbo", "Hidden", "BASE TABLE"),
    )
    object_columns = (
        model.ObjectColumns("IND", "BaseTable", (
            col(1, "Código SAP material"),
            col(2, "Número_de_lote"),
            col(3, "Almacén"),
            col(4, "material_id"),
            col(5, "id_usuario"),
            col(6, "Nombre_Usuario"),
            col(7, "Addr1"),
            col(8, "Ernam"),
            col(9, "McName1"),
            col(10, "User4"),
        )),
        model.ObjectColumns("BW", "StockRIM", (
            col(1, "material_id"),
            col(2, "centro"),
            col(3, "id_usuario"),
        )),
        model.ObjectColumns("IND_GOLD", "SHOPLOGIX_FACT_PAROS", (
            col(1, "material_id"),
            col(2, "maquina"),
            col(3, "fecha_paro"),
        )),
        model.ObjectColumns("IND", "vMB51", (
            col(1, "material_id"),
            col(2, "centro"),
        )),
    )
    view_definitions = (
        ViewDefinition(
            "IND", "vZPR_CONSULTA_ETIQ_N", "VIEW",
            "CREATE VIEW [IND].[vZPR_CONSULTA_ETIQ_N] AS "
            "SELECT * FROM [IND].[vMB51] JOIN [IND].[BaseTable] ON 1 = 1 "
            "LEFT JOIN [dbo].[Hidden] ON 1 = 1 -- FROM [IND].[vZPR_CONSULTA_ETIQ_N]",
        ),
        ViewDefinition("IND", "vStockRIM", "VIEW", None),
        ViewDefinition("IND", "vBaseTable", "VIEW", None),
        ViewDefinition("IND", "vBaseTable_HST", "VIEW", None),
        ViewDefinition("IND", "vMB51Consumos", "VIEW", None),
        ViewDefinition("IND", "vMB51", "VIEW", None),
        ViewDefinition("IND", "vMB51Log", "VIEW", None),
        ViewDefinition("BW", "vStatusOrdenesCO_OH14_V2", "VIEW", None),
        ViewDefinition("IND_GOLD", "SHOPLOGIX_FACT_PAROS", "VIEW", None),
    )
    hints = (
        MemoryRevision(
            "case_rim", 1, "confirmed", "rim_stock", "rim_stock_lookup", "mixed_base_uom",
            "kg:view:IND.vStockRIM", "mixed_uom_rows", "suppress_cross_uom_total", "human",
            "2026-12-12T14:30:00Z",
        ),
        MemoryRevision(
            "case_pending", 1, "pending", "sap_material", "material_master_lookup", "missing",
            "kg:view:IND.vBaseTable", None, None, None, "2026-12-10T09:15:00Z",
        ),
        MemoryRevision(
            "case_rejected", 1, "rejected", "mb51", "mb51_lookup", "missing",
            "kg:view:IND.vMB51", "bad", "ignore", "human", "2026-12-11T09:15:00Z",
        ),
        MemoryRevision(
            "case_ai", 1, "confirmed", "mb51", "mb51_lookup", "missing",
            "kg:view:IND.vMB51", "bad", "ignore", "ai", "2026-12-11T10:15:00Z",
        ),
        MemoryRevision(
            "case_mb51", 2, "confirmed", "mb51", "mb51_lookup", "empty",
            "kg:view:IND.vMB51", "empty_rows", "retry", "human", "2026-12-13T10:00:00Z",
        ),
        MemoryRevision(
            "case_labels", 1, "confirmed", "emitted_labels", "labels_lookup", "missing_weight",
            "synapse:labels:1", "template", "fix_template", "human", "2026-12-14T10:00:00Z",
        ),
        MemoryRevision(
            "case_status", 1, "confirmed", "order_status", "order_lookup", "no_match",
            "synapse:orders:1", "missing_order", "review", "human", "2026-12-15T10:00:00Z",
        ),
        MemoryRevision(
            "case_shoplogix", 1, "confirmed", "shoplogix", "downtime_lookup", "no_rows",
            "synapse:shoplogix:1", "empty_window", "widen", "human", "2026-12-16T10:00:00Z",
        ),
    )
    return model.GraphInputs(objects, object_columns, view_definitions, hints, "live")


STAMP = "2026-01-01T00:00:00+00:00"


def test_signal1_schemas_objects_and_pii_exclusion():
    nodes, edges, meta = builder.build_graph(base_inputs(), built_at=STAMP)
    by_id = {node.node_id: node for node in nodes}
    assert "schema:BW" in by_id and "schema:IND" in by_id and "schema:IND_GOLD" in by_id
    assert "schema:dbo" not in by_id and "table:dbo.Hidden" not in by_id
    view = by_id["view:IND.vZPR_CONSULTA_ETIQ_N"]
    assert view.kind == "view" and view.schema_name == "IND"
    attrs = dict(view.attributes)
    assert attrs["object_type"] == "VIEW"
    assert attrs["column_count"] == "0"
    assert "schema" in view.summary.lower() and "view" in view.summary.lower()
    table = by_id["table:IND.BaseTable"]
    table_attrs = dict(table.attributes)
    assert table_attrs["object_type"] == "BASE TABLE"
    assert table_attrs["column_count"] == "10"
    sample = table_attrs["columns_sample"]
    for excluded in ("id_usuario", "Nombre_Usuario", "Addr1", "Ernam", "McName1", "User4"):
        assert excluded not in sample
    assert "Código SAP material" in sample
    belongs = {
        (edge.source_id, edge.target_id)
        for edge in edges
        if edge.kind == "belongs_to_schema"
    }
    assert ("table:IND.BaseTable", "schema:IND") in belongs
    assert ("view:IND.vMB51", "schema:IND") in belongs
    assert all(edge.confidence == "exact" for edge in edges if edge.kind == "belongs_to_schema")
    assert meta.node_count == len(nodes) and meta.edge_count == len(edges)
    assert meta.counts_by_node_kind["schema"] == 3
    assert meta.counts_by_edge_kind["belongs_to_schema"] == len(belongs)


def test_signal2_sql_view_lineage():
    nodes, edges, _ = builder.build_graph(base_inputs(), built_at=STAMP)
    node_ids = {node.node_id for node in nodes}
    sql_edges = {
        (edge.source_id, edge.target_id)
        for edge in edges
        if edge.kind == "view_over_object" and edge.detail == "sql_definition"
    }
    assert sql_edges == {
        ("view:IND.vZPR_CONSULTA_ETIQ_N", "view:IND.vMB51"),
        ("view:IND.vZPR_CONSULTA_ETIQ_N", "table:IND.BaseTable"),
    }
    for edge in edges:
        if edge.detail == "sql_definition":
            assert edge.confidence == "exact"
            assert edge.source_id != edge.target_id
            assert edge.source_id in node_ids and edge.target_id in node_ids


def test_signal3_naming_lineage_when_view_sql_is_missing():
    nodes, edges, _ = builder.build_graph(base_inputs(), built_at=STAMP)
    inferred = {
        (edge.source_id, edge.target_id)
        for edge in edges
        if edge.kind == "view_over_object" and edge.detail == "naming_convention"
    }
    assert inferred == {
        ("view:IND.vStockRIM", "table:BW.StockRIM"),
        ("view:IND.vBaseTable", "table:IND.BaseTable"),
        ("view:IND.vBaseTable", "table:IND.BaseTable_HST"),
        ("view:IND.vBaseTable_HST", "table:IND.BaseTable"),
        ("view:IND.vBaseTable_HST", "table:IND.BaseTable_HST"),
        ("view:IND.vMB51Consumos", "view:IND.vMB51"),
        ("view:IND.vMB51", "table:IND.MB51"),
        ("view:IND.vMB51Log", "view:IND.vMB51"),
    }
    assert ("view:IND.vBaseTable", "table:BW.BaseTable") not in inferred
    for edge in edges:
        if edge.detail == "naming_convention":
            assert edge.confidence == "inferred"
            assert edge.source_id != edge.target_id


def test_signal3_mb51_fallback_and_no_self_loop():
    inputs = model.GraphInputs((
        TableSummary("IND", "vMB51Ingresos", "VIEW"),
        TableSummary("IND", "MB51", "BASE TABLE"),
        TableSummary("IND", "v", "VIEW"),
    ), (), ())
    _, edges, _ = builder.build_graph(inputs, built_at=STAMP)
    inferred = {
        (edge.source_id, edge.target_id)
        for edge in edges
        if edge.kind == "view_over_object"
    }
    assert inferred == {("view:IND.vMB51Ingresos", "table:IND.MB51")}


def test_signal3_exact_edge_blocks_duplicate_inferred_pair():
    inputs = model.GraphInputs(
        (
            TableSummary("IND", "BaseTable", "BASE TABLE"),
            TableSummary("IND", "vBaseTable", "VIEW"),
        ),
        (),
        (
            ViewDefinition(
                "IND", "vBaseTable", "VIEW",
                "CREATE VIEW [IND].[vBaseTable] AS SELECT * FROM [IND].[BaseTable]",
            ),
        ),
    )
    _, edges, _ = builder.build_graph(inputs, built_at=STAMP)
    pairs = [
        (edge.source_id, edge.target_id, edge.detail)
        for edge in edges
        if edge.kind == "view_over_object"
    ]
    assert pairs == [("view:IND.vBaseTable", "table:IND.BaseTable", "sql_definition")]


def test_signal4_join_keys_with_accents_and_spaces():
    nodes, edges, _ = builder.build_graph(base_inputs(), built_at=STAMP)
    node_ids = {node.node_id for node in nodes}
    join_edges = {
        (edge.source_id, edge.target_id): edge
        for edge in edges
        if edge.kind == "has_join_key"
    }
    assert node_ids >= {
        "domain_key:sap_material", "domain_key:sap_lot", "domain_key:storage_location",
        "domain_key:plant", "domain_key:shoplogix_machine",
    }
    assert "domain_key:sernapesca" not in node_ids
    edge = join_edges[("table:IND.BaseTable", "domain_key:sap_material")]
    assert edge.confidence == "exact"
    assert edge.detail == "columns=Código SAP material,material_id"
    assert join_edges[("table:IND.BaseTable", "domain_key:sap_lot")].detail == "columns=Número_de_lote"
    assert join_edges[("table:IND.BaseTable", "domain_key:storage_location")].detail == "columns=Almacén"
    assert join_edges[("table:BW.StockRIM", "domain_key:sap_material")].detail == "columns=material_id"
    assert join_edges[("table:BW.StockRIM", "domain_key:plant")].detail == "columns=centro"
    assert join_edges[("view:IND_GOLD.SHOPLOGIX_FACT_PAROS", "domain_key:shoplogix_machine")].detail == "columns=maquina"
    assert all(edge.source_id != edge.target_id for edge in join_edges.values())


def test_signal5_only_confirmed_human_hints_bridge():
    nodes, edges, _ = builder.build_graph(base_inputs(), built_at=STAMP)
    hint_nodes = {node.node_id: node for node in nodes if node.kind == "incident_hint"}
    assert set(hint_nodes) == {
        "incident_hint:case_rim",
        "incident_hint:case_mb51",
        "incident_hint:case_labels",
        "incident_hint:case_status",
        "incident_hint:case_shoplogix",
    }
    for excluded in ("case_pending", "case_rejected", "case_ai"):
        assert f"incident_hint:{excluded}" not in hint_nodes
    assert hint_nodes["incident_hint:case_mb51"].attributes[0][1] == "2"
    links = {
        (edge.source_id, edge.target_id)
        for edge in edges
        if edge.kind == "has_incident_hint"
    }
    assert links == {
        ("view:IND.vStockRIM", "incident_hint:case_rim"),
        ("domain_key:sap_material", "incident_hint:case_rim"),
        ("view:IND.vMB51", "incident_hint:case_mb51"),
        ("view:IND.vZPR_CONSULTA_ETIQ_N", "incident_hint:case_labels"),
        ("view:BW.vStatusOrdenesCO_OH14_V2", "incident_hint:case_status"),
        ("domain_key:shoplogix_machine", "incident_hint:case_shoplogix"),
    }
    for edge in edges:
        if edge.kind == "has_incident_hint":
            assert edge.confidence == "hint"
    assert all(
        (edge.target_id in hint_nodes)
        for edge in edges
        if edge.kind == "has_incident_hint"
    )


def test_build_is_deterministic_and_order_independent():
    first_inputs = base_inputs()
    second_inputs = replace(
        first_inputs,
        objects=tuple(reversed(first_inputs.objects)),
        object_columns=tuple(
            model.ObjectColumns(item.schema, item.name, tuple(reversed(item.columns)))
            for item in reversed(first_inputs.object_columns)
        ),
        view_definitions=tuple(reversed(first_inputs.view_definitions)),
        incident_hints=tuple(reversed(first_inputs.incident_hints)),
    )
    nodes_a, edges_a, meta_a = builder.build_graph(first_inputs, built_at=STAMP)
    nodes_b, edges_b, meta_b = builder.build_graph(second_inputs, built_at=STAMP)
    assert nodes_a == nodes_b
    assert edges_a == edges_b
    assert meta_a == meta_b
    fields_a = builder.build_object_fields(first_inputs)
    assert fields_a == builder.build_object_fields(second_inputs)
    assert meta_a.graph_hash == model.canonical_graph_hash(nodes_a, edges_a, fields_a)
    assert meta_a.schema_version == "1.1"
    assert meta_a.built_at == STAMP
    assert meta_a.source_mode == "live"
    assert [node.node_id for node in nodes_a] == sorted(node.node_id for node in nodes_a)
    assert [(e.source_id, e.target_id, e.kind) for e in edges_a] == sorted(
        (e.source_id, e.target_id, e.kind) for e in edges_a
    )
    assert nodes_b[0].attributes == nodes_a[0].attributes


def test_build_default_timestamp_is_iso_utc():
    _, _, meta = builder.build_graph(base_inputs())
    parsed = datetime.fromisoformat(meta.built_at)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0


def test_demo_inputs_and_cli_end_to_end(tmp_path, capsys, monkeypatch):
    inputs = builder.build_demo_graph_inputs()
    assert inputs.source_mode == "demo"
    assert any(item.schema == "IND" and item.name == "vMB51" for item in inputs.objects)
    assert any(item.case_id == "case_synapse_rim_uom_conflict" for item in inputs.incident_hints)
    assert any(item.case_id == "case_synapse_oh08_padding" for item in inputs.incident_hints)
    nodes, _, meta = builder.build_graph(inputs, built_at=STAMP)
    node_ids = {node.node_id for node in nodes}
    assert {"schema:BW", "schema:IND", "schema:IND_GOLD", "view:IND.vMB51"} <= node_ids
    assert "incident_hint:case_synapse_rim_uom_conflict" in node_ids
    assert "incident_hint:case_synapse_oh08_padding" in node_ids
    assert "incident_hint:case_synapse_label_expiry_rejected" not in node_ids

    out_dir = tmp_path / "demo-graph"
    assert builder.main(["--demo", "--out-dir", str(out_dir)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["node_count"] == meta.node_count
    assert payload["edge_count"] == meta.edge_count
    assert payload["graph_hash"] == meta.graph_hash
    assert payload["sqlite_file"].endswith(".sqlite")
    assert payload["manifest_file"].endswith("current.json")
    with kg_sqlite.open_graph_readonly(out_dir / "current.json") as opened:
        assert opened is not None
        con, path, opened_meta = opened
        assert path.name == payload["sqlite_file"].split("\\")[-1].split("/")[-1]
        assert opened_meta["source_mode"] == "demo"
        assert con.execute("SELECT COUNT(*) FROM kg_nodes").fetchone()[0] == meta.node_count
        assert con.execute("SELECT COUNT(*) FROM kg_object_fields").fetchone()[0] > 0


def test_build_object_fields_indexes_catalog_columns_and_skips_sensitive():
    inputs = base_inputs()
    fields = builder.build_object_fields(inputs)
    by_key = {(field.node_id, field.field_name): field for field in fields}
    base_node = "table:IND.BaseTable"
    assert (base_node, "Código SAP material") in by_key
    assert (base_node, "Número_de_lote") in by_key
    assert (base_node, "Almacén") in by_key
    assert (base_node, "material_id") in by_key
    for secret in ("id_usuario", "Nombre_Usuario", "Addr1", "Ernam", "McName1", "User4"):
        assert (base_node, secret) not in by_key
    for field in fields:
        assert field.node_id != "table:dbo.Hidden"
        if field.node_id == base_node:
            assert field.field_source == "catalog_column"
            assert field.search_text == model.field_search_text(field.field_name)
    assert [field for field in fields] == sorted(
        fields,
        key=lambda field: (field.node_id, field.field_name.casefold(), field.field_name),
    )


def test_build_object_fields_indexes_view_sql_and_skips_wildcards_sensitive():
    objects = (
        TableSummary("IND", "Base", "BASE TABLE"),
        TableSummary("IND", "vReport", "VIEW"),
        TableSummary("IND", "vNoSql", "VIEW"),
    )
    view_definitions = (
        ViewDefinition(
            "IND", "vReport", "VIEW",
            "CREATE VIEW [IND].[vReport] AS "
            "SELECT b.material_id AS [CodigoMaterial], "
            "b.codigo_material AS [Codigo SAP material], "
            "b.id_usuario AS [id_usuario], *, b.cantidad + 1 "
            "FROM [IND].[Base] AS b",
        ),
        ViewDefinition("IND", "vNoSql", "VIEW", None),
        ViewDefinition("IND", "vHidden", "VIEW", "SELECT x.foo AS HiddenField FROM [dbo].[Hidden] x"),
    )
    inputs = model.GraphInputs(
        objects, (), view_definitions, (), "live"
    )
    fields = builder.build_object_fields(inputs)
    pairs = {
        (field.node_id, field.field_name, field.field_source) for field in fields
    }
    assert pairs == {
        ("view:IND.vReport", "CodigoMaterial", "sql_select"),
        ("view:IND.vReport", "Codigo SAP material", "sql_select"),
    }
    encoded = repr(fields)
    for forbidden in ("id_usuario", "HiddenField", "cantidad", "*"):
        assert forbidden not in encoded


def test_build_object_fields_prefers_catalog_column_source_and_skips_unsafe():
    objects = (
        TableSummary("IND", "vReport", "VIEW"),
        TableSummary("IND", "Wide", "BASE TABLE"),
    )
    object_columns = (
        model.ObjectColumns(
            "IND", "vReport", (col(1, "CodigoMaterial"), col(2, "material_id")),
        ),
        model.ObjectColumns(
            "IND", "Wide",
            (
                col(1, "bad;drop"),
                col(2, "[bracketed]"),
                col(3, "with.dot"),
                col(4, "line\nbreak"),
                col(5, "a" * 200),
                col(6, "CampoValido"),
                col(7, "id_usuario"),
            ),
        ),
    )
    view_definitions = (
        ViewDefinition(
            "IND", "vReport", "VIEW",
            "CREATE VIEW [IND].[vReport] AS "
            "SELECT x.otro AS CodigoMaterial, x.material_id AS material_id "
            "FROM [IND].[Base] AS x",
        ),
    )
    inputs = model.GraphInputs(objects, object_columns, view_definitions, (), "live")
    fields = builder.build_object_fields(inputs)
    pairs = {
        (field.node_id, field.field_name, field.field_source) for field in fields
    }
    assert pairs == {
        ("view:IND.vReport", "CodigoMaterial", "catalog_column"),
        ("view:IND.vReport", "material_id", "catalog_column"),
        ("table:IND.Wide", "CampoValido", "catalog_column"),
    }


def test_build_object_fields_caps_per_node_and_total(monkeypatch):
    objects = (
        TableSummary("BW", "Wide", "BASE TABLE"),
        TableSummary("IND", "Other", "BASE TABLE"),
    )
    object_columns = (
        model.ObjectColumns(
            "BW", "Wide",
            tuple(col(index + 1, f"field_{index}") for index in range(5)),
        ),
        model.ObjectColumns("IND", "Other", (col(1, "alpha"), col(2, "beta"))),
    )
    monkeypatch.setattr(model, "MAX_OBJECT_FIELDS_PER_NODE", 2)
    monkeypatch.setattr(model, "MAX_GRAPH_OBJECT_FIELDS", 3)
    fields = builder.build_object_fields(
        model.GraphInputs(objects, object_columns, (), (), "live")
    )
    assert [(field.node_id, field.field_name) for field in fields] == [
        ("table:BW.Wide", "field_0"),
        ("table:BW.Wide", "field_1"),
        ("table:IND.Other", "alpha"),
    ]


def test_build_meta_hash_changes_when_only_view_sql_fields_change():
    objects = (
        TableSummary("IND", "Base", "BASE TABLE"),
        TableSummary("IND", "vReport", "VIEW"),
    )

    def inputs_with_alias(alias):
        return model.GraphInputs(
            objects,
            (),
            (
                ViewDefinition(
                    "IND", "vReport", "VIEW",
                    "CREATE VIEW [IND].[vReport] AS "
                    f"SELECT b.material_id AS {alias} FROM [IND].[Base] AS b",
                ),
            ),
            (),
            "live",
        )

    inputs_a = inputs_with_alias("CampoUno")
    inputs_b = inputs_with_alias("CampoDos")
    nodes_a, edges_a, meta_a = builder.build_graph(inputs_a, built_at=STAMP)
    nodes_b, edges_b, meta_b = builder.build_graph(inputs_b, built_at=STAMP)
    assert nodes_a == nodes_b
    assert edges_a == edges_b
    fields_a = builder.build_object_fields(inputs_a)
    fields_b = builder.build_object_fields(inputs_b)
    assert fields_a != fields_b
    assert meta_a.graph_hash == model.canonical_graph_hash(nodes_a, edges_a, fields_a)
    assert meta_a.graph_hash != meta_b.graph_hash


def test_demo_fields_are_deterministic_with_camelcase_and_diacritics():
    inputs = builder.build_demo_graph_inputs()
    fields = builder.build_object_fields(inputs)
    assert fields == builder.build_object_fields(inputs)
    view_fields = {
        (field.field_name, field.field_source)
        for field in fields
        if field.node_id == "view:IND.vZPR_CONSULTA_ETIQ_N"
    }
    assert ("FechaProcesoLote", "catalog_column") in view_fields
    assert ("CódigoPlanta", "catalog_column") in view_fields


def test_cli_live_rejects_missing_env_gates_without_touching_disk(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.delenv("SYNAPSE_GRAPH_BUILD", raising=False)
    monkeypatch.delenv("SYNAPSE_LIVE_SQL", raising=False)
    out_dir = tmp_path / "live-graph"
    assert builder.main(["--out-dir", str(out_dir)]) != 0
    err = capsys.readouterr().err
    assert "SYNAPSE_GRAPH_BUILD" in err
    assert not out_dir.exists()

    monkeypatch.setenv("SYNAPSE_GRAPH_BUILD", "1")
    assert builder.main(["--out-dir", str(out_dir)]) != 0
    err = capsys.readouterr().err
    assert "SYNAPSE_LIVE_SQL" in err
    assert not out_dir.exists()

    monkeypatch.setenv("SYNAPSE_GRAPH_BUILD", "true")
    monkeypatch.setenv("SYNAPSE_LIVE_SQL", "1")
    assert builder.main(["--out-dir", str(out_dir)]) != 0
    err = capsys.readouterr().err
    assert "SYNAPSE_GRAPH_BUILD" in err
    assert not out_dir.exists()

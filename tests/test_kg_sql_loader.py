"""Behavioral tests for the catalog-only Knowledge Graph metadata loader."""

import itertools
from contextlib import closing

import pytest

from synapse_reader import adapter
from synapse_reader import incident_memory_sqlite as memory_store
from synapse_reader import kg_build
from synapse_reader import kg_sql_loader as loader
from synapse_reader.contracts import (
    ColumnInfo,
    MemoryRecordRequest,
    SourceUnavailable,
    TableSummary,
    ViewDefinition,
)
from synapse_reader.demo import DemoCatalog


class FakeError(Exception):
    pass


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, *args):
        self.connection._execute(sql, args)

    def fetchall(self):
        return list(self.connection.rows)

    def fetchone(self):
        return next(iter(self.connection.rows), None)

    def fetchmany(self, size):
        return list(itertools.islice(self.connection.rows, size))

    def close(self):
        self.connection.closed = True


class FakeConnection(FakeCursor):
    def __init__(self, answers, endpoint=("LAB", "data")):
        self.answers = iter(([endpoint], *answers))
        self.calls = []
        self.rows = []
        self.closed = False

    def cursor(self):
        assert self.timeout == 30
        return FakeCursor(self)

    def _execute(self, sql, args):
        assert sql.count("?") == len(args)
        if not self.calls:
            assert sql == "SELECT @@SERVERNAME, DB_NAME()"
        self.calls.append((sql, args))
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        self.rows = tuple(answer)

    def close(self):
        self.closed = True


class FakeDriver:
    Error = FakeError

    def __init__(self, connection):
        self.connection = connection

    def drivers(self):
        return ["ODBC Driver 18 for SQL Server"]

    def connect(self, string, **options):
        return self.connection


ENV = {"SYNAPSE_LIVE_SQL": "1", "SYNAPSE_SERVER": "Lab", "SYNAPSE_DATABASE": "Data"}


def test_loader_from_demo_catalog():
    inputs = loader.load_live_graph_inputs(DemoCatalog())
    assert inputs.source_mode == "demo"
    assert inputs.incident_hints == ()
    objects = {(item.schema, item.name): item for item in inputs.objects}
    assert ("IND", "vMB51") in objects and objects[("IND", "vMB51")].table_type == "VIEW"
    assert all(item.schema in ("BW", "IND", "IND_GOLD") for item in inputs.objects)
    columns = {(item.schema, item.name): item.columns for item in inputs.object_columns}
    assert [column.name for column in columns[("IND", "vMB51")]] == [
        "material_id", "codigo_material", "centro", "id_usuario",
    ]
    definitions = {(item.schema, item.name): item for item in inputs.view_definitions}
    assert definitions[("IND", "vMB51")].definition_sql is not None
    assert definitions[("IND", "vMB51")].table_type == "VIEW"
    assert all(item.table_type == "VIEW" for item in inputs.view_definitions)
    assert any(
        field.node_id == "view:IND.vZPR_CONSULTA_ETIQ_N"
        for field in kg_build.build_object_fields(inputs)
    )
    nodes, edges, _ = kg_build.build_graph(inputs, built_at="2026-01-01T00:00:00+00:00")
    node_ids = {node.node_id for node in nodes}
    assert "view:IND.vMB51" in node_ids
    assert any(edge.kind == "has_join_key" for edge in edges)


def test_synapse_catalog_bulk_metadata_uses_three_bounded_queries_and_tolerates_none_views():
    connection = FakeConnection([
        [
            ("IND", "vStockRIM", "VIEW"),
            ("IND", "StockRIM", "BASE TABLE"),
            ("BW", "Mixed", "VIEW"),
        ],
        [
            ("IND", "StockRIM", 1, "Código SAP material", "nvarchar", 50, None, None, "YES"),
            ("IND", "StockRIM", 2, "Almacén", "nvarchar", 20, None, None, "YES"),
            ("IND", "vStockRIM", 1, "material_id", "int", None, 10, 0, "NO"),
        ],
        [
            ("IND", "vStockRIM", None),
            ("BW", "Mixed", None),
        ],
    ])
    catalog = adapter.SynapseCatalog(
        environ=ENV, odbc=FakeDriver(connection), token_loader=iter(("t",)).__next__
    )
    inputs = loader.load_live_graph_inputs(catalog)
    assert inputs.source_mode == "live"
    assert connection.calls[0][0] == "SELECT @@SERVERNAME, DB_NAME()"
    assert len(connection.calls) == 4
    queries = [sql for sql, _ in connection.calls[1:]]
    assert "INFORMATION_SCHEMA.TABLES" in queries[0]
    assert "INFORMATION_SCHEMA.COLUMNS" in queries[1]
    assert "sys.sql_modules" in queries[2]
    for sql in queries:
        assert "BW" in sql and "IND" in sql and "IND_GOLD" in sql
        assert "TOP (" in sql
    assert connection.closed
    objects = {(item.schema, item.name): item for item in inputs.objects}
    assert set(objects) == {("IND", "vStockRIM"), ("IND", "StockRIM"), ("BW", "Mixed")}
    assert objects[("IND", "StockRIM")].table_type == "BASE TABLE"
    columns = {(item.schema, item.name): item.columns for item in inputs.object_columns}
    assert columns[("IND", "StockRIM")] == (
        ColumnInfo(1, "Código SAP material", "nvarchar", 50, None, None, True),
        ColumnInfo(2, "Almacén", "nvarchar", 20, None, None, True),
    )
    definitions = {(item.schema, item.name): item for item in inputs.view_definitions}
    assert set(definitions) == {("IND", "vStockRIM"), ("BW", "Mixed")}
    assert all(item.definition_sql is None for item in definitions.values())
    assert all(item.table_type == "VIEW" for item in definitions.values())
    nodes, edges, _ = kg_build.build_graph(inputs, built_at="2026-01-01T00:00:00+00:00")
    node_ids = {node.node_id for node in nodes}
    assert {"view:IND.vStockRIM", "table:IND.StockRIM", "view:BW.Mixed"} <= node_ids
    inferred = {
        (edge.source_id, edge.target_id)
        for edge in edges
        if edge.kind == "view_over_object" and edge.detail == "naming_convention"
    }
    assert ("view:IND.vStockRIM", "table:IND.StockRIM") in inferred
    join_edges = {
        (edge.source_id, edge.target_id): edge.detail
        for edge in edges
        if edge.kind == "has_join_key"
    }
    assert join_edges[("table:IND.StockRIM", "domain_key:sap_material")] == "columns=Código SAP material"
    assert join_edges[("table:IND.StockRIM", "domain_key:storage_location")] == "columns=Almacén"
    assert join_edges[("view:IND.vStockRIM", "domain_key:sap_material")] == "columns=material_id"


def test_bulk_metadata_requires_live_gate_before_io():
    catalog = adapter.SynapseCatalog.from_env({})
    with pytest.raises(SourceUnavailable):
        catalog.fetch_catalog_graph_metadata()


class FallbackCatalog:
    is_demo = False
    server_name = "fake"
    database_name = "db"

    def __init__(self):
        self.table_calls = []
        self.column_calls = []
        self.view_calls = []

    def list_tables(self, *, schema=None, query=None, table_type="ALL", page=1, page_size=50):
        self.table_calls.append((schema, page, page_size))
        if schema == "BW":
            return ((TableSummary("BW", "Orders", "BASE TABLE"),), 1, False)
        if schema == "IND":
            if page == 1:
                return (
                    (TableSummary("IND", "vOrders", "VIEW"), TableSummary("IND", "MissingColumns", "VIEW")),
                    3,
                    True,
                )
            return ((TableSummary("IND", "vSecond", "VIEW"),), 3, False)
        if schema == "IND_GOLD":
            return ((TableSummary("IND_GOLD", "Gold", "BASE TABLE"),), 1, False)
        raise AssertionError(schema)

    def list_columns(self, *, schema, table, page=1, page_size=100):
        self.column_calls.append((schema, table, page, page_size))
        if (schema, table) == ("IND", "MissingColumns"):
            return None
        if page > 1:
            return (), 1, False
        return (
            (ColumnInfo(1, "Código SAP material", "nvarchar", 50, None, None, True),),
            1,
            False,
        )

    def get_view_definition(self, *, schema, name):
        self.view_calls.append((schema, name))
        if name == "vSecond":
            return None
        return ViewDefinition(schema, name, "VIEW", None)


def test_loader_paginates_fallback_catalog_across_allowed_schemas():
    catalog = FallbackCatalog()
    inputs = loader.load_live_graph_inputs(catalog)
    assert inputs.source_mode == "live"
    assert [(schema, page) for schema, page, _ in catalog.table_calls] == [
        ("BW", 1), ("IND", 1), ("IND", 2), ("IND_GOLD", 1),
    ]
    assert ("IND", "vOrders", 1, 100) in catalog.column_calls
    assert ("IND", "MissingColumns", 1, 100) in catalog.column_calls
    assert ("BW", "Orders", 1, 100) in catalog.column_calls
    assert sorted(catalog.view_calls) == [
        ("IND", "MissingColumns"), ("IND", "vOrders"), ("IND", "vSecond"),
    ]
    objects = {(item.schema, item.name) for item in inputs.objects}
    assert objects == {
        ("BW", "Orders"), ("IND", "vOrders"), ("IND", "MissingColumns"),
        ("IND", "vSecond"), ("IND_GOLD", "Gold"),
    }
    columns = {(item.schema, item.name): item.columns for item in inputs.object_columns}
    assert ("IND", "MissingColumns") not in columns
    assert columns[("BW", "Orders")][0].name == "Código SAP material"
    definitions = {(item.schema, item.name): item for item in inputs.view_definitions}
    assert definitions[("IND", "vOrders")].definition_sql is None
    assert ("IND", "vSecond") not in definitions


class UnboundedCatalog:
    is_demo = False
    server_name = "fake"
    database_name = "db"

    def __init__(self):
        self.calls = 0

    def list_tables(self, *, schema=None, query=None, table_type="ALL", page=1, page_size=50):
        self.calls += 1
        base = (page - 1) * 100
        items = tuple(
            TableSummary(schema, f"T{base + index:05d}", "BASE TABLE") for index in range(100)
        )
        return items, base + 101, True

    def list_columns(self, *, schema, table, page=1, page_size=100):
        return (), 0, False

    def get_view_definition(self, *, schema, name):
        return None


def test_loader_enforces_safety_cap_on_pagination():
    catalog = UnboundedCatalog()
    inputs = loader.load_live_graph_inputs(catalog)
    assert 0 < len(inputs.objects) <= loader.MAX_GRAPH_OBJECTS
    assert catalog.calls <= (loader.MAX_GRAPH_OBJECTS // 100) + 1


def test_loader_loads_confirmed_hints_from_memory_db(tmp_path):
    db = tmp_path / "memory" / "incident.sqlite"
    pending = MemoryRecordRequest(
        "case-1", "pending", "rim_stock", "lookup", "mixed_uom", "kg:view:IND.vStockRIM"
    )
    confirmed = MemoryRecordRequest(
        "case-1", "confirmed", "rim_stock", "lookup", "mixed_uom", "kg:view:IND.vStockRIM",
        "mixed_uom_rows", "suppress_cross_uom_total", "human",
    )
    memory_store.record_memory_revision(db, pending)
    saved = memory_store.record_memory_revision(db, confirmed)
    inputs = loader.load_live_graph_inputs(DemoCatalog(), memory_db=db)
    assert inputs.incident_hints == (saved,)
    assert inputs.source_mode == "demo"
    with closing(db.open("rb")) as handle:
        assert handle.read(1)


def test_loader_missing_memory_db_returns_no_hints_without_creating_file(tmp_path):
    missing = tmp_path / "absent" / "incident.sqlite"
    inputs = loader.load_live_graph_inputs(DemoCatalog(), memory_db=missing)
    assert inputs.incident_hints == ()
    assert not missing.parent.exists()

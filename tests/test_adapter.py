"""Offline contract checks using scripted ODBC results."""

import subprocess
from datetime import date, datetime
from decimal import Decimal
from itertools import islice
from types import SimpleNamespace

import pytest

from synapse_reader import adapter as a
from synapse_reader.contracts import (
    CatalogSource, CatalogUnavailable, ColumnInfo, SchemaObjectCount,
    SourceUnavailable, SynapseQueryError, TableSummary, ViewDefinition,
)

ENV = {"SYNAPSE_LIVE_SQL": "1", "SYNAPSE_SERVER": "Lab", "SYNAPSE_DATABASE": "Data"}
D18 = "ODBC Driver 18 for SQL Server"
D17 = "ODBC Driver 17 for SQL Server"
NAME = "ListaMateriales_OH08-1"
SECRET = "private@example.invalid"


class Error(Exception):
    pass


class Connection:
    def __init__(self, *answers, endpoint=("LAB", "data")):
        self.answers = iter(( [endpoint], *answers))
        self.calls = []
        self.closed = False

    def cursor(self):
        assert self.timeout == 30
        return self

    def execute(self, sql, *args):
        assert sql.count("?") == len(args)
        if not self.calls:
            assert sql == "SELECT @@SERVERNAME, DB_NAME()"
        self.calls.append((sql, args))
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        self.rows = iter(answer)
        return self

    def fetchone(self):
        return next(self.rows, None)

    def fetchmany(self, size):
        self.fetch_size = size
        return list(islice(self.rows, size))

    def fetchall(self):
        return list(self.rows)

    def close(self):
        self.closed = True


class Driver:
    Error = Error

    def __init__(self, *results):
        self.results = iter(results)
        self.calls = []

    def drivers(self):
        return [D18]

    def connect(self, string, **options):
        self.calls.append((string, options))
        result = next(self.results)
        if isinstance(result, Error):
            raise result
        return result


def source(*results, env=ENV):
    driver = Driver(*results)
    tokens = iter(("first", "second"))
    return a.SynapseCatalog(environ=env, odbc=driver, token_loader=tokens.__next__), driver


def test_gate_precedes_validation_and_io():
    catalog = a.SynapseCatalog.from_env({})
    assert isinstance(catalog, CatalogSource) and not catalog.is_demo
    assert not catalog.live_available()
    catalog = a.SynapseCatalog(environ={}, odbc=object(), token_loader=lambda: pytest.fail())
    for call in (catalog.schema_counts, lambda: catalog.list_tables(page=False),
                 lambda: catalog.list_columns(schema="", table=""),
                 lambda: catalog.get_view_definition(schema="", name="")):
        with pytest.raises(SourceUnavailable):
            call()


def test_cli_and_encoding():
    def run(args, **kwargs):
        assert args == ["cli", "account", "get-access-token", "--resource",
                        "https://database.windows.net/", "--query", "accessToken", "-o", "tsv"]
        assert kwargs == dict(timeout=15, capture_output=True, text=True)
        return SimpleNamespace(returncode=0, stdout="abc\r\n")

    assert a.acquire_entra_token(which=lambda _: "cli", subprocess_run=run) == "abc"
    assert a.pack_access_token("ab") == b"\x04\0\0\0a\0b\0"
    with pytest.raises(CatalogUnavailable, match="Azure CLI is not available"):
        a.acquire_entra_token(which=lambda _: None)


@pytest.mark.parametrize("bad", ["", " ", "a\nb", "a b", "a\0b", " abc", "abc "])
def test_invalid_token(bad):
    with pytest.raises(CatalogUnavailable):
        a.pack_access_token(bad)
    with pytest.raises(CatalogUnavailable):
        a.acquire_entra_token(which=lambda _: "cli", subprocess_run=lambda *x, **k:
                              SimpleNamespace(returncode=0, stdout=bad, stderr=SECRET))


@pytest.mark.parametrize("error", [OSError(SECRET), subprocess.TimeoutExpired(SECRET, 15), None])
def test_auth_redaction(error):
    def run(*args, **kwargs):
        if error:
            raise error
        return SimpleNamespace(returncode=1, stdout=SECRET, stderr=SECRET)

    with pytest.raises(CatalogUnavailable) as exc:
        a.acquire_entra_token(which=lambda _: "cli", subprocess_run=run)
    assert exc.value.code == "synapse_auth_unavailable"
    assert SECRET not in str(exc.value)


def test_cache():
    now = [0]
    cache = a._TokenCache(token_loader=iter("abc").__next__, clock=lambda: now[0])
    assert cache.get() == ("a", False)
    now[0] = 1199
    assert cache.get() == ("a", True)
    now[0] = 1200
    assert cache.get() == ("b", False)
    cache.clear_token_cache()
    assert cache.get() == ("c", False)


def test_driver_and_endpoint():
    assert a.resolve_odbc_driver([D17, D18], {}) == D18
    assert a.resolve_odbc_driver([D17], {}) == D17
    assert a.resolve_odbc_driver([D17, D18], {"SYNAPSE_ODBC_DRIVER": D17}) == D17
    assert a.resolve_server_name({"SYNAPSE_SERVER": "lab.sql.azuresynapse.net"}) == "lab"
    for env in ({}, {"SYNAPSE_ODBC_DRIVER": D18}):
        with pytest.raises(CatalogUnavailable) as exc:
            a.resolve_odbc_driver([], env)
        assert exc.value.code == "synapse_driver_unavailable"


@pytest.mark.parametrize("bad", [";", "{", "}", "\0", "\n", "/", "'"])
def test_injection(bad):
    value = "lab" + bad
    with pytest.raises(CatalogUnavailable):
        a.resolve_server_name({"SYNAPSE_SERVER": value})
    with pytest.raises(CatalogUnavailable):
        a.resolve_database_name({"SYNAPSE_DATABASE": value})
    with pytest.raises(CatalogUnavailable):
        a.resolve_odbc_driver([value], {"SYNAPSE_ODBC_DRIVER": value})


def test_connection_and_counts():
    conn = Connection([("BW", "VIEW", 4)])
    catalog, driver = source(conn)
    assert catalog.schema_counts() == (SchemaObjectCount("BW", "VIEW", 4),)
    assert conn.closed
    assert driver.calls == [(
        "Driver={ODBC Driver 18 for SQL Server};Server=tcp:Lab.sql.azuresynapse.net,1433;"
        "Database=Data;Encrypt=yes;TrustServerCertificate=no;ApplicationIntent=ReadOnly;",
        dict(attrs_before={1256: a.pack_access_token("first")}, timeout=15, autocommit=True))]
    assert "GROUP BY TABLE_SCHEMA, TABLE_TYPE" in conn.calls[1][0]


@pytest.mark.parametrize("endpoint", [(SECRET, "Data"), ("Lab", SECRET)])
def test_mismatch(endpoint):
    conn = Connection(endpoint=endpoint)
    with pytest.raises(CatalogUnavailable) as exc:
        source(conn)[0].schema_counts()
    assert conn.closed and exc.value.code == "synapse_source_mismatch"
    assert SECRET not in str(exc.value)


@pytest.mark.parametrize("fails", [True, False])
def test_cached_retry(fails):
    expired = Error("18456 login failed " + SECRET)
    catalog, driver = source(Connection([]), expired, expired if fails else Connection([]))
    catalog.schema_counts()
    if fails:
        with pytest.raises(CatalogUnavailable):
            catalog.schema_counts()
    else:
        assert catalog.schema_counts() == ()
    assert [opts["attrs_before"][1256] for _, opts in driver.calls] == [
        a.pack_access_token(t) for t in ("first", "first", "second")]


@pytest.mark.parametrize("message", ["HYT00", "timed out", "timeout", "SELECT", "login failed"])
@pytest.mark.parametrize("connect", [True, False])
def test_redaction(message, connect):
    error = Error(message + SECRET)
    conn = Connection(error)
    timeout = message in ("HYT00", "timed out", "timeout")
    with pytest.raises(TimeoutError if timeout else CatalogUnavailable) as exc:
        source(error if connect else conn)[0].schema_counts()
    assert str(exc.value) == ("Synapse query timed out" if timeout else "Synapse read-only query failed")
    assert connect or conn.closed


@pytest.mark.parametrize("kwargs", [{"schema": "sys"}, {"page": True}, {"page_size": False},
                                    {"page": 1001}, {"page_size": 101}, {"query": "a"*121}, {"page": 0}, {"page_size": -1}, {"table_type": "DROP"}])
def test_invalid_tables(kwargs):
    with pytest.raises(SynapseQueryError):
        source()[0].list_tables(**kwargs)


@pytest.mark.parametrize("schema,name", [("sys", NAME), ("BW", "x;"), ("BW", "a.b"), ("BW", "a--b")])
def test_invalid_objects(schema, name):
    with pytest.raises(SynapseQueryError):
        source()[0].list_columns(schema=schema, table=name)
    with pytest.raises(SynapseQueryError):
        source()[0].get_view_definition(schema=schema, name=name)


def test_tables():
    conn = Connection([(3,)], [("BW", NAME, "VIEW"), ("BW", "Next", "VIEW")])
    assert source(conn)[0].list_tables(schema="BW", query="x%_[\\", table_type="VIEW",
                                      page=2, page_size=1) == ((TableSummary("BW", NAME, "VIEW"),), 3, True)
    sql, args = conn.calls[-1]
    assert "ORDER BY TABLE_SCHEMA, TABLE_NAME" in sql
    for statement, values in conn.calls[1:]:
        assert "ESCAPE" not in statement.upper()
        assert "CHARINDEX(LOWER(?), LOWER(TABLE_NAME)) > 0" in statement
        assert values[:3] == ("BW", "VIEW", "x%_[\\")
    assert args[3:] == (1, 2)


def test_columns():
    assert source(Connection([]))[0].list_columns(schema="BW", table=NAME) is None
    conn = Connection([(1,)], [(2,)], [(2, "id", "int", None, 10, 0, "NO")])
    assert source(conn)[0].list_columns(schema="BW", table=NAME, page=2, page_size=1) == (
        (ColumnInfo(2, "id", "int", None, 10, 0, False),), 2, False)
    assert conn.calls[-1][1] == ("BW", NAME, 1, 2)
    assert "ORDER BY ORDINAL_POSITION" in conn.calls[-1][0]


@pytest.mark.parametrize("kind,sql", [(None, None), ("BASE TABLE", None), ("VIEW", "SELECT 1"), ("VIEW", None)])
def test_definition(kind, sql):
    conn = Connection([(kind, sql)] if kind else [])
    result = source(conn)[0].get_view_definition(schema="BW", name=NAME)
    assert result == (ViewDefinition("BW", NAME, kind, sql) if kind else None)
    statement, args = conn.calls[-1]
    assert NAME not in statement and args == ("BW", NAME)
    assert "sys.sql_modules" in statement and "INFORMATION_SCHEMA.TABLES" in statement


def test_cached_timeout_with_token_in_diagnostic_is_not_retried():
    catalog, driver = source(Connection([]), Error("HYT00 token endpoint timeout"))
    catalog.schema_counts()
    with pytest.raises(TimeoutError, match="Synapse query timed out"):
        catalog.schema_counts()
    assert len(driver.calls) == 2


def test_missing_and_empty_are_distinct():
    conn = Connection([(1,)], [(0,)], [])
    assert source(conn)[0].list_columns(schema="BW", table=NAME) == ((), 0, False)


def test_out_of_range_page_preserves_total_and_scope():
    conn = Connection([(4,)], [])
    assert source(conn)[0].list_tables(page=3, page_size=2) == ((), 4, False)
    assert "TABLE_SCHEMA IN ('BW', 'IND', 'IND_GOLD')" in conn.calls[-1][0]


def test_module_cache_reset(monkeypatch):
    monkeypatch.setattr(a, "acquire_entra_token", iter(("one", "two")).__next__)
    a.clear_token_cache()
    try:
        driver = Driver(Connection([]), Connection([]))
        catalog = a.SynapseCatalog(environ=ENV, odbc=driver)
        catalog.schema_counts()
        a.clear_token_cache()
        catalog.schema_counts()
        assert [opts["attrs_before"][1256] for _, opts in driver.calls] == [
            a.pack_access_token(t) for t in ("one", "two")]
    finally:
        a.clear_token_cache()


@pytest.mark.parametrize("count", [[], [(None,)], [(0,)], [(1,)]])
def test_new_rows_after_count(count):
    conn = Connection(count, [("BW", name, "VIEW") for name in ("One", "Two")])
    assert source(conn)[0].list_tables(page_size=1) == (
        (TableSummary("BW", "One", "VIEW"),), 2, True)


def test_stale_count_does_not_signal_another_page():
    conn = Connection([(10,)], [("BW", NAME, "VIEW")])
    items, _, more = source(conn)[0].list_tables(page_size=1)
    assert len(items) == 1 and not more


def test_normalized_filters_and_object_names():
    conn = Connection([(0,)], [])
    catalog, _ = source(conn, Connection([]), Connection([]))
    catalog.list_tables(schema="bw", table_type="view", query="  Ab  ")
    assert conn.calls[-1][1][:3] == ("BW", "VIEW", "Ab")
    assert catalog.list_columns(schema="bw", table="Order Details") is None
    assert catalog.get_view_definition(schema="bw", name="Order Details") is None


WINDOW = dict(window_start="2026-01-01", window_end="2026-02-01")
PADDED = "42".zfill(18)
TRACE_CALLS = [
    ("fetch_material_master", dict(material_ids=("42",))),
    ("fetch_oh08_summary", dict(material_ids=("42",), **WINDOW)),
    ("fetch_order_status", dict(material_id="42")),
    ("fetch_plan_compliance", dict(material_id="42")),
    ("fetch_pt_lot_summary", dict(lot="123", **WINDOW)),
    ("fetch_lot_accounting", dict(lot="123", **WINDOW)),
    ("fetch_harvest_f5", dict(lot="123", **WINDOW)),
]


@pytest.mark.parametrize("method,kwargs", TRACE_CALLS)
def test_trace_requires_opt_in(method, kwargs):
    catalog = a.SynapseCatalog(environ={}, odbc=object(), token_loader=lambda: pytest.fail())
    with pytest.raises(SourceUnavailable):
        getattr(catalog, method)(**kwargs)


@pytest.mark.parametrize("method,kwargs", [
    ("fetch_material_master", dict(material_ids=())),
    ("fetch_material_master", dict(material_ids=("42",) * 37)),
    ("fetch_material_master", dict(material_ids=(True,))),
    ("fetch_oh08_summary", dict(material_ids=("42",) * 37, **WINDOW)),
    ("fetch_oh08_summary", dict(material_ids=("42",), window_start="2025-01-01",
                                window_end="2026-01-03")),
    ("fetch_order_status", {}),
    ("fetch_order_status", dict(order_number="1%")),
    ("fetch_order_status", dict(order_number="1", window_start="2026-01-01")),
    ("fetch_plan_compliance", dict(plant="1000")),
    ("fetch_plan_compliance", dict(window_start="2026-01-01", window_end="2026-04-02")),
    ("fetch_pt_lot_summary", WINDOW),
    ("fetch_pt_lot_summary", dict(material_id="42")),
    ("fetch_pt_lot_summary", dict(lot="123", window_start="2026-02-30", window_end="2026-03-01")),
    ("fetch_pt_lot_summary", dict(material_id="42", window_start="2026-01-01",
                                 window_end="2026-07-01")),
    ("fetch_lot_accounting", dict(lot=False)),
    ("fetch_harvest_f5", dict(lot="1 OR 1=1")),
] + [(name, dict(args, max_rows=value)) for name, args in TRACE_CALLS[2:]
     for value in (False, 0, 101)])
def test_trace_invalid_before_io(method, kwargs):
    catalog, _ = source()
    with pytest.raises(SynapseQueryError):
        getattr(catalog, method)(**kwargs)


@pytest.mark.parametrize("method,kwargs", [
    ("fetch_pt_lot_summary", dict(lot="123")),
    ("fetch_pt_lot_summary", dict(lot="123", window_start="2026-01-01")),
    ("fetch_pt_lot_summary", dict(lot="123", window_start="2026-02-01",
                                   window_end="2026-01-01")),
    ("fetch_pt_lot_summary", dict(lot="123", window_start="2026-01-01",
                                   window_end="2026-07-01")),
    ("fetch_lot_accounting", dict(lot="123")),
    ("fetch_lot_accounting", dict(lot="123", window_start="2026-01-01")),
    ("fetch_lot_accounting", dict(lot="123", window_start="2026-02-01",
                                  window_end="2026-01-01")),
    ("fetch_lot_accounting", dict(lot="123", window_start="2026-01-01",
                                  window_end="2026-07-01")),
    ("fetch_harvest_f5", dict(lot="123")),
    ("fetch_harvest_f5", dict(lot="123", window_start="2026-01-01")),
    ("fetch_harvest_f5", dict(lot="123", window_start="2026-02-01",
                              window_end="2026-01-01")),
    ("fetch_harvest_f5", dict(lot="123", window_start="2026-01-01",
                              window_end="2026-07-01")),
])
def test_lot_window_invalid_codes_before_io(method, kwargs):
    catalog, driver = source()
    with pytest.raises(SynapseQueryError) as exc:
        getattr(catalog, method)(**kwargs)
    assert exc.value.code == "invalid_window"
    assert not driver.calls


def test_demo_and_live_share_request_validation_codes():
    from synapse_reader.demo import DemoCatalog

    catalog, driver = source()
    demo = DemoCatalog()
    cases = [
        ("fetch_oh08_summary",
         dict(material_ids=("42",), window_start=None, window_end=None)),
        ("fetch_order_status", {}),
        ("fetch_order_status", dict(plant="A060")),
        ("fetch_plan_compliance", {}),
        ("fetch_pt_lot_summary", dict(material_id="42")),
        ("fetch_pt_lot_summary", dict(lot="123")),
        ("fetch_pt_lot_summary",
         dict(material_id="42", window_start="2026-01-01",
              window_end="2026-07-01")),
        ("fetch_lot_accounting", dict(lot="123")),
        ("fetch_lot_accounting", dict(lot="123", window_start="2026-01-01")),
        ("fetch_lot_accounting", dict(lot="123", window_start="2026-01-01",
                                      window_end="2026-07-01")),
        ("fetch_harvest_f5", dict(lot="123")),
        ("fetch_harvest_f5", dict(lot="123", window_start="2026-01-01")),
        ("fetch_harvest_f5", dict(lot="123", window_start="2026-01-01",
                                  window_end="2026-07-01")),
    ]
    for method, kwargs in cases:
        with pytest.raises(SynapseQueryError) as live_error:
            getattr(catalog, method)(**kwargs)
        with pytest.raises(SynapseQueryError) as demo_error:
            getattr(demo, method)(**kwargs)
        assert demo_error.value.code == live_error.value.code
    assert not driver.calls


def test_master_left_join_preserves_missing_and_caps_duplicates():
    conn = Connection([("42", 42, datetime(2026, 1, 1)) + (None,) * 19,
                       ("43",) + (None,) * 21])
    catalog, _ = source(conn)
    found, missing = catalog.fetch_material_master(material_ids=("42", "43"))
    assert found.material_id == "42" and found.created_at == "2026-01-01T00:00:00"
    assert missing.requested_material == "43" and missing.material_id is None
    sql, params = conn.calls[-1]
    assert "LEFT JOIN [IND].[consolidadoMaterialesXLS]" in sql and "ESCAPE" not in sql.upper()
    assert "ROW_NUMBER() OVER (PARTITION BY r.material_id ORDER BY c.[fecha_creacion] DESC)" in " ".join(sql.split())
    assert "WHERE rn <= 10" in sql
    assert "ORDER BY TRY_CONVERT(bigint, r.material_id), rn" in sql
    assert params == ("42", "43", 20) and conn.fetch_size == 20


def test_oh08_grouped_padded_and_bounded():
    conn = Connection([(PADDED, 2, date(2026, 1, 2)) + (None,) * 8])
    catalog, _ = source(conn)
    row, = catalog.fetch_oh08_summary(material_ids=("42",), **WINDOW)
    assert row.movement_count == 2 and row.posting_date_min == "2026-01-02"
    sql, params = conn.calls[-1]
    assert "GROUP BY [Material]" in sql and "ESCAPE" not in sql.upper()
    assert params == (3, *WINDOW.values(), PADDED, "42") and conn.fetch_size == 3


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("method,kwargs,view,params,row,metric", [
    ("fetch_order_status", dict(material_id="42"), "vStatusOrdenesCO_OH14_V2",
     ("42", PADDED), ("987",) + (None,) * 13 + (Decimal("1.25"), float("nan"),
     Decimal("Infinity"), None, None, None), "budget"),
    ("fetch_plan_compliance", dict(material_id="42"), "vCumplimientoPlanProd_OH11",
     ("42", PADDED), ("987", "42") + (None,) * 8 + (Decimal("1.25"), None, None, None, 1), "plan_kg"),
    ("fetch_pt_lot_summary", dict(material_id="42", **WINDOW), "vPT_Consolidado",
     (42, *WINDOW.values()), ("123", "42") + (None,) * 16 + (Decimal("1.25"), None, 1), "total_label_weight"),
    ("fetch_lot_accounting", dict(lot="123", **WINDOW), "vContabilizacionLotes",
     ("123", *WINDOW.values()), ("123",) + (None,) * 9 + (Decimal("1.25"), None), "kilos"),
    ("fetch_harvest_f5", dict(lot="123", **WINDOW), "AquainSAP_BASE_MM_CONSOLIDADO",
     ("123", *WINDOW.values(), "123", "123", *WINDOW.values()),
     (1, "123") + (None,) * 15 + (Decimal("1.25"), None, None), "pieces"),
])
def test_trace_lookahead(count, method, kwargs, view, params, row, metric):
    conn = Connection([row] * count)
    catalog, _ = source(conn)
    records, truncated = getattr(catalog, method)(max_rows=1, **kwargs)
    assert len(records) == 1 and truncated is (count == 2)
    value = getattr(records[0], metric)
    assert isinstance(value, float) and value == 1.25
    sql, bound = conn.calls[-1]
    assert view in sql and "TOP (?)" in sql and conn.fetch_size == 2
    assert bound == (2, *params)
    assert "USUARIO" not in sql.upper() and "ESCAPE" not in sql.upper()
    if metric == "budget":
        assert records[0].actual is records[0].committed is records[0].assigned is None
    if metric in ("plan_kg", "total_label_weight"):
        assert "GROUP BY" in sql and "SUM(" in sql and "COUNT(*)" in sql


def test_lot_accounting_sql_has_bounded_half_open_date_predicate():
    conn = Connection([])
    catalog, _ = source(conn)
    catalog.fetch_lot_accounting(lot="123", **WINDOW)
    sql, bound = conn.calls[-1]
    normalized = " ".join(sql.split())
    assert "TOP (?)" in normalized
    assert "[Fecha de contabilización] >= CAST(? AS date)" in normalized
    assert "[Fecha de contabilización] < CAST(? AS date)" in normalized
    assert bound == (51, "123", *WINDOW.values())


def test_harvest_f5_sql_eliminates_lot_or_scan_with_bounded_union_all():
    conn = Connection([])
    catalog, _ = source(conn)
    catalog.fetch_harvest_f5(lot="123", **WINDOW)
    sql, bound = conn.calls[-1]
    normalized = " ".join(sql.split())
    assert normalized.startswith("SELECT TOP (?) [Id],")
    assert "SELECT TOP (?) *" not in normalized
    assert "AS [NroPiezas]" in normalized
    assert "AS [Kilos]" in normalized
    assert "AS [PorcRendimiento]" in normalized
    assert normalized.count("UNION ALL") == 1
    assert "[LoteTrazable] = ? OR [LoteTrazableF5] = ?" not in normalized
    assert "WHERE [LoteTrazable] = ? AND [FechaCosecha] >= CAST(? AS date)" in normalized
    assert "[LoteTrazableF5] = ? AND ([LoteTrazable] IS NULL OR [LoteTrazable] <> ?)" in normalized
    assert normalized.count("[FechaCosecha] >= CAST(? AS date)") == 2
    assert normalized.count("[FechaCosecha] < CAST(? AS date)") == 2
    assert normalized.endswith("ORDER BY [Id] DESC")
    assert bound == (
        51, "123", *WINDOW.values(), "123", "123", *WINDOW.values()
    )


@pytest.mark.parametrize("error,expected", [(Error(SECRET), CatalogUnavailable),
                                            (Error("HYT00 " + SECRET), TimeoutError),
                                            (TimeoutError(SECRET), TimeoutError)])
def test_trace_redaction(error, expected):
    conn = Connection(error)
    catalog, _ = source(conn)
    with pytest.raises(expected) as caught:
        catalog.fetch_order_status(**WINDOW)
    assert SECRET not in str(caught.value) and conn.closed


def test_trace_consistent_bound_identifiers():
    conn = Connection([])
    catalog, _ = source(conn)
    catalog.fetch_order_status(order_number="ORD-1", plant="cl01")
    assert conn.calls[-1][1] == (51, "ORD-1", "CL01")
    conn = Connection([])
    catalog, _ = source(conn)
    catalog.fetch_pt_lot_summary(lot="L9020260225", **WINDOW)
    assert conn.calls[-1][1] == (51, "L9020260225", *WINDOW.values())
    with pytest.raises(SynapseQueryError):
        catalog.fetch_material_master(material_ids=("0000",))


MB51 = dict(view_scope="all", **WINDOW)


@pytest.mark.parametrize("method,kwargs", [
    ("fetch_mb51_summary", MB51),
    ("fetch_mb51_detail", MB51),
    ("fetch_pt_stock", dict(snapshot_date="2026-01-01")),
    ("fetch_rim_stock", dict(storage_location="A1")),
    ("fetch_emitted_labels", dict(plant="CL01")),
])

def test_inventory_gate_and_required_filters(method, kwargs):
    disabled, driver = source(env={})
    with pytest.raises(SourceUnavailable):
        getattr(disabled, method)(**kwargs)
    assert not driver.calls
    enabled, driver = source()
    with pytest.raises(SynapseQueryError):
        getattr(enabled, method)(**kwargs)
    assert not driver.calls


@pytest.mark.parametrize("method,kwargs", [
    ("fetch_mb51_summary", dict(MB51, window_end="2026-04-02", lot="L1")),
    ("fetch_mb51_detail", dict(MB51, window_end="2026-02-02", plant="CL01")),
    ("fetch_mb51_summary", dict(MB51, window_start=None, window_end=None, lot="L1")),
    ("fetch_mb51_detail", dict(MB51, view_scope="all;--", lot="L1")),
    ("fetch_pt_stock", dict(plant="CL01", snapshot_date="2026-02-30")),
    ("fetch_rim_stock", dict(plant="CL01", calmonth="202613")),
    ("fetch_rim_stock", dict(material_ids=("42",) * 37)),
    ("fetch_emitted_labels", dict(label_number="x';--")),
    ("fetch_emitted_labels", dict(lot="L1", max_rows=0)),
    ("fetch_emitted_labels", dict(label_number="LBL-1")),
    ("fetch_emitted_labels", dict(label_number="LBL-1", window_start="2026-01-01")),
    ("fetch_emitted_labels", dict(label_number="LBL-1", **dict(
        window_start="2026-02-01", window_end="2026-01-01"))),
    ("fetch_emitted_labels", dict(label_number="LBL-1", **dict(
        window_start="2026-01-01", window_end="2026-07-01"))),
])
def test_inventory_invalid_before_io(method, kwargs):
    catalog, driver = source()
    with pytest.raises(SynapseQueryError):
        getattr(catalog, method)(**kwargs)
    assert not driver.calls


@pytest.mark.parametrize("scope,view,has_order_res", [
    ("all", "vMB51", True), ("consumptions", "vMB51Consumos", True),
    ("receipts", "vMB51Ingresos", False), ("transfers", "vMB51Traspasos", False),
])
@pytest.mark.parametrize("method", ["fetch_mb51_summary", "fetch_mb51_detail"])
def test_mb51_scope_and_exact_filters(scope, view, has_order_res, method):
    conn = Connection([])
    catalog, _ = source(conn)
    extra = dict(order_number="123", reservation_id="456") if has_order_res else {}
    getattr(catalog, method)(view_scope=scope, **WINDOW, lot="L1", plant="cl01",
                             storage_location="A1", movement_type="101", **extra)
    sql, bound = conn.calls[-1]
    assert f"FROM [IND].[{view}]" in sql
    assert "USUARIO" not in sql.upper() and "ESCAPE" not in sql.upper()
    assert "[fecha_contabilizacion] < CAST(? AS date)" in sql
    expected_tail = ("123", "456") if has_order_res else ()
    assert bound == (51, *WINDOW.values(), "L1", "CL01", "A1", "101", *expected_tail)
    assert ("GROUP BY" in sql) == (method == "fetch_mb51_summary")
    if method == "fetch_mb51_detail":
        assert ("[id_pedido_compras]" in sql) == (scope in ("all", "receipts"))
        assert ("[id_orden_fabricacion]" in sql) == has_order_res
        assert ("[id_reserva]" in sql) == has_order_res


@pytest.mark.parametrize("scope", ["receipts", "transfers"])
@pytest.mark.parametrize("extra", [{"order_number": "123"}, {"reservation_id": "456"}])
def test_mb51_rejects_unsupported_scope_filters(scope, extra):
    catalog, driver = source()
    with pytest.raises(SynapseQueryError) as exc:
        catalog.fetch_mb51_detail(view_scope=scope, **WINDOW, material_id="42", **extra)
    assert exc.value.code == "unsupported_scope_filter"
    assert not driver.calls


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("method,kwargs,view,params,row,metric", [
    ("fetch_mb51_summary", MB51, "[IND].[vMB51]", (*WINDOW.values(), "42", PADDED),
     ("42", None, None, None, "101", "KG", 2, Decimal("1.25"), 0, date(2026, 1, 1), None),
     "total_base_quantity"),
    ("fetch_mb51_detail", MB51, "[IND].[vMB51]", (*WINDOW.values(), "42", PADDED),
     (None,) * 17 + (Decimal("1.25"), "KG", 0, "KG", float("inf"), None, None),
     "base_quantity"),
    ("fetch_pt_stock", {}, "[BW].[vStock_PT_Acuicola_OH20]", ("42", PADDED),
     (datetime(2026, 1, 1),) + (None,) * 19 + (Decimal("1.25"),) + (None,) * 8,
     "total_stock"),
    ("fetch_rim_stock", dict(material_ids=("00042", "7")), "[BW].[vInformeStockRIM_OH13]",
     (42, 7), ("CL01", "202601", "A1", PADDED, None, "KG", Decimal("1.25"), float("nan")),
     "free_stock"),
    ("fetch_emitted_labels", WINDOW, "[IND].[vZPR_CONSULTA_ETIQ_N]",
     ("42", PADDED, "2026-01-01", "2026-02-01"),
     (None,) * 7 + ("1,25",) + (None,) * 8 + (" A ", "", None, "B", " ") +
     (None,) * 7 + ("X", "0", "No", "n", "false", "Restringido", "NO HABILITADO", "-", "1", None),
     "net_weight_kg"),
])
def test_inventory_pages(count, method, kwargs, view, params, row, metric):
    conn = Connection([row] * count)
    catalog, _ = source(conn)
    if method != "fetch_rim_stock":
        kwargs = dict(kwargs, material_id="00042")
    records, truncated = getattr(catalog, method)(max_rows=1, **kwargs)
    assert len(records) == 1 and truncated is (count == 2)
    record = records[0]
    assert getattr(record, metric) == 1.25
    sql, bound = conn.calls[-1]
    assert view in sql and "TOP (?)" in sql and conn.fetch_size == 2
    assert bound == (2, *params)
    assert "USUARIO" not in sql.upper() and "ESCAPE" not in sql.upper()
    if metric == "net_weight_kg":
        assert record.restrictions == ("A", "B")
        assert record.eligible_markets == ("Chile", "Reino Unido")
        assert "TRY_CONVERT(float, REPLACE(" in sql
        assert (
            "[Fe.fabricación] >= CAST(? AS date) AND [Fe.fabricación] < CAST(? AS date)"
            in sql
        )
    elif metric == "total_stock":
        assert "MAX(x.[Fecha_Snapshot])" in sql
        assert record.snapshot_date == "2026-01-01T00:00:00"
    elif metric == "free_stock":
        assert "GROUP BY [Centro]" in sql and "s.[Año_natural/Mes] = lm.max_calmonth" in sql
        assert "s.[Material]" in sql and "s.[UM_base]" in sql and "s.[Stock_en_Tránsito]" in sql
        assert record.transit_stock is None
    elif metric == "base_quantity":
        assert record.entry_quantity == 0.0 and record.local_amount is None
    else:
        assert record.posting_date_min == "2026-01-01" and record.movement_count == 2


def test_explicit_stock_periods():
    pt, rim = Connection([]), Connection([])
    catalog, _ = source(pt, rim)
    catalog.fetch_pt_stock(lot="L1", snapshot_date="2026-01-01")
    catalog.fetch_rim_stock(plant="cl01", calmonth="202601")
    for conn, period in ((pt, "2026-01-01"), (rim, "202601")):
        sql, bound = conn.calls[-1]
        assert "MAX(" not in sql and period in bound


def test_label_pages_require_and_bound_manufacture_date_window():
    conn = Connection([])
    catalog, _ = source(conn)
    catalog.fetch_emitted_labels(label_number="L1", **WINDOW)
    sql, params = conn.calls[-1]
    assert (
        "[Fe.fabricación] >= CAST(? AS date) AND [Fe.fabricación] < CAST(? AS date)"
        in sql
    )
    assert params == (51, "L1", "2026-01-01", "2026-02-01")
    anomaly_conn = Connection([])
    anomaly_catalog, _ = source(anomaly_conn)
    anomaly_catalog.fetch_label_anomalies(plant="CL01", **WINDOW)
    sql, params = anomaly_conn.calls[-1]
    assert (
        "[Fe.fabricación] >= CAST(? AS date) AND [Fe.fabricación] < CAST(? AS date)"
        in sql
    )
    assert params == (51, "CL01", "2026-01-01", "2026-02-01")


def test_market_flags_require_affirmative_evidence():
    flags = (" Sí ", "PENDIENTE", "EN REVISION", "0", "NO", "", None, "?", "APTA", "2")
    catalog, _ = source(Connection([(None,) * 28 + flags]))
    rows, _ = catalog.fetch_emitted_labels(lot="L1", **WINDOW)
    assert rows[0].eligible_markets == ("Chile", "Reino Unido")


@pytest.mark.parametrize("method,kwargs", [("fetch_mb51_detail", MB51), ("fetch_pt_stock", {}),
                                            ("fetch_rim_stock", {"plant": "A060"})])
def test_inventory_storage_codes(method, kwargs):
    conn = Connection([])
    catalog, _ = source(conn)
    getattr(catalog, method)(storage_location="a-01", **kwargs)
    assert "A-01" in conn.calls[-1][1]


def test_movement_code_limit():
    catalog, driver = source()
    with pytest.raises(SynapseQueryError) as exc:
        catalog.fetch_mb51_detail(**MB51, movement_type="123456789")
    assert exc.value.code == "invalid_movement_type"
    assert not driver.calls


@pytest.mark.parametrize("method,kwargs,ordering", [
    ("fetch_mb51_summary", MB51, "MAX([fecha_contabilizacion]) DESC, [id_material] ASC, "
     "[id_centro] ASC, [id_almacen] ASC, [id_clase_movimiento] ASC, [unidad_medida_base] ASC"),
    ("fetch_pt_stock", {}, "[Total_Stock] DESC, [Material] ASC, [Número_de_lote] ASC, "
     "[Centro] ASC, [Almacén] ASC, [Estado_del_Lote] ASC, [Fecha_Caducidad] ASC"),
])
def test_inventory_page_order(method, kwargs, ordering):
    conn = Connection([])
    catalog, _ = source(conn)
    getattr(catalog, method)(lot="L1", **kwargs)
    assert " ".join(conn.calls[-1][0].split()).endswith("ORDER BY " + ordering)


LOG_ENV = dict(ENV, SYNAPSE_OPERATIONAL_LOGS="1")
LOG_METHODS = ("fetch_shoplogix_downtime", "fetch_sap_pm_orders", "fetch_sap_pm_notifications")
WINDOW = dict(window_start="2026-01-01", window_end="2026-02-01")


def assert_safe_sql(sql):
    for forbidden in ("Ernam", "Aenam", "AddrMcName1", "AddrMcStreet", "McName1", "McStreet",
                      "NameList", "User4", "id_usuario", "Nombre_Usuario", "Usuario", "ESCAPE"):
        assert forbidden.lower() not in sql.lower()


@pytest.mark.parametrize("method", LOG_METHODS)
@pytest.mark.parametrize("env", [ENV, {"SYNAPSE_OPERATIONAL_LOGS": "1"}, {}])
def test_operational_gates_before_io(method, env):
    catalog = a.SynapseCatalog(environ=env, odbc=Driver(), token_loader=lambda: pytest.fail("auth"))
    assert catalog.operational_logs_available() is False
    with pytest.raises(SourceUnavailable) as exc:
        getattr(catalog, method)(**WINDOW)
    if env == ENV:
        assert "SYNAPSE_OPERATIONAL_LOGS" in str(exc.value)


@pytest.mark.parametrize("method", LOG_METHODS)
@pytest.mark.parametrize("start,end", [(None, None), ("2026-01-01", "2026-02-02")])
def test_operational_window_required(method, start, end):
    with pytest.raises(SynapseQueryError):
        getattr(source(env=LOG_ENV)[0], method)(window_start=start, window_end=end)


@pytest.mark.parametrize("method,args", [
    ("fetch_dataset_freshness", {"datasets": ()}),
    ("fetch_dataset_freshness", {"datasets": ("vmb51", "arbitrary")}),
    ("fetch_pt_stock_anomalies", {}),
    ("fetch_label_anomalies", {}),
    ("fetch_label_anomalies", dict(plant="CL01")),
    *(("fetch_pt_stock_anomalies", dict(plant="CL01", expiring_within_days=d))
      for d in (True, -1, 366, 1.5)),
])
def test_diagnostic_limits(method, args):
    with pytest.raises(SynapseQueryError):
        getattr(source()[0], method)(**args)


def test_freshness_shared_cursor_and_null_markers():
    from synapse_reader.contracts import FRESHNESS_DATASETS

    conn = Connection(*[[(v,)] for v in (date(2026, 1, 1), None, 202612, None, None, None, None)])
    records = source(conn, env=LOG_ENV)[0].fetch_dataset_freshness(datasets=FRESHNESS_DATASETS + ("vmb51",))
    assert tuple(r.dataset for r in records) == FRESHNESS_DATASETS
    assert records[0].latest_marker == "2026-01-01" and records[0].row_present
    assert not records[1].row_present and records[1].latest_marker is None
    assert records[2].marker_kind == "calmonth" and records[2].latest_marker == "202612"
    assert len(conn.calls) == 8
    for record, (sql, params) in zip(records, conn.calls[1:]):
        assert_safe_sql(sql)
        assert sql.startswith("SELECT MAX(") and not params
        assert record.source_object == sql.split(" FROM ")[1].replace("[", "").replace("]", "")


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("method,args,row,bound,ordering", [
    ("fetch_pt_stock_anomalies", dict(material_id="42", snapshot_date="2026-01-01"),
     (None,) * 20 + (-1,) + (None,) * 8, ("42", PADDED, "2026-01-01", 30),
     "[Stock_Bloqueado] DESC, [Stock_Inspección] DESC, [Fecha_Caducidad] ASC, "
     "[Material] ASC, [Número_de_lote] ASC, [Centro] ASC, [Almacén] ASC"),
    ("fetch_label_anomalies", dict(plant="CL01", **WINDOW),
     (None,) * 16 + ("R",) + (None,) * 21,
     ("CL01", "2026-01-01", "2026-02-01"),
     "[Fe.fabricación] DESC, [N° Etiqueta] DESC, [Código SAP material] ASC, [Centro] ASC"),
    ("fetch_shoplogix_downtime", dict(WINDOW, plant="CL", area="Line", machine="A%"),
     ("CL", "Line", "A", "cat", "reason", 3.5, 2, None, None),
     (*WINDOW.values(), "CL", "Line", "A%"), "SUM([api_duration]) DESC, SUM([api_occurences]) DESC, "
     "[planta] ASC, [area_proceso] ASC, [maquina] ASC, [motivo] ASC, [categoria_detencion] ASC"),
    ("fetch_sap_pm_orders", dict(WINDOW, plant="CL01", equipment="X1"),
     (1,) + (None,) * 8 + (20260101, 20260230, None, None),
     (20260101, 20260201, "CL01", "X1"), "[Gstrp] DESC, [Id] DESC"),
    ("fetch_sap_pm_notifications", WINDOW,
     (2,) + (None,) * 5 + (20260102, 0, 20260103, 3, "X", None, None, None),
     (20260101, 20260201), "[Erdat] DESC, [Id] DESC"),
])
def test_diagnostic_pages(count, method, args, row, bound, ordering):
    conn = Connection([row] * count)
    catalog = source(conn, env=LOG_ENV)[0]
    assert catalog.operational_logs_available() is True
    records, truncated = getattr(catalog, method)(**args, max_rows=1)
    record, = records
    assert truncated is (count == 2)
    sql, params = conn.calls[-1]
    assert_safe_sql(sql)
    assert "TOP (?)" in sql and conn.fetch_size == 2 and params == (2, *bound)
    assert " ".join(sql.split()).endswith("ORDER BY " + ordering)
    if method == "fetch_pt_stock_anomalies":
        assert record.total_stock == -1
        for field in ("Total_Stock", "Stock_Libre_utilización", "Stock_Inspección",
                      "Stock_Transito", "Stock_Bloqueado"):
            assert f"[{field}] < 0" in sql
        assert "DATEADD(day, ?, [Fecha_Snapshot])" in sql
    elif method == "fetch_label_anomalies":
        assert record.restrictions == ("R",)
        assert (
            "[Fe.fabricación] >= CAST(? AS date) AND [Fe.fabricación] < CAST(? AS date)"
            in sql
        )
        assert sql.count("NOT IN") == 1 and "'emitida'" in sql
        for token in ("pend", "err", "rechaz", "bloq", "hold", "fail"):
            assert f"CHARINDEX('{token}', LOWER(LTRIM(RTRIM(ISNULL([Status de envío], ''))))) > 0" in sql
        assert sql.count("NULLIF(") >= 5
    elif method == "fetch_shoplogix_downtime":
        assert record.total_duration == 3.5 and record.total_occurrences == 2
        assert "GROUP BY" in sql and sql.count("CHARINDEX(") == 3
    elif method == "fetch_sap_pm_orders":
        assert "[Gstrp] >= ? AND [Gstrp] < ?" in sql
        assert record.start_date == "2026-01-01" and record.finish_date is None
    else:
        assert "[Erdat] >= ? AND [Erdat] < ?" in sql
        assert record.created_date == "2026-01-02" and record.malfunction_start is None
        assert record.malfunction_end == "2026-01-03" and record.breakdown is True


def test_mixed_freshness_denied_before_authentication():
    catalog = a.SynapseCatalog(environ=ENV, odbc=Driver(), token_loader=lambda: pytest.fail("auth"))
    with pytest.raises(SourceUnavailable, match="SYNAPSE_OPERATIONAL_LOGS"):
        catalog.fetch_dataset_freshness(datasets=("vmb51", "shoplogix_paros"))


@pytest.mark.parametrize("method,args,code", [
    ("fetch_pt_stock_anomalies", dict(plant="CL01", expiring_within_days=True), "invalid_expiring_days"),
    ("fetch_shoplogix_downtime", dict(WINDOW, machine="a;b"), "invalid_machine"),
    ("fetch_sap_pm_orders", dict(WINDOW, equipment="a b"), "invalid_equipment"),
    ("fetch_sap_pm_notifications", dict(WINDOW, plant="a.b"), "invalid_plant"),
])
def test_adapter_diagnostic_validation(method, args, code):
    with pytest.raises(SynapseQueryError) as exc:
        getattr(source(env=LOG_ENV)[0], method)(**args)
    assert exc.value.code == code


def test_adapter_canonical_freshness():
    records = source(Connection([(None,)]))[0].fetch_dataset_freshness(datasets=("VMB51", "vmb51"))
    assert [record.dataset for record in records] == ["vmb51"]


def test_freshness_vmb51_falls_back_to_vmb51_consumos_on_storage_acl_error():
    conn = Connection(Error("13807 cannot list directory"), [(date(2026, 12, 18),)])
    records = source(conn)[0].fetch_dataset_freshness(datasets=("vmb51",))
    assert len(records) == 1
    assert records[0].dataset == "vmb51"
    assert records[0].source_object == "IND.vMB51Consumos"
    assert records[0].latest_marker == "2026-12-18"
    assert records[0].row_present is True


def test_freshness_rim_stock_uses_live_spanish_calmonth_column():
    conn = Connection([("202612",)])
    records = source(conn)[0].fetch_dataset_freshness(datasets=("rim_stock",))
    assert records[0].latest_marker == "202612"
    assert "[Año_natural/Mes]" in conn.calls[-1][0]


def test_freshness_isolates_dataset_query_error_and_redacts():
    conn = Connection(Error("HY000 " + SECRET), [(date(2026, 1, 1),)])
    records = source(conn)[0].fetch_dataset_freshness(datasets=("pt_stock", "oh08"))
    assert [record.dataset for record in records] == ["pt_stock", "oh08"]
    assert records[0].latest_marker is None and records[0].row_present is False
    assert records[0].failure_code == "source_error"
    assert records[1].latest_marker == "2026-01-01" and records[1].row_present is True
    assert records[1].failure_code is None
    assert SECRET not in repr(records)


def test_freshness_isolates_timeout_as_source_timeout():
    conn = Connection(Error("HYT00 " + SECRET), [(date(2026, 1, 1),)])
    records = source(conn)[0].fetch_dataset_freshness(datasets=("pt_stock", "oh08"))
    assert records[0].failure_code == "source_timeout"
    assert records[0].latest_marker is None and records[0].row_present is False
    assert records[1].latest_marker == "2026-01-01"
    assert SECRET not in repr(records)

"""Offline contract checks using scripted ODBC results."""

import subprocess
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
        if isinstance(answer, Error):
            raise answer
        self.rows = iter(answer)
        return self

    def fetchone(self):
        return next(self.rows, None)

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

"""Opt-in, token-authenticated Synapse catalog reads."""

from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import threading
import time
from collections.abc import Sequence
from contextlib import closing, contextmanager

from .catalog import (
    LIVE_ALIAS, validate_object_name, validate_pagination, validate_query_fragment,
    validate_schema, validate_table_type,
)
from .contracts import (
    DEFAULT_SYNAPSE_DATABASE,
    DEFAULT_SYNAPSE_SERVER, SYNAPSE_DATABASE_ENV, SYNAPSE_ODBC_DRIVER_ENV,
    SYNAPSE_SERVER_ENV, CatalogSource, CatalogUnavailable, ColumnInfo,
    SchemaObjectCount, SourceUnavailable, TableSummary,
    ViewDefinition, live_sql_allowed,
)

ODBC_SQL_COPT_SS_ACCESS_TOKEN = 1256
TOKEN_RESOURCE = "https://database.windows.net/"
DEFAULT_TOKEN_TTL_SECONDS = 1200.0
CONNECT_TIMEOUT = 15
QUERY_TIMEOUT = 30
_SUFFIX = ".sql.azuresynapse.net"
_SCHEMA_FILTER = "TABLE_SCHEMA IN ('BW', 'IND', 'IND_GOLD')"


def _is_timeout(error):
    return any(key in str(error).lower() for key in ("hyt00", "timeout", "timed out"))


def _auth_error():
    return CatalogUnavailable("synapse_auth_unavailable", "Azure CLI token unavailable")


def _validate_token(token):
    if not isinstance(token, str) or not token or re.search(r"[\s\x00]", token):
        raise _auth_error()
    return token


def acquire_entra_token(*, subprocess_run=subprocess.run, which=shutil.which) -> str:
    try:
        az = which("az")
        if not az:
            raise CatalogUnavailable("synapse_auth_unavailable", "Azure CLI is not available")
        result = subprocess_run(
            [az, "account", "get-access-token", "--resource", TOKEN_RESOURCE,
             "--query", "accessToken", "-o", "tsv"],
            timeout=15, capture_output=True, text=True,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise _auth_error() from None
    if result.returncode or not isinstance(result.stdout, str):
        raise _auth_error()
    return _validate_token(result.stdout.removesuffix("\n").removesuffix("\r"))


def pack_access_token(token: str) -> bytes:
    encoded = _validate_token(token).encode("utf-16-le")
    return struct.pack("<I", len(encoded)) + encoded


class _TokenCache:
    def __init__(self, *, token_loader=None, clock=time.monotonic,
                 ttl_seconds=DEFAULT_TOKEN_TTL_SECONDS):
        self._load = token_loader
        self._clock = clock
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._token = None
        self._expires = 0

    def get(self):
        with self._lock:
            now = self._clock()
            if self._token is not None and now < self._expires:
                return self._token, True
            self._token = _validate_token((self._load or acquire_entra_token)())
            self._expires = now + self._ttl
            return self._token, False

    def clear_token_cache(self, rejected=None):
        with self._lock:
            if rejected is None or self._token == rejected:
                self._token = None


_DEFAULT_CACHE = _TokenCache()


def clear_token_cache():
    _DEFAULT_CACHE.clear_token_cache()


def _env(environ):
    return os.environ if environ is None else environ


def _checked(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise CatalogUnavailable("synapse_config_invalid", "Invalid Synapse configuration")
    return value


def resolve_server_name(environ=None) -> str:
    value = _env(environ).get(SYNAPSE_SERVER_ENV, DEFAULT_SYNAPSE_SERVER)
    if isinstance(value, str) and value.lower().endswith(_SUFFIX):
        value = value[:-len(_SUFFIX)]
    return _checked(value, r"[A-Za-z0-9][A-Za-z0-9-]{0,62}")


def resolve_database_name(environ=None) -> str:
    return _checked(_env(environ).get(SYNAPSE_DATABASE_ENV, DEFAULT_SYNAPSE_DATABASE),
                    r"[A-Za-z_][A-Za-z0-9_-]{0,63}")


def resolve_odbc_driver(available_drivers: Sequence[str], environ=None) -> str:
    env = _env(environ)
    choices = ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server")
    if SYNAPSE_ODBC_DRIVER_ENV in env:
        choices = (_checked(env[SYNAPSE_ODBC_DRIVER_ENV], r"[A-Za-z0-9 ._-]{1,80}"),)
    for driver in choices:
        if driver in available_drivers:
            return driver
    raise CatalogUnavailable("synapse_driver_unavailable", "SQL Server ODBC driver unavailable")


def _page(cursor, fields, source, order, params, offset, size, convert):
    """Only internal SQL fragments enter this helper; values are always bound."""
    cursor.execute("SELECT COUNT(*) FROM " + source, *params)
    row = cursor.fetchone()
    total = int(row[0]) if row and row[0] is not None else 0
    cursor.execute(
        f"SELECT {fields} FROM {source} ORDER BY {order} OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
        *params, offset, size + 1,
    )
    fetchmany = getattr(cursor, "fetchmany", None)
    fetched = fetchmany(size + 1) if fetchmany else cursor.fetchall()[:size + 1]
    items = tuple(convert(*row) for row in fetched[:size])
    # The count and page are separate reads. Include the observed lookahead
    # in the lower bound, but never infer rows from an empty out-of-range page.
    if fetched:
        total = max(total, offset + len(fetched))
    return items, total, len(fetched) > size


def _column(position, name, data_type, length, precision, scale, nullable):
    return ColumnInfo(position, name, data_type, length, precision, scale, nullable == "YES")


class SynapseCatalog(CatalogSource):
    is_demo = False
    server_name = LIVE_ALIAS

    def __init__(self, environ=None, *, odbc=None, token_loader=None, clock=None):
        self._environ = _env(environ)
        self._server_name = resolve_server_name(self._environ)
        self.database_name = resolve_database_name(self._environ)
        self._odbc = odbc
        self._cache = _DEFAULT_CACHE
        if token_loader is not None or clock is not None:
            self._cache = _TokenCache(token_loader=token_loader, clock=clock or time.monotonic)

    @classmethod
    def from_env(cls, environ=None) -> SynapseCatalog:
        return cls(environ=environ)

    def live_available(self) -> bool:
        return live_sql_allowed(self._environ)

    def _require_live(self):
        if not self.live_available():
            raise SourceUnavailable()

    def _connect(self, db):
        driver = resolve_odbc_driver(db.drivers(), self._environ)
        string = (
            f"Driver={{{driver}}};Server=tcp:{self._server_name}{_SUFFIX},1433;"
            f"Database={self.database_name};Encrypt=yes;TrustServerCertificate=no;"
            "ApplicationIntent=ReadOnly;"
        )
        token, cached = self._cache.get()

        def connect(value):
            return db.connect(
                string, attrs_before={ODBC_SQL_COPT_SS_ACCESS_TOKEN: pack_access_token(value)},
                timeout=CONNECT_TIMEOUT, autocommit=True,
            )

        try:
            return connect(token)
        except db.Error as error:
            message = str(error).lower()
            if not cached or _is_timeout(error) or not any(key in message for key in ("18456", "token", "login failed", "expired")):
                raise
            self._cache.clear_token_cache(token)
        return connect(self._cache.get()[0])

    @contextmanager
    def _cursor(self):
        db = self._odbc
        if db is None:
            try:
                import pyodbc as db
            except ImportError:
                raise CatalogUnavailable("synapse_driver_unavailable", "ODBC unavailable") from None
        try:
            with closing(self._connect(db)) as conn:
                conn.timeout = QUERY_TIMEOUT
                cursor = conn.cursor()
                cursor.execute("SELECT @@SERVERNAME, DB_NAME()")
                row = cursor.fetchone()
                expected = (self._server_name.casefold(), self.database_name.casefold())
                if not row or tuple(str(value).casefold() for value in row) != expected:
                    raise CatalogUnavailable("synapse_source_mismatch", "Unexpected Synapse endpoint")
                yield cursor
        except db.Error as error:
            if _is_timeout(error):
                raise TimeoutError("Synapse query timed out") from None
            raise CatalogUnavailable("synapse_query_failed", "Synapse read-only query failed") from None

    def schema_counts(self) -> tuple[SchemaObjectCount, ...]:
        self._require_live()
        with self._cursor() as cursor:
            cursor.execute(
                "SELECT TABLE_SCHEMA, TABLE_TYPE, COUNT(*) FROM INFORMATION_SCHEMA.TABLES "
                f"WHERE {_SCHEMA_FILTER} GROUP BY TABLE_SCHEMA, TABLE_TYPE ORDER BY TABLE_SCHEMA, TABLE_TYPE"
            )
            return tuple(SchemaObjectCount(*row) for row in cursor.fetchall())

    def list_tables(self, *, schema=None, query=None, table_type="ALL", page=1, page_size=50):
        self._require_live()
        schema = validate_schema(schema, allow_none=True)
        query = validate_query_fragment(query)
        table_type = validate_table_type(table_type)
        page, page_size = validate_pagination(page, page_size)
        offset = (page - 1) * page_size
        filters = [_SCHEMA_FILTER]
        params = []
        if schema is not None:
            filters = ["TABLE_SCHEMA = ?"]
            params.append(schema)
        if table_type != "ALL":
            filters.append("TABLE_TYPE = ?")
            params.append(table_type)
        if query is not None:
            filters.append("CHARINDEX(LOWER(?), LOWER(TABLE_NAME)) > 0")
            params.append(query)
        with self._cursor() as cursor:
            return _page(cursor, "TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE",
                         "INFORMATION_SCHEMA.TABLES WHERE " + " AND ".join(filters),
                         "TABLE_SCHEMA, TABLE_NAME", params, offset, page_size, TableSummary)

    def list_columns(self, *, schema, table, page=1, page_size=100):
        self._require_live()
        schema = validate_schema(schema)
        table = validate_object_name(table, field="table")
        page, page_size = validate_pagination(page, page_size)
        offset = (page - 1) * page_size
        predicate = " WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?"
        with self._cursor() as cursor:
            cursor.execute("SELECT 1 FROM INFORMATION_SCHEMA.TABLES" + predicate, schema, table)
            if cursor.fetchone() is None:
                return None
            return _page(
                cursor, "ORDINAL_POSITION, COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
                "NUMERIC_PRECISION, NUMERIC_SCALE, IS_NULLABLE",
                "INFORMATION_SCHEMA.COLUMNS" + predicate, "ORDINAL_POSITION",
                (schema, table), offset, page_size, _column,
            )

    def get_view_definition(self, *, schema, name) -> ViewDefinition | None:
        self._require_live()
        schema = validate_schema(schema)
        name = validate_object_name(name, field="name")
        with self._cursor() as cursor:
            cursor.execute(
                "SELECT t.TABLE_TYPE, m.definition FROM INFORMATION_SCHEMA.TABLES AS t "
                "JOIN sys.schemas AS s ON s.name = t.TABLE_SCHEMA "
                "JOIN sys.objects AS o ON o.schema_id = s.schema_id AND o.name = t.TABLE_NAME "
                "LEFT JOIN sys.sql_modules AS m ON m.object_id = o.object_id "
                "WHERE s.name = ? AND o.name = ?", schema, name,
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return ViewDefinition(schema, name, row[0], row[1] if row[0] == "VIEW" else None)

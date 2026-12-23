"""Opt-in, token-authenticated Synapse catalog reads."""

from __future__ import annotations

import math
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from collections.abc import Sequence
from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal

from .diagnostics import (
    AFFIRMATIVE_LABEL_STATUSES, SHIPPING_PENDING_TOKENS,
    validate_freshness_datasets, validate_expiring_days, validate_downtime_pm_source,
    validate_filter_text, validate_equipment_id, validate_stock_anomalies_request,
    validate_label_anomalies_request, validate_downtime_pm_request,
)
from .inventory_labels import (
    validate_mb51_view_scope, validate_mb51_mode, validate_storage_location,
    validate_movement_type, validate_reservation_id, validate_calmonth, validate_label_number,
    validate_mb51_request, validate_pt_stock_request, validate_rim_stock_request,
    validate_labels_request,
)
from .master_trace import (
    normalize_sap_material_id, pad_sap_material_id,
    validate_material_ids,
    validate_order_number as validate_order_number,
    validate_plant_code as validate_plant_code,
    validate_max_rows, validate_oh08_window, validate_order_status_request,
    validate_lot_trace_request, validate_pt_lot_summary_request,
)
from .catalog import (
    LIVE_ALIAS, validate_object_name, validate_pagination, validate_query_fragment,
    validate_schema, validate_table_type,
)
from .kg_model import ObjectColumns
from .contracts import (
    ALLOWED_SCHEMAS, MB51_VIEW_SCOPES, KEY_LABEL_MARKETS,
    DatasetFreshnessRecord, ShoplogixDowntimeRecord, SapPmOrderRecord,
    SapPmNotificationRecord, operational_logs_allowed,
    Mb51SummaryRecord, Mb51MovementRecord, PtStockRecord, RimStockRecord, EmittedLabelRecord,
    DEFAULT_SYNAPSE_DATABASE,
    DEFAULT_SYNAPSE_SERVER, SYNAPSE_DATABASE_ENV, SYNAPSE_ODBC_DRIVER_ENV,
    SYNAPSE_SERVER_ENV, CatalogSource, CatalogUnavailable, ColumnInfo,
    SchemaObjectCount, SourceUnavailable, TableSummary,
    ViewDefinition, live_sql_allowed, HarvestF5Record, LotAccountingRecord,
    MaterialMasterRecord, Oh08SummaryRecord, OrderStatusRecord, PlanComplianceRecord,
    PtLotSummaryRecord, SynapseQueryError,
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


def _add_dates(filters, params, column, start, end):
    if start is not None:
        params.extend((start, end))
        filters.append(f"{column} >= CAST(? AS date) AND {column} < CAST(? AS date)")


def _bw_filters(order_column, plant_column, date_column, order, material, plant, start, end):
    request = validate_order_status_request(order, material, plant, start, end)
    filters, params = [], []
    if order is not None:
        filters.append(f"{order_column} = ?")
        params.append(request["order_number"])
    if material is not None:
        canonical = request["material_id"]
        filters.append("[Material] IN (?, ?)")
        params.extend((canonical, pad_sap_material_id(canonical)))
    if plant is not None:
        filters.append(f"{plant_column} = ?")
        params.append(request["plant"])
    _add_dates(filters, params, date_column, request["window_start"], request["window_end"])
    return " AND ".join(filters), params


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _text(value):
    if value is None or isinstance(value, (float, Decimal)) and _number(value) is None:
        return None
    return value.isoformat() if isinstance(value, date) else str(value)


def _record(record_type, row, numeric=(), integers=()):
    values = []
    for index, value in enumerate(row):
        if index in integers:
            values.append(int(value) if _number(value) is not None else None)
        elif index in numeric:
            values.append(_number(value))
        else:
            values.append(_text(value))
    return record_type(*values)


def _inventory_filters(material_column, request, fields):
    filters, params = [], []
    material = request["material_id"]
    if material is not None:
        filters.append(f"{material_column} IN (?, ?)")
        params.extend((material, pad_sap_material_id(material)))
    for column, key in fields:
        if request.get(key) is not None:
            filters.append(f"{column} = ?")
            params.append(request[key])
    return " AND ".join(filters), params


_MB51_SCOPE_COLUMNS = {
    "all": (True, True),          # (has_purchase_order, has_order_and_reservation)
    "consumptions": (False, True),
    "receipts": (True, False),
    "transfers": (False, False),
}


def _mb51_source(scope, start, end, mode, material, lot, plant, storage, movement,
                 order, reservation, max_rows):
    request = validate_mb51_request(scope, mode, start, end, material, lot, plant,
                                    storage, movement, order, reservation, max_rows)
    scope_key = request["view_scope"]
    _has_po, has_order_res = _MB51_SCOPE_COLUMNS[scope_key]
    if not has_order_res and (
        request["order_number"] is not None or request["reservation_id"] is not None
    ):
        raise SynapseQueryError(
            "unsupported_scope_filter",
            f"view_scope '{scope_key}' does not expose order_number or reservation_id columns",
        )
    fields = [
        ("[id_lote]", "lot"),
        ("[id_centro]", "plant"),
        ("[id_almacen]", "storage_location"),
        ("[id_clase_movimiento]", "movement_type"),
    ]
    if has_order_res:
        fields.extend((
            ("[id_orden_fabricacion]", "order_number"),
            ("[id_reserva]", "reservation_id"),
        ))
    where, params = _inventory_filters("[id_material]", request, tuple(fields))
    source = f"""FROM {MB51_VIEW_SCOPES[scope_key]}
        WHERE [fecha_contabilizacion] >= CAST(? AS date)
          AND [fecha_contabilizacion] < CAST(? AS date) AND {where}"""
    return scope_key, source, (request["window_start"], request["window_end"], *params)


_AFFIRMATIVE_MARKET_FLAGS = {
    "1", "si", "sí", "s", "yes", "y", "true", "x", "ok", "habilitado", "habilitada",
    "apto", "apta", "aprobado", "aprobada",
}


def _label_record(row):
    fields = [_text(value) for value in row[:28]]
    weight = fields[7]
    fields[7] = _number(weight.replace(",", ".")) if weight else None
    restrictions = tuple(v.strip() for v in fields[16:21] if v and v.strip())
    markets = tuple(
        market for market, flag in zip(KEY_LABEL_MARKETS, row[28:], strict=True)
        if (_text(flag) or "").strip().casefold() in _AFFIRMATIVE_MARKET_FLAGS
    )
    return EmittedLabelRecord(*fields[:16], restrictions, *fields[21:], markets)


_FRESHNESS = {
    "vmb51": ("IND.vMB51", "date", "SELECT MAX([fecha_contabilizacion]) FROM [IND].[vMB51]"),
    "pt_stock": ("BW.vStock_PT_Acuicola_OH20", "date",
                 "SELECT MAX([Fecha_Snapshot]) FROM [BW].[vStock_PT_Acuicola_OH20]"),
    "rim_stock": ("BW.vInformeStockRIM_OH13", "calmonth",
                  "SELECT MAX([Año_natural/Mes]) FROM [BW].[vInformeStockRIM_OH13]"),
    "oh08": ("IND.vListaMateriales_OH08", "date",
             "SELECT MAX([Fecha_de_contabilización]) FROM [IND].[vListaMateriales_OH08]"),
    "pt_consolidado": ("IND.vPT_Consolidado", "date",
                       "SELECT MAX([Fecha de contabilización]) FROM [IND].[vPT_Consolidado]"),
    "plan_compliance": ("BW.vCumplimientoPlanProd_OH11", "date",
                        "SELECT MAX([Fecha_de_contabilización]) FROM [BW].[vCumplimientoPlanProd_OH11]"),
    "shoplogix_paros": ("IND_GOLD.SHOPLOGIX_FACT_PAROS", "date",
                        "SELECT MAX(TRY_CONVERT(date, [fecha])) FROM [IND_GOLD].[SHOPLOGIX_FACT_PAROS]"),
}
_FRESHNESS_FALLBACKS = {
    "vmb51": (
        "IND.vMB51Consumos",
        "SELECT MAX([fecha_contabilizacion]) FROM [IND].[vMB51Consumos]",
    ),
}


def _sap_date(value):
    digits = str(value)
    if not re.fullmatch(r"[0-9]{8}", digits):
        return None
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:])).isoformat()
    except ValueError:
        return None


def _pm_record(record_type, row):
    fields = [_text(value) for value in row]
    fields[0] = int(row[0]) if row[0] is not None else None
    if record_type is SapPmOrderRecord:
        fields[9:11] = map(_sap_date, row[9:11])
    else:
        fields[6:9] = map(_sap_date, row[6:9])
        flag = (fields[10] or "").strip().lower()
        fields[10] = None if row[10] is None else flag in {"x", "1", "true"}
    return record_type(*fields)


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
        except TimeoutError:
            raise TimeoutError("Synapse query timed out") from None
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

    def fetch_catalog_graph_metadata(self):
        """Read bounded structural catalog metadata with three fixed queries only."""
        self._require_live()
        max_objects = 2000
        max_columns = 20000
        max_views = 2000
        with self._cursor() as cursor:
            cursor.execute(
                "SELECT TOP (2001) TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE "
                "FROM INFORMATION_SCHEMA.TABLES WHERE " + _SCHEMA_FILTER +
                " ORDER BY TABLE_SCHEMA, TABLE_NAME"
            )
            table_rows = cursor.fetchall()
            if len(table_rows) > max_objects:
                raise CatalogUnavailable(
                    "synapse_catalog_too_large",
                    "Synapse catalog metadata exceeds the graph build cap",
                )
            cursor.execute(
                "SELECT TOP (20001) TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION, "
                "COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, "
                "NUMERIC_SCALE, IS_NULLABLE FROM INFORMATION_SCHEMA.COLUMNS WHERE " +
                _SCHEMA_FILTER +
                " ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION"
            )
            column_rows = cursor.fetchall()
            if len(column_rows) > max_columns:
                raise CatalogUnavailable(
                    "synapse_catalog_too_large",
                    "Synapse catalog metadata exceeds the graph build cap",
                )
            cursor.execute(
                "SELECT TOP (2001) t.TABLE_SCHEMA, t.TABLE_NAME, m.definition "
                "FROM INFORMATION_SCHEMA.TABLES AS t "
                "JOIN sys.schemas AS s ON s.name = t.TABLE_SCHEMA "
                "JOIN sys.objects AS o ON o.schema_id = s.schema_id "
                "AND o.name = t.TABLE_NAME "
                "LEFT JOIN sys.sql_modules AS m ON m.object_id = o.object_id "
                "WHERE " + _SCHEMA_FILTER.replace("TABLE_SCHEMA", "t.TABLE_SCHEMA") +
                " AND t.TABLE_TYPE = 'VIEW' ORDER BY t.TABLE_SCHEMA, t.TABLE_NAME"
            )
            view_rows = cursor.fetchall()
            if len(view_rows) > max_views:
                raise CatalogUnavailable(
                    "synapse_catalog_too_large",
                    "Synapse catalog metadata exceeds the graph build cap",
                )

        allowed = set(ALLOWED_SCHEMAS)
        schema_order = {schema: index for index, schema in enumerate(ALLOWED_SCHEMAS)}
        objects = []
        object_lookup = {}
        for row in table_rows:
            schema = str(row[0]).upper()
            if schema not in allowed:
                continue
            name = str(row[1])
            obj = TableSummary(schema, name, str(row[2]).upper())
            objects.append(obj)
            object_lookup[(schema, name.casefold())] = obj
        objects.sort(
            key=lambda item: (
                schema_order.get(item.schema, len(ALLOWED_SCHEMAS)),
                item.name.casefold(),
                item.name,
            )
        )

        grouped = {}
        for row in column_rows:
            schema = str(row[0]).upper()
            if schema not in allowed:
                continue
            key = (schema, str(row[1]).casefold())
            if key not in object_lookup:
                continue
            position = int(row[2]) if row[2] is not None else 0
            grouped.setdefault(key, []).append(
                _column(
                    position,
                    str(row[3]),
                    str(row[4]) if row[4] is not None else "",
                    row[5],
                    row[6],
                    row[7],
                    row[8],
                )
            )
        object_columns = []
        for obj in objects:
            columns = grouped.get((obj.schema, obj.name.casefold()))
            if columns:
                columns.sort(key=lambda column: column.position)
                object_columns.append(
                    ObjectColumns(obj.schema, obj.name, tuple(columns))
                )

        definitions = {}
        for row in view_rows:
            schema = str(row[0]).upper()
            if schema not in allowed:
                continue
            name = str(row[1])
            key = (schema, name.casefold())
            obj = object_lookup.get(key)
            if obj is None or obj.table_type != "VIEW":
                continue
            sql_text = row[2] if isinstance(row[2], str) else None
            definitions[key] = ViewDefinition(obj.schema, obj.name, "VIEW", sql_text)
        for obj in objects:
            if obj.table_type != "VIEW":
                continue
            key = (obj.schema, obj.name.casefold())
            if key not in definitions:
                definitions[key] = ViewDefinition(obj.schema, obj.name, "VIEW", None)
        ordered_views = sorted(
            definitions.values(),
            key=lambda item: (
                schema_order.get(item.schema, len(ALLOWED_SCHEMAS)),
                item.name.casefold(),
                item.name,
            ),
        )
        return tuple(objects), tuple(object_columns), tuple(ordered_views)

    def _read_rows(self, sql, params, limit):
        with self._cursor() as cursor:
            cursor.execute(sql, *params)
            return cursor.fetchmany(limit)

    def _trace_page(self, sql, params, max_rows, record_type, numeric, integers=()):
        limit = validate_max_rows(max_rows) + 1
        rows = self._read_rows(sql, (limit, *params), limit)
        records = tuple(_record(record_type, row, numeric, integers) for row in rows[:max_rows])
        return records, len(rows) > max_rows

    def fetch_material_master(self, *, material_ids: tuple[str, ...]) -> tuple[MaterialMasterRecord, ...]:
        self._require_live()
        ids = validate_material_ids(material_ids)
        supplied = ", ".join("(?)" for _ in ids)
        limit = len(ids) * 10
        sql = f"""
            WITH requested AS (
                SELECT material_id FROM (VALUES {supplied}) AS supplied(material_id)
            ), ranked AS (
            SELECT r.material_id, c.[sap], c.[fecha_creacion], c.[mercado],
                c.[cliente], c.[descripcion], c.[innova], c.[innova_v1], c.[correlativo_innova],
                c.[tipo_caja], c.[vida_util_dias], c.[estandar], c.[estado], c.[peso_neto],
                c.[peso_bruto], c.[sernapesca], c.[rango_peso_neto], c.[minimo_unidades],
                c.[unidades_promedio], c.[maximo_unidades], c.[validado_sino], c.[planta_habilitada],
                ROW_NUMBER() OVER (PARTITION BY r.material_id ORDER BY c.[fecha_creacion] DESC) AS rn
            FROM requested AS r
            LEFT JOIN [IND].[consolidadoMaterialesXLS] AS c
              ON TRY_CONVERT(bigint, LTRIM(RTRIM(CAST(c.[sap] AS varchar(50)))))
                 = TRY_CONVERT(bigint, r.material_id)
            )
            SELECT TOP (?) r.material_id, [sap], [fecha_creacion], [mercado], [cliente],
                [descripcion], [innova], [innova_v1], [correlativo_innova], [tipo_caja],
                [vida_util_dias], [estandar], [estado], [peso_neto], [peso_bruto], [sernapesca],
                [rango_peso_neto], [minimo_unidades], [unidades_promedio], [maximo_unidades],
                [validado_sino], [planta_habilitada]
            FROM ranked AS r WHERE rn <= 10
            ORDER BY TRY_CONVERT(bigint, r.material_id), rn
        """
        rows = self._read_rows(sql, (*ids, limit), limit)
        return tuple(_record(MaterialMasterRecord, row, (10, 13, 14, 17, 18, 19)) for row in rows)

    def fetch_oh08_summary(self, *, material_ids: tuple[str, ...], window_start: str,
                           window_end: str) -> tuple[Oh08SummaryRecord, ...]:
        self._require_live()
        ids = tuple(dict.fromkeys(
            value for mid in validate_material_ids(material_ids)
            for value in (pad_sap_material_id(mid), mid)
        ))
        dates = validate_oh08_window(window_start, window_end)
        placeholders = ", ".join("?" for _ in ids)
        sql = f"""
            SELECT TOP (?) [Material], COUNT(*), MIN([Fecha_de_contabilización]),
                MAX([Fecha_de_contabilización]), MAX([Material_T]), MAX([Calidad_del_producto]),
                MAX([Calibre_del_producto]), MAX([Tipo_de_caja_para_sa]), MAX([Tipo_de_presentación]),
                MAX([Código_producto_Sern]), MAX([Estandar])
            FROM [IND].[vListaMateriales_OH08]
            WHERE [Fecha_de_contabilización] >= CAST(? AS date)
              AND [Fecha_de_contabilización] < CAST(? AS date)
              AND [Material] IN ({placeholders})
            GROUP BY [Material]
        """
        limit = len(ids) + 1
        rows = self._read_rows(sql, (limit, *dates, *ids), limit)
        return tuple(_record(Oh08SummaryRecord, row, integers=(1,)) for row in rows)

    def fetch_order_status(self, *, order_number=None, material_id=None, plant=None,
                           window_start=None, window_end=None, max_rows=50
                           ) -> tuple[tuple[OrderStatusRecord, ...], bool]:
        self._require_live()
        where, params = _bw_filters(
            "[Nro_Orden]", "[Centro]", "[Fe.contabilización]",
            order_number, material_id, plant, window_start, window_end,
        )
        sql = f"""
            SELECT TOP (?) [Nro_Orden], [Orden_texto], [Clase_de_orden], [Número_de_orden_exte],
                [Centro], [Centro_texto], [Material], [Material_texto], [Status], [Status_texto],
                [Fecha_Creacion], [Fe.contabilización], [Moneda], [UM_base], [Presupuesto],
                [Real], [Comprometido], [Asignado], [Disponible], [Cantidad]
            FROM [BW].[vStatusOrdenesCO_OH14_V2] WHERE {where}
            ORDER BY [Fe.contabilización] DESC, [Nro_Orden] DESC
        """
        return self._trace_page(sql, params, max_rows, OrderStatusRecord, range(14, 20))

    def fetch_plan_compliance(self, *, order_number=None, material_id=None, plant=None,
                              window_start=None, window_end=None, max_rows=50
                              ) -> tuple[tuple[PlanComplianceRecord, ...], bool]:
        self._require_live()
        where, params = _bw_filters(
            "[Orden_Numero]", "[Centro_productivo]", "[Fecha_de_contabilización]",
            order_number, material_id, plant, window_start, window_end,
        )
        sql = f"""
            SELECT TOP (?) [Orden_Numero], [Material], MAX([Material_texto]), [Centro_productivo],
                MAX([Centro_productivo_texto]), MAX([Calidad_Aqua]), MAX([Calibre_Aqua]),
                MAX([Mercado]), MIN([Fecha_de_contabilización]), MAX([Fecha_de_contabilización]),
                SUM([KG_Plan_Modificado]), SUM([KG_Real]), SUM([CJ_Plan_Modificado]),
                SUM([CJ_Real]), COUNT(*)
            FROM [BW].[vCumplimientoPlanProd_OH11] WHERE {where}
            GROUP BY [Orden_Numero], [Material], [Centro_productivo]
            ORDER BY MAX([Fecha_de_contabilización]) DESC, [Orden_Numero] DESC
        """
        return self._trace_page(sql, params, max_rows, PlanComplianceRecord, range(10, 14), (14,))

    def fetch_pt_lot_summary(self, *, lot=None, material_id=None, window_start=None,
                             window_end=None, max_rows=50
                             ) -> tuple[tuple[PtLotSummaryRecord, ...], bool]:
        self._require_live()
        request = validate_pt_lot_summary_request(
            lot, material_id, window_start, window_end, max_rows
        )
        filters, params = [], []
        if request["lot"] is not None:
            filters.append("[Lote producción final] = ?")
            params.append(request["lot"])
        if request["material_id"] is not None:
            filters.append("[Material] = ?")
            params.append(int(request["material_id"]))
        _add_dates(
            filters, params, "[Fecha de contabilización]",
            request["window_start"], request["window_end"],
        )
        sql = f"""
            SELECT TOP (?) [Lote producción final], CAST([Material] AS varchar(30)),
                MAX([Material_T]), [CentroSAP], MAX([Planta_Elaboradora]), MAX([Producto]),
                MAX([Calidad]), MAX([Calibre]), MAX([Tipo de caja]), [CMV], MAX([TipoMovimiento]),
                MAX([Tipo_de Lote]), MAX([Especie]), MAX([Lote RE]), MAX([Centro C]),
                MAX([Jaulas de cultivo]), MIN([Fecha de contabilización]),
                MAX([Fecha de contabilización]), SUM([Peso_Etiqueta]), SUM([Cajas]), COUNT(*)
            FROM [IND].[vPT_Consolidado] WHERE {" AND ".join(filters)}
            GROUP BY [Lote producción final], [Material], [CentroSAP], [CMV]
            ORDER BY MAX([Fecha de contabilización]) DESC, [Lote producción final] DESC
        """
        return self._trace_page(
            sql, params, request["max_rows"], PtLotSummaryRecord, (18, 19), (20,)
        )

    def fetch_lot_accounting(self, *, lot: str, window_start: str | None = None,
                             window_end: str | None = None, max_rows: int = 50
                             ) -> tuple[tuple[LotAccountingRecord, ...], bool]:
        self._require_live()
        request = validate_lot_trace_request(
            lot, window_start, window_end, max_rows=max_rows
        )
        sql = """
            SELECT TOP (?) [Lote producción final], [Centro SAP], [PRODUCTO], [CodContable],
                [Tipo_de Lote], [Minimo], [Maximo], [Fecha creación de Lote],
                [Fecha de contabilización], [Fecha Etiquetado], [Kilos], [Cajas]
            FROM [IND].[vContabilizacionLotes]
            WHERE [Lote producción final] = ?
              AND [Fecha de contabilización] >= CAST(? AS date)
              AND [Fecha de contabilización] < CAST(? AS date)
            ORDER BY [Fecha de contabilización] DESC
        """
        params = (
            request["lot"], request["window_start"], request["window_end"]
        )
        return self._trace_page(
            sql, params, request["max_rows"], LotAccountingRecord, (10, 11)
        )

    def fetch_harvest_f5(self, *, lot: str, window_start: str | None = None,
                         window_end: str | None = None, max_rows: int = 50
                         ) -> tuple[tuple[HarvestF5Record, ...], bool]:
        self._require_live()
        request = validate_lot_trace_request(
            lot, window_start, window_end, max_rows=max_rows
        )
        outer_columns = (
            "[Id], [LoteTrazable], [DescTipoLote], [NombrePlantaE], [NombreEsp], "
            "[DescProd], [NombreCentroC], [JaulasLote], [NroF5], [FechaCosecha], "
            "[FechaIngPta], [LotesOrig], [CertGgn], [CertAsc], [CertBap], "
            "[DescCalidad], [DescCalibre], [NroPiezas], [Kilos], [PorcRendimiento]"
        )
        columns = (
            "[Id], [LoteTrazable], [DescTipoLote], [NombrePlantaE], [NombreEsp], "
            "[DescProd], [NombreCentroC], [JaulasLote], [NroF5], [FechaCosecha], "
            "[FechaIngPta], [LotesOrig], [CertGgn], [CertAsc], [CertBap], "
            "[DescCalidad], [DescCalibre], "
            "TRY_CONVERT(float, REPLACE([NroPiezas], ',', '.')) AS [NroPiezas], "
            "TRY_CONVERT(float, REPLACE([Kilos], ',', '.')) AS [Kilos], "
            "TRY_CONVERT(float, REPLACE([PorcRendimiento], ',', '.')) AS [PorcRendimiento]"
        )
        sql = f"""
            SELECT TOP (?) {outer_columns} FROM (
                SELECT {columns}
                FROM [IND].[AquainSAP_BASE_MM_CONSOLIDADO]
                WHERE [LoteTrazable] = ?
                  AND [FechaCosecha] >= CAST(? AS date)
                  AND [FechaCosecha] < CAST(? AS date)
                UNION ALL
                SELECT {columns}
                FROM [IND].[AquainSAP_BASE_MM_CONSOLIDADO]
                WHERE [LoteTrazableF5] = ?
                  AND ([LoteTrazable] IS NULL OR [LoteTrazable] <> ?)
                  AND [FechaCosecha] >= CAST(? AS date)
                  AND [FechaCosecha] < CAST(? AS date)
            ) AS bounded
            ORDER BY [Id] DESC
        """
        lot_code = request["lot"]
        start, end = request["window_start"], request["window_end"]
        params = (lot_code, start, end, lot_code, lot_code, start, end)
        return self._trace_page(
            sql, params, request["max_rows"], HarvestF5Record, (17, 18, 19), (0,)
        )

    def fetch_mb51_summary(self, *, view_scope, window_start, window_end, material_id=None,
                           lot=None, plant=None, storage_location=None, movement_type=None,
                           order_number=None, reservation_id=None, max_rows=50
                           ) -> tuple[tuple[Mb51SummaryRecord, ...], bool]:
        self._require_live()
        _scope_key, source, params = _mb51_source(
            view_scope, window_start, window_end, "summary", material_id,
            lot, plant, storage_location, movement_type, order_number, reservation_id, max_rows)
        sql = f"""
            SELECT TOP (?) [id_material], MAX([descripcion_material]), [id_centro],
                [id_almacen], [id_clase_movimiento], [unidad_medida_base], COUNT(*),
                SUM([cantidad_base]), SUM([importe_moneda_local]),
                MIN([fecha_contabilizacion]), MAX([fecha_contabilizacion])
            {source}
            GROUP BY [id_material], [id_centro], [id_almacen], [id_clase_movimiento], [unidad_medida_base]
            ORDER BY MAX([fecha_contabilizacion]) DESC, [id_material] ASC,
                [id_centro] ASC, [id_almacen] ASC, [id_clase_movimiento] ASC, [unidad_medida_base] ASC
        """
        return self._trace_page(sql, params, max_rows, Mb51SummaryRecord, (7, 8), (6,))

    def fetch_mb51_detail(self, *, view_scope, window_start, window_end, material_id=None,
                          lot=None, plant=None, storage_location=None, movement_type=None,
                          order_number=None, reservation_id=None, max_rows=50
                          ) -> tuple[tuple[Mb51MovementRecord, ...], bool]:
        self._require_live()
        scope_key, source, params = _mb51_source(
            view_scope, window_start, window_end, "detail", material_id,
            lot, plant, storage_location, movement_type, order_number, reservation_id, max_rows)
        has_po, has_order_res = _MB51_SCOPE_COLUMNS[scope_key]
        po_col = "[id_pedido_compras]" if has_po else "CAST(NULL AS varchar(50))"
        order_col = "[id_orden_fabricacion]" if has_order_res else "CAST(NULL AS varchar(50))"
        res_col = "[id_reserva]" if has_order_res else "CAST(NULL AS varchar(50))"
        res_pos_col = "[posicion_reserva]" if has_order_res else "CAST(NULL AS varchar(50))"
        sql = f"""
            SELECT TOP (?) [id_documento_material], [posicion_documento_material],
                [ejercicio_documento_material], [id_clase_movimiento], [id_material],
                [descripcion_material], [id_centro], [id_almacen], [id_lote], [id_entrega],
                {po_col}, {order_col}, {res_col}, {res_pos_col},
                [fecha_contabilizacion], [fecha_documento], [hora_entrada], [cantidad_base],
                [unidad_medida_base], [cantidad_entrada], [unidad_medida_entrada],
                [importe_moneda_local], [moneda], [referencia_documento]
            {source}
            ORDER BY [fecha_contabilizacion] DESC, [id_documento_material] DESC,
                [posicion_documento_material] ASC
        """
        return self._trace_page(sql, params, max_rows, Mb51MovementRecord, (17, 19, 21))

    def fetch_pt_stock(self, *, material_id=None, lot=None, plant=None, storage_location=None,
                       snapshot_date=None, max_rows=50) -> tuple[tuple[PtStockRecord, ...], bool]:
        self._require_live()
        request = validate_pt_stock_request(material_id, lot, plant, storage_location,
                                            snapshot_date, max_rows)
        return self._pt_page(request, max_rows)

    def fetch_pt_stock_anomalies(self, *, plant=None, material_id=None, snapshot_date=None,
                                 expiring_within_days=30, max_rows=50
                                 ) -> tuple[tuple[PtStockRecord, ...], bool]:
        self._require_live()
        request = validate_stock_anomalies_request(
            plant, material_id, snapshot_date, expiring_within_days, max_rows
        )
        return self._pt_page(request, request["max_rows"], request["expiring_within_days"])

    def _pt_page(self, request, max_rows, expiry_days=None):
        where, params = _inventory_filters("[Material]", request, (
            ("[Número_de_lote]", "lot"),
            ("[Centro]", "plant"),
            ("[Almacén]", "storage_location"),
        ))
        snapshot = "(SELECT MAX(x.[Fecha_Snapshot]) FROM [BW].[vStock_PT_Acuicola_OH20] AS x)"
        if request["snapshot_date"] is not None:
            snapshot = "CAST(? AS date)"
            params.append(request["snapshot_date"])
        where += f" AND [Fecha_Snapshot] = {snapshot}"
        order = """[Total_Stock] DESC, [Material] ASC, [Número_de_lote] ASC,
                [Centro] ASC, [Almacén] ASC, [Estado_del_Lote] ASC, [Fecha_Caducidad] ASC"""
        if expiry_days is not None:
            where += """ AND ([Stock_Bloqueado] > 0 OR [Stock_Inspección] > 0 OR [Total_Stock] < 0
                OR [Stock_Libre_utilización] < 0 OR [Stock_Inspección] < 0
                OR [Stock_Transito] < 0 OR [Stock_Bloqueado] < 0
                OR ([Fecha_Caducidad] IS NOT NULL
                    AND [Fecha_Caducidad] <= DATEADD(day, ?, [Fecha_Snapshot])))"""
            params.append(expiry_days)
            order = """[Stock_Bloqueado] DESC, [Stock_Inspección] DESC, [Fecha_Caducidad] ASC,
                [Material] ASC, [Número_de_lote] ASC, [Centro] ASC, [Almacén] ASC"""
        sql = f"""
            SELECT TOP (?) [Fecha_Snapshot], [Centro], [Centro_Texto], [Almacén],
                [Almacén_Texto], [Material], [Material_Texto], [Número_de_lote],
                [Estado_del_Lote], [Estado_del_Lote_texto], [Fecha_fabricación],
                [Fecha_Caducidad], [Vida_útil_restante], [Clasificación_vida_útil_texto],
                [Calidad], [Nivel_4_-_Calibre_Calidad_texto], [Corte], [Mercado], [Especie],
                [Unidad_de_medida_bas], [Total_Stock], [Stock_Libre_utilización],
                [Stock_Inspección], [Stock_Transito], [Stock_Bloqueado], [Total_Stock_CJ],
                [Stock_Inspección_CJ], [Stock_Transito_CJ], [Stock_Bloqueado_CJ]
            FROM [BW].[vStock_PT_Acuicola_OH20]
            WHERE {where}
            ORDER BY {order}
        """
        return self._trace_page(sql, params, max_rows, PtStockRecord, range(20, 29))

    def fetch_rim_stock(self, *, material_ids=(), plant=None, storage_location=None,
                        calmonth=None, max_rows=50) -> tuple[tuple[RimStockRecord, ...], bool]:
        self._require_live()
        filters, params = [], []
        request = validate_rim_stock_request(
            None if material_ids == () else material_ids, plant, storage_location, calmonth, max_rows
        )
        ids = request["material_ids"]
        if ids:
            markers = ", ".join("?" for _ in ids)
            filters.append("TRY_CONVERT(bigint, LTRIM(RTRIM(CAST(s.[Material] "
                           f"AS varchar(50))))) IN ({markers})")
            params.extend(int(value) for value in ids)
        if plant is not None:
            filters.append("s.[Centro] = ?")
            params.append(request["plant"])
        if storage_location is not None:
            filters.append("s.[Almacén] = ?")
            params.append(request["storage_location"])
        cte = join = ""
        if calmonth is None:
            cte = """WITH latest_month AS (
                SELECT [Centro], MAX([Año_natural/Mes]) AS max_calmonth
                FROM [BW].[vInformeStockRIM_OH13] GROUP BY [Centro])"""
            join = """JOIN latest_month AS lm ON s.[Centro] = lm.[Centro]
                AND s.[Año_natural/Mes] = lm.max_calmonth"""
        else:
            filters.append("s.[Año_natural/Mes] = ?")
            params.append(request["calmonth"])
        sql = f"""
            {cte}
            SELECT TOP (?) s.[Centro], s.[Año_natural/Mes], s.[Almacén], s.[Material],
                s.[Material_T], s.[UM_base], s.[Stock_Libre], s.[Stock_en_Tránsito]
            FROM [BW].[vInformeStockRIM_OH13] AS s {join}
            WHERE {' AND '.join(filters)}
            ORDER BY s.[Centro], s.[Material], s.[Almacén], s.[UM_base]
        """
        return self._trace_page(sql, params, max_rows, RimStockRecord, (6, 7))

    def fetch_emitted_labels(self, *, label_number=None, lot=None, sap_lot=None,
                             material_id=None, work_order=None, plant=None, max_rows=50,
                             window_start=None, window_end=None
                             ) -> tuple[tuple[EmittedLabelRecord, ...], bool]:
        self._require_live()
        request = validate_labels_request(
            label_number, lot, sap_lot, material_id, work_order, plant,
            max_rows, window_start, window_end,
        )
        return self._label_page(request, max_rows)

    def fetch_label_anomalies(self, *, plant=None, material_id=None, lot=None, work_order=None,
                              max_rows=50, window_start=None, window_end=None
                              ) -> tuple[tuple[EmittedLabelRecord, ...], bool]:
        self._require_live()
        request = validate_label_anomalies_request(
            plant, material_id, lot, work_order, max_rows,
            window_start, window_end,
        )
        return self._label_page(request, max_rows, anomalies=True)

    def _label_page(self, request, max_rows, *, anomalies=False):
        where, params = _inventory_filters("[Código SAP material]", request, (
            ("[N° Etiqueta]", "label_number"),
            ("[Lote Trazable]", "lot"),
            ("[Lote Sap]", "sap_lot"),
            ("[Orden Trabajo]", "work_order"),
            ("[Centro]", "plant"),
        ))
        filters = [where] if where else []
        params = list(params)
        _add_dates(
            filters, params, "[Fe.fabricación]",
            request["window_start"], request["window_end"],
        )
        where = " AND ".join(filters)
        order = "[N° Etiqueta] ASC"
        if anomalies:
            restrictions = " OR ".join(
                f"NULLIF(LTRIM(RTRIM(ISNULL([Restricción {n}], ''))), '') IS NOT NULL"
                for n in range(1, 6)
            )
            weight = "TRY_CONVERT(float, REPLACE([Peso Neto real de la Caja], ',', '.'))"
            statuses = ", ".join(f"'{value}'" for value in sorted(AFFIRMATIVE_LABEL_STATUSES))
            shipping = "LOWER(LTRIM(RTRIM(ISNULL([Status de envío], ''))))"
            shipping_flags = " OR ".join(
                f"CHARINDEX('{token}', {shipping}) > 0" for token in SHIPPING_PENDING_TOKENS
            )
            where += f""" AND ({restrictions} OR {weight} IS NULL OR {weight} <= 0
                OR LOWER(LTRIM(RTRIM(ISNULL([Estado], '')))) NOT IN ('', {statuses})
                OR {shipping_flags})"""
            order = "[Fe.fabricación] DESC, [N° Etiqueta] DESC, [Código SAP material] ASC, [Centro] ASC"
        markets = ", ".join(f"[{market}]" for market in KEY_LABEL_MARKETS)
        sql = f"""
            SELECT TOP (?) [N° Etiqueta], [Centro], [Estado], [Código SAP material],
                [Texto breve de material], [Fe.fabricación], [FeCaduc/FePreferCons],
                TRY_CONVERT(float, REPLACE([Peso Neto real de la Caja], ',', '.')),
                [Lote Trazable], [Lote Sap], [Planta Elaboradora], [Centro de Cultivo],
                [Jaulas de Cultivo], [Global GAP], [Certificación ASC], [Certificación BAP],
                [Restricción 1], [Restricción 2], [Restricción 3], [Restricción 4], [Restricción 5],
                [N° Transporte], [Orden Trabajo], [Status de envío], [Código de embalaje superior],
                [Envases por Embalaje], [Pedido], [Referencia PO], {markets}
            FROM [IND].[vZPR_CONSULTA_ETIQ_N]
            WHERE {where} ORDER BY {order}
        """
        limit = validate_max_rows(max_rows) + 1
        rows = self._read_rows(sql, (limit, *params), limit)
        return tuple(_label_record(row) for row in rows[:max_rows]), len(rows) > max_rows

    def operational_logs_available(self) -> bool:
        return self.live_available() and operational_logs_allowed(self._environ)

    def fetch_dataset_freshness(self, *, datasets: tuple[str, ...]) -> tuple[DatasetFreshnessRecord, ...]:
        self._require_live()
        datasets = validate_freshness_datasets(datasets)
        if "shoplogix_paros" in datasets and not self.operational_logs_available():
            raise SourceUnavailable(
                "source_unavailable", "Dataset shoplogix_paros requires SYNAPSE_OPERATIONAL_LOGS opt-in"
            )
        records = []
        db = self._odbc
        if db is None:
            try:
                import pyodbc as db
            except ImportError:
                db = None
        odbc_error = getattr(db, "Error", None)
        with self._cursor() as cursor:
            for key in datasets:
                name, kind, sql = _FRESHNESS[key]
                try:
                    try:
                        cursor.execute(sql)
                        marker = cursor.fetchone()[0]
                    except Exception as error:
                        fallback = _FRESHNESS_FALLBACKS.get(key)
                        if (
                            fallback is None
                            or odbc_error is None
                            or not isinstance(error, odbc_error)
                            or _is_timeout(error)
                        ):
                            raise
                        name, fallback_sql = fallback
                        cursor.execute(fallback_sql)
                        marker = cursor.fetchone()[0]
                    records.append(
                        DatasetFreshnessRecord(
                            key, name, _text(marker), kind, marker is not None
                        )
                    )
                except Exception as error:
                    if odbc_error is None or not isinstance(error, odbc_error):
                        raise
                    failure_code = (
                        "source_timeout" if _is_timeout(error) else "source_error"
                    )
                    records.append(
                        DatasetFreshnessRecord(
                            key, name, None, kind, False, failure_code
                        )
                    )
        return tuple(records)

    def _operational_request(self, start, end, source, **filters):
        self._require_live()
        if not operational_logs_allowed(self._environ):
            raise SourceUnavailable("source_unavailable", "Operational logs require SYNAPSE_OPERATIONAL_LOGS opt-in")
        return validate_downtime_pm_request(start, end, source, **filters)

    def fetch_shoplogix_downtime(self, *, window_start, window_end, plant=None, area=None,
                                 machine=None, max_rows=50
                                 ) -> tuple[tuple[ShoplogixDowntimeRecord, ...], bool]:
        request = self._operational_request(
            window_start, window_end, "shoplogix", plant=plant, area=area, machine=machine, max_rows=max_rows
        )
        filters, params = [], []
        _add_dates(filters, params, "TRY_CONVERT(date, [fecha])", request["window_start"], request["window_end"])
        for column, key in (("planta", "plant"), ("area_proceso", "area"), ("maquina", "machine")):
            fragment = request[key]
            if fragment is not None:
                filters.append(f"CHARINDEX(LOWER(?), LOWER([{column}])) > 0")
                params.append(fragment)
        sql = f"""
            SELECT TOP (?) [planta], [area_proceso], [maquina], [categoria_detencion], [motivo],
                SUM([api_duration]), SUM([api_occurences]),
                MIN(TRY_CONVERT(date, [fecha])), MAX(TRY_CONVERT(date, [fecha]))
            FROM [IND_GOLD].[SHOPLOGIX_FACT_PAROS]
            WHERE {" AND ".join(filters)}
            GROUP BY [planta], [area_proceso], [maquina], [categoria_detencion], [motivo]
            ORDER BY SUM([api_duration]) DESC, SUM([api_occurences]) DESC,
                [planta] ASC, [area_proceso] ASC, [maquina] ASC, [motivo] ASC, [categoria_detencion] ASC
        """
        return self._trace_page(sql, params, max_rows, ShoplogixDowntimeRecord, (5,), (6,))

    def fetch_sap_pm_orders(self, *, window_start, window_end, plant=None, equipment=None,
                            max_rows=50) -> tuple[tuple[SapPmOrderRecord, ...], bool]:
        sql = """
            SELECT TOP (?) [Id], [Aufnr], [Auart], [Iwerk], [Equnr], [Eqktx], [Ktext],
                [Iphas], [IAstatex], [Gstrp], [Gltrp], [Arbpl], [Ilart]
            FROM [IND].[sapPM_IW39] WHERE [Gstrp] >= ? AND [Gstrp] < ?
        """
        return self._pm_page(sql, "[Gstrp]", SapPmOrderRecord, window_start, window_end,
                             plant, equipment, max_rows)

    def fetch_sap_pm_notifications(self, *, window_start, window_end, plant=None, equipment=None,
                                   max_rows=50) -> tuple[tuple[SapPmNotificationRecord, ...], bool]:
        sql = """
            SELECT TOP (?) [Id], [Aufnr], [Iwerk], [Equnr], [Eqktx], [Arbpl], [Erdat],
                [Ausvn], [Ausbs], [Eauszt], [Msaus], [IQstatex], [Ktxtcd], [Ktxtgr]
            FROM [IND].[sapPM_IW29] WHERE [Erdat] >= ? AND [Erdat] < ?
        """
        return self._pm_page(sql, "[Erdat]", SapPmNotificationRecord, window_start, window_end,
                             plant, equipment, max_rows)

    def _pm_page(self, sql, date_column, record_type, start, end, plant, equipment, max_rows):
        source = "pm_orders" if record_type is SapPmOrderRecord else "pm_notifications"
        request = self._operational_request(
            start, end, source, plant=plant, equipment=equipment, max_rows=max_rows
        )
        window = request["window_start"], request["window_end"]
        limit = request["max_rows"] + 1
        params = [limit, *(int(day.replace("-", "")) for day in window)]
        for column, key in (("Iwerk", "plant"), ("Equnr", "equipment")):
            fragment = request[key]
            if fragment is not None:
                sql += f" AND [{column}] = ?"
                params.append(fragment)
        sql += f" ORDER BY {date_column} DESC, [Id] DESC"
        rows = self._read_rows(sql, params, limit)
        return tuple(_pm_record(record_type, row) for row in rows[:max_rows]), len(rows) > max_rows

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

from .master_trace import (
    MAX_MATERIAL_WINDOW_DAYS, normalize_sap_material_id, pad_sap_material_id,
    validate_material_ids, validate_lot_code,
    validate_order_number as validate_order_number,
    validate_plant_code as validate_plant_code,
    validate_date_window, validate_max_rows, validate_order_status_request,
)
from .catalog import (
    LIVE_ALIAS, validate_object_name, validate_pagination, validate_query_fragment,
    validate_schema, validate_table_type,
)
from .contracts import (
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
        dates = validate_date_window(window_start, window_end, max_days=MAX_MATERIAL_WINDOW_DAYS)
        if dates[0] is None:
            raise SynapseQueryError("invalid_window", "OH08 requires a date window")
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
        filters, params = [], []
        if lot is not None:
            filters.append("[Lote producción final] = ?")
            params.append(validate_lot_code(lot))
        elif material_id is None or window_start is None:
            raise SynapseQueryError("missing_filter", "Lot or material with date window required")
        if material_id is not None:
            filters.append("[Material] = ?")
            params.append(int(normalize_sap_material_id(material_id)))
        dates = validate_date_window(window_start, window_end, max_days=180)
        _add_dates(filters, params, "[Fecha de contabilización]", *dates)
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
        return self._trace_page(sql, params, max_rows, PtLotSummaryRecord, (18, 19), (20,))

    def fetch_lot_accounting(self, *, lot: str, max_rows: int = 50
                             ) -> tuple[tuple[LotAccountingRecord, ...], bool]:
        self._require_live()
        sql = """
            SELECT TOP (?) [Lote producción final], [Centro SAP], [PRODUCTO], [CodContable],
                [Tipo_de Lote], [Minimo], [Maximo], [Fecha creación de Lote],
                [Fecha de contabilización], [Fecha Etiquetado], [Kilos], [Cajas]
            FROM [IND].[vContabilizacionLotes] WHERE [Lote producción final] = ?
            ORDER BY [Fecha de contabilización] DESC
        """
        return self._trace_page(sql, (validate_lot_code(lot),), max_rows, LotAccountingRecord, (10, 11))

    def fetch_harvest_f5(self, *, lot: str, max_rows: int = 50
                         ) -> tuple[tuple[HarvestF5Record, ...], bool]:
        self._require_live()
        lot = validate_lot_code(lot)
        sql = """
            SELECT TOP (?) [Id], [LoteTrazable], [DescTipoLote], [NombrePlantaE], [NombreEsp],
                [DescProd], [NombreCentroC], [JaulasLote], [NroF5], [FechaCosecha], [FechaIngPta],
                [LotesOrig], [CertGgn], [CertAsc], [CertBap], [DescCalidad], [DescCalibre],
                TRY_CONVERT(float, REPLACE([NroPiezas], ',', '.')),
                TRY_CONVERT(float, REPLACE([Kilos], ',', '.')),
                TRY_CONVERT(float, REPLACE([PorcRendimiento], ',', '.'))
            FROM [IND].[AquainSAP_BASE_MM_CONSOLIDADO]
            WHERE [LoteTrazable] = ? OR [LoteTrazableF5] = ? ORDER BY [Id] DESC
        """
        return self._trace_page(sql, (lot, lot), max_rows, HarvestF5Record, (17, 18, 19), (0,))

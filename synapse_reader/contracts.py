"""Shared hexagonal ports, env gates, and typed contracts for synapse_reader.

Zero database, network, subprocess, or filesystem I/O lives here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Protocol, runtime_checkable

DEFAULT_SYNAPSE_SERVER = "synw-prd-datalake-eus2-ondemand"
DEFAULT_SYNAPSE_DATABASE = "ondemand"
DEFAULT_SYNAPSE_ENDPOINT = f"{DEFAULT_SYNAPSE_SERVER}.sql.azuresynapse.net"

SYNAPSE_LIVE_SQL_ENV = "SYNAPSE_LIVE_SQL"
SYNAPSE_REVEAL_SQL_ENV = "SYNAPSE_REVEAL_SQL"
SYNAPSE_SERVER_ENV = "SYNAPSE_SERVER"
SYNAPSE_DATABASE_ENV = "SYNAPSE_DATABASE"
SYNAPSE_ODBC_DRIVER_ENV = "SYNAPSE_ODBC_DRIVER"

ALLOWED_SCHEMAS = ("BW", "IND", "IND_GOLD")
ALLOWED_TABLE_TYPES = ("ALL", "BASE TABLE", "VIEW")

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _truthy_env(
    name: str, environ: Mapping[str, str] | None = None
) -> bool:
    source = os.environ if environ is None else environ
    raw = source.get(name)
    return isinstance(raw, str) and raw.strip().lower() in _TRUTHY


def live_sql_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the local operator explicitly opted in to live Synapse reads."""
    return _truthy_env(SYNAPSE_LIVE_SQL_ENV, environ)


def reveal_sql_allowed(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the local operator explicitly opted in to view SQL reveal."""
    return _truthy_env(SYNAPSE_REVEAL_SQL_ENV, environ)


class SynapseQueryError(ValueError):
    """Typed rejection for invalid caller-supplied query parameters."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(detail)


class SourceUnavailable(RuntimeError):
    """Raised when live Synapse reads are disabled or unavailable."""

    def __init__(self, code: str = "source_unavailable", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class CatalogUnavailable(RuntimeError):
    """Redacted transport, auth, endpoint, or query failure."""

    def __init__(self, code: str = "catalog_unavailable", detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


@dataclass(frozen=True)
class TableSummary:
    schema: str
    name: str
    table_type: str


@dataclass(frozen=True)
class ColumnInfo:
    position: int
    name: str
    data_type: str
    max_length: int | None
    precision: int | None
    scale: int | None
    nullable: bool


@dataclass(frozen=True)
class ViewDefinition:
    schema: str
    name: str
    table_type: str
    definition_sql: str | None


@dataclass(frozen=True)
class SchemaObjectCount:
    schema: str
    table_type: str
    count: int


@runtime_checkable
class CatalogSource(Protocol):
    """Read-only catalog port implemented by DemoCatalog and SynapseCatalog."""

    is_demo: bool
    server_name: str
    database_name: str

    def live_available(self) -> bool: ...

    def schema_counts(self) -> tuple[SchemaObjectCount, ...]: ...

    def list_tables(
        self,
        *,
        schema: str | None = None,
        query: str | None = None,
        table_type: str = "ALL",
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[tuple[TableSummary, ...], int, bool]: ...

    def list_columns(
        self,
        *,
        schema: str,
        table: str,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[tuple[ColumnInfo, ...], int, bool] | None: ...

    def get_view_definition(
        self, *, schema: str, name: str
    ) -> ViewDefinition | None: ...

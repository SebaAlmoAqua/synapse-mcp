# Synapse Reader MCP (`synapse-mcp`)

Read-only Azure Synapse Serverless SQL catalog exposed over MCP stdio. The
server exposes four bounded metadata tools (`synapse_catalog_status`,
`synapse_tables`, `synapse_columns`, `synapse_view_definition`) for the
allowed schemas `BW`, `IND`, and `IND_GOLD`. There is no arbitrary SQL
execution endpoint and no table row data access.

## Architecture

The package follows a small hexagonal layout: pure catalog policy and response
views sit in the core, a `CatalogSource` port separates metadata reads from
the transport, and two adapters implement the port (inline demo data and an
Entra ID token-bound read-only ODBC adapter). The MCP stdio server is a thin
composition root that validates caller input before touching any source.

```mermaid
flowchart LR
    C[MCP Client] -->|JSON-RPC over stdio| S[synapse_reader.server]
    S --> V[Pure validation + views<br/>catalog.py]
    S --> P{{CatalogSource port<br/>contracts.py}}
    P --> D[DemoCatalog<br/>demo.py]
    P --> A[SynapseCatalog<br/>adapter.py]
    A -->|Entra ID token-bound ODBC<br/>ReadOnly intent| X[(Azure Synapse<br/>Serverless SQL)]
```

- `synapse_reader/contracts.py`: shared typed contracts, environment gate
  helpers, and the `CatalogSource` protocol.
- `synapse_reader/catalog.py`: pure identifier validation, SQL tokenization,
  SQL reference extraction, and response formatters. No I/O.
- `synapse_reader/demo.py`: deterministic synthetic catalog for `--demo` and
  tests.
- `synapse_reader/adapter.py`: live read-only ODBC adapter for Synapse
  Serverless SQL using an Entra ID access token and read-only connection
  intent.
- `synapse_reader/server.py`: MCP stdio server exposing the four tools.

## Tools

All tools validate caller-supplied parameters before accessing any catalog
source and return typed error payloads for invalid input.

### `synapse_catalog_status()`

Reports catalog source status and mode (`demo`, `live`, or `unavailable`),
schema object counts grouped by schema and table type, a logical `server_name` alias
(`demo-synapse` or `synapse-ondemand`), the database name, and the current `SYNAPSE_LIVE_SQL` / `SYNAPSE_REVEAL_SQL`
switch states. Outside `--demo`, an unavailable source returns
`status: "source_unavailable"` with `demo: false` and never falls back to the
demo catalog.

### `synapse_tables(schema=None, query=None, table_type="ALL", page=1, page_size=50)`

Pages tables and views across the allowed schemas. Supports optional schema
filter (`BW`, `IND`, `IND_GOLD`, case-insensitive), case-insensitive name
substring `query` (literal, including wildcard characters), and `table_type` filter (`ALL`, `BASE TABLE`, `VIEW`).
Returns `items`, `total`, `returned`, `page`, `page_size`, and `has_more`.

### `synapse_columns(table, schema="IND", page=1, page_size=100)`

Pages column metadata for one table or view. Returns position, name, data
type, max length, precision, scale, and nullability for each column.

### `synapse_view_definition(name, schema="IND", include_sql=False)`

Returns table type, SQL presence, SQL length, SHA-256 hash, and referenced
`schema.object` pairs extracted from `FROM`, `JOIN` and `APPLY` clauses.
Three-part names omit the database prefix. Comments and string literals
are ignored. The raw SQL text (`definition_sql`) is returned
only when both `include_sql=true` is requested and `SYNAPSE_REVEAL_SQL` is
enabled. Otherwise, `include_sql=true` returns `sql_redacted: true` with the
required environment variable name.

## Environment variables

| Variable | Purpose | Default |
| --- | --- | --- |
| `SYNAPSE_LIVE_SQL` | Opt-in gate for live Synapse metadata reads (`1`, `true`, `yes`, `on`). Disabled or unset returns `source_unavailable`. | unset (disabled) |
| `SYNAPSE_REVEAL_SQL` | Opt-in gate allowing `definition_sql` reveal when `include_sql=true` is also requested. | unset (disabled) |
| `SYNAPSE_SERVER` | Synapse Serverless SQL server name. | Built-in endpoint (not exposed) |
| `SYNAPSE_DATABASE` | Synapse database name. | `ondemand` |
| `SYNAPSE_ODBC_DRIVER` | ODBC driver name for the Entra ID token-bound connection. | auto-detected |

## Safety boundaries

- Read-only metadata only: no DDL/DML, no arbitrary SQL execution, and no
  table row data.
- Live reads require the explicit `SYNAPSE_LIVE_SQL` opt-in. An unavailable
  live source reports `source_unavailable` with `demo: false` and never falls
  back to the synthetic demo catalog.
- View SQL text is hidden by default. Revealing it requires both
  `include_sql=true` and `SYNAPSE_REVEAL_SQL`.
- Caller parameters are strictly validated (allowed schemas, identifier
  character set, bounded pagination, control-character rejection, boolean
  rejection for integer pagination).
- SQL error text, access tokens, connection strings, and internal hostnames
  are never returned in tool output.
- Authentication uses a short-lived Entra ID access token passed to ODBC via
  `ODBC_SQL_COPT_SS_ACCESS_TOKEN` with `Encrypt=yes;TrustServerCertificate=no;ApplicationIntent=ReadOnly`.
  Tokens are never persisted or logged.

## Run

Requirements: Python 3.11+ and the packages in `requirements.txt`
(`mcp==2.1.1`, `pyodbc==5.3.0`, `pytest==9.1.1`).

Serve the deterministic synthetic catalog:

```powershell
python -B -m synapse_reader --demo
```

Serve the live catalog (requires `SYNAPSE_LIVE_SQL=1` for catalog reads):

```powershell
$env:SYNAPSE_LIVE_SQL = "1"
python -B -m synapse_reader
```

## Tests

Run from the repository root:

```powershell
python -B -m pytest -q -p no:cacheprovider
```

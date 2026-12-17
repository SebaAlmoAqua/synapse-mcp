# Synapse Reader MCP (`synapse-mcp`)

Read-only Azure Synapse Serverless SQL access exposed over MCP stdio. The
server exposes eight bounded tools: four catalog metadata tools
(`synapse_catalog_status`, `synapse_tables`, `synapse_columns`,
`synapse_view_definition`) for the allowed schemas `BW`, `IND`, and `IND_GOLD`,
plus four SAP evidence tools (`synapse_material_master`, `synapse_order_status`,
`synapse_lot_trace`, `synapse_product_360`) with strict Serverless cost-guards.
There is no arbitrary SQL execution endpoint and no user-identity or PII data
access.

## Architecture

The package follows a small hexagonal layout: pure policy and response views
sit in the core, a `CatalogSource` port separates reads from the transport, and
two adapters implement the port (inline demo data and an Entra ID token-bound
read-only ODBC adapter). The MCP stdio server is a thin composition root that
validates caller input before touching any source.

```mermaid
flowchart LR
    C[MCP Client] -->|JSON-RPC over stdio| S[synapse_reader.server]
    S --> V[Pure catalog validation + views<br/>catalog.py]
    S --> T[Pure S1 validation + views<br/>master_trace.py]
    S --> P{{CatalogSource port<br/>contracts.py}}
    P --> D[DemoCatalog<br/>demo.py]
    P --> A[SynapseCatalog<br/>adapter.py]
    A -->|Entra ID token-bound ODBC<br/>ReadOnly intent| X[(Azure Synapse<br/>Serverless SQL)]
```

- `synapse_reader/contracts.py`: shared typed contracts, environment gate
  helpers, and the `CatalogSource` protocol.
- `synapse_reader/catalog.py`: pure identifier validation, SQL tokenization,
  SQL reference extraction, and catalog response formatters. No I/O.
- `synapse_reader/master_trace.py`: pure S1 material, order, lot trace, and
  product 360 validators, cost-guards, and response formatters. No I/O.
- `synapse_reader/demo.py`: deterministic synthetic catalog and S1 evidence
  fixtures for `--demo` and tests.
- `synapse_reader/adapter.py`: live read-only ODBC adapter for Synapse
  Serverless SQL using an Entra ID access token and read-only connection
  intent.
- `synapse_reader/server.py`: MCP stdio server exposing the eight tools.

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

### `synapse_material_master(material_ids, window_start=None, window_end=None, include_oh08=True)`

Accepts one material ID string or a list of 1 to 36 material IDs (ASCII digits,
optional leading zeros, canonicalized unpadded; all-zero IDs are rejected).
Compares `IND.consolidadoMaterialesXLS` master records against bounded OH08
movement summaries (default 30-day half-open window, maximum 366 days) and
emits deterministic per-material findings: `missing_in_master`,
`missing_in_oh08`, `missing_innova_mapping`, `sernapesca_mismatch`, and
`standard_mismatch`. Returns `materials`, `totals`, `status`, and `warning`.

### `synapse_order_status(order_number=None, material_id=None, plant=None, window_start=None, window_end=None, include_plan_compliance=True, max_rows=50)`

Summarizes bounded CO order statuses (`summary_by_status`, `total_budget`,
`total_actual`) and plan compliance (`total_plan_kg`, `total_real_kg`,
`compliance_pct`, `None` when plan kilos are non-positive). Serverless
cost-guard: the request must include `order_number`, `material_id`, or an
explicit `window_start`/`window_end` window of at most 90 days; completely
unbounded requests return `error: "unbounded_query"`. `max_rows` must be an
integer from 1 to 100 and truncation is reported via `truncated`.

### `synapse_lot_trace(lot, include_harvest_f5=True, max_rows=50)`

Traces one validated lot across PT summary, lot accounting, and harvest F5
evidence. Aggregates PT and accounting kilos/cases, deduplicates GGN/ASC/BAP
certifications, lists farm centers and cages, and reports `missing_pt_evidence`,
`missing_accounting_evidence`, `missing_harvest_f5_evidence`, and
`kilos_variance_pt_vs_accounting` when PT and accounting kilos differ by more
than 1.0. `max_rows` bounds every source read from 1 to 100.

### `synapse_product_360(material_id, window_start=None, window_end=None)`

Builds a bounded single-material dossier combining material master, OH08,
PT production (total kilos/cases, distinct lots, recent rows), and plan
compliance. Marks missing sources in `missing_sources`, sets `partial` when any
source is absent or PT/plan results are truncated. Check each section's `truncated`
flag before using totals. The default is 90 days including today; explicit
windows are limited to 90 days with an exclusive end date.

## Environment variables

| Variable | Purpose | Default |
| --- | --- | --- |
| `SYNAPSE_LIVE_SQL` | Opt-in gate for live Synapse reads (`1`, `true`, `yes`, `on`). Disabled or unset returns `source_unavailable`. | unset (disabled) |
| `SYNAPSE_REVEAL_SQL` | Opt-in gate allowing `definition_sql` reveal when `include_sql=true` is also requested. | unset (disabled) |
| `SYNAPSE_SERVER` | Synapse Serverless SQL server name. | Built-in endpoint (not exposed) |
| `SYNAPSE_DATABASE` | Synapse database name. | `ondemand` |
| `SYNAPSE_ODBC_DRIVER` | ODBC driver name for the Entra ID token-bound connection. | auto-detected |

## Safety boundaries

- Read-only only: no DDL/DML, no arbitrary SQL execution, and no write path.
- Live reads require the explicit `SYNAPSE_LIVE_SQL` opt-in. An unavailable
  live source reports `source_unavailable` with `demo: false` and never falls
  back to the synthetic demo catalog.
- View SQL text is hidden by default. Revealing it requires both
  `include_sql=true` and `SYNAPSE_REVEAL_SQL`.
- Caller parameters are strictly validated before any source access: allowed
  schemas, ASCII identifiers and dates, bounded pagination, control-character
  rejection, strict booleans, strict integers, and rejection of boolean values
  for integer parameters.
- Serverless cost-guards: mandatory bounded predicates for order status
  (`order_number`, `material_id`, or a window of at most 90 days), at most 36
  material IDs, half-open windows capped at 90/366 days depending on the tool,
  `max_rows` bounded to 1–100 with `TOP (max_rows + 1)` truncation, and
  SQL-side grouping for OH08 and plan compliance in the live adapter.
- User-identity columns (`id_usuario`, `Nombre_Usuario`, `Usuario`) are never
  selected or returned.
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

# Synapse Reader MCP (`synapse-mcp`)

Read-only Azure Synapse Serverless SQL access exposed over MCP stdio. The
server exposes thirteen bounded tools: four catalog metadata tools
(`synapse_catalog_status`, `synapse_tables`, `synapse_columns`,
`synapse_view_definition`) for the allowed schemas `BW`, `IND`, and `IND_GOLD`;
four SAP evidence tools (`synapse_material_master`, `synapse_order_status`,
`synapse_lot_trace`, `synapse_product_360`); four S2 inventory and label tools
(`synapse_mb51_movements`, `synapse_pt_stock`, `synapse_rim_stock`,
`synapse_labels_lookup`); and the local static SQL contract analyzer
(`synapse_contract_analyze`) with strict Serverless cost-guards. There is no
arbitrary SQL execution endpoint and no user-identity or PII data access.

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
    S --> I[Pure S2 inventory, labels<br/>and SQL guard<br/>inventory_labels.py]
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
- `synapse_reader/inventory_labels.py`: pure S2 MB51, PT stock, RIM stock,
  emitted-label validators, fail-closed mixed-UOM response formatters, and the
  static SQL contract analyzer. No I/O.
- `synapse_reader/demo.py`: deterministic synthetic catalog and S1/S2 evidence
  fixtures for `--demo` and tests.
- `synapse_reader/adapter.py`: live read-only ODBC adapter for Synapse
  Serverless SQL using an Entra ID access token and read-only connection
  intent.
- `synapse_reader/server.py`: MCP stdio server exposing the thirteen tools.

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

### `synapse_mb51_movements(window_start, window_end, view_scope="all", mode="summary", material_id=None, lot=None, plant=None, storage_location=None, movement_type=None, order_number=None, reservation_id=None, max_rows=50)`

Summarizes or details bounded MB51 movements across `all`, `consumptions`,
`receipts`, or `transfers` scopes. Serverless cost-guards: an explicit
half-open window is mandatory and capped at 90 days for `summary` or 31 days
for `detail`, plus at least one narrowing filter (`material_id`, `lot`,
`plant`, `storage_location`, `movement_type`, `order_number`, or
`reservation_id`); otherwise requests return `error: "invalid_window"` or
`"unbounded_query"`. `summary_by_movement_type` groups counts and finite sums
by `(movement_type, base_uom)` and never sums across mixed base units. The
`id_usuario` user-identity column is never selected or returned. Truncation is
reported via `truncated` and `results_truncated`.

### `synapse_pt_stock(material_id=None, lot=None, plant=None, storage_location=None, snapshot_date=None, max_rows=50)`

Reads bounded PT stock snapshot rows. Requires at least one filter
(`material_id`, `lot`, `plant`, or `storage_location`); accepts an optional
strict ISO `snapshot_date` (`YYYY-MM-DD`). Computes finite totals for
`total_stock`, `free_stock`, `inspection_stock`, `transit_stock`,
`blocked_stock`, `total_cases`, `blocked_cases`, `inspection_cases`, and
`transit_cases`, preserving `None` when no finite values exist. When multiple
non-empty `base_uom` values appear, `mixed_uom` is true, `totals_by_uom`
contains per-unit totals, cross-UOM quantity totals are set to `None`, and
finding `mixed_base_uom` is emitted. Findings also include
`blocked_stock_present`, `inspection_stock_present`, and `results_truncated`.

### `synapse_rim_stock(material_ids=None, plant=None, storage_location=None, calmonth=None, max_rows=50)`

Reads bounded RIM stock rows. Requires `material_ids` or `plant`; accepts an
optional `YYYYMM` `calmonth` (200001–210012) and up to 36 material IDs.
Groups rows per material, suppresses blank-UOM rows from unit totals, and fails
closed on mixed base units: when surviving rows for a material mix `base_uom`,
`unit_conflict` is true, `base_uom`, `free_stock`, and `transit_stock` are
`None`, and finding `mixed_base_uom` is emitted. Truncation is reported via
`truncated` and `results_truncated`.

### `synapse_labels_lookup(label_number=None, lot=None, sap_lot=None, material_id=None, work_order=None, plant=None, max_rows=50)`

Looks up bounded emitted-label evidence. Requires at least one of
`label_number`, `lot`, `sap_lot`, `material_id`, or `work_order`. Summarizes
`total_labels`, `total_net_weight_kg` (preserving `None` when no finite weights
exist), `summary_by_status`, `summary_by_shipping_status`,
`certifications_present` (`global_gap`, `asc`, `bap` counts),
`restrictions_present`, and `eligible_markets`. Emits findings
`restrictions_present`, `missing_net_weight`, and `results_truncated`.

### `synapse_contract_analyze(sql_text, expected_sha256=None)`

Pure local static analyzer for caller-supplied SQL text; it works even without
`SYNAPSE_LIVE_SQL=1` and never executes SQL or touches the catalog source. Uses
comment- and literal-aware tokenization to verify a single read-only
`SELECT`/`WITH` statement (rejecting DML/DDL keywords and multi-statement `;`
separators), compute SQL length and SHA-256 with optional `expected_sha256`
drift detection (`sha256_drift`), extract referenced objects, and report
Serverless hygiene findings: `forbidden_like_escape`, `forbidden_pii_column`
(`id_usuario`, `Nombre_Usuario`, `Usuario`), `missing_where_clause`,
`missing_row_cap_or_group_by`, and `select_star_warning`. Returns
`read_only_safe`, `serverless_safe`, and `findings`.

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
  (`order_number`, `material_id`, or a window of at most 90 days), MB51
  (explicit 90-day summary / 31-day detail window plus a narrowing filter),
  PT stock, RIM stock, and emitted labels; at most 36 material IDs; half-open
  windows capped at 90/366 days depending on the tool; `max_rows` bounded to
  1–100 with `TOP (max_rows + 1)` truncation; and SQL-side grouping for OH08
  and plan compliance in the live adapter.
- Fail-closed unit aggregation: PT and RIM responses suppress cross-UOM sums
  (emitting `mixed_base_uom` and `totals_by_uom` or `unit_conflict`), and MB51
  summary groups never sum across mixed base units.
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

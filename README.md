# Synapse Reader MCP (`synapse-mcp`)

Read-only Azure Synapse Serverless SQL access exposed over MCP stdio. The
server exposes twenty-five bounded tools: four catalog metadata tools
(`synapse_catalog_status`, `synapse_tables`, `synapse_columns`,
`synapse_view_definition`) for the allowed schemas `BW`, `IND`, and `IND_GOLD`;
four SAP evidence tools (`synapse_material_master`, `synapse_order_status`,
`synapse_lot_trace`, `synapse_product_360`); four S2 inventory and label tools
(`synapse_mb51_movements`, `synapse_pt_stock`, `synapse_rim_stock`,
`synapse_labels_lookup`); four S3 diagnostic tools
(`synapse_freshness_check`, `synapse_stock_anomalies`,
`synapse_label_anomalies`, `synapse_downtime_pm`); the local static SQL
contract analyzer (`synapse_contract_analyze`) with strict Serverless
cost-guards; two local S4 incident-memory tools (`synapse_memory_search`
and `synapse_memory_record`) backed by an append-only, human-confirmed SQLite
precedent store; two local S7 routing-playbook tools (`synapse_playbook_search`
and `synapse_playbook_record`) backed by a separate append-only,
human-confirmed local SQLite routing ledger; and four local S5 Knowledge Graph
tools (`synapse_graph_status`, `synapse_graph_search`,
`synapse_graph_neighbors`, `synapse_graph_impact`) over an
immutable-generation SQLite structural snapshot. There is no arbitrary SQL
execution endpoint and no user-identity or PII data access.

## What's new in 0.3.0

- **CLI discovery**: `python -B -m synapse_reader.cli --version` prints the
  package version without a subcommand; `--describe` prints the CLI and tool
  catalog as JSON with each tool's description, `properties`, and `required`
  fields; `call <tool> --help` prints that tool's parameters, types, defaults,
  and required list, resolving tool aliases (for example `tables` for
  `synapse_tables`).
- **Safe doctor-parity status fields**: `synapse_catalog_status` now includes
  `version`, boolean `ok`, boolean `gates` flags, and boolean `stores` state
  maps (`graph`, `memory`, `playbook`, with `configured`, `present`,
  `readable`, plus `writable` for the two writable stores). Only booleans and
  the version are exposed; never environment values, paths, or secrets.
- **Opt-in audit log**: `SYNAPSE_AUDIT_LOG` enables one compact redacted audit
  line per tool result on stderr (see Environment variables).
- **Knowledge Graph hygiene**: graph builds best-effort prune obsolete
  `synapse-graph-v1-<hash>.sqlite` generations in the same output directory,
  and manifest reads now require a string `graph_hash` that must match the
  snapshot's own `graph_hash`.

## Architecture

The package follows a small hexagonal layout: pure policy and response views
sit in the core, a `CatalogSource` port separates reads from the transport, and
two adapters implement the port (inline demo data and an Entra ID token-bound
read-only ODBC adapter). The MCP stdio server is a thin composition root that
validates caller input before touching any source. Incident memory is a
separate local SQLite precedent store behind a pure domain module; the local
routing playbook uses the same append-only local-only pattern. Neither store
reads or writes Synapse.

```mermaid
flowchart LR
    C[MCP Client] -->|JSON-RPC over stdio| S[synapse_reader.server]
    S --> V[Pure catalog validation + views<br/>catalog.py]
    S --> T[Pure S1 validation + views<br/>master_trace.py]
    S --> I[Pure S2 inventory, labels<br/>and SQL guard<br/>inventory_labels.py]
    S --> G[Pure S3 diagnostics<br/>and anomaly views<br/>diagnostics.py]
    S --> M[Pure S4 incident-memory validation<br/>and demo store<br/>incident_memory.py]
    S --> KG[Pure S5 Knowledge Graph queries<br/>and bounded traversal<br/>kg_query.py / kg_traversal.py]
    S --> P{{CatalogSource port<br/>contracts.py}}
    P --> D[DemoCatalog<br/>demo.py]
    P --> A[SynapseCatalog<br/>adapter.py]
    A -->|Entra ID token-bound ODBC<br/>ReadOnly intent| X[(Azure Synapse<br/>Serverless SQL)]
    M --> Q[(Append-only local SQLite<br/>incident memory<br/>incident_memory_sqlite.py)]
    KG --> G[(Immutable SQLite<br/>Knowledge Graph snapshot<br/>kg_sqlite.py)]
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
- `synapse_reader/diagnostics.py`: pure S3 freshness, PT stock anomaly,
  emitted-label anomaly, and Shoplogix/SAP PM diagnostic validators, request
  cost-guards, anomaly classifiers, and response formatters. No I/O.
- `synapse_reader/incident_memory.py`: pure S4 incident-memory structured-code
  validators, environment helpers, revision serializer, and deterministic
  synthetic demo store. No SQLite or filesystem write I/O.
- `synapse_reader/incident_memory_sqlite.py`: local Windows-safe, append-only
  SQLite incident-memory store with read-only search, atomic revision
  allocation, and integrity guards. Never connects to Synapse.
- `synapse_reader/playbook.py`: pure S7 routing-playbook structured-code
  validators, environment helpers, deterministic synthetic demo routes, and
  read-only graph-hash staleness comparison. No SQLite or filesystem write I/O.
- `synapse_reader/playbook_sqlite.py`: local Windows-safe, append-only SQLite
  routing-playbook ledger with read-only latest-confirmed search, atomic
  revision allocation, and integrity guards. Never connects to Synapse.
- `synapse_reader/kg_model.py`: pure Knowledge Graph node/edge/object-field
  domain types, canonical node IDs, field-name sanitization and CamelCase/
  diacritic search tokens, deterministic graph hashing, path-confined graph
  helpers, and field caps. No I/O.
- `synapse_reader/kg_sqlite.py`: Windows-safe immutable-generation SQLite
  Knowledge Graph writer and strictly read-only, path-confined reader (schema
  1.1 with `kg_object_fields` and diacritic-insensitive FTS5; reads legacy
  1.0 snapshots without field tables). Never modifies, migrates, or creates
  files on read.
- `synapse_reader/kg_build.py`: pure multi-signal graph builder (schemas,
  catalog objects, view SQL/naming lineage, canonical join keys, confirmed S4
  incident hints), bounded object-field indexing from catalog columns and view
  SQL projection names, and gated `kg_build` CLI.
- `synapse_reader/kg_sql_loader.py`: catalog-only metadata loader for graph
  builds; read-only and never queries business data.
- `synapse_reader/kg_query.py`: pure read-only Knowledge Graph status, search,
  and neighbor queries with a cached in-memory demo graph, safe FTS5 query
  construction, and bounded field-name matching (`matched_fields`).
- `synapse_reader/kg_traversal.py`: bounded, cycle-safe, hub-gated reverse
  blast radius, forward lineage, and shortest-path traversal with confirmed
  incident-hint attachment.
- `synapse_reader/demo.py`: deterministic synthetic catalog and S1/S2/S3
  evidence fixtures for `--demo` and tests.
- `synapse_reader/adapter.py`: live read-only ODBC adapter for Synapse
  Serverless SQL using an Entra ID access token and read-only connection
  intent.
- `synapse_reader/server.py`: MCP stdio server exposing the twenty-five tools.

## Tools

All tools validate caller-supplied parameters before accessing any catalog
source and return typed error payloads for invalid input.

### MCP tool annotations and error payloads

Every tool declares MCP `ToolAnnotations` in one of three groups: sixteen
database read-only tools (`readOnlyHint: true`, `openWorldHint: true`), seven
local read-only tools (contract analyzer, memory/playbook search, and the four
Knowledge Graph tools; `readOnlyHint: true`, `openWorldHint: false`), and two
local append-only tools (`synapse_memory_record`, `synapse_playbook_record`;
`readOnlyHint: false`). All tools set `destructiveHint: false`. Error
responses preserve the full typed payload: when a result dict carries an
`error` key or an error status (`source_timeout`, `source_unavailable`,
`source_error`, ...), the MCP layer returns it as `isError=true` with the
complete JSON payload as text content, so callers receive the same structured
fields as successful responses rather than a bare error string.

### `synapse_catalog_status()`

Reports catalog source status and mode (`demo`, `live`, or `unavailable`),
schema object counts grouped by schema and table type, a logical `server_name` alias
(`demo-synapse` or `synapse-ondemand`), the database name, and the current `SYNAPSE_LIVE_SQL` / `SYNAPSE_REVEAL_SQL`
switch states. It also mirrors safe doctor-parity fields: `version`, boolean
`ok`, boolean `gates` flags for the opt-in and configuration variables, and
boolean `stores` state maps (`graph`, `memory`, `playbook`) reporting only
`configured`, `present`, `readable`, and (for `memory` and `playbook`)
`writable`, never paths or values. Outside `--demo`, an unavailable source
returns `status: "source_unavailable"` with `demo: false` and never falls back
to the demo catalog.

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

### `synapse_lot_trace(lot, window_start, window_end, include_harvest_f5=True, max_rows=50)`

Traces one validated lot across PT summary, lot accounting, and harvest F5
evidence. Both `window_start` and `window_end` are mandatory strict ISO dates
forming a half-open window (`window_start` inclusive, `window_end` exclusive)
of at most 180 days; an omitted, partial, or over-cap window returns
`error: "invalid_window"`. Aggregates PT and accounting kilos/cases,
deduplicates GGN/ASC/BAP certifications, lists farm centers and cages, and
reports `missing_pt_evidence`, `missing_accounting_evidence`,
`missing_harvest_f5_evidence`, and `kilos_variance_pt_vs_accounting` when PT
and accounting kilos differ by more than 1.0. When `include_harvest_f5=true`,
the harvest F5 read runs one bounded two-branch `UNION ALL` query: branch one
matches `[LoteTrazable] = lot`, branch two matches `[LoteTrazableF5] = lot`
with `[LoteTrazable]` null or different, both bounded by the same half-open
`[FechaCosecha]` window and `TOP (max_rows + 1)` cap. `max_rows` bounds every
source read from 1 to 100.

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
optional `YYYYMM` `calmonth` (200001â€“210012) and up to 36 material IDs.
Groups rows per material, suppresses blank-UOM rows from unit totals, and fails
closed on mixed base units: when surviving rows for a material mix `base_uom`,
`unit_conflict` is true, `base_uom`, `free_stock`, and `transit_stock` are
`None`, and finding `mixed_base_uom` is emitted. Truncation is reported via
`truncated` and `results_truncated`.

### `synapse_labels_lookup(label_number=None, lot=None, sap_lot=None, material_id=None, work_order=None, plant=None, window_start, window_end, max_rows=50)`

Looks up bounded emitted-label evidence. Requires at least one of
`label_number`, `lot`, `sap_lot`, `material_id`, or `work_order`. Both
`window_start` and `window_end` are mandatory strict ISO dates forming a
half-open manufacture-date window (at most 180 days) applied to
`[Fe.fabricación]`; an omitted, partial, or over-cap window returns
`error: "invalid_window"`. Summarizes
`total_labels`, `total_net_weight_kg` (preserving `None` when no finite weights
exist), `summary_by_status`, `summary_by_shipping_status`,
`certifications_present` (`global_gap`, `asc`, `bap` counts),
`restrictions_present`, and `eligible_markets`. Emits findings
`restrictions_present`, `missing_net_weight`, and `results_truncated`.

### `synapse_freshness_check(datasets=None, reference_date=None)`

Reports bounded dataset marker freshness for known datasets (`vmb51`,
`pt_stock`, `rim_stock`, `oh08`, `pt_consolidado`, `plan_compliance`,
`shoplogix_paros`). Accepts one dataset name or a list of names, deduplicated
in order, and an optional strict ISO `reference_date` (`YYYY-MM-DD`, default
today). Markers accept plain dates and full ISO datetime stamps: a marker
matching an ISO datetime pattern is classified by its first ten characters
(date part); plain-date and datetime markers classify as
`fresh` (<= 2 days), `stale_warning` (3â€“7
days), or `stale_critical` (> 7 days); `YYYYMM` calendar-month markers classify
as `fresh` (<= 1 month), `stale_warning` (2 months), or `stale_critical`
(>= 3 months). Future markers return `future_marker` with clamped age, and
missing markers or absent rows return `empty_or_unavailable` with
`age_days: null`. Each dataset is queried with per-dataset fault isolation: a
timeout or store failure on one dataset never aborts the others; the failing
dataset returns `state: "unavailable"` with `failure_code`
(`source_timeout` for timeouts, `source_error` otherwise) and `age_days: null`
while healthy datasets still report evidence. Returns `datasets`,
`summary_by_state`, status (`ok` when any
dataset has present evidence, otherwise `no_matching_evidence`), and `warning`.

Outside demo mode, `shoplogix_paros` requires `SYNAPSE_OPERATIONAL_LOGS=1`
in addition to live SQL access. Without that opt-in, explicit requests including
it return `source_unavailable` before querying any dataset. Default requests
query only the other six datasets and return
`skipped_opt_in_datasets: ["shoplogix_paros"]`.

### `synapse_stock_anomalies(plant=None, material_id=None, snapshot_date=None, expiring_within_days=30, max_rows=50)`

Classifies bounded PT stock rows into deterministic anomaly codes:
`negative_stock`, `blocked_stock`, `inspection_stock`, `expired`, and
`expiring_soon` (`expiration_date` compared against `snapshot_date` when both
parse as ISO dates; an anomalous row with blank `base_uom` adds
`missing_base_uom`). Serverless cost-guard: requires `plant` or `material_id`.
`expiring_within_days` must be an integer from 0 to 365. The default snapshot is the
global latest date. Stock expiring on the snapshot date is `expiring_soon`
even at a zero-day horizon; only earlier dates are `expired`. Only anomalous rows are
included; `anomalous_totals_by_uom` sums only rows with non-empty `base_uom`
and never sums across mixed units, while `missing_uom_rows` counts anomalous
blank-UOM rows. Reports `summary_by_anomaly_code`, `truncated`, findings
(`missing_base_uom`, `results_truncated`), and `warning`.

### `synapse_label_anomalies(plant=None, material_id=None, lot=None, work_order=None, window_start, window_end, max_rows=50)`

Classifies bounded emitted-label rows into deterministic anomaly codes:
`label_restricted`, `label_missing_or_invalid_weight` (missing, non-finite, or
non-positive `net_weight_kg`), `label_status_anomaly` (non-blank status outside
the affirmative set), and `label_shipping_pending` (pending, error, rejected,
blocked, hold, or failure shipping status). Serverless cost-guard: requires at
least one of `plant`, `material_id`, `lot`, or `work_order`. Both
`window_start` and `window_end` are mandatory strict ISO dates forming a
half-open manufacture-date window (at most 180 days) applied to
`[Fe.fabricación]`; an omitted, partial, or over-cap window returns
`error: "invalid_window"`. Only anomalous rows are included; returns
`summary_by_anomaly_code`, `summary_by_material`, `truncated`, and `warning`.

### `synapse_downtime_pm(window_start, window_end, source="all", plant=None, area=None, machine=None, equipment=None, max_rows=50)`

Summarizes bounded Shoplogix downtime (`total_duration`, `total_occurrences`,
`top_machines`, `top_reasons`, preserving `None` when no finite durations
exist) and SAP PM orders/notifications (`total_orders`, `summary_by_type`,
`summary_by_phase`, `total_notifications`, `breakdown_count`,
`summary_by_equipment`). `source` is one of `all`, `shoplogix`, `pm_orders`,
or `pm_notifications`. Serverless cost-guard: requires an explicit half-open
`window_start`/`window_end` of at most 31 days. Outside `--demo`, requires both
live SQL (`SYNAPSE_LIVE_SQL=1`) and operational-log opt-in
(`SYNAPSE_OPERATIONAL_LOGS=1`); otherwise returns `source_unavailable` with
`demo: false` and never falls back to demo data. User-identity and address
fields (`Ernam`, `Aenam`, `Addr*`, `McName1`, `McStreet`, `NameList`,
`User4`) are never selected or returned.

### `synapse_memory_search(case_id=None, component=None, operation=None, error_code=None, include_history=False, max_rows=50)`

Searches bounded prior incident-memory precedent. Structured filters are
optional strict codes: `case_id` (`1â€“64` ASCII identifier characters, no `..`
or `--`), and lowercase snake_case `component`, `operation`, and `error_code`
(1â€“40 characters). `include_history=true` requires `case_id` and returns up to
the newest 200 revisions for that case in ascending order, reporting
`truncated` when older revisions are omitted. `max_rows` is a strict
integer from 1 to 200 with exact `truncated` reporting. `items` lists only
cases whose latest revision is `confirmed` by a human; a pending or rejected
latest revision is never returned as a solution. Returns `status` (`ok` or
`no_matching_evidence`), `items`, `history`, `truncated`, `demo`, and the
historical-precedent `warning`. In `--demo` it serves deterministic synthetic
cases. Outside `--demo`, it requires an absolute `SYNAPSE_MEMORY_DB` path
(rejecting empty values, `:memory:`, `file:` URIs, control characters,
relative paths, `..` traversal, UNC or device namespace paths, drive-relative
paths, alternate data streams, and `?`/`#` characters) and returns
`source_unavailable` with `demo: false` when unavailable, never falling back to
demo data.

### `synapse_memory_record(case_id, status, component, operation, error_code, evidence_ref, cause_code=None, resolution_code=None, decided_by=None)`

Appends one structured revision to the local incident-memory store. `status`
is `pending`, `confirmed`, or `rejected`. `pending` revisions must omit
`cause_code`, `resolution_code`, and `decided_by`; `confirmed` and `rejected`
revisions require valid structured `cause_code` and `resolution_code` plus
`decided_by: "human"` (agent, AI, or automatic decisions are rejected).
`evidence_ref` is a strict opaque reference (`1â€“128` ASCII characters, no
spaces, `..`, `--`, or URLs). Raw logs, free text, SQL, tokens, and PII are
rejected by the strict validators. In `--demo` writes are refused with
`status: "source_unavailable"`, `error: "demo_read_only"`, and `demo: true`.
Outside `--demo`, writes require both an absolute `SYNAPSE_MEMORY_DB` and
`SYNAPSE_MEMORY_WRITE=1`; otherwise the tool returns `source_unavailable` with
`demo: false`. On success it returns `status: "ok"`, `demo: false`, the stored
`record`, and the historical-precedent `warning`.

### `synapse_playbook_search(term=None, context=None, route_kind=None, max_rows=50)`

Searches the local routing playbook for routing hints. Structured filters are
optional strict lowercase snake_case ASCII codes (`term`, `context`), an
allowed closed `route_kind` (`view_column`, `table_column`, `catalog_object`,
`domain_key`, `table_lookup`), and `max_rows` from 1 to 200 with exact
`truncated` reporting. `term` matches exact codes, tokens inside snake_case,
prefixes, or compact alphanumeric matches against `target_field`. Only the
latest revision per `route_key` is considered, and only when it is human
`confirmed`; a pending or rejected latest revision hides older confirmations.
Each item reports `route_key`, `revision`, `status`, structured codes, opaque
references, optional `target_field`, `verified_sql_sha256`, `verified_graph_hash`,
`evidence_ref`, `decided_by`, `recorded_at`, `snapshot_status`, `stale`, and
`demo`. Staleness compares `verified_graph_hash` with the active local
Knowledge Graph hash read-only: equal is `current`, different is `stale`
(`stale: true`), and missing, absent, mismatched, or unreadable graph state is
`unverified`. Routes are local operational routing hints only, never prove live
Synapse state, and never authorize SQL execution. In `--demo` it serves
deterministic synthetic confirmed routes with `demo: true`. Outside `--demo`,
it requires a safe absolute `SYNAPSE_PLAYBOOK_DB` path and returns
`source_unavailable` with `demo: false` when unconfigured or invalid, never
falling back to demo data.

### `synapse_playbook_record(route_key, term_code, context_code, route_kind, target_ref, evidence_ref, status="pending", target_field=None, verified_sql_sha256=None, verified_graph_hash=None, decided_by=None)`

Appends one structured revision to the local routing-playbook ledger.
`route_key`, `term_code`, and `context_code` are strict lowercase snake_case
ASCII codes without normalization; `route_kind` is the closed enum above;
`target_ref` and `evidence_ref` are strict opaque ASCII references (`1–128`
characters, no spaces, URLs, `..`, or `--`); `target_field` is an optional
single safe ASCII identifier (`1–80` characters; letters, digits, underscore,
space, hyphen only, rejecting quotes, operators, punctuation, `--`, and `..`);
`verified_sql_sha256` and `verified_graph_hash` are optional 64-character hex
digests normalized to lowercase. `status` is `pending`, `confirmed`, or
`rejected`. Pending revisions default to `decided_by: "agent"` (and reject any
other value); confirmed and rejected revisions strictly require
`decided_by: "human"`. Raw SQL, logs, free text, URLs, tokens, and PII are
rejected by the strict validators. In `--demo` writes are refused with
`status: "source_unavailable"`, `error: "demo_read_only"`, and `demo: true`.
Outside `--demo`, writes require both a safe absolute `SYNAPSE_PLAYBOOK_DB` and
the literal `SYNAPSE_PLAYBOOK_WRITE=1`; otherwise the tool returns
`source_unavailable` with `demo: false`. On success it returns `status: "ok"`,
`demo: false`, the stored `record` with its allocated `revision`, and the
local-hint warning.

### `synapse_contract_analyze(sql_text, expected_sha256=None)`

Pure local static analyzer for caller-supplied SQL text; it works even without
`SYNAPSE_LIVE_SQL=1` and never executes SQL or touches the catalog source. Uses
comment- and literal-aware tokenization to verify a single read-only
`SELECT`/`WITH` statement (rejecting DML/DDL keywords and multi-statement `;`
separators), compute SQL length and SHA-256 with optional `expected_sha256`
drift detection (`sha256_drift`), extract referenced objects, and report
Serverless hygiene findings: `forbidden_like_escape`, `forbidden_pii_column`
(`id_usuario`, `Nombre_Usuario`, `Usuario`), `missing_where_clause`,
`missing_row_cap_or_group_by`, and `select_star_warning`. Tokenization fails
closed: an unterminated block comment, quoted literal, or quoted identifier
adds `unterminated_sql_token` and forces `read_only_safe` and
`serverless_safe` to `false`. Bracketed or quoted keywords such as `[Delete]`
remain identifiers and are not treated as write keywords.

`forbidden_write_or_exec_statement` blocks, among others, `INSERT`, `UPDATE`,
`DELETE`, `MERGE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE`, `EXEC`/`EXECUTE`,
`GRANT`, `REVOKE`, `OPENROWSET`, `OPENQUERY`, `OPENDATASOURCE`, `DENY`,
`DBCC`, `BACKUP`, `RESTORE`, and `WAITFOR`. Malformed or disallowed table
references produce `non_allowed_schema_reference`: an empty schema part such
as `db..table`, more than three dotted parts, and any two-part name whose
schema is not `BW`, `IND`, or `IND_GOLD` (including comma-separated `FROM`
lists, which are checked per reference inside the `FROM` clause).
`serverless_safe` is strict: it is `true` only when `read_only_safe` holds and
none of `non_allowed_schema_reference`, `forbidden_like_escape`,
`forbidden_pii_column`, `missing_where_clause`,
`missing_row_cap_or_group_by`, or `select_star_warning` is present.
`output_columns`
lists ordered unique safe output column names resolved from the top-level
`SELECT` projection (outer query after `WITH` CTEs, or first branch of a
`UNION`), covering plain/qualified columns and explicit, implicit, or
assignment aliases; wildcards (`*`, `alias.*`), unresolvable expressions,
non-`SELECT` input, and malformed SQL are omitted so names are never invented.
Returns `read_only_safe`, `serverless_safe`, `output_columns`, and `findings`.

### `synapse_graph_status()`

Reports the local Knowledge Graph snapshot status: `mode` (`demo` or `live`),
`schema_version` (`1.1` for new builds; legacy `1.0` snapshots remain
readable), `graph_hash`, `built_at`, `source_mode`, `node_count`,
`edge_count`, `field_count` (`0` for legacy `1.0` snapshots and snapshots
without indexed fields), and `counts_by_node_kind` / `counts_by_edge_kind`.
Field values and SQL text are never returned. In `--demo` it
uses the in-memory deterministic graph and never touches the filesystem. In
live mode, an unset `SYNAPSE_GRAPH_DB` returns `status: "not_configured"` with
`configured: false`, `built: false`; a configured path that does not exist
returns `status: "not_built"` with `configured: true`, `built: false` and never
creates files; a valid snapshot returns `status: "ok"` with `configured: true`,
`built: true`. Filesystem paths and OS error internals are never echoed in
tool output. Every graph response includes the structural graph provenance
warning in `warning` and `warnings`.

### `synapse_graph_search(query, kind=None, schema_name=None, max_rows=25)`

Searches graph nodes with exact `node_id` then exact `name` matches ranked
first, followed by FTS5/substring matches and deterministic `node_id ASC`
tie-breaking. `query` is a stripped non-empty text string without control
characters (1â€“120 characters); `kind` is a node kind (`schema`, `table`,
`view`, `domain_key`, `incident_hint`); `schema_name` is an allowed schema
(`BW`, `IND`, `IND_GOLD`, case-insensitive canonicalization); `max_rows` is a
strict integer from 1 to 200 with `max_rows + 1` lookahead `truncated`
reporting. User input is tokenized and quoted before any FTS5 `MATCH` call so
operators (`OR`, `NOT`, `NEAR`, `*`, quotes, parentheses, colons) cannot cause
SQLite syntax errors or injection; punctuation-heavy or hyphenated queries such
as `OH08-1` fall back cleanly to parameterized case-insensitive substring
matching. matching with bounded tokenized field-name matching. Matches from
`kg_object_fields_fts` (CamelCase-split and diacritic-insensitive tokens;
`unicode61 remove_diacritics 2`) are OR-ed with node name/summary matching.
Returns `status` (`ok`, `no_matching_evidence`, `not_configured`, or
`not_built`), `items` with `node_id`, `kind`, `name`, `schema_name`, `summary`,
`attributes`, and `matched_fields` (deduplicated `{name, source}` entries,
where `source` is `catalog_column` or `sql_select`, capped at 10 per node;
empty when only node metadata matched, and always empty for legacy `1.0`
snapshots), plus `truncated`.

### `synapse_graph_neighbors(node_id, direction="both", edge_kind=None, max_rows=50)`

Returns bounded one-hop incoming and outgoing edges with neighbor node
metadata. `direction` is `in`, `out`, or `both`; optional `edge_kind` filters
to `belongs_to_schema`, `view_over_object`, `has_join_key`, or
`has_incident_hint`; `max_rows` is a strict integer from 1 to 200. Entries are
deterministically sorted by `(direction, edge_kind, neighbor_node_id)` with
`max_rows + 1` lookahead `truncated` reporting. A missing node returns
`status: "not_found"` with `node: null` and an empty `neighbors` list.

### `synapse_graph_impact(node_id, mode="reverse", target_node_id=None, max_depth=3, max_nodes=50, include_hubs=False)`

Runs bounded, cycle-safe Knowledge Graph traversal. Edge orientation follows
the builder: `view_over_object` is `view -> base_object`, `has_join_key` is
`object -> domain_key`, `belongs_to_schema` is `object -> schema`, and
`has_incident_hint` is `object/domain_key -> incident_hint`. Modes:
`reverse` (blast radius, follows incoming edges from dependent sources),
`forward` (upstream lineage, follows outgoing edges), `both`, and
`shortest_path` (BFS with each step's direction recorded as `out` or `in`;
requires `target_node_id`, which is rejected for every other mode; returns
`status: "no_path"` when disconnected or blocked by hub gating).
`max_depth` is a strict integer 1â€“6, `max_nodes` is a strict integer 1â€“200
(the hard node cap also bounds edges; no dangling edges or nodes beyond the cap
are returned, and hitting the cap sets `truncated: true`), and `include_hubs`
is a strict boolean. Hub gating: with `include_hubs=false`, `schema` and
`domain_key` nodes whose total degree is at least 10 are not expanded through
(unless they are the start or target node); encountered gated hubs are listed
in `skipped_hubs` as `{node_id, kind, name, degree}` and can be traversed by
re-running with `include_hubs=true`. Any discovered node with linked
`has_incident_hint` edges surfaces those confirmed S4 precedents in
`incident_hints`.

### Knowledge Graph build CLI

Build an immutable local snapshot outside the repository (for example an
operator-local directory):

```powershell
# Deterministic synthetic demo snapshot (no Azure/Synapse access)
python -B -m synapse_reader.kg_build --demo --out-dir C:\data\synapse-graph

# Live catalog snapshot: requires BOTH gates and read-only live SQL access
$env:SYNAPSE_GRAPH_BUILD = "1"
$env:SYNAPSE_LIVE_SQL = "1"
python -B -m synapse_reader.kg_build --out-dir C:\data\synapse-graph
```

Each build writes one immutable `synapse-graph-v1-<hash>.sqlite` generation
and atomically replaces `current.json`, a small pointer manifest containing
`schema_version`, `db_file`, `graph_hash`, `built_at`, `source_mode`,
`node_count`, and `edge_count`. Reading a manifest requires a string
`graph_hash` that matches the snapshot's own `graph_hash`. After publishing,
obsolete `synapse-graph-v1-<hash>.sqlite` generations in the output directory
are best-effort pruned while the published generation and any generation
explicitly referenced by `SYNAPSE_GRAPH_DB` are kept; overlapping publishes are
serialized by a directory lock. Before publishing, each temporary snapshot
must pass `PRAGMA quick_check`; a failing check aborts the build instead of
publishing a corrupt store, and the final `current.json` swap retries
`os.replace` on transient Windows file-lock errors. Graph search fails closed
on FTS5 errors: a failing full-text query surfaces a redacted
`source_error` store envelope rather than silently degrading results. New
snapshots use schema version `1.1` and
include `kg_object_fields` plus `kg_object_fields_fts`; existing `1.0`
snapshots (no field tables) remain readable with `field_count: 0` and empty
`matched_fields`. Indexed fields are sanitized display names from catalog
columns (`catalog_column`) and view SQL projection names (`sql_select`,
wildcards/unresolvable/unsafe names omitted), excluding sensitive/user-identity
columns; fields are deduplicated per `(node_id, field_name)` with
`catalog_column` preferred, capped at 64 per node and 5000 per snapshot, and
participate in the deterministic `graph_hash` (so field changes produce a new
generation and playbook staleness sees the new hash). Point `SYNAPSE_GRAPH_DB` at either the
`current.json` manifest or a `.sqlite` generation file. Reads open the store
with SQLite `mode=ro&immutable=1`, never create files, reject unsafe/relative/
UNC/symlink/junction paths, and never return raw OS paths.

## Environment variables

| Variable | Purpose | Default |
| --- | --- | --- |
| `SYNAPSE_LIVE_SQL` | Opt-in gate for live Synapse reads (`1`, `true`, `yes`, `on`). Disabled or unset returns `source_unavailable`. | unset (disabled) |
| `SYNAPSE_REVEAL_SQL` | Opt-in gate allowing `definition_sql` reveal when `include_sql=true` is also requested. | unset (disabled) |
| `SYNAPSE_OPERATIONAL_LOGS` | Additional opt-in gate for Shoplogix and SAP PM operational-log reads (`synapse_downtime_pm`). Requires `SYNAPSE_LIVE_SQL=1` as well. | unset (disabled) |
| `SYNAPSE_MEMORY_DB` | Absolute filesystem path to the local append-only SQLite incident-memory store. Relative paths, `:memory:`, `file:` URIs, control characters, `..` traversal, UNC or device namespace paths, drive-relative paths, alternate data streams, and `?`/`#` characters are rejected. | unset (disabled) |
| `SYNAPSE_MEMORY_WRITE` | Opt-in gate for incident-memory writes (`synapse_memory_record`; requires the literal `1`). Search stays read-only and never needs it. | unset (disabled) |
| `SYNAPSE_PLAYBOOK_DB` | Absolute filesystem path to the local append-only SQLite routing-playbook store. Relative paths, `:memory:`, `file:` URIs, control characters, `..` traversal, UNC or device namespace paths, drive-relative paths, alternate data streams, and `?`/`#` characters are rejected. | unset (disabled) |
| `SYNAPSE_PLAYBOOK_WRITE` | Opt-in gate for routing-playbook writes (`synapse_playbook_record`; requires the literal `1`). Search stays read-only and never needs it. | unset (disabled) |
| `SYNAPSE_GRAPH_DB` | Absolute filesystem path to the local S5 Knowledge Graph snapshot: either an immutable generation `.sqlite` file or a `current.json` pointer manifest. Relative paths, `:memory:`, `file:` URIs, control characters, `..` traversal, UNC or device namespace paths, drive-relative paths, alternate data streams, and `?`/`#` characters are rejected. Reads are strictly read-only and never create files. | unset (disabled) |
| `SYNAPSE_GRAPH_BUILD` | Opt-in gate for live Knowledge Graph builds via `python -B -m synapse_reader.kg_build` (requires the literal `1` in addition to `SYNAPSE_LIVE_SQL=1`). Demo builds do not need either live gate. | unset (disabled) |
| `SYNAPSE_SERVER` | Synapse Serverless SQL server name. | Built-in endpoint (not exposed) |
| `SYNAPSE_DATABASE` | Synapse database name. | `ondemand` |
| `SYNAPSE_ODBC_DRIVER` | ODBC driver name for the Entra ID token-bound connection. | auto-detected |
| `SYNAPSE_AUDIT_LOG` | Opt-in gate for one compact redacted audit line per tool result on stderr (`1`, `true`, `yes`, `on`). Logs only the safe tool name and `ok`/`is_error` booleans; never arguments, SQL, paths, environment values, secrets, or exception text. Any stderr write failure is ignored so tool results never change. | unset (disabled) |

## Safety boundaries

- Read-only only: no DDL/DML, no arbitrary SQL execution, and no write path.
- Live reads require the explicit `SYNAPSE_LIVE_SQL` opt-in. Shoplogix and SAP
  PM operational-log reads additionally require `SYNAPSE_OPERATIONAL_LOGS=1`.
  An unavailable live source reports `source_unavailable` with `demo: false`
  and never falls back to the synthetic demo catalog.
- View SQL text is hidden by default. Revealing it requires both
  `include_sql=true` and `SYNAPSE_REVEAL_SQL`.
- Caller parameters are strictly validated before any source access: allowed
  schemas, ASCII identifiers and dates, bounded pagination, control-character
  rejection, strict booleans, strict integers, and rejection of boolean values
  for integer parameters.
- Serverless cost-guards: mandatory bounded predicates for order status
  (`order_number`, `material_id`, or a window of at most 90 days), lot trace
  and PT lot summaries (mandatory window of at most 180 days), MB51
  (explicit 90-day summary / 31-day detail window plus a narrowing filter),
  PT stock, RIM stock, emitted labels (mandatory half-open manufacture-date
  window of at most 180 days on `[Fe.fabricación]`), PT stock anomalies
  (`plant` or `material_id`), emitted-label anomalies (`plant`,
  `material_id`, `lot`, or `work_order` plus the same mandatory 180-day
  manufacture-date window), and downtime/PM diagnostics (explicit window of
  at most 31
  days); at most 36 material IDs; half-open windows capped at 90/180/366/31
  days
  depending on the tool; `max_rows` bounded to 1â€“100 with `TOP (max_rows + 1)`
  truncation; and SQL-side grouping for OH08 and plan compliance in the live
  adapter.
- Fail-closed unit aggregation: PT and RIM responses suppress cross-UOM sums
  (emitting `mixed_base_uom` and `totals_by_uom` or `unit_conflict`), PT stock
  anomaly totals include only anomalous rows with a non-empty `base_uom`
  (`missing_uom_rows` counts excluded rows), and MB51 summary groups never sum
  across mixed base units.
- User-identity columns (`id_usuario`, `Nombre_Usuario`, `Usuario`) and SAP PM
  user/address fields (`Ernam`, `Aenam`, `Addr*`, `McName1`, `McStreet`,
  `NameList`, `User4`) are never selected or returned; diagnostic responses
  also strip those fields defensively.
- SQL error text, access tokens, connection strings, and internal hostnames
  are never returned in tool output.
- Incident memory is local and append-only: no Synapse writes, no arbitrary SQL
  execution, and no raw logs, free text, tokens, URLs, or PII in structured
  codes and evidence references. Only latest human-confirmed revisions are
  returned as solutions; prior memory is historical precedent only and never
  proves the root cause of a current anomaly. `--demo` refuses memory writes,
  and non-demo writes require both `SYNAPSE_MEMORY_DB` and
  `SYNAPSE_MEMORY_WRITE=1`. Missing or invalid store configuration returns
  `source_unavailable` with `demo: false` and never falls back to demo data.
  Store I/O or integrity failures return a redacted `source_error` without
  leaking filesystem paths.
- The local routing playbook is local-only and append-only: no Synapse writes,
  no arbitrary SQL execution, and no raw SQL, logs, free text, URLs, tokens, or
  PII in structured codes, bounded field identifiers, hashes, and opaque
  references. Only the latest human-confirmed revision per route is returned;
  a pending or rejected latest revision hides older confirmations. Routes are
  local operational routing hints only, never prove live Synapse state, and
  never authorize automatic SQL execution. `--demo` refuses playbook writes,
  and non-demo writes require both `SYNAPSE_PLAYBOOK_DB` and the literal
  `SYNAPSE_PLAYBOOK_WRITE=1`. Missing or invalid store configuration returns
  `source_unavailable` with `demo: false`; store I/O or integrity failures
  return a redacted `source_error`. Searches open the store read-only and never
  create or initialize files; staleness reads the active graph hash read-only
  and reports `unverified` when the graph is missing or unreadable.
- Knowledge Graph reads are local and read-only: `SYNAPSE_GRAPH_DB` accepts
  only a validated absolute `.sqlite` generation or `current.json` pointer
  manifest, reads never create files, and responses never expose filesystem
  paths. Graph traversal is bounded (`max_depth` 1â€“6, strict `max_nodes` cap,
  cycle-safe visited set), hub-gated by default for high-degree `schema` and
  `domain_key` nodes, and reports `skipped_hubs` and `truncated` honestly.
  Graph provenance warnings make clear that structural edges reflect catalog
  metadata, naming conventions, and confirmed precedents rather than live row
  verification.
- Authentication uses a short-lived Entra ID access token passed to ODBC via
  `ODBC_SQL_COPT_SS_ACCESS_TOKEN` with `Encrypt=yes;TrustServerCertificate=no;ApplicationIntent=ReadOnly`.
  Tokens are never persisted or logged.
- The Knowledge Graph is a local read-only derived structural snapshot:
  `--demo` uses a cached in-memory graph and never writes files; live tools
  open `SYNAPSE_GRAPH_DB` read-only and never create store files. Graph search
  never passes raw caller text to FTS5 `MATCH`; it quotes literal tokens and
  uses parameterized substring fallback. Traversal is bounded by strict
  `max_depth`/`max_nodes` caps (with deterministic truncation and no dangling
  edges), cycle-safe via a visited set, and hub-gated so `schema` and
  `domain_key` nodes of degree 10 or higher are not expanded through unless
  `include_hubs=true` or they are the start/target node. Graph store I/O,
  integrity, or configuration failures return redacted error envelopes without
  leaking filesystem paths. Structural graph edges reflect catalog metadata,
  naming conventions, and confirmed precedents rather than live row
  verification, and are surfaced with that provenance warning. Indexed object
  field names are sanitized bounded display names only (no raw SQL, diffs, or
  PII/user-identity columns), carry `catalog_column`/`sql_select` provenance,
  and are bounded per node and per snapshot; legacy `1.0` snapshots never
  expose field matches.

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
# Optional: enable Shoplogix/SAP PM diagnostics for synapse_downtime_pm
$env:SYNAPSE_OPERATIONAL_LOGS = "1"
# Optional: point S5 Knowledge Graph tools at a built immutable snapshot
# $env:SYNAPSE_GRAPH_DB = "C:\data\synapse-graph\current.json"
# Optional: point S7 routing playbook tools at a local SQLite ledger
# $env:SYNAPSE_PLAYBOOK_DB = "C:\data\synapse-playbook\playbook.db"
# $env:SYNAPSE_PLAYBOOK_WRITE = "1"
python -B -m synapse_reader
```

### Standalone CLI (`synapse`)

The repository ships `pyproject.toml` exposing the `synapse` console script (also runnable via `python -B -m synapse_reader.cli`) with stdlib `argparse` only (no extra dependencies). Install from a checkout with test extras: `pip install -e ".[test]"`. On corporate Windows where AppLocker/WDAC policies block unsigned `Scripts\synapse.exe` shims, `python -B -m synapse_reader.cli` works from any directory after the editable install. `--help`, `--describe`, `doctor`, and `analyze` never import `mcp` or open live SQL connections:

```powershell
# Local boolean diagnostics (gates and store readiness; no SQL or secrets)
python -B -m synapse_reader.cli --demo doctor

# Local static SQL contract analysis from stdin or file
"SELECT TOP (5) id_material FROM IND.vMB51 WHERE id_material = '1'" | python -B -m synapse_reader.cli analyze --sql-file -

# Tool catalog and MCP annotations
python -B -m synapse_reader.cli --describe

# Invoke any MCP tool in --demo mode with json/jsonl/table/csv output
python -B -m synapse_reader.cli --demo --format table call tables --arg schema=IND
```

Exit codes: `0` success, `1` domain negative / source failure, `2` usage or validation error, `3` policy gate blocked (`demo_read_only`, `catalog_unavailable`, etc.), `4` redacted unexpected internal error.

## Tests

Run from the repository root:

```powershell
python -B -m pytest -q -p no:cacheprovider
```

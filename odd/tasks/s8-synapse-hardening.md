# ODD Task: S8–S15 — Synapse Reader Hardening & Standalone CLI

## Status
- Branch: `feat/synapse-hardening` (branched from `main` `52bf3eb`)
- State: Completed locally and independently verified (`1323 passed`, `git diff --check` clean).
- Push, PR, merge to `main`, live Azure Synapse queries, and T3 MCP registration remain gated on explicit user authorization.

## Goal
Resolve P0/P1 Serverless cost-safety, MCP protocol, freshness, demo/live parity, and KG integrity defects using strict TDD + Ponytail (`full`) vertical slices, and add a zero-dependency standalone `synapse` `argparse` CLI (`pyproject.toml`).

## Slices & Commits

| Slice | Commit | Summary |
|---|---|---|
| `S8` | `717a97c` | `fix(analyzer): fail closed on cost and external SQL constructs` — block `OPENROWSET`/`OPENQUERY`/`OPENDATASOURCE`/`DENY`/`DBCC`/`BACKUP`/`RESTORE`/`WAITFOR`, reject `db..table` / >3-part / comma-`FROM` disallowed schemas, tighten `serverless_safe` on cost findings. |
| `S9` | `dbc5707` | `feat(mcp): declare tool annotations and signal tool errors` — stdlib `tool_meta.py` (16 Synapse DB-RO, 7 local-RO, 2 local-append), `ToolAnnotations` on all 25 tools, payload-preserving `CallToolResult(..., is_error=True)`. |
| `S14` | `da9ac5e` | `fix(kg): verify SQLite writes and fail closed on FTS errors` — `PRAGMA quick_check` before publish, Windows `os.replace` retry on `PermissionError`, stop swallowing `sqlite3.OperationalError` on FTS5 MATCH. |
| `S10` | `d3b127f` | `fix(freshness): parse datetime markers and isolate dataset failures` — ISO datetime marker support in `_parse_date_marker`; `failure_code` per-dataset fault isolation preserving intact `vmb51` fallback. |
| `S11` | `0cb2e9f` | `fix(demo): align validators with live request bounds` — shared pure validators in `master_trace.py` (`MAX_PT_LOT_WINDOW_DAYS=180`, `validate_oh08_window`, `validate_pt_lot_summary_request`, `validate_order_status_request`) across `SynapseCatalog` and `DemoCatalog`. |
| `S12` | `e6e681a` | `fix(lot-trace): require bounded windows and replace F5 lot OR scan` — mandatory `<=180d` half-open windows across PT/accounting/F5; replaced F5 `OR` scan with bounded two-branch `UNION ALL` with explicit T-SQL column aliases and explicit outer projection (no `SELECT *`). |
| `S13` | `31da0d0` | `fix(labels): require bounded manufacture-date windows` — shared `validate_label_window` (`<=180d`) on `synapse_labels_lookup` and `synapse_label_anomalies`; `[Fe.fabricación]` half-open bounds in adapter & demo. |
| `S15` | `c55b62e` | `feat(cli): add standalone read-only synapse argparse CLI` — `pyproject.toml`, `cli.py` (`doctor`, `analyze`, `kg-build`, `call`, `--describe`, `--demo`, `--format json|jsonl|table|csv`, `--compact`, Windows `reconfigure_stdio()`, exit codes `0/1/2/3/4`), parity & import-isolation tests. |

## Verification Evidence
- `python -B -m pytest -q -p no:cacheprovider` -> `1323 passed`
- `git diff --check` -> clean
- Live CLI smoke tests (`--demo doctor`, `--demo --format table call tables --arg schema=IND`, stdin `analyze --sql-file -`) -> verified clean output and exit codes.

## Rollback
- Revert `feat/synapse-hardening` to `main` (`52bf3eb`) or revert individual slice commits cleanly. No live Azure/Synapse state or migrations are touched.

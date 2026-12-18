# S7 - Innova-to-Synapse parity | odd/tasks/s7-innova-parity.md
Locator: odd/tasks/s7-innova-parity.md
Goal: bring the Synapse MCP static SQL analyzer and local metadata tools to parity with the read-only Innova MCP patterns in three vertical slices:
- Slice A: fail-closed SQL tokenizer hardening, single shared `sql_sha256` helper, and pure `extract_select_columns` exposed as `output_columns` in `synapse_contract_analyze`.
- Slice B: persistent local playbook (human-confirmed revisions behind explicit local SQLite configuration and write opt-in), mirroring the S4 incident-memory contract without querying production.
- Slice C: Knowledge Graph field indexing (column-level nodes/edges derived from existing catalog metadata and view SQL), keeping graph reads local, read-only, and bounded.

Scope: local `feat/innova-parity` branch in `C:\Users\SEBASTIAN.ALMONACID\Desktop\Synapse MCP`. No branch switch, push, merge, live Azure/Synapse SQL, T3 MCP registration, or edits to `Desktop\Flujo Materiales` or `Desktop\Innova MCP` (reference read-only).
Authorization: the user explicitly requested implementing all three slices with strict TDD; the current task authorizes Slice A only and leaves Slices B and C for later delegated slices.
Methodology: TDD + Ponytail vertical slice (behavioral RED tests first, minimal GREEN implementation, refactor with tests green).

- [x] A0 Explore tokenizer call sites (`extract_sql_references`, `inventory_labels.analyze_sql_contract`, `format_view_definition`) and reference design in Innova MCP `report_engine.py` (read-only).
- [x] A1 Hardening tests + implementation: `SqlTokenizationError` for unterminated block comments, single-quoted literals, double-quoted identifiers, and bracketed identifiers; `unterminated_sql_token` finding in `analyze_sql_contract`; fail-closed `read_only_safe` / `serverless_safe`; `extract_sql_references` keeps safe prefix on malformed tail without crashing; bracketed keywords like `[Delete]`, `[Update]`, `[SELECT]` remain identifiers (explicit tests).
- [x] A2 Shared `sql_sha256` helper in `catalog.py` reused by `format_view_definition` and `analyze_sql_contract`; removed duplicated inline `hashlib.sha256` call sites.
- [x] A3 Pure `extract_select_columns` helper in `catalog.py` and `output_columns` in `analyze_sql_contract`; handles columns, explicit/implicit/assignment aliases, `AS [alias]` / `[alias]`, `DISTINCT`, `TOP (n)` / `TOP n`, FROM-less literals, `WITH` CTE outer SELECT, and `UNION` first branch. Wildcards, unresolvable expressions, non-SELECT, and malformed SQL are omitted (empty list when none resolve); only safe identifier-like names emitted.
- [x] A4 README updated for fail-closed tokenization and `output_columns` contract.
- [x] A5 Slice A verification: full suite `1044 passed`, `git diff --check` clean, only authorized paths changed; local commit `fix(analyzer): fail closed on unterminated SQL tokens`.
- [ ] B Slice B: persistent local playbook module/store with human-confirmed revisions, validation, local-only gates, tests, README, and local commit.
- [ ] C Slice C: Knowledge Graph field/column indexing, bounded graph queries/traversal updates, tests, README, and local commit.

## Slice A evidence

RED (before production changes):
- `python -B -m pytest -q -p no:cacheprovider tests/test_catalog.py tests/test_inventory_labels.py`
  -> collection error: `ImportError: cannot import name 'SqlTokenizationError' from 'synapse_reader.catalog'`.
- `python -B -m pytest -q -p no:cacheprovider tests/test_inventory_labels.py`
  -> `9 failed, 74 passed` (unterminated constructs returned `read_only_safe=True`; missing `output_columns`; missing `sql_sha256`).

GREEN:
- `python -B -m pytest -q -p no:cacheprovider tests/test_catalog.py tests/test_inventory_labels.py`
  -> `212 passed in 0.30s`.
- `python -B -m pytest -q -p no:cacheprovider`
  -> `1044 passed in 22.03s`.

Files changed:
- `synapse_reader/catalog.py`
- `synapse_reader/inventory_labels.py`
- `tests/test_catalog.py`
- `tests/test_inventory_labels.py`
- `README.md`
- `odd/tasks/s7-innova-parity.md`

Checks:
- `git diff --check` -> clean.
- `git status --short` -> only authorized paths.

Commit: `fix(analyzer): fail closed on unterminated SQL tokens` on `feat/innova-parity`.
Rollback: revert that local commit; Slice A is isolated to the files above and introduces no migrations or persistent state.
Next step: Slice B (persistent local playbook) on a fresh delegated slice.

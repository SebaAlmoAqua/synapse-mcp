# ODD Task: S9 — Synapse Quick Wins (`QW1`–`QW4`)

## Status
- Branch: `feat/synapse-quick-wins` (branched from `main` `f7dbf80`)
- State: Completed locally and independently verified (`1353 passed`, `git diff --check` clean).
- Push, PR, merge and release remain gated on explicit user authorization.

## Goal
Apply the four highest-ROI post-hardening quick wins with strict TDD + Ponytail (`full`): CLI version/parameter discovery, status/doctor parity, opt-in redacted stderr audit log, and Knowledge Graph generation pruning.

## Slices

| Slice | Commit | Summary |
|---|---|---|
| `QW1` | `d1a8aa3` | `feat(cli): add --version and tool parameter discovery` — global `--version`, `--describe` exposes per-tool `description`/`properties`/`required`, `call <tool> --help` resolves aliases and prints parameters; schemas read from `server.py` via stdlib AST with zero `mcp` import. |
| `QW2` | `eb25b49` | `feat(status): mirror safe doctor parity fields in catalog status` — `synapse_catalog_status` adds `version`, `ok`, `gates` and `stores` booleans (doctor parity) in ok/unavailable/error paths without leaking paths, env values, hostnames or error text. |
| `QW3` | `7945a34` | `feat(observability): add opt-in redacted stderr audit log` — `SYNAPSE_AUDIT_LOG=1` writes one compact stderr JSON line (`audit`, `tool`, `ok`, `is_error`) with allowlisted tool names, no args/SQL/paths/secrets, fail-open; documented in README. |
| `QW4` | `93f8252` | `fix(kg): prune obsolete generations and require manifest graph hash` — post-manifest prune of stale `-v1-<16hex>.sqlite` regular files (skips current, symlinks/junctions, directories, and any generation explicitly referenced by `SYNAPSE_GRAPH_DB`; cleanup non-fatal) and manifest/`kg_snapshots` `graph_hash` must be a string and match. |

## Verification Evidence
- `python -B -m pytest -q -p no:cacheprovider -m "not live_sql and not browser"` -> `1353 passed in 58.48s`
- `git diff --check` -> clean
- Editable CLI smoke (from `Desktop\Flujo Materiales`): `python -B -m synapse_reader.cli --version` -> `synapse 0.2.0`; `python -B -m synapse_reader.cli call tables --help` -> parameter list with types and defaults.

## Rollback
- Revert individual slice commits; no read-path persistence changes.

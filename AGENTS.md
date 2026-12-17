# Synapse Reader MCP (`synapse-mcp`)

## Scope and safety

- Develop this independent read-only Azure Synapse Serverless MCP repository only (`synapse_reader`). NEVER modify `Desktop\Flujo Materiales` or `Desktop\Innova MCP`.
- Read-only by construction: never issue DDL/DML writes to Synapse, never expose arbitrary SQL execution, and always enforce bounded predicates, `TOP (max_rows + 1)` caps, and SQL-side grouping for Serverless cost/latency safety.
- Auth is Entra ID token-bound ODBC (`az account get-access-token` + `ODBC_SQL_COPT_SS_ACCESS_TOKEN = 1256`) with `Encrypt=yes;TrustServerCertificate=no;ApplicationIntent=ReadOnly`. Never persist tokens, passwords, connection strings, or PII in Git, logs, or tool output.
- Never select or return user-identity columns (`id_usuario`, `Nombre_Usuario`, `Usuario`), raw SQL error text, access tokens, or internal hostnames.
- Live Synapse reads, GitHub push/PR/merge, and T3 Code MCP registration require explicit user authorization. Outside `--demo`, disabled opt-ins must return `source_unavailable` with `demo: false` and never fall back to `--demo`.
- Keep `.db`, `.sqlite*`, `.env`, tokens, and data exports out of Git.
- Use neutral professional English for all technical artifacts (code, docstrings, comments, tests, docs, commits). Use Conventional Commits without AI attribution or `Co-Authored-By`.

## Development (TDD + Ponytail)

- Work in smallest complete vertical slices (`odd/tasks/`).
- Every functional change follows strict TDD: write failing behavioral tests first (observe RED), implement minimal production code (GREEN), and refactor cleanly.
- Assert observable behavior with pure unit tests, fake ODBC/subprocess seams, and isolated SQLite temp paths — never require live Azure Synapse access in pytest.
- Verification command: `python -B -m pytest -q -p no:cacheprovider` and `git diff --check`.

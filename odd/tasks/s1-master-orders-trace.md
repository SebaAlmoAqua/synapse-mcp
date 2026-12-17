# S1 - SAP Master, OH08, Orders, Lot Trace & Product 360 | odd/tasks/s1-master-orders-trace.md
Locator: odd/tasks/s1-master-orders-trace.md
Goal: add 4 read-only SAP DataLake MCP tools (#5 `synapse_material_master`, #6 `synapse_order_status`, #7 `synapse_lot_trace`, #8 `synapse_product_360` -> 8 tools total) with strict Serverless cost-guards (mandatory bounded predicates, SQL-side `GROUP BY` for `OH08` and plan compliance, `TOP (max_rows + 1)` truncation), zero `Usuario`/PII selection, and full `--demo` + fake-ODBC TDD coverage.
Scope: local `main` in `C:\Users\SEBASTIAN.ALMONACID\Desktop\Synapse MCP` (from S0 `bb3f864`, 4 tools, 196 tests). No live SQL writes, no GitHub push or T3 Code MCP registration yet.
Methodology: TDD + Ponytail vertical slice. Implementers: DeepSeek V4.1 Flash (`opencode-go/deepseek-v4.1-flash`) + GPT-6.3 Astra medium (`codex/gpt-6.3-astra`). Dual verification: parent (`gemini-4-neon`) + adversarial co-verifier (`codex/gpt-6.3-astra` medium).

- [x] M0 Extend shared hexagonal port contracts (`synapse_reader/contracts.py`) with S1 frozen record dataclasses and read methods.
- [x] M1 Parallel TDD implementation (zero file overlap):
  - Implementer A (`opencode-go/deepseek-v4.1-flash`): `synapse_reader/master_trace.py`, `synapse_reader/demo.py`, `synapse_reader/server.py`, `README.md`, `tests/test_master_trace.py`, `tests/test_server.py`, `tests/test_stdio.py` (`120 passed`).
  - Implementer B (`codex/gpt-6.3-astra`, `reasoningEffort: "medium"`): `synapse_reader/adapter.py`, `tests/test_adapter.py` (`118 passed`; combined `341 passed`).
- [x] M2 Dual verification & adversarial TDD hardening:
  - Adversarial review by `codex/gpt-6.3-astra` (`medium`) identified 5 HIGH + 3 MEDIUM findings: unified 90d window in `product_360`, excluding LEFT JOIN unmatched `material_id=None` placeholders, propagating `pt_truncated`/`plan_truncated` into `product_360`, unifying validators (`adapter.py` reuses `master_trace.py`), `_finite_float` (`Decimal`/missingness/`NaN` + suppressing false variance under truncation), per-material `ROW_NUMBER()` cap in `fetch_material_master`, half-open date filtering in `DemoCatalog`, and dual padded+unpadded binding in `OH08`.
  - All 8 findings fixed via TDD (`codex/gpt-6.3-astra` medium): RED (`15 failed, 338 passed`) -> GREEN (`353 passed`), parent verified `353 passed`, `git diff --check` clean, hygiene scan clean.
- [x] M3 Local Conventional Commit on `main` + Engram checkpoint.

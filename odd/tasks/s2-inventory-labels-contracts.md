# S2 - MB51 Movements, PT/RIM Stock, Emitted Labels & Contract Guard | odd/tasks/s2-inventory-labels-contracts.md
Locator: odd/tasks/s2-inventory-labels-contracts.md
Goal: add 5 read-only SAP DataLake MCP tools (#9 `synapse_mb51_movements`, #10 `synapse_pt_stock`, #11 `synapse_rim_stock`, #12 `synapse_labels_lookup`, #13 `synapse_contract_analyze` -> 13 tools total) with strict Serverless cost-guards, zero `id_usuario`/PII selection, fail-closed mixed-UOM aggregation on PT/RIM stock, and full `--demo` + fake-ODBC TDD coverage.
Scope: local `main` in `C:\Users\SEBASTIAN.ALMONACID\Desktop\Synapse MCP` (from S1 `83275b1`, 8 tools, 353 tests). No live SQL writes, no GitHub push or T3 Code MCP registration yet.
Methodology: TDD + Ponytail vertical slice. Implementers: DeepSeek V4.1 Flash (`opencode-go/deepseek-v4.1-flash`) + GPT-6.3 Astra medium (`codex/gpt-6.3-astra`). Dual verification: parent (`gemini-4-neon`) + adversarial co-verifier (`codex/gpt-6.3-astra` medium).

- [x] M0 Extend shared hexagonal port contracts (`synapse_reader/contracts.py`) with S2 frozen record dataclasses and read methods.
- [x] M1 Parallel TDD implementation (zero file overlap):
  - Implementer A (`opencode-go/deepseek-v4.1-flash`): `synapse_reader/inventory_labels.py`, `synapse_reader/demo.py`, `synapse_reader/server.py`, `README.md`, `tests/test_inventory_labels.py`, `tests/test_server.py`, `tests/test_stdio.py` (`156 passed`).
  - Implementer B (`codex/gpt-6.3-astra`, `reasoningEffort: "medium"`): `synapse_reader/adapter.py`, `tests/test_adapter.py` (`152 passed`; combined `460 passed`).
- [x] M2 Dual verification & adversarial TDD hardening:
  - Adversarial review by `codex/gpt-6.3-astra` (`medium`) identified 4 HIGH + 5 MEDIUM findings: blank-UOM rows folded into KG totals on PT stock, `SELECT ... INTO` and non-allowed schemas passing contract analyzer, RIM merging different reporting months across plants, fail-open market eligibility (`PENDIENTE` marked eligible), S2 validator drift between `adapter.py` and `inventory_labels.py`, demo/live bound alignment, terminal semicolon vs back-to-back `SELECT`, `SELECT TOP (1) *` / `a.*` wildcard detection, and deterministic `ORDER BY` tie-breakers.
  - All 9 findings fixed via TDD (`codex/gpt-6.3-astra` medium): RED (`25 failed, 470 passed`) -> GREEN (`495 passed`), parent verified `495 passed`, `git diff --check` clean, hygiene scan clean.
- [x] M3 Local Conventional Commit on `main` + Engram checkpoint.

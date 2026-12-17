# S3 - DataLake Freshness, Anomalies & Plant PM/Shoplogix Diagnostics | odd/tasks/s3-diagnostics-anomalies.md
Locator: odd/tasks/s3-diagnostics-anomalies.md
Goal: add 4 read-only diagnostic MCP tools (#14 `synapse_freshness_check`, #15 `synapse_stock_anomalies`, #16 `synapse_label_anomalies`, #17 `synapse_downtime_pm` -> 17 tools total) with strict Serverless cost-guards, separate `SYNAPSE_OPERATIONAL_LOGS=1` opt-in for Shoplogix/SAP PM, strict PII exclusion (`Ernam`, `Aenam`, `Addr*`, `McName1`, `McStreet`, `NameList`, `User4`), fail-closed UOM aggregation, and full `--demo` + fake-ODBC TDD coverage.
Scope: local `main` in `C:\Users\SEBASTIAN.ALMONACID\Desktop\Synapse MCP` (from S2 `83d9da1`, 13 tools, 495 tests). No live SQL writes, no GitHub push or T3 Code MCP registration yet.
Methodology: TDD + Ponytail vertical slice. Implementers: DeepSeek V4.1 Flash (`opencode-go/deepseek-v4.1-flash`) + GPT-6.3 Astra medium (`codex/gpt-6.3-astra`). Dual verification: parent (`gemini-4-neon`) + adversarial co-verifier (`codex/gpt-6.3-astra` medium).

- [x] M0 Verified live `INFORMATION_SCHEMA.COLUMNS` metadata for `IND_GOLD.SHOPLOGIX_*` and `IND.sapPM_IP24`/`IW29`/`IW39`; extended shared hexagonal contracts (`synapse_reader/contracts.py`).
- [x] M1 Parallel TDD implementation (zero file overlap):
  - Implementer A (`opencode-go/deepseek-v4.1-flash`): `synapse_reader/diagnostics.py`, `synapse_reader/demo.py`, `synapse_reader/server.py`, `README.md`, `tests/test_diagnostics.py`, `tests/test_server.py`, `tests/test_stdio.py` (`138 passed`).
  - Implementer B (`codex/gpt-6.3-astra`, `reasoningEffort: "medium"`): `synapse_reader/adapter.py`, `tests/test_adapter.py` (`193 passed`; combined `557 passed`).
- [x] M2 Dual verification & adversarial TDD hardening:
  - Adversarial review by `codex/gpt-6.3-astra` (`medium`) identified 3 HIGH + 5 MEDIUM findings: operational-logs gate bypass on `shoplogix_paros` freshness, missing negative stock predicates for 4 of 5 stock fields, SQL vs domain label shipping-status predicate drift, same-day expiration (`remaining == 0`) misclassified as `expired`, invalid `000001` calmonth crash, adapter validator drift, and demo window/substring/snapshot/ordering alignment.
  - All 8 findings fixed via TDD (`codex/gpt-6.3-astra` medium): RED (`22 failed, 552 passed`) -> GREEN (`574 passed`), parent verified `574 passed`, `git diff --check` clean, hygiene scan clean.
- [x] M3 Local Conventional Commit on `main` + Engram checkpoint.

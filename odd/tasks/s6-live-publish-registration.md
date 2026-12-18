# S6 - Live Replay, Persistent Knowledge Graph, GitHub Publish & T3 Code Registration | odd/tasks/s6-live-publish-registration.md
Locator: odd/tasks/s6-live-publish-registration.md
Goal: with explicit user authorization, build the local persistent Synapse Knowledge Graph snapshot, run live read-only replay and raw-byte hygiene scan, publish private GitHub repo `SebaAlmoAqua/synapse-mcp`, register `synapse-reader` in T3 Code via `t3_mcp_server_update`, and verify a fresh JSON-RPC stdio 23-tool session.
Scope: `C:\Users\SEBASTIAN.ALMONACID\Desktop\Synapse MCP` (`main`) + local runtime artifacts outside Git (`~/.synapse-mcp/graph/current.json`, `~/.synapse-mcp/memory/synapse_memory.db`).

- [x] M0 Explicit user authorization received for all 3 S6 actions.
- [x] M1 Live Knowledge Graph snapshot built from `ondemand` catalog metadata (`INFORMATION_SCHEMA` + `sys.sql_modules`, zero business rows): `139` nodes (`schema: 3`, `table: 89`, `view: 36`, `domain_key: 11`, `incident_hint: 0`), `289` edges (`belongs_to_schema: 125`, `view_over_object: 19`, `has_join_key: 145`), hash `593fb48e362e5a5d50e1fa8cb184108a9f7fe8b0f440218d1388ea4817d0d34e`, `0` raw-byte PII/token/hostname hits, `0` `-wal`/`-shm` sidecars.
- [x] M2 Live read-only replay across all 17 adapter queries and all 7 freshness datasets surfaced 3 real production schema/ACL findings and fixed them with TDD (`tests/test_adapter.py`):
  - Aligned `BW.vInformeStockRIM_OH13` columns to live view schema (`[Centro]`, `[Año_natural/Mes]`, `[Almacén]`, `[Material]`, `[Material_T]`, `[UM_base]`, `[Stock_Libre]`, `[Stock_en_Tránsito]`).
  - Added scope-aware MB51 detail column projections and fail-closed `unsupported_scope_filter` validation for `vMB51Consumos`, `vMB51Ingresos`, and `vMB51Traspasos`.
  - Added honest fallback from `IND.vMB51` (13807 storage ACL) to `IND.vMB51Consumos` in `fetch_dataset_freshness`, reporting actual `source_object="IND.vMB51Consumos"`.
  - Re-verified all 17 live queries and all 7 freshness datasets `OK` against live Synapse.
- [x] M3 Private GitHub repository `https://github.com/SebaAlmoAqua/synapse-mcp` created and `main` pushed (including live-alignment fix).
- [x] M4 Registered `synapse-reader` in T3 Code via `t3_mcp_server_update` (`SYNAPSE_LIVE_SQL=1`, `SYNAPSE_OPERATIONAL_LOGS=1`, `SYNAPSE_GRAPH_DB`, `SYNAPSE_MEMORY_DB`, `SYNAPSE_MEMORY_WRITE` default-off) and verified fresh JSON-RPC stdio 23-tool session (`STDIO_SMOKE=OK`).

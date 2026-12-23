"""MCP tool annotation hints for all synapse_reader tools.

Stdlib-only metadata so tests and callers can inspect hints without importing
the MCP server runtime.
"""

from __future__ import annotations

_READ_ONLY_EXTERNAL = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
_READ_ONLY_LOCAL = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_APPEND_ONLY_LOCAL = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}

TOOL_HINTS: dict[str, dict[str, bool]] = {
    "synapse_catalog_status": dict(_READ_ONLY_EXTERNAL),
    "synapse_tables": dict(_READ_ONLY_EXTERNAL),
    "synapse_columns": dict(_READ_ONLY_EXTERNAL),
    "synapse_view_definition": dict(_READ_ONLY_EXTERNAL),
    "synapse_material_master": dict(_READ_ONLY_EXTERNAL),
    "synapse_order_status": dict(_READ_ONLY_EXTERNAL),
    "synapse_lot_trace": dict(_READ_ONLY_EXTERNAL),
    "synapse_product_360": dict(_READ_ONLY_EXTERNAL),
    "synapse_mb51_movements": dict(_READ_ONLY_EXTERNAL),
    "synapse_pt_stock": dict(_READ_ONLY_EXTERNAL),
    "synapse_rim_stock": dict(_READ_ONLY_EXTERNAL),
    "synapse_labels_lookup": dict(_READ_ONLY_EXTERNAL),
    "synapse_freshness_check": dict(_READ_ONLY_EXTERNAL),
    "synapse_stock_anomalies": dict(_READ_ONLY_EXTERNAL),
    "synapse_label_anomalies": dict(_READ_ONLY_EXTERNAL),
    "synapse_downtime_pm": dict(_READ_ONLY_EXTERNAL),
    "synapse_contract_analyze": dict(_READ_ONLY_LOCAL),
    "synapse_memory_search": dict(_READ_ONLY_LOCAL),
    "synapse_playbook_search": dict(_READ_ONLY_LOCAL),
    "synapse_graph_status": dict(_READ_ONLY_LOCAL),
    "synapse_graph_search": dict(_READ_ONLY_LOCAL),
    "synapse_graph_neighbors": dict(_READ_ONLY_LOCAL),
    "synapse_graph_impact": dict(_READ_ONLY_LOCAL),
    "synapse_memory_record": dict(_APPEND_ONLY_LOCAL),
    "synapse_playbook_record": dict(_APPEND_ONLY_LOCAL),
}

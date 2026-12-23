"""Full JSON-RPC stdio test for the Synapse MCP demo server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from mcp.types import LATEST_PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parent.parent
REPLY_TIMEOUT = 20

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "synapse-reader-tests", "version": "0"},
    },
}
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
STATUS = {
    "jsonrpc": "2.0",
    "id": 3,
    "method": "tools/call",
    "params": {"name": "synapse_catalog_status", "arguments": {}},
}
TABLES = {
    "jsonrpc": "2.0",
    "id": 4,
    "method": "tools/call",
    "params": {
        "name": "synapse_tables",
        "arguments": {
            "schema": "BW",
            "query": "Stock",
            "table_type": "VIEW",
            "page": 1,
            "page_size": 1,
        },
    },
}
COLUMNS = {
    "jsonrpc": "2.0",
    "id": 5,
    "method": "tools/call",
    "params": {
        "name": "synapse_columns",
        "arguments": {
            "schema": "BW",
            "table": "ListaMateriales_OH08-1",
            "page": 1,
            "page_size": 2,
        },
    },
}
VIEW = {
    "jsonrpc": "2.0",
    "id": 6,
    "method": "tools/call",
    "params": {
        "name": "synapse_view_definition",
        "arguments": {
            "schema": "BW",
            "name": "vStock_PT_Acuicola_OH20",
            "include_sql": False,
        },
    },
}
INVALID = {
    "jsonrpc": "2.0",
    "id": 7,
    "method": "tools/call",
    "params": {"name": "synapse_tables", "arguments": {"schema": "dbo"}},
}
MATERIAL_MASTER = {
    "jsonrpc": "2.0",
    "id": 8,
    "method": "tools/call",
    "params": {
        "name": "synapse_material_master",
        "arguments": {"material_ids": ["000000000010012345"]},
    },
}
ORDER_STATUS = {
    "jsonrpc": "2.0",
    "id": 9,
    "method": "tools/call",
    "params": {
        "name": "synapse_order_status",
        "arguments": {"order_number": "40001234", "max_rows": 50},
    },
}
ORDER_STATUS_INVALID = {
    "jsonrpc": "2.0",
    "id": 10,
    "method": "tools/call",
    "params": {
        "name": "synapse_order_status",
        "arguments": {"order_number": "40001234", "max_rows": "5"},
    },
}
LOT_TRACE = {
    "jsonrpc": "2.0",
    "id": 11,
    "method": "tools/call",
    "params": {
        "name": "synapse_lot_trace",
        "arguments": {
            "lot": "LOT-2026-001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    },
}
PRODUCT_360 = {
    "jsonrpc": "2.0",
    "id": 12,
    "method": "tools/call",
    "params": {
        "name": "synapse_product_360",
        "arguments": {"material_id": "10012345",
         "window_start": "2026-01-01", "window_end": "2026-04-01"},
    },
}
MB51 = {
    "jsonrpc": "2.0",
    "id": 13,
    "method": "tools/call",
    "params": {
        "name": "synapse_mb51_movements",
        "arguments": {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
            "plant": "A060",
            "mode": "summary",
        },
    },
}
PT_STOCK = {
    "jsonrpc": "2.0",
    "id": 14,
    "method": "tools/call",
    "params": {
        "name": "synapse_pt_stock",
        "arguments": {"material_id": "10012345", "snapshot_date": "2026-01-15"},
    },
}
RIM_STOCK = {
    "jsonrpc": "2.0",
    "id": 15,
    "method": "tools/call",
    "params": {
        "name": "synapse_rim_stock",
        "arguments": {"plant": "A060", "calmonth": "202601"},
    },
}
LABELS = {
    "jsonrpc": "2.0",
    "id": 16,
    "method": "tools/call",
    "params": {
        "name": "synapse_labels_lookup",
        "arguments": {
            "label_number": "LBL-2026-0001",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    },
}
CONTRACT = {
    "jsonrpc": "2.0",
    "id": 17,
    "method": "tools/call",
    "params": {
        "name": "synapse_contract_analyze",
        "arguments": {
            "sql_text": (
                "SELECT TOP (5) material_id FROM IND.vMB51 "
                "WHERE note = 'DELETE FROM IND.vMB51'"
            )
        },
    },
}


def _send(process, message):
    process.stdin.write(json.dumps(message) + "\n")
    process.stdin.flush()


def _readline(process, timeout):
    if timeout <= 0:
        raise AssertionError("timed out waiting for server output")
    result = []

    def read():
        try:
            result.append(process.stdout.readline())
        except (OSError, ValueError):
            result.append("")

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    if reader.is_alive():
        raise AssertionError(f"timed out after {timeout:.1f}s waiting for server output")
    return result[0]


def _reply(process, request_id, budget=25, timeout=REPLY_TIMEOUT):
    deadline = time.monotonic() + timeout
    for _ in range(budget):
        line = _readline(process, deadline - time.monotonic())
        if not line:
            raise AssertionError(f"server closed stdout before replying to {request_id}")
        if not line.strip():
            continue
        message = json.loads(line)
        if message.get("id") == request_id:
            return message
    raise AssertionError(f"no reply to {request_id} within {budget} lines")


def _cleanup(process, timeout=2):
    try:
        process.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout)
    stderr = ""
    try:
        if process.stderr is not None:
            stderr = process.stderr.read()
    except (OSError, ValueError):
        pass
    for stream in (process.stdout, process.stderr):
        try:
            if stream is not None:
                stream.close()
        except (OSError, ValueError):
            pass
    return stderr


def _payload(reply):
    return json.loads(reply["result"]["content"][0]["text"])


FRESHNESS = {
    "jsonrpc": "2.0",
    "id": 18,
    "method": "tools/call",
    "params": {
        "name": "synapse_freshness_check",
        "arguments": {"reference_date": "2026-02-01"},
    },
}
STOCK_ANOMALIES = {
    "jsonrpc": "2.0",
    "id": 19,
    "method": "tools/call",
    "params": {
        "name": "synapse_stock_anomalies",
        "arguments": {"plant": "A060", "snapshot_date": "2026-01-15"},
    },
}
LABEL_ANOMALIES = {
    "jsonrpc": "2.0",
    "id": 20,
    "method": "tools/call",
    "params": {
        "name": "synapse_label_anomalies",
        "arguments": {
            "plant": "A060",
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    },
}
DOWNTIME_PM = {
    "jsonrpc": "2.0",
    "id": 21,
    "method": "tools/call",
    "params": {
        "name": "synapse_downtime_pm",
        "arguments": {
            "window_start": "2026-01-01",
            "window_end": "2026-02-01",
        },
    },
}
MEMORY_SEARCH = {
    "jsonrpc": "2.0",
    "id": 22,
    "method": "tools/call",
    "params": {
        "name": "synapse_memory_search",
        "arguments": {"include_history": False},
    },
}
MEMORY_HISTORY = {
    "jsonrpc": "2.0",
    "id": 23,
    "method": "tools/call",
    "params": {
        "name": "synapse_memory_search",
        "arguments": {
            "case_id": "case_synapse_label_expiry_rejected",
            "include_history": True,
        },
    },
}
MEMORY_RECORD = {
    "jsonrpc": "2.0",
    "id": 24,
    "method": "tools/call",
    "params": {
        "name": "synapse_memory_record",
        "arguments": {
            "case_id": "case_synapse_oh08_padding",
            "status": "pending",
            "component": "sap_material",
            "operation": "material_master_lookup",
            "error_code": "missing_oh08_match",
            "evidence_ref": "synapse:oh08:2026-12-15",
        },
    },
}
GRAPH_STATUS = {
    "jsonrpc": "2.0",
    "id": 25,
    "method": "tools/call",
    "params": {"name": "synapse_graph_status", "arguments": {}},
}
GRAPH_IMPACT = {
    "jsonrpc": "2.0",
    "id": 26,
    "method": "tools/call",
    "params": {
        "name": "synapse_graph_impact",
        "arguments": {
            "node_id": "table:BW.ListaMateriales_OH08-1",
            "mode": "reverse",
        },
    },
}
PLAYBOOK_SEARCH = {
    "jsonrpc": "2.0",
    "id": 27,
    "method": "tools/call",
    "params": {"name": "synapse_playbook_search", "arguments": {}},
}
PLAYBOOK_RECORD = {
    "jsonrpc": "2.0",
    "id": 28,
    "method": "tools/call",
    "params": {
        "name": "synapse_playbook_record",
        "arguments": {
            "route_key": "material_id_column",
            "term_code": "material_id",
            "context_code": "catalog",
            "route_kind": "view_column",
            "target_ref": "synapse:view:IND.vMB51",
            "evidence_ref": "synapse:contract:sha256",
        },
    },
}


def test_stdio_demo_server_lists_and_calls_all_twenty_five_tools():
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT)}
    env.pop("SYNAPSE_LIVE_SQL", None)
    env.pop("SYNAPSE_OPERATIONAL_LOGS", None)
    env.pop("SYNAPSE_REVEAL_SQL", None)
    env.pop("SYNAPSE_MEMORY_DB", None)
    env.pop("SYNAPSE_MEMORY_WRITE", None)
    env.pop("SYNAPSE_PLAYBOOK_DB", None)
    env.pop("SYNAPSE_PLAYBOOK_WRITE", None)
    env.pop("SYNAPSE_GRAPH_DB", None)
    env.pop("SYNAPSE_GRAPH_BUILD", None)
    env.pop("SYNAPSE_SERVER", None)
    env.pop("SYNAPSE_DATABASE", None)
    env.pop("SYNAPSE_ODBC_DRIVER", None)
    process = subprocess.Popen(
        [sys.executable, "-B", "-m", "synapse_reader", "--demo"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    try:
        _send(process, INITIALIZE)
        init = _reply(process, 1)
        assert init["result"]["serverInfo"]["name"] == "synapse-reader"
        _send(process, INITIALIZED)

        _send(process, LIST_TOOLS)
        tools = _reply(process, 2)["result"]["tools"]
        assert {tool["name"] for tool in tools} == {
            "synapse_catalog_status",
            "synapse_tables",
            "synapse_columns",
            "synapse_view_definition",
            "synapse_material_master",
            "synapse_order_status",
            "synapse_lot_trace",
            "synapse_product_360",
            "synapse_mb51_movements",
            "synapse_pt_stock",
            "synapse_rim_stock",
            "synapse_labels_lookup",
            "synapse_contract_analyze",
            "synapse_freshness_check",
            "synapse_stock_anomalies",
            "synapse_label_anomalies",
            "synapse_downtime_pm",
            "synapse_memory_search",
            "synapse_memory_record",
            "synapse_playbook_search",
            "synapse_playbook_record",
            "synapse_graph_status",
            "synapse_graph_search",
            "synapse_graph_neighbors",
            "synapse_graph_impact",
        }
        assert len(tools) == 25

        fields = next(t for t in tools if t["name"] == "synapse_tables")["inputSchema"]["properties"]
        assert fields["page"]["type"] == "integer"
        assert fields["table_type"]["type"] == "string"
        order_fields = next(
            t for t in tools if t["name"] == "synapse_order_status"
        )["inputSchema"]["properties"]
        assert order_fields["max_rows"]["type"] == "integer"
        assert order_fields["include_plan_compliance"]["type"] == "boolean"
        master_fields = next(
            t for t in tools if t["name"] == "synapse_material_master"
        )["inputSchema"]["properties"]
        assert master_fields["include_oh08"]["type"] == "boolean"
        lot_fields = next(
            t for t in tools if t["name"] == "synapse_lot_trace"
        )["inputSchema"]["properties"]
        assert lot_fields["include_harvest_f5"]["type"] == "boolean"
        assert "window_start" in lot_fields and "window_end" in lot_fields
        for key, page in enumerate(("1", 1.0, None), 13):
            params = {**TABLES["params"], "arguments": {"page": page}}
            _send(process, {**TABLES, "id": key, "params": params})
            assert _payload(_reply(process, key))["error"] == "invalid_pagination"

        _send(process, STATUS)
        status = _payload(_reply(process, 3))
        assert status["status"] == "ok"
        assert status["mode"] == "demo"
        assert status["demo"] is True
        assert sum(item["count"] for item in status["schemas"]) == 8

        _send(process, TABLES)
        tables = _payload(_reply(process, 4))
        assert tables["demo"] is True
        assert tables["total"] == 1
        assert tables["items"][0]["full_name"] == "BW.vStock_PT_Acuicola_OH20"
        assert tables["has_more"] is False

        _send(process, COLUMNS)
        columns = _payload(_reply(process, 5))
        assert columns["demo"] is True
        assert columns["schema"] == "BW"
        assert columns["table"] == "ListaMateriales_OH08-1"
        assert columns["returned"] == 2
        assert columns["has_more"] is True

        _send(process, VIEW)
        view = _payload(_reply(process, 6))
        assert view["sql_detected"] is True
        assert view["referenced_objects"] == ["BW.Stock_PT_Acuicola_OH20"]
        assert "definition_sql" not in view
        assert "FakeCommentTable" not in json.dumps(view)

        _send(process, INVALID)
        invalid_reply = _reply(process, 7)
        assert invalid_reply["result"]["isError"] is True
        invalid = _payload(invalid_reply)
        assert invalid["error"] == "invalid_schema"

        _send(process, MATERIAL_MASTER)
        master = _payload(_reply(process, 8))
        assert master["status"] == "ok"
        assert master["demo"] is True
        assert master["totals"]["matched_master"] == 1
        assert master["materials"][0]["material_id"] == "10012345"

        _send(process, ORDER_STATUS)
        order = _payload(_reply(process, 9))
        assert order["status"] == "ok"
        assert order["demo"] is True
        assert order["total_budget"] == 1000.0
        assert order["total_actual"] == 250.0

        _send(process, ORDER_STATUS_INVALID)
        order_invalid = _payload(_reply(process, 10))
        assert order_invalid["error"] == "invalid_limit"

        _send(process, LOT_TRACE)
        trace = _payload(_reply(process, 11))
        assert trace["status"] == "ok"
        assert trace["demo"] is True
        assert trace["lot"] == "LOT-2026-001"
        assert trace["window_start"] == "2026-01-01"
        assert trace["window_end"] == "2026-02-01"
        assert trace["findings"] == []

        _send(process, PRODUCT_360)
        dossier = _payload(_reply(process, 12))
        assert dossier["status"] == "ok"
        assert dossier["demo"] is True
        assert dossier["material_id"] == "10012345"
        assert dossier["partial"] is False

        _send(process, MB51)
        mb51 = _payload(_reply(process, 13))
        assert mb51["status"] == "ok"
        assert mb51["demo"] is True
        assert mb51["mode"] == "summary"
        assert "id_usuario" not in json.dumps(mb51)

        _send(process, PT_STOCK)
        pt = _payload(_reply(process, 14))
        assert pt["status"] == "ok"
        assert pt["demo"] is True
        assert pt["total_stock"] == 1200.0

        _send(process, RIM_STOCK)
        rim = _payload(_reply(process, 15))
        assert rim["status"] == "ok"
        assert rim["demo"] is True
        assert rim["materials"]

        _send(process, LABELS)
        labels = _payload(_reply(process, 16))
        assert labels["status"] == "ok"
        assert labels["demo"] is True
        assert labels["total_labels"] == 1

        _send(process, CONTRACT)
        contract = _payload(_reply(process, 17))
        assert contract["status"] == "ok"
        assert contract["read_only_safe"] is True
        assert contract["findings"] == []

        _send(process, FRESHNESS)
        freshness = _payload(_reply(process, 18))
        assert freshness["status"] == "ok"
        assert freshness["demo"] is True
        assert len(freshness["datasets"]) == 7
        assert freshness["summary_by_state"]

        _send(process, STOCK_ANOMALIES)
        stock = _payload(_reply(process, 19))
        assert stock["status"] == "ok"
        assert stock["demo"] is True
        assert stock["records"]
        assert stock["summary_by_anomaly_code"]

        _send(process, LABEL_ANOMALIES)
        labels_anomaly = _payload(_reply(process, 20))
        assert labels_anomaly["status"] == "ok"
        assert labels_anomaly["demo"] is True
        assert labels_anomaly["records"]

        _send(process, DOWNTIME_PM)
        downtime = _payload(_reply(process, 21))
        assert downtime["status"] == "ok"
        assert downtime["demo"] is True
        assert downtime["total_duration"] is not None
        assert downtime["total_orders"] >= 1
        assert downtime["total_notifications"] >= 1
        encoded = json.dumps(downtime).lower()
        for forbidden_field in (
            "ernam",
            "aenam",
            "mcname1",
            "mcstreet",
            "namelist",
            "user4",
        ):
            assert forbidden_field not in encoded

        _send(process, MEMORY_SEARCH)
        memory_search = _payload(_reply(process, 22))
        assert memory_search["status"] == "ok"
        assert memory_search["demo"] is True
        assert memory_search["warning"]
        assert [item["case_id"] for item in memory_search["items"]] == [
            "case_synapse_oh08_padding",
            "case_synapse_rim_uom_conflict",
        ]
        assert memory_search["history"] == []

        _send(process, MEMORY_HISTORY)
        memory_history = _payload(_reply(process, 23))
        assert memory_history["status"] == "ok"
        assert memory_history["items"] == []
        assert [entry["status"] for entry in memory_history["history"]] == [
            "pending",
            "rejected",
        ]

        _send(process, MEMORY_RECORD)
        memory_record = _payload(_reply(process, 24))
        assert memory_record["status"] == "source_unavailable"
        assert memory_record["error"] == "demo_read_only"
        assert memory_record["demo"] is True

        _send(process, GRAPH_STATUS)
        graph_status = _payload(_reply(process, 25))
        assert graph_status["status"] == "ok"
        assert graph_status["mode"] == "demo"
        assert graph_status["demo"] is True
        assert graph_status["schema_version"] == "1.1"
        assert graph_status["field_count"] > 0
        assert graph_status["warning"]

        _send(process, GRAPH_IMPACT)
        graph_impact = _payload(_reply(process, 26))
        assert graph_impact["status"] == "ok"
        assert graph_impact["demo"] is True
        assert graph_impact["warning"]
        assert "view:IND.vListaMateriales_OH08" in {
            node["node_id"] for node in graph_impact["nodes"]
        }

        _send(process, PLAYBOOK_SEARCH)
        playbook_search = _payload(_reply(process, 27))
        assert playbook_search["status"] == "ok"
        assert playbook_search["demo"] is True
        assert playbook_search["warning"]
        assert playbook_search["items"]
        assert all(item["status"] == "confirmed" for item in playbook_search["items"])

        _send(process, PLAYBOOK_RECORD)
        playbook_record = _payload(_reply(process, 28))
        assert playbook_record["status"] == "source_unavailable"
        assert playbook_record["error"] == "demo_read_only"
        assert playbook_record["demo"] is True
    finally:
        stderr = _cleanup(process)
        assert process.returncode == 0, stderr

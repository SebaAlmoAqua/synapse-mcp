"""Behavioral tests for S2 pure inventory/label domain and demo fixtures."""

from __future__ import annotations

import hashlib
import json

import pytest

from synapse_reader.contracts import (
    EmittedLabelRecord,
    Mb51MovementRecord,
    Mb51SummaryRecord,
    PtStockRecord,
    RimStockRecord,
    SynapseQueryError,
)
from synapse_reader.demo import DemoCatalog
from synapse_reader.inventory_labels import (
    analyze_sql_contract,
    format_labels_response,
    format_mb51_response,
    format_pt_stock_response,
    format_rim_stock_response,
    validate_calmonth,
    validate_label_number,
    validate_labels_request,
    validate_mb51_mode,
    validate_mb51_request,
    validate_mb51_view_scope,
    validate_movement_type,
    validate_pt_stock_request,
    validate_reservation_id,
    validate_rim_stock_request,
    validate_storage_location,
)


def _error_code(callable_obj, *args, **kwargs) -> str:
    with pytest.raises(SynapseQueryError) as caught:
        callable_obj(*args, **kwargs)
    return caught.value.code


# ---------------------------------------------------------------- validators


@pytest.mark.parametrize("raw,expected", [
    ("all", "all"),
    ("ALL", "all"),
    ("Consumptions", "consumptions"),
    ("receipts", "receipts"),
    ("TRANSFERS", "transfers"),
])
def test_validate_mb51_view_scope_accepts_known_scopes(raw, expected):
    assert validate_mb51_view_scope(raw) == expected


@pytest.mark.parametrize("value", [None, "", " all ", "other", 1, True, b"all", "all\x00", "\u0131ngresos"])
def test_validate_mb51_view_scope_rejects_invalid(value):
    assert _error_code(validate_mb51_view_scope, value) == "invalid_view_scope"


@pytest.mark.parametrize("raw,expected", [
    ("summary", "summary"),
    ("DETAIL", "detail"),
    ("Detail", "detail"),
])
def test_validate_mb51_mode_accepts_known_modes(raw, expected):
    assert validate_mb51_mode(raw) == expected


@pytest.mark.parametrize("value", [None, "", " summary ", "brief", 1, True, "detaily"])
def test_validate_mb51_mode_rejects_invalid(value):
    assert _error_code(validate_mb51_mode, value) == "invalid_mode"


def test_validate_storage_location_none_uppercase_and_rejects_unsafe():
    assert validate_storage_location(None) is None
    assert validate_storage_location("bod-01_Z") == "BOD-01_Z"
    assert validate_storage_location("A" * 16) == "A" * 16
    for value in ["", "A" * 17, "BOD 01", "BOD--1", "BOD;1", "BOD\x00", "BOD\n", 1, True, "bodega\u00f1"]:
        assert _error_code(validate_storage_location, value) == "invalid_storage_location"


def test_validate_movement_type_none_and_uppercase():
    assert validate_movement_type(None) is None
    assert validate_movement_type("101") == "101"
    assert validate_movement_type("m2a") == "M2A"
    for value in ["", "123456789", "101 ", "10-1", "10--1", "101\x00", 101, True]:
        assert _error_code(validate_movement_type, value) == "invalid_movement_type"


def test_validate_reservation_id_none_and_rules():
    assert validate_reservation_id(None) is None
    assert validate_reservation_id("RES-1001_A") == "RES-1001_A"
    for value in ["", "RES--1", "RES 1", "R" * 33, "RES;1", "RES\x00", 1, True]:
        assert _error_code(validate_reservation_id, value) == "invalid_reservation_id"


def test_validate_calmonth_bounds_and_calendar_checks():
    assert validate_calmonth(None) is None
    assert validate_calmonth("202601") == "202601"
    assert validate_calmonth("210012") == "210012"
    assert validate_calmonth("200001") == "200001"
    for value in [
        "",
        "20261",
        "2026011",
        "202613",
        "202600",
        "199912",
        "210101",
        "2026-01",
        "20260\u0661",
        202601,
        True,
    ]:
        assert _error_code(validate_calmonth, value) == "invalid_calmonth"


def test_validate_label_number_none_and_rules():
    assert validate_label_number(None) is None
    assert validate_label_number("LBL-2026-0001.A_B") == "LBL-2026-0001.A_B"
    for value in ["", "LBL--1", "LBL..1", "LBL 1", "LBL;1", "L" * 41, "LBL\x00", 1, True]:
        assert _error_code(validate_label_number, value) == "invalid_label_number"


def test_validate_mb51_request_normalizes_filters_and_requires_bounds():
    filters = validate_mb51_request(
        "ALL",
        "SUMMARY",
        "2026-01-01",
        "2026-01-31",
        "000000000010012345",
        "LOT-1",
        "a060",
        "bod-01",
        "m2a",
        "40001234",
        "RES-1",
        10,
    )
    assert filters["view_scope"] == "all"
    assert filters["mode"] == "summary"
    assert filters["material_id"] == "10012345"
    assert filters["lot"] == "LOT-1"
    assert filters["plant"] == "A060"
    assert filters["storage_location"] == "BOD-01"
    assert filters["movement_type"] == "M2A"
    assert filters["order_number"] == "40001234"
    assert filters["reservation_id"] == "RES-1"
    assert filters["max_rows"] == 10

    unbounded = _error_code(
        validate_mb51_request,
        "all", "summary", "2026-01-01", "2026-02-01",
        None, None, None, None, None, None, None, 50,
    )
    assert unbounded == "unbounded_query"

    no_window = _error_code(
        validate_mb51_request,
        "all", "summary", None, None,
        "10012345", None, None, None, None, None, None, 50,
    )
    assert no_window == "invalid_window"

    assert _error_code(
        validate_mb51_request,
        "all", "detail", "2026-01-01", "2026-02-02",
        "10012345", None, None, None, None, None, None, 50,
    ) == "invalid_window"
    assert _error_code(
        validate_mb51_request,
        "all", "summary", "2026-01-01", "2026-04-02",
        "10012345", None, None, None, None, None, None, 50,
    ) == "invalid_window"
    # Summary allows 90 days and detail allows 31 days.
    assert validate_mb51_request(
        "all", "summary", "2026-01-01", "2026-04-01",
        "10012345", None, None, None, None, None, None, 50,
    )["window_end"] == "2026-04-01"
    assert validate_mb51_request(
        "all", "detail", "2026-01-01", "2026-02-01",
        "10012345", None, None, None, None, None, None, 50,
    )["window_end"] == "2026-02-01"


def test_validate_pt_stock_request_cost_guard_and_snapshot_date():
    filters = validate_pt_stock_request("00010012345", "LOT-1", "a060", "bod-01", "2026-01-15", 20)
    assert filters == {
        "material_id": "10012345",
        "lot": "LOT-1",
        "plant": "A060",
        "storage_location": "BOD-01",
        "snapshot_date": "2026-01-15",
        "max_rows": 20,
    }
    assert validate_pt_stock_request(None, None, "A060", None, None, 50)["plant"] == "A060"
    assert _error_code(validate_pt_stock_request, None, None, None, None, None, 50) == "unbounded_query"
    assert _error_code(validate_pt_stock_request, "1001", None, None, None, "2026-02-30", 50) == "invalid_date"
    assert _error_code(validate_pt_stock_request, "1001", None, None, None, None, 0) == "invalid_limit"


def test_validate_rim_stock_request_cost_guard_and_calmonth():
    filters = validate_rim_stock_request(["00010012345", "10012345"], "a060", "bod-01", "202601", 15)
    assert filters == {
        "material_ids": ("10012345",),
        "plant": "A060",
        "storage_location": "BOD-01",
        "calmonth": "202601",
        "max_rows": 15,
    }
    none_ids = validate_rim_stock_request(None, "A060", None, None, 50)
    assert none_ids["material_ids"] == ()
    assert _error_code(validate_rim_stock_request, None, None, None, None, 50) == "unbounded_query"
    assert _error_code(validate_rim_stock_request, ["1001"], None, None, "202613", 50) == "invalid_calmonth"
    assert _error_code(validate_rim_stock_request, "1001", None, None, None, 101) == "invalid_limit"


def test_validate_label_window_requires_half_open_bounded_window():
    from synapse_reader import inventory_labels

    assert inventory_labels.MAX_LABELS_WINDOW_DAYS == 180
    assert inventory_labels.validate_label_window(
        "2026-01-01", "2026-06-30"
    ) == ("2026-01-01", "2026-06-30")
    assert _error_code(
        inventory_labels.validate_label_window, None, None
    ) == "invalid_window"
    assert _error_code(
        inventory_labels.validate_label_window, "2026-01-01", None
    ) == "invalid_window"
    assert _error_code(
        inventory_labels.validate_label_window, None, "2026-02-01"
    ) == "invalid_window"
    assert _error_code(
        inventory_labels.validate_label_window, "2026-02-01", "2026-01-01"
    ) == "invalid_window"
    assert _error_code(
        inventory_labels.validate_label_window, "2026-01-01", "2026-07-01"
    ) == "invalid_window"


def test_validate_labels_request_cost_guard_and_filters():
    filters = validate_labels_request(
        "LBL-1", "LOT-1", "SAPLOT-1", "00010012345", "WO-1", "a060", 30,
        "2026-01-01", "2026-02-01",
    )
    assert filters == {
        "label_number": "LBL-1",
        "lot": "LOT-1",
        "sap_lot": "SAPLOT-1",
        "material_id": "10012345",
        "work_order": "WO-1",
        "plant": "A060",
        "max_rows": 30,
        "window_start": "2026-01-01",
        "window_end": "2026-02-01",
    }
    assert validate_labels_request(
        None, None, None, None, "WO-2", None, 50, "2026-01-01", "2026-02-01"
    )["work_order"] == "WO-2"
    assert _error_code(
        validate_labels_request, None, None, None, None, None, None, 50
    ) == "unbounded_query"
    assert _error_code(
        validate_labels_request,
        None, None, None, None, None, None, 50, "2026-01-01", "2026-02-01",
    ) == "unbounded_query"
    assert _error_code(
        validate_labels_request, "LBL-1", None, None, None, None, None, 50
    ) == "invalid_window"
    assert _error_code(
        validate_labels_request,
        "LBL-1", None, None, None, None, None, 50, "2026-01-01", None,
    ) == "invalid_window"
    assert _error_code(
        validate_labels_request,
        "LBL-1", None, None, None, None, None, 50, "2026-02-01", "2026-01-01",
    ) == "invalid_window"
    assert _error_code(
        validate_labels_request,
        "LBL-1", None, None, None, None, None, 50, "2026-01-01", "2026-07-01",
    ) == "invalid_window"
    assert _error_code(
        validate_labels_request, "LBL--1", None, None, None, None, None, 50
    ) == "invalid_label_number"
    assert _error_code(
        validate_labels_request, None, None, None, None, "WO;1", None, 50
    ) == "invalid_order_number"


# ---------------------------------------------------------------- formatters


def test_format_mb51_response_groups_by_movement_and_uom_without_cross_uom_sum():
    summary_records = (
        Mb51SummaryRecord(
            material_id="10012345",
            plant="A060",
            movement_type="101",
            base_uom="KG",
            movement_count=2,
            total_base_quantity=100.0,
            total_local_amount=1000.0,
        ),
        Mb51SummaryRecord(
            material_id="10012345",
            plant="A060",
            movement_type="101",
            base_uom="UN",
            movement_count=1,
            total_base_quantity=5.0,
            total_local_amount=50.0,
        ),
    )
    payload = format_mb51_response(
        mode="summary",
        view_scope="all",
        window_start="2026-01-01",
        window_end="2026-02-01",
        filters={"plant": "A060"},
        summary_records=summary_records,
        detail_records=(),
        truncated=False,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["mode"] == "summary"
    assert payload["view_scope"] == "all"
    assert payload["truncated"] is False
    assert payload["filters"] == {"plant": "A060"}
    assert payload["summary_by_movement_type"]["101"]["KG"]["count"] == 2
    assert payload["summary_by_movement_type"]["101"]["KG"]["total_base_quantity"] == 100.0
    assert payload["summary_by_movement_type"]["101"]["UN"]["total_base_quantity"] == 5.0
    assert "id_usuario" not in json.dumps(payload)
    assert payload["warning"]


def test_format_mb51_response_detail_preserves_truncation_and_empty_evidence():
    movement = Mb51MovementRecord(
        document_id="50000001",
        movement_type="261",
        material_id="10012345",
        base_quantity=-50.0,
        base_uom="KG",
        local_amount=-500.0,
    )
    payload = format_mb51_response(
        mode="detail",
        view_scope="consumptions",
        window_start="2026-01-01",
        window_end="2026-02-01",
        filters={},
        summary_records=(),
        detail_records=(movement,),
        truncated=True,
        demo=False,
    )
    assert payload["status"] == "ok"
    assert payload["truncated"] is True
    assert payload["detail_records"][0]["document_id"] == "50000001"
    assert "results_truncated" in payload["findings"]
    assert payload["summary_by_movement_type"]["261"]["KG"]["total_base_quantity"] == -50.0

    empty = format_mb51_response(
        mode="detail",
        view_scope="all",
        window_start="2026-01-01",
        window_end="2026-02-01",
        filters={},
        summary_records=(),
        detail_records=(),
        truncated=False,
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert "No matching evidence" in empty["warning"]


def test_format_pt_stock_mixed_uom_is_fail_closed():
    records = (
        PtStockRecord(
            material_id="10012345",
            lot="LOT-1",
            base_uom="KG",
            total_stock=100.0,
            free_stock=80.0,
            inspection_stock=0.0,
            transit_stock=0.0,
            blocked_stock=20.0,
            total_cases=10.0,
            blocked_cases=2.0,
            inspection_cases=0.0,
            transit_cases=0.0,
        ),
        PtStockRecord(
            material_id="10012345",
            lot="LOT-2",
            base_uom="UN",
            total_stock=5.0,
            free_stock=5.0,
            total_cases=5.0,
        ),
    )
    payload = format_pt_stock_response(
        filters={"material_id": "10012345"},
        records=records,
        truncated=True,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["truncated"] is True
    assert payload["mixed_uom"] is True
    assert payload["total_stock"] is None
    assert payload["free_stock"] is None
    assert payload["totals_by_uom"]["KG"]["total_stock"] == 100.0
    assert payload["totals_by_uom"]["UN"]["total_stock"] == 5.0
    assert "mixed_base_uom" in payload["findings"]
    assert "blocked_stock_present" in payload["findings"]
    assert "results_truncated" in payload["findings"]


def test_format_pt_stock_preserves_none_vs_measured_zero():
    empty = format_pt_stock_response(filters={}, records=(), truncated=False, demo=True)
    assert empty["status"] == "no_matching_evidence"
    assert empty["total_stock"] is None
    assert empty["total_cases"] is None
    assert empty["mixed_uom"] is False

    measured_zero = format_pt_stock_response(
        filters={},
        records=(PtStockRecord(material_id="1", base_uom="KG", total_stock=0.0, total_cases=0.0),),
        truncated=False,
        demo=True,
    )
    assert measured_zero["status"] == "ok"
    assert measured_zero["total_stock"] == 0.0
    assert measured_zero["total_cases"] == 0.0
    assert "blocked_stock_present" not in measured_zero["findings"]
    assert "inspection_stock_present" not in measured_zero["findings"]

    flagged = format_pt_stock_response(
        filters={},
        records=(
            PtStockRecord(
                material_id="1",
                base_uom="KG",
                inspection_stock=4.0,
                inspection_cases=1.0,
            ),
        ),
        truncated=False,
        demo=True,
    )
    assert "inspection_stock_present" in flagged["findings"]
    assert flagged["inspection_stock"] == 4.0
    assert flagged["inspection_cases"] == 1.0


def test_format_rim_stock_blank_uom_suppressed_and_mixed_uom_fail_closed():
    records = (
        RimStockRecord(
            plant="A060",
            calmonth="202601",
            storage_location="BOD-01",
            material_id="10012345",
            description="Frozen Fillet",
            base_uom="KG",
            free_stock=900.0,
            transit_stock=50.0,
        ),
        RimStockRecord(
            plant="A060",
            calmonth="202601",
            storage_location="BOD-02",
            material_id="10012345",
            description="Frozen Fillet",
            base_uom="kg",
            free_stock=300.0,
            transit_stock=10.0,
        ),
        RimStockRecord(
            plant="A060",
            calmonth="202601",
            storage_location="BOD-03",
            material_id="10012345",
            description="Frozen Fillet",
            base_uom="   ",
            free_stock=999.0,
            transit_stock=999.0,
        ),
        RimStockRecord(
            plant="A060",
            calmonth="202601",
            storage_location="BOD-01",
            material_id="10099999",
            description="Smoked Portions",
            base_uom="KG",
            free_stock=40.0,
            transit_stock=0.0,
        ),
        RimStockRecord(
            plant="A060",
            calmonth="202601",
            storage_location="BOD-01",
            material_id="10099999",
            description="Smoked Portions",
            base_uom="UN",
            free_stock=5.0,
            transit_stock=0.0,
        ),
    )
    payload = format_rim_stock_response(
        filters={"plant": "A060"},
        records=records,
        truncated=False,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["truncated"] is False
    by_material = {item["material_id"]: item for item in payload["materials"]}
    clean = by_material["10012345"]
    assert clean["unit_conflict"] is False
    assert clean["base_uom"] == "KG"
    assert clean["free_stock"] == 1200.0
    assert clean["transit_stock"] == 60.0
    assert clean["row_count"] == 3
    conflict = by_material["10099999"]
    assert conflict["unit_conflict"] is True
    assert conflict["base_uom"] is None
    assert conflict["free_stock"] is None
    assert conflict["transit_stock"] is None
    assert "mixed_base_uom" in payload["findings"]

    truncated = format_rim_stock_response(
        filters={}, records=(records[0],), truncated=True, demo=True
    )
    assert "results_truncated" in truncated["findings"]


def test_format_labels_response_summaries_certifications_restrictions_and_missing_weight():
    records = (
        EmittedLabelRecord(
            label_number="LBL-1",
            plant="A060",
            status="EMITTED",
            material_id="10012345",
            net_weight_kg=10.0,
            traceable_lot="LOT-1",
            sap_lot="SAP-1",
            cert_global_gap="GGN-1",
            cert_asc="ASC-1",
            cert_bap="BAP-1",
            restrictions=("RESTRICTED",),
            work_order="40001234",
            shipping_status="PENDING",
            eligible_markets=("Chile", "EE.UU."),
        ),
        EmittedLabelRecord(
            label_number="LBL-2",
            plant="A060",
            status="EMITTED",
            material_id="10099999",
            net_weight_kg=None,
            traceable_lot="LOT-2",
            sap_lot="SAP-2",
            cert_global_gap="GGN-2",
            cert_asc=None,
            cert_bap="BAP-2",
            restrictions=(),
            work_order="40005678",
            shipping_status="SHIPPED",
            eligible_markets=("Japón", "Chile"),
        ),
        EmittedLabelRecord(
            label_number="LBL-3",
            plant="A061",
            status="VOID",
            material_id="10012345",
            net_weight_kg=5.0,
            cert_global_gap=None,
            cert_asc=None,
            cert_bap=None,
            restrictions=("QUARANTINE", "COLD"),
            work_order="40007890",
            shipping_status=None,
            eligible_markets=(),
        ),
    )
    payload = format_labels_response(
        filters={"plant": "A060"},
        records=records,
        truncated=True,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["truncated"] is True
    assert payload["total_labels"] == 3
    assert payload["total_net_weight_kg"] == 15.0
    assert payload["summary_by_status"]["EMITTED"]["count"] == 2
    assert payload["summary_by_status"]["VOID"]["count"] == 1
    assert payload["summary_by_shipping_status"]["PENDING"]["count"] == 1
    assert payload["summary_by_shipping_status"]["SHIPPED"]["count"] == 1
    assert payload["summary_by_shipping_status"]["unknown"]["count"] == 1
    assert payload["certifications_present"] == {"global_gap": 2, "asc": 1, "bap": 2}
    assert payload["restrictions_present"] == 2
    assert payload["eligible_markets"] == ["Chile", "EE.UU.", "Japón"]
    assert payload["records"][0]["eligible_markets"] == ["Chile", "EE.UU."] or payload["records"][0]["eligible_markets"] == ("Chile", "EE.UU.")
    assert "restrictions_present" in payload["findings"]
    assert "missing_net_weight" in payload["findings"]
    assert "results_truncated" in payload["findings"]

    no_weights = format_labels_response(
        filters={},
        records=(EmittedLabelRecord(label_number="LBL-4", status="EMITTED"),),
        truncated=False,
        demo=False,
    )
    assert no_weights["total_net_weight_kg"] is None
    assert "missing_net_weight" in no_weights["findings"]

    empty = format_labels_response(filters={}, records=(), truncated=False, demo=False)
    assert empty["status"] == "no_matching_evidence"


# -------------------------------------------------------- SQL contract guard


GOOD_SQL = (
    "SELECT TOP (10) m.material_id\n"
    "FROM [IND].[vMB51] m\n"
    "WHERE m.posting_date >= '2026-01-01' AND m.movement_type = '101'\n"
    "GROUP BY m.material_id"
)


def test_analyze_sql_contract_clean_query_reports_metadata_and_hash():
    payload = analyze_sql_contract(GOOD_SQL)
    assert payload["status"] == "ok"
    assert payload["read_only_safe"] is True
    assert payload["serverless_safe"] is True
    assert payload["sql_length"] == len(GOOD_SQL)
    assert payload["sql_sha256"] == hashlib.sha256(GOOD_SQL.encode("utf-8")).hexdigest()
    assert payload["sha256_matches"] is None
    assert payload["referenced_objects"] == ["IND.vMB51"]
    assert payload["findings"] == []
    assert payload["warning"]

    expected = hashlib.sha256(GOOD_SQL.encode("utf-8")).hexdigest().upper()
    matched = analyze_sql_contract(GOOD_SQL, expected_sha256=expected)
    assert matched["sha256_matches"] is True
    drift = analyze_sql_contract(GOOD_SQL, expected_sha256="0" * 64)
    assert drift["sha256_matches"] is False
    assert "sha256_drift" in drift["findings"]
    assert _error_code(analyze_sql_contract, GOOD_SQL, expected_sha256="xyz") == "invalid_expected_sha256"


def test_analyze_sql_contract_rejects_dml_multi_statement_and_pii():
    dml = analyze_sql_contract("DELETE FROM IND.vMB51 WHERE material_id = '1'")
    assert dml["read_only_safe"] is False
    assert "forbidden_write_or_exec_statement" in dml["findings"]

    exec_call = analyze_sql_contract("SELECT TOP (1) x FROM IND.vMB51 WHERE material_id = '1'; DROP TABLE IND.vMB51")
    assert exec_call["read_only_safe"] is False
    assert "multiple_statements" in exec_call["findings"]
    assert "forbidden_write_or_exec_statement" in exec_call["findings"]

    pii = analyze_sql_contract(
        "SELECT TOP (5) id_usuario, [Nombre_Usuario], Usuario FROM IND.vMB51 WHERE material_id = '1'"
    )
    assert "forbidden_pii_column" in pii["findings"]
    assert pii["serverless_safe"] is False


def test_analyze_sql_contract_ignores_keywords_inside_comments_and_string_literals():
    sql = (
        "-- DROP TABLE IND.vMB51; DELETE FROM IND.vMB51 id_usuario LIKE ESCAPE\n"
        "SELECT TOP (5) material_id FROM IND.vMB51\n"
        "/* INSERT INTO x; EXEC sp_who; Usuario; LIKE 'x' ESCAPE '\\' */\n"
        "WHERE note = 'DELETE FROM IND.vMB51; DROP TABLE x id_usuario LIKE ''y'' ESCAPE ''z'''"
    )
    payload = analyze_sql_contract(sql)
    assert payload["read_only_safe"] is True
    assert payload["findings"] == []
    assert payload["referenced_objects"] == ["IND.vMB51"]


def test_analyze_sql_contract_hygiene_findings():
    star = analyze_sql_contract("SELECT * FROM IND.vMB51 WHERE material_id = '1'")
    assert "select_star_warning" in star["findings"]
    assert "missing_row_cap_or_group_by" in star["findings"]

    no_where = analyze_sql_contract("SELECT TOP (5) material_id FROM IND.vMB51")
    assert "missing_where_clause" in no_where["findings"]

    grouped = analyze_sql_contract(
        "SELECT material_id, COUNT(*) AS c FROM IND.vMB51 WHERE material_id = '1' GROUP BY material_id"
    )
    assert "missing_row_cap_or_group_by" not in grouped["findings"]
    assert "select_star_warning" not in grouped["findings"]

    fetched = analyze_sql_contract(
        "SELECT material_id FROM IND.vMB51 WHERE material_id = '1' "
        "ORDER BY material_id OFFSET 0 ROWS FETCH NEXT 5 ROWS ONLY"
    )
    assert "missing_row_cap_or_group_by" not in fetched["findings"]

    escape = analyze_sql_contract(
        "SELECT TOP (5) material_id FROM IND.vMB51 WHERE material_text LIKE 'A%' ESCAPE '\\'"
    )
    assert "forbidden_like_escape" in escape["findings"]
    assert escape["serverless_safe"] is False
    assert escape["read_only_safe"] is True


@pytest.mark.parametrize("value", [None, "", "   ", 123, b"SELECT 1", "SELECT\x001"])
def test_analyze_sql_contract_rejects_invalid_sql_text(value):
    assert _error_code(analyze_sql_contract, value) == "invalid_sql_text"


def test_analyze_sql_contract_rejects_oversized_sql_text():
    assert _error_code(analyze_sql_contract, "A" * 100001) == "invalid_sql_text"


# ------------------------------------------------------------ demo fixtures


def test_demo_mb51_window_half_open_and_filters_truncation():
    demo = DemoCatalog()
    rows, truncated = demo.fetch_mb51_detail(
        view_scope="all", plant="A060",
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=50,
    )
    assert truncated is False
    dates = [row.posting_date for row in rows]
    assert "2026-02-01" not in dates
    assert dates == sorted(dates, reverse=True)

    excluded, _ = demo.fetch_mb51_detail(
        view_scope="all", plant="A060",
        window_start="2026-02-01",
        window_end="2026-02-02",
        max_rows=50,
    )
    assert all(row.posting_date == "2026-02-01" for row in excluded)

    consumptions, _ = demo.fetch_mb51_detail(
        view_scope="consumptions", plant="A060",
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=50,
    )
    assert consumptions
    assert all(row.movement_type in {"201", "221", "231", "261", "262"} for row in consumptions)

    filtered, _ = demo.fetch_mb51_detail(
        view_scope="all", plant="A060",
        window_start="2026-01-01",
        window_end="2026-02-01",
        material_id="00010012345",
        storage_location="bod-01",
        reservation_id="RES-1001",
        max_rows=50,
    )
    assert filtered
    assert all(row.material_id == "10012345" and row.plant == "A060" for row in filtered)
    assert all(row.storage_location == "BOD-01" for row in filtered)
    assert all(row.reservation_id == "RES-1001" for row in filtered)

    limited, truncated = demo.fetch_mb51_detail(
        view_scope="all", plant="A060",
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=1,
    )
    assert len(limited) == 1 and truncated is True

    summary, summary_truncated = demo.fetch_mb51_summary(
        view_scope="all", plant="A060",
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=50,
    )
    assert summary_truncated is False
    assert sum(item.movement_count for item in summary) == len(
        demo.fetch_mb51_detail(
            view_scope="all", plant="A060",
            window_start="2026-01-01",
            window_end="2026-02-01",
            max_rows=50,
        )[0]
    )
    summary_limited, limited_flag = demo.fetch_mb51_summary(
        view_scope="all", plant="A060",
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=1,
    )
    assert len(summary_limited) == 1 and limited_flag is True


def test_demo_pt_rim_and_labels_filters_and_truncation():
    demo = DemoCatalog()
    pt_rows, pt_truncated = demo.fetch_pt_stock(
        material_id="00010012345", lot="LOT-2026-001", plant="a060",
        storage_location="bod-01", snapshot_date="2026-01-15", max_rows=50,
    )
    assert pt_truncated is False
    assert pt_rows and pt_rows[0].material_id == "10012345"
    assert all(row.snapshot_date == "2026-01-15" for row in pt_rows)
    missing, _ = demo.fetch_pt_stock(
        material_id="10000000", max_rows=50
    )
    assert missing == ()

    all_pt, _ = demo.fetch_pt_stock(plant="A060", max_rows=50)
    limited_pt, pt_flag = demo.fetch_pt_stock(plant="A060", max_rows=1)
    assert len(all_pt) > 1
    assert len(limited_pt) == 1 and pt_flag is True

    rim_rows, rim_truncated = demo.fetch_rim_stock(
        material_ids=["00010012345"], plant="a060", storage_location="bod-01",
        calmonth="202601", max_rows=50,
    )
    assert rim_truncated is False
    assert rim_rows
    assert all(row.material_id == "10012345" and row.calmonth == "202601" for row in rim_rows)
    all_rim, _ = demo.fetch_rim_stock(plant="A060", calmonth="202601", max_rows=50)
    limited_rim, rim_flag = demo.fetch_rim_stock(plant="A060", calmonth="202601", max_rows=1)
    assert len(all_rim) > 1
    assert len(limited_rim) == 1 and rim_flag is True

    labels, label_truncated = demo.fetch_emitted_labels(
        label_number="LBL-2026-0001", max_rows=50,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert label_truncated is False
    assert len(labels) == 1 and labels[0].label_number == "LBL-2026-0001"
    by_lot, _ = demo.fetch_emitted_labels(
        lot="LOT-2026-001", max_rows=50,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert by_lot and all(row.traceable_lot == "LOT-2026-001" for row in by_lot)
    by_sap, _ = demo.fetch_emitted_labels(
        sap_lot="LOT-2026-002", max_rows=50,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert by_sap and all(row.sap_lot == "LOT-2026-002" for row in by_sap)
    by_work, _ = demo.fetch_emitted_labels(
        work_order="40001234", max_rows=50,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert by_work and all(row.work_order == "40001234" for row in by_work)
    by_plant, _ = demo.fetch_emitted_labels(
        material_id="10012345", plant="A060", max_rows=50,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert by_plant and all(row.plant == "A060" for row in by_plant)
    all_labels, _ = demo.fetch_emitted_labels(
        material_id="10012345", max_rows=50,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    limited_labels, label_flag = demo.fetch_emitted_labels(
        material_id="10012345", max_rows=1,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert len(all_labels) > 1
    assert len(limited_labels) == 1 and label_flag is True
    none_labels, _ = demo.fetch_emitted_labels(
        material_id="10000000", max_rows=50,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert none_labels == ()
    assert _error_code(
        demo.fetch_mb51_detail,
        view_scope="all", plant="A060",
        window_start="2026-01-01",
        window_end="2026-04-02",
        max_rows=50,
    ) in {"invalid_window"}


def test_demo_emitted_labels_window_is_required_and_half_open():
    demo = DemoCatalog()
    end_excluded, _ = demo.fetch_emitted_labels(
        material_id="10012345",
        window_start="2026-01-03",
        window_end="2026-01-08",
    )
    assert [row.label_number for row in end_excluded] == ["LBL-2026-0001"]
    start_included, _ = demo.fetch_emitted_labels(
        material_id="10012345",
        window_start="2026-01-08",
        window_end="2026-01-09",
    )
    assert [row.label_number for row in start_included] == ["LBL-2026-0003"]
    assert _error_code(
        demo.fetch_emitted_labels, material_id="10012345"
    ) == "invalid_window"


def test_pt_unknown_units_are_not_stock_in_known_units():
    rows = [PtStockRecord(base_uom=u, total_stock=n, free_stock=n, blocked_stock=n,
                          inspection_stock=n, transit_stock=n)
            for u, n in [(" kg ", 2), (" ", 100), (None, 50)]]
    result = format_pt_stock_response(filters={}, records=rows, truncated=False, demo=True)
    assert result["missing_uom_rows"] == 2
    assert "missing_base_uom" in result["findings"]
    for field in ("total_stock", "free_stock", "blocked_stock", "inspection_stock", "transit_stock"):
        assert result[field] == result["totals_by_uom"]["KG"][field] == 2


def test_rim_conflicts_are_local_to_plant_and_month():
    rows = [RimStockRecord(material_id="42", plant=p, calmonth=m, base_uom=u, free_stock=3)
            for p, m, u in [("A", "202601", "KG"), ("A", "202601", "EA"),
                            ("B", "202601", "EA"), ("A", "202602", "KG")]]
    result = format_rim_stock_response(filters={}, records=rows, truncated=False, demo=True)
    assert {(r["plant"], r["calmonth"]): (r["free_stock"], r["unit_conflict"])
            for r in result["materials"]} == {
        ("A", "202601"): (None, True), ("B", "202601"): (3, False), ("A", "202602"): (3, False)
    }


@pytest.mark.parametrize("sql", [
    "SELECT TOP (5) material_id FROM IND.vMB51 WHERE note = 'unterminated",
    'SELECT TOP (5) "material_id FROM IND.vMB51 WHERE material_id = \'1\'',
    "SELECT TOP (5) [material_id FROM IND.vMB51 WHERE material_id = '1'",
    "SELECT TOP (5) material_id FROM IND.vMB51 WHERE material_id = '1' /* unterminated",
    "SELECT TOP (5) material_id FROM IND.vMB51 WHERE material_id = '1' /* outer /* inner */",
])
def test_analyze_sql_contract_fails_closed_on_unterminated_tokens(sql):
    payload = analyze_sql_contract(sql)
    assert payload["read_only_safe"] is False
    assert payload["serverless_safe"] is False
    assert "unterminated_sql_token" in payload["findings"]
    assert payload["output_columns"] == []


def test_analyze_sql_contract_bracketed_keywords_are_identifiers():
    sql = (
        "SELECT TOP (5) [Delete], [Update], [SELECT], [Insert] "
        "FROM IND.vMB51 WHERE material_id = '1'"
    )
    payload = analyze_sql_contract(sql)
    assert payload["read_only_safe"] is True
    assert payload["serverless_safe"] is True
    assert "forbidden_write_or_exec_statement" not in payload["findings"]
    assert payload["output_columns"] == ["Delete", "Update", "SELECT", "Insert"]


def test_analyze_sql_contract_reports_output_columns():
    sql = (
        "SELECT TOP (5) m.material_id, m.lot AS lote, COUNT(*) cajas, "
        "SUM(m.kg) AS [Peso Real] FROM IND.vMB51 m "
        "WHERE m.material_id = '1' GROUP BY m.material_id, m.lot"
    )
    payload = analyze_sql_contract(sql)
    assert payload["output_columns"] == ["material_id", "lote", "cajas", "Peso Real"]


def test_analyze_sql_contract_output_columns_omits_wildcards_and_unknowns():
    star = analyze_sql_contract(
        "SELECT * FROM IND.vMB51 WHERE material_id = '1'"
    )
    assert star["output_columns"] == []
    mixed = analyze_sql_contract(
        "SELECT t.*, material_id FROM IND.vMB51 t WHERE material_id = '1'"
    )
    assert mixed["output_columns"] == ["material_id"]
    expr = analyze_sql_contract(
        "SELECT COUNT(*), a + b FROM IND.vMB51 WHERE material_id = '1'"
    )
    assert expr["output_columns"] == []


def test_analyze_sql_contract_uses_shared_sha256_helper():
    from synapse_reader.catalog import sql_sha256

    assert analyze_sql_contract(GOOD_SQL)["sql_sha256"] == sql_sha256(GOOD_SQL)


@pytest.mark.parametrize("sql", ["SELECT 1 SELECT 2", "SELECT 1 WITH q AS (SELECT 2) SELECT 3",
                                 "SELECT 1; x", "SELECT 1;;"])
def test_statement_boundaries(sql):
    result = analyze_sql_contract(sql)
    assert "multiple_statements" in result["findings"]
    assert not result["read_only_safe"] and not result["serverless_safe"]


@pytest.mark.parametrize("sql", ["SELECT 1; -- trailing", "WITH q AS (SELECT 1 AS n) SELECT n FROM q",
                                 "SELECT 1 UNION ALL SELECT 2 INTERSECT SELECT 3 EXCEPT SELECT 4"])
def test_single_statement(sql):
    assert analyze_sql_contract(sql)["read_only_safe"]


@pytest.mark.parametrize("projection", ["*", "DISTINCT *", "TOP (1) *", "TOP 10 *", "a.*",
                                         "t.col, a.*", "COUNT(*)", "a * b", "TOP (1) a * b"])
def test_projection_wildcards(projection):
    result = analyze_sql_contract(f"SELECT {projection} FROM IND.t a")
    assert ("select_star_warning" in result["findings"]) == projection.endswith("*")


@pytest.mark.parametrize("method,end", [("detail", "2026-02-02"), ("summary", "2026-04-02")])
def test_demo_window_cap(method, end):
    with pytest.raises(SynapseQueryError):
        getattr(DemoCatalog(), "fetch_mb51_" + method)(
            view_scope="all", window_start="2026-01-01", window_end=end, plant="A060")


def test_demo_purchase_order_is_not_production_order():
    rows, _ = DemoCatalog().fetch_mb51_detail(view_scope="all", window_start="2026-01-01",
                                              window_end="2026-02-01", order_number="PO-1001")
    assert not rows


def test_demo_latest_plant_month_before_material_filter():
    rows, _ = DemoCatalog().fetch_rim_stock(material_ids=["10012345", "10099999"])
    assert {(r.plant, r.calmonth) for r in rows} == {("A060", "202602"), ("A061", "202601")}


@pytest.mark.parametrize(
    "keyword",
    [
        "OPENROWSET",
        "OPENQUERY",
        "OPENDATASOURCE",
        "DENY",
        "DBCC",
        "BACKUP",
        "RESTORE",
        "WAITFOR",
    ],
)
def test_analyze_sql_contract_rejects_extended_forbidden_keywords(keyword):
    sql = (
        f"SELECT TOP (5) material_id FROM IND.vMB51 "
        f"WHERE material_id = '1' AND {keyword} x"
    )
    payload = analyze_sql_contract(sql)
    assert payload["read_only_safe"] is False
    assert payload["serverless_safe"] is False
    assert "forbidden_write_or_exec_statement" in payload["findings"]


def test_analyze_sql_contract_ignores_extended_keywords_in_comments_and_literals():
    sql = (
        "-- OPENROWSET DBCC BACKUP RESTORE WAITFOR\n"
        "SELECT TOP (5) material_id FROM IND.vMB51\n"
        "/* OPENQUERY OPENDATASOURCE DENY DBCC */\n"
        "WHERE note = 'OPENROWSET DBCC BACKUP WAITFOR'"
    )
    payload = analyze_sql_contract(sql)
    assert payload["read_only_safe"] is True
    assert payload["serverless_safe"] is True
    assert payload["findings"] == []


@pytest.mark.parametrize(
    "source",
    [
        "db..table",
        "db..table t JOIN db..b ON 1 = 1",
        "srv.db.IND.t",
        "IND.a, dbo.b",
    ],
)
def test_analyze_sql_contract_rejects_malformed_or_disallowed_table_chains(source):
    payload = analyze_sql_contract(
        f"SELECT TOP (5) material_id FROM {source} WHERE material_id = '1'"
    )
    assert "non_allowed_schema_reference" in payload["findings"]
    assert payload["serverless_safe"] is False


def test_analyze_sql_contract_allows_comma_separated_allowed_schemas():
    payload = analyze_sql_contract(
        "SELECT TOP (5) a.material_id FROM IND.a a, IND.b b "
        "WHERE a.material_id = '1'"
    )
    assert "non_allowed_schema_reference" not in payload["findings"]
    assert payload["read_only_safe"] is True
    assert payload["serverless_safe"] is True


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM IND.vMB51 WHERE material_id = '1'",
        "SELECT TOP (5) material_id FROM IND.vMB51",
        "SELECT material_id FROM IND.vMB51 WHERE material_id = '1'",
    ],
)
def test_analyze_sql_contract_serverless_requires_where_cap_and_no_star(sql):
    payload = analyze_sql_contract(sql)
    assert payload["read_only_safe"] is True
    assert payload["serverless_safe"] is False

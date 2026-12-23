"""Behavioral tests for the pure S1 master/order/trace domain and demo source."""

from __future__ import annotations

from datetime import date

import pytest

from synapse_reader.contracts import (
    HarvestF5Record,
    LotAccountingRecord,
    MaterialMasterRecord,
    Oh08SummaryRecord,
    OrderStatusRecord,
    PlanComplianceRecord,
    PtLotSummaryRecord,
    SynapseQueryError,
)
from synapse_reader.demo import DemoCatalog
from synapse_reader.master_trace import (
    MAX_LOT_WINDOW_DAYS,
    format_lot_trace_response,
    format_material_master_response,
    format_order_status_response,
    format_product_360_response,
    normalize_sap_material_id,
    pad_sap_material_id,
    validate_date_window,
    validate_iso_date,
    validate_lot_code,
    validate_lot_trace_request,
    validate_material_ids,
    validate_max_rows,
    validate_order_number,
    validate_order_status_request,
    validate_plant_code,
    validate_pt_lot_summary_request,
    validate_strict_bool,
)


def _error_code(callable_obj, *args, **kwargs) -> str:
    with pytest.raises(SynapseQueryError) as caught:
        callable_obj(*args, **kwargs)
    return caught.value.code


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("10012345", "10012345"),
        ("000000000010012345", "10012345"),
        (" 000123 ", "123"),
        ("000000000000000001", "1"),
    ],
)
def test_normalize_sap_material_id_canonicalizes_numeric_strings(raw, canonical):
    assert normalize_sap_material_id(raw) == canonical


@pytest.mark.parametrize(
    "raw",
    [
        None,
        True,
        False,
        10012345,
        10012345.0,
        "",
        "   ",
        "abc",
        "0000",
        "0",
        "123 456",
        "123\n456",
        "123;DROP",
        "-123",
        "١٢٣",
        "１２３",
        "1" * 19,
    ],
)
def test_normalize_sap_material_id_rejects_invalid_values(raw):
    assert _error_code(normalize_sap_material_id, raw) == "invalid_material_id"


def test_pad_sap_material_id_zero_pads_to_eighteen_characters():
    padded = pad_sap_material_id("10012345")
    assert padded == "000000000010012345"
    assert len(padded) == 18
    assert pad_sap_material_id(padded) == padded
    assert _error_code(pad_sap_material_id, "0000") == "invalid_material_id"


def test_validate_material_ids_accepts_single_string_and_deduplicates_lists():
    assert validate_material_ids("10012345") == ("10012345",)
    assert validate_material_ids("000000000010012345") == ("10012345",)
    assert validate_material_ids(
        ["10012345", "0000010012345", "10099999"]
    ) == ("10012345", "10099999")
    assert validate_material_ids(("10099999", "10012345")) == (
        "10099999",
        "10012345",
    )


def test_validate_material_ids_enforces_item_count_and_shape():
    assert len(validate_material_ids([str(i) for i in range(1, 37)])) == 36
    cases = [
        None,
        [],
        [""],
        [1],
        [True],
        {"10012345": 1},
        {"10012345"},
        "abc",
        "0000",
        [str(i) for i in range(1, 38)],
        [str(i) for i in range(1, 37)] + ["1"],
    ]
    for raw in cases:
        assert _error_code(validate_material_ids, raw) == "invalid_material_id"


def test_validate_iso_date_accepts_only_strict_ascii_calendar_dates():
    assert validate_iso_date("2026-01-31", "window_start") == date(2026, 1, 31)
    for raw in [
        None,
        True,
        20260131,
        date(2026, 1, 31),
        "2026-2-01",
        "20260101",
        "2026-02-30",
        "２０２６-01-01",
        "2026-01-01\n",
    ]:
        assert _error_code(validate_iso_date, raw, "window_start") == "invalid_date"


def test_validate_date_window_defaults_halves_and_bounds():
    assert validate_date_window(None, None, max_days=90) == (None, None)
    assert validate_date_window(
        None,
        None,
        max_days=90,
        default_days=7,
        reference_date=date(2026, 3, 10),
    ) == ("2026-03-03", "2026-03-11")
    assert validate_date_window(
        "2026-01-01", "2026-04-01", max_days=90
    ) == ("2026-01-01", "2026-04-01")

    with pytest.raises(SynapseQueryError) as half:
        validate_date_window("2026-01-01", None, max_days=90)
    assert half.value.code == "invalid_window"
    assert str(half.value) == (
        "Both window_start and window_end are required when filtering by date"
    )
    assert _error_code(validate_date_window, None, "2026-01-01", max_days=90) == (
        "invalid_window"
    )
    assert _error_code(
        validate_date_window, "2026-01-02", "2026-01-02", max_days=90
    ) == "invalid_window"
    assert _error_code(
        validate_date_window, "2026-01-03", "2026-01-02", max_days=90
    ) == "invalid_window"
    assert _error_code(
        validate_date_window, "2026-01-01", "2026-04-02", max_days=90
    ) == "invalid_window"
    assert _error_code(
        validate_date_window, "2026-02-30", "2026-03-01", max_days=90
    ) == "invalid_date"


def test_validate_order_number_rules():
    assert validate_order_number(None) is None
    assert validate_order_number("40001234") == "40001234"
    assert validate_order_number("ORD-2026_A") == "ORD-2026_A"
    assert validate_order_number("A" * 32) == "A" * 32
    for raw in [True, 40001234, "", "A" * 33, "--", "A--B", "ORD 1", "ORD\n1", "ORD;", "Ó"]:
        assert _error_code(validate_order_number, raw) == "invalid_order_number"


def test_validate_plant_code_rules():
    assert validate_plant_code(None) is None
    assert validate_plant_code("a060") == "A060"
    assert validate_plant_code("A" * 16) == "A" * 16
    for raw in [True, 60, "", "A" * 17, "A-060", "A060 ", "MÜNCHEN", "A\x00"]:
        assert _error_code(validate_plant_code, raw) == "invalid_plant"


def test_validate_lot_code_rules():
    assert validate_lot_code("LOT-2026-001") == "LOT-2026-001"
    assert validate_lot_code("LOT_.1") == "LOT_.1"
    assert validate_lot_code("L" * 40) == "L" * 40
    for raw in [None, True, 1, "", "L" * 41, "--", "..", "LOT--1", "LOT..1", "LOT 1", "LOT\n1", "LÓT"]:
        assert _error_code(validate_lot_code, raw) == "invalid_lot"


def test_validate_max_rows_rules():
    assert validate_max_rows(1) == 1
    assert validate_max_rows(100) == 100
    assert validate_max_rows(5, limit=5) == 5
    for raw in [0, -1, 101, 6, True, False, "10", 10.0, None]:
        assert _error_code(validate_max_rows, raw, limit=5 if raw == 6 else 100) == (
            "invalid_limit"
        )


def test_validate_strict_bool_rules():
    assert validate_strict_bool(True, "include_oh08") is True
    assert validate_strict_bool(False, "include_oh08") is False
    for raw in [1, 0, "true", "false", None]:
        assert _error_code(validate_strict_bool, raw, "include_oh08") == (
            "invalid_include_oh08"
        )


def test_lot_trace_request_requires_bounded_window_and_canonicalizes():
    assert MAX_LOT_WINDOW_DAYS == 180
    request = validate_lot_trace_request(
        "LOT-2026-001", "2026-01-01", "2026-06-30", True, 25
    )
    assert request == {
        "lot": "LOT-2026-001",
        "window_start": "2026-01-01",
        "window_end": "2026-06-30",
        "include_harvest_f5": True,
        "max_rows": 25,
    }
    for lot, start, end in [
        ("LOT-2026-001", None, None),
        ("LOT-2026-001", "2026-01-01", None),
        ("LOT-2026-001", None, "2026-02-01"),
        ("LOT-2026-001", "2026-02-01", "2026-01-01"),
        ("LOT-2026-001", "2026-01-01", "2026-01-01"),
        ("LOT-2026-001", "2026-01-01", "2026-07-01"),
    ]:
        assert _error_code(
            validate_lot_trace_request, lot, start, end
        ) == "invalid_window"
    assert _error_code(
        validate_lot_trace_request, "--", "2026-01-01", "2026-02-01"
    ) == "invalid_lot"
    assert _error_code(
        validate_lot_trace_request, "LOT-1", "2026-01-01", "2026-02-01", "true"
    ) == "invalid_include_harvest_f5"
    assert _error_code(
        validate_lot_trace_request, "LOT-1", "2026-01-01", "2026-02-01", True, 0
    ) == "invalid_limit"
    assert _error_code(
        validate_lot_trace_request, "LOT-1", "2026-01-01", "2026-02-01", True, 101
    ) == "invalid_limit"


def test_pt_lot_summary_request_requires_window_even_for_lot_only():
    assert _error_code(
        validate_pt_lot_summary_request, lot="LOT-2026-001"
    ) == "invalid_window"


def test_order_status_request_requires_bounded_predicate_and_canonicalizes():
    by_order = validate_order_status_request(
        "40001234", None, None, None, None, True, 50
    )
    assert by_order == {
        "order_number": "40001234",
        "material_id": None,
        "plant": None,
        "window_start": None,
        "window_end": None,
        "include_plan_compliance": True,
        "max_rows": 50,
    }
    by_material = validate_order_status_request(
        None, "000000000010012345", "a060", None, None, False, 10
    )
    assert by_material["material_id"] == "10012345"
    assert by_material["plant"] == "A060"
    assert by_material["include_plan_compliance"] is False
    assert by_material["max_rows"] == 10

    by_window = validate_order_status_request(
        None, None, None, "2026-01-01", "2026-04-01", True, 50
    )
    assert by_window["window_start"] == "2026-01-01"
    assert by_window["window_end"] == "2026-04-01"

    for args in [
        (None, None, None, None, None, True, 50),
        (None, None, "A060", None, None, True, 50),
    ]:
        assert _error_code(validate_order_status_request, *args) == "unbounded_query"
    assert _error_code(
        validate_order_status_request,
        None, None, None, "2026-01-01", "2026-04-02", True, 50,
    ) == "invalid_window"
    assert _error_code(
        validate_order_status_request,
        None, None, None, "2026-01-01", None, True, 50,
    ) == "invalid_window"
    assert _error_code(
        validate_order_status_request,
        "--", None, None, None, None, True, 50,
    ) == "invalid_order_number"
    assert _error_code(
        validate_order_status_request,
        "40001234", None, None, None, None, "true", 50,
    ) == "invalid_include_plan_compliance"
    assert _error_code(
        validate_order_status_request,
        "40001234", None, None, None, None, True, True,
    ) == "invalid_limit"


def test_demo_catalog_enforces_live_request_validation_parity():
    demo = DemoCatalog()
    assert _error_code(
        demo.fetch_oh08_summary,
        material_ids=("10012345",),
        window_start=None,
        window_end=None,
    ) == "invalid_window"
    assert _error_code(demo.fetch_order_status) == "unbounded_query"
    assert _error_code(demo.fetch_order_status, plant="A060") == "unbounded_query"
    assert _error_code(demo.fetch_plan_compliance) == "unbounded_query"
    assert _error_code(
        demo.fetch_pt_lot_summary, material_id="10012345"
    ) == "missing_filter"
    assert _error_code(
        demo.fetch_pt_lot_summary,
        material_id="10012345",
        window_start="2026-01-01",
        window_end="2026-07-01",
    ) == "invalid_window"
    rows, truncated = demo.fetch_pt_lot_summary(
        material_id="10012345",
        window_start="2026-01-01",
        window_end="2026-06-30",
    )
    assert [row.lot for row in rows] == ["LOT-2026-001"] and truncated is False
    assert _error_code(
        demo.fetch_pt_lot_summary, lot="LOT-2026-001"
    ) == "invalid_window"
    for method in (demo.fetch_lot_accounting, demo.fetch_harvest_f5):
        assert _error_code(method, lot="LOT-2026-001") == "invalid_window"
        assert _error_code(
            method, lot="LOT-2026-001", window_start="2026-01-01"
        ) == "invalid_window"
        assert _error_code(
            method,
            lot="LOT-2026-001",
            window_start="2026-01-01",
            window_end="2026-07-01",
        ) == "invalid_window"


def _master(**overrides) -> MaterialMasterRecord:
    base = {
        "requested_material": "10012345",
        "material_id": "10012345",
        "innova_code": "INN-1",
        "innova_v1": "V1-1",
        "standard": "STANDARD-A",
        "sernapesca_code": "S1",
    }
    base.update(overrides)
    return MaterialMasterRecord(**base)


def _oh08(**overrides) -> Oh08SummaryRecord:
    base = {
        "material_id": "000000000010012345",
        "movement_count": 2,
        "standard": "STANDARD-A",
        "sernapesca_code": "S1",
    }
    base.update(overrides)
    return Oh08SummaryRecord(**base)


def test_material_master_response_clean_match_has_no_findings():
    payload = format_material_master_response(
        requested_ids=("10012345",),
        master_records=(_master(),),
        oh08_records=(_oh08(standard="standard-a", sernapesca_code="s1"),),
        include_oh08=True,
        window_start="2026-01-01",
        window_end="2026-02-01",
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["window_start"] == "2026-01-01"
    assert payload["window_end"] == "2026-02-01"
    assert payload["totals"] == {
        "requested": 1,
        "matched_master": 1,
        "matched_oh08": 1,
        "with_findings": 0,
    }
    assert payload["materials"][0]["material_id"] == "10012345"
    assert payload["materials"][0]["findings"] == []
    assert payload["warning"]


def test_material_master_response_reports_missing_sources_and_drift():
    empty = format_material_master_response(
        requested_ids=("10000000",),
        master_records=(),
        oh08_records=(),
        include_oh08=True,
        window_start=None,
        window_end=None,
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert empty["totals"]["matched_master"] == 0
    assert empty["totals"]["matched_oh08"] == 0
    assert empty["totals"]["with_findings"] == 1
    assert empty["materials"][0]["findings"] == [
        "missing_in_master",
        "missing_in_oh08",
    ]
    assert empty["warning"]

    no_oh08 = format_material_master_response(
        requested_ids=("10012345",),
        master_records=(_master(),),
        oh08_records=(),
        include_oh08=False,
        window_start=None,
        window_end=None,
        demo=False,
    )
    assert "missing_in_oh08" not in no_oh08["materials"][0]["findings"]

    drift = format_material_master_response(
        requested_ids=("10012345",),
        master_records=(
            _master(
                innova_code=None,
                innova_v1="  ",
                standard="STANDARD-A",
                sernapesca_code="S1",
            ),
        ),
        oh08_records=(_oh08(standard="STANDARD-B", sernapesca_code="S2"),),
        include_oh08=True,
        window_start=None,
        window_end=None,
        demo=False,
    )
    findings = drift["materials"][0]["findings"]
    assert findings == [
        "missing_innova_mapping",
        "sernapesca_mismatch",
        "standard_mismatch",
    ]
    assert drift["totals"]["with_findings"] == 1

    null_id = format_material_master_response(
        requested_ids=("10012345",),
        master_records=(_master(material_id=None),),
        oh08_records=(),
        include_oh08=False,
        window_start=None,
        window_end=None,
        demo=False,
    )
    assert null_id["status"] == "no_matching_evidence"
    assert null_id["totals"]["matched_master"] == 0
    assert null_id["materials"][0]["findings"] == ["missing_in_master"]


def _order(**overrides) -> OrderStatusRecord:
    base = {
        "order_number": "40001234",
        "status": "OPEN",
        "budget": 1000.0,
        "actual": 250.0,
    }
    base.update(overrides)
    return OrderStatusRecord(**base)


def _plan(**overrides) -> PlanComplianceRecord:
    base = {
        "order_number": "40001234",
        "material_id": "10012345",
        "plan_kg": 1000.0,
        "real_kg": 925.0,
    }
    base.update(overrides)
    return PlanComplianceRecord(**base)


def test_order_status_response_summarizes_orders_and_plan_compliance():
    payload = format_order_status_response(
        order_records=(
            _order(),
            _order(order_number="40005678", status="CLOSED", budget=500.0, actual=480.0),
        ),
        plan_records=(_plan(),),
        filters={"order_number": None, "material_id": None},
        include_plan_compliance=True,
        truncated=False,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["truncated"] is False
    assert payload["summary_by_status"]["OPEN"]["count"] == 1
    assert payload["summary_by_status"]["CLOSED"]["count"] == 1
    assert payload["total_budget"] == 1500.0
    assert payload["total_actual"] == 730.0
    assert payload["total_plan_kg"] == 1000.0
    assert payload["total_real_kg"] == 925.0
    assert payload["compliance_pct"] == 92.5
    assert payload["filters"] == {"order_number": None, "material_id": None}
    assert payload["include_plan_compliance"] is True
    assert payload["warning"]

    zero_plan = format_order_status_response(
        order_records=(),
        plan_records=(_plan(plan_kg=0.0, real_kg=10.0),),
        filters={},
        include_plan_compliance=True,
        truncated=True,
        demo=False,
    )
    assert zero_plan["status"] == "ok"
    assert zero_plan["compliance_pct"] is None
    assert zero_plan["truncated"] is True

    empty = format_order_status_response(
        order_records=(),
        plan_records=(),
        filters={},
        include_plan_compliance=True,
        truncated=False,
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert empty["total_budget"] is None
    assert empty["compliance_pct"] is None
    assert empty["summary_by_status"] == {}
    assert empty["warning"]


def test_lot_trace_response_aggregates_evidence_and_flags_gaps():
    pt = PtLotSummaryRecord(
        lot="LOT-2026-001",
        material_id="10012345",
        farm_center="CENTRO-01",
        cages="J-01,J-02",
        total_label_weight=1200.0,
        total_cases=120.0,
        row_count=4,
    )
    accounting = LotAccountingRecord(lot="LOT-2026-001", kilos=1200.0, cases=120.0)
    harvest_one = HarvestF5Record(
        record_id=1,
        lot_traceable="LOT-2026-001",
        farm_center="CENTRO-02",
        cages="J-02,J-03",
        cert_ggn="GGN-1",
        cert_asc="ASC-1",
        cert_bap=None,
    )
    harvest_two = HarvestF5Record(
        record_id=2,
        lot_traceable="LOT-2026-001",
        farm_center="CENTRO-01",
        cages="J-03",
        cert_ggn="GGN-1",
        cert_asc=None,
        cert_bap="BAP-1",
    )
    payload = format_lot_trace_response(
        lot="LOT-2026-001",
        window_start="2026-01-01",
        window_end="2026-02-01",
        pt_records=(pt,),
        accounting_records=(accounting,),
        harvest_records=(harvest_one, harvest_two),
        include_harvest_f5=True,
        truncated=False,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["lot"] == "LOT-2026-001"
    assert payload["window_start"] == "2026-01-01"
    assert payload["window_end"] == "2026-02-01"
    assert payload["pt_total_kilos"] == 1200.0
    assert payload["pt_total_cases"] == 120.0
    assert payload["accounting_total_kilos"] == 1200.0
    assert payload["accounting_total_cases"] == 120.0
    assert payload["certifications"] == {
        "ggn": ["GGN-1"],
        "asc": ["ASC-1"],
        "bap": ["BAP-1"],
    }
    assert payload["farm_centers"] == ["CENTRO-01", "CENTRO-02"]
    assert payload["cages"] == ["J-01", "J-02", "J-03"]
    assert payload["findings"] == []
    assert payload["warning"]

    variance = format_lot_trace_response(
        lot="LOT-2026-001",
        pt_records=(pt,),
        accounting_records=(LotAccountingRecord(lot="LOT-2026-001", kilos=1198.0),),
        harvest_records=(),
        include_harvest_f5=True,
        truncated=False,
        demo=False,
    )
    assert variance["findings"] == [
        "missing_harvest_f5_evidence",
        "kilos_variance_pt_vs_accounting",
    ]
    assert variance["truncated"] is False

    within_tolerance = format_lot_trace_response(
        lot="LOT-2026-001",
        pt_records=(pt,),
        accounting_records=(LotAccountingRecord(lot="LOT-2026-001", kilos=1199.0),),
        harvest_records=(),
        include_harvest_f5=False,
        truncated=False,
        demo=False,
    )
    assert within_tolerance["findings"] == []

    gaps = format_lot_trace_response(
        lot="LOT-2026-001",
        pt_records=(),
        accounting_records=(),
        harvest_records=(),
        include_harvest_f5=True,
        truncated=False,
        demo=False,
    )
    assert gaps["status"] == "no_matching_evidence"
    assert gaps["findings"] == [
        "missing_pt_evidence",
        "missing_accounting_evidence",
        "missing_harvest_f5_evidence",
    ]


def test_product_360_response_combines_views_and_marks_missing_sources():
    pt_rows = tuple(
        PtLotSummaryRecord(
            lot=f"LOT-2026-{i:03d}",
            material_id="10012345",
            total_label_weight=100.0,
            total_cases=10.0,
            posting_date_max=f"2026-01-{i:02d}",
        )
        for i in range(1, 13)
    )
    payload = format_product_360_response(
        material_id="10012345",
        window_start="2026-01-01",
        window_end="2026-02-01",
        master_records=(_master(),),
        oh08_records=(_oh08(),),
        pt_records=pt_rows,
        plan_records=(_plan(),),
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["material_id"] == "10012345"
    assert payload["partial"] is False
    assert payload["missing_sources"] == []
    assert payload["findings"] == []
    assert payload["master"]["present"] is True
    assert payload["oh08"]["present"] is True
    assert payload["pt_production"]["total_kilos"] == 1200.0
    assert payload["pt_production"]["total_cases"] == 120.0
    assert len(payload["pt_production"]["distinct_lots"]) == 12
    assert len(payload["pt_production"]["recent_rows"]) == 10
    assert payload["pt_production"]["recent_rows"][0]["lot"] == "LOT-2026-012"
    assert payload["plan_compliance"]["compliance_pct"] == 92.5
    assert payload["warning"]

    empty = format_product_360_response(
        material_id="10000000",
        window_start=None,
        window_end=None,
        master_records=(),
        oh08_records=(),
        pt_records=(),
        plan_records=(),
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert empty["partial"] is True
    assert empty["missing_sources"] == [
        "master",
        "oh08",
        "pt_production",
        "plan_compliance",
    ]
    assert empty["findings"] == [
        "missing_master",
        "missing_oh08",
        "missing_pt_production",
        "missing_plan_compliance",
    ]
    assert empty["plan_compliance"]["compliance_pct"] is None
    assert empty["warning"]

    drift = format_product_360_response(
        material_id="10099999",
        window_start=None,
        window_end=None,
        master_records=(
            _master(
                requested_material="10099999",
                material_id="10099999",
                innova_code=None,
                innova_v1=None,
                standard="STANDARD-A",
                sernapesca_code="S1",
            ),
        ),
        oh08_records=(
            _oh08(material_id="10099999", standard="STANDARD-B", sernapesca_code="S2"),
        ),
        pt_records=(),
        plan_records=(),
        demo=False,
    )
    assert drift["partial"] is True
    assert "missing_innova_mapping" in drift["findings"]
    assert "sernapesca_mismatch" in drift["findings"]
    assert "standard_mismatch" in drift["findings"]


def test_demo_catalog_material_master_exercises_clean_and_drift_fixtures():
    demo = DemoCatalog()
    clean_records = demo.fetch_material_master(material_ids=("10012345",))
    clean_oh08 = demo.fetch_oh08_summary(
        material_ids=("10012345",),
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    clean = format_material_master_response(
        requested_ids=("10012345",),
        master_records=clean_records,
        oh08_records=clean_oh08,
        include_oh08=True,
        window_start="2026-01-01",
        window_end="2026-02-01",
        demo=True,
    )
    assert clean["status"] == "ok"
    assert clean["materials"][0]["findings"] == []

    drift_records = demo.fetch_material_master(material_ids=("10099999",))
    drift_oh08 = demo.fetch_oh08_summary(
        material_ids=("10099999",),
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    drift = format_material_master_response(
        requested_ids=("10099999",),
        master_records=drift_records,
        oh08_records=drift_oh08,
        include_oh08=True,
        window_start="2026-01-01",
        window_end="2026-02-01",
        demo=True,
    )
    assert drift["materials"][0]["findings"] == [
        "missing_innova_mapping",
        "sernapesca_mismatch",
        "standard_mismatch",
    ]

    unknown = demo.fetch_material_master(material_ids=("10000000",))
    assert unknown == ()


def test_demo_catalog_order_plan_and_trace_fixtures_are_filtered_and_truncated():
    demo = DemoCatalog()
    orders, truncated = demo.fetch_order_status(
        order_number="40001234", plant="A060"
    )
    assert [record.order_number for record in orders] == ["40001234"]
    assert orders[0].plant == "A060"
    assert truncated is False

    by_material, _ = demo.fetch_order_status(material_id="10012345")
    assert [record.order_number for record in by_material] == ["40001234"]

    by_plant, truncated = demo.fetch_order_status(
        plant="a060",
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=1,
    )
    assert len(by_plant) == 1
    assert truncated is True

    plans, plan_truncated = demo.fetch_plan_compliance(material_id="10012345")
    assert plans and plan_truncated is False
    assert all(plan.material_id == "10012345" for plan in plans)

    pt_rows, pt_truncated = demo.fetch_pt_lot_summary(
        lot="LOT-2026-001",
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    assert [row.lot for row in pt_rows] == ["LOT-2026-001"]
    assert pt_truncated is False

    accounting, acc_truncated = demo.fetch_lot_accounting(
        lot="LOT-2026-001",
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    assert accounting and acc_truncated is False
    harvest, f5_truncated = demo.fetch_harvest_f5(
        lot="LOT-2026-001",
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    assert harvest and f5_truncated is False
    assert harvest[0].cert_ggn and harvest[0].cert_asc and harvest[0].cert_bap

    unknown_pt, _ = demo.fetch_pt_lot_summary(
        lot="LOT-UNKNOWN",
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    unknown_accounting, _ = demo.fetch_lot_accounting(
        lot="LOT-UNKNOWN",
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    unknown_harvest, _ = demo.fetch_harvest_f5(
        lot="LOT-UNKNOWN",
        window_start="2026-01-01",
        window_end="2026-02-01",
    )
    assert unknown_pt == () and unknown_accounting == () and unknown_harvest == ()

    trace = format_lot_trace_response(
        lot="LOT-2026-001",
        window_start="2026-01-01",
        window_end="2026-02-01",
        pt_records=pt_rows,
        accounting_records=accounting,
        harvest_records=harvest,
        include_harvest_f5=True,
        truncated=False,
        demo=True,
    )
    assert trace["status"] == "ok"
    assert trace["findings"] == []
    assert trace["window_start"] == "2026-01-01"
    assert trace["window_end"] == "2026-02-01"


@pytest.mark.parametrize(
    ("method", "window_start", "window_end", "expected_rows"),
    [
        ("fetch_lot_accounting", "2026-01-10", "2026-01-11", 0),
        ("fetch_lot_accounting", "2025-12-01", "2026-01-01", 0),
        ("fetch_lot_accounting", "2026-01-01", "2026-01-12", 1),
        ("fetch_lot_accounting", "2026-01-11", "2026-01-12", 1),
        ("fetch_harvest_f5", "2026-01-04", "2026-01-05", 0),
        ("fetch_harvest_f5", "2025-12-01", "2026-01-01", 0),
        ("fetch_harvest_f5", "2026-01-01", "2026-01-06", 1),
        ("fetch_harvest_f5", "2026-01-05", "2026-01-06", 1),
    ],
)
def test_demo_lot_trace_sources_use_half_open_window(
    method, window_start, window_end, expected_rows
):
    rows, truncated = getattr(DemoCatalog(), method)(
        lot="LOT-2026-001",
        window_start=window_start,
        window_end=window_end,
    )
    assert len(rows) == expected_rows and truncated is False


def test_demo_catalog_product_360_fixture_and_validation():
    demo = DemoCatalog()
    server_payload = format_product_360_response(
        material_id="10012345",
        window_start="2026-01-01",
        window_end="2026-02-01",
        master_records=demo.fetch_material_master(material_ids=("10012345",)),
        oh08_records=demo.fetch_oh08_summary(
            material_ids=("10012345",),
            window_start="2026-01-01",
            window_end="2026-02-01",
        ),
        pt_records=demo.fetch_pt_lot_summary(
            material_id="10012345",
            window_start="2026-01-01",
            window_end="2026-02-01",
        )[0],
        plan_records=demo.fetch_plan_compliance(material_id="10012345")[0],
        demo=True,
    )
    assert server_payload["status"] == "ok"
    assert server_payload["partial"] is False

    assert _error_code(demo.fetch_material_master, material_ids=()) == (
        "invalid_material_id"
    )
    assert _error_code(
        demo.fetch_lot_accounting,
        lot="--",
        window_start="2026-01-01",
        window_end="2026-02-01",
    ) == "invalid_lot"
    assert _error_code(
        demo.fetch_harvest_f5,
        lot="LOT-2026-001",
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=True,
    ) == "invalid_limit"


@pytest.mark.parametrize("movements", [(), (Oh08SummaryRecord("042", 2, "2026-01-02", quality="A"),
                                        Oh08SummaryRecord("42", 3, "2026-01-01", standard="S"))])
def test_missing_master_and_canonical_movements(movements):
    args = dict(master_records=[MaterialMasterRecord("42", None)], oh08_records=movements,
                window_start=None, window_end=None, demo=False)
    master = format_material_master_response(requested_ids=["42"], include_oh08=True, **args)
    product = format_product_360_response(material_id="42", pt_records=[], plan_records=[], **args)
    assert master["totals"]["matched_master"] == 0
    assert "missing_in_master" in master["materials"][0]["findings"]
    if not movements:
        assert product["status"] == master["status"] == "no_matching_evidence"
    else:
        row, = product["oh08"]["records"]
        assert master["materials"][0]["oh08_records"] == [row]
        assert (row["movement_count"], row["quality"], row["standard"]) == (5, "A", "S")
        assert row["posting_date_min"] == "2026-01-01"
    assert not product["master"]["present"] and "master" in product["missing_sources"]


def test_missing_metrics_are_not_zero():
    from decimal import Decimal

    result = format_order_status_response(
        order_records=[OrderStatusRecord("1", budget=Decimal("2.5"), actual=True)],
        plan_records=[PlanComplianceRecord("1", "42", plan_kg=10, real_kg=float("nan"))],
        filters={}, include_plan_compliance=True, truncated=False, demo=True)
    assert result["total_budget"] == 2.5
    assert result["total_actual"] is result["total_real_kg"] is result["compliance_pct"] is None


@pytest.mark.parametrize("truncated", [True, False])
def test_incomplete_lot_variance(truncated):
    result = format_lot_trace_response(
        lot="L", pt_records=[PtLotSummaryRecord("L", total_label_weight=10, total_cases=0)],
        accounting_records=[LotAccountingRecord("L", kilos=5 if truncated else float("inf"))],
        harvest_records=[], include_harvest_f5=False, truncated=truncated, demo=True)
    assert "kilos_variance_pt_vs_accounting" not in result["findings"]
    assert result["pt_total_cases"] == 0 and result["accounting_total_cases"] is None
    if truncated:
        assert "incomplete_evidence_variance_suppressed" in result["findings"]


@pytest.mark.parametrize("method", ["fetch_oh08_summary", "fetch_order_status",
                                    "fetch_plan_compliance", "fetch_pt_lot_summary"])
def test_demo_excludes_end_boundary(method):
    args = dict(window_start="2025-12-01", window_end="2026-01-01")
    if method == "fetch_oh08_summary":
        assert not DemoCatalog().fetch_oh08_summary(material_ids=("10012345",), **args)
    else:
        assert getattr(DemoCatalog(), method)(material_id="10012345", **args) == ((), False)

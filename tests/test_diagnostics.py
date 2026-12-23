"""Behavioral tests for the pure S3 diagnostics domain and demo fixtures."""

from __future__ import annotations

import json
from datetime import date

import pytest

from synapse_reader.contracts import (
    DOWNTIME_PM_MAX_DAYS,
    FRESHNESS_DATASETS,
    DatasetFreshnessRecord,
    EmittedLabelRecord,
    PtStockRecord,
    SapPmNotificationRecord,
    SapPmOrderRecord,
    ShoplogixDowntimeRecord,
    SynapseQueryError,
)
from synapse_reader.demo import DemoCatalog
from synapse_reader.diagnostics import (
    classify_stock_anomaly_codes,
    format_downtime_pm_response,
    format_freshness_response,
    format_label_anomalies_response,
    format_stock_anomalies_response,
    validate_downtime_pm_request,
    validate_downtime_pm_source,
    validate_equipment_id,
    validate_expiring_days,
    validate_filter_text,
    validate_freshness_datasets,
    validate_label_anomalies_request,
    validate_stock_anomalies_request,
)


def _error_code(callable_):
    with pytest.raises(SynapseQueryError) as exc:
        callable_()
    return exc.value.code


# --- validators -----------------------------------------------------------


def test_validate_freshness_datasets_defaults_dedupes_and_rejects():
    assert validate_freshness_datasets(None) == FRESHNESS_DATASETS
    assert validate_freshness_datasets("vmb51") == ("vmb51",)
    assert validate_freshness_datasets("VMB51") == ("vmb51",)
    assert validate_freshness_datasets(["rim_stock", "vmb51", "rim_stock"]) == (
        "rim_stock",
        "vmb51",
    )
    assert validate_freshness_datasets(("oh08",)) == ("oh08",)
    for bad in ([], (), "", "unknown", "vmb51 ", "vmb\u00e51", 1, None, {"vmb51"}, [1]):
        if bad is None:
            continue
        assert _error_code(lambda bad=bad: validate_freshness_datasets(bad)) == "invalid_datasets"


def test_validate_expiring_days_is_strict():
    for good in (0, 30, 365):
        assert validate_expiring_days(good) == good
    for bad in (True, False, 1.0, "30", None, -1, 366):
        assert _error_code(lambda bad=bad: validate_expiring_days(bad)) == "invalid_expiring_days"


def test_validate_downtime_pm_source_canonicalizes_and_rejects():
    for good in ("all", "shoplogix", "pm_orders", "pm_notifications", "ALL", "PM_Orders"):
        assert validate_downtime_pm_source(good) == good.lower()
    for bad in (None, "", "other", "shop\u0142ogix", 1, ["all"]):
        assert _error_code(lambda bad=bad: validate_downtime_pm_source(bad)) == "invalid_source"


def test_validate_filter_text_accepts_none_and_clean_text_only():
    assert validate_filter_text(None, "area") is None
    assert validate_filter_text("  Fillet Line 1  ", "area") == "Fillet Line 1"
    assert validate_filter_text("A" * 80, "machine") == "A" * 80
    bad_values = [
        1,
        "",
        "   ",
        "A" * 81,
        "bad\x00text",
        "bad\ttext",
        "bad\ntext",
        "bad\x7ftext",
        "--",
        "x;DROP",
        "x'y",
        'x"y',
        "x/*y",
        "x*/y",
        "x\u00e1y",
    ]
    for bad in bad_values:
        assert _error_code(lambda bad=bad: validate_filter_text(bad, "area")) == "invalid_area"


def test_validate_equipment_id_allows_none_and_strict_ascii():
    assert validate_equipment_id(None) is None
    assert validate_equipment_id("EQ-001.A_1") == "EQ-001.A_1"
    assert validate_equipment_id("A" * 40) == "A" * 40
    for bad in (1, "", "A" * 41, "EQ 001", "EQ--1", "EQ..1", "EQ/1", "EQ\u00e91"):
        assert _error_code(lambda bad=bad: validate_equipment_id(bad)) == "invalid_equipment"


def test_validate_stock_anomalies_request_cost_guard_and_canonical_fields():
    result = validate_stock_anomalies_request(
        "a060", "00010012345", "2026-01-15", 30, 50
    )
    assert result == {
        "plant": "A060",
        "material_id": "10012345",
        "snapshot_date": "2026-01-15",
        "expiring_within_days": 30,
        "max_rows": 50,
    }
    assert _error_code(
        lambda: validate_stock_anomalies_request(None, None, "2026-01-15", 30, 50)
    ) == "unbounded_query"
    assert _error_code(
        lambda: validate_stock_anomalies_request("A060", None, None, True, 50)
    ) == "invalid_expiring_days"
    assert _error_code(
        lambda: validate_stock_anomalies_request("A060", None, "2026-02-30", 30, 50)
    ) == "invalid_date"
    assert _error_code(
        lambda: validate_stock_anomalies_request("A060", None, None, 30, 101)
    ) == "invalid_limit"


def test_validate_label_anomalies_request_cost_guard_and_canonical_fields():
    result = validate_label_anomalies_request(
        "a060", "00010012345", "LOT-1", "40001234", 25,
        "2026-01-01", "2026-02-01",
    )
    assert result == {
        "plant": "A060",
        "material_id": "10012345",
        "lot": "LOT-1",
        "work_order": "40001234",
        "max_rows": 25,
        "window_start": "2026-01-01",
        "window_end": "2026-02-01",
    }
    assert _error_code(
        lambda: validate_label_anomalies_request(None, None, None, None, 50)
    ) == "unbounded_query"
    assert _error_code(
        lambda: validate_label_anomalies_request(None, None, None, None, None)
    ) == "invalid_limit"
    assert _error_code(
        lambda: validate_label_anomalies_request("A060", None, "--", None, 50)
    ) == "invalid_lot"
    assert _error_code(
        lambda: validate_label_anomalies_request("A060", None, None, "WO;1", 50)
    ) == "invalid_order_number"
    assert _error_code(
        lambda: validate_label_anomalies_request("A060", None, None, None, 50)
    ) == "invalid_window"
    assert _error_code(
        lambda: validate_label_anomalies_request(
            "A060", None, None, None, 50, "2026-01-01", None
        )
    ) == "invalid_window"
    assert _error_code(
        lambda: validate_label_anomalies_request(
            "A060", None, None, None, 50, "2026-02-01", "2026-01-01"
        )
    ) == "invalid_window"
    assert _error_code(
        lambda: validate_label_anomalies_request(
            "A060", None, None, None, 50, "2026-01-01", "2026-07-01"
        )
    ) == "invalid_window"
    assert _error_code(
        lambda: validate_label_anomalies_request(
            None, None, None, None, 50, "2026-01-01", "2026-02-01"
        )
    ) == "unbounded_query"


def test_validate_downtime_pm_request_explicit_window_and_filters():
    result = validate_downtime_pm_request(
        "2026-01-01", "2026-02-01", "ALL", "a060", "Line 1", "M-1", "EQ-001", 30
    )
    assert result == {
        "window_start": "2026-01-01",
        "window_end": "2026-02-01",
        "source": "all",
        "plant": "A060",
        "area": "Line 1",
        "machine": "M-1",
        "equipment": "EQ-001",
        "max_rows": 30,
    }
    assert _error_code(
        lambda: validate_downtime_pm_request(None, None, "all", None, None, None, None, 50)
    ) == "invalid_window"
    assert _error_code(
        lambda: validate_downtime_pm_request(
            "2026-01-01", None, "all", None, None, None, None, 50
        )
    ) == "invalid_window"
    long_end = "2026-02-02"  # 32 days > DOWNTIME_PM_MAX_DAYS
    assert _error_code(
        lambda: validate_downtime_pm_request(
            "2026-01-01", long_end, "all", None, None, None, None, 50
        )
    ) == "invalid_window"
    assert DOWNTIME_PM_MAX_DAYS == 31
    boundary = validate_downtime_pm_request(
        "2026-01-01", "2026-02-01", "all", None, None, None, None, 50
    )
    assert boundary["window_end"] == "2026-02-01"
    assert _error_code(
        lambda: validate_downtime_pm_request(
            "2026-01-01", "2026-02-01", "bogus", None, None, None, None, 50
        )
    ) == "invalid_source"
    assert _error_code(
        lambda: validate_downtime_pm_request(
            "2026-01-01", "2026-02-01", "all", None, None, "M;1", None, 50
        )
    ) == "invalid_machine"
    assert _error_code(
        lambda: validate_downtime_pm_request(
            "2026-01-01", "2026-02-01", "all", None, None, None, "EQ--1", 50
        )
    ) == "invalid_equipment"


# --- freshness formatter --------------------------------------------------


def test_freshness_formatter_staleness_buckets_future_and_calmonth():
    records = [
        DatasetFreshnessRecord("vmb51", "IND.vMB51", "2026-01-30", "date", True),  # 2d fresh
        DatasetFreshnessRecord("pt_stock", "BW.Stock", "2026-01-28", "date", True),  # 4d warn
        DatasetFreshnessRecord("oh08", "BW.OH08", "2026-01-24", "date", True),  # 8d critical
        DatasetFreshnessRecord("pt_consolidado", "IND.cons", "2026-02-05", "date", True),
        DatasetFreshnessRecord("plan_compliance", "IND.plan", None, "date", True),
        DatasetFreshnessRecord("rim_stock", "BW.RIM", "202602", "calmonth", True),
        DatasetFreshnessRecord("shoplogix_paros", "IND_GOLD.PAROS", "202511", "calmonth", True),
    ]
    payload = format_freshness_response(
        records=records, reference_date=date(2026, 2, 1), demo=True
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["reference_date"] == "2026-02-01"
    by_dataset = {item["dataset"]: item for item in payload["datasets"]}
    assert by_dataset["vmb51"]["state"] == "fresh"
    assert by_dataset["vmb51"]["age_days"] == 2
    assert by_dataset["pt_stock"]["state"] == "stale_warning"
    assert by_dataset["pt_stock"]["age_days"] == 4
    assert by_dataset["oh08"]["state"] == "stale_critical"
    assert by_dataset["oh08"]["age_days"] == 8
    assert by_dataset["pt_consolidado"]["state"] == "future_marker"
    assert by_dataset["pt_consolidado"]["age_days"] == 0
    assert by_dataset["plan_compliance"]["state"] == "empty_or_unavailable"
    assert by_dataset["plan_compliance"]["age_days"] is None
    assert by_dataset["rim_stock"]["state"] == "fresh"
    assert by_dataset["shoplogix_paros"]["state"] == "stale_critical"
    assert payload["summary_by_state"]["fresh"]["count"] == 2
    assert payload["summary_by_state"]["stale_warning"]["count"] == 1
    assert payload["summary_by_state"]["stale_critical"]["count"] == 2
    assert payload["summary_by_state"]["future_marker"]["count"] == 1
    assert payload["summary_by_state"]["empty_or_unavailable"]["count"] == 1
    assert payload["warning"]


def test_freshness_formatter_boundaries_and_empty_overall():
    records = [
        DatasetFreshnessRecord("a", "S.a", "2026-01-30", "date", True),  # ref Feb6 -> 7d warn
        DatasetFreshnessRecord("b", "S.b", "2026-01-29", "date", True),  # 8d critical
        DatasetFreshnessRecord("c", "S.c", "202601", "calmonth", True),  # delta 1 fresh
        DatasetFreshnessRecord("d", "S.d", "202512", "calmonth", True),  # delta 2 warning
        DatasetFreshnessRecord("e", "S.e", "2026-1", "calmonth", True),
        DatasetFreshnessRecord("f", "S.f", "2026-01-30", "date", False),
    ]
    payload = format_freshness_response(
        records=records, reference_date=date(2026, 2, 6), demo=False
    )
    by_dataset = {item["dataset"]: item for item in payload["datasets"]}
    assert by_dataset["a"]["state"] == "stale_warning"
    assert by_dataset["b"]["state"] == "stale_critical"
    assert by_dataset["c"]["state"] == "fresh"
    assert by_dataset["d"]["state"] == "stale_warning"
    assert by_dataset["e"]["state"] == "empty_or_unavailable"
    assert by_dataset["f"]["state"] == "empty_or_unavailable"
    assert by_dataset["f"]["age_days"] is None

    empty = format_freshness_response(
        records=[DatasetFreshnessRecord("vmb51", "IND.vMB51", None, "date", False)],
        reference_date=date(2026, 2, 1),
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert empty["warning"]


# --- stock anomalies formatter -------------------------------------------


def test_stock_anomalies_classifies_all_codes_and_excludes_clean_rows():
    clean = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="10012345",
        lot="CLEAN",
        base_uom="KG",
        total_stock=10.0,
        free_stock=10.0,
        inspection_stock=0.0,
        blocked_stock=0.0,
        expiration_date="2026-12-31",
    )
    blocked = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="10012345",
        lot="BLOCKED",
        base_uom="KG",
        total_stock=10.0,
        blocked_stock=5.0,
        expiration_date="2026-12-31",
    )
    inspection = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="10012345",
        lot="INSP",
        base_uom="KG",
        inspection_stock=3.0,
    )
    negative = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="10012345",
        lot="NEG",
        base_uom="KG",
        total_stock=-2.0,
    )
    expired = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="10012345",
        lot="EXPIRED",
        base_uom="KG",
        total_stock=1.3,
        expiration_date="2026-01-01",
    )
    expiring = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="10012345",
        lot="SOON",
        base_uom="KG",
        total_stock=1.1,
        expiration_date="2026-01-20",
    )
    blank_uom = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="10012345",
        lot="NOUOM",
        base_uom="  ",
        blocked_stock=4.0,
        total_stock=4.0,
    )
    payload = format_stock_anomalies_response(
        records=(clean, blocked, inspection, negative, expired, expiring, blank_uom),
        filters={"plant": "A060"},
        expiring_within_days=30,
        truncated=True,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["truncated"] is True
    assert payload["expiring_within_days"] == 30
    assert payload["filters"] == {"plant": "A060"}
    codes_by_lot = {item["lot"]: item["anomaly_codes"] for item in payload["records"]}
    assert "CLEAN" not in codes_by_lot
    assert codes_by_lot["BLOCKED"] == ["blocked_stock"]
    assert codes_by_lot["INSP"] == ["inspection_stock"]
    assert codes_by_lot["NEG"] == ["negative_stock"]
    assert codes_by_lot["EXPIRED"] == ["expired"]
    assert codes_by_lot["SOON"] == ["expiring_soon"]
    assert codes_by_lot["NOUOM"] == ["blocked_stock", "missing_base_uom"]
    assert payload["summary_by_anomaly_code"]["blocked_stock"]["count"] == 2
    assert payload["summary_by_anomaly_code"]["inspection_stock"]["count"] == 1
    assert payload["summary_by_anomaly_code"]["negative_stock"]["count"] == 1
    assert payload["summary_by_anomaly_code"]["expired"]["count"] == 1
    assert payload["summary_by_anomaly_code"]["expiring_soon"]["count"] == 1
    assert payload["missing_uom_rows"] == 1
    totals = payload["anomalous_totals_by_uom"]
    assert set(totals) == {"KG"}
    # Clean row excluded from totals; blank UOM row excluded but counted.
    assert totals["KG"]["blocked_stock"] == 5.0
    assert totals["KG"]["total_stock"] == pytest.approx(10.0 - 2.0 + 1.3 + 1.1)
    assert totals["KG"]["inspection_stock"] == 3.0
    assert "missing_base_uom" in payload["findings"]
    assert "results_truncated" in payload["findings"]
    assert payload["warning"]


def test_stock_anomalies_fail_closed_uom_preserves_none_and_empty():
    kg = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="1",
        base_uom="KG",
        blocked_stock=2.0,
        total_stock=None,
    )
    units = PtStockRecord(
        snapshot_date="2026-01-10",
        material_id="1",
        base_uom="UN",
        blocked_stock=3.0,
        total_stock=3.8,
    )
    payload = format_stock_anomalies_response(
        records=(kg, units),
        filters={},
        expiring_within_days=30,
        truncated=False,
        demo=False,
    )
    assert set(payload["anomalous_totals_by_uom"]) == {"KG", "UN"}
    assert payload["anomalous_totals_by_uom"]["KG"]["total_stock"] is None
    assert payload["anomalous_totals_by_uom"]["UN"]["blocked_stock"] == 3.0
    assert payload["missing_uom_rows"] == 0

    empty = format_stock_anomalies_response(
        records=(PtStockRecord(base_uom="KG", blocked_stock=0.0, total_stock=1.0),),
        filters={},
        expiring_within_days=30,
        truncated=False,
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert empty["records"] == []
    assert empty["warning"]


def test_stock_anomalies_ignores_unparseable_expiration_dates():
    record = PtStockRecord(
        snapshot_date="not-a-date",
        base_uom="KG",
        blocked_stock=1.0,
        expiration_date="2025-01-01",
    )
    payload = format_stock_anomalies_response(
        records=(record,),
        filters={},
        expiring_within_days=30,
        truncated=False,
        demo=False,
    )
    assert payload["records"][0]["anomaly_codes"] == ["blocked_stock"]


# --- label anomalies formatter -------------------------------------------


def test_label_anomalies_codes_summaries_and_clean_exclusion():
    clean = EmittedLabelRecord(
        label_number="LBL-CLEAN",
        status="emitida",
        shipping_status="SHIPPED",
        material_id="10012345",
        net_weight_kg=10.0,
        restrictions=(),
    )
    restricted = EmittedLabelRecord(
        label_number="LBL-RESTRICT",
        status="OK",
        shipping_status="SENT",
        material_id="10012345",
        net_weight_kg=10.0,
        restrictions=("QUARANTINE",),
    )
    missing_weight = EmittedLabelRecord(
        label_number="LBL-NOWEIGHT",
        status="normal",
        shipping_status="SHIPPED",
        material_id="10099999",
        net_weight_kg=None,
    )
    invalid_weight = EmittedLabelRecord(
        label_number="LBL-ZEROWEIGHT",
        status="valid",
        shipping_status="SHIPPED",
        material_id="10099999",
        net_weight_kg=0.0,
    )
    status_anomaly = EmittedLabelRecord(
        label_number="LBL-STATUS",
        status="VOID",
        shipping_status="SHIPPED",
        material_id="10012345",
        net_weight_kg=5.0,
    )
    shipping_anomaly = EmittedLabelRecord(
        label_number="LBL-SHIPPING",
        status="released",
        shipping_status="PENDING",
        material_id="10012345",
        net_weight_kg=5.0,
    )
    payload = format_label_anomalies_response(
        records=(
            clean,
            restricted,
            missing_weight,
            invalid_weight,
            status_anomaly,
            shipping_anomaly,
        ),
        filters={"plant": "A060"},
        truncated=True,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["truncated"] is True
    assert payload["filters"] == {"plant": "A060"}
    codes = {item["label_number"]: item["anomaly_codes"] for item in payload["records"]}
    assert "LBL-CLEAN" not in codes
    assert codes["LBL-RESTRICT"] == ["label_restricted"]
    assert codes["LBL-NOWEIGHT"] == ["label_missing_or_invalid_weight"]
    assert codes["LBL-ZEROWEIGHT"] == ["label_missing_or_invalid_weight"]
    assert codes["LBL-STATUS"] == ["label_status_anomaly"]
    assert codes["LBL-SHIPPING"] == ["label_shipping_pending"]
    assert payload["summary_by_anomaly_code"]["label_restricted"]["count"] == 1
    assert payload["summary_by_anomaly_code"]["label_missing_or_invalid_weight"]["count"] == 2
    assert payload["summary_by_material"]["10012345"]["count"] == 3
    assert payload["summary_by_material"]["10099999"]["count"] == 2
    assert "results_truncated" in payload["findings"]
    assert payload["warning"]


def test_label_anomalies_shipping_keywords_status_empty_and_no_matches():
    records = (
        EmittedLabelRecord(label_number="L1", status="EMITTED", shipping_status="SHIPPED"),
        EmittedLabelRecord(
            label_number="L2", status="OK", shipping_status="ERROR", net_weight_kg=1.0
        ),
        EmittedLabelRecord(
            label_number="L3", status="OK", shipping_status="RECHAZADO", net_weight_kg=1.0
        ),
        EmittedLabelRecord(
            label_number="L4", status="OK", shipping_status="BLOQUEADO", net_weight_kg=1.0
        ),
        EmittedLabelRecord(
            label_number="L5", status=None, shipping_status="HOLD", net_weight_kg=1.0
        ),
        EmittedLabelRecord(
            label_number="L6", status="  ", shipping_status="FAILED", net_weight_kg=1.0
        ),
    )
    payload = format_label_anomalies_response(
        records=records, filters={}, truncated=False, demo=False
    )
    codes = {item["label_number"]: item["anomaly_codes"] for item in payload["records"]}
    assert "label_status_anomaly" in codes["L1"]  # EMITTED not affirmative
    assert "label_shipping_pending" not in codes["L1"]  # SHIPPED clean
    assert "label_status_anomaly" not in codes["L2"]
    assert codes["L2"] == ["label_shipping_pending"]
    assert codes["L3"] == ["label_shipping_pending"]
    assert codes["L4"] == ["label_shipping_pending"]
    assert codes["L5"] == ["label_shipping_pending"]
    assert codes["L6"] == ["label_shipping_pending"]

    empty = format_label_anomalies_response(
        records=(
            EmittedLabelRecord(
                label_number="CLEAN",
                status="OK",
                shipping_status="SHIPPED",
                net_weight_kg=2.0,
                restrictions=(),
            ),
        ),
        filters={},
        truncated=False,
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert empty["records"] == []
    assert empty["warning"]


# --- downtime/PM formatter -----------------------------------------------


def test_downtime_pm_formatter_rollups_none_duration_and_no_pii():
    shoplogix = (
        ShoplogixDowntimeRecord(
            plant="A060",
            process_area="FILLET",
            machine="LINE-01",
            downtime_category="UNPLANNED",
            reason="BLADE_CHANGE",
            total_duration=30.0,
            total_occurrences=2,
            date_min="2026-01-10",
            date_max="2026-01-11",
        ),
        ShoplogixDowntimeRecord(
            plant="A060",
            process_area="FILLET",
            machine="LINE-01",
            downtime_category="UNPLANNED",
            reason="CONVEYOR_JAM",
            total_duration=10.0,
            total_occurrences=1,
            date_min="2026-01-12",
            date_max="2026-01-12",
        ),
        ShoplogixDowntimeRecord(
            plant="A061",
            process_area="PACK",
            machine="LINE-02",
            downtime_category="PLANNED",
            reason="CONVEYOR_JAM",
            total_duration=None,
            total_occurrences=1,
            date_min="2026-01-15",
            date_max="2026-01-15",
        ),
    )
    orders = (
        SapPmOrderRecord(
            record_id=1,
            order_number="PM-1001",
            order_type="PM01",
            plant="A060",
            equipment_id="EQ-001",
            phase="RELEASED",
            start_date="2026-01-10",
        ),
        SapPmOrderRecord(
            record_id=2,
            order_number="PM-1002",
            order_type="PM02",
            plant="A060",
            equipment_id="EQ-002",
            phase="CLOSED",
            start_date="2026-01-12",
        ),
    )
    notifications = (
        SapPmNotificationRecord(
            record_id=1,
            order_number="PM-1001",
            plant="A060",
            equipment_id="EQ-001",
            created_date="2026-01-12",
            breakdown=True,
        ),
        SapPmNotificationRecord(
            record_id=2,
            plant="A060",
            equipment_id="EQ-002",
            created_date="2026-01-13",
            breakdown=False,
        ),
        SapPmNotificationRecord(
            record_id=3,
            plant="A060",
            equipment_id="EQ-001",
            created_date="2026-01-14",
            breakdown=None,
        ),
    )
    payload = format_downtime_pm_response(
        shoplogix_records=shoplogix,
        pm_order_records=orders,
        pm_notification_records=notifications,
        filters={"source": "all", "window_start": "2026-01-01"},
        truncated=True,
        demo=True,
    )
    assert payload["status"] == "ok"
    assert payload["demo"] is True
    assert payload["truncated"] is True
    assert payload["total_duration"] == 40.0
    assert payload["total_occurrences"] == 4
    assert payload["top_machines"][0] == {
        "machine": "LINE-01",
        "total_duration": 40.0,
        "total_occurrences": 3,
    }
    assert payload["top_machines"][1]["machine"] == "LINE-02"
    assert payload["top_machines"][1]["total_duration"] is None
    assert payload["top_reasons"][0]["reason"] == "BLADE_CHANGE"
    assert payload["total_orders"] == 2
    assert payload["summary_by_type"] == {
        "PM01": {"count": 1},
        "PM02": {"count": 1},
    }
    assert payload["summary_by_phase"] == {
        "CLOSED": {"count": 1},
        "RELEASED": {"count": 1},
    }
    assert payload["total_notifications"] == 3
    assert payload["breakdown_count"] == 1
    assert payload["summary_by_equipment"] == {
        "EQ-001": {"count": 2},
        "EQ-002": {"count": 1},
    }
    encoded = json.dumps(payload).lower()
    for forbidden in (
        "ernam",
        "aenam",
        "addr",
        "mcname1",
        "mcstreet",
        "namelist",
        "user4",
    ):
        assert forbidden not in encoded
    assert "results_truncated" in payload["findings"]
    assert payload["warning"]


def test_downtime_pm_formatter_empty_and_all_none_durations():
    payload = format_downtime_pm_response(
        shoplogix_records=(
            ShoplogixDowntimeRecord(machine="M-1", reason="R-1", total_duration=None),
        ),
        pm_order_records=(),
        pm_notification_records=(),
        filters={"source": "shoplogix"},
        truncated=False,
        demo=False,
    )
    assert payload["status"] == "ok"
    assert payload["total_duration"] is None
    assert payload["total_occurrences"] == 0

    empty = format_downtime_pm_response(
        shoplogix_records=(),
        pm_order_records=(),
        pm_notification_records=(),
        filters={"source": "all"},
        truncated=False,
        demo=False,
    )
    assert empty["status"] == "no_matching_evidence"
    assert empty["total_duration"] is None
    assert empty["total_orders"] == 0
    assert empty["total_notifications"] == 0
    assert empty["warning"]


# --- demo fixtures --------------------------------------------------------


def test_demo_diagnostic_methods_honor_filters_and_truncation():
    catalog = DemoCatalog()
    assert catalog.operational_logs_available() is True

    freshness = catalog.fetch_dataset_freshness(datasets=("rim_stock", "vmb51"))
    assert [record.dataset for record in freshness] == ["rim_stock", "vmb51"]
    with pytest.raises(SynapseQueryError) as exc:
        catalog.fetch_dataset_freshness(datasets=("unknown",))
    assert exc.value.code == "invalid_datasets"

    stock_rows, stock_truncated = catalog.fetch_pt_stock_anomalies(
        material_id="10012345", max_rows=1
    )
    assert [r.snapshot_date for r in stock_rows] == ["2026-01-20"] and not stock_truncated
    with pytest.raises(SynapseQueryError) as exc:
        catalog.fetch_pt_stock_anomalies()
    assert exc.value.code == "unbounded_query"

    label_rows, label_truncated = catalog.fetch_label_anomalies(
        plant="a060", max_rows=10,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert label_rows and label_truncated is False
    with pytest.raises(SynapseQueryError) as exc:
        catalog.fetch_label_anomalies()
    assert exc.value.code == "unbounded_query"
    with pytest.raises(SynapseQueryError) as exc:
        catalog.fetch_label_anomalies(plant="a060")
    assert exc.value.code == "invalid_window"
    boundary, _ = catalog.fetch_label_anomalies(
        plant="A061", max_rows=10,
        window_start="2026-01-08", window_end="2026-01-09",
    )
    assert [row.manufacture_date for row in boundary] == ["2026-01-08"]
    end_excluded, _ = catalog.fetch_label_anomalies(
        plant="A061", max_rows=10,
        window_start="2026-01-01", window_end="2026-01-08",
    )
    assert end_excluded == ()

    downtime, downtime_truncated = catalog.fetch_shoplogix_downtime(
        window_start="2026-01-01",
        window_end="2026-02-01",
        plant="a060",
        max_rows=1,
    )
    assert len(downtime) == 1 and downtime_truncated is True
    assert all(record.plant == "A060" for record in downtime)

    orders, orders_truncated = catalog.fetch_sap_pm_orders(
        window_start="2026-01-01",
        window_end="2026-02-01",
        equipment="EQ-001",
        max_rows=10,
    )
    assert orders and orders_truncated is False
    assert all(record.equipment_id == "EQ-001" for record in orders)

    notifications, notif_truncated = catalog.fetch_sap_pm_notifications(
        window_start="2026-01-01",
        window_end="2026-02-01",
        max_rows=10,
    )
    assert notifications and notif_truncated is False
    assert any(record.breakdown is True for record in notifications)
    assert any(record.breakdown is False for record in notifications)

    for method in (
        catalog.fetch_shoplogix_downtime,
        catalog.fetch_sap_pm_orders,
        catalog.fetch_sap_pm_notifications,
    ):
        with pytest.raises(SynapseQueryError) as exc:
            method(
                window_start="2026-01-01",
                window_end="2026-02-02",
            )
        assert exc.value.code == "invalid_window"


@pytest.mark.parametrize("marker", ["000001", "199912", "210101", "202613"])
def test_invalid_month_is_unavailable(marker):
    record = DatasetFreshnessRecord("rim_stock", "BW.RIM", marker, "calmonth", True)
    result = format_freshness_response(records=[record], reference_date=date(2026, 1, 1), demo=True)
    assert result["datasets"][0]["state"] == "empty_or_unavailable"


def test_expiration_on_snapshot_day():
    row = PtStockRecord(snapshot_date="2026-01-01", expiration_date="2026-01-01")
    assert classify_stock_anomaly_codes(row, expiring_within_days=0) == ["expiring_soon"]


def test_demo_event_window_and_fragments():
    fetch = DemoCatalog().fetch_shoplogix_downtime
    args = dict(plant="06", area="ill", machine="ne-0")
    (one,), _ = fetch(window_start="2026-01-10", window_end="2026-01-12", **args)
    assert one.date_min == one.date_max == "2026-01-10" and one.total_occurrences == 1
    (both,), _ = fetch(window_start="2026-01-10", window_end="2026-01-13", **args)
    assert both.total_occurrences == 2 and both.total_duration == 45
    assert fetch(window_start="2026-01-11", window_end="2026-01-12") == ((), False)


def test_demo_pm_only_start_date():
    assert DemoCatalog().fetch_sap_pm_orders(
        window_start="2026-01-11", window_end="2026-01-20"
    ) == ((), False)


def test_demo_global_snapshot_and_stock_order(monkeypatch):
    def row(plant, day, lot, blocked):
        return PtStockRecord(plant=plant, snapshot_date=day, lot=lot, blocked_stock=blocked)
    monkeypatch.setattr("synapse_reader.demo._PT_STOCK_FIXTURES", (
        row("A060", "2026-01-10", "Z", 2), row("A060", "2026-01-10", "A", 3),
        row("A061", "2026-01-11", "B", 1),
    ))
    fetch = DemoCatalog().fetch_pt_stock_anomalies
    (first,), more = fetch(plant="A060", snapshot_date="2026-01-10", max_rows=1)
    assert first.lot == "A" and more
    assert fetch(plant="A060") == ((), False)


def test_demo_labels_filter_then_order_before_cap(monkeypatch):
    def row(day, number, shipping="pending"):
        return EmittedLabelRecord(plant="A060", manufacture_date=day, label_number=number,
                                  net_weight_kg=1, shipping_status=shipping)
    monkeypatch.setattr("synapse_reader.demo._EMITTED_LABEL_FIXTURES", (
        row("2026-01-12", "4", "SHIPPED"), row("2026-01-11", "1"),
        row("2026-01-11", "2"), row("2026-01-10", "3"),
    ))
    (first,), more = DemoCatalog().fetch_label_anomalies(
        plant="A060", max_rows=1,
        window_start="2026-01-01", window_end="2026-02-01",
    )
    assert first.label_number == "2" and more


def test_freshness_parses_datetime_markers():
    records = [
        DatasetFreshnessRecord("vmb51", "IND.vMB51", "2026-01-30T12:00:00", "date", True),
        DatasetFreshnessRecord("pt_stock", "BW.Stock", "2026-01-30 08:15:00", "date", True),
    ]
    payload = format_freshness_response(
        records=records, reference_date=date(2026, 2, 1), demo=False
    )
    by_dataset = {item["dataset"]: item for item in payload["datasets"]}
    assert by_dataset["vmb51"]["state"] == "fresh"
    assert by_dataset["vmb51"]["age_days"] == 2
    assert by_dataset["pt_stock"]["state"] == "fresh"
    assert by_dataset["pt_stock"]["age_days"] == 2


@pytest.mark.parametrize("marker", ["2026-1-30", "2026-01-30Tbad"])
def test_freshness_rejects_malformed_date_markers(marker):
    record = DatasetFreshnessRecord("vmb51", "IND.vMB51", marker, "date", True)
    payload = format_freshness_response(
        records=[record], reference_date=date(2026, 2, 1), demo=False
    )
    assert payload["datasets"][0]["state"] == "empty_or_unavailable"


def test_freshness_records_failure_code_unavailable_and_status():
    failed = DatasetFreshnessRecord(
        "pt_stock", "BW.Stock", None, "date", False, "source_error"
    )
    healthy = DatasetFreshnessRecord(
        "vmb51", "IND.vMB51", "2026-01-30", "date", True
    )
    payload = format_freshness_response(
        records=[failed, healthy], reference_date=date(2026, 2, 1), demo=False
    )
    by_dataset = {item["dataset"]: item for item in payload["datasets"]}
    assert by_dataset["pt_stock"]["state"] == "unavailable"
    assert by_dataset["pt_stock"]["failure_code"] == "source_error"
    assert payload["status"] == "ok"
    assert payload["summary_by_state"]["unavailable"]["count"] == 1

    all_down = format_freshness_response(
        records=[
            DatasetFreshnessRecord(
                "pt_stock", "BW.Stock", None, "date", False, "source_timeout"
            ),
            DatasetFreshnessRecord("vmb51", "IND.vMB51", None, "date", False),
        ],
        reference_date=date(2026, 2, 1),
        demo=False,
    )
    assert all_down["status"] == "no_matching_evidence"
    assert all_down["summary_by_state"]["unavailable"]["count"] == 1

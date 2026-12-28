"""Daily coverage, notice chronology, and the limits of volume-only evidence."""
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from urllib.parse import urlsplit

import pytest

from core import regulatory_guardrail as guard
from core.db_helper import db_session
from core.disposal_stock_engine import (
    DisposalStockEngine, DisposalUnfreezeDynamics, DisposalWarningStateMachine,
)

DAY = "2026-12-24"
OTC = "tpex_disposal_information"
NOTE = "tpex_trading_warning_information"


@pytest.fixture
def feeds(monkeypatch):
    monkeypatch.setattr(guard, "market_now", lambda: datetime(2026, 12, 24, 18))
    twse = {"stat": "OK", "title": "交易資訊（115/12/24 至 115/12/24）", "count": 1, "total": 1}
    otc = {
        "Date": "1151223", "SecuritiesCompanyCode": "3259", "CompanyName": "甲",
        "DispositionPeriod": "1151224~1151231", "DisposalCondition": "單筆達 5 張 (約每25分鐘撮合一次)",
    }
    sources = {
        "notice": dict(twse, fields=["日期", "注意交易資訊", "證券代號", "證券名稱"],
                       data=[["115年12月24日", "六日價格變動", "1795", "乙"]]),
        "punish": dict(twse, fields=["處置措施", "證券名稱", "證券代號", "公布日期", "處置起迄時間", "處置內容"],
                       data=[["第一次處置", "乙", "1795", "115/12/17", "115/12/18～115/12/24", "約每二分鐘撮合一次"]]),
        OTC: [
            otc,
            dict(otc, SecuritiesCompanyCode="6241", Date="1151220", DispositionPeriod="1151222~1151224",
                 DisposalCondition="每5分鐘集合競價"),
            dict(otc, SecuritiesCompanyCode="6241", Date="1151222", DispositionPeriod="1151223~1151230",
                 DisposalCondition="每 ２ 分鐘撮合一次"),
            dict(otc, SecuritiesCompanyCode="5678", DispositionPeriod="1151228~1160108"),
        ],
        NOTE: [{"Date": "1151224", "SecuritiesCompanyCode": "3558", "CompanyName": "丙",
                "TradingInformation": "成交量變化"}],
    }
    seen = []

    def fetch(url):
        feed = urlsplit(url).path.split("/")[-1]
        seen.append(feed)
        if feed in ("notice", "punish"):
            assert url == f"{guard.TWSE}{feed}?response=json&startDate=20261224&endDate=20261224"
        else:
            assert url == guard.TPEX + feed
        return sources[feed]

    monkeypatch.setattr(guard, "_fetch", fetch)
    return sources, seen


@pytest.fixture
def snapshot(tmp_path, feeds):
    path = tmp_path / "private" / "test.db"
    assert guard.sync_regulatory_status(path) == 4
    return path


def test_distinct_sources_multiple_periods_and_precedence(snapshot, feeds):
    assert feeds[1] == ["notice", "punish", NOTE, OTC]
    with db_session(snapshot, readonly=True) as db:
        assert db.execute("SELECT * FROM regulatory_coverage").fetchone()[1:5] == (1, 1, 1, 4)
    engine = DisposalStockEngine(snapshot)
    active = engine.get_market_snapshot()
    assert active["coverage"] == "COMPLETE" and active["count"] == 3
    assert [r["symbol"] for r in active["disposals"]] == ["1795", "3259", "6241"]
    assert engine.get_all_active_disposals() == active["disposals"]
    assert engine._get_db_disposal("1795")["status"] == "DISPOSITION"
    last = engine.get_disposal_status("1795.tw", DAY)
    assert last["announced_on"] == "2026-12-17"
    assert last["start_date"] == "2026-12-18" and last["end_date"] == DAY
    assert last["days_remaining"] == 0 and last["days_unit"] == "calendar"
    assert last["disposal_level"] == 1 and last["interval_minutes"] == 2
    assert [row["status"] for row in last["notices"]] == ["DISPOSITION", "WARNING"]
    assert engine.get_disposal_status("3259.TWO")["matching_mode"] == "25_MIN_CALL_AUCTION"
    assert [n["interval_minutes"] for n in engine.get_disposal_status("6241")["notices"]] == [2, 5]
    assert guard.check_regulatory_risk("3558", snapshot)["risk_multiplier"] == .5
    for code in ("2330", "5678"):
        risk = guard.check_regulatory_risk(code, snapshot)
        assert risk["status"] == "NORMAL" and risk["risk_multiplier"] == 1
    for code in ("", None, "GOOG", "2330.TW.Other"):
        assert guard.check_regulatory_risk(code, snapshot)["is_disqualified"]


def test_no_future_reads_stale_warning_or_perpetual_freeze(snapshot):
    engine = DisposalStockEngine(snapshot)
    assert engine.get_market_snapshot("2026-12-23")["count"] is None
    assert engine._get_db_disposal("1795", "2026-12-23") is None
    for code in ("3558", "1795"):
        assert engine.get_disposal_status(code, "20261225")["status"] == "DATA_UNAVAILABLE"
    known = engine.get_disposal_status("3259", "2026-12-31")
    assert known["coverage"] == "PARTIAL" and known["is_disposed"]
    assert engine.get_disposal_status("3259", "2027-01-01")["is_disposed"] is None
    assert engine.get_disposal_status("3259", "invalid")["status"] == "DATA_UNAVAILABLE"
    assert guard.check_regulatory_risk("3259", snapshot, "invalid")["is_disqualified"]


@pytest.mark.parametrize("defect", [
    "empty", "old_tpex", "future", "no_code", "row_length", "duplicate", "no_name", "missing_period",
    "reversed", "partial", "missing_field", "wrong_day", "unavailable", "wrong_count", "wrong_total",
    "empty_otc_warning", "empty_otc_dispositions", "wrong_shape", "corrupt", "future_twse", "blank_details", "unexpected_day",
])
def test_outage_or_invalid_feed_preserves_the_last_valid_observations(snapshot, feeds, defect, monkeypatch):
    sources, _ = feeds
    tw, otc = sources["punish"], sources[OTC][0]
    baseline = guard.regulatory_snapshot(snapshot)
    if defect == "empty":
        sources["notice"] = None
    elif defect == "old_tpex":
        sources[NOTE][0]["Date"] = "1151223"
    elif defect == "future":
        otc["Date"] = "1151228"
    elif defect == "no_code":
        otc.pop("SecuritiesCompanyCode")
    elif defect == "row_length":
        tw["data"][0].pop()
    elif defect == "duplicate":
        tw["fields"].append("證券代號")
    elif defect == "no_name":
        otc["CompanyName"] = ""
    elif defect == "missing_period":
        otc.pop("DispositionPeriod")
    elif defect == "reversed":
        otc["DispositionPeriod"] = "1151231~1151224"
    elif defect == "partial":
        otc["DispositionPeriod"] = "1151224～"
    elif defect == "missing_field":
        tw["fields"][0] = "其他"
    elif defect == "wrong_day":
        tw["title"] = "115/12/23"
    elif defect == "unavailable":
        tw["stat"] = "無資料"
    elif defect == "wrong_count":
        tw["count"] = 2
    elif defect == "wrong_total":
        tw["total"] = 4
    elif defect == "empty_otc_warning":
        sources[NOTE] = []
    elif defect == "empty_otc_dispositions":
        sources[OTC] = []
    elif defect == "wrong_shape":
        sources[OTC] = {"data": []}
    elif defect == "corrupt":
        sources[NOTE] = [[]]
    elif defect == "future_twse":
        tw["data"][0][3] = "115/12/25"
    elif defect == "blank_details":
        otc["DisposalCondition"] = {}
    else:
        monkeypatch.setattr(guard, "fetch_tpex_disposition", lambda day: [{"date": "2026-12-23"}])
    with pytest.raises(guard.RegulatoryDataError):
        guard.sync_regulatory_status(snapshot)
    assert guard.regulatory_snapshot(snapshot) == baseline


def test_twse_counts_securities_and_notices_separately(snapshot, feeds):
    tw = feeds[0]["punish"]
    tw["total"] = 2
    tw["data"].append(["第二次處置", "乙", "1795", "115/12/23", "115/12/24～115/12/31", "每二十分鐘撮合"])
    assert guard.sync_regulatory_status(snapshot) == 4
    result = guard.check_regulatory_risk("1795", snapshot)
    assert len(result["notices"]) == 3
    assert result["disposal_level"] == 2 and result["interval_minutes"] == 20


def test_failure_mid_transaction_rolls_back_all_three_tables(snapshot, feeds):
    before = guard.regulatory_snapshot(snapshot)
    with db_session(snapshot) as db:
        db.execute("""CREATE TRIGGER stop_refresh BEFORE INSERT ON regulatory_coverage
                      BEGIN SELECT RAISE(ABORT, 'disk full'); END""")
    feeds[0][OTC][0]["SecuritiesCompanyCode"] = "4100"
    with pytest.raises(sqlite3.IntegrityError, match="disk full"):
        guard.sync_regulatory_status(snapshot)
    assert guard.regulatory_snapshot(snapshot) == before
    assert DisposalStockEngine(snapshot)._get_db_disposal("4100") is None


@pytest.mark.parametrize("sql", [
    "DELETE FROM regulatory_coverage",
    "UPDATE regulatory_coverage SET tpex_warnings = 12",
    "DELETE FROM regulatory_notices WHERE stock_id='6241'",
    "UPDATE regulatory_notices SET status='NORMAL'",
    "UPDATE regulatory_notices SET announced_on='2027-01-01'",
    "UPDATE regulatory_notices SET start_date='2027-01-01'",
    "UPDATE regulatory_notices SET period='1151231' WHERE stock_id='3259'",
    "UPDATE regulatory_notices SET interval_minutes=99999",
])
def test_damaged_observations_never_grant_clearance(snapshot, sql):
    with db_session(snapshot) as db:
        db.execute(sql)
    assert guard.check_regulatory_risk("2330", snapshot)["is_disqualified"]
    positive = DisposalStockEngine(snapshot).get_disposal_status("1795")
    assert positive["coverage"] == "PARTIAL" and positive["is_disposed"]
    assert positive["announced_on"] is positive["interval_minutes"] is positive["disposal_level"] is None


def test_unverified_legacy_attention_count_is_not_a_disposition(tmp_path):
    path = tmp_path / "legacy.db"
    with db_session(path) as db:
        guard._init_regulatory_db(db)
        db.executemany("""INSERT INTO regulatory_status VALUES (?,?,?,?,?,?,?,?,?)""", [
            (DAY, "4444", "甲", "DISPOSITION", "5_MIN", DAY, "五次注意", "TPEx", DAY),
            (DAY, "5678", "乙", "DISPOSITION", "5_MIN", "1151222~1151228", "處置", "TWSE", DAY),
            ("2026-12-23", "5678", "乙", "DISPOSITION", "5_MIN", "1151222~1151228", "處置", "TWSE", DAY),
            (DAY, "7654", "丙", "WARNING", "WARNING", DAY, "注意", "TPEx", DAY),
            (DAY, "9999", "丁", "NORMAL", None, DAY, "", "TWSE", DAY),
        ])
    engine = DisposalStockEngine(path)
    assert engine.get_disposal_status("4444", DAY)["is_disposed"] is None
    valid, = engine.get_all_active_disposals(DAY)
    assert valid["symbol"] == "5678" and len(valid["notices"]) == 1
    assert valid["matching_mode"] is None
    assert engine.get_disposal_status("7654", DAY)["status"] == "WARNING"
    assert guard.check_regulatory_risk("9999", path, DAY)["is_disqualified"]


def test_taipei_day_unambiguous_syntax_and_safe_empty_store(tmp_path, monkeypatch):
    path = tmp_path / "missing.db"
    assert guard.session_day(datetime(2026, 12, 23, 18, tzinfo=timezone.utc)) == DAY
    assert guard.session_day(date(2026, 12, 24)) == DAY
    assert guard.session_day("2026/12/24") == DAY
    assert guard.parse_period("115/12/31~116/01/07") == ("2026-12-31", "2027-01-07")
    for period in ("115/02/30", "115/01/01~invalid", "115/01/01 至", "2025.02.29"):
        assert guard.parse_regulatory_end_date(period) is None
    engine = DisposalStockEngine(path)
    assert engine._get_db_disposal("2330", DAY) is None
    assert engine.get_market_snapshot(DAY)["count"] is None
    assert not path.exists()
    path.write_bytes(b"corrupt database")
    assert engine._get_db_disposal("2330", DAY) is None
    assert engine.get_disposal_status("2330", DAY)["is_disposed"] is None
    with pytest.raises(guard.RegulatoryDataError, match="offline"):
        guard.sync_regulatory_status(path)
    monkeypatch.delenv("QUANTOS_OFFLINE")
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    with pytest.raises(guard.RegulatoryDataError, match="offline"):
        guard.sync_regulatory_status(path)


@pytest.mark.parametrize("content,expected", [
    ("約每二分鐘撮合一次", 2), ("每二十五分鐘撮合", 25), ("每約 十 分鐘集合競價", 10),
    ("每 5 分鐘撮合，每 20 分鐘撮合", None), ("達20張預收款券", None),
    ("每一二分鐘撮合", None), ("每兩分鐘撮合", 2), ("每二十十七分鐘撮合", None),
    ("每000分鐘撮合", None), ("每 999 分鐘撮合", None),
])
def test_announcement_terms_are_explicit_and_unambiguous(content, expected):
    assert guard._interval(content) == expected


@pytest.fixture
def volume(monkeypatch):
    from core.data_provider import DataProvider

    records = {
        "dates": [(date(2026, 12, 4) + timedelta(days=i)).isoformat() for i in range(22)],
        "h": [105.] * 22, "l": [95.] * 22, "c": [99.] + [100.] * 21,
        "v": [1_000_000] + [500_000] * 20 + [50_000_000],
    }
    monkeypatch.setattr(DataProvider, "_load_cached_kline", lambda code, suffixes: (records, ".TW"))
    return records


def test_no_future_volume_no_auction_forecast(tmp_path, volume):
    engine = DisposalStockEngine(tmp_path / "empty.db")
    scenario = engine.calculate_amii_and_slippage("2330.tw", 10.0, False, DAY)
    assert scenario["status"] == "PARTIAL" and scenario["action"] == "SELL"
    assert scenario["samples"] == 20 and scenario["price_date"] == DAY
    assert scenario["adv_lots"] == 500 and scenario["order_share_pct"] == 2
    assert scenario["amihud_pct_per_100m"] == pytest.approx((100 / 99 - 1) * 100 / .5 / 20)
    for k in ("slippage_pct", "expected_execution_price", "amii_imbalance_bps", "daily_auction_cycles"):
        assert scenario[k] is None
    assert engine.calculate_amii_and_slippage("2330", 1, True, "2026-12-23")["status"] == "DATA_UNAVAILABLE"


@pytest.mark.parametrize("defect", ["empty", "length", "dates", "duplicate", "zero", "nan", "bad_high", "missing"])
def test_incomplete_bars_omit_the_comparison(volume, defect):
    if defect == "empty":
        volume.clear()
    elif defect == "length":
        volume["v"].pop()
    elif defect == "dates":
        volume["dates"][2] = "invalid"
    elif defect == "duplicate":
        volume["dates"][3] = volume["dates"][2]
    elif defect == "zero":
        volume["v"][6] = 0
    elif defect == "nan":
        volume["c"][9] = float("nan")
    elif defect == "bad_high":
        volume["h"][13] = 89
    else:
        volume.pop("h")
    data = DisposalStockEngine().calculate_amii_and_slippage("2330", 10, True, DAY)
    assert data["status"] == "DATA_UNAVAILABLE" and data.get("adv_lots") is None
    json.dumps(data, allow_nan=False)


@pytest.mark.parametrize("size", [None, -1, 0, .1, 1e10, True, float("nan"), float("inf"), "5"])
def test_invalid_sizes_rejected_before_reading_volume(size):
    with pytest.raises(ValueError):
        DisposalStockEngine().calculate_amii_and_slippage("2330", size, True, DAY)


def test_routes_observe_the_same_session_and_reject_invalid_requests(snapshot, volume, monkeypatch):
    from fastapi import HTTPException
    from api.routers import terminal

    monkeypatch.setattr("core.disposal_stock_engine.DB_PATH", snapshot)
    day = date.fromisoformat(DAY)
    single = terminal.get_terminal_disposal_stock_route
    market = terminal.get_terminal_disposal_market_route
    data = json.loads(single("3259", 100, day).body)
    current = json.loads(market(day).body)
    assert current["as_of_date"] == data["disposal_status"]["as_of_date"] == DAY
    assert current["count"] == 3 and data["disposal_status"]["interval_minutes"] == 25
    assert data["slippage_impact"]["order_share_pct"] == 20
    future = day + timedelta(days=1)
    for route, args in ((single, ("3259", 1, future)), (market, (future,)), (single, ("bad",)), (single, ("3259", .1))):
        with pytest.raises(HTTPException) as error:
            route(*args)
        assert error.value.status_code == 422


def test_attention_scenarios_preserve_unavailable_ratios():
    compare = DisposalWarningStateMachine.evaluate_attention_conditions
    assert compare([10] * 6, [50] * 6)["status"] == "DATA_UNAVAILABLE"
    partial = compare([10] * 7, [50] * 7)
    assert partial["attention_score"] is partial["is_attention_triggered"] is None
    assert partial["metrics"]["turnover_1d_pct"] is None
    assert partial["metrics"]["return_30d_pct"] is None
    series, sizes = [10] * 60 + [26], [100] * 61
    full = compare(series, sizes, [30] * 61, series, sizes, 1000, 0)
    assert full["status"] == "SCENARIO" and full["attention_score"] == 1
    assert full["metrics"]["amplitude_1d_pct"] == 40
    assert full["metrics"]["day_trade_ratio_1d_pct"] == 100
    bad = compare(series, sizes, [5], [15], [400] * 61, float("nan"))
    assert bad["status"] == "PARTIAL" and bad["observed_weight"] == .25
    assert bad["metrics"]["day_trade_ratio_1d_pct"] is None
    flat = compare([10] * 61, sizes, [10] * 61, [10] * 61, [0] * 61, 5000, 0)
    assert flat["is_attention_triggered"] is False


@pytest.mark.parametrize("counts", [(3, 1, 4), (4, 8, 6), (1, 10, 31), (15, 8, 15), (False, 0, 1)])
def test_inconsistent_observation_windows_rejected(counts):
    with pytest.raises(ValueError):
        DisposalWarningStateMachine.evaluate_disposal_escalation_risk(*counts)


def test_frequency_rules_are_independent_of_actual_order_terms():
    scenario = DisposalWarningStateMachine.evaluate_disposal_escalation_risk
    for counts in [(1, 6, 10), (3, 5, 12)]:
        case = scenario(*counts)
        assert case["triggers"] and case["disposal_probability_pct"] is case["matching_cycle_minutes"] is None
    assert not scenario(1, 4, 11)["triggers"]


def test_signed_trade_statistic_rejects_bad_range_and_direction():
    measure = DisposalUnfreezeDynamics.calculate_dump_index
    for direction in (True, 0, None):
        assert measure([20], [20], [direction], 21, 19, 20)["dump_index"] is None
    assert measure([20], [20], [-1], 20, 20, 20)["dump_index"] is None
    assert measure([20], [20], [1], 21, 19, 21)["dump_index"] == 0
    assert measure([1, 1], [21, 19], [-1, 1], 21, 19, 20)["dump_index"] == .25

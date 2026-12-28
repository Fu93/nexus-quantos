"""End-to-end EPS units, dated valuation inputs and refusal boundaries."""
from datetime import date, timedelta
import json
from pathlib import Path
import shutil

import pytest

from api.services.terminal_financial_service import TerminalFinancialService
from core import market_data_sync as sync
from core import pit_engine as pit
from core import revenue_history
from core.data_provider import DataProvider
from core.db_helper import db_session
from core.pit_engine import PITFinancialService as Reports
from core.pit_engine import PointInTimeCalendar as Calendar


SNAPSHOT = Path(__file__).resolve().parents[1] / "examples/demo_snapshot"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(pit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(pit, "DB_PATH", str(data / "institutional.db"))
    monkeypatch.setattr(sync, "DATA_DIR", str(data))
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: None)
    monkeypatch.setattr(DataProvider, "get_kline", lambda *a, **kw: pytest.fail("Unexpected price download"))
    monkeypatch.setattr(revenue_history, "market_today", lambda: date(2026, 12, 26))
    return data


def copy_demo(folder, monkeypatch):
    shutil.copyfile(SNAPSHOT / "institutional_demo.db", pit.DB_PATH)
    data = json.loads((SNAPSHOT / "tw_cache/2330_TW.json").read_text())
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: (data["dates"], data["c"]))
    return data


def test_three_quarters_are_neither_one_quarter_nor_four(folder, monkeypatch):
    copy_demo(folder, monkeypatch)
    assert Reports.get_pit_quarterly_eps("2330", "2026-11-13") == []
    q = Reports.get_pit_quarterly_eps("2330.TW", "2026-11-14")[0]
    assert q["quarter_str"] == "2026Q3"
    assert q["eps"] == q["eps_ytd"] == 78.75
    assert q["eps_quarter"] is q["eps_ttm"] is None
    assert q["eps_annualized"] == 105.0
    assert Reports.get_pit_quarterly_eps("2330", quarters=0) == []
    factors = Reports.resolve_pit_fundamentals("2330", "2026-11-14")
    assert factors["eps_q"] is None and factors["eps_ytd"] == 78.75
    observed = Reports.resolve_pit_fundamentals("2330", "2026-11-14", {"eps_quarter": "2026Q3", "eps_q": 20})
    assert observed["eps_q"] == 20 and observed["eps_ytd"] == 78.75


@pytest.mark.parametrize("tag", ["2026Q0", "2026Q5", "2026Q4", "2027Q1", "2026-03", "badQ3"])
def test_all_eps_conventions_reject_future_or_unknown_periods(tag, folder):
    fields = ("eps_q", "eps_qq", "eps_ttm", "eps_ytd", "eps_annualized")
    row = {"eps_quarter": tag, **dict.fromkeys(fields, 7)}
    clean = Reports.resolve_pit_fundamentals("2330", "2026-12-22", row)
    assert all(clean[k] is None and row[k] == 7 for k in fields)
    assert clean["pit_stripped_future_quarter"] == tag


@pytest.mark.parametrize("y,q,day", [
    (2025, 4, "2026-03-31"), (2026, 1, "2026-05-15"), (2026, 2, "2026-08-14"), (2026, 3, "2026-11-14"),
])
def test_filing_cutoff_inclusive_and_calendar_rollover(y, q, day):
    prior = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    assert Calendar.get_quarterly_deadline(y, q) == day
    assert not Calendar.is_quarterly_available(y, q, prior)
    assert Calendar.is_quarterly_available(y, q, day)
    assert Calendar.get_available_quarter(day) == (y, q)
    assert Calendar.get_available_quarter(prior) == ((y, q - 1) if q > 1 else (y - 1, 4))


def test_month_rollover_and_bad_tags_fail_closed():
    assert Calendar.get_revenue_deadline("2025-12") == "2026-01-10"
    assert Calendar.get_available_revenue_month("2026-01-09") == "2025-11"
    assert Calendar.get_available_revenue_month("2026-01-10") == "2025-12"
    for tag in ("2026-00", "2026-13", "2026-02-10", "unknown"):
        assert not Calendar.is_revenue_available(tag, "2027-01-01")


def test_legacy_cache_keeps_only_annual_estimates_in_reverse_period_order(folder):
    path = folder / "eps_monthly.json"
    path.write_text(json.dumps({"2330": [
        ["2025Q4", 4], ["2026Q4", 12], ["2026Q3", 20], ["2026Q3", 10],
        ["2026Q1", 0], ["2026Q2", "NaN"], ["2026Q6", 200], ["malformed", 3], None,
    ]}))
    rows = Reports.get_pit_quarterly_eps("2330", "2026-11-14", quarters=2)
    assert [(r["quarter_str"], r["eps_annualized"]) for r in rows] == [("2026Q3", 10), ("2026Q1", 0)]
    assert all(r["eps"] is None and r["eps_ttm"] is None and r["eps_quarter"] is None for r in rows)
    assert Reports.resolve_pit_fundamentals("2330", "2026-12-26")["eps_q"] is None
    path.write_text("unreadable")
    assert Reports.get_pit_quarterly_eps("2330", "2026-12-22") == []
    assert path.read_text() == "unreadable"


def test_statement_ingestion_preserves_loss_and_zero_and_filters_wrong_period(folder, monkeypatch):
    tw = {"公司代號": "2330", "年度": "115", "季別": "03", "基本每股盈餘（元）": "0.00",
          "營業利益（損失）": "0", "稅前淨利（淨損）": "4,000"}
    over = {"SecuritiesCompanyCode": "6488", "Year": "2026", "季別": "3", "基本每股盈餘": "(1.50)",
            "營業利益": "−200", "營業外收入及支出": "20"}

    def response(url, **kwargs):
        if kwargs.get("tpex"):
            return [over, None, {**over, "Year": "2026-02"}, {**over, "基本每股盈餘": "--"}]
        return [tw, {**tw, "季別": "3.5"}, {**tw, "基本每股盈餘（元）": "x4"},
                {**tw, "公司代號": "oops2330"}, "unexpected"]

    monkeypatch.setattr(sync, "_http_json", response)
    source = sync.MarketDataSync(pit.DB_PATH, str(folder / "market.db"))
    summary = source.sync_official_eps()
    assert summary["latest_period"] == "2026Q3" and summary["total_updated"] == 2
    assert summary["twse_count"] == summary["tpex_count"] == 1
    assert json.loads((folder / "eps_monthly.json").read_text()) == {"2330": [["2026Q3", 0]], "6488": [["2026Q3", -2]]}
    # An older cache must not override a zero or a loss.
    (folder / "eps_monthly.json").write_text(json.dumps({"2330": [["2026Q3", 50]]}))
    q = Reports.get_pit_quarterly_eps("2330", "2026-12-22")[0]
    assert q["eps_ytd"] == q["eps_annualized"] == q["op_income"] == 0
    assert q["pre_tax_income"] == 4000
    loss = Reports.get_pit_quarterly_eps("6488.TWO", "2026-12-22")[0]
    assert (loss["eps_ytd"], loss["eps_annualized"], loss["pre_tax_income"]) == (-1.5, -2.0, -180)
    assert Reports.get_pit_valuation_profile("6488")["valuation"]["reason"] == "NO_POSITIVE_EPS"


@pytest.mark.parametrize("eps,q,op,pbt,annual", [
    (3, 1, 90, 100, 12), (3, 1, 0, 100, 3), (3, 2, 50, 100, 4.5),
    (3, 2, None, 100, 6), (3, 3, None, None, 4), (3, 4, 50, 100, 3),
    (-1, 2, 0, 100, -2), (0, 3, 0, 100, 0),
])
def test_normalization_keeps_zero_operating_income_distinct_from_missing(eps, q, op, pbt, annual):
    assert sync.normalize_and_annualize_eps(eps, q, op, None, pbt) == annual


def test_annual_statement_and_first_quarter_have_exact_boundaries(folder):
    sync.MarketDataSync(pit.DB_PATH, str(folder / "market.db"))
    with db_session(pit.DB_PATH) as con:
        con.executemany("INSERT INTO eps_quarterly (code, year, season, eps, eps_annualized) VALUES ('1101', ?, ?, ?, ?)",
                        [(2025, 4, 6, 999), (2026, 1, 1.5, None), (2026, 2, 4, None)])
    half, first, annual = Reports.get_pit_quarterly_eps("1101", "2026-10-11")
    assert half["eps_annualized"] == 8 and half["eps_quarter"] is None
    assert first["eps_quarter"] == 1.5 and first["eps_annualized"] == 6
    assert annual["eps_ttm"] == annual["eps_annualized"] == 6
    assert Reports.resolve_pit_fundamentals("1101", "2026-05-16")["eps_q"] == 1.5


def test_historical_valuation_is_read_only_and_independent_of_todays_inputs(folder, monkeypatch):
    import core.macro_params
    import core.valuation_tracker

    data = copy_demo(folder, monkeypatch)
    monkeypatch.setattr(core.valuation_tracker, "get_tracker", lambda: pytest.fail("Valuation GET wrote a forecast"))
    monkeypatch.setattr(core.macro_params, "get_macro_params", lambda: pytest.fail("Read today's multiples"))
    profile = TerminalFinancialService.get_financials_pit("2330.TW", "2026-12-22")
    assert profile["status"] == "OK"
    assert profile["current_price"] == 2145 and profile["price_date"] == "2026-12-22"
    assert profile["pit_compliance"]["lookahead_bias_free"] is None
    assert profile["pit_compliance"]["basis"] == "filing_deadline_proxy"
    band = profile["pe_pb_bands"]
    assert band["data_points"] == len(data["dates"]) + 1
    assert band["basis"] == "constant_annualized_eps" and band["first_date"] == data["dates"][0]
    levels = band["pe_rivers"]
    assert [r["level"] for r in levels] == ["-2sigma", "-1sigma", "mean", "+1sigma", "+2sigma"]
    assert [r["target_price"] for r in levels] == sorted(r["target_price"] for r in levels)
    value = profile["valuation"]
    assert value["pe_range"] == [14, 18]
    assert 14 <= value["scenario_pe"] <= 18
    assert value["fair_base"] == pytest.approx(105 * value["scenario_pe"], abs=.05)
    assert value["fair_bear"] == 105 * 14 and value["fair_bull"] == 105 * 18
    assert value["fair_base"] != profile["current_price"] and value["reliability_score"] is None
    assert value["margin_of_safety_pct"] == pytest.approx(100 * (1 - 2145 / value["fair_base"]), abs=.005)
    assert value["upside_pct"] == pytest.approx(100 * (value["fair_base"] / 2145 - 1), abs=.005)
    previous = Reports.get_pit_valuation_profile("2330", "2026-12-21")
    assert previous["current_price"] == 2195 and previous["price_date"] == "2026-12-21"
    assert previous["pe_pb_bands"]["data_points"] == len(data["dates"])
    assert previous["valuation"]["fair_base"] == value["fair_base"]
    assert Reports.get_pit_valuation_profile("2330", "2026-12-09")["valuation"]["reason"] == "NO_REVENUE_GROWTH"
    assert Reports.get_pit_valuation_profile("2330", "2027-04-01")["valuation"]["reason"] == "STALE_EPS"
    assert Reports.get_pit_valuation_profile("2330", "2027-01-11")["valuation"]["reason"] == "STALE_REVENUE"
    assert Reports.get_pit_valuation_profile("2330", "2015-01-01")["status"] == "DATA_UNAVAILABLE"


def test_old_price_or_failed_estimate_has_no_discount_or_target(folder, monkeypatch):
    from core import valuation

    data = copy_demo(folder, monkeypatch)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: (data["dates"][:80], data["c"][:80]))
    old = Reports.get_pit_valuation_profile("2330", "2026-12-11")
    assert old["valuation"]["reason"] == "PRICE_BEFORE_INPUTS"
    assert old["status"] == "PARTIAL"
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: None)
    few = Reports.get_pit_valuation_profile("2330", "2026-12-22")
    assert few["current_price"] == 2145 and few["pe_pb_bands"] is None
    assert few["valuation"]["reason"] == "INSUFFICIENT_PRICES"
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: (data["dates"], data["c"]))
    monkeypatch.setattr(valuation, "forward_pe", lambda *a, **kw: None)
    failed = Reports.get_pit_valuation_profile("2330", "2026-12-22")
    assert failed["valuation"]["reason"] == "NO_SCENARIO"
    for result in (few, old, failed):
        assert all(result["valuation"][key] is None for key in (
            "fair_base", "fair_bull", "fair_bear", "upside_pct", "margin_of_safety_pct", "scenario_pe",
        ))


@pytest.mark.parametrize("corruption", ["length", "order", "date", "negative", "nan", "duplicate"])
def test_prices_never_shift_across_dates(corruption, folder, monkeypatch):
    days = [(date(2025, 1, 1) + timedelta(days=n)).isoformat() for n in range(520)]
    prices = [10 + n for n in range(520)]
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda code, days=None, d=days: (d, prices))
    assert Reports._load_prices_until("2330", days[20], 20) == list(range(11, 31))
    if corruption == "length":
        prices.pop()
    elif corruption == "order":
        days[8], days[9] = days[9], days[8]
    elif corruption == "date":
        days[8] = "2025-41-99"
    elif corruption == "negative":
        prices[8] = -1
    elif corruption == "nan":
        prices[8] = float("nan")
    else:
        days[8] = days[9]
    assert Reports._load_prices_until("2330", days[20], 20) == []


def test_frozen_cutoff_caps_future_dates_at_snapshot(folder, monkeypatch):
    copy_demo(folder, monkeypatch)
    (folder / "DEMO_SNAPSHOT.json").write_text('{"as_of_date":"2026-11-13"}')
    monkeypatch.setattr(revenue_history, "FROZEN_DEMO", True)
    profile = Reports.get_pit_valuation_profile("2330", "2027-02-06")
    assert profile["as_of_date"] == "2026-11-13" and profile["latest_pit_quarter"] is None
    assert profile["price_date"] <= profile["as_of_date"]
    assert Reports.get_pit_quarterly_eps("2330") == []


@pytest.mark.parametrize("bad", ["2026-11-31", "n/a", "2026-2-1", "20261005", "2026-10-20garbage", ""])
def test_api_requires_an_unambiguous_cutoff(bad):
    from fastapi.testclient import TestClient
    from app import app

    response = TestClient(app).get("/api/terminal/financials_pit/2330", params={"as_of_date": bad})
    assert response.status_code == 422 and "YYYY-MM-DD" in response.json()["detail"]

"""Point-in-time balances, share precision and absence of unobserved quantities."""
from datetime import date, datetime, timedelta
from pathlib import Path
import json

import pytest

from core import margin_chip_engine as credit
from core.db_helper import db_session
from core.margin_history import _init
from core.trading_calendar import previous_trading_day

DAY = "2026-12-22"


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "institutional.db"
    monkeypatch.setattr(credit, "market_now", lambda: datetime(2026, 12, 24, 18))
    monkeypatch.setattr(credit, "DB_PATH", path)
    with db_session(path) as db:
        _init(db)
        for j, d in enumerate((16, 17, 18, 21, 22, 23)):
            day = f"2026-12-{d}"
            db.execute("""INSERT INTO margin_daily (
                date,stock_id,market,margin_balance,margin_diff,margin_limit,
                short_balance,short_diff,short_limit,note,updated_at)
                VALUES (?, '2330','TWSE',?,?,500,?,?,100,'OX',?)""",
                       (day, 100 + j * 5, 5, 20 - 2 * j, -2, day))
            prior = 1_000_333 + j * 1001
            db.execute("""INSERT INTO sbl_daily VALUES (
                ?, '2330', '甲', 'TWSE', ?, 2000, 1000, 1, ?, 1399, ?, ?)""",
                       (day, prior, prior + 1001, (20 - j * 2) * 1000, day))
    return path


@pytest.fixture
def window():
    dates = [date.fromisoformat(DAY)]
    for _ in range(19):
        dates.append(previous_trading_day(dates[-1]))
    return [d.isoformat() for d in reversed(dates)], list(range(101, 121)), [500_000] * 20


def test_date_cutoff_rolling_changes_and_true_share_precision(database):
    p = credit.get_stock_margin_profile("2330.tw", database, as_of_date=DAY)
    assert p["date"] == DAY and p["history_count"] == 5
    assert p["margin_balance"] == 120 and p["short_balance"] == 12
    assert p["margin_utilization"] == 24 and p["short_margin_ratio"] == 10
    assert p["sbl_verified"] and p["sbl_balance_shares"] == 1_005_338
    assert p["sbl_balance"] == 1005.338 and p["sbl_limit"] == 1.399
    assert p["sbl_utilization"] is p["suspension_reason"] is None
    assert p["is_short_suspended"] and p["is_margin_suspended"]
    assert not p["is_trading_suspended"] and p["note_applies_to"] == "NEXT_SESSION"
    for n in (3, 5):
        assert p[f"margin_diff_{n}d"] == 5 * n
        assert p[f"short_diff_{n}d"] == -2 * n
        assert p[f"sbl_diff_{n}d"] == pytest.approx(1.001 * n)
    five = credit.get_margin_status("2330", as_of_date=DAY)
    assert five["margin_change_5d"] == 25 and five["short_change_5d"] == -10
    assert credit.get_stock_margin_profile("2330")["date"] == "2026-12-23"
    assert credit.get_stock_margin_profile("2330", as_of_date="2026-12-15") is None
    assert credit.get_stock_margin_profile("2330", as_of_date="bad") is None
    assert credit.get_margin_status("1111") is None
    json.dumps(p, allow_nan=False)


@pytest.mark.parametrize("lost", [16, 17, 18, 21])
def test_missing_sessions_never_become_shorter_windows(database, lost):
    with db_session(database) as db:
        db.execute("DELETE FROM margin_daily WHERE date = ?", (f"2026-12-{lost}",))
    p = credit.get_stock_margin_profile("2330", as_of_date=DAY)
    assert p["short_diff"] == -2
    assert p["short_diff_5d"] is p["margin_diff_5d"] is p["sbl_diff_5d"] is None
    assert p["short_diff_3d"] == (-6 if lost < 18 else None)


@pytest.mark.parametrize("change", [
    "market='TPEX'", "updated_at='wrong'", "adjustment_shares=2",
    "short_shares=100", "returned_shares=-10", "balance_shares=0",
])
def test_lending_file_must_reconcile_before_use(database, window, change):
    with db_session(database) as db:
        db.execute(f"UPDATE sbl_daily SET {change} WHERE date=?", (DAY,))
    p = credit.get_stock_margin_profile("2330", as_of_date=DAY)
    assert not p["sbl_verified"]
    assert p["sbl_balance"] is p["sbl_limit"] is p["sbl_diff_3d"] is None
    assert p["short_balance"] == 12 and p["short_diff_3d"] == -6
    q = credit.calc_short_squeeze_model("2330", 120, *window)
    assert q["total_short_lots"] is q["days_to_cover"] is q["ssi"] is None


def test_measured_zero_differs_from_unknown(database):
    with db_session(database) as db:
        db.execute("""UPDATE sbl_daily SET previous_shares=0, sold_shares=0, returned_shares=0,
                      adjustment_shares=0, balance_shares=0 WHERE date=?""", (DAY,))
        db.execute("""UPDATE margin_daily SET margin_balance=0, margin_limit=0, short_diff=NULL,
                      margin_diff=5, note=NULL WHERE date=?""", (DAY,))
    p = credit.get_stock_margin_profile("2330", as_of_date=DAY)
    assert p["sbl_balance"] == p["sbl_diff"] == p["margin_balance"] == 0
    assert p["margin_utilization"] is p["short_margin_ratio"] is p["is_margin_suspended"] is None
    assert p["short_diff"] is p["short_diff_3d"] is p["margin_diff"] is None
    assert p["regime_desc"] is None
    with db_session(database) as db:
        db.execute("UPDATE margin_daily SET margin_balance=-1, short_balance='bad' WHERE date=?", (DAY,))
    assert credit.get_stock_margin_profile("2330", as_of_date=DAY) is None


def test_frozen_single_day_preserves_unknown_lending_and_multiday_changes():
    db = Path(__file__).resolve().parents[1] / "examples/demo_snapshot/institutional_demo.db"
    p = credit.get_stock_margin_profile("2330", db, as_of_date=DAY)
    assert p["date"] == DAY and p["history_count"] == 1
    assert (p["margin_balance"], p["short_balance"], p["short_margin_ratio"]) == (27968, 24, .09)
    assert (p["margin_diff"], p["short_diff"]) == (555, -2)
    assert not p["sbl_verified"]
    assert p["sbl_balance"] is p["sbl_sell"] is p["sbl_pressure"] is p["sbl_utilization"] is None
    assert p["short_diff_3d"] is p["short_diff_5d"] is p["margin_diff_3d"] is p["margin_diff_5d"] is None


def test_missing_or_malformed_table_never_creates_a_profile(tmp_path):
    path = tmp_path / "absent.db"
    assert credit.get_margin_status("2330", path) is None and not path.exists()
    path.write_bytes(b"failed import")
    assert credit.get_stock_margin_profile("2330", path) is None


def test_complete_ratio_and_shares(database, window):
    data = credit.calc_short_squeeze_model("2330", 120, *window)
    assert data["status"] == "SCENARIO" and data["date"] == DAY
    assert data["price_location_pct"] == 100 and data["adv_lots"] == 500
    assert data["days_to_cover"] == pytest.approx(1017.338 / 500)
    assert data["ssi"] == 36
    assert credit.calc_short_squeeze_model("2330", 120) is None
    assert credit.calc_short_squeeze_model("2366", 120, *window) is None


@pytest.mark.parametrize("bad", ["zero", "missing", "duplicate", "length", "hole", "invalid_day", "nonfinite", "future"])
def test_volume_requires_twenty_consecutive_trading_dates(database, window, bad):
    dates, closes, volumes = window
    if bad == "zero":
        volumes[7] = 0
    elif bad == "missing":
        volumes[3] = None
    elif bad == "duplicate":
        dates[5] = dates[6]
    elif bad == "length":
        volumes.pop()
    elif bad == "hole":
        dates[0] = (date.fromisoformat(dates[0]) - timedelta(days=6)).isoformat()
    elif bad == "invalid_day":
        dates[7] = "unknown"
    elif bad == "nonfinite":
        volumes[5] = float("inf")
    else:
        dates[-1] = "2026-12-24"
    data = credit.calc_short_squeeze_model("2330", 120, *window)
    if bad == "future":
        assert data is None
    else:
        assert data["days_to_cover"] is data["adv_lots"] is data["ssi"] is None


@pytest.mark.parametrize("bad", ["flat", "price", "mismatch", "length"])
def test_no_implicit_midpoint_on_bad_prices(database, window, bad):
    dates, closes, volumes = window
    if bad == "flat":
        closes[:] = [120] * 20
    if bad == "price":
        closes[10] = None
    if bad == "length":
        closes.pop(3)
    result = credit.calc_short_squeeze_model("2330", 115 if bad == "mismatch" else 120, *window)
    assert result["days_to_cover"] is not None
    assert result["price_location_pct"] is result["ssi"] is None


def test_cached_cost_scenario_reports_the_exact_observation_window(monkeypatch):
    from core.data_provider import DataProvider
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda code: (["2026-12-21", DAY], [90, 110]))
    model = credit.calculate_margin_liquidation_ladder("2330.TW", 100)
    assert model["cost_observations"] == 2 and model["cost_start"] == "2026-12-21" and model["cost_end"] == DAY
    assert model["margin_cost"] == 100 and model["trigger_price_130"] == 78


def test_holiday_statement_has_no_profile(database):
    with db_session(database) as db:
        db.execute("UPDATE margin_daily SET date='2026-12-20' WHERE date='2026-12-18'")
    assert credit.get_stock_margin_profile("2330", as_of_date="2026-12-20") is None


def test_chip_summary_exposes_absent_changes_independently_of_balances(database, monkeypatch):
    from core import data_provider
    monkeypatch.setattr(data_provider, "DATA_DIR", database.parent)
    monkeypatch.setattr(data_provider, "CHIP_CACHE_DIR", database.parent)
    monkeypatch.setattr(data_provider.DataProvider, "_memory_cache", {})
    with db_session(database) as db:
        db.execute("DELETE FROM margin_daily WHERE date<?", (DAY,))
    summary = data_provider.DataProvider.get_chip_summary("2330")
    assert summary.margin_balance == 125 and summary.short_balance == 10
    assert summary.margin_change_5d is summary.short_change_5d is None
    assert summary.details["margin"]["history_count"] == 2
    missing = data_provider.DataProvider.get_chip_summary("5555")
    assert missing.margin_balance is missing.short_balance is None

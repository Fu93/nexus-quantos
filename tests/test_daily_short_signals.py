"""A dated short-horizon screen must survive storage without changing a ticker or vote."""
import csv
import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from api.routers import signals
from core import short_picks as picks
from taiwan_strategy.universe.filters import average_turnover, filter_by_turnover_value


def quotes():
    return pd.DataFrame({
        "date": pd.bdate_range("2026-05-04", periods=20),
        "close": [50.] * 10 + [100.] * 10, "volume": [200000] * 10 + [50000] * 10,
    })


def test_use_whole_daily_amounts_or_distinct_proxy():
    df = quotes()
    assert average_turnover(df) == (7_500_000, "CLOSE_TIMES_SHARES")
    df["Trading_money"] = None
    assert average_turnover(df) == (7_500_000, "CLOSE_TIMES_SHARES")
    assert filter_by_turnover_value(df)
    df["Trading_money"] = 4_999_999
    assert average_turnover(df) == (4_999_999, "REPORTED_TURNOVER")
    assert not filter_by_turnover_value(df)
    assert not filter_by_turnover_value(df.iloc[1:])


@pytest.mark.parametrize("field", ["close", "volume", "Trading_money"])
@pytest.mark.parametrize("bad", [None, -1, "bad", True, float("inf"), float("nan")])
def test_partial_or_invalid_data_cannot_create_liquidity(field, bad):
    df = quotes()
    if field == "Trading_money":
        df[field] = 50_000_000
    df[field] = df[field].astype(object)
    df.loc[3, field] = bad
    assert average_turnover(df) == (None, None)
    assert not filter_by_turnover_value(df)


def test_repeated_and_out_of_order_days_are_not_a_window():
    frame = quotes()
    assert not filter_by_turnover_value(frame.iloc[::-1])
    frame.loc[2, "date"] = frame.date[1]
    assert not filter_by_turnover_value(frame)


DAY = "2026-05-21"


def row(code="0052", **data):
    return {"stock_id": code, "as_of_date": DAY, "short": 1, "entry_price": 58.,
            "avg_turnover": 6_000_000., "turnover_basis": "CLOSE_TIMES_SHARES",
            "confidence_effective": 70., "score_basis": "MODEL_ONLY", "score": 75.,
            **data}


@pytest.fixture()
def daily(monkeypatch, tmp_path):
    monkeypatch.setattr(signals, "DAILY_SCAN_DIR", tmp_path)
    monkeypatch.setattr(signals, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(picks, "DAILY_SCAN_DIR", tmp_path)
    return tmp_path


def test_tied_and_zero_padded_funds_survive_csv_to_api_and_empty_day(daily):
    rows = [row(), row("0050", short=-1), row("2603", short=0), row("2330", avg_turnover=4_999_999)]
    path = picks.persist_short_signals(rows, DAY)
    assert path == daily / "daily_short_signals_20260521.csv"
    with path.open(encoding="utf-8-sig") as f:
        saved = list(csv.DictReader(f))
    assert [r["stock_id"] for r in saved] == ["0052", "0050"]
    assert all(r[k] == "" for r in saved for k in ("fund_score", "tech_score", "valuation_position", "supertrend_dir"))
    visible, stamp, _ = signals._load_latest_short_signals()
    assert stamp == DAY and [r["stock_id"] for r in visible] == ["0052", "0050"]
    assert [r["direction"] for r in visible] == ["LONG", "SHORT"]
    for r in visible:
        assert r["score"] == 75 and r["fund_score"] is None and r["score_basis"] == "MODEL_ONLY"
        assert r["signal_details"]["tech_score"] is None
        assert r["avg_turnover"] == 6_000_000 and r["turnover_basis"] == "CLOSE_TIMES_SHARES"
    json.dumps(visible, allow_nan=False)
    assert picks.persist_short_signals([row(short=0, as_of_date="2026-05-22")], "20260522")
    assert signals._load_latest_short_signals()[:2] == ([], "2026-05-22")


@pytest.mark.parametrize("invalid", [
    [], [row(), row()], [row(short=True)], [row(short=1, mid=-1)], [row(short=-.5)],
    [row(as_of_date="2026-05-22")], [row(avg_turnover=float("inf"))], [row(avg_turnover=None)],
])
def test_bad_run_cannot_replace_a_good_screen(daily, invalid):
    path = picks.persist_short_signals([row()], DAY)
    original = path.read_bytes()
    assert picks.persist_short_signals(invalid, DAY) is None
    assert path.read_bytes() == original


@pytest.mark.parametrize("stamp", ["../20260521", "20260521.tmp", "2026-02-31", "2026-05-21T14:00"])
def test_scan_rejects_bad_dates(daily, stamp):
    with pytest.raises(ValueError):
        picks.persist_short_signals([row()], stamp)
    assert not list(daily.iterdir())


def test_backfill_stops_at_last_close_and_counts_short_horizon_rows_only(daily, monkeypatch, capsys):
    from pipelines import auto_backfill as fill

    during = datetime(2026, 5, 22, 11, 0, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(fill, "market_now", lambda: during)
    monkeypatch.setattr(fill, "DAILY_SCAN_DIR", daily)
    seen = []

    def scan(as_of_date, ignore_regime, offline):
        assert offline and ignore_regime
        seen.append(as_of_date)
        return [row(), row("2603", short=0)]

    monkeypatch.setattr(fill, "scan_market", scan)
    fill.auto_backfill(lookback_days=0)
    fill.auto_backfill(lookback_days=0)
    assert seen == [DAY]
    assert "儲存 1 筆短線訊號" in capsys.readouterr().out


def test_only_reported_inputs_can_make_the_shortlist_and_replacement_revokes_it(daily):
    scans = [row(), row("2454", score_basis="REVENUE", fund_score=83, confidence_effective=69),
             row("2603", score_basis="EPS", fund_score=75, confidence_effective=68)]
    source = picks.persist_short_signals(scans, DAY)
    path = picks.generate_top_picks(DAY, top_n=1)
    with path.open(encoding="utf-8-sig") as f:
        assert [r["stock_id"] for r in csv.DictReader(f)] == ["2454"]
    assert picks.resolve_dashboard_source(DAY) == (path, "基本面精選")
    picks.persist_short_signals([row()], DAY)
    assert picks.generate_top_picks(DAY) is None
    assert picks.resolve_dashboard_source(DAY) == (source, "短線訊號")
    with pytest.raises(ValueError):
        picks.generate_top_picks(DAY, top_n=-1)


def test_future_files_never_fill_missing_history_and_latest_beats_older_picks(daily, monkeypatch):
    import core.market_time as market_time
    monkeypatch.delenv("STRATEGY_AS_OF_DATE", raising=False)
    monkeypatch.setattr(market_time, "market_today", lambda: datetime(2026, 5, 23).date())
    picks.persist_short_signals([row("2454", score_basis="EPS", fund_score=72)], DAY)
    picks.generate_top_picks(DAY)
    latest = picks.persist_short_signals([row(as_of_date="2026-05-22")], "20260522")
    picks.persist_short_signals([row(as_of_date="2026-05-25")], "20260525")
    assert picks.resolve_dashboard_source("20260520") == (None, "")
    assert picks.resolve_dashboard_source() == (latest, "短線訊號（2026-05-22）")
    monkeypatch.setenv("STRATEGY_AS_OF_DATE", "2026-05-20")
    assert picks.resolve_dashboard_source() == (None, "")


def test_tampered_shortlist_cannot_override_daily_rows(daily):
    source = picks.persist_short_signals([row("2454", score_basis="EPS", fund_score=72)], DAY)
    saved = picks.generate_top_picks(DAY)
    saved.write_bytes(saved.read_bytes().replace(b"2454", b"1104"))
    assert picks.resolve_dashboard_source(DAY) == (source, "短線訊號")

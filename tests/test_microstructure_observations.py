"""A snapshot is one moment, a daily bar is never an execution stream."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import polars as pl
import pytest

import core.market_streamer as market
import core.microstructure_factors as factors
from core.data_provider import DataProvider
from scripts.seed_demo_snapshot import SRC_SNAP_DIR

ROUTE = "/api/terminal/factors/microstructure/2330.TW"


@pytest.fixture
def daily(monkeypatch):
    from app import app

    frame = pd.read_csv(SRC_SNAP_DIR / "price_cache" / "2330.csv")
    bars = SimpleNamespace(**{name + "s": frame[name].tolist() for name in frame})
    monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: bars)
    monkeypatch.setattr(market, "get_order_book", lambda code: SimpleNamespace(
        get_snapshot=lambda: dict(data_quality="OFF_HOURS_NO_LOB", source="EOD_SNAPSHOT")))
    return TestClient(app), frame[frame.volume > 0].tail(81), bars


def test_daily_card_reconciles_every_rolling_estimate(daily):
    client, frame, _ = daily
    data = client.get(ROUTE).json()
    assert data["status"] == "success" and data["symbol"] == "2330"
    assert data["latest_price"] == frame.close.iloc[-1]
    assert data["is_toxic_alert"] is data["two_scale_realized_vol"] is data["vpin"] is None
    assert data["latest_ofi"] is data["cum_ofi"] is data["top_imbalance"] is None
    assert data["ofi_intervals"] == 0 and not data["ofi_available"]
    assert data["daily"]["annual_sessions"] == 252 and data["daily"]["price_basis"] == "reported_close"
    assert data["daily"]["as_of"] == frame.date.iloc[-1]
    rows = data["daily"]["observations"]
    assert [bar["time"] for bar in rows] == frame.date.to_list()
    assert [bar["volume"] for bar in rows] == frame.volume.to_list()
    returns = np.log(frame.close / frame.close.shift())
    median = frame.volume.shift().rolling(20).median()
    for key, expected in {
        "volatility_20": returns.rolling(20).std() * np.sqrt(252),
        "volatility_60": returns.rolling(60).std() * np.sqrt(252),
        "prior_median_shares_20": median,
        "relative_volume": frame.volume / median,
        "return_fraction": frame.close.pct_change(),
        "range_fraction": (frame.high - frame.low) / frame.close.shift(),
    }.items():
        for bar, value in zip(rows, expected, strict=True):
            if pd.isna(value):
                assert bar[key] is None
            else:
                assert bar[key] == pytest.approx(value)


def test_missing_volume_is_not_zero_activity_and_future_spike_cannot_move_baseline(daily):
    client, frame, bars = daily
    before = client.get(ROUTE).json()["daily"]["observations"]
    bars.volumes[-1] *= 100
    after = client.get(ROUTE).json()["daily"]["observations"]
    assert before[:-1] == after[:-1]
    assert after[-1]["relative_volume"] == pytest.approx(before[-1]["relative_volume"]*100)
    assert after[-1]["prior_median_shares_20"] == before[-1]["prior_median_shares_20"]
    bars.volumes[-1] = 0
    assert client.get(ROUTE).json()["daily"]["as_of"] == frame.date.iloc[-2]
    bars.volumes.pop()
    res = client.get(ROUTE)
    assert res.status_code == 404 and res.json()["message"] == "DATA_UNAVAILABLE"


def test_five_closes_cannot_create_intraday_numbers_or_flat_risk(daily):
    client, _, bars = daily
    for name, values in vars(bars).items():
        setattr(bars, name, values[-5:])
    data = client.get(ROUTE).json()
    assert data["vpin"] is data["two_scale_realized_vol"] is data["is_toxic_alert"] is None
    row = data["daily"]["observations"][-1]
    assert row["volatility_20"] is row["volatility_60"] is row["relative_volume"] is None


def quote(stamp=12000, bid=2000, buy=30, ask=2010, sell=10):
    return dict(timestamp_ms=stamp, bid_price_1=bid, ask_price_1=ask,
                bid_volume_1=buy, ask_volume_1=sell)


@pytest.fixture
def live(monkeypatch):
    snap = dict(code="2330", current_price=2005, is_live=True, is_simulated=False, data_quality="LIVE",
                bids=[{"price": 2000 - 5*i, "lots": 30+i} for i in range(5)],
                asks=[{"price": 2010 + 5*i, "lots": 10+5*i} for i in range(5)],
                timestamp_ms=12000, best_quotes=[quote()], ofi=-999, cum_ofi=999)
    monkeypatch.setattr(market, "get_order_book", lambda code: SimpleNamespace(get_snapshot=lambda: deepcopy(snap)))
    monkeypatch.setattr(factors, "daily_chart_window", lambda code, count: [])
    return snap


def test_single_live_ladder_provides_one_static_reading(live):
    for field in ("best_quotes", None):
        if field is None:
            del live["best_quotes"]
        result = factors.get_microstructure_factor_suite("2330.TW")
        assert result["status"] == "success" and result["top_imbalance"] == 0.5
        assert result["latest_ofi"] is result["cum_ofi"] is result["latest_price"] is None
        assert result["ofi_reason"] == "NEED_NEXT_QUOTE" and not result["ofi_available"]


def test_measured_zero_and_signs_are_identical_for_table_and_api(live):
    history = [quote(2000, 1995, 80, 2015, 40), quote(5000), quote()]
    live["best_quotes"] = history
    result = factors.get_microstructure_factor_suite("2330")
    assert result["ofi_available"] and result["latest_ofi"] == 0.0
    assert result["cum_ofi"] == 30-10 and result["ofi_intervals"] == 2
    frame = factors.calculate_ofi(pl.DataFrame(history))
    assert frame["ofi"].to_list() == [None, 20.0, 0.0]
    assert frame["cum_ofi"].to_list() == [None, 20.0, 20.0]
    assert factors.calculate_ofi(pl.DataFrame()).is_empty()
    with pytest.raises(ValueError):
        factors.calculate_ofi(frame, levels=3)


@pytest.mark.parametrize("bad", [
    [quote(), quote()], [quote(14000), quote()], [quote(1000), quote(45000), quote(12000)],
    [quote(2000), quote(buy=95)], [quote(2000), quote(11000)], [quote(1000, sell=0), quote()],
    [quote(2000, buy=True), quote()], [quote(2000, ask=2000), quote()], [quote(0), quote()],
    [quote(2), {}], ["bad"], [quote(t) for t in range(11940, 12001)], None,
])
def test_inconsistent_intervals_do_not_hide_a_good_current_ladder(live, bad):
    live["best_quotes"] = bad
    result = factors.get_microstructure_factor_suite("2330")
    assert result["latest_ofi"] is result["cum_ofi"] is None
    assert result["ofi_reason"] == "INVALID_OBSERVATIONS" and result["top_imbalance"] == 0.5


@pytest.mark.parametrize("patch", [dict(is_stale=True), dict(code="2303"), dict(asks=[]),
                                   dict(timestamp_ms=None), dict(bids=[dict(price=2010, lots=7)])])
def test_mismatched_stale_or_unpaired_ladder_cannot_establish_metrics(live, patch):
    live.update(best_quotes=[quote(3000), quote()])
    live.update(patch)
    result = factors.get_microstructure_factor_suite("2330")
    assert result["latest_ofi"] is result["top_imbalance"] is None
    assert result["status"] == "error"
    assert factors.get_microstructure_factor_suite("23.TW30")["message"] == "INVALID_SYMBOL"

def test_volume_clock_uses_known_signs_only_and_never_includes_the_partial_bucket():
    result = factors.calculate_vpin([100, 100, 101, 101, 100, 100, 101], [4, 7, 10, 6, 3, 10, 6], 10, 2)
    # 11 unknown, 16 uptick, 13 downtick, 6 uptick. First two buckets
    # touch unknown volume. Third has +7 -3, fourth -10, fifth unfinished.
    assert result["unclassified_shares"] == 11 and result["excluded_buckets"] == 2
    assert result["total_buckets"] == 4 and result["partial_shares"] == 6
    assert result["vpin_series"] == [(4+10)/20]
    assert result["current_vpin"] == 0.7 and result["is_toxic_alert"] is None
    assert factors.calculate_vpin([10, 10, 10], [10, 10, 10], 10, 1)["current_vpin"] is None
    assert factors.calculate_vpin([10, 11], [10, 19], 10, 2)["current_vpin"] is None
    assert factors.calculate_vpin([10, 11], [10, 20])["current_vpin"] is None
    huge = factors.calculate_vpin([10, 11], [10, 10**12], 1, 2)
    assert huge["total_buckets"] == 10**12+10
    assert huge["vpin_series"] == [1.0]*10_000


def test_volume_clock_against_per_share_replay():
    rng = np.random.default_rng(16)
    p = 500 + np.cumsum(rng.integers(-2, 3, 1000))
    v = rng.integers(1, 30, len(p))
    signs = np.sign(np.diff(p, prepend=p[0]))
    for i in range(1, len(signs)):
        if not signs[i]:
            signs[i] = signs[i-1]
    tape = np.repeat(signs, v)
    for n in (1, 7, 65, 350):
        result = factors.calculate_vpin(p, v, n, 11)
        buckets = tape[:(len(tape)//n)*n].reshape(-1, n)
        matched = buckets[(buckets != 0).all(axis=1)]
        expected = np.convolve(abs(matched.sum(axis=1)), np.ones(11), "valid") / (11*n)
        np.testing.assert_allclose(result["vpin_series"], expected[-10_000:])
        assert result["current_vpin"] == pytest.approx(expected[-1])


@pytest.mark.parametrize("patch", [dict(trade_volumes=[1, 0]), dict(trade_prices=[1]), dict(trade_prices=[1, np.inf]),
                                  dict(trade_volumes=[1, np.nan]), dict(trade_volumes=[0.4, 12]),
                                  dict(trade_prices=[["12", "13"]]), dict(trade_prices=[False, True]),
                                  dict(bucket_size=-1), dict(bucket_size=0.5), dict(window_buckets=True)])
def test_vpin_rejects_invalid_executions(patch):
    with pytest.raises(ValueError):
        factors.calculate_vpin(**{"trade_prices": [10, 11], "trade_volumes": [100, 100],
                                 "bucket_size": 10, "window_buckets": 2, **patch})


def test_two_scale_subgrids_count_returns_and_have_no_implicit_annualization():
    values = np.linspace(100, 108, 51)
    fast = np.sum(np.diff(np.log(values))**2)
    for k in (2, 3, 5, 9):
        grids = [np.diff(np.log(values[i::k])) for i in range(k)]
        avg = np.mean([np.dot(d, d) for d in grids])
        correction = np.mean([len(d) for d in grids]) / (len(values)-1)
        ref = np.sqrt((avg - correction * fast) / (1 - correction))
        assert factors.calculate_two_scale_realized_volatility(values, k) == pytest.approx(ref)
    assert factors.calculate_two_scale_realized_volatility(values[:5]) is None
    assert factors.calculate_two_scale_realized_volatility([10, 11]*6, 2) is None
    assert factors.calculate_two_scale_realized_volatility([12]*11) == 0
    with pytest.raises(ValueError):
        factors.calculate_two_scale_realized_volatility([0]*11)
    with pytest.raises(ValueError):
        factors.calculate_two_scale_realized_volatility(values, 1)

"""A daily observation contributes its reported shares exactly once."""
from types import SimpleNamespace
import math

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from core.chart_observations import daily_chart_window
from core.data_provider import DataProvider
from core.footprint_engine import FootprintClusterEngine
from core.liquidity_heatmap_engine import LiquidityHeatmapEngine
from scripts.seed_demo_snapshot import SRC_SNAP_DIR


DAILY = "/api/terminal/footprint/2603.TW"
GRID = "/api/terminal/liquidity_heatmap/2603.TW"


@pytest.fixture
def market(monkeypatch):
    from app import app

    frame = pd.read_csv(SRC_SNAP_DIR / "price_cache" / "2603.csv")
    bars = SimpleNamespace(**{col + "s": frame[col].tolist() for col in frame.columns})
    monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: bars)
    return TestClient(app), frame[frame.volume > 0], bars


def check_basis(data):
    assert data["status"] == "success"
    assert data["synthetic"] and data["volume_unit"] == "shares"
    assert data["basis"] == "uniform_daily_range"
    assert data["order_flow_available"] is data["order_book_available"] is False


def test_reported_daily_volume_and_undefined_trade_direction(market):
    client, observed, _ = market
    data = client.get(DAILY, params={"bars": 60, "imbalance_ratio": 8.8}).json()
    check_basis(data)
    assert data["bars_count"] == 60 and data["code"] == "2603"
    assert data["summary"]["volume_shares"] == observed.volume.tail(60).sum()
    assert data["summary"]["net_cumulative_delta"] is data["imbalance_ratio"] is None
    assert data["data_date"] == observed.date.iloc[-1]
    for bar, source in zip(data["footprint_bars"], observed.tail(60).itertuples(), strict=True):
        assert bar["time"] == source.date
        assert bar["total_volume"] == source.volume
        assert [bar[k] for k in ("open", "high", "low", "close")] == [
            source.open, source.high, source.low, source.close,
        ]
        assert bar["total_delta"] is bar["cumulative_delta"] is bar["poc_price"] is None
        assert bar["stacked_buy_imbalances"] is bar["absorption_at_low"] is None
        assert math.fsum(row["estimated_shares"] for row in bar["levels"]) == pytest.approx(source.volume)
        for row in bar["levels"]:
            assert row["bid_volume"] is row["ask_volume"] is row["delta"] is row["is_poc"] is None
        if source.high > source.low:
            assert bar["close_position_pct"] == pytest.approx(
                (source.close - source.low) * 100 / (source.high - source.low), abs=0.00501
            )


@pytest.mark.parametrize("band", [None, 0.015])
def test_price_grid_does_not_fold_extremes_into_first_or_last_bin(market, band):
    client, observed, _ = market
    params = {} if band is None else {"price_range_pct": band}
    body = client.get(GRID, params=params).json()
    assert body["status"] == "success"
    grid = body["data"]
    check_basis(grid)
    actual = observed.tail(50)
    assert grid["liquidity_walls"] == grid["cvd_series"] == []
    assert grid["timestamps"] == list(actual.date)
    assert grid["price_path"] == list(actual.close)
    assert grid["daily_volume_shares"] == list(actual.volume)
    assert grid["volume_shares"] == actual.volume.sum()
    assert grid["data_date"] == actual.date.iloc[-1] and grid["symbol"] == "2603"
    edges = grid["price_edges"]
    assert len(edges) == 41 and len(grid["estimated_shares"]) == 40
    if band is None:
        assert [edges[0], edges[-1]] == [min(actual.low), max(actual.high)]
        assert sum(grid["outside_shares"]) == 0
    else:
        assert [edges[0], edges[-1]] == pytest.approx([grid["base_price"] * f for f in (1-band, 1+band)])
        assert sum(grid["outside_shares"]) > 0
    for d, source in enumerate(actual.itertuples()):
        amounts = [row[d] for row in grid["estimated_shares"]]
        assert min(amounts) >= 0
        assert math.fsum(amounts) + grid["outside_shares"][d] == pytest.approx(source.volume, abs=1e-5)
        for i, amount in enumerate(amounts):
            assert grid["intensity_matrix"][i][d] == pytest.approx(amount / grid["max_cell_shares"])
            if source.high > source.low:
                overlap = max(0, min(source.high, edges[i+1]) - max(source.low, edges[i]))
                assert amount == pytest.approx(source.volume * overlap / (source.high - source.low), abs=1e-5)


def test_flat_prices_and_placeholders_do_not_create_direction(monkeypatch):
    source = SimpleNamespace(
        dates=["2026-12-16", "2026-12-17", "2026-12-18"],
        volumes=[1456, 17, 0], opens=[10, 10, None], lows=[10, 10, None],
        highs=[10, 10, None], closes=[10, 10, None],
    )
    monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: source)
    grid = LiquidityHeatmapEngine().generate_liquidity_heatmap("6488.TWO")
    assert grid["symbol"] == "6488" and grid["observations"] == 2
    assert grid["price_edges"] == [10, 10] and grid["estimated_shares"] == [[1456, 17]]
    bar = FootprintClusterEngine().build_footprint_for_candle("2026-12-17", 10, 10, 10, 10, 17)
    assert bar.close_position_pct is None and bar.total_volume == 17 and len(bar.levels) == 1
    with pytest.raises(ValueError):
        FootprintClusterEngine().build_footprint_for_candle("2026-12-17", 10, 10, 10, 10, 0)


@pytest.mark.parametrize("bad", ["dates", "closes", "opens", "lows", "highs", "volumes", "missing", "length"])
def test_both_daily_views_reject_ambiguous_source(market, monkeypatch, bad):
    client, _, bars = market
    if bad == "missing":
        monkeypatch.setattr(DataProvider, "get_kline", lambda *a, **kw: None)
    elif bad == "length":
        bars.volumes.pop()
    else:
        getattr(bars, bad)[-1] = {"dates": bars.dates[-2], "lows": -1, "volumes": 0.5}.get(bad, math.nan)
    for uri in (GRID, DAILY):
        response = client.get(uri)
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "DATA_UNAVAILABLE"
        assert data["reason"] == ("NO_TRADED_BARS" if bad == "missing" else "INVALID_TRADED_BARS")
        assert not data.get("footprint_bars") and not data.get("data")


@pytest.mark.parametrize("uri,key,value", [
    (DAILY, "imbalance_ratio", "inf"), (DAILY, "imbalance_ratio", "nan"),
    (DAILY, "bars", 0), (DAILY, "bars", 61), (DAILY, "bars", "1.5"),
    (GRID, "time_steps", -1), (GRID, "time_steps", 501),
    (GRID, "price_range_pct", -0.1), (GRID, "price_range_pct", 1),
    (GRID, "price_range_pct", "nan"), (GRID, "price_range_pct", "inf"),
])
def test_invalid_lookbacks_and_price_bands_are_rejected(market, uri, key, value):
    assert market[0].get(uri, params={key: value}).status_code == 422


@pytest.mark.parametrize("invalid", [False, 0, 2.5, 513, float("inf"), float("nan")])
def test_direct_api_validates_before_querying(invalid):
    with pytest.raises(ValueError):
        LiquidityHeatmapEngine(invalid)
    with pytest.raises(ValueError):
        LiquidityHeatmapEngine().generate_liquidity_heatmap("2603", invalid)
    with pytest.raises(ValueError):
        LiquidityHeatmapEngine().generate_liquidity_heatmap("2603", price_range_pct=invalid)
    with pytest.raises(ValueError):
        FootprintClusterEngine().generate_footprint_series("2603", [], invalid)
    with pytest.raises(ValueError):
        daily_chart_window("2603", invalid)


def test_incomplete_candle_does_not_become_a_flat_session():
    data = FootprintClusterEngine().generate_footprint_series("2603", [{"time": "2026-12-18"}])
    assert data["status"] == "DATA_UNAVAILABLE" and data["reason"] == "INVALID_TRADED_BARS"

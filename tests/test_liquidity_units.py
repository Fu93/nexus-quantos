"""Daily microstructure estimates retain sample windows and physical units."""
import json
import math
from pathlib import Path

import numpy as np
import pytest

from core.market_microstructure_engine import (
    analyze_market_microstructure as analyze,
    calc_amihud_illiquidity as illiquidity,
    calc_corwin_schultz_spread as cs,
    calc_microstructure_execution as scenario,
    calc_order_flow_cvd as location,
    calc_roll_effective_spread as roll,
)


def bars(n=22, volume=1_000_000):
    return [[101.] * n, [99.] * n, [100 + (.01 if i % 2 else 0) for i in range(n)], [volume] * n]


def test_corwin_schultz_known_range_is_not_capped_and_uses_close_basis():
    # With identical ranges, alpha = log(H/L). Its spread is 200*(H-L)/(H+L).
    result = cs([110, 110], [90, 90], reference_price=95)
    assert result["samples"] == 1 and result["spread_pct"] == pytest.approx(20)
    assert result["spread_dollars"] == pytest.approx(19)
    assert cs([110, 110], [90, 90])["spread_dollars"] == pytest.approx(20)
    assert cs([100.001] * 2, [100] * 2)["spread_pct"] < .002
    assert cs([100, 130], [99, 129])["spread_pct"] == 0
    assert cs([11] * 25, [9] * 25, window=3)["samples"] == 3
    assert cs([110, 110], [90, 90], reference_price=float("nan"))["spread_dollars"] is None


@pytest.mark.parametrize("closes,expected", [
    ([100, 101, 100, 101, 100], -4/3), ([100, 102, 103, 104], 0), ([10, 11, 13, 16], .5),
])
def test_roll_covariance_uses_pair_means_and_nonnegative_is_unidentified(closes, expected):
    stats = roll(closes)
    assert stats["serial_covariance"] == pytest.approx(expected)
    if expected >= 0:
        assert stats["roll_spread_dollars"] is None and stats["roll_spread_pct"] is None
        assert stats["is_bid_ask_bounce"] is False
    else:
        assert stats["roll_spread_dollars"] == pytest.approx(2 * math.sqrt(-expected))
        assert stats["roll_spread_pct"] == pytest.approx(2 * math.sqrt(-expected))
    assert roll(closes[:3])["serial_covariance"] is None
    assert roll([1, 2, None, 1, 2])["samples"] == 0


@pytest.mark.parametrize("volume", [1, 51000, 2_000_000])
def test_amihud_percent_per_nt_100m_includes_small_positive_turnover(volume):
    r = illiquidity([101, 108], [99, 99], [100, 102], [1e6, volume])
    assert r["samples"] == 1
    assert r["illiq_ratio"] == pytest.approx(2 / (103 * volume / 100_000_000))
    assert r["liquidity_tier"] and r["price_impact_100m_pct"] == r["illiq_ratio"]


def test_clv_proxy_does_not_claim_observed_taker_flow():
    h, l, c, v = [20] * 6, [10] * 6, [10, 20, 20, 20, 20, 15], [8000] + [1000] * 5
    flow = location(h, l, c, v)
    assert flow["aggressor_buy_ratio_pct"] is None and flow["divergence_tag"] is None
    assert flow["net_delta_5d"] == 4 and flow["current_cvd"] == -4
    assert flow["clv_location_pct"] == pytest.approx(100 * 4.5 / 13)
    l[-1] = h[-1] = 15
    flow = location(h, l, c, v)
    assert flow["net_delta_5d"] is None and flow["samples"] == 5
    assert flow["clv_location_pct"] == pytest.approx(100 * 4 / 12)


@pytest.mark.parametrize("volume,lots", [(1, 0), (39_999, 0), (40_000, 1), (1_000_000, 25)])
def test_share_to_lot_conversion_once_and_zero_is_valid(volume, lots):
    result = analyze("2603", *bars(volume=volume))
    assert result["status"] == "SUCCESS"
    model = result["execution"]
    assert model["available"] and model["adv_lots"] == volume / 1000
    assert model["avg_volume_5d_shares"] == volume
    assert model["scenario_lots"] == model["safe_single_order_lots"] == lots
    direct = scenario(100.01, volume, result["corwin_schultz"]["spread_pct"],
                      result["amihud_illiquidity"]["illiq_ratio"])
    assert model == direct
    assert result["spoofing"]["confidence_pct"] is None


def test_adverse_impact_scenario_and_fund_point_grid():
    stock = scenario(100, 1e9, .1, 2)
    fund = scenario(100, 1e9, .1, 2, is_etf=True)
    assert stock["tick_size"] == .5 and stock["expected_slippage_ticks"] == .5
    assert stock["scenario_lots"] == 125  # .25% / 2% * NT$100m / NT$100 / 1,000
    assert fund["tick_size"] == .05 and fund["expected_slippage_ticks"] == 1
    assert fund["half_tick_scenario_lots"] == pytest.approx(12.5)
    assert fund["scenario_lots"] == 12
    assert analyze("0050", *bars())["execution"]["tick_size"] == .05
    assert analyze("TXF", *bars())["execution"]["scenario_lots"] is None


@pytest.mark.parametrize("price,adv,spread,ratio", [
    (0, 40000, .1, .02), (None, 1e6, .1, .02), (100, -1, .1, .02), (100, 1e6, -1, .02),
    (True, 1e6, 0, 1), (100, 1e6, 0, 0), (100, 1e6, 0, None), (100, 1e6, 0, float("inf")),
    (100, 1e6, float("nan"), .02), (1e308, 1e6, 5, .02),
])
def test_invalid_or_unidentified_capacity_is_not_zero(price, adv, spread, ratio):
    result = scenario(price, adv, spread, ratio)
    assert result["scenario_lots"] is None and not result["available"]
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("index,bad", [
    (0, 98), (0, 0), (1, -1), (2, float("inf")), (2, None), (2, 102), (3, 0), (3, float("nan")),
])
def test_missing_or_flat_bar_removes_adjacent_pairs_no_forward_fill(index, bad):
    data = bars()
    data[index][-3] = bad
    r = analyze("2603", *data)
    assert r["status"] == "PARTIAL"
    assert r["corwin_schultz"]["samples"] == r["amihud_illiquidity"]["samples"] == 18
    assert r["order_flow_cvd"]["samples"] == 19 and r["order_flow_cvd"]["net_delta_5d"] is None
    assert r["execution"]["avg_volume_5d_shares"] is None
    assert r["execution"]["scenario_lots"] is None
    json.dumps(r, allow_nan=False)


def test_missing_empty_flat_unchanged_and_misaligned_windows_remain_distinct():
    assert cs([], [])["spread_pct"] is None
    assert location(*bars(0))["clv_location_pct"] is None
    assert illiquidity(*bars(1))["illiq_ratio"] is None
    for data in [bars(0), [[101], *bars()[1:]], [None, None, None, None]]:
        report = analyze("2330", *data)
        assert report["status"] == "DATA_UNAVAILABLE" and report["current_price"] is None
        assert report["execution"]["scenario_lots"] is None
    flat = [[100] * 21] * 3 + [[100000] * 21]
    result = analyze("2330", *flat)
    assert result["corwin_schultz"]["spread_pct"] is None
    assert result["amihud_illiquidity"]["illiq_ratio"] == 0
    assert result["order_flow_cvd"]["clv_location_pct"] is None
    assert not result["execution"]["available"]
    history = [np.array(s) for s in bars(21)]
    assert analyze("2330", *history)["status"] == "SUCCESS"
    assert analyze("2330", *bars(20))["status"] == "PARTIAL"


def test_shipped_snapshot_has_both_a_real_capacity_and_a_missing_pair():
    cache = Path(__file__).resolve().parents[1] / "examples/demo_snapshot/tw_cache"

    def run(code):
        data = json.loads((cache / f"{code}_TW.json").read_text())
        return analyze(code, *(data[key] for key in "hlcv"))

    shipping = run("2603")
    assert shipping["execution"]["avg_volume_5d_shares"] == pytest.approx(10_971_807.8)
    assert shipping["execution"]["scenario_lots"] == 274
    for code in ("2330", "0050"):
        stock = run(code)
        assert stock["corwin_schultz"]["samples"] == 18
        assert stock["amihud_illiquidity"]["samples"] == 20
        assert stock["execution"]["scenario_lots"] is None
        assert "18" in stock["execution"]["algo_guide"]

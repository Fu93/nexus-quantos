"""Independent price, volume and alignment checks for the share-flow UI."""
from datetime import date, timedelta
import json

import pytest

from core import institutional_cost_engine as costs
from core.db_helper import db_session
from core.market_microstructure_engine import (
    decode_institutional_playbook, detect_spoofing_and_phantom_walls,
)


def bars(count=20):
    dates = [(date(2026, 1, 2) + timedelta(days=i)).isoformat() for i in range(count)]
    values = [100 + i for i in range(count)]
    return dates, [v + 1 for v in values], [v - 1 for v in values], values, [200000] * count


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "observations.db"
    with db_session(path) as conn:
        conn.execute("CREATE TABLE tdcc_distribution(stock_id, date, total_shares)")
        conn.executemany(
            "INSERT INTO tdcc_distribution VALUES ('2330', ?, ?)",
            [("2026-01-01", 10000), ("2026-01-16", 20000), ("2026-01-22", 30000)],
        )
        conn.execute("CREATE TABLE institutional_daily(code, trade_date, trust_net, foreign_net, dealer_prop_net)")
        conn.executemany(
            "INSERT INTO institutional_daily VALUES ('2330', ?, ?, ?, ?)",
            [("2026-01-01", 1e8, 1e7, 1e6), ("2026-01-02", 10000, -5000, None),
             ("2026-01-03", -15000, 2000, -1000), ("2026-01-04", 30000, 6000, 0),
             ("2026-01-22", 1e9, 1e8, 1e7)],
        )
    return path


def test_aggregate_prices_never_borrow_later_or_unrelated_disclosures(db):
    assert costs.get_total_shares_from_tdcc("2330.TW", db) == 30000
    assert costs.get_total_shares_from_tdcc("2330.TW", db, "2026-01-01") == 10000
    assert costs.get_total_shares_from_tdcc("2330.TW", db, "2025-12-31") is None
    assert costs.get_total_shares_from_tdcc("9999", db) is None
    result = costs.analyze_institutional_cost_profile("2330.TW", *bars(), db_path=db)
    assert result["status"] == "SUCCESS" and result["as_of"] == "2026-01-21"
    decay = result["decay_cost"]
    assert decay["tdcc_date"] == "2026-01-16" and decay["total_shares_lots"] == 20000
    assert decay["cumulative_turnover_pct"] == 20.0
    groups = result["segmented_costs"]
    assert groups["matched_reports"] == 3
    assert groups["first_report"] == "2026-01-02" and groups["last_report"] == "2026-01-04"
    assert groups["trust_net_buy_lots"] == 40.0 and groups["trust_buy_dates"] == 2
    assert groups["trust_cost"] == (100 * 10 + 102 * 30) / 40
    assert groups["foreign_cost"] == (101 * 2 + 102 * 6) / 8
    assert groups["foreign_price_gap_pct"] == round((119 / 101.75 - 1) * 100, 2)
    assert groups["trust_radar"] is groups["trust_active_lots"] is groups["trust_pnl_pct"] is None
    assert groups["dealer_prop_cost"] is None and not groups["has_dealer_prop_cost"]
    assert result["cost_candidates"]["SMA20"] == 109.5
    assert result["winner_trapped"]["observations"] == 20
    assert result["winner_trapped"]["winner_ratio_pct"] == 97.5


def test_select_one_overlapping_flow_source_never_double_count_or_mix(db, monkeypatch):
    other = db.with_name("market_data.db")
    monkeypatch.setattr(costs, "DB_PATH", db)
    with db_session(other) as conn:
        conn.execute("CREATE TABLE institutional_daily(code, trade_date, trust_net, foreign_net, dealer_prop_net)")
        conn.execute("INSERT INTO institutional_daily VALUES ('2330','2027-01-02',1000, 0, 0)")
    def group():
        return costs.analyze_institutional_cost_profile("2330", *bars(), db_path=db)["segmented_costs"]
    assert group()["report_source"] == "INSTITUTIONAL"
    with db_session(other) as conn:
        conn.execute("INSERT INTO institutional_daily VALUES ('2330','2026-01-02',5000, 0, 1000)")
    result = group()
    assert result["report_source"] == "BRANCH_REPORTS"
    assert result["matched_reports"] == 1 and result["trust_net_buy_lots"] == 5
    assert result["foreign_cost"] is None and result["dealer_prop_cost"] == 100
    with db_session(other) as conn:
        conn.execute("INSERT INTO institutional_daily VALUES ('2330','2026-01-02',7000, 0, 1000)")
    assert group()["trust_cost"] is None


def test_rolling_distribution_weights_turnover_and_flat_bars_by_volume():
    r = costs.calc_winner_trapped_ratio(
        [50, 100, 110, 111], [50, 100, 90, 111], [50, 100, 100, 111], [5000, 1000, 6000, 3000],
        100, lookback_bars=3,
    )
    assert r["winner_ratio_pct"] == 40.0 and r["trapped_ratio_pct"] == 60.0
    assert r["volume_shares"] == 10000 and r["avg_holder_cost"] == 103.3
    assert r["observations"] == 3
    assert r["avg_unrealized_pnl_pct"] == round((100 / 103.3 - 1) * 100, 1)
    assert costs.calc_winner_trapped_ratio([1], [1], [1], [10], 1)["winner_ratio_pct"] == 100
    assert costs.calc_winner_trapped_ratio([1], [1], [1], [10], 0.9)["winner_ratio_pct"] == 0


def test_half_life_uses_turnover_after_each_bar_and_share_units():
    values = [10, 20, 30, 40, 50]
    # Each 600-lot day turns over 60% of 1,000 lots.
    prices = (values, values, values)
    shares = costs.calc_turnover_decay_cost(*prices, [600000] * 5, 1000)
    lots = costs.calc_turnover_decay_cost(*prices, [600] * 5, 1000, volume_in_lots=True)
    assert shares == lots
    assert shares["decayed_vwap"] == round((10 + 40 + 120 + 320 + 800) / 31, 2)
    assert shares["turnover_cycles"] == 3 and shares["cumulative_turnover_pct"] == 300


def test_no_synthetic_tdcc_or_current_price_fallback(tmp_path):
    path = tmp_path / "missing.db"
    profile = costs.analyze_institutional_cost_profile("2330", *bars(5), db_path=path)
    assert profile["winner_trapped"]["winner_ratio_pct"] is not None
    assert profile["decay_cost"]["reason"] == "MISSING_TDCC_TOTAL"
    assert profile["decay_cost"]["decayed_vwap"] is None
    assert profile["cost_candidates"] == {}
    assert profile["resonance_band"]["cluster_center"] is None
    assert not path.exists()
    with db_session(path) as conn:
        conn.execute("CREATE TABLE obsolete(code)")
    assert costs.analyze_institutional_cost_profile("2330", *bars(), db_path=path)["cost_candidates"] == {"SMA20": 109.5}


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), -1, 0, "0", True])
def test_malformed_prices_cannot_escape_as_nan_or_neutral_ratio(db, bad):
    days, high, low, close, volume = bars()
    high[1] = bad
    result = costs.analyze_institutional_cost_profile("2330", days, high, low, close, volume, db_path=db)
    json.dumps(result, allow_nan=False)
    assert result["current_price"] is None and result["status"] == "DATA_UNAVAILABLE"
    assert result["winner_trapped"]["winner_ratio_pct"] is None
    assert result["decay_cost"]["decayed_vwap"] is None
    assert not result["cost_candidates"]


@pytest.mark.parametrize("problem", ["reversed", "duplicate", "invalid-date", "short", "low", "volume", "empty"])
def test_misaligned_calendar_or_volume_does_not_make_a_reference(db, problem):
    days, high, low, close, volumes = bars()
    if problem == "reversed":
        days.reverse()
    if problem == "duplicate":
        days[5] = days[4]
    if problem == "invalid-date":
        days[6] = "2026-02-30"
    if problem == "short":
        volumes.pop()
    if problem == "low":
        low[7] = close[7] + 1
    if problem == "volume":
        volumes[0] = -1
    if problem == "empty":
        close = []
    r = costs.analyze_institutional_cost_profile("2330", days, high, low, close, volumes, 123, 456, 789, db)
    assert r["cost_candidates"] == {} and r["as_of"] is None
    assert r["segmented_costs"]["matched_reports"] == 0 and r["resonance_band"]["cluster_range"] is None


def test_strict_windows_no_fallback_with_four_bars_or_zero_volume(db):
    assert costs.analyze_institutional_cost_profile("2330", *bars(4), db_path=db)["decay_cost"]["reason"] == "INSUFFICIENT_VOLUME_HISTORY"
    days, high, low, close, _ = bars()
    r = costs.analyze_institutional_cost_profile("2330", days, high, low, close, [0] * 20, db_path=db)
    assert r["status"] == "DATA_UNAVAILABLE"
    assert r["decay_cost"]["decayed_vwap"] is None and r["winner_trapped"]["avg_holder_cost"] is None
    assert r["cost_candidates"] == {}


@pytest.mark.parametrize("window", [0, -1, 1.5, True])
def test_invalid_model_parameters(window):
    with pytest.raises(ValueError):
        costs.calc_winner_trapped_ratio(*bars()[1:], 120, lookback_bars=window)
    with pytest.raises(ValueError):
        costs.calc_turnover_decay_cost(*bars()[1:], 1000, half_life_turnover=-abs(window))
    with pytest.raises(ValueError):
        costs.calc_cost_resonance_band({}, 100, tolerance_pct=1 + abs(window))


def test_price_cluster_bounded_by_full_span_not_midpoint_proximity(db):
    levels = {"low": 98.0, "mid": 100, "high": 102.0, "invalid": float("inf")}
    cluster = costs.calc_cost_resonance_band(levels, 101)
    assert cluster["clustered_names"] == ["mid", "high"]
    assert cluster["density_count"] == 2 and cluster["candidate_count"] == 3
    assert cluster["magnet_pull_pct"] == 0 and cluster["cluster_center"] == 101
    assert costs.calc_cost_resonance_band({"a": 100, "b": 102.5}, 100)["density_count"] == 2
    assert costs.calc_cost_resonance_band({"a": 1}, 110)["magnet_pull_pct"] is None
    result = costs.analyze_institutional_cost_profile("2330", *bars(), 125, 126, 127, db)
    assert result["resonance_band"]["cluster_range"] == (125, 127)
    assert result["segmented_costs"]["margin_cost"] == 127


@pytest.mark.parametrize("depth,expected", [
    (None, None), ({"bid_volume": 2, "ask_volume": 6}, -0.5),
    ({"bid_volume": 0, "ask_volume": 0}, None), ({"bid_volume": -3, "ask_volume": 1}, None),
])
def test_no_order_intent_inference_from_bars_or_a_snapshot(depth, expected):
    row = detect_spoofing_and_phantom_walls([], [], [], [], {}, depth)
    assert row["depth_imbalance"] == expected
    assert row["confidence_pct"] is row["spoofing_pattern"] is row["estimated_absorbed_lots"] is None
    assert row["status"] == "DATA_UNAVAILABLE"


def test_institutional_reference_does_not_create_a_holdings_or_directional_signal(db):
    profile = costs.analyze_institutional_cost_profile("2330", *bars(), db_path=db)
    r = decode_institutional_playbook("2330", 119, {}, cost_data=profile)
    assert r["references"] == {"trust": 101.5, "foreign": 101.75}
    assert r["actor"] is r["playbook_id"] is r["tactical_action"] is None
    assert decode_institutional_playbook("2330", 110, {})["status"] == "DATA_UNAVAILABLE"

"""Chronology and abstention tests for the opening-gap report."""
from datetime import date, datetime
import json
import math

import numpy as np
import pytest

from core import taiex_gap as gap
from core.trading_calendar import previous_trading_day


NOW = datetime(2026, 12, 27, 15)


@pytest.fixture
def market(tmp_path):
    # A known linear relation makes leakage and target shifts detectable.
    days = [date(2026, 12, 24)]
    while len(days) < 245:
        days.append(previous_trading_day(days[-1]))
    days = [d.isoformat() for d in reversed(days)]
    external = {k: {} for k in gap.FEATURES}
    opens = [20000.]
    for i, day in enumerate(days):
        moves = [math.sin(i / 5), math.cos(i / 7), math.sin(i / 11)]
        for key, move in zip(gap.FEATURES, moves):
            prior = external[key].get(days[i-1], 100.)
            external[key][day] = prior * (1 + move / 100) if i else 100.
        if i < len(days)-1:
            opens.append(20000 * (1 + (2 + 15*moves[0] - 8*moves[1] + 22*moves[2])/10000))
    payload = {
        "sym": "^TWII", "dates": days, "n": len(days), "twse_sessions": list(days),
        "twse_volume_basis": "FMTQIK_MARKET_SHARES",
        "o": opens, "h": [20500]*len(days), "l": [19500]*len(days), "c": [20000]*len(days),
        "v": [5000000]*len(days),
    }
    path = tmp_path / "TWII_index.json"
    path.write_text(json.dumps(payload))
    return external, path, payload


def test_holdout_ledger_reconciles_units_cutoffs_and_errors(market):
    prices, path, _ = market
    result = gap.review(prices, NOW, path=path)
    assert result["status"] == "RESEARCH_ONLY"
    assert result["holdouts"] == len(result["observations"]) == 60
    assert result["training"] == 120 and result["target_date"] == "2026-12-28"
    assert result["mae_bps"] < 1e-9 and result["unchanged_mae_bps"] > 1
    for row in result["observations"]:
        assert row["first_training_open"] < row["last_training_open"] <= row["feature_date"] < row["target_date"]
        assert (row["index_open"]/row["index_close"] - 1)*10000 == pytest.approx(row["actual_bps"])
        assert abs(row["actual_bps"] - row["estimate_bps"]) == row["absolute_error_bps"]
    expected = 2 + 15*math.sin(244 / 5) - 8*math.cos(244 / 7) + 22*math.sin(244 / 11)
    assert result["estimate_points"] == pytest.approx(expected * 2)
    assert result["range_points"][0] <= result["estimate_points"] <= result["range_points"][1]
    json.dumps(result, allow_nan=False)


def test_each_fit_excludes_the_realized_open_and_future_observations(market):
    prices, path, raw = market
    before = gap.review(prices, NOW, path=path)
    prices["TSM"]["2026-12-28"] = 100000.
    assert gap.review(prices, NOW, path=path) == before
    raw["o"][-1] += 90
    path.write_text(json.dumps(raw))
    after = gap.review(prices, NOW, path=path)
    assert after["observations"][:-1] == before["observations"][:-1]
    assert after["observations"][-1]["estimate_bps"] == before["observations"][-1]["estimate_bps"]
    assert after["observations"][-1]["actual_bps"] - before["observations"][-1]["actual_bps"] == pytest.approx(45)


@pytest.mark.parametrize("stamp,expected", [
    (datetime(2026, 12, 25, 5), "NO_MATCHING_CLOSE"),
    (datetime(2026, 12, 25, 12), "US_CLOSE_PENDING"),
    (datetime(2026, 12, 28, 8, 59), "RESEARCH_ONLY"),
    (datetime(2026, 12, 28, 9), "SESSION_OPENED"),
    (datetime(2026, 12, 28, 15), "NO_MATCHING_CLOSE"),
])
def test_taipei_market_open_and_us_holiday_window(market, stamp, expected):
    prices, path, _ = market
    result = gap.review(prices, stamp, path=path)
    assert result["status"] == expected
    assert (result["estimate_points"] is not None) == (expected == "RESEARCH_ONLY")


@pytest.mark.parametrize("fault,status", [
    ("none", "MISSING_US_CLOSES"), ("unstable", "UNSTABLE_MODEL"), ("negative", "INVALID_US_CLOSES"),
    ("bad_date", "INVALID_US_CLOSES"), ("gap", "NO_MATCHING_CLOSE"), ("extreme", "OUTSIDE_HISTORY"),
    ("other_window", "NO_MATCHING_CLOSE"), ("flat", "NO_IMPROVEMENT"), ("short", "INSUFFICIENT_HISTORY"),
    ("no_volume", "MISSING_EXCHANGE_INDEX"), ("unverified", "MISSING_EXCHANGE_INDEX"),
    ("bad_open", "MISSING_EXCHANGE_INDEX"), ("corrupt", "MISSING_EXCHANGE_INDEX"),
])
def test_an_estimate_always_requires_independent_evidence(market, fault, status):
    prices, path, doc = market
    if fault == "none":
        prices.pop("QQQ")
    if fault == "unstable":
        prices["SOXX"] = prices["QQQ"].copy()
    if fault == "negative":
        prices["QQQ"]["2026-12-24"] = -1
    if fault == "bad_date":
        prices["TSM"]["bad"] = 1
    if fault == "gap":
        prices["QQQ"].pop("2026-12-23")
    if fault == "other_window":
        prices["QQQ"]["2026-12-25"] = 110.
    if fault == "extreme":
        prices["TSM"]["2026-12-24"] = 10000.
    if fault == "flat":
        doc["o"] = doc["c"]
    if fault == "short":
        doc["twse_sessions"] = doc["dates"][-150:]
    if fault == "no_volume":
        doc["v"][-1] = 0
    if fault == "unverified":
        doc["twse_sessions"] = []
    if fault == "bad_open":
        doc["o"][-1] = 1000.
    path.write_text("[" if fault == "corrupt" else json.dumps(doc))
    report = gap.review(prices, NOW, path=path)
    assert report["status"] == status
    assert report["range_points"] is None and report["estimate_points"] is None


def test_errors_are_finite_and_lapack_failure_withholds_estimate(market, monkeypatch):
    prices, path, _ = market

    def fail(*args, **kwargs):
        raise np.linalg.LinAlgError("unavailable")

    monkeypatch.setattr(np.linalg, "lstsq", fail)
    assert gap.review(prices, NOW, path=path)["status"] == "UNSTABLE_MODEL"

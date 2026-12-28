"""Never infer NAV, exposure, or historical returns from a list of exits."""
import pandas as pd
import pytest

from api.services.equity_service import aligned_performance, health_history, historical_review


def _benchmark():
    return pd.DataFrame({"date": ["2026-01-01", "2026-01-02", "2026-01-05", "2026-01-06"],
                         "close": [95, 100, 102, 101]})


def _observations():
    return [
        {"date": day, "total_equity": v, "open_positions": n, "run_id": "same-run"}
        for day, v, n in [("2026-01-02", 200, 1), ("2026-01-05", 190, 1), ("2026-01-06", 210, 0), ("2026-01-07", 207, 1)]
    ]


def _run():
    days = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"]
    daily = [
        {"date": day, "run_id": "a", "total_equity": v, "cash": v - n * 90,
         "market_value": n * 90, "open_positions": n, "scanned_symbols": scanned, "universe_size": 3}
        for day, v, n, scanned in zip(days, [100, 105, 110, 110], [0, 1, 0, 0], [3, None, 2, 1])
    ]
    decisions = [
        {"run_id": "a", "stock_id": "2603", "signal_date": days[0], "reason": "entered", "entry_date": days[1]},
        {"run_id": "a", "stock_id": "2603", "signal_date": days[2], "reason": "bear_long", "entry_date": None},
    ]
    exits = [{"run_id": "a", "stock_id": "2603", "signal_date": days[0], "entry_date": days[1],
              "exit_date": days[2], "pnl_net": amount, "costs": .01} for amount in (2.20, 7.80)]
    return daily, decisions, exits


def test_scheduled_zero_is_distinct_from_missing_scan_and_tp1_is_not_another_entry():
    review = historical_review(*_run())
    days = review["sessions"]
    assert [d["candidates"] for d in days] == [1, None, 1, 0]
    assert [d["risk_blocked"] for d in days] == [0, None, 1, 0]
    assert [d["entries"] for d in days] == [0, 1, 0, 0]
    assert [d["exits"] for d in days] == [0, 0, 2, 0]
    assert review["net_pnl"] == 10 and review["costs"] == .02
    assert review["decisions"][0]["reason"] == "bear_long"


@pytest.mark.parametrize("field,value", [
    ("run_id", "another"), ("pnl_net", 2.19), ("entry_date", "2026-12-14"), ("exit_date", "2026-12-13")
])
def test_demo_review_refuses_one_cent_difference_or_wrong_run_or_dates(field, value):
    daily, decisions, exits = _run()
    exits[0][field] = value
    with pytest.raises(ValueError):
        historical_review(daily, decisions, exits)


def test_health_uses_closing_equity_and_the_same_exit_order_as_the_breaker():
    from taiwan_strategy.risk.decay_monitor import DecayMonitor

    exits = [{"exit_date": f"2026-01-{i:02}", "pnl_pct": -1 if i % 3 == 0 else .2}
             for i in range(1, 22)]
    trades = pd.DataFrame(exits[::-1])
    nav = [{"date": "2026-01-22", "total_equity": 77.36}, {"date": "2026-01-20", "total_equity": 154.32}]
    daily, rolling = health_history(nav, trades)
    assert daily == nav[::-1]
    assert len(rolling) == 2
    assert rolling[0]["equity"] == 154.32 and rolling[1]["equity"] is None
    expected = DecayMonitor().evaluate_circuit_breaker(exits)
    assert rolling[-1]["sharpe_20t"] == round(expected["sharpe"], 2)
    assert rolling[-1]["win_rate_20t"] == round(expected["win_rate"] * 100, 1)
    assert health_history([], trades.head(19)) == ([], [])
    with pytest.raises(ValueError, match="equity"):
        health_history([{"date": "2026-01-01", "total_equity": 0}], trades)


def test_common_window_includes_unrealized_change_and_rebases_both_series():
    out = aligned_performance(_benchmark(), _observations(), [{"exit_date": "2026-01-06"}], frozen=True)
    assert out["basis"] == "backtest_mtm"
    assert out["run_id"] == "same-run"
    points = out["equity_curve"]
    assert [p["date"] for p in points] == ["2026-01-02", "2026-01-05", "2026-01-06"]
    assert [p["strategy"] for p in points] == [0, -5, 5]
    assert [p["benchmark"] for p in points] == [0, 2, 1]
    assert [p["open_positions"] for p in points] == [1, 1, 0]
    assert out["metrics"]["max_drawdown"] == -5
    assert out["metrics"]["excess_return"] == 4
    assert out["metrics"]["trade_count"] == 1
    tail = aligned_performance(_benchmark(), _observations(), [], window=2)
    assert tail["equity_curve"][0]["strategy"] == 0
    assert tail["metrics"]["total_return"] == pytest.approx((210 / 190 - 1) * 100)


def test_exits_alone_never_create_an_equity_series():
    trades = [{"exit_date": "2026-01-05", "position_value": 0, "pnl_pct": 45}]
    out = aligned_performance(_benchmark(), [], trades)
    assert out["basis"] == "benchmark_only"
    assert all(p["strategy"] is None for p in out["equity_curve"])
    assert out["metrics"]["sharpe_ratio"] is None
    with pytest.raises(ValueError, match="Missing"):
        aligned_performance(_benchmark(), [], trades, frozen=True)


@pytest.mark.parametrize("field,value", [
    ("total_equity", float("nan")), ("total_equity", 0), ("open_positions", -1),
    ("run_id", "other-run"), ("date", "2026-01-05"),
])
def test_refuse_invalid_or_unrelated_observations(field, value):
    obs = _observations()
    obs[0][field] = value
    with pytest.raises(ValueError):
        aligned_performance(_benchmark(), obs, [], frozen=True)


def test_bad_or_disjoint_benchmark_never_appears_as_zero_performance():
    benchmark = _benchmark()
    benchmark.loc[1, "close"] = 0
    with pytest.raises(ValueError):
        aligned_performance(benchmark, _observations(), [], frozen=True)
    with pytest.raises(ValueError):
        aligned_performance(benchmark.head(1), _observations(), [], frozen=True)

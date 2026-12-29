"""Invalid simulation settings cannot become a cash credit or widen a risk cap."""
from dataclasses import replace

import pandas as pd
import pytest

from taiwan_strategy.backtest.engine import BacktestConfig, run_backtest
from taiwan_strategy.backtest.walkforward import run_parameter_sensitivity_analysis


DAYS = ("2026-05-04", "2026-05-05", "2026-05-06")
BASE = BacktestConfig(DAYS[0], DAYS[-1], initial_capital=10_000_000)


def inputs():
    signals = pd.DataFrame([dict(stock_id="2603", signal_date=DAYS[0], direction=1, period="mid",
                                 entry_price=100., confidence=80, industry="航運業", atr=2.)])
    frame = pd.DataFrame([dict(date=d, open=100., high=101., low=99., close=100., volume=2000000)
                          for d in DAYS])
    return signals, {"2603": frame}


@pytest.mark.parametrize("name,value", [
    ("buy_fee", -.1), ("sell_fee", -.1), ("sell_tax", -.1), ("slippage", -.05),
    ("buy_fee", True), ("sell_fee", "0.001"), ("sell_tax", float("nan")), ("slippage", 1.),
    ("initial_capital", -1.), ("initial_capital", 0.), ("initial_capital", float("inf")),
    ("risk_per_trade", 8.), ("max_position_pct", float("nan")), ("industry_limit", float("inf")),
    ("max_positions", float("nan")), ("max_positions", 1.5), ("max_positions", True),
    ("override_max_hold", -2), ("override_midlong_trailing_pct", -1),
    ("override_midlong_tp1_mult", 0.), ("override_midlong_tp2_mult", float("nan")),
    ("entry_mode", "next"), ("intrabar_policy", "tp_first"), ("cb_mode", "off"),
    ("enable_circuit_breaker", "false"), ("stall_exit_enabled", 1),
    ("stall_exit_day", -1), ("stall_exit_pnl_pct", None), ("skip_suspended", 0),
    ("start_date", "2026-5-4"), ("end_date", "2026-13-01"), ("end_date", "2026-04-30"),
])
def test_invalid_settings_fail_before_simulation(name, value):
    with pytest.raises(ValueError, match=name):
        run_backtest(replace(BASE, **{name: value}), *inputs())


def test_zero_cost_scenario_and_deactivated_limits_are_explicit():
    frictionless = replace(BASE, buy_fee=0., sell_fee=0., sell_tax=0., slippage=0.)
    result = run_backtest(frictionless, *inputs())
    assert result.trades and all(t.costs == 0. for t in result.trades)
    for field in ("risk_per_trade", "max_position_pct", "industry_limit", "max_positions"):
        stopped = run_backtest(replace(BASE, **{field: 0}), *inputs())
        assert not stopped.trades and not stopped.open_positions


def test_diagnostic_close_fills_are_never_eligible_for_a_statistical_pass():
    result = run_backtest(replace(BASE, entry_mode="T_close"), *inputs())
    gate = result.metrics["statistical_gate"]
    assert not gate["gate_passed"] and not gate["dsr_evaluated"]
    assert gate["verdict"] == "GATE_DIAGNOSTIC_CLOSE"


def test_sensitivity_grid_cannot_raise_a_users_limit_with_an_implicit_floor():
    config = replace(BASE, risk_per_trade=0., max_position_pct=.01)
    report = run_parameter_sensitivity_analysis(*inputs(), config, param_variations=[-.5, 0., .2])
    rows = report["sensitivity_grid"]
    assert [r["max_position_pct"] for r in rows] == [.005, .01, .012]
    assert all(r["risk_per_trade"] == r["total_return_pct"] == 0. for r in rows)
    with pytest.raises(ValueError, match="risk_per_trade"):
        run_parameter_sensitivity_analysis(*inputs(), replace(BASE, risk_per_trade=float("nan")))

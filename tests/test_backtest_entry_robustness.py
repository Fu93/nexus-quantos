# -*- coding: utf-8 -*-
"""迴歸測試：回測引擎進場價 robustness（2026-10-10 修復對應）。

taiwan_strategy/backtest/engine.py _execute_entry：損毀報價
（close=0/None/NaN/負數）曾讓 fallback 部位計算
`int(position_value / entry_price)` 除零，或在呼叫端 float(None)
直接中斷整輪回測。現統一拒單（bad_entry_price），不建倉、不中斷。
"""
import pandas as pd
import pytest

from taiwan_strategy.backtest.engine import run_backtest, BacktestConfig


def _mkdf(closes):
    n = len(closes)
    return pd.DataFrame({
        "date": [f"2024-01-{i + 1:02d}" for i in range(n)],
        "open": [100.0] * n,
        "high": [101.0] * n,
        "low": [99.0] * n,
        "close": closes,
        "volume": [1000] * n,
    })


def _mksig():
    return pd.DataFrame([{
        "stock_id": "A", "signal_date": "2024-01-03", "period": "short",
        "direction": 1, "entry_price": 100.0, "stop_price": 95.0,
        "atr": 2.0, "confidence": 70.0, "industry": "X",
    }])


@pytest.mark.parametrize("bad", [0.0, None, float("nan"), -5.0, float("inf")])
def test_corrupt_entry_close_rejected_not_crash(bad):
    cfg = BacktestConfig(
        initial_capital=1_000_000, start_date="2024-01-01",
        end_date="2024-01-07", entry_mode="T_close",
    )
    closes = [100.0, 100.0, bad, 100.0, 100.0, 100.0, 100.0]
    r = run_backtest(cfg, _mksig(), {"A": _mkdf(closes)})  # 修前：ZeroDivision/TypeError
    assert len(r.trades) == 0


def test_clean_entry_still_trades():
    cfg = BacktestConfig(
        initial_capital=1_000_000, start_date="2024-01-01",
        end_date="2024-01-07", entry_mode="T_close",
    )
    closes = [100.0] * 7
    r = run_backtest(cfg, _mksig(), {"A": _mkdf(closes)})
    assert len(r.trades) == 1


def test_flat_returns_report_undefined_ratios_without_warnings():
    import warnings
    from taiwan_strategy.backtest.engine import compute_backtest_metrics

    returns = pd.Series([0.0] * 60)
    equity = pd.DataFrame({
        "daily_return": returns,
        "total_equity": 1_000_000.0,
    })
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        metrics = compute_backtest_metrics(equity)

    assert metrics["sharpe"] is None
    assert metrics["sortino"] is None
    assert metrics["statistical_gate"]["gate_passed"] is False
    assert metrics["statistical_gate"]["dsr_evaluated"] is False
    assert not caught


def test_constant_positive_returns_do_not_inflate_sharpe():
    from taiwan_strategy.backtest.engine import compute_backtest_metrics

    returns = pd.Series([0.01] * 60)
    equity = pd.DataFrame({
        "daily_return": returns,
        "total_equity": 1_000_000.0 * (1.0 + returns).cumprod(),
    })
    metrics = compute_backtest_metrics(equity)

    assert metrics["sharpe"] is None
    assert metrics["statistical_gate"]["gate_passed"] is False
    assert "GATE_UNDEFINED_METRIC" in metrics["statistical_gate"]["verdict"]


def test_sortino_is_undefined_with_constant_downside_returns():
    from taiwan_strategy.backtest.engine import compute_backtest_metrics

    # Full-sample downside semi-deviation around MAR=0: alternating +/-1% has positive downside dev -> Sortino == 0.0
    returns = pd.Series([0.01, -0.01] * 30)
    equity = pd.DataFrame({
        "daily_return": returns,
        "total_equity": 1_000_000.0 * (1.0 + returns).cumprod(),
    })
    metrics = compute_backtest_metrics(equity)

    assert metrics["sharpe"] is not None
    assert metrics["sortino"] == 0.0
    assert metrics["statistical_gate"]["dsr_evaluated"] is True
    assert metrics["statistical_gate"]["engine_observed_sharpe"] == metrics["sharpe"]

    # Zero negative returns -> downside semi-deviation is 0 -> Sortino is undefined (None)
    up_only = pd.Series([0.01, 0.02] * 30)
    up_eq = pd.DataFrame({
        "daily_return": up_only,
        "total_equity": 1_000_000.0 * (1.0 + up_only).cumprod(),
    })
    assert compute_backtest_metrics(up_eq)["sortino"] is None

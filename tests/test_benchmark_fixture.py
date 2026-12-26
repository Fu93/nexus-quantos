"""The CLI tour and report must use the same, auditable stress test."""
from pathlib import Path

import pytest

from scripts.benchmark_fixture import SECTORS, allocation_sample, load_bars, run_stress_test


@pytest.fixture(scope="module")
def prices():
    return load_bars(Path(__file__).resolve().parents[1] / "examples/demo_snapshot/price_cache")


def test_benchmark_uses_common_start_and_end_for_each_return(prices):
    dates, series = allocation_sample(prices)
    assert len(dates) == 161
    for symbol, returns in zip(SECTORS, series, strict=True):
        visible = prices[symbol].set_index("date").loc[dates]
        assert visible.volume.gt(0).all()
        assert returns == pytest.approx(visible.close.pct_change(fill_method=None).dropna().tolist())


def test_stress_report_and_tour_cannot_publish_a_false_accounting_pass(prices):
    result = run_stress_test(prices)
    delta = result.equity_curve.total_equity.iloc[-1] - result.config.initial_capital
    assert result.trades and not result.config.enable_circuit_breaker
    assert all(t.signal_date < t.entry_date <= t.exit_date for t in result.trades)
    assert round(delta * 100) == sum(round(t.pnl_net * 100) for t in result.trades)
    assert result.decisions
    for d in result.decisions:
        frame = prices[d["stock_id"]]
        history = frame[frame.date <= d["signal_date"]]
        assert history.iloc[-1].close > history.iloc[-21].close * 1.02
        assert history.iloc[-1].close > history.iloc[-1].ema21

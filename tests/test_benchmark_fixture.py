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


def test_report_uses_completed_positions_and_exposes_the_auction_assumption(prices):
    stress = run_stress_test(prices)
    priority = run_stress_test(prices, assume_opening_priority=True)
    report = (Path(__file__).resolve().parents[1] / "docs/BENCHMARK_REPORT.md").read_text(encoding="utf-8")
    assert stress.metrics["exit_count"] == 80 and stress.metrics["total_trades"] == 65
    assert stress.metrics["win_count"] == 25 and stress.metrics["loss_count"] == 40
    assert stress.metrics["win_rate_pct"] == 38.5 and stress.metrics["profit_factor"] == .84
    assert stress.metrics["total_pnl"] == -198352.33 and priority.metrics["total_pnl"] == -143549.73
    assert [(d["stock_id"], d["signal_date"]) for d in stress.decisions
            if d["reason"] == "opening_queue_unknown"] == [("2454", "2026-05-04")]
    assert "| Completed positions | 65 | 25 wins, 40 losses, 0 flat |" in report
    assert "| Win rate / profit factor | 38.5% / 0.84 |" in report
    for result in (stress, priority):
        assert f"TWD {result.metrics['total_pnl']:+,.2f}" in report
    for doc in ("README.md", "README.zh-TW.md"):
        source = (Path(__file__).resolve().parents[1] / doc).read_text(encoding="utf-8")
        row = next(line for line in source.splitlines() if "](docs/BENCHMARK_REPORT.md)" in line)
        assert ("NT$10M" if doc == "README.md" else "1,000 萬元") in row


def test_cli_and_impact_report_use_exchange_shares_on_the_original_calendar(prices, tmp_path):
    from scripts.seed_demo_snapshot import stage_inputs
    import json

    stage_inputs(tmp_path, bars_only=True, exchange_volume=True)
    data = json.loads((tmp_path / "data/tw_cache/2330_TW.json").read_text())
    assert data["volume_basis"] == "exchange"
    assert data["v"] == prices["2330"]["volume"].tolist()
    assert sum(data["v"][-20:]) / 20 == 38707317.25
    report = (Path(__file__).resolve().parents[1] / "docs/BENCHMARK_REPORT.md").read_text(encoding="utf-8")
    assert "38,707,317 shares" in report

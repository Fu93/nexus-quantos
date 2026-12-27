"""Audit the single-instrument MACD research account from daily observations."""
import json

import pytest

from core import macd_strategy_engine as m
from core.trading_calendar import get_trading_days


DATES = [day.isoformat() for day in get_trading_days("2026-01-05", "2026-06-18")]
run = m.MACDEventDrivenBacktester.run_backtest


@pytest.fixture
def bars(monkeypatch):
    monkeypatch.setattr(m.MACDStrategyRules, "evaluate_strategy_a_pullback",
                        staticmethod(lambda i, *args: i == 57))
    data = dict(dates=DATES[:64], opens=[100.] * 64, highs=[101.] * 64, lows=[99.] * 64,
                closes=[100.] * 64, volumes=[1_000_000] * 64)
    data["highs"][58], data["closes"][58], data["volumes"][58] = 103., 102., 2_000_000
    data["opens"][59], data["highs"][59], data["lows"][59], data["closes"][59] = 102., 104., 98., 99.
    data["opens"][60], data["highs"][60], data["lows"][60], data["closes"][60] = 105., 106., 104., 105.
    return data


def cut(data, n):
    return {k: values[:n] for k, values in data.items()}


def test_unsettled_loss_is_marked_and_cannot_use_tomorrows_recovery(bars):
    through_close = run(**cut(bars, 60))
    assert through_close.trade_count == 0 and not through_close.trades
    assert through_close.profit_factor is through_close.expectancy is through_close.win_rate is None
    pos = through_close.open_position
    assert pos["entry_time"] == DATES[59] and pos["confirmation_time"] == DATES[58]
    assert through_close.pending_order == "EXIT"
    shares = pos["position_size"]
    last = through_close.equity_curve[-1]
    assert last["market_value"] == shares * 99
    assert last["paid_costs"] == pos["entry_commission"] > 0
    assert last["total_equity"] == pytest.approx(
        1_000_000 - shares * (pos["entry_price"] - 99.) - pos["entry_commission"]
    )
    assert through_close.total_return_pct < 0 and through_close.max_drawdown_pct > 0
    assert through_close.max_drawdown_pct == -through_close.total_return_pct
    complete = run(**bars)
    assert complete.equity_curve[:10] == through_close.equity_curve
    trade, = complete.trades
    assert trade["exit_time"] == DATES[60] and trade["pnl"] > 0
    assert complete.profit_factor is None and complete.win_rate == 100.
    assert complete.max_drawdown_pct == through_close.max_drawdown_pct
    assert complete.equity_curve[-1]["total_equity"] == pytest.approx(1_000_000 + trade["pnl"])
    assert complete.equity_curve[-1]["paid_costs"] == trade["costs"]
    assert 0 < complete.turnover < 1
    json.dumps(complete.to_dict(), allow_nan=False)


def test_entry_day_loss_posts_once_to_both_cash_and_equity(bars):
    bars["lows"][59] = 95.
    report = run(**bars, symbol="0050")
    trade, = report.trades
    assert trade["entry_time"] == trade["exit_time"] == DATES[59]
    assert trade["pnl"] < 0 and report.profit_factor == 0
    assert report.open_position is None and report.pending_order is None
    for row in report.equity_curve[9:]:
        assert row["cash"] == row["total_equity"] == pytest.approx(1_000_000 + trade["pnl"])
        assert row["paid_costs"] == trade["costs"]


def test_twenty_volume_gate_does_not_fall_back_to_cash_when_inputs_are_corrupt(bars):
    for key, i, value in [
        ("volumes", 52, 0), ("volumes", 52, 100.5), ("closes", 51, float("inf")),
        ("highs", 51, 95.), ("lows", 42, True), ("dates", 55, DATES[54]),
        ("dates", 52, "2026-02-31"),
    ]:
        altered = {**bars, key: bars[key].copy()}
        altered[key][i] = value
        with pytest.raises(ValueError):
            run(**altered)
    for data in (cut(bars, 59), {**bars, "volumes": []},
                 {k: a[:59] + a[60:] for k, a in bars.items()}):
        with pytest.raises(ValueError):
            run(**data)


@pytest.mark.parametrize("bad", [
    {"strategy_name": "not_a_rule"}, {"initial_capital": 0.}, {"commission_rate": -.001},
    {"slippage_rate": float("nan")}, {"risk_per_trade": -1}, {"initial_capital": True},
])
def test_invalid_research_settings_cannot_report_a_return(bars, bad):
    with pytest.raises(ValueError):
        run(**bars, **bad)


def test_tiny_account_has_zero_positions_and_real_cash_only_returns(bars):
    report = run(**bars, initial_capital=10)
    assert report.trade_count == 0 and report.open_position is None
    assert report.total_return_pct == report.turnover == report.max_drawdown_pct == 0
    assert report.average_win is report.average_loss is report.profit_factor is None
    assert report.rejections[0]["reason"] == "insufficient_cash_or_risk_budget"
    assert [r["date"] for r in report.equity_curve] == DATES[50:64]
    assert all(r["cash"] == 10 for r in report.equity_curve)


def test_benchmarks_can_only_trade_the_next_open_and_must_pay_for_it(bars):
    # The first close above EMA50 at 58 is 102. Buy at the following 102 open,
    # observe a close below the average, and sell at 105 on the next session.
    series = cut(bars, 61)
    series["closes"][59] = 98.  # Cross back below the signal line.
    original = run(**series)
    for key in ("benchmark_ema50_return", "benchmark_macd_cross_return"):
        assert 0 < getattr(original, key) < (105 / 102 - 1) * 100
    assert 0 < original.benchmark_buy_hold_return < 5
    series["opens"][59] = 104.
    dearer = run(**series)
    for key in ("benchmark_ema50_return", "benchmark_macd_cross_return"):
        assert getattr(dearer, key) < getattr(original, key)
    assert dearer.benchmark_buy_hold_return == original.benchmark_buy_hold_return

"""Liquidity is a pre-trade constraint. Realized volume is an audit input only."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from scripts import run_holdout as h
from scripts.auction_ledger import participation, verify_orders
from taiwan_strategy.backtest.engine import BacktestConfig, BacktestPrices, run_backtest

DAYS = pd.bdate_range("2025-05-02", periods=25).strftime("%Y-%m-%d").tolist()
CFG = BacktestConfig(DAYS[20], DAYS[-1], initial_capital=10_000_000, commit_open=True, impact_scale=1.)


def simulate(*, entry_volume=15000, prior=250000, target=False, last=24, rate=.025):
    bars = pd.DataFrame([dict(date=d, open=100., close=100., high=101., low=99., volume=prior) for d in DAYS])
    bars.loc[21, "volume"] = entry_volume
    if target:
        bars.loc[22, ["open", "high", "low", "close"]] = [109., 110., 95., 102.]
    else:
        bars.loc[22, ["open", "high", "low", "close"]] = [100., 101., 92., 96.]
    bars.loc[23, ["open", "high", "low", "close"]] = [98., 103., 98., 101.]
    signals = pd.DataFrame([dict(signal_date=DAYS[20], stock_id="2314", period="short", direction=1,
                                 industry="tech", entry_price=100., confidence=78., atr=2., stop_mult=2.)])
    cfg = replace(CFG, participation_rate=rate, end_date=DAYS[last])
    book = BacktestPrices({"2314": bars})
    result = run_backtest(cfg, signals, book)
    dates = DAYS[20:last+1]
    summary, _ = h.ledger(result, dates, np.zeros(len(dates)), {}, {"2314"}, allow_marks=True)
    legs = h.exit_legs(2025, "test", result, book, detail=True)
    verify_orders(result, legs, book, dates)
    return result, summary, book, legs


def test_partial_stop_is_carried_and_terminal_inventory_remains_marked():
    result, summary, book, legs = simulate()
    assert result.decisions[0]["order_shares"] == 6000
    assert [t.shares for t in result.trades] == [1000, 1000, 1000]
    assert [t.exit_reference for t in result.trades[1:]] == [98., 100.]
    assert all(t.exit_reason.startswith("續掛") for t in result.trades[1:])
    remaining, = result.unsettled
    assert remaining["reason"] == "VOLUME_LIMIT" and remaining["shares"] == 3000
    assert summary["mark_cents"] == 30000000 and summary["zero_recovery_pct"] < summary["return_pct"]
    evidence, flagged = participation(result, book)
    assert evidence["sides"] == 4 and evidence["over_10pct"] == 1
    assert flagged[0]["participation_pct"] == 40 and flagged[0]["side"] == "buy"
    legs[0]["entry_fee_cents"] += 1
    with pytest.raises(ValueError, match="basis"):
        verify_orders(result, legs, book, DAYS[20:])


def test_tp1_residual_and_terminal_sale_consume_a_single_daily_budget():
    result, _, book, legs = simulate(target=True, last=22)
    assert len(legs) == 1 and legs[0]["shares"] == 1000 and legs[0]["exit_reason"].startswith("TP1")
    assert result.unsettled[0]["shares"] == 5000
    assert [(a["stage"], a["allowed"]) for a in result.constraints] == [
        ("partial", 1000), ("trigger", 0), ("terminal", 0)]
    assert participation(result, book)[0]["sides"] == 2
    legs[0]["slippage_bp"] -= 1
    with pytest.raises(ValueError, match="slippage"):
        verify_orders(result, legs, book, DAYS[20:23])


def test_observed_volume_cannot_retroactively_improve_or_shrink_an_opening_fill():
    low, _, book, _ = simulate(entry_volume=1000)
    normal, _, _, _ = simulate(entry_volume=300000)
    assert low.decisions == normal.decisions and low.entries == normal.entries
    assert not low.trades and low.unsettled[0]["shares"] == 6000
    with pytest.raises(ValueError, match="Participation breach"):
        participation(low, book)
    one, _, _, _ = simulate(prior=40000)
    assert one.decisions[0]["requested_shares"] == 6000 and one.decisions[0]["order_shares"] == 1000
    denied, _, _, _ = simulate(prior=39999)
    assert not denied.trades and denied.decisions[0]["reason"] == "volume_cap"


def test_exit_slippage_uses_both_effective_rates_and_never_debits_twice():
    result, _, _, legs = simulate(entry_volume=300000, target=True)
    assert [t.exit_reason.split()[0] for t in result.trades] == ["TP1", "TP2"]
    terminal, _, _, _ = simulate(entry_volume=300000, last=21)
    for run in (result, terminal):
        for trade in run.trades:
            expected = trade.entry_price / trade.entry_reference - trade.exit_price / trade.exit_reference
            assert expected > 0 and trade.slippage_pct == pytest.approx(expected)
        assert run.equity_curve.total_equity.iloc[-1] == pytest.approx(
            CFG.initial_capital + sum(t.pnl_net for t in run.trades))


def test_audit_recomputes_budget_even_when_an_inflated_cap_did_not_change_the_fill(monkeypatch):
    result, _, book, _ = simulate()
    series = book.bars["2314"]
    actual = series.capacity

    def too_high(day, cfg, *, include_close):
        cap, count = actual(day, cfg, include_close=include_close)
        return cap + 1000, count

    monkeypatch.setattr(series, "capacity", too_high)
    with pytest.raises(ValueError, match="Pre-trade capacity mismatch"):
        participation(result, book)


@pytest.mark.parametrize("bad", [0, -.01, 1.1, float("nan"), True, "25%"])
def test_invalid_volume_constraints_fail_closed(bad):
    with pytest.raises(ValueError, match="participation_rate"):
        replace(CFG, participation_rate=bad).validate()

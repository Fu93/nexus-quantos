"""Price units at a split and the distinction between fills and modeled costs."""
from dataclasses import replace
from decimal import Decimal
import csv
from pathlib import Path

import pandas as pd
import pytest

from core.replay_attribution import _execution
from scripts.run_holdout import SPLITS, exit_legs, features, split_features, summarize
from scripts.verify_holdout import verify
from taiwan_strategy.backtest.engine import BacktestConfig, BacktestPrices, run_backtest

SITE = Path(__file__).resolve().parents[1] / "docs/site"
DAYS = ["2025-07-11", "2025-07-14", "2025-07-21", "2025-07-22"]


def test_indicators_change_units_only_from_the_split_onwards():
    days = pd.bdate_range("2025-04-07", periods=80).strftime("%Y-%m-%d")
    close = pd.Series(range(100, 180), dtype=float)
    bars = pd.DataFrame(dict(date=days, open=close, high=close+1, low=close-1, close=close, volume=1000))
    baseline = features(bars)
    raw = bars.copy()
    raw.loc[70:, ["open", "high", "low", "close"]] /= 10
    actual = split_features(raw, {days[70]: 10})
    for field in ("ema21", "atr"):
        pd.testing.assert_series_equal(actual[field][:70], baseline[field][:70])
        assert actual[field][70:].to_numpy() == pytest.approx(baseline[field][70:].to_numpy() / 10)
    assert actual.momentum_base[70] == 15
    assert not actual.large_gap[70]
    assert actual.close[69] == 169 and actual.close[70] == 17
    with pytest.raises(ValueError):
        split_features(raw, {days[70]: 0})
    with pytest.raises(ValueError):
        BacktestPrices({"6919": actual.assign(share_unit=[1]*78 + [10, 2])})


def _scenario(before, direction=1):
    prices = [100., 100., 10., 10.]
    bars = pd.DataFrame([dict(date=d, open=p, close=p, low=p, high=p, volume=10000000)
                         for d, p in zip(DAYS, prices)])
    if not before:
        bars = bars.drop(1)
    bars = split_features(bars, SPLITS["6919"])
    sig = pd.DataFrame([dict(stock_id="6919", signal_date=DAYS[0], direction=direction, period="mid",
                             confidence=90, entry_price=100., atr=4., stop_mult=3., industry="health")])
    cfg = BacktestConfig(DAYS[0], DAYS[-1], initial_capital=10000000., skip_suspended=False,
                         short_inventory={DAYS[1]: {"6919": 5000}})
    return cfg, sig, {"6919": bars, "clock": pd.DataFrame({"date": DAYS})}


def test_suspended_order_uses_new_atr_and_respects_day_order_expiry():
    cfg, signals, data = _scenario(False)
    locked = run_backtest(cfg, signals, data)
    assert not locked.trades and locked.decisions[0]["reason"] == "split_transition"
    cfg = replace(cfg, commit_open=False)
    result = run_backtest(cfg, signals, data)
    decision, = result.decisions
    assert (decision["atr_before"], decision["atr_after"], decision["split_factor"]) == (4, .4, 10)
    assert result.trades[0].entry_fill == 10
    assert signals.atr.item() == 4
    day = run_backtest(replace(cfg, skip_suspended=True), signals, data)
    assert not day.trades and day.decisions[0]["reason"] == "missing_next_session_quote"


@pytest.mark.parametrize("side", [1, -1])
def test_open_inventory_rebases_once_with_no_artificial_cash_flow(side):
    cfg, signals, frames = _scenario(True, side)
    result = run_backtest(cfg, signals, frames)
    curve = result.equity_curve
    assert curve.cash.iloc[1] == curve.cash.iloc[2]
    assert curve.market_value.iloc[1] == curve.market_value.iloc[2]
    leg, = result.trades
    assert leg.shares * leg.entry_fill == abs(curve.market_value.iloc[1])
    assert leg.entry_fill == leg.exit_fill == 10
    assert leg.pnl_net == pytest.approx(curve.total_equity.iloc[-1] - cfg.initial_capital)
    assert leg.pnl_net == pytest.approx(-sum((leg.commission_twd, leg.tax_twd,
                                            leg.impact_ticks_twd, leg.fixed_slippage_twd)))


def test_open_entry_never_pays_base_slippage_twice():
    cfg, signals, data = _scenario(True)
    market = run_backtest(cfg, signals, data)
    explicit = run_backtest(replace(cfg, entry_mode="T1_open_slippage"), signals, data)
    assert market.trades and market.trades == explicit.trades


def test_new_slippage_audit_keeps_the_frozen_split_export_schema():
    cfg, signals, frames = _scenario(True)
    book = BacktestPrices(frames)
    with (SITE / "split/holdout_fills.csv").open(encoding="utf-8") as stream:
        frozen = next(csv.reader(stream))
    original = run_backtest(replace(cfg, commit_open=False), signals, book)
    old, = exit_legs(2025, "primary", original, book, detail=True)
    assert list(old) == frozen
    current = run_backtest(cfg, signals, book)
    new, = exit_legs(2025, "primary", current, book, detail=True)
    assert new["slippage_bp"] == pytest.approx(current.trades[0].slippage_pct * 10000)


def test_corrected_account_has_same_inputs_and_records_rejected_split_order():
    original, corrected = verify(SITE), verify(SITE / "split")
    assert corrected["forward_splits"] == SPLITS
    assert corrected["summary"] == summarize(corrected["blocks"])
    assert original["files"]["holdout_inputs.csv"] == corrected["files"]["holdout_inputs.csv"]
    order, = corrected["blocks"][-1]["primary"]["split_orders"]
    assert order["stock_id"] == "6919" and order["reason"] == "position_cap"
    assert order["atr_after"] == pytest.approx(order["atr_before"] / 10)
    assert corrected["summary"]["primary"]["return_pct"]["mean"] == pytest.approx(-15.054167)


def test_every_published_fill_has_an_in_range_price_and_one_cost_bridge():
    with (SITE / "case-exits.csv").open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 131
    for row in rows:
        def amount(key):
            return Decimal(row[key])
        for side in ("entry", "exit"):
            assert amount(side+"_low") <= amount(side+"_fill") <= amount(side+"_high")
        market = (amount("exit_fill") - amount("entry_fill")) * int(row["quantity"])
        assert market == amount("reference_gross_twd")
        assert amount("net_twd") == market - sum(amount(k) for k in (
            "foregone_gap_twd", "fixed_slippage_twd", "impact_ticks_twd", "commission_twd", "tax_twd"))
    # No clamping the original effective prices or silently altering the market fill.
    row = rows[0]
    assert Decimal(row["entry_price"]) > Decimal(row["entry_high"])
    evidence = {k: float(v) if k not in ("stock_id", "signal_date", "period", "entry_date",
                                          "exit_date", "exit_reason") else v for k, v in row.items()}
    evidence.update(quantity=int(row["quantity"]), costs=float(row["costs_twd"]),
                    entry_costs=float(row["entry_costs_twd"]))
    _execution(evidence, 1)
    for field in ("entry_fill", "exit_fill", "fixed_slippage_twd", "commission_twd", "cash_slippage_twd"):
        with pytest.raises(ValueError):
            _execution({**evidence, field: evidence[field] + .01}, 1)

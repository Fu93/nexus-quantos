"""Published TWSE terms, independently of a broker or the private price cache."""
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from scripts import auction_actions as events, run_auction_study as study, run_holdout as h
from taiwan_strategy.backtest import engine as bt
from taiwan_strategy.backtest.actions import CorporateAction


def terms(symbol, day, kind, *values):
    return CorporateAction(symbol, day, kind, *map(D, values))


WALSIN = terms("2492", "2017-09-19", "reduction", "70.70", "74.72", "74.70", "937.838", 0, ".62162", 0, 0, 0)
EVERGREEN = terms("2603", "2022-09-19", "reduction", "80.80", "187", "187", 400, 0, 6, 0, 0, 0)
FENG_TAY = terms("9910", "2016-07-26", "mixed", 167, "144.64", "144.50", 1000, 120, 0, 5, 0, 0)


def holding(action, qty, entry, stop):
    portfolio = bt.Portfolio(bt.BacktestConfig("2015-01-01", "2025-01-01", initial_capital=10_000_000))
    pos = bt.Position(action.symbol, "2016-07-01", entry, qty, entry*qty, stop, 0., 1.,
                      peak_close=entry, tp1_price=entry+4, tp2_price=entry+8, atr=2.,
                      entry_reference=entry-.5, signal_date="2016-06-30")
    portfolio.add_position(pos)
    return portfolio, pos


def test_principal_return_is_neither_a_capital_gain_nor_buying_power():
    ledger, pos = holding(WALSIN, 8000, 72., 68.)
    cash, fee = ledger.cash, pos._open_fee
    ledger.apply_action(pos, WALSIN, WALSIN.effective)
    claim, = ledger.claims
    assert pos.shares == 7000 and claim.quantity == D("502.704")
    assert claim.cash == D("4972.96") and ledger.cash == cash
    assert pos.entry_value + claim.basis == pytest.approx(576000.)
    assert pos._open_fee + claim.entry_fee == pytest.approx(fee)
    assert pos.risk_anchor == pytest.approx(72 * 74.72/70.7)
    assert pos.risk_anchor != pos.entry_price
    assert pos.stop_price == 71.8 and pos.tp1_price > 76
    assert ledger.total_equity == pytest.approx(cash + 4972.96 + 7000 * 74.72 + claim.value)
    # Remove one leg, then the exact remainder. Neither residual is executable.
    trades = []
    for qty in (3000, 4000):
        bt._record_sale(ledger, pos, qty, 82., WALSIN.effective, "TP1 部分停利", None, trades,
                        kind="partial", age=5)
    assert not ledger.positions
    assert sum(t.shares for t in trades) == 7000
    assert sum(h.money(t.entry_price*t.shares) for t in trades) + h.money(claim.basis) == 57600000
    assert h.money(ledger.total_equity) == (1000000000 + sum(h.money(t.pnl_net) for t in trades)
                                           + h.money(claim.cash) + h.money(claim.value)
                                           - h.money(claim.basis) - h.money(claim.entry_fee))


def test_sub_lot_replacement_is_marked_without_a_sale_and_keeps_cost_basis():
    ledger, pos = holding(EVERGREEN, 1000, 90., 75.)
    cash, fee = ledger.cash, pos._open_fee
    ledger.apply_action(pos, EVERGREEN, EVERGREEN.effective)
    assert not ledger.positions and ledger.cash == cash
    claim, = ledger.claims
    assert claim.basis == 90000 and claim.entry_fee == fee
    assert claim.quantity == 400 and claim.cash == 6000
    claim.rebase({"share_unit": 4})
    assert claim.quantity == 1600 and claim.value == 400*187


def test_stock_and_cash_dividend_rebase_exit_levels_and_do_not_create_sellable_bonuses():
    portfolio, pos = holding(FENG_TAY, 2000, 166., 158.)
    portfolio.apply_action(pos, FENG_TAY, FENG_TAY.effective)
    assert portfolio.receivables == 10000. and portfolio.claims[0].quantity == 240
    assert pos.shares == 2000 and pos.stop_price < 146.5
    assert pos.entry_value + portfolio.claims[0].basis == pytest.approx(332000.)
    assert pos.atr == pytest.approx(2*144.64/167)
    bar = dict(date=FENG_TAY.effective, open=146.5, high=152., low=146., close=150.)
    fills = []
    _, _, reason = bt._check_exit(pos, bar, portfolio.config, portfolio, fills, current_date=bar["date"])
    assert not reason or "開盤跳空" not in reason


def test_ex_date_cannot_rewrite_prior_indicators_or_create_evergreen_momentum():
    # Only the event, pre-resumption close, exit-date close and 20-bar base are
    # historical observations. Other levels are controlled test inputs.
    dates = list(pd.bdate_range(end="2022-08-10", periods=60).strftime("%Y-%m-%d"))
    dates += list(pd.bdate_range("2022-08-11", periods=19).strftime("%Y-%m-%d")) + [EVERGREEN.effective]
    close = np.array([103.] * 60 + [80.8] * 19 + [169.])
    bars = h.features(pd.DataFrame(dict(date=dates, close=close, open=close, low=close-1,
                                        high=close+1, volume=2_000_000)))
    adjusted = events.apply_terms(bars, [EVERGREEN])
    for key in ("atr", "ema21", "large_gap", "close"):
        pd.testing.assert_series_equal(adjusted[key].iloc[:-1], bars[key].iloc[:-1])
    assert 100*(169/103-1) == pytest.approx(64.07767)
    rows = pd.DataFrame([dict(stock_id="2603", signal_date=dates[-1])])
    rank = study.priorities(SimpleNamespace(bars={"2603": adjusted}), rows)
    assert rank.momentum.iloc[0] * 100 == pytest.approx(-29.10441)
    assert h.ema_signals({"2603": adjusted}, {"2603": "shipping"}, dates[-1:]).empty
    assert adjusted.volume_unit.iloc[-1] == .4
    assert bt.auction_risk(adjusted.tail(20).to_dict("records"))[1] < .05


def test_transition_expires_even_when_the_open_looks_affordable():
    days = ["2016-07-25", FENG_TAY.effective]
    bars = pd.DataFrame([dict(date=d, close=v, open=v, high=v, low=v, volume=1_000_000)
                         for d, v in zip(days, (167., 146.5))])
    signals = pd.DataFrame([dict(stock_id="9910", signal_date=days[0], direction=1,
                                 industry="textiles", confidence=78, period="mid", atr=2., entry_price=167.)])
    cfg = bt.BacktestConfig(*days, initial_capital=10_000_000)
    sim = bt.run_backtest(cfg, signals, {"9910": events.apply_terms(bars, [FENG_TAY])})
    assert not sim.trades and sim.decisions[0]["reason"] == "corporate_action_transition"
    assert sim.decisions[0]["order_shares"] > 0


def test_issuer_dates_terms_and_units_must_be_verified_before_use():
    assert events.deduplicate([WALSIN, WALSIN]) == [WALSIN]
    with pytest.raises(ValueError, match="Conflicting"):
        events.deduplicate([WALSIN, replace(WALSIN, refund=D(".3"))])
    with pytest.raises(ValueError):
        replace(WALSIN, replacement_per_1000=None)
    with pytest.raises(ValueError):
        replace(WALSIN, refund=D(0))
    with pytest.raises(ValueError):
        events.number("120 元／股", "股")
    with pytest.raises(ValueError, match="Pre-event close"):
        events.apply_terms(pd.DataFrame(dict(date=["2017-09-01", WALSIN.effective], close=[4., 74.])), [WALSIN])
    with pytest.raises(ValueError, match="premature"):
        bt.BacktestPrices({"2492": pd.DataFrame([dict(date="2017-09-01", action=WALSIN)])})

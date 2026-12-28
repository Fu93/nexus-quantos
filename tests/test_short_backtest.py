"""Taiwan daily simulations obey the same credit-lot and cash boundaries as paper fills."""
from dataclasses import replace

import pandas as pd
import pytest

from taiwan_strategy.backtest import engine as bt


DAYS = ["2026-05-04", "2026-05-05", "2026-05-06", "2026-05-07"]


def book(**overrides):
    signal = {"stock_id": "1104", "direction": -1, "period": "short", "signal_date": DAYS[0],
              "entry_price": 28., "atr": .8, "stop_mult": 2., "confidence": 80., "industry": "01"}
    prices = pd.DataFrame([
        dict(date=day, open=28., high=28.3, low=27.8, close=28.1, volume=20_000_000)
        for day in DAYS
    ])
    cfg = bt.BacktestConfig(DAYS[0], DAYS[-1], **overrides)
    return cfg, pd.DataFrame([signal]), {"1104": prices}


@pytest.mark.parametrize("supply", [None, {}, {DAYS[0]: {"1104": 4000}}, {DAYS[2]: {"1104": 4000}},
                                     {DAYS[1]: {"2308": 1000}}, {DAYS[1]: {"1104": "3000"}},
                                     {DAYS[1]: {"1104": True}}, {DAYS[1]: {"1104": -5}}])
def test_price_or_another_inventory_date_does_not_make_a_short_executable(supply):
    sim = bt.run_backtest(*book(short_inventory=supply))
    assert not sim.trades and sim.decisions[0]["reason"] == "short_inventory_unavailable"
    assert sim.decisions[0]["entry_date"] is None
    assert (sim.equity_curve.total_equity == 1000000.).all()


@pytest.mark.parametrize("supply", [0, 17, 999])
def test_no_partial_board_lot(supply):
    sim = bt.run_backtest(*book(short_inventory={DAYS[1]: {"1104": supply}}))
    assert not sim.trades and sim.decisions[0]["reason"] == "short_inventory_insufficient"


@pytest.mark.parametrize("margin", [float("nan"), float("inf"), .89, -1., False])
def test_margin_cannot_be_disabled(margin):
    sim = bt.run_backtest(*book(short_inventory={DAYS[1]: {"1104": 1000}}, short_margin_rate=margin))
    assert not sim.trades and sim.decisions[0]["reason"] == "invalid_short_margin"


def test_credit_short_proceeds_and_collateral_are_never_spendable():
    cfg, signals, prices = book(short_inventory={DAYS[1]: {"1104": 1999}})
    sim = bt.run_backtest(cfg, signals, prices)
    trade, = sim.trades
    assert trade.shares == 1000 and trade.direction == -1 and trade.entry_date == DAYS[1]
    curve = sim.equity_curve
    assert (curve.total_equity - curve.cash - curve.short_proceeds - curve.locked_margin
            - curve.market_value).abs().max() < 1e-8
    assert (curve.market_value + curve.gross_market_value).abs().max() < 1e-8
    for _, held in curve.iloc[1:-1].iterrows():
        assert held.short_proceeds == trade.entry_price * 1000
        assert held.locked_margin == pytest.approx(trade.entry_price * 900)
        assert held.cash < 1000000 - held.locked_margin
        assert held.market_value == -28100.
    last = curve.iloc[-1]
    assert last.market_value == last.short_proceeds == last.locked_margin == last.open_positions == 0
    assert last.cash == last.total_equity == pytest.approx(1000000 + trade.pnl_net)
    small = bt.run_backtest(replace(cfg, initial_capital=10000), signals, prices)
    assert not small.trades and small.decisions[0]["reason"] == "short_below_board_lot"


@pytest.mark.parametrize("shares,partial", [(1000, 0), (2000, 1000), (3000, 1000)])
def test_partial_profit_never_releases_collateral_on_an_odd_lot(shares, partial):
    config = bt.BacktestConfig(DAYS[0], DAYS[-1])
    cash = bt.Portfolio(config)
    pos = bt.Position(stock_id="1104", entry_date=DAYS[0], entry_price=100., shares=shares,
                      entry_value=shares * 100., stop_price=108., trailing_stop=0., position_sizing_mult=1.,
                      industry="01", direction=-1, tp1_price=80., tp2_price=70., period="short",
                      peak_close=100., atr=2., max_hold_days=5, _orig_shares=shares)
    cash.add_position(pos)
    trades = []
    day = dict(date=DAYS[1], open=85., high=86., low=79., close=80., volume=1000000)
    bt._check_exit(pos, day, config, cash, trades, current_date=DAYS[1])
    cash.update_market_values({"1104": 80.})
    assert sum(t.shares for t in trades) == partial
    assert pos.tp1_executed is bool(partial)
    assert pos.shares == shares - partial
    assert pos.locked_margin == pytest.approx((shares - partial)*90)
    last = cash.closing_balances()
    assert last["short_proceeds"] == 100*(shares - partial)
    assert last["market_value"] == -80*(shares - partial)
    pnl, _, _ = cash.remove_position(pos, 80., DAYS[2], "cover")
    assert cash.total_equity == pytest.approx(1000000 + pnl + sum(t.pnl_net for t in trades))


@pytest.mark.parametrize("bad", [0, 2, -1.2, False, float("nan"), "1"])
def test_malformed_direction_must_not_default_to_long_or_short(bad):
    cfg, signals, prices = book()
    signals["direction"] = bad
    with pytest.raises(ValueError, match="direction"):
        bt.run_backtest(cfg, signals, prices)

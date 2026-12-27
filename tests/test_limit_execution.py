"""A limit order may not buy more than the observed capacity or pay above its cap."""
from dataclasses import replace
import math

import pandas as pd
import pytest

from core.limit_fill_engine import LimitFillEngine as Match
from core.tick_mesh import tick_distance, tick_step, tw_tick_flags
from taiwan_strategy.backtest import engine as bt

DAYS = ["2026-11-02", "2026-11-03", "2026-11-04"]


@pytest.mark.parametrize(("symbol", "boundary"), [
    ("2330", 10.), ("2330", 50.), ("2330", 100.), ("2330", 500.), ("2330", 1000.),
    ("0050", 50.), ("0050", 100.), ("TX", 24750.),
])
def test_fill_counts_real_levels_in_both_directions_at_every_boundary(symbol, boundary):
    flags = tw_tick_flags(symbol)
    prev = tick_step(boundary, -1, **flags)
    top = tick_step(boundary, 2, **flags)
    assert tick_distance(prev, top, **flags) == tick_distance(top, prev, **flags) == 3
    assert tick_distance(boundary, prev, **flags) == 1
    assert tick_distance(boundary, boundary, **flags) == 0
    for short in (True, False):
        order = dict(limit_price=prev if short else top, open_price=prev if short else top,
                     high_price=top, low_price=prev, close_price=boundary, volume=1000,
                     symbol=symbol, is_short=short, order_shares=500)
        result = Match.evaluate_single_bar_fill(**order, min_penetration_ticks=3)
        assert result.is_filled and result.penetration_ticks == 3 and result.filled_shares == 500
        assert not Match.evaluate_single_bar_fill(**order, min_penetration_ticks=4).is_filled


def test_an_etf_trade_at_49_99_is_one_step_below_50():
    args = dict(limit_price=50, open_price=50.05, high_price=50.10, low_price=49.99, close_price=50., volume=5000)
    assert Match.evaluate_queue_depletion_fill(**args, symbol="0052").penetration_ticks == 1
    assert Match.evaluate_single_bar_fill(**args, symbol="0052").fill_price == 50.
    assert not Match.evaluate_queue_depletion_fill(**args, symbol="2330").is_filled
    with pytest.raises(ValueError, match="ladder"):
        tick_distance(49.99, 50.)


def _touch(**patch):
    return dict(limit_price=98.5, open_price=98.6, high_price=98.6, low_price=98.5, close_price=98.5,
                volume=2000, order_shares=16243, symbol="2330") | patch


@pytest.mark.parametrize("change", [
    {"open_price": float("nan")}, {"low_price": float("-inf")}, {"close_price": 98.7},
    {"open_price": 98.4}, {"high_price": 98.45}, {"high_price": None}, {"volume": -1},
    {"volume": 0}, {"volume": 6.5}, {"volume": math.inf}, {"volume": True}, {"order_shares": True},
    {"order_shares": -10}, {"order_shares": 1.5}, {"lot_size": 0}, {"lot_size": 1000},
    {"limit_price": 0.}, {"limit_price": math.nan}, {"is_short": "no"}, {"stop_loss": 101.},
    {"stop_loss": 0.}, {"stop_loss": math.inf}, {"stop_loss": -.1}, {"stop_loss": .001},
])
def test_invalid_prices_and_orders_cannot_turn_into_a_fill(change):
    for method in (Match.evaluate_queue_depletion_fill, Match.evaluate_single_bar_fill):
        r = method(**_touch(**change))
        assert not r.is_filled and r.fill_ratio == r.filled_shares == r.fill_price == 0
        assert r.executed_day_index == -1 and r.exit_price is None


@pytest.mark.parametrize("shares,expected", [(1, 1), (500, 500), (501, 500), (16243, 500), (10_000_001, 500)])
def test_queue_capacity_is_an_integer_bound_even_if_the_fill_ratio_rounds_to_zero(shares, expected):
    r = Match.evaluate_queue_depletion_fill(**_touch(order_shares=shares), adv_20_shares=200000)
    assert r.filled_shares == expected and r.fill_ratio == expected / shares
    assert r.queue_depleted_volume == pytest.approx(1000)
    assert r.is_filled and r.fill_price == 98.5


def test_touch_at_the_open_is_not_a_guaranteed_fill_and_needs_prior_depth():
    args = _touch(open_price=98.5, high_price=98.5, volume=500)
    assert not Match.evaluate_single_bar_fill(**args).is_filled
    assert Match.evaluate_single_bar_fill(**args, min_penetration_ticks=0).filled_shares == 500
    assert Match.evaluate_queue_depletion_fill(**args).fill_status == "UNFILLED_MISSING_HISTORY"
    assert not Match.evaluate_queue_depletion_fill(**args, adv_20_shares=200000.).is_filled
    for ratio in [None, -.2, 1.1, True, float("nan")]:
        assert not Match.evaluate_queue_depletion_fill(**args, adv_20_shares=200000, queue_ahead_ratio=ratio).is_filled


def test_multi_day_window_never_assumes_an_unknown_day_did_not_fill():
    quote = dict(open=50.1, high=50.1, low=50., close=50., volume=450)
    cross = quote | {"low": 49.99}
    res = Match.match_multi_day_window(50., [quote, cross], symbol="0052", order_shares=600)
    assert res.executed_day_index == 1 and res.filled_shares == 450
    assert not Match.match_multi_day_window(50., [quote, cross], max_wait_days=1, symbol="0052").is_filled
    assert not Match.match_multi_day_window(50., [{}, cross], symbol="0052").is_filled


def _inputs(*, side=1, mode="queue_depletion", bar=(98.60, 98.60, 98.5, 98.5, 2000), symbol="2330"):
    quotes = [(100., 101., 99., 100., 200000), bar, (100., 101., 99., 100., 100000)]
    prices = pd.DataFrame([dict(date=day, open=o, high=h, low=l, close=c, volume=v)
                           for day, (o, h, l, c, v) in zip(DAYS, quotes, strict=True)])
    signal = pd.DataFrame([dict(stock_id=symbol, signal_date=DAYS[0], entry_price=102., atr=2.,
                                stop_price=100-5*side, direction=side, period="mid", confidence=80, industry="t")])
    config = bt.BacktestConfig(DAYS[0], DAYS[-1], entry_mode="T1_pullback_limit", initial_capital=20000000,
                               limit_fill_mode=mode, short_inventory={DAYS[1]: {symbol: 10000}})
    return config, signal, {symbol: prices}


@pytest.mark.parametrize("volume,capacity", [(1000, 0), (1002, 1), (2000, 500), (4000, 1500)])
def test_replay_uses_signal_close_and_precomputed_size_then_caps_the_fill(volume, capacity):
    cfg, signals, data = _inputs(bar=(98.6, 98.6, 98.5, 98.5, volume))
    sim = bt.run_backtest(cfg, signals, data)
    d, = sim.decisions
    assert d["order_shares"] == 16243 and d["filled_shares"] == capacity and d["limit_price"] == 98.50
    if capacity:
        trade, = sim.trades
        assert trade.shares == capacity and trade.entry_price == trade.entry_reference == 98.5
        assert sim.equity_curve.iloc[-1]["total_equity"] == pytest.approx(cfg.initial_capital + trade.pnl_net)
    else:
        assert d["reason"] == "queue_not_depleted" and not sim.trades


@pytest.mark.parametrize("mode", ["touch", "conservative", "queue_depletion"])
@pytest.mark.parametrize(("side", "bar", "bound"), [(1, (94., 98., 94., 96., 20000), 98.5),
                                                    (-1, (107., 108., 104., 106., 20000), 101.5)])
def test_gap_through_preplaced_stop_never_books_an_unavailable_better_exit(mode, side, bar, bound):
    cfg, signals, data = _inputs(side=side, mode=mode, bar=bar)
    sim = bt.run_backtest(cfg, signals, data)
    t, = sim.trades
    assert t.entry_date == t.exit_date == DAYS[1] and t.hold_days == 0
    assert t.entry_reference == t.exit_reference == t.exit_price == bar[0]
    assert side * (bound - t.entry_price) >= 0 and t.pnl_net < 0
    assert round((t.exit_price - t.entry_price) * side * t.shares - t.costs, 2) == t.pnl_net
    assert sim.equity_curve.iloc[-1]["total_equity"] == pytest.approx(cfg.initial_capital + t.pnl_net)


def test_credit_cover_cannot_create_partial_lots_at_a_queue():
    sim = bt.run_backtest(*_inputs(side=-1, bar=(101.5, 101.5, 101.5, 101.5, 2910)))
    assert sim.decisions[0]["order_shares"] == 10000
    assert sim.trades[0].shares == sim.decisions[0]["filled_shares"] == 2000
    assert sim.trades[0].entry_price == 101.50
    sim = bt.run_backtest(*_inputs(side=-1, bar=(101.5, 101.5, 101.5, 101.5, 1499)))
    assert not sim.trades and sim.decisions[0]["filled_shares"] == 0


def test_bad_sizing_and_unknown_fill_rules_do_not_fall_back_to_default_orders(monkeypatch):
    from taiwan_strategy.risk import position_sizing

    def unavailable(**kwargs):
        raise ValueError("no risk inputs")

    cfg, signals, data = _inputs()
    with pytest.raises(ValueError, match="fill mode"):
        bt.run_backtest(replace(cfg, limit_fill_mode="typo"), signals, data)
    monkeypatch.setattr(position_sizing, "calc_portfolio_risk_budget_sizing", unavailable)
    result = bt.run_backtest(cfg, signals, data)
    assert not result.trades and result.decisions[0]["reason"] == "sizing_unavailable"

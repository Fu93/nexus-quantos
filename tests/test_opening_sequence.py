"""Protect the decision clock, queue rules and the residual after each target."""
from dataclasses import replace

import pandas as pd
import pytest

from taiwan_strategy.backtest import engine as bt

DAYS = ("2024-05-06", "2024-05-07", "2024-05-08")


def opening_run(opening, mode="T1_open", side=1, *, capital=10_000_000, borrow=9000):
    cfg = bt.BacktestConfig(DAYS[0], DAYS[-1], entry_mode=mode, initial_capital=capital,
                            short_inventory={DAYS[1]: {"2603": borrow}})
    signals = pd.DataFrame([dict(signal_date=DAYS[0], stock_id="2603", confidence=78, atr=2.,
                                 period="short", direction=side, entry_price=100., stop_mult=2.,
                                 industry="shipping")])
    frame = pd.DataFrame([dict(date=d, open=opening if i == 1 else 100., high=105., low=95.,
                               close=100., volume=5000000) for i, d in enumerate(DAYS)])
    return bt.run_backtest(cfg, signals, {"2603": frame})


@pytest.mark.parametrize("mode", ["T1_open", "T1_open_slippage"])
@pytest.mark.parametrize("side", [1, -1])
def test_default_sizing_reserves_lots_before_an_opening_gap(mode, side):
    low, high = (opening_run(px, mode, side) for px in (96., 104.))
    assert low.decisions == high.decisions
    decision, = low.decisions
    assert decision["signal_date"] == DAYS[0] and decision["entry_date"] == DAYS[1]
    assert decision["order_shares"] == decision["filled_shares"] == 6000
    assert decision["reserved_cash"] == bt._opening_debit(
        low.config, "2603", side, decision["reserve_price"] * decision["order_shares"])
    assert sum(t.shares for t in low.trades) == sum(t.shares for t in high.trades) == 6000
    assert not opening_run(96., mode, side, capital=1_000_000).trades


def test_locate_can_only_reduce_the_committed_short_in_whole_lots():
    partial = opening_run(96., side=-1, borrow=1500)
    decision, = partial.decisions
    assert decision["order_shares"] == 6000 and decision["filled_shares"] == 1000
    assert sum(t.shares for t in partial.trades) == 1000


def position(shares=8000, *, side=1, gap="cap"):
    cfg = bt.BacktestConfig(DAYS[0], DAYS[-1], target_gap_policy=gap)
    portfolio = bt.Portfolio(cfg)
    pos = bt.Position("9958", DAYS[0], 89., shares, 89.*shares, 89.-3.9*side, 0., 1., direction=side,
                      tp1_price=89.+3.7*side, tp2_price=89.+8*side, peak_close=89., atr=2.,
                      entry_reference=89., _orig_shares=shares)
    portfolio.add_position(pos)
    return cfg, portfolio, pos


def settle(case, opening, high, low, close):
    cfg, portfolio, pos = case
    bar = dict(date=DAYS[1], open=opening, high=high, low=low, close=close, volume=5_000_000)
    fills = []
    quote, _, reason = bt._check_exit(pos, bar, cfg, portfolio, fills, current_date=DAYS[1])
    return quote, reason, fills


@pytest.mark.parametrize("side", [1, -1])
def test_one_lot_crossing_first_target_has_no_fill_or_stop_change(side):
    case = position(1000, side=side)
    pos = case[-1]
    original = replace(pos)
    quote, _, legs = settle(case, 89., 94. if side == 1 else 90., 84. if side == -1 else 88., 89.)
    assert not legs and quote is None
    assert not pos.tp1_executed and pos.stop_price == original.stop_price and pos.shares == 1000
    assert pos._open_fee == original._open_fee
    final = position(1000, side=side)
    quote, reason, legs = settle(final, 89.+9*side, 99., 79., 90.)
    assert quote == final[-1].tp2_price and reason.startswith("TP2") and not legs


@pytest.mark.parametrize(("gap", "first"), [("cap", 92.7), ("opening", 96.)])
def test_open_before_unknown_intraday_path_and_no_use_of_same_close(gap, first):
    case = position(gap=gap)
    quote, reason, legs = settle(case, 96., 96., 83.3, 94.)
    assert quote == 89. and "停損" in reason
    assert len(legs) == 1 and legs[0].exit_reference == first
    assert case[-1].tp1_executed and legs[0].shares == case[-1].shares == 4000
    assert case[1].positions[0] is case[-1]
    # Both resting targets already crossed at the auction.
    quote, reason, legs = settle(position(gap=gap), 98., 101., 83.3, 98.)
    assert quote == (97. if gap == "cap" else 98.) and reason.startswith("TP2")
    assert len(legs) == 1


def test_an_opening_touch_has_no_queue_priority_and_unknown_order_stays_adverse():
    for opening in (92.7, 90.):
        case = position()
        quote, reason, legs = settle(case, opening, 96., 83.3, 90.)
        assert not legs and not case[-1].tp1_executed
        assert quote == 85.1 and "停損" in reason


def test_opening_partial_uses_closing_trail_only_from_tomorrow():
    case = position()
    case[-1].tp2_price = 120.
    quote, reason, fills = settle(case, 96., 108., 93., 105.)
    assert quote is reason is None and len(fills) == 1
    assert case[-1].trailing_stop == 99.7
    cfg, portfolio, pos = case
    bar = dict(date=DAYS[2], open=99., high=100., low=98., close=100., volume=5_000_000)
    quote, _, reason = bt._check_exit(pos, bar, cfg, portfolio, fills, current_date=DAYS[2])
    assert quote == 99. and "開盤跳空" in reason

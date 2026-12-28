"""The cash account and completed trades must agree even after a partial exit."""
import pytest

from core.macd_strategy_engine import MACDTradingStateMachine, StrategyState
from core.oms.settlements import twse_charge
from core.trading_constants import sell_tax_rate


def enter(code="2603", **options):
    engine = MACDTradingStateMachine(symbol=code, **options)
    engine.on_bar_close(1, "2026-01-05", 100, 101, 99, 100, 1_000_000, 1., 1_000_000, True)
    engine.on_bar_close(2, "2026-01-06", 100, 103, 99, 102, 2_000_000, 1., 1_000_000)
    engine.on_bar_open(3, "2026-01-07", 102., 1_000_000.)
    assert engine.current_position["actual_stop"] == 98.
    return engine


def reconcile(engine, trade):
    assert trade.position_size == sum(x["shares"] for x in trade.exit_fills)
    cost = trade.entry_price * trade.position_size
    buy_fee = twse_charge(cost, engine.commission_rate)
    pnl = -cost - buy_fee
    assert trade.entry_commission == buy_fee
    for leg in trade.exit_fills:
        value = leg["price"] * leg["shares"]
        assert leg["commission"] == twse_charge(value, engine.commission_rate)
        assert leg["tax"] == twse_charge(value, sell_tax_rate(code=engine.symbol))
        pnl += value - leg["tax"] - leg["commission"]
    assert trade.pnl == pytest.approx(pnl)
    assert trade.return_pct == pytest.approx(round(pnl / (cost + buy_fee) * 100, 2))
    assert engine.state is StrategyState.FLAT and not engine.current_position
    assert len(engine.trade_history) == 1


@pytest.mark.parametrize("code", ["2603", "0050"])
def test_stop_on_entry_bar_precedes_even_a_recovered_close_and_new_target(code):
    engine = enter(code)
    budget = engine.current_position["budget_loss"]
    engine.on_bar_close(3, "2026-01-07", 102, 111, 97, 110, 3000000, 1., 1000000)
    trade, = engine.trade_history
    assert trade.exit_reason == "stop_loss" and trade.exit_time == trade.entry_time
    assert len(trade.exit_fills) == 1 and trade.exit_price < trade.stop_price
    assert -trade.pnl == budget
    reconcile(engine, trade)


def test_gap_below_protection_settles_at_the_observed_open_after_impact():
    engine = enter()
    budget = engine.current_position["budget_loss"]
    engine.on_bar_close(3, "2026-01-07", 102, 105, 100, 102, 1000000, 1., 1000000)
    trade = engine.on_bar_open(4, "2026-01-08", 95., 1_000_000.)
    assert trade.exit_price < 95. and trade.exit_reason == "stop_gap"
    assert -trade.pnl > budget
    reconcile(engine, trade)


def test_locked_limit_does_not_force_a_fill_or_erase_the_prior_stop():
    engine = enter()
    engine.on_bar_close(3, "2026-01-07", 102, 105, 100, 100, 1000000, 1., 1000000)
    assert engine.on_bar_open(4, "2026-01-08", 90., 1_000_000.) is None
    engine.on_bar_close(4, "2026-01-08", 90, 90, 90, 90, 1000000, 1., 1000000)
    assert engine.state is StrategyState.EXIT and not engine.trade_history
    trade = engine.on_bar_open(5, "2026-01-09", 88., 1_000_000.)
    assert trade.exit_price < 88. and trade.exit_time == "2026-01-09"
    reconcile(engine, trade)


@pytest.mark.parametrize("code", ["2603", "0050"])
def test_partial_reduction_and_moved_stop_are_never_executed_retroactively(code):
    engine = enter(code)
    original = engine.current_position["position_size"]
    engine.on_bar_close(3, "2026-01-07", 102, 110, 99, 109, 1000000, 1., 1000000)
    assert not engine.trade_history and engine.current_position["position_size"] == original
    assert engine.current_position["stop_price"] > engine.current_position["entry_price"]
    assert engine.on_bar_open(4, "2026-01-08", 108., 1_000_000.) is None
    assert engine.current_position["position_size"] == original - original // 2
    engine.on_bar_close(4, "2026-01-08", 108., 111., 104., 107., 1_500_000, 1., 1_000_000,
                        exit_trigger_condition=True)
    trade = engine.on_bar_open(5, "2026-01-09", 105., 1_000_000.)
    first, last = trade.exit_fills
    assert first["time"] == "2026-01-08" and first["shares"] == original // 2
    assert first["price"] < 108 and last["price"] < 105
    reconcile(engine, trade)

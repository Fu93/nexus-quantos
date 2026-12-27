"""A breakout is a decision. A trade still needs a later, fundable open."""
import pytest

from core import macd_strategy_engine as m
from core.tick_mesh import is_valid_tick_price
from core.trading_constants import MAX_SINGLE_POSITION_PCT, sell_tax_rate


def pending(**kwargs):
    machine = m.MACDTradingStateMachine(**kwargs)
    machine.on_bar_close(1, "2026-01-05", 100, 105, 95, 102, 1_000_000, 2, 1_000_000, True)
    return machine


def confirmed(**kwargs):
    machine = pending(**kwargs)
    machine.on_bar_close(2, "2026-01-06", 102, 107, 100, 106, 1_300_000, 2, 1_000_000)
    assert machine.current_position["pending_fill"]
    return machine


@pytest.mark.parametrize("atr", [None, 0, -1, 95, True, float("nan"), float("inf")])
def test_no_measured_atr_or_nonpositive_stop_cannot_start_a_candidate(atr):
    machine = m.MACDTradingStateMachine()
    candidate = machine.on_bar_close(1, "2026-01-05", 100, 105, 95, 102, 1_000_000, atr, 1_000_000, True)
    assert candidate is None and machine.state is m.StrategyState.FLAT
    assert not machine.current_position


@pytest.mark.parametrize("volume,mean", [
    (None, 1_000_000), (True, 1_000_000), (1_199_999, 1_000_000),
    (1_300_000, None), (1_300_000, 0), (1_300_000, float("nan")),
])
def test_absent_or_weak_breakout_volume_cannot_confirm(volume, mean):
    machine = pending()
    candidate = machine.on_bar_close(2, "2026-01-06", 102, 107, 100, 106, volume, 2, mean)
    assert candidate.status == "invalidated_volume_trap"
    assert machine.state is m.StrategyState.FLAT and not machine.current_position


def test_last_confirmation_close_is_inclusive_and_never_restarts_the_key_bar():
    machine = pending(max_signal_bars=2)
    machine.on_bar_close(2, "2026-01-06", 102, 107, 100, 105, 1_300_000, 2, 1_000_000, True)
    assert machine.active_candidate.key_high == 105
    candidate = machine.on_bar_close(3, "2026-01-07", 102, 107, 100, 105, 1_300_000, 2, 1_000_000)
    assert candidate.status == "expired"
    assert machine.state is m.StrategyState.FLAT
    assert confirmed(max_signal_bars=1).current_position["pending_fill"]


@pytest.mark.parametrize("capital,opening", [
    (0, 106), (10, 106), (1_000_000, 92), (1_000_000, 93), (1_000_000, 0),
    (1_000_000, float("nan")), (float("inf"), 106), (1_000_000, 116.5),
])
def test_no_minimum_share_or_entry_through_stop_or_at_ceiling(capital, opening):
    machine = confirmed()
    assert machine.on_bar_open(3, "2026-01-07", opening, capital) is None
    assert machine.state is m.StrategyState.FLAT and not machine.current_position
    assert machine.last_rejection and not machine.trade_history


@pytest.mark.parametrize("index,stamp", [
    (2, "2026-01-06"), (3, "2026-01-06"), (4, "2026-01-08"), (3, "2026-01-08"),
])
def test_order_can_only_trade_the_open_after_confirmation(index, stamp):
    machine = confirmed()
    machine.on_bar_open(index, stamp, 106, 1_000_000)
    assert not machine.current_position and machine.last_rejection == "missed_entry_open"


@pytest.mark.parametrize("code", ["2603", "0050"])
def test_opening_size_respects_rounded_stop_loss_fees_and_value(code):
    from core.oms.settlements import twse_charge

    machine = confirmed(symbol=code)
    machine.on_bar_open(3, "2026-01-07", 106, 1_000_000)
    p = machine.current_position
    assert is_valid_tick_price(p["entry_price"], is_etf=code=="0050")
    cost = p["entry_price"] * p["position_size"]
    at_stop = p["budget_exit"] * p["position_size"]
    entry_fee = twse_charge(cost, machine.commission_rate)
    loss = cost - at_stop + entry_fee + twse_charge(at_stop, machine.commission_rate)
    loss += twse_charge(at_stop, sell_tax_rate(code=code))
    assert 0 < cost <= (1_000_000 - entry_fee) * MAX_SINGLE_POSITION_PCT
    assert p["budget_loss"] == pytest.approx(loss)
    assert loss <= 1_000_000 * machine.risk_per_trade
    assert p["position_size"] > 0


def test_partial_indicators_do_not_create_zero_valued_divergence_pivots():
    detector = m.CausalDivergenceDetector(k_window=1)
    for values in ([None, None, None], [0., float("nan"), 0.]):
        assert detector.process_bar(2, [100., 90., 95.], values, [0., 0., 0.]) is None
    assert not detector.confirmed_pivots


def test_duplicate_close_cannot_age_or_confirm_a_pending_signal():
    machine = pending()
    for index, day in ((1, "2026-01-05"), (2, "2026-01-05"), (3, "2026-01-07")):
        with pytest.raises(ValueError, match="closing event"):
            machine.on_bar_close(index, day, 102, 107, 100, 106, 1_300_000, 2, 1_000_000)
    assert machine.state == m.StrategyState.SIGNAL_PENDING and machine.active_candidate.age == 0

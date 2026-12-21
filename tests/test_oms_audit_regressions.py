"""Focused OMS regressions for issues reproduced during the read-only audit."""

import json
import math

import pytest

from core.oms.order import Order, OrderAction
from core.oms.router import PaperBrokerClient


def _order(order_id, action, price, quantity=1000):
    return Order(
        order_id=order_id,
        stock_id="2330",
        action=action,
        quantity=quantity,
        price=price,
    )


@pytest.mark.parametrize("bad_price", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_order_price_is_rejected_without_account_mutation(bad_price):
    broker = PaperBrokerClient(initial_cash=1_000_000.0)

    result = broker.submit_order(order=_order("BAD-PRICE", OrderAction.BUY, bad_price))

    assert result["status"] == "REJECTED"
    assert result["error_reason"].startswith("INVALID_PRICE")
    assert broker.cash == 1_000_000.0
    assert broker.positions == {}


def test_opening_short_cannot_overwrite_existing_long_position():
    broker = PaperBrokerClient(initial_cash=1_000_000.0)
    bought = broker.submit_order(symbol="2330", action="BUY", price=100.0, shares=1000)
    assert bought["status"] == "FILLED"
    position_before = dict(broker.positions["2330"])
    cash_before = broker.cash

    result = broker.submit_order(symbol="2330", action="SHORT_SELL", price=100.0, shares=1000)

    assert result["status"] == "REJECTED"
    assert "POSITION_CONFLICT" in result["error_reason"]
    assert broker.positions["2330"] == position_before
    assert broker.cash == cash_before


def test_consecutive_loss_lock_blocks_new_risk_but_allows_held_position_exit():
    broker = PaperBrokerClient(initial_cash=1_000_000.0)
    bought = broker.submit_order(symbol="2330", action="BUY", price=100.0, shares=1000)
    assert bought["status"] == "FILLED"
    streak_gate = broker.risk_gate.streak_gate
    for _ in range(3):
        streak_gate.record_settled_trade("2330", "LONG", -0.01)

    blocked_entry = broker.submit_order(symbol="2317", action="BUY", price=100.0, shares=1000)
    assert blocked_entry["status"] == "REJECTED"
    assert "CONSECUTIVE_LOSS_LOCKOUT" in blocked_entry["error_reason"]

    exit_order = broker.submit_order(symbol="2330", action="SELL", price=100.0, shares=1000)
    assert exit_order["status"] == "FILLED"
    assert "2330" not in broker.positions


@pytest.mark.parametrize("bad_cash", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_ledger_cash_is_rejected_without_loading(bad_cash, tmp_path):
    ledger = {
        "version": PaperBrokerClient.LEDGER_VERSION,
        "cash": bad_cash,
        "initial_equity": 1_000_000.0,
        "high_water_mark": 1_000_000.0,
        "realized_pnl_twd": 0.0,
        "positions": {},
    }
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger), encoding="utf-8")
    broker = PaperBrokerClient(initial_cash=500_000.0)

    with pytest.raises(ValueError, match="finite"):
        broker.load_state(str(path))

    assert broker.cash == 500_000.0
    assert broker.positions == {}


def test_single_symbol_exposure_is_capped_at_twenty_percent_of_equity():
    broker = PaperBrokerClient(initial_cash=10_000_000.0)

    at_cap = broker.submit_order(symbol="2330", action="BUY", price=100.0, shares=19_950)
    assert at_cap["status"] == "FILLED"
    marked_value = broker._calc_position_notional("2330", broker.positions["2330"])
    assert marked_value + at_cap["commission_twd"] <= 2_000_000.0

    over_cap = broker.submit_order(symbol="2330", action="BUY", price=100.0, shares=4_000)
    assert over_cap["status"] == "REJECTED"
    assert "POSITION_LIMIT_EXCEEDED" in over_cap["error_reason"]
    assert broker.positions["2330"]["shares"] == 19_950
    assert math.isfinite(broker.cash)


def test_short_position_is_capped_at_twenty_percent_of_equity():
    broker = PaperBrokerClient(initial_cash=1_000_000.0)
    cash_before = broker.cash

    result = broker.submit_order(symbol="2330", action="SHORT_SELL", price=600.0, lots=1)

    assert result["status"] == "REJECTED"
    assert "POSITION_LIMIT_EXCEEDED" in result["error_reason"]
    assert broker.positions == {}
    assert broker.cash == cash_before

    adequately_funded = PaperBrokerClient(initial_cash=4_000_000.0)
    allowed = adequately_funded.submit_order(symbol="2330", action="SHORT_SELL", price=600.0, lots=1)
    assert allowed["status"] == "FILLED"
    short_value = adequately_funded._calc_position_notional("2330", adequately_funded.positions["2330"])
    assert short_value / adequately_funded.get_account_summary()["total_equity_twd"] <= 0.20

    covered = adequately_funded.submit_order(symbol="2330", action="BUY_TO_COVER", price=610.0, lots=1)
    assert covered["status"] == "FILLED"
    assert "2330" not in adequately_funded.positions
    assert adequately_funded.cash > 3_980_000.0


def test_wrong_direction_cover_does_not_change_long_position():
    broker = PaperBrokerClient(initial_cash=1_000_000.0)
    opened = broker.submit_order(symbol="2330", action="BUY", price=100.0, shares=1000)
    assert opened["status"] == "FILLED"
    position_before = dict(broker.positions["2330"])
    cash_before = broker.cash

    result = broker.submit_order(symbol="2330", action="BUY_TO_COVER", price=100.0, shares=1000)

    assert result["status"] == "REJECTED"
    assert "POSITION_SIDE_MISMATCH" in result["error_reason"]
    assert broker.positions["2330"] == position_before
    assert broker.cash == cash_before

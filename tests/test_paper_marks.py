"""A failed mark cannot leak into valuation. Percent formatting must never trigger a trade."""
from copy import deepcopy

import pytest

from core.oms.router import PaperBrokerClient


@pytest.mark.parametrize("operation", ["update_mark_to_market", "get_margin_status", "enforce_margin"])
@pytest.mark.parametrize("price", [True, False, None, "100", -1, 0, float("nan"), float("inf"), 10**400, 1e307])
def test_bad_second_observation_cannot_advance_first_mark_or_watermark(operation, price):
    account = PaperBrokerClient()
    for symbol in ("2330", "2603"):
        assert account.submit_order(symbol=symbol, price=100, shares=1000)["status"] == "FILLED"
    before = account.get_account_summary()
    events = account.get_audit_journal()["total_events"]
    with pytest.raises(ValueError):
        getattr(account, operation)({"2330": 190, "2603": price})
    assert account.get_account_summary() == before
    assert account.get_audit_journal()["total_events"] == events


def test_only_unambiguous_mark_aliases_can_update_holdings():
    account = PaperBrokerClient()
    account.submit_order(symbol="2330", price=100, shares=1000)
    before = account.get_account_summary()
    for values in ({"2330": 105, "2330.TW": 107}, {None: 106}, [], {"": 110}):
        with pytest.raises(ValueError):
            account.update_mark_to_market(values)
    assert account.get_account_summary() == before
    eq = account.update_mark_to_market({"2330.TW": 105, "2330": 105, "9999": None})
    assert eq == pytest.approx(before["total_equity_twd"] + 5000)
    assert account.high_water_mark == eq


@pytest.mark.parametrize("lots,should_close", [(3, False), (4, False), (5, True)])
def test_per_contract_threshold_uses_unrounded_equity_even_if_account_is_well_funded(lots, should_close):
    # Every entry and the final mark lie on the whole-point grid.
    account = PaperBrokerClient(initial_cash=100_000_000)
    for qty, price in ((lots - 1, 22000), (1, 21999)):
        result = account.submit_order(symbol="TXF", action="BUY", price=price, lots=qty)
        assert result["status"] == "FILLED"
    state = account.get_margin_status({"TXF": 20781})
    row, = state["positions"]
    assert state["maintenance_ratio_pct"] > 100
    assert row["below_liquidation_threshold"] is should_close
    assert (state["call_level"] == "FORCED_LIQUIDATION") is should_close
    if lots == 4:
        assert row["ratio_pct"] == pytest.approx(25)
    if lots == 5:
        assert row["equity_twd"] == 281_200 and row["maintenance_margin_twd"] == 1_125_000
        assert row["ratio_pct"] < 25 and round(row["ratio_pct"], 2) == 25
        assert account.submit_order(symbol="MTX", action="BUY", price=20781, lots=1)["status"] == "REJECTED"
    equity = account.get_account_summary()["total_equity_twd"]
    outcome = account.enforce_margin()
    assert outcome["liquidated_count"] == int(should_close)
    assert ("TXF" not in account.positions) is should_close
    if should_close:
        assert account.cash == pytest.approx(equity - 250 - 415.62, abs=.01)
    assert account.enforce_margin()["liquidated_count"] == 0


def test_unpriced_contract_blocks_new_exposure_and_automatic_liquidation():
    account = PaperBrokerClient(initial_cash=100_000_000)
    assert account.submit_order(symbol="TXF", price=22000, lots=1)["status"] == "FILLED"
    account.positions["TJF"] = deepcopy(account.positions["TXF"])
    state = account.get_margin_status()
    assert state["status"] == "DATA_UNAVAILABLE" and state["unpriced_margin_symbols"] == ["TJF"]
    assert state["maintenance_ratio_pct"] is None and state["maintenance_margin_required_twd"] is None
    assert account.submit_order(symbol="MTX", price=22000, lots=1)["status"] == "REJECTED"
    before = account.get_positions()
    with pytest.raises(ValueError, match="MARGIN_DATA_UNAVAILABLE"):
        account.enforce_margin()
    assert account.get_positions() == before
    account.positions["TJF"]["shares"] = 1500
    with pytest.raises(ValueError, match="INVALID_FUTURES_QUANTITY"):
        account.enforce_margin()

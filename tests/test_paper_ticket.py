"""A paper ticket must match the price source, broker costs and audit trail."""
import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.routers import terminal
from core.institutional_friction_engine import CommissionTier, TaiwanFrictionEngine
from core.oms.router import PaperBrokerClient
from core.tick_mesh import ordinary_equity_band


@pytest.mark.parametrize("ref,bounds", [(256.5, (231, 282)), (100.0, (90, 110)),
                                       (1000, (900, 1100)), (10, (9, 11))])
def test_inward_price_band(ref, bounds):
    assert ordinary_equity_band(ref) == bounds


@pytest.mark.parametrize("price,reference,reason", [
    (220, 256.5, "PRICE_BAND"), (300, 256.5, "PRICE_BAND"), (230.5, 256.5, "PRICE_BAND"),
    (282.5, 256.5, "PRICE_BAND"), (256, float("nan"), "INVALID_REFERENCE_PRICE"),
    (256, 0, "INVALID_REFERENCE_PRICE"), (256, -1, "INVALID_REFERENCE_PRICE"),
])
def test_band_refusal_preserves_cash_holdings_and_audit(price, reference, reason):
    broker = PaperBrokerClient()
    before = broker.cash
    result = broker.submit_order(code="2603", price=price, lots=1, prev_close=reference)
    assert result["status"] == "REJECTED" and reason in result["error_reason"]
    assert broker.cash == before and not broker.positions
    audit = broker.get_audit_journal()
    assert audit["chain_valid"] and audit["rejections"] == 1 and audit["fills"] == 0


@pytest.mark.parametrize("price,shares", [(256, 1000), (262, 1000), (256, 1), (231, 1000), (282, 1000)])
def test_default_fee_matches_actual_charge_and_minimum(price, shares):
    broker = PaperBrokerClient()
    before = broker.cash
    settings = broker.get_account_summary()
    assert settings["simulation"] is True
    quoted = TaiwanFrictionEngine().evaluate_market_order_cost(
        market="TWSE", price=price, shares=shares, is_sell=False)
    fee = max(settings["minimum_commission"], settings["commission_rate"] * price * shares)
    assert quoted["commission"] == pytest.approx(fee, abs=0.005)
    order = broker.submit_order(code="2603", price=price, shares=shares, prev_close=256.5)
    assert order["status"] == "FILLED"
    assert order["commission_twd"] == pytest.approx(fee, abs=0.005)
    assert before - broker.cash == pytest.approx(price * shares + fee, abs=0.005)
    assert TaiwanFrictionEngine(CommissionTier.DMA_VIP_15).commission_rate < settings["commission_rate"]


@pytest.mark.parametrize("tif", ["IOC", "FOK", "unknown"])
def test_unknown_or_unsupported_time_in_force_is_not_silently_dropped(tif):
    with pytest.raises(ValidationError):
        terminal.TerminalOrderRequest(code="2603", action="BUY", price=262, time_in_force=tif)


@pytest.fixture
def frozen(monkeypatch):
    from core.data_provider import DataProvider
    client = PaperBrokerClient()
    monkeypatch.setattr(terminal, "FROZEN_DEMO", True)
    monkeypatch.setattr(terminal, "get_terminal_broker", lambda: client)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda code, days: (
        (["2026-12-18", "2026-12-21"], [251.5, 262.0]) if code == "2603" else None
    ))
    return client


def _submit(price, **kw):
    req = terminal.TerminalOrderRequest(code="2603", action="BUY", price=price, **kw)
    return json.loads(terminal.terminal_order_route(req).body)


def test_demo_ignores_browser_reference_and_does_not_invent_liquidity(frozen):
    assert "PRICE_BAND" in _submit(300, prev_close=300)["error_reason"]
    assert "LIMIT_NOT_MARKETABLE" in _submit(260)["error_reason"]
    assert not frozen.positions
    fill = _submit(265)
    assert fill["reference_price"] == 251.5
    assert fill["time_in_force"] == "ROD" and fill["quote_date"] == "2026-12-21"
    assert fill["price"] == 262 and fill["filled_quantity"] == 1000
    assert fill["commission_twd"] == pytest.approx(224.01)
    assert frozen.get_account_summary()["cash_balance_twd"] == pytest.approx(9_737_775.99)


def test_missing_and_stale_ticket_data_do_not_execute(frozen):
    with pytest.raises(HTTPException, match="QUOTE_DATE_MISMATCH"):
        _submit(262, quote_date="2026-12-18")
    with pytest.raises(HTTPException, match="DATA_UNAVAILABLE"):
        terminal._historical_quote("2882")
    with pytest.raises(HTTPException, match="422"):
        _submit(262, algo_type="TWAP")
    assert frozen.get_orders() == []


def test_market_order_uses_server_close_and_round_trip_costs(frozen):
    before = frozen.cash
    buy = _submit(1, order_type="MKT")
    assert buy["price"] == 262
    req = terminal.TerminalOrderRequest(code="2603", action="SELL", price=260, lots=1)
    sale = json.loads(terminal.terminal_order_route(req).body)
    assert sale["price"] == 262 and sale["tax_twd"] == 786
    assert before - frozen.cash == pytest.approx(1234.02)
    assert frozen.get_audit_journal()["fills"] == 2

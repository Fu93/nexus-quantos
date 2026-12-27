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
        (["2026-12-18", "2026-12-21"], [251.5, 262.0]) if code == "2603.TW" else None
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


def test_paper_quote_reports_real_buy_limit_without_creating_orders(frozen):
    info = terminal.terminal_paper_quote("2603")
    assert info.headers["cache-control"] == "no-store"
    assert json.loads(info.body) == {
        "code": "2603", "date": "2026-12-21", "reference": 251.5, "close": 262,
        "band": [226.5, 276.5], "tick_size": 0.5, "sell_tax_rate": 0.003, "max_buy_lots": 7, "limiting_gate": "REJECT_POSITION_CAP",
    }
    assert not frozen.get_orders() and frozen.get_audit_journal()["total_events"] == 0
    assert "POSITION_LIMIT_EXCEEDED" in _submit(262, lots=8)["error_reason"]
    assert _submit(270, lots=7)["status"] == "FILLED"
    assert json.loads(terminal.terminal_paper_quote("2603").body)["max_buy_lots"] == 0
    assert frozen.get_audit_journal()["total_events"] == 2


def test_paper_quote_respects_fees_lot_locks_and_drawdown(frozen):
    frozen.risk_gate.max_single_lots = 3

    def quote():
        return json.loads(terminal.terminal_paper_quote("2603").body)

    assert quote()["max_buy_lots"] == 3
    frozen.risk_gate.max_single_position_pct = 1
    frozen.cash = frozen.high_water_mark = 262_000
    assert quote()["max_buy_lots"] == 0
    frozen.cash = 262_225
    assert quote()["max_buy_lots"] == 1
    frozen.high_water_mark = 400_000
    assert quote()["max_buy_lots"] == 0
    assert not frozen.get_orders()


def test_paper_quote_separates_archived_and_regular_sessions(frozen, monkeypatch):
    from datetime import date

    monkeypatch.setattr("core.forming_bar_fix.settled_session", lambda: date(2026, 12, 22))
    with pytest.raises(HTTPException, match="DATA_UNAVAILABLE"):
        terminal.terminal_paper_quote("2882")
    monkeypatch.setattr(terminal, "FROZEN_DEMO", False)
    with pytest.raises(HTTPException, match="STALE_PAPER_QUOTE"):
        terminal.terminal_paper_quote("2603")
    assert not frozen.get_orders()


def test_order_history_is_newest_first_even_for_equal_timestamps(monkeypatch):
    from types import SimpleNamespace

    from core.oms import router

    paper = PaperBrokerClient()
    ids = iter(("EEEEEEEE", "11111111", "A0000000"))
    monkeypatch.setattr(router.uuid, "uuid4", lambda: SimpleNamespace(hex=next(ids)))
    monkeypatch.setattr(router, "market_now_str", lambda fmt: "2026-01-12 09:01:23")
    receipts = [
        paper.submit_order(code="2603", action=side, price=262, prev_close=256.5, lots=1)
        for side in ("SELL", "BUY", "SELL")
    ]
    history = paper.get_orders()
    assert [item["order_id"] for item in history] == [r["order_id"] for r in reversed(receipts)]
    assert [item["status"] for item in history] == ["FILLED", "FILLED", "REJECTED"]
    assert all(item["time"] == "09:01:23" for item in history)
    assert history[0]["tax_twd"] == receipts[-1]["tax_twd"] == 786
    assert history[1]["tax_twd"] == history[2]["tax_twd"] == 0

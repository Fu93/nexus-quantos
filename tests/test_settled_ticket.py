"""The regular terminal must not accept a client-chosen close or trading day."""
from datetime import date
import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.routers import terminal
from core.data_provider import DataProvider
from core.oms.router import PaperBrokerClient


@pytest.fixture
def paper(observed_terminal_prices, monkeypatch):
    client = PaperBrokerClient()
    monkeypatch.setattr(terminal, "FROZEN_DEMO", False)
    monkeypatch.setattr(terminal, "get_terminal_broker", lambda: client)
    monkeypatch.setattr("core.forming_bar_fix.settled_session", lambda: date(2026, 12, 21))
    return client


def submit(**changes):
    request = terminal.TerminalOrderRequest(**{"code": "2603", "price": 262, "action": "BUY", **changes})
    response = terminal.terminal_order_route(request)
    assert response.headers["cache-control"] == "no-store"
    return json.loads(response.body)


def test_fabricated_round_trip_cannot_create_profit(paper):
    buy = submit(price=1, prev_close=1)
    sale = submit(price=288, prev_close=262, action="SELL", order_type="MKT")
    assert buy["status"] == sale["status"] == "REJECTED"
    assert buy["error_reason"].startswith("PRICE_BAND")
    assert sale["error_reason"].startswith("NAKED_SHORT")
    assert sale["price"] == 262
    assert not paper.positions and paper.cash == 10_000_000
    assert paper.get_audit_journal()["fills"] == 0


def test_server_sets_price_and_respects_the_same_capacity_as_the_ticket(paper):
    assert json.loads(terminal.terminal_account_route().body)["settled_date"] == "2026-12-21"
    quote = json.loads(terminal.terminal_paper_quote("2603").body)
    assert quote["max_buy_lots"] == 7 and quote["band"] == [226.5, 276.5]
    assert submit(price=260)["error_reason"].startswith("LIMIT_NOT_MARKETABLE")
    assert submit(price=275, lots=8)["error_reason"].startswith("POSITION_LIMIT_EXCEEDED")
    result = submit(price=275, quote_date=quote["date"], observed_close=quote["close"],
                    prev_close=quote["reference"], lots=7)
    assert result["price"] == 262 and result["reference_price"] == 251.5
    assert result["execution_basis"] == "settled_close"
    assert result["quote_date"] == "2026-12-21"
    assert json.loads(terminal.terminal_paper_quote("2603").body)["max_buy_lots"] == 0
    assert submit(action="SELL", price=263)["error_reason"].startswith("LIMIT_NOT_MARKETABLE")
    sale = submit(action="SELL", order_type="MKT", price=288, lots=7)
    assert sale["price"] == 262 and sale["tax_twd"] == 5502
    assert not paper.positions and paper.cash == pytest.approx(10_000_000 - 2 * 1568.07 - 5502)
    assert paper.get_audit_journal()["fills"] == 2


@pytest.mark.parametrize("changes,reason", [
    ({"code": "2603.TWO"}, "SYMBOL_BOARD_MISMATCH"),
    ({"code": "2882"}, "DATA_UNAVAILABLE"),
    ({"code": "0050"}, "STALE_PAPER_QUOTE"),
    ({"quote_date": "2026-12-18"}, "QUOTE_DATE_MISMATCH"),
    ({"quote_date": ""}, "QUOTE_DATE_MISMATCH"),
    ({"observed_close": 257}, "QUOTE_PRICE_MISMATCH"),
    ({"observed_close": 262, "prev_close": 250}, "QUOTE_PRICE_MISMATCH"),
])
def test_missing_changed_or_misidentified_price_cannot_open_an_order(paper, changes, reason):
    with pytest.raises(HTTPException, match=reason) as exc:
        submit(**changes)
    assert exc.value.status_code == 409
    assert not paper.get_orders() and paper.cash == 10_000_000


@pytest.mark.parametrize("dates,prices", [
    (["2026-12-17", "2026-12-21"], [251.5, 262]),
    (["2026-12-18", "2026-12-19"], [251.5, 262]),
    (["2026-12-18", "2026-12-22"], [251.5, 262]),
    (["2026-12-21", "2026-12-22"], [251.5, 262]),
    (["2026-12-18", "2026-12-21"], [251.5, 540]),
    (["2026-12-18", "2026-12-21"], [251.5, 262.1]),
    (["2026-12-18", "2026-12-21"], [251.5, True]),
    (["2026-12-18", "2026-12-21"], [251.5, None]),
    (["2026-12-21"], [262]),
])
def test_gapped_holiday_forming_or_invalid_history_is_not_an_executable_quote(paper, monkeypatch, dates, prices):
    seen = []

    def history(code, days):
        seen.append((code, days))
        return dates, prices

    monkeypatch.setattr(DataProvider, "get_cached_close_series", history)
    for call in (lambda: terminal.terminal_paper_quote("2603"), submit):
        with pytest.raises(HTTPException, match="DATA_UNAVAILABLE"):
            call()
    assert seen == [("2603.TW", 2)] * 2
    assert not paper.get_orders()


@pytest.mark.parametrize("changes", [
    {"price": True}, {"shares": True}, {"prev_close": True}, {"lots": True}, {"lots": 1.2}, {"lots": 0},
    {"price": "1.2"}, {"lots": 1, "shares": 1}, {"observed_close": float("inf")},
    {"algo_type": "TWAP", "order_type": "MKT"}, {"action": "CANCEL"},
])
def test_invalid_or_ambiguous_requests_are_rejected_before_routing(changes):
    with pytest.raises(ValidationError):
        submit(**changes)


def test_odd_lot_uses_verified_price_and_charges_minimum(paper):
    order = submit(lots=0, shares=5)
    assert order["filled_quantity"] == 5 and order["commission_twd"] == 20
    sale = submit(action="SELL", shares=5)
    assert sale["price"] == 262 and sale["commission_twd"] == 20
    assert not paper.positions
    assert paper.cash == pytest.approx(10_000_000 - 40 - sale["tax_twd"])


@pytest.mark.parametrize("kind", ["TWAP", "VWAP", "ICEBERG"])
def test_staging_an_algorithm_does_not_report_an_immediate_fill(paper, kind):
    staged = submit(price=261, algo_type=kind)
    assert staged["execution_basis"] == "staged_limit" and staged["reference_price"] == 251.5
    assert staged["status"] == "SUBMITTED" and staged["price"] == 261
    assert not paper.positions and paper.cash == 10_000_000
    assert paper.get_audit_journal()["fills"] == 0

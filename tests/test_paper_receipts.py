"""A confirmed paper receipt is immutable and settles only once within its account."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
import json
from threading import Barrier

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from api.routers import terminal
from core.oms.order import Order, OrderAction, OrderStatus
from core.oms.router import PaperBrokerClient


@pytest.fixture
def ledger(monkeypatch):
    paper = PaperBrokerClient()
    monkeypatch.setattr(terminal, "FROZEN_DEMO", False)
    monkeypatch.setattr(terminal, "get_terminal_broker", lambda: paper)
    monkeypatch.setattr("core.forming_bar_fix.settled_session", lambda: date(2026, 12, 21))
    monkeypatch.setattr("core.data_provider.DataProvider.get_cached_close_series",
                        lambda code, days: (["2026-12-18", "2026-12-21"], [251.5, 262.]))
    return paper


def enter(**kw):
    request = terminal.TerminalOrderRequest(**{
        "code": "2603", "price": 265, "lots": 1, "action": "BUY", "request_id": "paper-ticket-v1",
        "observed_close": 262, "prev_close": 251.5, "quote_date": "2026-12-21", **kw,
    })
    return json.loads(terminal.terminal_order_route(request).body)


def test_concurrent_duplicate_requests_have_only_one_fill_and_one_cash_effect(ledger):
    barrier = Barrier(16)

    def race(_):
        barrier.wait(timeout=15)
        return enter()

    with ThreadPoolExecutor(max_workers=16) as pool:
        responses = list(pool.map(race, range(16)))
    assert sum(bool(r.get("idempotent")) for r in responses) == 15
    assert len({r["order_id"] for r in responses}) == 1
    assert all(r["status"] == "FILLED" and r["price"] == 262 and r["limit_price"] == 265 for r in responses)
    assert ledger.cash == pytest.approx(9_737_775.99) and ledger.get_held_shares("2603") == 1000
    assert len(ledger.get_orders()) == ledger.get_audit_journal()["fills"] == 1
    with pytest.raises(HTTPException, match="PAPER_REQUEST_CONFLICT") as err:
        enter(lots=2)
    assert err.value.status_code == 409
    assert ledger.get_audit_journal()["fills"] == 1


def test_original_rejection_remains_a_rejection_after_inventory_changes(ledger):
    params = {"price": 262, "action": "SELL", "request_id": "attempt-to-sell"}
    denial = enter(**params)
    assert denial["status"] == "REJECTED" and denial["cash_change_twd"] == 0
    buy = enter()
    again = enter(**params)
    assert again == {**denial, "idempotent": True}
    sell = enter(price=288, action="SELL", order_type="MKT", request_id="second-sale")
    assert sell["price"] == 262 and sell["limit_price"] is None
    assert buy["cash_before_twd"] == 10_000_000
    assert sell["cash_before_twd"] == buy["cash_after_twd"] == 9_737_775.99
    assert sell["cash_after_twd"] == 9_998_765.98
    assert sell["cash_change_twd"] == 260_989.99 and buy["cash_change_twd"] == -262_224.01
    history = terminal.terminal_orders_route()
    assert history.headers["cache-control"] == "no-store"
    rows = json.loads(history.body)["orders"]
    assert [row["order_id"] for row in rows] == [sell["order_id"], buy["order_id"], denial["order_id"]]
    assert rows[2]["error_reason"].startswith("NAKED_SHORT")
    assert [row["filled_quantity"] for row in rows] == [1000, 1000, 0]
    for row, item in zip(rows, [sell, buy, denial], strict=True):
        for key in ("limit_price", "quote_date", "cash_change_twd", "cash_before_twd", "cash_after_twd",
                    "observed_close", "reference_price", "request_id", "execution_basis"):
            assert row[key] == item[key]
    assert ledger.get_audit_journal()["rejections"] == 1


def test_staged_order_retry_reserves_once_and_cancellation_remains_visible(ledger):
    staged = enter(algo_type="TWAP")
    assert enter(algo_type="TWAP")["order_id"] == staged["order_id"]
    assert ledger.cancel_order(staged["order_id"])["status"] == "SUCCESS"
    repeated = enter(algo_type="TWAP")
    assert repeated["idempotent"]
    row, = ledger.get_orders()
    assert row["status"] == "CANCELLED" and row["cash_change_twd"] == 0
    assert row["algo_type"] == "TWAP" and row["execution_basis"] == "staged_limit"
    assert ledger.get_audit_journal()["cancellations"] == 1


def test_ambiguous_response_cannot_repeat_cash_mutation(ledger, monkeypatch):
    submit = ledger._submit_order_unlocked

    def interrupt(**kwargs):
        submit(**kwargs)
        raise OSError("unavailable receipt")

    monkeypatch.setattr(ledger, "_submit_order_unlocked", interrupt)
    with pytest.raises(HTTPException) as exc:
        enter()
    assert exc.value.status_code == 500
    assert ledger.get_audit_journal()["fills"] == 1
    monkeypatch.setattr(ledger, "_submit_order_unlocked", submit)
    with pytest.raises(HTTPException, match="PAPER_RECEIPT_UNCONFIRMED") as exc:
        enter()
    assert exc.value.status_code == 409
    assert ledger.get_audit_journal()["fills"] == 1


@pytest.mark.parametrize("value", ["", "id", "same with spaces", "abc;something", "A"*97])
def test_request_id_requires_an_unambiguous_token(ledger, value):
    with pytest.raises(ValidationError):
        enter(request_id=value)
    assert not ledger.get_orders()


def test_order_identity_is_stronger_than_object_identity(ledger):
    order = Order(order_id="ticket", stock_id="2603", action=OrderAction.BUY, quantity=1000, price=262)
    copy = deepcopy(order)
    assert ledger.submit_order_object(order)["status"] == "FILLED"
    response = ledger.submit_order_object(copy)
    assert response["idempotent"] and response["filled_quantity"] == 1000
    copy.price = 263
    with pytest.raises(ValueError, match="DUPLICATE_ORDER_ID"):
        ledger.submit_order_object(copy)
    assert ledger.get_held_shares("2603") == 1000
    assert ledger.get_audit_journal()["fills"] == 1


@pytest.mark.parametrize("change", [{"shares": True}, {"lots": False}, {"shares": 1.5}, {"lots": .5},
                                    {"shares": 10**500}, {"shares": "2"}, {"lots": float("nan")},
                                    {"price": True}, {"price": None}, {"order_type": "OTHER"}, {"code": ""}])
def test_malformed_drafts_never_become_rounded_orders(ledger, change):
    result = ledger.submit_order(**{"code": "2603", "price": 262, **change})
    assert result["status"] == "REJECTED" and not ledger.positions
    assert ledger.cash == 10_000_000 and not ledger.get_orders()
    assert ledger.get_audit_journal()["rejections"] == 1


def test_no_default_price_or_unissued_receipts(ledger):
    result = ledger.submit_order(code="2603")
    assert result["error_reason"].startswith("INVALID_PRICE") and result["price"] is None
    order = Order(order_id="unissued", stock_id="2603", action=OrderAction.BUY, price=262,
                  quantity=1000, status=OrderStatus.FILLED)
    with pytest.raises(ValueError, match="INVALID_INITIAL_ORDER_STATE"):
        ledger.submit_order_object(order)
    assert ledger.cash == 10_000_000


def test_returned_holdings_and_confirmation_do_not_alias_the_ledger(ledger):
    kw = dict(code="2603", price=262, request_id="independent-copy")
    response = ledger.submit_order(**kw)
    response["details"]["is_day_trade"] = True
    ledger.get_account_summary()["positions"]["2603"]["shares"] = 1
    ledger.get_positions()["2603"]["shares"] = 1234
    assert not ledger.submit_order(**kw)["details"]["is_day_trade"]
    assert ledger.get_held_shares("2603") == 1000
    assert ledger.get_audit_journal()["fills"] == 1


def test_a_new_account_cannot_receive_a_ticket_from_the_last_session(ledger, monkeypatch):
    first = json.loads(terminal.terminal_account_route().body)["paper_session"]
    order = enter(paper_session=first)
    assert order["paper_session"] == first
    replacement = PaperBrokerClient()
    monkeypatch.setattr(terminal, "get_terminal_broker", lambda: replacement)
    with pytest.raises(HTTPException, match="PAPER_SESSION_CHANGED") as exc:
        enter(paper_session=first)
    assert exc.value.status_code == 409 and not replacement.get_orders()
    assert replacement.cash == 10_000_000


@pytest.mark.parametrize(("code", "close", "fee", "tax"), [
    ("2317", 245., 209.48, 735.),  # half-cent commission
    ("2382", 285.5, 244.10, 856.50),
    ("2412", 172.5, 147.49, 517.50),
    ("2881", 129.5, 110.72, 388.50),
    ("0051", 147.2, 125.86, 147.20),
    ("0052", 61.8, 52.84, 61.80),
    ("1104", 27., 23.09, 81.),
])
def test_every_cash_debit_and_credit_equals_the_receipt_to_the_cent(ledger, monkeypatch, code, close, fee, tax):
    monkeypatch.setattr("core.data_provider.DataProvider.get_cached_close_series",
                        lambda code, days: (["2026-12-18", "2026-12-21"], [close, close]))
    cash = 10_000_000
    for n, action in enumerate(["BUY", "SELL", "BUY", "SELL"]):
        result = enter(code=code, price=close, prev_close=close, observed_close=close,
                       action=action, request_id=f"cent-check-{n}")
        assert result["status"] == "FILLED"
        assert result["cash_before_twd"] == cash
        assert result["commission_twd"] == fee
        assert result["tax_twd"] == (tax if action == "SELL" else 0.)
        gross = close * (1000 if action == "SELL" else -1000)
        delta = round(gross - fee - result["tax_twd"], 2)
        cash = round(cash + delta, 2)
        assert result["cash_change_twd"] == delta
        assert result["cash_after_twd"] == ledger.get_account_summary()["cash_balance_twd"] == cash
    assert ledger.get_account_summary()["realized_pnl_twd"] == round(-4 * fee - 2 * tax, 2)


def test_cash_gate_and_reservation_use_the_same_half_cent_as_matching(ledger, monkeypatch):
    # Exactly one lot would fit with a truncated commission but not the actual fee.
    equity = (245_000 + 209.475) * 5
    limits = ledger.risk_gate.evaluate_order(
        symbol="2317", price=245., quantity=1000, action=OrderAction.BUY, cash_balance=equity,
        account_equity=equity, reference_price=245., snapshot_close=245.,
    )
    assert not limits.passed and limits.gate_code == "REJECT_POSITION_CAP"
    monkeypatch.setattr("core.data_provider.DataProvider.get_cached_close_series",
                        lambda code, days: (["2026-12-18", "2026-12-21"], [250., 245.]))
    order = enter(code="2317", price=245., prev_close=250., observed_close=245., algo_type="TWAP")
    assert order["status"] == "SUBMITTED"
    assert ledger._get_reserved_resources()["cash"] == 245_209.48


def test_restoring_cash_starts_an_empty_receipt_window(tmp_path, ledger):
    trade = enter()
    prior = json.loads(terminal.terminal_account_route().body)
    assert prior["session_opening_cash_twd"] == trade["cash_before_twd"]
    assert prior["session_order_count"] == 1
    ledger.save_state(tmp_path / "saved.json")
    assert ledger.load_state(tmp_path / "saved.json")
    after = json.loads(terminal.terminal_account_route().body)
    assert after["session_opening_cash_twd"] == after["cash_balance_twd"] == trade["cash_after_twd"]
    assert after["session_order_count"] == 0
    assert after["paper_session"] != prior["paper_session"]

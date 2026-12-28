# -*- coding: utf-8 -*-
"""
tests/test_terminal_execution_symbol_gate.py
================================================================================
P0 regression: body-carried symbols must be gated before any ledger write.

2026-10-21 審計實測:
  POST /api/terminal/order {"code":"9999"} -> 200 FILLED，paper account 多了
  一筆 9999 持倉並盯市。router 層閘門只看 path params，body 的代號逐條手工
  檢查又漏了 order / trailing_stop / optimize_portfolio / optimize_portfolio_alias
  / rebalance_plan。

本檔釘住:
1. 未知代號 (9999) 與指數別名 (TWII) 在下單前就被拒絕，broker 完全沒被呼叫。
2. 拒絕不會改動 paper account / order blotter (沒有先寫帳再檢查)。
3. trailing_stop 不再用 2330 代打；optimize/rebalance 不再有預設觀察清單。
4. 合法的 2330 下單仍能走到 broker (happy path 不得被閘門誤殺)。
5. 結構性: terminal router 上每一條路由都掛了 body 閘門；OpenAPI 若出現新的
   body 代號欄位 (ticker/stock_id …) 而沒加進 BODY_SYMBOL_FIELDS，測試會失敗。
"""
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import app as app_module
import api.routers.terminal as terminal
from api.services.terminal_portfolio_service import TerminalPortfolioService
from api.services.terminal_symbol_guard import (
    BODY_SYMBOL_EXEMPT_PREFIXES,
    BODY_SYMBOL_FIELDS,
    EXECUTION_PATH_MARKERS,
    SYMBOL_NOT_IDENTIFIED,
    SYMBOL_NOT_SUPPLIED,
    SYMBOL_NOT_TRADABLE,
    require_terminal_symbol_from_path,
    require_terminal_symbols_from_body,
)

RECORDED_FIELDS = (
    "order_id",
    "plan_id",
    "target_weights",
    "delta_shares",
    "pnl_pct",
    "score",
    "rating",
)


@pytest.fixture(scope="module")
def client():
    return TestClient(app_module.app)


@pytest.fixture()
def broker_spy(monkeypatch):
    """Replace the terminal broker; return the list of submit_order calls."""
    calls = []

    class SpyBroker:
        def submit_order(self, **kwargs):
            calls.append(kwargs)
            return {
                "order_id": "TEST-ORDER-1",
                "status": "FILLED",
                "symbol": kwargs.get("code"),
                "quantity": kwargs.get("shares") or int(kwargs.get("lots", 1)) * 1000,
                "simulated": True,
            }

    monkeypatch.setattr(terminal, "get_terminal_broker", lambda: SpyBroker())
    return calls


def assert_refusal(response, *, code: str, reason: str) -> None:
    """The documented refusal envelope — and none of the 'computed' fields."""
    assert response.status_code == 404, response.text
    body = response.json()
    assert body["status"] == "not_found"
    assert body["available"] is False
    assert body["reason"] == reason
    assert body["code"] == code
    assert body["context"]
    for forbidden in RECORDED_FIELDS:
        assert forbidden not in body, f"拒絕 payload 不應包含 {forbidden}"


# ─────────────────────────────────────────────
# P0: order
# ─────────────────────────────────────────────
def test_unknown_order_is_refused_before_broker(broker_spy, client):
    """The audit's exact repro must not reach the OMS."""
    r = client.post(
        "/api/terminal/order",
        json={"code": "9999", "action": "BUY", "price": 100.0, "lots": 1},
    )
    assert_refusal(r, code="9999", reason=SYMBOL_NOT_IDENTIFIED)
    assert broker_spy == [], "未知代號不得呼叫 broker.submit_order"


def test_index_alias_cannot_be_ordered(broker_spy, client):
    """TWII is identifiable (chart alias) but not a tradable security."""
    r = client.post(
        "/api/terminal/order",
        json={"code": "TWII", "action": "BUY", "price": 100.0, "lots": 1},
    )
    assert_refusal(r, code="TWII", reason=SYMBOL_NOT_TRADABLE)
    assert broker_spy == []


def test_unknown_order_does_not_touch_the_real_account(client):
    """Refusal must happen before any ledger write, not after a rolled-back fill."""
    broker = terminal.get_terminal_broker()
    before_positions = dict(broker.get_account_summary().get("positions") or {})
    before_orders = list(broker.get_orders())

    r = client.post(
        "/api/terminal/order",
        json={"code": "9999", "action": "BUY", "price": 100.0, "lots": 1},
    )
    assert_refusal(r, code="9999", reason=SYMBOL_NOT_IDENTIFIED)

    after_positions = dict(broker.get_account_summary().get("positions") or {})
    assert after_positions == before_positions, "拒絕的下單改變了 paper account 持倉"
    assert broker.get_orders() == before_orders, "拒絕的下單污染了 order blotter"


def test_order_without_code_is_refused_before_broker(broker_spy, client):
    """A missing code must not fall back to any ticker (422 from validation)."""
    r = client.post(
        "/api/terminal/order", json={"action": "BUY", "price": 100.0, "lots": 1}
    )
    assert r.status_code == 422, r.text
    assert "9999" not in r.text and "order_id" not in r.text
    assert broker_spy == [], "缺代號的委託不得呼叫 broker.submit_order"


def test_valid_order_still_reaches_the_broker(broker_spy, client, observed_terminal_prices, monkeypatch):
    """Forward the identified security once, with its observed close."""
    from datetime import date

    monkeypatch.setattr("core.forming_bar_fix.settled_session", lambda: date(2026, 12, 21))
    r = client.post(
        "/api/terminal/order",
        json={"code": "2330", "action": "BUY", "price": 2200.0, "lots": 1},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "FILLED"
    assert len(broker_spy) == 1
    assert broker_spy[0]["code"] == "2330"
    assert broker_spy[0]["action"] == "BUY"
    assert broker_spy[0]["snapshot_close"] == 2195.0
    assert r.json()["quote_date"] == "2026-12-21"


# ─────────────────────────────────────────────
# Position / optimization
# ─────────────────────────────────────────────
def test_trailing_stop_without_symbol_does_not_default_to_2330(client):
    r = client.post("/api/terminal/position/trailing_stop", json={})
    assert_refusal(r, code="", reason=SYMBOL_NOT_SUPPLIED)
    assert "2330" not in r.text


def test_trailing_stop_unknown_symbol_is_refused(client):
    r = client.post(
        "/api/terminal/position/trailing_stop", json={"symbol": "9999"}
    )
    assert_refusal(r, code="9999", reason=SYMBOL_NOT_IDENTIFIED)


def test_optimize_unknown_symbol_is_refused_before_service(monkeypatch, client):
    calls = []

    def fake_optimize(**kwargs):
        calls.append(kwargs)
        return {"status": "success"}

    monkeypatch.setattr(TerminalPortfolioService, "optimize_portfolio", staticmethod(fake_optimize))
    r = client.post(
        "/api/terminal/optimize_portfolio", json={"symbols": ["2330", "9999"]}
    )
    assert_refusal(r, code="9999", reason=SYMBOL_NOT_IDENTIFIED)
    assert calls == [], "未知代號不得進入 portfolio optimizer"


@pytest.mark.parametrize("payload", [{}, {"symbols": []}, {"symbols": [""]}])
def test_optimize_without_symbols_is_not_supplied(client, payload):
    r = client.post("/api/terminal/optimize_portfolio", json=payload)
    assert_refusal(r, code="", reason=SYMBOL_NOT_SUPPLIED)


def test_optimize_alias_route_is_gated_too(client):
    """The alias must not be a second, ungated door into the same optimizer."""
    r = client.post(
        "/api/terminal/optimize_portfolio_alias", json={"symbols": ["9999"]}
    )
    assert_refusal(r, code="9999", reason=SYMBOL_NOT_IDENTIFIED)


@pytest.mark.live_data
def test_optimize_valid_symbols_still_works(client):
    """Happy path: the gate did not break the optimizer for real securities."""
    r = client.post(
        "/api/terminal/optimize_portfolio", json={"symbols": ["2330", "2317"]}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "success"
    assert set(body["weights"]) == {"2330", "2317"}


# ─────────────────────────────────────────────
# Rebalance
# ─────────────────────────────────────────────
def test_rebalance_without_symbols_does_not_substitute_a_watchlist(client):
    r = client.post(
        "/api/terminal/oms/rebalance_plan",
        json={"total_capital": 10_000_000.0, "current_cash": 2_000_000.0},
    )
    assert_refusal(r, code="", reason=SYMBOL_NOT_SUPPLIED)
    assert "plan_id" not in r.text
    assert "2330" not in r.text


def test_rebalance_unknown_symbol_is_refused(client):
    r = client.post(
        "/api/terminal/oms/rebalance_plan",
        json={
            "symbols": ["9999"],
            "total_capital": 10_000_000.0,
            "current_cash": 2_000_000.0,
        },
    )
    assert_refusal(r, code="9999", reason=SYMBOL_NOT_IDENTIFIED)


def test_rebalance_unknown_current_position_is_refused(client):
    """Positions keyed by an unknown security are inputs too, not inert metadata."""
    r = client.post(
        "/api/terminal/oms/rebalance_plan",
        json={
            "symbols": ["2330", "2317"],
            "current_positions": {"9999": 1000},
            "total_capital": 10_000_000.0,
            "current_cash": 2_000_000.0,
        },
    )
    assert_refusal(r, code="9999", reason=SYMBOL_NOT_IDENTIFIED)


def test_rebalance_service_no_longer_has_a_default_universe():
    with pytest.raises(ValueError, match="MISSING_SYMBOLS"):
        TerminalPortfolioService.generate_rebalance_plan(
            total_capital=1_000_000.0, current_cash=1_000_000.0
        )


# ─────────────────────────────────────────────
# Structural guarantees
# ─────────────────────────────────────────────
def test_app_level_body_gate_covers_every_route():
    """App-level dependency, not a per-route checklist: any router's new route is covered."""
    dependency_calls = {
        getattr(dep, "dependency", None)
        for dep in app_module.app.router.dependencies
    }
    assert require_terminal_symbols_from_body in dependency_calls, (
        "body 身分閘門不在 app 層；新 router/新端點會再次繞過下單前檢查"
    )


def test_terminal_path_gate_is_still_router_level():
    """The original path gate must stay on the terminal router (33 GET routes)."""
    dependency_calls = {
        getattr(dep, "dependency", None) for dep in terminal.router.dependencies
    }
    assert require_terminal_symbol_from_path in dependency_calls


def test_execution_routes_live_on_the_terminal_router():
    """The four P0 routes must remain under the path gate as well as the app body gate."""
    terminal_paths = {
        route.path for route in terminal.router.routes if isinstance(route, APIRoute)
    }
    for path in (
        "/api/terminal/order",
        "/api/terminal/position/trailing_stop",
        "/api/terminal/oms/rebalance_plan",
        "/api/terminal/optimize_portfolio",
        "/api/terminal/optimize_portfolio_alias",
    ):
        assert path in terminal_paths, path


def test_execution_routes_are_in_the_tradability_classifier():
    """Order/position/rebalance/optimize paths must reject INDEX aliases too."""
    for path in (
        "/api/terminal/order",
        "/api/terminal/position/trailing_stop",
        "/api/terminal/oms/rebalance_plan",
        "/api/terminal/optimize_portfolio",
        "/api/terminal/optimize_portfolio_alias",
    ):
        assert any(marker in path for marker in EXECUTION_PATH_MARKERS), path


def test_every_body_symbol_field_in_the_app_is_gated_or_explicitly_exempt():
    """A new body field like ticker/stock_id must not silently escape the gate.

    The app-level dependency covers every router, so a new route is gated by
    default. What can still escape is a *renamed* field: the gate only inspects
    BODY_SYMBOL_FIELDS. This scan over the whole OpenAPI document forces every
    body field that looks like an identity field to be either registered (gated)
    or its path to be an explicit non-TW exemption.
    """
    spec = app_module.app.openapi()
    components = spec.get("components", {}).get("schemas", {})
    symbol_like = re.compile(r"(symbol|ticker|stock_id|etf_code|^code$|^codes$)", re.I)
    observed = set()
    unregistered = {}
    for path, operations in spec.get("paths", {}).items():
        for method, operation in operations.items():
            if method not in ("post", "put", "patch"):
                continue
            schema = (
                operation.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema")
            )
            if not schema:
                continue
            if "$ref" in schema:
                schema = components.get(schema["$ref"].split("/")[-1], {})
            for name in schema.get("properties", {}) or {}:
                if not symbol_like.search(name):
                    continue
                observed.add(name)
                if name in BODY_SYMBOL_FIELDS:
                    continue
                if any(path.startswith(prefix) for prefix in BODY_SYMBOL_EXEMPT_PREFIXES):
                    continue
                unregistered.setdefault(path, []).append(name)

    assert observed, "OpenAPI 盤點沒有找到任何代號欄位，測試已失去約束力"
    assert not unregistered, (
        f"這些路由的 body 代號欄位未納入閘門: {unregistered}。"
        "台股欄位請加進 BODY_SYMBOL_FIELDS；非台股路由請在 "
        "BODY_SYMBOL_EXEMPT_PREFIXES 明確豁免，不要移除 app 層依賴。"
    )

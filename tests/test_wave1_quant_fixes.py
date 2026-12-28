# -*- coding: utf-8 -*-
"""Regression tests for Wave 1 quantitative, OMS, factor, and API fixes."""

import asyncio
import pandas as pd
import pytest

from core.factor_orthogonalization import FactorOrthogonalizationEngine
from core.oms.order import OrderAction
from core.oms.risk_gate import PreTradeRiskGate
from core.trading_constants import commission_rate
from taiwan_strategy.backtest.engine import (
    BacktestConfig,
    Portfolio,
    Position,
    _check_exit,
)


def _pos(direction: int, entry: float = 100.0, stop: float = 95.0, atr: float = 2.0) -> Position:
    return Position(
        stock_id="2330",
        entry_date="2026-01-02",
        entry_price=entry,
        shares=1000,
        entry_value=entry * 1000,
        stop_price=stop,
        trailing_stop=0.0,
        position_sizing_mult=1.0,
        industry="semi",
        current_value=entry * 1000 if direction == 1 else -entry * 1000,
        direction=direction,
        max_hold_days=30,
        peak_close=entry,
        tp1_price=0.0,
        tp1_executed=False,
        tp2_price=0.0,
        tp2_executed=False,
        period="short",
        atr=atr,
        _orig_shares=1000,
    )


def test_long_trailing_stop_ratchets_up_and_never_loosens():
    cfg = BacktestConfig(start_date="2026-01-01", end_date="2026-02-01")
    pos = _pos(direction=1, entry=100.0, stop=92.0, atr=2.0)
    # Day 1: rallies to 112 -> activates trailing stop
    b1 = pd.DataFrame([{"date": "2026-01-05", "open": 108.0, "high": 113.0, "low": 107.0, "close": 112.0, "volume": 1e6}])
    _check_exit(pos, b1, cfg)
    ts1 = pos.trailing_stop
    assert ts1 > 100.0

    # Day 2: rallies further to 130 -> trailing stop MUST ratchet higher (previously frozen!)
    b2 = pd.DataFrame([{"date": "2026-01-06", "open": 118.0, "high": 131.0, "low": 117.0, "close": 130.0, "volume": 1e6}])
    _check_exit(pos, b2, cfg)
    ts2 = pos.trailing_stop
    assert ts2 > ts1

    # Day 3: pulls back to 122 without hitting stop -> trailing stop must NOT loosen downward
    b3 = pd.DataFrame([{"date": "2026-01-07", "open": 128.0, "high": 129.0, "low": ts2 + 1.0, "close": 122.0, "volume": 1e6}])
    _check_exit(pos, b3, cfg)
    assert pos.trailing_stop == ts2


def test_short_trailing_stop_ratchets_down_and_never_loosens():
    cfg = BacktestConfig(start_date="2026-01-01", end_date="2026-02-01")
    pos = _pos(direction=-1, entry=100.0, stop=108.0, atr=2.0)
    # Day 1: drops to 88 -> activates short trailing stop below entry
    b1 = pd.DataFrame([{"date": "2026-01-05", "open": 92.0, "high": 93.0, "low": 87.0, "close": 88.0, "volume": 1e6}])
    _check_exit(pos, b1, cfg)
    ts1 = pos.trailing_stop
    assert 0 < ts1 < 100.0

    # Day 2: drops further to 70 -> short trailing stop MUST tighten downward (previously inverted!)
    b2 = pd.DataFrame([{"date": "2026-01-06", "open": 82.0, "high": 83.0, "low": 69.0, "close": 70.0, "volume": 1e6}])
    _check_exit(pos, b2, cfg)
    ts2 = pos.trailing_stop
    assert 0 < ts2 < ts1


def test_portfolio_short_margin_lockup_and_exact_equity_conservation():
    cfg = BacktestConfig(start_date="2026-01-01", end_date="2026-02-01", initial_capital=1_000_000.0)
    pf = Portfolio(cfg)
    pos = _pos(direction=-1, entry=100.0, stop=108.0)
    pf.add_position(pos)
    # Cash must DECREASE by 90% margin + sell cost (never inflate above initial_capital!)
    assert pf.cash < 1_000_000.0
    assert pos.locked_margin == pytest.approx(90_000.0)
    # Equity at open == initial - sell_cost
    expected_open_fee = 100_000.0 * (cfg.sell_fee + cfg.sell_tax)
    assert pf.total_equity == pytest.approx(1_000_000.0 - expected_open_fee)

    # Close at 90 with slippage_applied=True (no double slippage!)
    pnl_net, _, _ = pf.remove_position(pos, exit_price=90.0, date="2026-01-10", reason="cover", slippage_applied=True)
    # Exact accounting identity: final_equity - initial_capital == pnl_net
    assert (pf.total_equity - 1_000_000.0) == pytest.approx(pnl_net, rel=1e-9, abs=1e-6)


def test_generate_signal_with_confidence_override_does_not_crash():
    from taiwan_strategy.scoring.signal import generate_signal

    dates = pd.date_range("2025-01-01", periods=80, freq="B")
    closes = [100.5 + i * 0.2 for i in range(80)]
    df = pd.DataFrame(
        {
            "date": dates.strftime("%Y-%m-%d"),
            "open": [100.0 + i * 0.2 for i in range(80)],
            "high": [101.0 + i * 0.2 for i in range(80)],
            "low": [99.0 + i * 0.2 for i in range(80)],
            "close": closes,
            "volume": [1_000_000] * 80,
            "ema20": closes,
            "ema50": [c - 2.0 for c in closes],
            "ema200": [c - 5.0 for c in closes],
            "atr": [2.0] * 80,
            "rsi": [55.0] * 80,
        }
    )
    res = generate_signal(
        stock_id="2330",
        df=df,
        score=72.0,
        reasons=["test"],
        regime="bull",
        confidence_override=80.0,
        pure_alpha_score=65.0,
    )
    assert res is not None


def test_factor_orthogonalization_fails_closed_on_insufficient_data():
    rep = FactorOrthogonalizationEngine.calculate_factor_half_life([1.0, 2.0])
    assert rep.regime == "DATA_UNAVAILABLE"
    assert rep.half_life_days == 0.0


def test_risk_gate_does_not_double_discount_default_commission():
    gate = PreTradeRiskGate()
    # 1000 shares @ 100 = 100,000 notional. Commission rate is 0.001425 * 0.60 = 0.000855 -> NT$85.5.
    # Supply cash = 100,060 (enough for double-discounted NT$51.3, NOT enough for true NT$85.5).
    res = gate.evaluate_order(
        symbol="2330",
        action=OrderAction.BUY,
        quantity=1000,
        price=100.0,
        cash_balance=100_060.0,
        account_equity=1_000_000.0,
    )
    assert res.passed is False
    assert res.gate_code == "REJECT_INSUFFICIENT_FUNDS"
    assert commission_rate() == pytest.approx(0.001425 * 0.60)


def test_auth_middleware_closes_non_loopback_websocket_cleanly(monkeypatch):
    from api.auth import ApiTokenMiddleware

    monkeypatch.delenv("QUANTOS_API_TOKEN", raising=False)
    sent = []

    async def dummy_app(scope, receive, send):
        pass

    async def fake_send(msg):
        sent.append(msg)

    mw = ApiTokenMiddleware(dummy_app)
    scope = {"type": "websocket", "path": "/api/terminal/stream/l2/2330", "client": ("8.8.8.8", 12345), "headers": []}
    asyncio.run(mw(scope, None, fake_send))
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_short_tp1_partial_exit_conserves_equity_and_margin():
    cfg = BacktestConfig(start_date="2026-01-01", end_date="2026-02-01", initial_capital=1_000_000.0, slippage=0.0)
    pf = Portfolio(cfg)
    pos = _pos(direction=-1, entry=100.0, stop=108.0)
    # A TW credit short needs two board lots to make a partial cover.
    pos.shares = pos._orig_shares = 2000
    pos.current_value = -200_000.
    pos.entry_value = 200_000.
    pos.tp1_price = 80.0
    pf.add_position(pos)
    trades = []
    # TP1 covers one lot at 80 and releases half the locked margin and opening fee.
    bar = pd.DataFrame([{"date": "2026-01-05", "open": 85.0, "high": 86.0, "low": 79.0, "close": 80.0, "volume": 1e6}])
    _check_exit(pos, bar, cfg, portfolio=pf, trades=trades)
    assert pos.tp1_executed is True
    assert pos.shares == 1000 and trades[0].shares == 1000
    assert pos.locked_margin == pytest.approx(90_000.0)
    # Close remaining 1000 shares at 80
    pnl2, _, _ = pf.remove_position(pos, exit_price=80.0, date="2026-01-06", reason="close", slippage_applied=True)
    total_pnl_net = trades[0].pnl_net + pnl2
    assert (pf.total_equity - 1_000_000.0) == pytest.approx(total_pnl_net, abs=0.05)
    assert pf.total_equity > 1_000_000.0  # Winning +20% short MUST increase equity!


def test_oms_spot_short_sell_reconciles_realized_pnl_with_equity():
    from core.oms.router import PaperBrokerClient

    broker = PaperBrokerClient(initial_cash=1_000_000.0)
    r1 = broker.submit_order(symbol="2330", action="SHORT_SELL", price=100.0, shares=1000, order_type="LMT")
    assert r1.get("status") == "FILLED"
    r2 = broker.submit_order(symbol="2330", action="BUY_TO_COVER", price=100.0, shares=1000, order_type="LMT")
    assert r2.get("status") == "FILLED"
    delta_equity = broker.cash - 1_000_000.0
    assert broker.realized_pnl_twd == pytest.approx(delta_equity, abs=0.05)


def test_websocket_mbo_stream_accepts_and_guards_subscribe_symbol():
    from fastapi.testclient import TestClient
    import app as app_mod

    client = TestClient(app_mod.app)
    with client.websocket_connect("/ws/terminal/stream/mbo/2330") as ws:
        init_msg = ws.receive_json()
        assert init_msg["type"] == "snapshot"
        assert init_msg["symbol"] == "2330"
        ws.send_json({"action": "subscribe", "symbol": "9999"})
        err_msg = ws.receive_json()
        assert err_msg["type"] == "error"
        assert err_msg["code"] == "SYMBOL_NOT_IDENTIFIED"

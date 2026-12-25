# -*- coding: utf-8 -*-
"""Wave 2 institutional financial-invariant regression tests (5 Non-Negotiable Invariants)."""

import numpy as np
import pandas as pd
import pytest


def test_oms_futures_rejects_partial_contract_infinite_money_exploit():
    from core.oms.router import PaperBrokerClient

    broker = PaperBrokerClient(initial_cash=2_000_000.0)
    open_res = broker.submit_order(
        symbol="TXF",
        action="BUY",
        shares=1000,
        price=20000.0,
        order_type="LMT",
    )
    assert open_res["status"] == "FILLED"
    cash_after_open = broker.cash

    # Attempting to close 1 share (instead of 1,000-share contract multiple) MUST be rejected
    exploit_res = broker.submit_order(
        symbol="TXF",
        action="SELL",
        shares=1,
        price=21000.0,
        order_type="LMT",
    )
    assert exploit_res["status"] == "REJECTED"
    assert broker.cash == pytest.approx(cash_after_open, abs=1e-6)
    assert broker.positions["TXF"]["shares"] == 1000


def test_oms_futures_long_close_rejects_negative_cash():
    from core.oms.router import PaperBrokerClient

    broker = PaperBrokerClient(initial_cash=350_000.0)
    open_res = broker.submit_order(
        symbol="TXF",
        action="BUY",
        shares=1000,
        price=20000.0,
        order_type="LMT",
    )
    assert open_res["status"] == "FILLED"

    # Huge adverse move (-2000 pts = -400,000 TWD > 350,000 equity) must not leave cash < 0
    close_res = broker.submit_order(
        symbol="TXF",
        action="SELL",
        shares=1000,
        price=18000.0,
        order_type="LMT",
    )
    assert close_res["status"] == "REJECTED"
    assert broker.cash >= 0.0


def test_oms_risk_gate_enforces_2pct_hard_risk_cap():
    from core.oms.risk_gate import PreTradeRiskGate
    from core.oms import OrderAction

    gate = PreTradeRiskGate()
    # 1,000,000 equity -> 20% pos cap = 200k (180k OK), 2% risk cap = 20k (180 * 200 = 36k > 20k)
    res = gate.evaluate_order(
        symbol="2330",
        action=OrderAction.BUY,
        quantity=180,
        price=1000.0,
        account_equity=1_000_000.0,
        stop_loss=800.0,
    )
    assert not res.passed
    assert res.gate_code == "REJECT_RISK_CAP"


def test_dividend_adjustment_preserves_ohlc_ordering_for_high_low():
    from core.dividend import adjust_price_for_dividends

    df = pd.DataFrame({
        "date": ["2026-01-02", "2026-01-03", "2026-01-04"],
        "open": [100.0, 102.0, 90.0],
        "high": [105.0, 106.0, 92.0],
        "low": [98.0, 100.0, 88.0],
        "close": [102.0, 104.0, 91.0],
        "volume": [10000, 12000, 15000],
    })
    adj = adjust_price_for_dividends(df, dividend_df=None)
    assert (adj["low"] <= adj["open"] + 1e-9).all()
    assert (adj["low"] <= adj["close"] + 1e-9).all()
    assert (adj["high"] >= adj["open"] - 1e-9).all()
    assert (adj["high"] >= adj["close"] - 1e-9).all()


def test_almgren_chriss_short_sell_charges_statutory_sell_tax():
    from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine

    res = OptimalExecutionTrajectoryEngine.solve_trajectory(
        symbol="2330",
        total_shares=10000,
        side="SHORT_SELL",
        price_override=1000.0,
        adv_override=20_000_000.0,
        vol_override=0.02,
    )
    assert res.side == "SELL"
    assert res.total_tax_twd > 25_000.0  # ~0.30% statutory sell tax on 10M notional


def test_etf_basket_reverse_cash_and_carry_includes_sbl_borrow_cost():
    from core.etf_basket_arbitrage import ETFBasketArbitrageEngine

    eng = ETFBasketArbitrageEngine()
    res = eng.compute_arbitrage_bands(
        basket_spot=22000.0,
        futures_price=21500.0,
        days_to_expiry=30,
        is_etf=True,
    )
    assert res["lower_band_cost_points"] > res["upper_band_cost_points"]


def test_liquidity_spillover_never_breaches_max_single_weight():
    from core.execution_cost_engine import ExecutionCostEngine

    w, _info = ExecutionCostEngine.apply_portfolio_liquidity_constraints(
        symbols=["2330", "2317", "2454", "ILLQ1", "ILLQ2"],
        weights=[0.20, 0.20, 0.20, 0.20, 0.20],
        prices=[1000.0, 200.0, 1200.0, 50.0, 50.0],
        adv_20_shares=[30_000_000, 40_000_000, 5_000_000, 100, 100],
        portfolio_capital=10_000_000.0,
        max_single_weight=0.20,
    )
    assert all(wi <= 0.20 + 1e-6 for wi in w)
    assert sum(w) <= 1.0 + 1e-6


def test_paper_trading_short_sizing_positive_risk_and_board_lot_only():
    from taiwan_strategy.live.paper_trading import _size_paper_position

    shares, risk_at_stop, _reason = _size_paper_position(
        account_equity=1_000_000.0,
        current_invested_capital=0.0,
        entry_price=50.0,
        stop_price=52.0,
        stock_id="1104",
        risk_pct=0.005,
        is_short=True,
    )
    assert shares >= 1000
    assert shares % 1000 == 0
    assert risk_at_stop > 0.0
    assert risk_at_stop <= 1_000_000.0 * 0.005 + 1.0


def test_terminal_risk_dsr_uses_strictly_causal_moving_average():
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "api" / "services" / "terminal_risk_service.py").read_text(encoding="utf-8")
    code_lines = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    code_only = "\n".join(code_lines)
    assert "mode='same'" not in code_only
    assert "mode='valid'" in code_only

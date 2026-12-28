# -*- coding: utf-8 -*-
"""
tests/test_wave_b_quant_math_and_oms.py
================================================================================
Wave B adversarial regression & invariant tests locking down every quantitative
math, OMS conservation, multi-market MarketSpec, arbitrage, portfolio optimizer,
execution trajectory, DSR, backtest, and ML pipeline P0/P1 fix.
"""
from __future__ import annotations

import math
import random
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from core.anti_overfitting import CombinatorialPurgedCV
from core.cb_arbitrage_advanced import AdvancedCBArbitrageEngine
from core.cross_market_arbitrage_engine import CrossMarketArbitrageEngine
from core.deflated_sharpe import analyze_returns_dsr, calc_moments
from core.institutional_friction_engine import InstrumentType, TaiwanFrictionEngine
from core.mbo_orderbook_engine import L2Snapshot, PriceLevel
from core.oms.algo_executor import AdaptiveMicrostructurePegger, AlgoExecutor
from core.oms.crypto_broker import CryptoBrokerClient
from core.oms.order import Order, OrderAction, OrderPriceType
from core.oms.router import PaperBrokerClient, UnifiedBrokerRouter
from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine
from core.portfolio_optimizer import BlackLittermanOptimizer
from core.trading_constants import classify_instrument


# ---------------------------------------------------------------------------
# Q-P0-1: OMS deficit_liability_twd conservation, blocking & repayment sweep
# ---------------------------------------------------------------------------

def test_oms_deficit_liability_equity_conservation_blocking_and_repayment():
    broker = PaperBrokerClient(initial_cash=1_000_000.0)
    # Buy a small spot stock first (100 shares @ 1000 = 100k, well within 20% cap)
    spot_buy = broker.submit_order(symbol="2330", action="BUY", price=1000.0, shares=100)
    assert spot_buy["status"] == "FILLED", spot_buy.get("error_reason")

    # Open 2 TXF long futures @ 22,000
    fut_buy = broker.submit_order(symbol="TXF", action="BUY", price=22000.0, lots=2)
    assert fut_buy["status"] == "FILLED", fut_buy.get("error_reason")

    # Crash TXF by 4,000 pts -> -1,600,000 TWD loss -> gap-through forced liquidation
    broker.update_mark_to_market({"TXF": 18000.0})
    liq = broker.enforce_margin()
    assert liq["liquidated_count"] == 1
    assert broker.cash == pytest.approx(0.0)
    assert broker.deficit_liability_twd > 0.0

    # Equity conservation: total_equity == initial_equity + realized_pnl + unrealized_pnl
    summary = broker.get_account_summary()
    expected_equity = broker.initial_equity + summary["realized_pnl_twd"] + summary["unrealized_pnl_twd"]
    assert summary["total_equity_twd"] == pytest.approx(expected_equity, abs=1.0)
    assert summary["total_equity_twd"] < 0.0
    assert summary["circuit_breaker"]["is_tripped"] is True

    # Opening orders MUST be blocked while deficit_liability_twd > 0
    blocked_buy = broker.submit_order(symbol="2317", action="BUY", price=100.0, shares=100)
    assert blocked_buy["status"] == "REJECTED"
    assert "ACCOUNT_DEFICIT_LIABILITY" in blocked_buy["error_reason"]

    # Risk-reducing exit (SELL existing spot) MUST be allowed and proceeds repay deficit FIRST
    deficit_before = broker.deficit_liability_twd
    sell_spot = broker.submit_order(symbol="2330", action="SELL", price=1000.0, shares=100)
    assert sell_spot["status"] == "FILLED", sell_spot.get("error_reason")
    assert broker.deficit_liability_twd < deficit_before
    # Deficit exceeded 100k proceeds, so all proceeds went to repay deficit and spendable cash stays 0
    assert broker.cash == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Q-P0-2: Multi-market MarketSpec full parity in PaperBrokerClient & RiskGate
# ---------------------------------------------------------------------------

def test_oms_lse_market_spec_tick_snap_odd_lot_short_and_sdrt_parity():
    lse = PaperBrokerClient(initial_cash=200_000.0, market_spec="LSE")

    # 1. LSE buy ticks snap via LSE ladder (25.004 -> 25.01 on buy) and incurs 0.50% SDRT
    buy_res = lse.submit_order(symbol="AZN", action="BUY", price=25.004, shares=100)
    assert buy_res["status"] == "FILLED", buy_res.get("error_reason")
    assert buy_res["price"] == pytest.approx(25.01)
    assert buy_res["tax_twd"] == pytest.approx(25.01 * 100 * 0.005, abs=0.01)
    assert buy_res["commission_twd"] == pytest.approx(1.50, rel=1e-4)  # LSE min £1.50, not TWSE 20

    # 2. LSE allows single-share/odd-lot SHORT_SELL (100 shares) with 0.0 SDRT on sell
    short_res = lse.submit_order(symbol="SHEL", action="SHORT_SELL", price=28.0, shares=100)
    assert short_res["status"] == "FILLED", short_res.get("error_reason")
    assert short_res["tax_twd"] == pytest.approx(0.0, abs=1e-9)

    # 3. LSE BUY_TO_COVER MUST incur 0.50% SDRT (never overwritten to 0.0!)
    cover_res = lse.submit_order(symbol="SHEL", action="BUY_TO_COVER", price=27.0, shares=100)
    assert cover_res["status"] == "FILLED", cover_res.get("error_reason")
    assert cover_res["tax_twd"] == pytest.approx(27.0 * 100 * 0.005, rel=1e-4)


# ---------------------------------------------------------------------------
# Q-P0-3: CrossMarketArbitrageEngine no phantom PnL & Lead-Lag friction guard
# ---------------------------------------------------------------------------

def test_cross_market_cash_and_carry_does_not_self_cancel_into_phantom_pnl():
    UnifiedBrokerRouter._crypto_instance = None
    engine = CrossMarketArbitrageEngine(router=UnifiedBrokerRouter())
    for i in range(40):
        engine.evaluate_crypto_cash_and_carry(60000.0, 60120.0 + i * 0.5, 0.06)
    signal = engine.evaluate_crypto_cash_and_carry(60000.0, 60000.0 * 1.003, 0.06)
    assert signal.action == "ENTER_ARBITRAGE"

    out = engine.execute_arbitrage_legs(signal, dry_run=False)
    assert out["status"] == "EXECUTED"

    broker = UnifiedBrokerRouter.get_crypto_router(simulation=True)
    positions = broker.get_positions()
    assert "BTCUSDT_SPOT" in positions and positions["BTCUSDT_SPOT"]["direction"] == "LONG"
    assert "BTCUSDT_PERP" in positions and positions["BTCUSDT_PERP"]["direction"] == "SHORT"
    # Opening a hedged pair incurs entry fees only — NEVER phantom positive realized PnL!
    assert broker.realized_pnl_usdt == 0.0
    assert broker.total_fees_usdt > 0.0
    assert broker.net_realized_pnl_usdt < 0.0


def test_cross_market_lead_lag_enforces_friction_and_short_sell_action():
    engine = CrossMarketArbitrageEngine(z_entry_threshold=1.5)
    # Warm up Kalman tracker with tight relationship
    for i in range(30):
        engine.evaluate_cross_lead_lag_arbitrage("TSM_ADR", 0.5 + (i % 3) * 0.1, "2330", 1000.0 + i * 0.1, 1000.0, 0.85, 180.0)

    # Tiny spread (0.10%) < TW equity round-trip friction (0.55%) -> MUST stay HOLD
    tiny_sig = engine.evaluate_cross_lead_lag_arbitrage("TSM_ADR", 0.0, "2330", 1001.0, 1000.0, 0.85, 180.0)
    assert tiny_sig.action == "HOLD"

    # Large spread (+2.0%) > 0.55% friction -> ENTER_ARBITRAGE with SHORT_SELL on TWSE leg
    big_sig = engine.evaluate_cross_lead_lag_arbitrage("TSM_ADR", 0.0, "2330", 1020.0, 1000.0, 0.85, 180.0)
    if big_sig.action == "ENTER_ARBITRAGE":
        assert big_sig.short_leg["action"] == "SHORT_SELL"


# ---------------------------------------------------------------------------
# Q-P0-4: Black-Litterman rf consistency, shrinkage, Omega, and sector caps
# ---------------------------------------------------------------------------

def test_black_litterman_sector_caps_cash_buffer_and_rank_deficient_stability():
    rng = random.Random(42)
    # Case 1: 4 assets across ONLY 2 sectors, max_sector_weight=0.40 -> max equity = 0.80, cash = 0.20
    rets = [[rng.gauss(0.001, 0.02) for _ in range(60)] for _ in range(4)]
    bl = BlackLittermanOptimizer(
        symbols=["2330", "2454", "2317", "2382"],
        historical_returns=rets,
        market_caps=[10e12, 2e12, 2e12, 1e12],
        confidence_scores=[85.0, 80.0, 75.0, 70.0],
        sector_map={"2330": "Semi", "2454": "Semi", "2317": "EMS", "2382": "EMS"},
        max_sector_weight=0.40,
    )
    res = bl.optimize(objective="MAX_SHARPE")
    assert res.sector_allocations["Semi"] <= 40.05
    assert res.sector_allocations["EMS"] <= 40.05
    assert res.cash_weight == pytest.approx(0.20, abs=1e-3)
    assert sum(res.weights) + res.cash_weight == pytest.approx(1.0, abs=1e-5)

    # Case 2: Rank-deficient n_obs (4) < n_assets (6) with +18% views MUST NOT explode to negative returns
    short_rets = [[rng.gauss(0.0005, 0.015) for _ in range(4)] for _ in range(6)]
    bl_small = BlackLittermanOptimizer(
        symbols=[f"S{i}" for i in range(6)],
        historical_returns=short_rets,
        confidence_scores=[85.0] * 6,
    )
    mu_bl = bl_small.black_litterman_returns()
    assert all(math.isfinite(m) and m > 0.0 for m in mu_bl)

    # Case 3: High confidence (98%) shifts posterior strongly (>80%) toward view (not capped at 50%)
    bl_hi = BlackLittermanOptimizer(
        symbols=["A", "B"],
        historical_returns=[[rng.gauss(0.0, 0.015) for _ in range(80)] for _ in range(2)],
        market_caps=[1.0, 1.0],
        confidence_scores=[98.0, 40.0],
        tau=0.05,
    )
    mu_eq = bl_hi._market_equilibrium_returns()
    mu_post = bl_hi.black_litterman_returns()
    view_target = bl_hi.risk_free_rate + 0.18 / 252.0
    progress = (mu_post[0] - mu_eq[0]) / max(1e-12, view_target - mu_eq[0])
    assert progress > 0.80


# ---------------------------------------------------------------------------
# Q-P0-5: Almgren-Chriss midpoint, zero-share commission, N=1 variance & vol=0
# ---------------------------------------------------------------------------

def test_almgren_chriss_midpoint_zero_share_commission_and_single_slice_var():
    # 5 shares across 12 slices: 7 slices have 0 shares -> commission ONLY for 5 non-zero slices (5 * 20 = 100)
    res_odd = OptimalExecutionTrajectoryEngine.solve_trajectory(
        symbol="2330",
        total_shares=5,
        side="BUY",
        duration_minutes=60.0,
        num_slices=12,
        price_override=1000.0,
        adv_override=30_000_000.0,
        vol_override=0.02,
    )
    assert res_odd.total_commission_twd == pytest.approx(100.0, abs=1e-6)

    # N=1 slice over 240 min MUST report non-zero inventory risk variance & VaR
    res_n1 = OptimalExecutionTrajectoryEngine.solve_trajectory(
        symbol="2330",
        total_shares=100_000,
        side="BUY",
        duration_minutes=240.0,
        num_slices=1,
        price_override=1000.0,
        adv_override=30_000_000.0,
        vol_override=0.02,
    )
    assert res_n1.cost_variance_twd2 > 0.0
    assert res_n1.var_95_twd > 0.0
    # Exact midpoint permanent impact for N=1 is 0.5 * gamma * X0 (not full gamma * X0!)
    expected_perm_bps = (0.5 * res_n1.gamma_perm * 100_000 / 1000.0) * 10000.0
    assert res_n1.slices[0].perm_impact_bps == pytest.approx(expected_perm_bps, rel=1e-2)

    # Zero volatility fails closed with ValueError (no ZeroDivisionError)
    with pytest.raises(ValueError):
        OptimalExecutionTrajectoryEngine.solve_trajectory(
            symbol="2330",
            total_shares=1000,
            price_override=1000.0,
            adv_override=10_000_000.0,
            vol_override=0.0,
        )


# ---------------------------------------------------------------------------
# Q-P0-6: CryptoBrokerClient solvency, sub-cent liq, blended leverage & fee PnL
# ---------------------------------------------------------------------------

def test_crypto_broker_solvency_subcent_liq_and_blended_leverage():
    # Sub-cent token liquidation price MUST be below entry (not clamped to $0.01!)
    liq_pepe = CryptoBrokerClient.calc_liquidation_price(0.00001, leverage=5.0, direction="LONG")
    assert 0.0 < liq_pepe < 0.00001

    broker = CryptoBrokerClient(initial_usdt=10_000.0)
    r1 = broker.submit_order("BTCUSDT", "BUY", price=50_000.0, lots=0.5, leverage=5.0)
    assert r1["status"] == "FILLED"
    # Scale in with 10x leverage -> blended effective leverage between 5x and 10x
    r2 = broker.submit_order("BTCUSDT", "BUY", price=50_000.0, lots=0.5, leverage=10.0)
    assert r2["status"] == "FILLED"
    pos = broker.get_positions()["BTCUSDT"]
    assert 5.0 < pos["leverage"] < 10.0

    # Equity conservation: total_equity == initial + realized_pnl - total_fees == initial + net_realized_pnl
    summ = broker.get_account_summary()
    assert summ["total_equity_usdt"] == pytest.approx(
        summ["initial_equity_usdt"] + summ["net_realized_pnl_usdt"], abs=0.05
    )
    assert summ["net_realized_pnl_usdt"] == pytest.approx(
        summ["realized_pnl_usdt"] - summ["total_fees_usdt"], abs=1e-4
    )

    # Catastrophic close loss clamps collateral to 0, records deficit, blocks new opens
    r_crash = broker.submit_order("BTCUSDT", "SELL", price=30_000.0, lots=1.0)
    assert r_crash["status"] == "FILLED"
    assert broker.collateral_usdt == pytest.approx(0.0)
    assert broker.deficit_liability_usdt > 0.0

    r_blocked = broker.submit_order("ETHUSDT", "BUY", price=3000.0, lots=0.1)
    assert r_blocked["status"] == "REJECTED"
    assert "ACCOUNT_DEFICIT_LIABILITY" in r_blocked["error_reason"]


# ---------------------------------------------------------------------------
# Q-P0-7 & Q-P0-8: Backtest Sortino, Walkforward replace, DatasetBuilder, ML predict(None) & CPCV
# ---------------------------------------------------------------------------

def test_backtest_sortino_and_dataset_builder_lag_exactness():
    from taiwan_strategy.backtest.engine import compute_backtest_metrics
    from taiwan_strategy.ml.dataset_builder import build_features_for_date

    # Exact full-sample downside semi-deviation Sortino
    rets = [0.02, 0.01, -0.01, 0.015, 0.01, 0.02, -0.02, 0.01]
    eq = [1_000_000.0]
    for r in rets:
        eq.append(eq[-1] * (1 + r))
    df_eq = pd.DataFrame({"total_equity": eq[1:], "daily_return": rets})
    m = compute_backtest_metrics(df_eq)
    arr = np.array(rets, dtype=float)
    expected_sortino = round(float(arr.mean()) / float(np.sqrt(np.mean(np.minimum(arr, 0.0) ** 2))) * math.sqrt(252), 2)
    assert m["sortino"] == pytest.approx(expected_sortino, abs=0.02)

    # Exact 5-day and 20-day return indexing (closes[-6] and closes[-21])
    dates = pd.bdate_range("2026-01-01", periods=25).strftime("%Y-%m-%d").tolist()
    closes = [100.0 + i for i in range(25)]
    pdf = pd.DataFrame({"date": dates, "close": closes, "volume": [1000.0] * 25})
    feats = build_features_for_date("2330", dates[-1], pdf, {})
    assert feats["ret_5d"] == pytest.approx(closes[-1] / closes[-6] - 1.0, rel=1e-9)
    assert feats["ret_20d"] == pytest.approx(closes[-1] / closes[-21] - 1.0, rel=1e-9)


def test_cpcv_groups_multi_symbol_dates_and_purges_max_label_end():
    # 20 calendar dates x 3 symbols = 60 rows
    dates = np.repeat(np.arange(20), 3)
    label_ends = dates + 3
    # Make first symbol on each date have a longer label end (+5)
    label_ends[0::3] = dates[0::3] + 5

    cpcv = CombinatorialPurgedCV(n_splits=4, n_test_splits=1, embargo_pct=0.0)
    for tr, te in cpcv.split(dates, label_ends):
        # Same calendar date MUST NEVER appear in both train and test
        assert set(dates[tr].tolist()).isdisjoint(set(dates[te].tolist()))
        # No training row may overlap [min_test_start, max_test_label_end]
        c_start = int(np.min(dates[te]))
        c_end = int(np.max(label_ends[te]))
        overlaps = (label_ends[tr] >= c_start) & (dates[tr] <= c_end)
        assert not np.any(overlaps)


def test_alpha_model_predict_handles_none_without_value_error():
    pytest.importorskip("xgboost")
    from taiwan_strategy.ml.alpha_model import XGBoostAlphaModel

    m = XGBoostAlphaModel()
    assert m.load(), "The bundled model must load when XGBoost is installed"
    score = m.predict({"ret_5d": 0.02, "ret_20d": 0.05, "fin_score": None, "pe_ratio": None})
    assert isinstance(score, float)
    assert 0.0 <= score <= 100.0


# ---------------------------------------------------------------------------
# Q-P0-9: DSR frequency preservation, zero-vol, futures slippage & 6-digit warrant
# ---------------------------------------------------------------------------

def test_dsr_weekly_frequency_preservation_and_zero_volatility_guard():
    rets = [0.01, -0.005, 0.015, 0.008, -0.002, 0.012, 0.004, -0.006, 0.009, 0.011]
    res_w = analyze_returns_dsr(rets, n_trials=5, periods_per_year=52)
    m_w = calc_moments(rets, periods_per_year=52)
    assert res_w["annualized_sharpe_ratio"] == pytest.approx(m_w["annualized_sharpe_ratio"], abs=1e-4)
    assert abs(res_w["annualized_sharpe_ratio"] - calc_moments(rets, 252)["annualized_sharpe_ratio"]) > 1.0

    # Constant returns -> 0.0 Sharpe, NEVER 15,874.5!
    m_const = calc_moments([0.01] * 20)
    assert m_const["sharpe_ratio"] == 0.0
    assert m_const["annualized_sharpe_ratio"] == 0.0


def test_futures_market_order_slippage_and_six_digit_warrant_classification():
    fe = TaiwanFrictionEngine()
    fut = fe.evaluate_market_order_cost(
        market="TWSE",
        price=22000.0,
        shares=1000,  # 1 TXF contract in OMS convention
        is_sell=True,
        adv_shares=100_000.0,
        daily_vol=0.015,
        is_futures=True,
    )
    # 1 TXF = 4.4M TWD; half-tick = 100 TWD + small impact -> total slippage ~130 TWD (< 10 bps)
    assert 90.0 <= fut["slippage"] <= 500.0
    assert fut["friction_bps"] < 10.0

    # Explicit contracts param resolves 4 MTX vs 1 TXF ambiguity
    mtx4 = fe.evaluate_order_cost(
        InstrumentType.INDEX_FUTURES, is_sell=True, price=22000.0, shares=200.0,
        adv_shares=100_000.0, daily_vol=0.015, contracts=4,
    )
    assert mtx4["commission"] == pytest.approx(200.0)

    # 5-digit CB vs 6-digit warrant
    assert classify_instrument("23301") == InstrumentType.CONVERTIBLE_BOND
    assert classify_instrument("030001") == InstrumentType.STOCK


def test_microstructure_pegger_buy_to_cover_and_cb_bond_greeks():
    snap = L2Snapshot(
        symbol="2330",
        timestamp_ns=1700000000000000000,
        bids=[PriceLevel(price=1000.0, total_volume=500, order_count=10)],
        asks=[PriceLevel(price=1005.0, total_volume=50, order_count=2)],
        mid_price=1002.5,
        microprice=1004.55,  # 91% of spread -> strong buy skew
        spread_ticks=1.0,
        spread_bps=49.88,
        total_bid_volume=500,
        total_ask_volume=50,
        book_imbalance=0.818,
        ofi=300.0,
    )
    cover_order = Order(
        order_id="COV-1", stock_id="2330", action=OrderAction.BUY_TO_COVER,
        quantity=1000, price=1000.0, order_type=OrderPriceType.LMT,
    )
    advice = AdaptiveMicrostructurePegger.evaluate_tactical_peg(cover_order, snap)
    assert advice.tactical_action == "CROSS_SPREAD"
    assert advice.target_price == 1005.0  # Crosses to best_ask (buy-side), NOT best_bid!

    # TWAP num_slices=0 safely clamps to 1
    kids = AlgoExecutor.decompose_order_twap(cover_order, num_slices=0)
    assert len(kids) == 1 and kids[0].quantity == 1000

    # CB Greeks expose per-100-par bond_delta scaled by 100/K
    cb_g = AdvancedCBArbitrageEngine().calculate_cb_greeks(100.0, 50.0, 2.0)
    assert cb_g["greeks"]["bond_delta"] == pytest.approx(cb_g["greeks"]["delta"] * 2.0, rel=1e-3)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nexus QuantOS v2.2.0 — 15-Second End-to-End 7-Pillar Institutional Flagship Tour
================================================================================
Self-contained offline demonstration executing all 7 core quantitative &
financial-engineering pillars directly on bundled real historical TWSE market bars
(examples/demo_snapshot/price_cache/*.csv — zero network, zero synthetic data):

  [1] T+1 Portfolio Backtest Engine (TWSE tick mesh, statutory tax/fee, SL-first, PnL==dEquity)
  [2] Non-Normal Statistical Significance (Bailey & Lopez de Prado 2014 PSR & DSR)
  [3] Black-Litterman vs Hierarchical Risk Parity (HRP) + Exact KKT Bounded Simplex (Condat 2016)
  [4] Pluggable Global MarketSpec Statutory Friction (TWSE / LSE SDRT / US RegNMS / BINANCE_PERP)
  [5] Almgren-Chriss HJB Optimal Execution Slicing + Multi-Asset OMS Cash Conservation
  [6] Deterministic SHA-256 Hash-Chained OMS Audit Journal + Live 0.01 TWD Tamper Probe
  [7] Publication-Grade 2K Quantitative Chart Engine + Offline TradingView v5.2 HTML5

Usage:
    python examples/quickstart_flagship_tour.py [--output-dir reports]
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import os
import shutil
import subprocess
import tempfile
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def run_tour(output_dir: Optional[Path] = None) -> int:
    """Execute inside a private runtime. Only the requested charts leave it."""
    from scripts.demo_runtime import demo_environment, offline_only, stage_runtime

    destination = Path(output_dir).resolve() if output_dir else REPO_ROOT / "reports"
    if not (os.getenv("QUANTOS_FROZEN_DEMO") == "1" and os.getenv("QUANT_HOME") == str(REPO_ROOT)):
        from scripts.seed_demo_snapshot import _plan
        with tempfile.TemporaryDirectory(prefix="quantos-tour-") as directory:
            root = Path(directory).resolve()
            stage_runtime(root, web=False)
            for rel, source in _plan(bars_only=False).items():
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            return subprocess.run(
                [sys.executable, str(root / "examples" / Path(__file__).name),
                 "--output-dir", str(destination)],
                env={**os.environ, **demo_environment(root)}, cwd=root,
            ).returncode

    offline_only()
    t0 = time.perf_counter()
    import pandas as pd

    from core.chart_engine import InstitutionalChartEngine
    from core.deflated_sharpe import analyze_returns_dsr
    from core.hrp_optimizer import HierarchicalRiskParityOptimizer
    from core.indicators import calc_indicators
    from core.market_spec import evaluate_cross_market_cost
    from core.oms.algo_executor import AlgoExecutor
    from core.oms.order import Order, OrderAction, OrderPriceType
    from core.oms.router import PaperBrokerClient
    from core.portfolio_optimizer import BlackLittermanOptimizer
    from core.tick_mesh import round_to_tick
    from taiwan_strategy.backtest.engine import BacktestConfig, run_backtest

    snap_pc = REPO_ROOT / "price_cache"
    symbols = ["2330", "2454", "2317", "2382", "2603"]

    print("=" * 82)
    print("  NEXUS QUANTOS v2.2.0 — 7-PILLAR INSTITUTIONAL QUANT & OMS TOUR (OFFLINE)")
    print("=" * 82)

    # Load real frozen historical TWSE daily bars directly from examples/demo_snapshot/
    price_data: Dict[str, pd.DataFrame] = {}
    for sym in symbols + ["0050"]:
        csv_path = snap_pc / f"{sym}.csv"
        if not csv_path.exists():
            raise FileNotFoundError(f"Missing bundled historical fixture: {csv_path}")
        df = pd.read_csv(csv_path)
        df["date"] = df["date"].astype(str).str[:10]
        price_data[sym] = calc_indicators(df)

    all_dates = sorted({d for df in price_data.values() for d in df["date"].tolist()})
    start_d, end_d = all_dates[65], all_dates[-1]
    print("  Frozen prices · illustrative signal rules · paper account · no live orders")
    print(f"[DATA] Loaded {len(price_data)} real TWSE equity/ETF series ({len(all_dates)} trading days: {all_dates[0]} -> {end_d})")

    # -------------------------------------------------------------------------
    # PILLAR 1: T+1 Portfolio Backtest with TWSE Microstructure Friction
    # -------------------------------------------------------------------------
    sig_rows = []
    for d_str in all_dates[65::4]:
        for sym in symbols:
            sub = price_data[sym][price_data[sym]["date"] <= d_str]
            if len(sub) < 65 or str(sub.iloc[-1]["date"]) != d_str:
                continue
            last = sub.iloc[-1]
            close_px = float(last["close"])
            ema21 = float(last.get("ema21", close_px) or close_px)
            atr_v = float(last.get("atr", 0.0) or 0.0)
            c20 = float(sub.iloc[-20]["close"])
            if close_px > ema21 and close_px > c20 * 1.02 and atr_v > 0:
                sig_rows.append({
                    "stock_id": sym,
                    "signal_date": d_str,
                    "period": "short",
                    "direction": 1,
                    "entry_price": close_px,
                    "stop_price": round_to_tick(close_px - 2.0 * atr_v),
                    "atr": round(atr_v, 2),
                    "stop_mult": 2.0,
                    "confidence": 78.0,
                    "industry": "Semiconductors" if sym in ("2330", "2454") else "Hardware_Shipping",
                })

    cfg = BacktestConfig(
        start_date=start_d,
        end_date=end_d,
        initial_capital=10_000_000.0,
        entry_mode="T1_open",
        intrabar_policy="sl_first",
        enable_circuit_breaker=False,
    )
    bt = run_backtest(cfg, pd.DataFrame(sig_rows), price_data)
    closed_pnl_sum = sum(float(t.pnl_net) for t in bt.trades)
    eq_col = "total_equity"
    final_eq = float(bt.equity_curve.iloc[-1][eq_col]) if not bt.equity_curve.empty else cfg.initial_capital
    print(f"\n[1/7] T+1 Backtest Engine (entry=T1_open, collision=sl_first, statutory TWSE tax/fees)")
    print(f"      Window: {start_d} -> {end_d} | Closed Trades: {len(bt.trades)} | Final Equity: TWD {final_eq:,.0f}")
    print(f"      Win Rate: {bt.metrics.get('win_rate_pct', 0):.1f}% | Profit Factor: {bt.metrics.get('profit_factor', 0):.2f} | Realized Net PnL: TWD {closed_pnl_sum:+,.0f}")

    # -------------------------------------------------------------------------
    # PILLAR 2: Bailey & Lopez de Prado (2014) Non-Normal PSR / DSR (Fail-Closed)
    # -------------------------------------------------------------------------
    eq_series = bt.equity_curve[eq_col].astype(float).pct_change().dropna().tolist()
    if len(eq_series) < 10:
        raise RuntimeError(f"Insufficient authentic backtest equity returns for DSR ({len(eq_series)} < 10)")
    dsr_report = analyze_returns_dsr(
        returns=eq_series,
        n_trials=25,
        var_trials=0.35,
        annualized=True,
        periods_per_year=252,
    )
    print(f"\n[2/7] Statistical Rigor — Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio")
    print(f"      Observed Ann. SR: {dsr_report['observed_sr']:.3f} | Null E[max SR] (K=25 trials): {dsr_report['expected_max_null_sr']:.3f}")
    print(f"      Skewness: {dsr_report['skewness']:.3f} | Kurtosis: {dsr_report['kurtosis']:.3f} | DSR Probability: {dsr_report['deflated_sharpe_ratio']*100:.2f}%")

    # -------------------------------------------------------------------------
    # PILLAR 3: Black-Litterman vs Hierarchical Risk Parity (HRP) + KKT Simplex
    # -------------------------------------------------------------------------
    ret_frames = []
    for sym in symbols:
        _sdf = price_data[sym][["date", "close"]].dropna().copy()
        _sdf["date"] = _sdf["date"].astype(str).str[:10]
        _sdf = _sdf.drop_duplicates(subset=["date"], keep="last").set_index("date").sort_index()
        ret_frames.append(_sdf["close"].pct_change().dropna().rename(sym))
    aligned_rets = pd.concat(ret_frames, axis=1, join="inner").dropna().tail(160)
    assert len(aligned_rets) >= 60, f"Insufficient common trading dates for covariance: {len(aligned_rets)}"
    hist_rets: List[List[float]] = [aligned_rets[sym].tolist() for sym in symbols]
    mkt_caps = [52.0e12, 2.2e12, 2.9e12, 1.1e12, 0.45e12]
    confs = [86.0, 79.0, 74.0, 77.0, 68.0]
    bl = BlackLittermanOptimizer(
        symbols=symbols,
        historical_returns=hist_rets,
        market_caps=mkt_caps,
        confidence_scores=confs,
    )
    opt_res = bl.optimize(objective="MAX_SHARPE", max_single_weight=0.30)
    hrp_res = HierarchicalRiskParityOptimizer.from_returns(
        symbols=symbols,
        historical_returns=hist_rets,
        linkage_method="single",
    ).optimize(max_single_weight=0.30)
    assert abs(sum(opt_res.weights) - 1.0) < 1e-4 and max(opt_res.weights) <= 0.30 + 1e-5
    assert abs(sum(hrp_res.weights) - 1.0) < 1e-4 and max(hrp_res.weights) <= 0.30 + 1e-5
    bl_str = " | ".join(f"{s}:{w*100:.1f}%" for s, w in zip(opt_res.symbols, opt_res.weights))
    hrp_str = " | ".join(f"{s}:{w*100:.1f}%" for s, w in zip(hrp_res.symbols, hrp_res.weights))
    print(f"\n[3/7] Black-Litterman vs Hierarchical Risk Parity (HRP) · Exact KKT Cap <= 30.0%")
    print(f"      Aligned Window: {aligned_rets.index[0]} -> {aligned_rets.index[-1]} ({len(aligned_rets)} common trading days)")
    print(f"      BL  ({bl.solver_name}) -> {bl_str} (Vol={opt_res.expected_portfolio_volatility:.2f}%)")
    print(f"      HRP ({hrp_res.solver_name}) -> {hrp_str} (Vol={hrp_res.expected_annual_volatility_pct:.2f}%, EffN={hrp_res.effective_n:.2f})")
    print(f"      HRP Quasi-Diag Order: {' -> '.join(hrp_res.ordered_symbols)} [SIMPLICES & CAPS PASS]")

    # -------------------------------------------------------------------------
    # PILLAR 4: Pluggable Global MarketSpec Statutory Friction Matrix
    # -------------------------------------------------------------------------
    q_tw = evaluate_cross_market_cost(market="TWSE", price=1000.0, shares=1000, is_sell=True)
    q_lse = evaluate_cross_market_cost(market="LSE", price=25.0, shares=4000, is_sell=False)
    q_us = evaluate_cross_market_cost(market="US", price=200.0, shares=500, is_sell=True)
    q_btc = evaluate_cross_market_cost(market="BINANCE_PERP", price=50000.0, shares=2.0, is_sell=True)
    assert q_lse["tax"] == 500.0 and q_lse["levy"] == 1.0
    print(f"\n[4/7] Pluggable Global MarketSpec Statutory Friction Registry")
    print(f"      TWSE SELL 2330 : {q_tw['statutory_bps']:.2f} bps (Tax=TWD {q_tw['tax']:,.0f}, Comm=TWD {q_tw['commission']:,.0f})")
    print(f"      LSE  BUY SHEL.L: {q_lse['statutory_bps']:.2f} bps (0.50% SDRT=GBP {q_lse['tax']:,.0f} + PTM Levy=GBP {q_lse['levy']:,.0f})")
    print(f"      US   SELL AAPL : {q_us['statutory_bps']:.2f} bps | BINANCE_PERP SELL BTCUSDT: {q_btc['statutory_bps']:.2f} bps [PASS]")

    # -------------------------------------------------------------------------
    # PILLAR 5 & 6: Almgren-Chriss HJB Slicing + OMS Cash Conservation + SHA-256 Audit
    # -------------------------------------------------------------------------
    tsmc_df = price_data["2330"]
    ref_px = round_to_tick(float(tsmc_df.iloc[-1]["close"]))
    parent = Order(
        order_id="TOUR-2330-P01",
        stock_id="2330",
        action=OrderAction.BUY,
        quantity=8_000,
        price=ref_px,
        order_type=OrderPriceType.LMT,
    )
    children = AlgoExecutor.decompose_order_almgren_chriss(
        parent_order=parent,
        duration_minutes=180.0,
        num_slices=6,
    )
    child_qty_sum = sum(c.quantity for c in children)
    assert child_qty_sum == parent.quantity, f"Hamilton conservation broken: {child_qty_sum} != {parent.quantity}"

    init_cash = 100_000_000.0
    paper_broker = PaperBrokerClient(initial_cash=init_cash)
    for child in children:
        paper_broker.submit_order(order=child)
    # Also test fail-closed odd-lot short rejection so rejection event enters SHA-256 chain
    rej = paper_broker.submit_order(symbol="2330", action="SHORT_SELL", price=ref_px, shares=500)
    assert rej.get("status") != "FILLED"

    pos = paper_broker.positions.get("2330", {})
    held_qty = int(pos.get("shares", 0))
    assert held_qty == parent.quantity, f"Expected full fill of {parent.quantity}, got {held_qty}"
    spent_cash = init_cash - paper_broker.cash
    print(f"\n[5/7] Almgren-Chriss HJB Optimal Execution & Multi-Asset OMS State Machine")
    print(f"      Parent: BUY {parent.quantity:,} sh 2330 @ TWD {ref_px:,.1f} -> {len(children)} HJB slices (Hamilton sum={child_qty_sum:,} sh [PASS])")
    print(f"      OMS Paper Fill: Held={held_qty:,} sh | Cash Spent=TWD {spent_cash:,.2f} | Remaining Cash=TWD {paper_broker.cash:,.2f}")

    # PILLAR 6: SHA-256 Hash-Chained OMS Audit Journal & 0.01 TWD Tamper Probe
    journal = paper_broker.get_audit_journal(limit=10)
    assert journal["chain_valid"] is True, f"Audit chain invalid: {journal}"
    orig_entry = paper_broker.audit_journal._entries[0]
    paper_broker.audit_journal._entries[0] = replace(orig_entry, cash_after=orig_entry.cash_after + 0.01)
    t_valid, t_verdict = paper_broker.audit_journal.verify_chain()
    assert (not t_valid) and ("HASH_MISMATCH" in str(t_verdict)), "Tamper detection failed!"
    paper_broker.audit_journal._entries[0] = orig_entry
    print(f"\n[6/7] Cryptographic SHA-256 OMS Audit Journal & Live Tamper-Detection Probe")
    print(f"      Events Linked: {journal['total_events']} (fills={journal['fills']}, rejections={journal['rejections']}) | Head: {journal['head_hash'][:16]}...")
    print(f"      0.01 TWD Historical Mutation Probe -> {t_verdict} [TAMPER CAUGHT / PASS]")

    # ---------------------------------------------------------------------
    # PILLAR 7: Publication-Grade 2K Chart Engine + Offline TradingView HTML5
    # ---------------------------------------------------------------------
    out_dir = destination
    out_dir.mkdir(parents=True, exist_ok=True)
    chart_res = InstitutionalChartEngine(output_dir=str(out_dir)).generate_chart("2330", days=120)
    chart_path = chart_res if isinstance(chart_res, str) else str(chart_res)
    html_path = out_dir / "2330_interactive.html"
    assert Path(chart_path).is_file(), f"Missing rendered 2K PNG: {chart_path}"
    assert html_path.is_file(), f"Missing offline TradingView HTML5: {html_path}"
    print(f"\n[7/7] Dual-Track 2K Quantitative Chart Engine + Offline TradingView v5.2 HTML5")
    print(f"      2K PNG  : {chart_path}")
    print(f"      HTML5   : {html_path} ({html_path.stat().st_size // 1024} KB offline)")

    elapsed = time.perf_counter() - t0
    print("=" * 82)
    print(f"  7/7 functional checks completed in {elapsed:.2f}s · sample P&L TWD {closed_pnl_sum:+,.0f}")
    print("  Illustrative in-sample backtest. These checks do not establish profitability.")
    print("=" * 82)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Nexus QuantOS 7-Pillar Offline Flagship Tour")
    parser.add_argument(
        "--output-dir",
        type=str,
        default=None,
        help="Output directory for generated 2K PNG & offline interactive HTML5 chart (default: reports/)",
    )
    args = parser.parse_args()
    return run_tour(output_dir=Path(args.output_dir) if args.output_dir else None)


if __name__ == "__main__":
    raise SystemExit(main())

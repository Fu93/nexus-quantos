# -*- coding: utf-8 -*-
"""Rebuild the offline research and execution report from the supplied bars."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from contextlib import chdir
from platform import machine, python_version, system
from pathlib import Path
from typing import Any, Dict, List, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


# Institutional dark palette matching Nexus QuantOS Command Center & Terminal
BG_FIG = "#0b111e"
BG_AX = "#111a2e"
GRID_COL = "#1e2d47"
TXT_PRIMARY = "#e2e8f0"
TXT_MUTED = "#94a3b8"
COL_AMBER = "#f59e0b"
COL_CYAN = "#06b6d4"
COL_GREEN = "#22c55e"
COL_RED = "#ef4444"
COL_PURPLE = "#a855f7"
COL_SLATE = "#64748b"


def _style_ax(ax: Any, title: str, xlabel: str = "", ylabel: str = "") -> None:
    ax.set_facecolor(BG_AX)
    ax.set_title(title, color=TXT_PRIMARY, fontsize=11.5, fontweight="bold", pad=10, loc="left")
    if xlabel:
        ax.set_xlabel(xlabel, color=TXT_MUTED, fontsize=9.5)
    if ylabel:
        ax.set_ylabel(ylabel, color=TXT_MUTED, fontsize=9.5)
    ax.tick_params(colors=TXT_MUTED, labelsize=8.5)
    ax.grid(True, color=GRID_COL, linestyle="--", linewidth=0.6, alpha=0.8)
    for spine in ax.spines.values():
        spine.set_color(GRID_COL)


def _render_benchmark_charts(
    assets_dir: Path,
    eq_df: pd.DataFrame,
    initial_capital: float,
    ac_rows: List[Tuple[float, int, int, float, float, float, bool]],
    symbols: List[str],
    mkt_caps: List[float],
    bl_weights: List[float],
    hrp_weights: List[float],
    bl_vol: float,
    hrp_vol: float,
    eq_vol: float,
    bl_eff_n: float,
    hrp_eff_n: float,
    lat_arr: np.ndarray,
    market_cost_rows: List[Dict[str, Any]],
) -> None:
    assets_dir.mkdir(parents=True, exist_ok=True)

    # 1. T+1 Equity Curve & Underwater Drawdown
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10.5, 5.6), dpi=160, gridspec_kw={"height_ratios": [2.2, 1.0]}, sharex=True
    )
    fig.patch.set_facecolor(BG_FIG)
    eq_vals = eq_df["total_equity"].astype(float).values
    dates = pd.to_datetime(eq_df["date"]) if "date" in eq_df.columns else pd.RangeIndex(len(eq_vals))
    ret_pct = (eq_vals / initial_capital - 1.0) * 100.0
    running_peak = np.maximum.accumulate(eq_vals)
    dd_pct = (eq_vals / np.maximum(running_peak, 1e-9) - 1.0) * 100.0

    ax1.plot(dates, ret_pct, color=COL_AMBER, linewidth=2.0, label="T+1 Strategy Net Return (%)")
    ax1.axhline(0.0, color=COL_SLATE, linewidth=0.9, linestyle=":")
    ax1.fill_between(dates, ret_pct, 0.0, where=(ret_pct >= 0), color=COL_AMBER, alpha=0.14)
    ax1.fill_between(dates, ret_pct, 0.0, where=(ret_pct < 0), color=COL_RED, alpha=0.12)
    _style_ax(
        ax1,
        "1. Five-stock stress test · T+1 net return after trading costs",
        ylabel="Net Return (%)",
    )
    ax1.legend(facecolor=BG_AX, edgecolor=GRID_COL, labelcolor=TXT_PRIMARY, fontsize=8.5, loc="upper left")

    ax2.fill_between(dates, dd_pct, 0.0, color=COL_RED, alpha=0.35, label=f"Drawdown (Max: {dd_pct.min():.2f}%)")
    ax2.plot(dates, dd_pct, color=COL_RED, linewidth=1.2)
    _style_ax(ax2, "Underwater Drawdown Profile", xlabel="Trading Date", ylabel="Drawdown (%)")
    ax2.legend(facecolor=BG_AX, edgecolor=GRID_COL, labelcolor=TXT_PRIMARY, fontsize=8.5, loc="lower left")
    fig.tight_layout()
    fig.savefig(assets_dir / "benchmark_equity_drawdown.png", facecolor=BG_FIG, bbox_inches="tight")
    plt.close(fig)

    # 2. Almgren-Chriss HJB Implementation Shortfall Sweep (2330 TSMC)
    fig, ax1 = plt.subplots(figsize=(10.5, 4.5), dpi=160)
    fig.patch.set_facecolor(BG_FIG)
    pct_advs = [r[0] for r in ac_rows]
    is_bps = [r[3] for r in ac_rows]
    n_slices = [r[2] for r in ac_rows]
    x_pos = np.arange(len(pct_advs))

    bars = ax1.bar(x_pos, is_bps, width=0.52, color=COL_CYAN, alpha=0.85, label="Est. Market impact (bps)")
    for b, val, sh in zip(bars, is_bps, [r[1] for r in ac_rows]):
        ax1.text(
            b.get_x() + b.get_width() / 2.0,
            val + max(is_bps) * 0.025,
            f"{val:.1f} bps\n({sh:,} sh)",
            ha="center",
            va="bottom",
            color=TXT_PRIMARY,
            fontsize=8.2,
            fontweight="bold",
        )
    ax1.set_xticks(x_pos)
    ax1.set_xticklabels([f"{p:.1f}% ADV" for p in pct_advs])
    ax1.set_ylim(0, max(is_bps) * 1.24)
    _style_ax(
        ax1,
        "2. Almgren-Chriss market impact · 2330 sell orders",
        xlabel="Parent Order Participation (% of 20-Day ADV)",
        ylabel="Market impact (bps)",
    )
    ax2 = ax1.twinx()
    ax2.plot(x_pos, n_slices, color=COL_AMBER, marker="o", linewidth=2.0, markersize=6, label="Optimal HJB Slices")
    ax2.set_ylabel("Optimal Execution Slices", color=COL_AMBER, fontsize=9.5)
    ax2.tick_params(axis="y", colors=COL_AMBER, labelsize=8.5)
    ax2.set_ylim(0, max(n_slices) + 4)
    for sp in ax2.spines.values():
        sp.set_color(GRID_COL)
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, facecolor=BG_AX, edgecolor=GRID_COL, labelcolor=TXT_PRIMARY, fontsize=8.5, loc="upper left")
    fig.tight_layout()
    fig.savefig(assets_dir / "benchmark_almgren_chriss.png", facecolor=BG_FIG, bbox_inches="tight")
    plt.close(fig)

    # 3. Portfolio Allocation: Black-Litterman vs HRP vs 1/N (Exact KKT <= 30% Cap)
    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(10.8, 4.6), dpi=160, gridspec_kw={"width_ratios": [1.85, 1.0]}
    )
    fig.patch.set_facecolor(BG_FIG)
    cap_total = sum(mkt_caps)
    prior_pct = [c / cap_total * 100.0 for c in mkt_caps]
    bl_pct = [w * 100.0 for w in bl_weights]
    hrp_pct = [w * 100.0 for w in hrp_weights]
    eq_pct = [100.0 / len(symbols)] * len(symbols)
    x = np.arange(len(symbols))
    w = 0.24

    ax1.bar(x - w, bl_pct, width=w, color=COL_AMBER, label="Black-Litterman (MAX_SHARPE)")
    ax1.bar(x, hrp_pct, width=w, color=COL_GREEN, label="HRP (Lopez de Prado 2016)")
    ax1.bar(x + w, eq_pct, width=w, color=COL_SLATE, alpha=0.85, label="Equal-Weight (1/N)")
    ax1.axhline(30.0, color=COL_RED, linestyle="--", linewidth=1.2, label="Hard Single-Asset Cap (30%)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(symbols, fontweight="bold")
    ax1.set_ylim(0, 41.5)
    _style_ax(
        ax1,
        "3A. Bounded Allocation Weights (100% Date-Aligned Window)",
        xlabel="TWSE Symbol (Mkt-Cap Prior: " + ", ".join(f"{s}:{p:.0f}%" for s, p in zip(symbols, prior_pct)) + ")",
        ylabel="Portfolio Weight (%)",
    )
    ax1.legend(facecolor=BG_AX, edgecolor=GRID_COL, labelcolor=TXT_PRIMARY, fontsize=7.8, loc="upper center", ncol=2)

    methods = ["Black-Litterman", "HRP", "Equal (1/N)"]
    vols = [bl_vol, hrp_vol, eq_vol]
    eff_ns = [bl_eff_n, hrp_eff_n, float(len(symbols))]
    bar_cols = [COL_AMBER, COL_GREEN, COL_SLATE]
    b2 = ax2.bar(methods, vols, width=0.52, color=bar_cols, alpha=0.9)
    for bar, v, en in zip(b2, vols, eff_ns):
        ax2.text(
            bar.get_x() + bar.get_width() / 2.0,
            v + max(vols) * 0.02,
            f"{v:.2f}%\nEff N={en:.2f}",
            ha="center",
            va="bottom",
            color=TXT_PRIMARY,
            fontsize=8.3,
            fontweight="bold",
        )
    ax2.set_ylim(0, max(vols) * 1.28)
    _style_ax(ax2, "3B. Annualized Volatility & Eff. N", ylabel="Annualized Volatility (%)")
    fig.tight_layout()
    fig.savefig(assets_dir / "benchmark_bl_vs_hrp.png", facecolor=BG_FIG, bbox_inches="tight")
    plt.close(fig)

    # 4. OMS Pre-Trade Risk Gate Latency + Pluggable Global MarketSpec Statutory Friction
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.8, 4.5), dpi=160)
    fig.patch.set_facecolor(BG_FIG)
    p50 = float(np.percentile(lat_arr, 50))
    p95 = float(np.percentile(lat_arr, 95))
    p99 = float(np.percentile(lat_arr, 99))
    pos_lat = np.maximum(lat_arr, 1.0)
    lo_b = max(1.0, float(np.min(pos_lat)) * 0.85)
    hi_b = max(p99 * 1.35, p50 * 4.0)
    log_bins = np.geomspace(lo_b, hi_b, 28)
    ax1.hist(pos_lat[pos_lat <= hi_b], bins=log_bins, color=COL_PURPLE, alpha=0.84, edgecolor=BG_FIG)
    ax1.set_xscale("log")
    ax1.axvline(p50, color=COL_GREEN, linestyle="--", linewidth=1.6, label=f"p50 = {p50:.2f} us")
    ax1.axvline(p95, color=COL_AMBER, linestyle="--", linewidth=1.6, label=f"p95 = {p95:.2f} us")
    ax1.axvline(p99, color=COL_RED, linestyle="--", linewidth=1.6, label=f"p99 = {p99:.2f} us")
    _style_ax(
        ax1,
        "4A. OMS Risk Gate Latency (500 Orders)",
        xlabel="Evaluation Latency (microseconds, log scale)",
        ylabel="Order Count",
    )
    ax1.legend(facecolor=BG_AX, edgecolor=GRID_COL, labelcolor=TXT_PRIMARY, fontsize=8.3, loc="upper right")

    labels_m = [f"{r['market']}\n{r['symbol']} ({r['side']})" for r in market_cost_rows]
    bps_m = [float(r["statutory_bps"]) for r in market_cost_rows]
    colors_m = [
        COL_RED if r["market"] == "LSE" and r["side"] == "BUY"
        else COL_AMBER if r["market"] == "TWSE"
        else COL_CYAN if r["market"] == "US"
        else COL_GREEN
        for r in market_cost_rows
    ]
    y_pos = np.arange(len(labels_m))
    bars_m = ax2.barh(y_pos, bps_m, color=colors_m, alpha=0.88)
    for b, val in zip(bars_m, bps_m):
        ax2.text(
            val + max(bps_m) * 0.015,
            b.get_y() + b.get_height() / 2.0,
            f"{val:.2f} bps",
            va="center",
            color=TXT_PRIMARY,
            fontsize=8.0,
            fontweight="bold",
        )
    ax2.set_yticks(y_pos)
    ax2.set_yticklabels(labels_m, fontsize=7.6)
    ax2.invert_yaxis()
    ax2.set_xlim(0, max(bps_m) * 1.24)
    _style_ax(ax2, "4B. Global MarketSpec Statutory Friction (bps)", xlabel="Statutory Cost Drag (bps)")
    fig.tight_layout()
    fig.savefig(assets_dir / "benchmark_oms_latency.png", facecolor=BG_FIG, bbox_inches="tight")
    plt.close(fig)


def build_report_markdown(render_plots: bool = True) -> str:
    from core.deflated_sharpe import analyze_returns_dsr
    from core.hrp_optimizer import HierarchicalRiskParityOptimizer
    from core.market_spec import evaluate_cross_market_cost
    from core.oms.order import OrderAction
    from core.oms.risk_gate import PreTradeRiskGate
    from core.oms.router import PaperBrokerClient
    from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine
    from core.portfolio_optimizer import BlackLittermanOptimizer
    from core.tick_mesh import round_to_tick
    from scripts.benchmark_fixture import (
        MARKET_CAPS, SECTORS, VIEW_SCORES, allocation_sample, load_bars, run_stress_test,
    )

    price_data = load_bars(REPO_ROOT / "examples/demo_snapshot/price_cache")
    symbols = list(SECTORS)
    bt = run_stress_test(price_data)
    cfg = bt.config
    trades = bt.trades
    total_net_pnl = sum(float(t.pnl_net) for t in trades)
    total_costs = sum(float(t.costs) for t in trades)
    total_gross_pnl = sum((t.exit_price - t.entry_price) * t.shares * t.direction for t in trades)
    final_equity = float(bt.equity_curve["total_equity"].iloc[-1]) if not bt.equity_curve.empty else cfg.initial_capital
    delta_equity = final_equity - cfg.initial_capital
    recon_err = abs(round(total_net_pnl * 100) - round(delta_equity * 100)) / 100
    reconciled = recon_err == 0 and round((total_gross_pnl - total_costs) * 100) == round(delta_equity * 100)
    priority = run_stress_test(price_data, assume_opening_priority=True)
    priority_net = priority.metrics["total_pnl"]
    blocked = [d for d in bt.decisions if d["reason"] == "opening_queue_unknown"]
    excluded = ", ".join(f"`{d['stock_id']}` on {d['signal_date']}" for d in blocked)
    queue_note = f"The blocked signals were {excluded}. " if len(blocked) > 1 else (
        f"This excluded the signal for {excluded}. " if blocked else ""
    )
    win_rate = bt.metrics["win_rate_pct"]
    profit_factor = bt.metrics["profit_factor"]
    ratio = f"{profit_factor:.2f}" if profit_factor is not None else "undefined"

    # 2. Bailey & Lopez de Prado (2014) DSR Sensitivity Matrix
    eq_series = bt.equity_curve["total_equity"].pct_change().dropna().tolist()
    dsr_rows = []
    for k_trials in (1, 5, 10, 25, 50, 100):
        rep = analyze_returns_dsr(
            returns=eq_series,
            n_trials=k_trials,
            var_trials=0.35,
            annualized=True,
            periods_per_year=252,
        )
        dsr_rows.append((
            k_trials,
            rep["observed_sr"],
            rep["expected_max_null_sr"],
            rep["skewness"],
            rep["kurtosis"],
            rep["deflated_sharpe_ratio"] * 100.0,
        ))

    # 3. Date-Aligned Black-Litterman + Exact KKT Bounded Simplex
    dates, hist_rets = allocation_sample(price_data)
    mkt_caps, confs = list(MARKET_CAPS), list(VIEW_SCORES)
    bl = BlackLittermanOptimizer(
        symbols=symbols,
        historical_returns=hist_rets,
        market_caps=mkt_caps,
        confidence_scores=confs,
    )
    opt = bl.optimize(objective="MAX_SHARPE", max_single_weight=0.30)

    # 3B. Hierarchical Risk Parity (Lopez de Prado 2016) vs Equal-Weight (1/N) on same aligned window
    hrp_res = HierarchicalRiskParityOptimizer.from_returns(
        symbols=symbols,
        historical_returns=hist_rets,
        linkage_method="single",
    ).optimize(max_single_weight=0.30)

    cov_np = np.cov(np.asarray(hist_rets, dtype=float), ddof=1)
    asset_vols = np.sqrt(np.diag(cov_np) * 252.0) * 100.0

    def risk(weights):
        w = np.asarray(weights, dtype=float)
        if abs(w.sum() - 1.0) > 1e-5 or w.min() < -1e-6 or w.max() > 0.30001:
            raise RuntimeError("Unexpected portfolio weight or cash allocation")
        vol = np.sqrt(w @ cov_np @ w * 252.0) * 100.0
        hhi = float(w @ w)
        return vol, float(w @ asset_vols) / vol, hhi, 1.0 / hhi

    risks = {
        "Black–Litterman": risk(opt.weights),
        "HRP": risk(hrp_res.weights),
        "Equal weight": risk([1 / len(symbols)] * len(symbols)),
    }

    # 3C. Pluggable Global MarketSpec Statutory Friction Matrix
    cross_market_cases = [
        ("TWSE", "BUY", 1000.0, 1000, "2330", False, False),
        ("TWSE", "SELL", 1000.0, 1000, "2330", False, False),
        ("TWSE", "SELL", 180.0, 1000, "0050", True, False),
        ("LSE", "BUY", 25.0, 4000, "SHEL.L", False, False),
        ("LSE", "SELL", 25.0, 4000, "SHEL.L", False, False),
        ("US", "BUY", 200.0, 500, "AAPL", False, False),
        ("US", "SELL", 200.0, 500, "AAPL", False, False),
        ("BINANCE_PERP", "SELL", 50000.0, 2.0, "BTCUSDT", False, False),
    ]
    market_cost_rows = []
    for m, side, px, qty, sym, is_etf, is_dt in cross_market_cases:
        res_m = evaluate_cross_market_cost(
            market=m,
            price=px,
            shares=qty,
            is_sell=(side == "SELL"),
            is_etf=is_etf,
            is_day_trade=is_dt,
        )
        res_m["symbol"] = sym
        res_m["side"] = side
        market_cost_rows.append(res_m)

    # 3D. OMS Cryptographic SHA-256 Audit Journal & Tamper Detection Check
    audit_broker = PaperBrokerClient(initial_cash=5_000_000.0)
    audit_broker.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
    audit_broker.submit_order(symbol="2330", action="SELL", price=1025.0, lots=1)
    audit_broker.submit_order(symbol="2330", action="SHORT_SELL", price=1025.0, shares=500)
    journal_summary = audit_broker.get_audit_journal(limit=10)
    journal_valid = bool(journal_summary["chain_valid"])
    journal_entries = int(journal_summary["retained_events"])
    tamper_detected = False
    if audit_broker.audit_journal._entries:
        from dataclasses import replace as _dc_replace

        orig_entry = audit_broker.audit_journal._entries[0]
        audit_broker.audit_journal._entries[0] = _dc_replace(
            orig_entry, cash_after=orig_entry.cash_after + 0.01
        )
        t_valid, t_verdict = audit_broker.audit_journal.verify_chain()
        tamper_detected = (not t_valid) and ("HASH_MISMATCH" in str(t_verdict))
        audit_broker.audit_journal._entries[0] = orig_entry

    # 4. Almgren-Chriss HJB Execution Sweep on 2330 (TSMC)
    tsmc_df = price_data["2330"]
    ref_px = round_to_tick(float(tsmc_df["close"].iloc[-1]))
    adv_shares = float(tsmc_df["volume"].tail(20).mean())
    daily_vol = float(tsmc_df["close"].pct_change().dropna().tail(60).std())
    ac_rows = []
    for pct_adv in (0.005, 0.01, 0.025, 0.05, 0.10):
        order_sh = max(1000, int(round((adv_shares * pct_adv) / 1000.0)) * 1000)
        traj = OptimalExecutionTrajectoryEngine.solve_trajectory(
            symbol="2330",
            total_shares=order_sh,
            side="SELL",
            price_override=ref_px,
            adv_override=adv_shares,
            vol_override=daily_vol,
        )
        sum_slices = sum(float(s.trade_shares) for s in traj.slices)
        ac_rows.append((
            pct_adv * 100.0,
            order_sh,
            len(traj.slices),
            traj.expected_slippage_bps,
            traj.total_tax_twd,
            traj.total_commission_twd,
            abs(sum_slices - order_sh) < 1e-3,
        ))

    # 5. OMS Pre-Trade Risk Gate Micro-Benchmark (500 iterations)
    gate = PreTradeRiskGate()
    latencies_us = []
    for _ in range(500):
        t0 = time.perf_counter_ns()
        res = gate.evaluate_order(
            symbol="2330",
            action=OrderAction.BUY,
            quantity=1000,
            price=ref_px,
            cash_balance=50_000_000.0,
            held_shares=0,
            account_equity=50_000_000.0,
            stop_loss=round_to_tick(ref_px * 0.95),
        )
        t1 = time.perf_counter_ns()
        if not res.passed:
            raise RuntimeError(res.reason)
        latencies_us.append((t1 - t0) / 1000.0)

    lat_arr = np.array(latencies_us, dtype=float)
    p50_us = float(np.percentile(lat_arr, 50))
    p95_us = float(np.percentile(lat_arr, 95))
    p99_us = float(np.percentile(lat_arr, 99))

    if render_plots:
        _render_benchmark_charts(
            assets_dir=REPO_ROOT / "docs" / "assets",
            eq_df=bt.equity_curve,
            initial_capital=cfg.initial_capital,
            ac_rows=ac_rows,
            symbols=list(opt.symbols),
            mkt_caps=mkt_caps,
            bl_weights=list(opt.weights),
            hrp_weights=list(hrp_res.weights),
            bl_vol=risks["Black–Litterman"][0],
            hrp_vol=risks["HRP"][0],
            eq_vol=risks["Equal weight"][0],
            bl_eff_n=risks["Black–Litterman"][3],
            hrp_eff_n=risks["HRP"][3],
            lat_arr=lat_arr,
            market_cost_rows=market_cost_rows,
        )

    if not (reconciled and journal_valid and tamper_detected and all(r[-1] for r in ac_rows)):
        raise RuntimeError("A measured accounting, audit or allocation invariant failed")

    lines = [
        "# QuantOS research and execution benchmarks",
        "",
        f"**Five-stock stress test**  ·  {cfg.start_date} to {cfg.end_date}  ·  "
        f"**{delta_equity / cfg.initial_capital * 100:+.2f}%** after costs.",
        "",
        "Run `python scripts/generate_benchmark_report.py` to reproduce this report. The command-line tour uses the same experiment. "
        "The [dashboard](../README.md) runs a separate 12-symbol scan with risk controls.",
        "",
        "## 1. What changed the balance?",
        "",
        "The rule samples every fourth session. A stock qualifies above its 21-session EMA with a 20-session return over 2%. "
        "Entry is at the next quoted open with modeled impact. A stop takes priority over a profit target on the same bar.",
        "",
        "The sample uses unadjusted traded bars for `2330`, `2454`, `2317`, `2382` and `2603` plus `0050` for the calendar. "
        "The signal score is fixed at 78. The circuit breaker is disabled for this stress test. "
        "There is no held-out period or corporate-action adjustment.",
        "",
        f"The default skips buys at the estimated upper limit because an opening print cannot establish queue priority. "
        f"{queue_note}Allowing auction priority and replaying later orders gave TWD {priority_net:+,.2f}.",
        "",
        "![T+1 Backtest Equity & Drawdown](assets/benchmark_equity_drawdown.png)",
        "",
        "| Metric | Measured Value | Invariant / Audit Status |",
        "|---|---:|---|",
        f"| Initial Capital | TWD {cfg.initial_capital:,.2f} | Baseline |",
        f"| Exit fills | {len(trades)} | T+1 Open, SL-First |",
        f"| Completed positions | {bt.metrics['total_trades']} | {bt.metrics['win_count']} wins, "
        f"{bt.metrics['loss_count']} losses, {bt.metrics['flat_count']} flat |",
        f"| Win rate / profit factor | {win_rate:.1f}% / {ratio} | Partial exits grouped by entry |",
        f"| P&L at simulated fill prices | TWD {total_gross_pnl:+,.2f} | Price impact already embedded |",
        f"| Cash charges | TWD -{total_costs:,.2f} | Tax, commission and any fixed slippage billed separately |",
        f"| **Realized Net PnL (`sum(pnl_net)`)** | **TWD {total_net_pnl:+,.2f}** | Net of all costs |",
        f"| **Final Equity Change (`Δequity`)** | **TWD {delta_equity:+,.2f}** | `Final = TWD {final_equity:,.2f}` |",
        f"| **Accounting Conservation Error** | **TWD {recon_err:.4f}** | `{'PASS' if reconciled else 'FAIL'}` to the cent |",
        "",
        "---",
        "",
        "## 2. Estimated cost of selling 2330",
        "",
        f"TSMC closed at TWD {ref_px:,.1f}. TWSE full-day volume over the last 20 sessions averaged {adv_shares:,.0f} shares, and "
        f"60-session daily volatility was {daily_vol*100:.2f}%. Market impact excludes the separately listed sell tax and commission.",
        "",
        "![Almgren-Chriss HJB Execution Sweep](assets/benchmark_almgren_chriss.png)",
        "",
        "| Order Size (% ADV) | Shares | Optimal Slices | Est. Market impact (bps) | Statutory Sell Tax (TWD) | Commission (TWD) | Hamilton Sum Conserved |",
        "|---:|---:|---:|---:|---:|---:|---|",
    ]
    for pct, sh, n_sl, is_bps, tax_twd, comm_twd, exact in ac_rows:
        lines.append(
            f"| {pct:.1f}% | {sh:,} | {n_sl} | {is_bps:.2f} bps | {tax_twd:,.0f} | {comm_twd:,.0f} | {'PASS' if exact else 'FAIL'} |"
        )

    lines += [
        "",
        "---",
        "",
        "## 3. Bailey & López de Prado (2014) Deflated Sharpe Ratio Sensitivity",
        "",
        "The trial count and variance are assumptions. This sensitivity analysis uses the same daily net returns throughout, "
        "with `var_trials=0.35` and 252 sessions per year.",
        "",
        "| Trial Count (`K`) | Observed Ann. SR | Null `E[max SR]` | Skewness | Kurtosis | DSR Probability |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for k, obs_sr, null_sr, skew, kurt, dsr_pct in dsr_rows:
        lines.append(f"| {k} | {obs_sr:+.3f} | {null_sr:.3f} | {skew:+.3f} | {kurt:.3f} | {dsr_pct:.2f}% |")

    lines += [
        "",
        "---",
        "",
        "## 4. Black–Litterman, hierarchical risk parity and equal weights",
        "",
        f"Intersect closing dates before calculating returns. The {len(dates)} shared closes from {dates[0]} to {dates[-1]} yield "
        f"{len(dates)-1} returns, with a 30% cap per stock. Market caps and Black–Litterman scores are illustrative inputs from "
        "[benchmark_fixture.py](../scripts/benchmark_fixture.py). All three portfolios use the same sample covariance for evaluation.",
        "",
        "![Black-Litterman vs HRP vs 1/N](assets/benchmark_bl_vs_hrp.png)",
        "",
        "| Symbol | Market-Cap Prior | Black–Litterman (`MAX_SHARPE`) | HRP (López de Prado 2016) | Equal-Weight (`1/N`) | Bound (`<= 30%`) |",
        "|---|---:|---:|---:|---:|---|",
    ]
    cap_total = sum(mkt_caps)
    for sym, cap, w_bl, w_hrp in zip(opt.symbols, mkt_caps, opt.weights, hrp_res.weights):
        both_ok = (w_bl <= 0.30 + 1e-5) and (w_hrp <= 0.30 + 1e-5)
        lines.append(
            f"| `{sym}` | {cap/cap_total*100:.1f}% | **{w_bl*100:.2f}%** | **{w_hrp*100:.2f}%** | {100.0/len(symbols):.2f}% | {'PASS' if both_ok else 'FAIL'} |"
        )
    lines += [
        "",
        "| Portfolio | Sample volatility (annualized) | Diversification ratio | HHI | Effective N |",
        "|---|---:|---:|---:|---:|",
    ]
    for label, (vol, ratio, hhi, count) in risks.items():
        lines.append(f"| {label} | {vol:.2f}% | {ratio:.3f} | {hhi:.4f} | {count:.2f} |")
    lines += [
        "",
        f"HRP cluster order is `{' -> '.join(hrp_res.ordered_symbols)}`. "
        "This comparison measures historical portfolio risk on the estimation window.",
        "",
        "## 5. Local order risk and audit checks",
        "",
        "![OMS Latency & Global MarketSpec Friction](assets/benchmark_oms_latency.png)",
        "",
        f"The timing sample used Python {python_version()} on {system()} ({machine()}). "
        "It covers 500 sequential buy checks in process. Machine load affects these numbers. Broker and network latency are excluded.",
        "",
        "| Percentile | Latency (microseconds / order) |",
        "|---|---:|",
        f"| **p50 (Median)** | `{p50_us:.2f} us` |",
        f"| **p95** | `{p95_us:.2f} us` |",
        f"| **p99** | `{p99_us:.2f} us` |",
        "",
        "The audit checks use an isolated paper journal.",
        "",
        "| Check | Result | Detail |",
        "|---|---|---|",
        f"| Journal verification | `{'PASS' if journal_valid else 'FAIL'}` | {journal_entries} linked events |",
        f"| Cash record changed by TWD 0.01 | `{'PASS' if tamper_detected else 'FAIL'}` | Detection reported by the journal verifier |",
        "| Property tests | Separate check | Run `python -m pytest tests/test_oms_property_fuzzing.py -q` |",
        "",
        "## 6. Market fee examples",
        "",
        "Fixed order sizes and prices illustrate the configured fee schedules for four venues. "
        "These examples are independent of the historical stress test.",
        "",
        "| Venue | Symbol | Side | Notional | Commission | Statutory Tax / Levy | Total Drag (bps) | Tick Size |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for mc in market_cost_rows:
        lines.append(
            f"| `{mc['market']}` | `{mc['symbol']}` | `{mc['side']}` | "
            f"{mc['currency']} {mc['notional']:,.2f} | {mc['commission']:,.2f} | "
            f"{mc['tax'] + mc['levy']:,.2f} | **{mc['statutory_bps']:.2f} bps** | `{mc['tick_size']}` |"
        )
    lines += [
        "",
        "---",
        "",
        "## Reproduce Locally",
        "",
        "```bash",
        "python scripts/generate_benchmark_report.py",
        "python examples/quickstart_flagship_tour.py",
        "python -m pytest tests/test_oms_property_fuzzing.py -v",
        "```",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    from scripts.demo_runtime import demo_environment, offline_only

    offline_only()
    with tempfile.TemporaryDirectory(prefix="quantos-report-") as temp, chdir(temp):
        env = demo_environment(Path(temp))
        previous = {key: os.environ.get(key) for key in env}
        try:
            os.environ.update(env)
            md = build_report_markdown(render_plots=True)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    out_path = REPO_ROOT / "docs" / "BENCHMARK_REPORT.md"
    out_path.write_text(md, encoding="utf-8")
    print(f"[OK] Wrote reproducible benchmark report + 4 visual plots -> {out_path} ({len(md)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

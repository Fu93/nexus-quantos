"""
基準對比與績效診斷模組 (Benchmark Comparison & Analytics)
======================================================
計算策略相對於 0050 / 加權指數 (TAIEX) 的對照指標：
- 超額報酬 (Excess Return)
- Alpha (α) 與 Beta (β)
- 資訊比率 (Information Ratio, IR)
- Calmar Ratio (年化報酬 / 最大回撤)
- 月度報酬熱力圖 (Monthly Return Heatmap)
"""

import numpy as np
import pandas as pd
from typing import Dict, Any, Optional, Tuple

# 2026-10-12 SSOT: 無風險利率一律取 core.macro_params, 不硬編 0.015。
from core.macro_params import RISK_FREE_RATE


def calculate_benchmark_metrics(
    portfolio_equity: pd.DataFrame,
    benchmark_equity: pd.DataFrame,
    risk_free_rate: float = RISK_FREE_RATE,
    trading_days: int = 252,
) -> Dict[str, Any]:
    """
    計算策略與基準指數（如 0050）的比較指標。

    Args:
        portfolio_equity: 策略權益曲線，需有 'date' 與 'total_equity' 欄位
        benchmark_equity: 基準權益曲線，需有 'date' 與 'close' 或 'total_equity' 欄位
        risk_free_rate: 無風險利率（預設取 SSOT core.macro_params.RISK_FREE_RATE）
        trading_days: 每年交易日數 (預設 252)

    Returns:
        含 Alpha, Beta, IR, Excess Return, Calmar Ratio 等指標字典
    """
    if portfolio_equity.empty or benchmark_equity.empty:
        return {"error": "權益數據不足"}

    # 合併日期對齊
    p_col = "total_equity" if "total_equity" in portfolio_equity.columns else "equity"
    p_df = portfolio_equity[["date", p_col]].copy().rename(columns={p_col: "total_equity"})
    b_col = "total_equity" if "total_equity" in benchmark_equity.columns else "equity" if "equity" in benchmark_equity.columns else "close"
    b_df = benchmark_equity[["date", b_col]].copy().rename(columns={b_col: "benchmark_equity"})

    merged = pd.merge(p_df, b_df, on="date", how="inner").sort_values("date").reset_index(drop=True)

    if len(merged) < 5:
        return {"error": "對齊後交易日數過少"}

    # 計算每日報酬率
    merged["port_ret"] = merged["total_equity"].pct_change()
    merged["bench_ret"] = merged["benchmark_equity"].pct_change()
    merged = merged.dropna().reset_index(drop=True)

    if merged.empty:
        return {"error": "無有效每日收益數據"}

    port_ret = merged["port_ret"]
    bench_ret = merged["bench_ret"]

    # 累積總報酬
    cum_port = (merged["total_equity"].iloc[-1] / merged["total_equity"].iloc[0]) - 1.0
    cum_bench = (merged["benchmark_equity"].iloc[-1] / merged["benchmark_equity"].iloc[0]) - 1.0
    excess_return = cum_port - cum_bench

    # 年化報酬率
    n_days = len(merged)
    ann_port_ret = (1.0 + cum_port) ** (trading_days / n_days) - 1.0
    ann_bench_ret = (1.0 + cum_bench) ** (trading_days / n_days) - 1.0

    # 波動率
    port_vol = float(port_ret.std() * np.sqrt(trading_days))
    bench_vol = float(bench_ret.std() * np.sqrt(trading_days))

    # Beta & Alpha
    # 2026-10-12 修復(數學): np.cov 預設 ddof=1, np.var 預設 ddof=0 —— 分子分母自由度不一致,
    #   使 beta 被放大小 n/(n-1) 倍 (n=5 時 +25%, n=252 時 +0.4%)。beta 必須同口徑。
    cov_matrix = np.cov(port_ret, bench_ret, ddof=1)
    bench_var = np.var(bench_ret, ddof=1)
    beta = float(cov_matrix[0, 1] / bench_var) if bench_var > 0 else 1.0

    daily_rf = risk_free_rate / trading_days
    alpha = float((ann_port_ret - risk_free_rate) - beta * (ann_bench_ret - risk_free_rate))

    # 追蹤誤差 (Tracking Error) & 資訊比率 (Information Ratio)
    tracking_diff = port_ret - bench_ret
    tracking_error = float(tracking_diff.std() * np.sqrt(trading_days))
    information_ratio = float((ann_port_ret - ann_bench_ret) / tracking_error) if tracking_error > 0 else 0.0

    # 最大回撤 (MDD)
    cum_p = merged["total_equity"]
    peak_p = cum_p.cummax()
    dd_p = (cum_p - peak_p) / peak_p
    max_dd_port = float(dd_p.min())

    cum_b = merged["benchmark_equity"]
    peak_b = cum_b.cummax()
    dd_b = (cum_b - peak_b) / peak_b
    max_dd_bench = float(dd_b.min())

    calmar_ratio = float(ann_port_ret / abs(max_dd_port)) if max_dd_port != 0 else 0.0
    sharpe_ratio = float((ann_port_ret - risk_free_rate) / port_vol) if port_vol > 0 else 0.0

    return {
        "days": n_days,
        "cum_return_portfolio_pct": round(cum_port * 100, 2),
        "cum_return_benchmark_pct": round(cum_bench * 100, 2),
        "excess_return_pct": round(excess_return * 100, 2),
        "ann_return_portfolio_pct": round(ann_port_ret * 100, 2),
        "ann_return_benchmark_pct": round(ann_bench_ret * 100, 2),
        "portfolio_volatility_pct": round(port_vol * 100, 2),
        "benchmark_volatility_pct": round(bench_vol * 100, 2),
        "alpha": round(alpha, 4),
        "beta": round(beta, 2),
        "information_ratio": round(information_ratio, 2),
        "sharpe_ratio": round(sharpe_ratio, 2),
        "calmar_ratio": round(calmar_ratio, 2),
        "max_drawdown_portfolio_pct": round(max_dd_port * 100, 2),
        "max_drawdown_benchmark_pct": round(max_dd_bench * 100, 2),
    }


def generate_monthly_heatmap_data(equity_df: pd.DataFrame) -> pd.DataFrame:
    """
    生成月度回報熱力圖數據 (Year x Month Matrix)

    Args:
        equity_df: 權益數據，需有 'date' 與 'total_equity'

    Returns:
        Pivot DataFrame with Years as index, Months (1..12) as columns, values in %
    """
    if equity_df.empty or "date" not in equity_df.columns:
        return pd.DataFrame()

    df = equity_df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)

    df["year"] = df["date"].dt.year
    df["month"] = df["date"].dt.month

    eq_col = "total_equity" if "total_equity" in df.columns else "equity"
    # 取每月首尾價格計算月報酬
    monthly_series = df.groupby(["year", "month"])[eq_col].agg(["first", "last"])
    monthly_series["monthly_ret_pct"] = ((monthly_series["last"] / monthly_series["first"]) - 1.0) * 100.0


    pivot = monthly_series.reset_index().pivot(index="year", columns="month", values="monthly_ret_pct")
    pivot = pivot.round(2)

    # 補全 1~12 月欄位
    for m in range(1, 13):
        if m not in pivot.columns:
            pivot[m] = np.nan

    pivot = pivot[[m for m in range(1, 13)]]
    pivot["Year_Total"] = pivot.sum(axis=1, skipna=True).round(2)
    return pivot

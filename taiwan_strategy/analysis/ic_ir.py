"""
因子 IC/IR 分析 (Factor IC/IR Analysis)
======================================
以 factor_snapshots 的真實橫斷面資料計算各因子的 IC (Information Coefficient)
與 IR (Information Ratio)，採「向量化 + 前瞻報酬」實作，取代舊版巢狀迴圈：

- 前瞻報酬：close[t + (H-1)] / close[t] - 1（H = ic_horizon；含起始日在內共 H 個交易日，
  依台股交易日曆取得同一結束日，缺任一端價格時排除）。
- 對齊語意：僅接受快照當日的實際收盤，缺值不得向未來借價。
- Spearman 相關：對「單日橫斷面內」的因子值與前瞻報酬各自取秩後做 Pearson。
- 資料不足時回傳 ic/ir = None 並提示原因，絕不輸出推測數值。

純函式設計：輸入 (snapshots DataFrame, prices dict, 因子定義) → 輸出結果 dict，
便於以合成資料做單元測試；app.py 只負責「取資料」與「取價格」再呼叫本函式。
"""

from typing import Dict, List, Optional

import pandas as pd
import numpy as np


def compute_factor_ic_ir(
    snapshots: Optional[pd.DataFrame],
    prices: Dict[str, pd.Series],
    factor_cols: Dict[str, str],
    min_ic_dates: int = 5,
    min_ic_stocks: int = 10,
    ic_horizon: int = 5,
) -> dict:
    """向量化計算因子 IC/IR。

    Args:
        snapshots: 因子快照 DataFrame，需含 stock_id / date 與因子欄位
        prices: {stock_id: close Series(DatetimeIndex)}，供計算前瞻報酬
        factor_cols: {欄位名: 中文名稱}
        min_ic_dates: 任一因子至少需要的有效快照日數
        min_ic_stocks: 單一快照日橫斷面至少需要的股票數
        ic_horizon: 前瞻報酬持有天數（交易日）

    Returns:
        dict: {"factor_ic": [...], "status": "sufficient"/"insufficient",
               "note": str, "n_dates": int, "min_dates": int}
    """
    if snapshots is None or snapshots.empty:
        return {
            "factor_ic": [],
            "status": "insufficient",
            "note": "factor_snapshots 無任何資料，無法計算 IC/IR。",
            "n_dates": 0,
            "min_dates": min_ic_dates,
        }

    df = snapshots.copy()
    if "stock_id" not in df.columns or "date" not in df.columns:
        return {
            "factor_ic": [],
            "status": "insufficient",
            "note": "factor_snapshots 缺少 stock_id/date 欄位，無法計算 IC/IR。",
            "n_dates": 0,
            "min_dates": min_ic_dates,
        }

    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date"])
    if df.empty:
        return {
            "factor_ic": [],
            "status": "insufficient",
            "note": "factor_snapshots 日期欄位無效，無法計算 IC/IR。",
            "n_dates": 0,
            "min_dates": min_ic_dates,
        }

    df["date_str"] = df["date"].dt.strftime("%Y-%m-%d")
    dates = sorted(df["date_str"].unique().tolist())
    n_dates = len(dates)

    # ── 向量化前瞻報酬：一次為每檔股票算好所有交易日的 H 日前瞻報酬 ──
    from core.trading_calendar import is_trading_day, next_trading_day

    # Use the same forward window for every stock, including around suspensions.
    horizons = {}
    for day in dates:
        start = pd.Timestamp(day).date()
        if not is_trading_day(start):
            continue
        end = start
        for _ in range(ic_horizon - 1):
            end = next_trading_day(end)
        horizons[pd.Timestamp(day)] = pd.Timestamp(end)
    fwd_parts = []
    for sid, series in prices.items():
        if series is None or len(series) == 0:
            continue
        s = pd.to_numeric(pd.Series(series), errors="coerce")
        s.index = pd.to_datetime(s.index, errors="coerce").normalize()
        s = s.loc[s.index.notna()].sort_index()
        # Reject every conflicting session before reindexing, including intraday duplicates.
        s = s.loc[~s.index.duplicated(keep=False)]
        s = s.where(np.isfinite(s) & (s > 0))
        if len(s) < 2:
            continue
        start_prices = s.reindex(list(horizons))
        end_prices = s.reindex(list(horizons.values()))
        end_prices.index = start_prices.index
        fwd = (end_prices / start_prices - 1.0).dropna()
        if fwd.empty:
            continue
        fwd_parts.append(
            pd.DataFrame(
                {
                    "date": pd.DatetimeIndex(fwd.index).strftime("%Y-%m-%d"),
                    "stock_id": str(sid),
                    "fwd_return": fwd.values.astype(float),
                }
            )
        )
    if not fwd_parts:
        return {
            "factor_ic": [],
            "status": "insufficient",
            "note": f"無可用價格資料，無法計算 {ic_horizon} 日前瞻報酬。",
            "n_dates": n_dates,
            "min_dates": min_ic_dates,
        }
    fwd_all = pd.concat(fwd_parts, ignore_index=True)
    # One stock contributes at most once per date. Never reuse a later base close.
    keys = ["stock_id", "snap_date"]
    left = df.rename(columns={"date_str": "snap_date"}).copy()
    left["stock_id"] = left["stock_id"].astype(str)
    merged = left.drop_duplicates(keys, keep=False).merge(
        fwd_all.rename(columns={"date": "snap_date"}), on=keys, validate="one_to_one",
    )
    if merged.empty or int(merged["fwd_return"].notna().sum()) == 0:
        return {
            "factor_ic": [],
            "status": "insufficient",
            "note": "因子快照與前瞻報酬無交集，無法計算 IC/IR。",
            "n_dates": n_dates,
            "min_dates": min_ic_dates,
        }

    # ── 逐因子：單日橫斷面秩相關（Spearman）累積為 IC 序列 ──
    results = []
    for col, name in factor_cols.items():
        if col not in merged.columns:
            continue
        sub = merged[["snap_date", col, "fwd_return"]].dropna()
        if sub.empty:
            results.append({
                "factor_name": name,
                "ic": None,
                "ir": None,
                "half_life": None,
                "status": "資料不足",
                "detail": f"有效快照日 0/{min_ic_dates}",
            })
            continue

        sub = sub.copy()
        sub["rank_f"] = sub.groupby("snap_date")[col].rank()
        sub["rank_r"] = sub.groupby("snap_date")["fwd_return"].rank()

        ic_values: List[float] = []
        for _d, g in sub.groupby("snap_date"):
            if len(g) < min_ic_stocks:
                continue
            r = g["rank_f"].corr(g["rank_r"])
            if r is not None and not np.isnan(r):
                ic_values.append(float(r))

        n_ic = len(ic_values)
        if n_ic < min_ic_dates:
            results.append({
                "factor_name": name,
                "ic": None,
                "ir": None,
                "half_life": None,
                "status": "資料不足",
                "detail": f"有效快照日 {n_ic}/{min_ic_dates}",
            })
            continue

        mean_ic = float(np.mean(ic_values))
        std_ic = float(np.std(ic_values, ddof=1))
        ir = float(mean_ic / std_ic) if std_ic > 1e-9 else None
        if ir is not None and ir >= 1.0:
            status = "強勁"
        elif ir is not None and ir >= 0.5:
            status = "正常"
        elif ir is not None:
            status = "注意衰退"
        else:
            status = "無法判定"
        results.append({
            "factor_name": name,
            "ic": round(mean_ic, 4),
            "ir": round(ir, 2) if ir is not None else None,
            "half_life": None,
            "status": status,
            "detail": f"{n_ic} 個快照日",
        })

    has_enough = bool(results) and all(r["status"] != "資料不足" for r in results)
    note = (
        f"目前僅累積 {n_dates} 個快照日；任一因子需累積 ≥ {min_ic_dates} 個有效快照日"
        f"（每日 ≥ {min_ic_stocks} 檔股票、且有 {ic_horizon} 日前瞻報酬）才計算 IC/IR。"
        "資料不足時顯示『資料不足』，不輸出推測數值。"
    )
    return {
        "factor_ic": results,
        "status": "sufficient" if has_enough else "insufficient",
        "note": note,
        "n_dates": n_dates,
        "min_dates": min_ic_dates,
    }

"""
TradingView 經典技術指標 Python 純函數實現模組 (tradingview_indicators.py)
========================================================================
完全不依賴第三方非官方 API，以純 Python/pandas 重新實作 TradingView 核心指標：
- SuperTrend (趨勢跟隨與動態停損軌道)
- Heikin Ashi (平均 K 線平滑化)
- Ichimoku Cloud (一目均衡表雲帶 - Phase 2)
- Pivot Points (樞軸點 - Phase 2)
"""

import numpy as np
import pandas as pd
from typing import Tuple, Dict, Any, Optional

from pipelines import ta_compat as pta


def supertrend(
    df: pd.DataFrame,
    period: int = 10,
    multiplier: float = 3.0,
) -> pd.DataFrame:
    """
    SuperTrend 趨勢跟隨指標 (TradingView 經典公式)

    算式：
        Basic Upper Band = (High + Low) / 2 + Multiplier * ATR(period)
        Basic Lower Band = (High + Low) / 2 - Multiplier * ATR(period)
        
        當 Close > prev Final Upper Band 時，趨勢翻轉為多頭 (1)，Trailing Stop 設為 Final Lower Band
        當 Close < prev Final Lower Band 時，趨勢翻轉為空頭 (-1)，Trailing Stop 設為 Final Upper Band

    Args:
        df: 價格 DataFrame，需含 high, low, close 欄位
        period: ATR 週期 (預設 10)
        multiplier: ATR 乘數 (預設 3.0)

    Returns:
        DataFrame 含欄位: [supertrend_val, supertrend_dir]
        (dir: 1 代表多頭趨勢, -1 代表空頭趨勢)
    """
    if df is None or len(df) < period:
        res = pd.DataFrame(index=df.index if df is not None else None)
        res["supertrend_val"] = np.nan
        res["supertrend_dir"] = 1
        return res

    high = df["max"] if "max" in df.columns else df["high"]
    low = df["min"] if "min" in df.columns else df["low"]
    close = df["close"]

    # 計算 ATR
    atr_series = pta.atr(high, low, close, length=period)
    hl2 = (high + low) / 2.0

    basic_ub = hl2 + (multiplier * atr_series)
    basic_lb = hl2 - (multiplier * atr_series)

    final_ub = np.full(len(df), np.nan)
    final_lb = np.full(len(df), np.nan)
    st_dir = np.ones(len(df), dtype=int)
    st_val = np.full(len(df), np.nan)

    close_vals = close.values
    basic_ub_vals = basic_ub.values
    basic_lb_vals = basic_lb.values

    for i in range(1, len(df)):
        # ATR warmup 期間 basic bands 為 NaN，尚未有有效軌道 → 跳過，
        # 避免以 0 初始化導致 close[0] > 0 恆成立的 NaN 污染擴散。
        if np.isnan(basic_ub_vals[i]) or np.isnan(basic_lb_vals[i]):
            continue

        # 第一筆有效 band：以當期 close 相對於上下軌初始化的方向。
        if np.isnan(final_ub[i-1]):
            final_ub[i] = basic_ub_vals[i]
            final_lb[i] = basic_lb_vals[i]
            if close_vals[i] < final_lb[i]:
                st_dir[i] = -1
                st_val[i] = final_ub[i]
            else:
                st_dir[i] = 1
                st_val[i] = final_lb[i]
            continue

        # Final Upper Band 邏輯
        if basic_ub_vals[i] < final_ub[i-1] or close_vals[i-1] > final_ub[i-1]:
            final_ub[i] = basic_ub_vals[i]
        else:
            final_ub[i] = final_ub[i-1]

        # Final Lower Band 邏輯
        if basic_lb_vals[i] > final_lb[i-1] or close_vals[i-1] < final_lb[i-1]:
            final_lb[i] = basic_lb_vals[i]
        else:
            final_lb[i] = final_lb[i-1]

        # 趨勢翻轉邏輯
        if st_dir[i-1] == 1:
            if close_vals[i] < final_lb[i]:
                st_dir[i] = -1
                st_val[i] = final_ub[i]
            else:
                st_dir[i] = 1
                st_val[i] = final_lb[i]
        else:
            if close_vals[i] > final_ub[i]:
                st_dir[i] = 1
                st_val[i] = final_lb[i]
            else:
                st_dir[i] = -1
                st_val[i] = final_ub[i]

    res = pd.DataFrame(index=df.index)
    res["supertrend_val"] = st_val
    res["supertrend_dir"] = st_dir
    return res


def heikin_ashi(df: pd.DataFrame) -> pd.DataFrame:
    """
    Heikin Ashi (平均 K 線) 平滑化轉換

    算式：
        HA_Close = (Open + High + Low + Close) / 4
        HA_Open = (HA_Open[prev] + HA_Close[prev]) / 2
        HA_High = max(High, HA_Open, HA_Close)
        HA_Low = min(Low, HA_Open, HA_Close)

    Args:
        df: 原始 OHLC 價格 DataFrame

    Returns:
        DataFrame 含欄位: [ha_open, ha_high, ha_low, ha_close, ha_trend]
        (ha_trend: 1 代表多頭 K 線 HA_Close >= HA_Open, -1 代表空頭 K 線)
    """
    if df is None or len(df) == 0:
        return pd.DataFrame()

    open_p = df["open"]
    high_p = df["max"] if "max" in df.columns else df["high"]
    low_p = df["min"] if "min" in df.columns else df["low"]
    close_p = df["close"]

    ha_close = (open_p + high_p + low_p + close_p) / 4.0

    ha_open = np.zeros(len(df))
    ha_open[0] = (open_p.iloc[0] + close_p.iloc[0]) / 2.0

    ha_close_vals = ha_close.values
    for i in range(1, len(df)):
        ha_open[i] = (ha_open[i-1] + ha_close_vals[i-1]) / 2.0

    ha_high = np.maximum(high_p.values, np.maximum(ha_open, ha_close_vals))
    ha_low = np.minimum(low_p.values, np.minimum(ha_open, ha_close_vals))

    ha_trend = np.where(ha_close_vals >= ha_open, 1, -1)

    res = pd.DataFrame(index=df.index)
    res["ha_open"] = ha_open
    res["ha_high"] = ha_high
    res["ha_low"] = ha_low
    res["ha_close"] = ha_close_vals
    res["ha_trend"] = ha_trend
    return res

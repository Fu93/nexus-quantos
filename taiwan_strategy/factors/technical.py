"""
技術面因子 (Technical Factors)
==============================
動量、波動率、RSI、布林通道位置等。
"""

import pandas as pd
import numpy as np
from typing import Optional


def calc_momentum(
    close: pd.Series,
    window: int = 20,
) -> float:
    """
    計算動量因子：(P_t / P_{t-window}) - 1

    Returns:
        動量值（正值=上漲趨勢，負值=下跌趨勢）
    """
    if len(close) < window + 1:
        return 0.0
    return float(close.iloc[-1] / close.iloc[-window - 1] - 1)


def calc_volatility(
    close: pd.Series,
    window: int = 20,
) -> float:
    """
    計算波動率：20日日報酬標準差（年化）。

    Returns:
        年化波動率（%）
    """
    if len(close) < window + 1:
        return 0.0
    returns = close.pct_change().dropna().tail(window)
    if len(returns) < 5:
        return 0.0
    return float(returns.std() * np.sqrt(252) * 100)


def calc_rsi_factor(
    close: pd.Series,
    window: int = 14,
) -> float:
    """
    計算 RSI 因子值。

    Returns:
        RSI 值 (0~100)
    """
    if len(close) < window + 1:
        return 50.0
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = (-delta).where(delta < 0, 0.0)
    avg_gain = gain.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return float(rsi.iloc[-1]) if not np.isnan(rsi.iloc[-1]) else 50.0


def calc_bollinger_position(
    close: pd.Series,
    window: int = 20,
    num_std: float = 2.0,
) -> float:
    """
    計算布林通道位置：0=下軌, 0.5=中軌, 1.0=上軌。

    Returns:
        位置值 (0~1+, >1 表示突破上軌)
    """
    if len(close) < window:
        return 0.5
    ma = close.rolling(window).mean()
    std = close.rolling(window).std()
    upper = ma + num_std * std
    lower = ma - num_std * std
    band_width = upper.iloc[-1] - lower.iloc[-1]
    if band_width <= 0 or np.isnan(band_width):
        return 0.5
    pos = (close.iloc[-1] - lower.iloc[-1]) / band_width
    return float(pos) if not np.isnan(pos) else 0.5


def calc_relative_strength(
    stock_df: pd.DataFrame,
    taiex_df: pd.DataFrame,
    window: int = 20,
) -> float:
    """
    計算相對強度 (RS)：個股報酬率 - 大盤報酬率

    Args:
        stock_df: 個股價格 DataFrame (含 date, close)
        taiex_df: 大盤價格 DataFrame (含 date, close)
        window: 回溯窗格天數 (預設 20d)
    """
    if stock_df is None or taiex_df is None or len(stock_df) < window + 1 or len(taiex_df) < window + 1:
        return 0.0
    
    # Ensure sorted by date
    stock_df = stock_df.sort_values("date")
    taiex_df = taiex_df.sort_values("date")
    
    # Get latest date in stock_df
    latest_date = stock_df.iloc[-1]["date"]
    
    # Filter TAIEX up to latest_date
    taiex_sub = taiex_df[taiex_df["date"] <= latest_date]
    if len(taiex_sub) < window + 1:
        return 0.0
        
    start_date = stock_df.iloc[-window - 1]["date"]
    taiex_start = taiex_df[taiex_df["date"] <= start_date]
    if taiex_start.empty:
        return 0.0

    stock_p0 = float(stock_df.iloc[-window - 1]["close"])
    stock_p1 = float(stock_df.iloc[-1]["close"])
    taiex_p0 = float(taiex_start.iloc[-1]["close"])
    taiex_p1 = float(taiex_sub.iloc[-1]["close"])

    if stock_p0 <= 0 or taiex_p0 <= 0:
        return 0.0

    stock_ret = stock_p1 / stock_p0 - 1.0
    taiex_ret = taiex_p1 / taiex_p0 - 1.0
    
    return float(stock_ret - taiex_ret)

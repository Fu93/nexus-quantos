"""
pandas_ta 最小替代模組
=====================
pandas_ta 原始套件已從 PyPI 下架，此模組提供專案所需的核心技術指標。
所有函數簽名與 pandas_ta 原始 API 相容。
"""

import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import pandas as pd
import numpy as np


def ema(close, length=None, **kwargs):
    """Exponential Moving Average"""
    period = length or kwargs.get("period", 20)
    return close.ewm(span=period, adjust=False).mean()


def sma(close, length=None, **kwargs):
    """Simple Moving Average"""
    period = length or kwargs.get("period", 20)
    return close.rolling(window=period, min_periods=1).mean()


def rsi(close, length=14, **kwargs):
    """Relative Strength Index (Wilder's method)"""
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = (-delta).where(delta < 0, 0.0)
    avg_gain = gain.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean()
    rs = avg_gain / avg_loss
    rsi_val = 100.0 - (100.0 / (1.0 + rs))
    return rsi_val


def atr(high, low, close, length=14, **kwargs):
    """Average True Range"""
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean()


def adx(high, low, close, length=14, **kwargs):
    """Average Directional Index — 回傳 DataFrame 與 pandas_ta 相容"""
    plus_dm = high.diff()
    minus_dm = -low.diff()
    plus_dm[plus_dm < 0] = 0
    minus_dm[minus_dm < 0] = 0
    plus_dm[(plus_dm < minus_dm) & (plus_dm > 0)] = 0
    minus_dm[(minus_dm < plus_dm) & (minus_dm > 0)] = 0

    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr_val = tr.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean()
    plus_di = 100 * (plus_dm.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean() / atr_val)
    minus_di = 100 * (minus_dm.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean() / atr_val)

    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx_val = dx.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean()

    result = pd.DataFrame(index=close.index)
    result[f"ADX_{length}"] = adx_val
    result[f"DMP_{length}"] = plus_di
    result[f"DMN_{length}"] = minus_di
    return result


def vwap(high, low, close, volume, **kwargs):
    """Volume Weighted Average Price"""
    typical_price = (high + low + close) / 3
    return (typical_price * volume).cumsum() / volume.cumsum()


def macd(close, fast=12, slow=26, signal=9, **kwargs):
    """MACD"""
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line

    result = pd.DataFrame(index=close.index)
    result["MACD"] = macd_line
    result["MACDs"] = signal_line
    result["MACDh"] = histogram
    return result

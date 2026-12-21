# -*- coding: utf-8 -*-
"""
core/channel_squeeze.py
John Carter's TTM Squeeze Engine (Bollinger Bands vs Keltner Channels)
======================================================================
Identifies explosive volatility breakout cycles:
1. Squeeze On (Compression): Bollinger Bands contract entirely inside Keltner Channels.
   Indicates market volatility is abnormally low and building explosive potential energy.
2. Squeeze Fired (Ignition): Bollinger Bands expand outside Keltner Channels.
   Indicates stored energy release into a trending impulse.
3. Carter Linear Regression Momentum:
   Measures momentum acceleration/deceleration to predict breakout direction.
   Delta = Close - ( (Highest_High_20 + Lowest_Low_20)/2 + SMA_20 ) / 2
   Momentum = Linear Regression of Delta over N bars.

Pure Python standard library implementation (Zero C/C++ dependencies).
"""

import math
from typing import List, Dict, Any, Optional, Tuple


def _calc_sma(series: List[float], period: int) -> List[float]:
    """Calculate Simple Moving Average (SMA)."""
    n = len(series)
    res = [0.0] * n
    if n < period:
        return res
    curr_sum = sum(series[:period])
    res[period - 1] = curr_sum / period
    for i in range(period, n):
        curr_sum += series[i] - series[i - period]
        res[i] = curr_sum / period
    return res


def _calc_ema(series: List[float], period: int) -> List[float]:
    """Calculate Exponential Moving Average (EMA)."""
    n = len(series)
    res = [0.0] * n
    if n < period:
        return res
    k = 2.0 / (period + 1.0)
    sma_seed = sum(series[:period]) / period
    res[period - 1] = sma_seed
    for i in range(period, n):
        res[i] = series[i] * k + res[i - 1] * (1.0 - k)
    return res


def _calc_atr(highs: List[float], lows: List[float], closes: List[float], period: int) -> List[float]:
    """Calculate Average True Range (ATR) with SMA smoothing."""
    n = len(closes)
    tr = [0.0] * n
    if n < 2:
        return tr
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        h, l, prev_c = highs[i], lows[i], closes[i - 1]
        tr[i] = max(h - l, abs(h - prev_c), abs(l - prev_c))
    return _calc_sma(tr, period)


def _calc_linreg_endpoint(y: List[float]) -> float:
    """
    Calculate the endpoint value of the linear regression line for sequence y:
    y_pred = alpha + beta * (N - 1)
    """
    n = len(y)
    if n < 2:
        return y[-1] if y else 0.0
    
    # x = 0, 1, ..., n-1
    sum_x = (n * (n - 1)) / 2.0
    sum_x2 = (n * (n - 1) * (2 * n - 1)) / 6.0
    sum_y = sum(y)
    sum_xy = sum(i * y[i] for i in range(n))
    
    denom = n * sum_x2 - (sum_x ** 2)
    if abs(denom) < 1e-12:
        return sum_y / n
    
    slope = (n * sum_xy - sum_x * sum_y) / denom
    intercept = (sum_y - slope * sum_x) / n
    return intercept + slope * (n - 1)


def detect_ttm_squeeze(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    bb_len: int = 20,
    bb_mult: float = 2.0,
    kc_len: int = 20,
    kc_mult: float = 1.5,
    lookback_mom: int = 20
) -> Dict[str, Any]:
    """
    Detect TTM Squeeze compression and breakout momentum.
    
    Parameters:
        highs, lows, closes: Price sequences (oldest to newest)
        bb_len: Bollinger Bands period (default 20)
        bb_mult: Bollinger Bands standard deviation multiplier (default 2.0)
        kc_len: Keltner Channel period (default 20)
        kc_mult: Keltner Channel ATR multiplier (default 1.5)
        lookback_mom: Carter Linear Regression momentum lookback (default 20)
    
    Returns:
        Dict with squeeze state, momentum direction, compression ratio, and action verdict.
    """
    n = len(closes)
    # 2026-09-29 修復(debug-deep8): 動量需要 max(bb,kc)+lookback_mom 根(線性回歸起點),
    #   舊閘門只擋 max(...)+5 → n∈[25,38] 時 mom_seq 全 0 → 擠壓釋放恆判 FIRED_BEAR
    #   (0 不 >0), 對合法做多課 -4 分並給假空頭警示。閘門對齊動量實際需求。
    min_required = max(bb_len, kc_len) + lookback_mom + 5
    if n < min_required:
        return {
            "is_squeeze": False,
            "squeeze_status": "DATA_INSUFFICIENT",
            "squeeze_bars": 0,
            "compression_ratio": 1.0,
            "momentum": 0.0,
            "prev_momentum": 0.0,
            "momentum_direction": "NEUTRAL",
            "summary": "數據序列長度不足以計算 TTM Squeeze"
        }
    
    # 1. Bollinger Bands
    bb_mid = _calc_sma(closes, bb_len)
    bb_up = [0.0] * n
    bb_lo = [0.0] * n
    bb_width = [0.0] * n
    
    for i in range(bb_len - 1, n):
        sub_c = closes[i - bb_len + 1 : i + 1]
        mean_c = bb_mid[i]
        variance = sum((x - mean_c) ** 2 for x in sub_c) / bb_len
        std = math.sqrt(variance)
        bb_up[i] = mean_c + bb_mult * std
        bb_lo[i] = mean_c - bb_mult * std
        bb_width[i] = bb_up[i] - bb_lo[i]
        
    # 2. Keltner Channels
    kc_mid = _calc_ema(closes, kc_len)
    atr = _calc_atr(highs, lows, closes, kc_len)
    kc_up = [0.0] * n
    kc_lo = [0.0] * n
    kc_width = [0.0] * n
    
    for i in range(kc_len - 1, n):
        kc_up[i] = kc_mid[i] + kc_mult * atr[i]
        kc_lo[i] = kc_mid[i] - kc_mult * atr[i]
        kc_width[i] = kc_up[i] - kc_lo[i]
        
    # 3. Squeeze boolean sequence across history
    squeeze_seq = [False] * n
    for i in range(max(bb_len, kc_len) - 1, n):
        # Bollinger inside Keltner
        if bb_up[i] <= kc_up[i] and bb_lo[i] >= kc_lo[i]:
            squeeze_seq[i] = True
            
    # 4. Carter Momentum Oscillator (Linear Regression of Close - Donchian/SMA Mid)
    delta_seq = [0.0] * n
    for i in range(bb_len - 1, n):
        sub_h = highs[i - bb_len + 1 : i + 1]
        sub_l = lows[i - bb_len + 1 : i + 1]
        donchian_mid = (max(sub_h) + min(sub_l)) / 2.0
        center_price = (donchian_mid + bb_mid[i]) / 2.0
        delta_seq[i] = closes[i] - center_price
        
    mom_seq = [0.0] * n
    try:
        import numpy as np
        N = lookback_mom
        x = np.arange(N, dtype=float)
        x_bar = (N - 1.0) / 2.0
        denom = float(np.sum((x - x_bar) ** 2))
        kernel = 1.0 / N + (x - x_bar) * (N - 1.0 - x_bar) / denom
        # 1D FIR convolution with flipped kernel
        conv_res = np.convolve(delta_seq, kernel[::-1], mode="valid")
        start_idx = N - 1
        mom_seq[start_idx : start_idx + len(conv_res)] = conv_res.tolist()
    except Exception:
        start_mom = max(bb_len, kc_len) + lookback_mom - 1
        for i in range(start_mom, n):
            sub_delta = delta_seq[i - lookback_mom + 1 : i + 1]
            mom_seq[i] = _calc_linreg_endpoint(sub_delta)
        
    # Current bar state
    curr_idx = n - 1
    prev_idx = n - 2
    is_curr_squeeze = squeeze_seq[curr_idx]
    is_prev_squeeze = squeeze_seq[prev_idx]
    
    # Count consecutive squeeze bars up to current
    squeeze_bars = 0
    for k in range(curr_idx, -1, -1):
        if squeeze_seq[k]:
            squeeze_bars += 1
        else:
            break
            
    # Compression ratio: BB Width / KC Width (< 1.0 means inside squeeze)
    curr_bb_w = bb_width[curr_idx]
    curr_kc_w = kc_width[curr_idx]
    comp_ratio = round(curr_bb_w / max(1e-6, curr_kc_w), 3)
    
    curr_mom = round(mom_seq[curr_idx], 3)
    prev_mom = round(mom_seq[prev_idx], 3)
    
    # Momentum Direction
    if curr_mom >= 0:
        if curr_mom >= prev_mom:
            mom_dir = "ACCELERATING_UP"     # Cyan / 正向擴張
        else:
            mom_dir = "DECELERATING_UP"     # Blue / 正向收斂
    else:
        if curr_mom <= prev_mom:
            mom_dir = "ACCELERATING_DOWN"   # Red / 負向擴張
        else:
            mom_dir = "DECELERATING_DOWN"   # Yellow / 負向收斂
            
    # Status Classification
    if is_curr_squeeze:
        squeeze_status = "SQUEEZE_ON"
        if squeeze_bars >= 5:
            summary = f"[強勢] TTM 深度擠壓蓄能中（已持續 {squeeze_bars} 根K線，壓縮比 {comp_ratio:.2f}），巨大單邊波動蓄勢待發！"
        else:
            summary = f"[時間] TTM 通道擠壓形成（第 {squeeze_bars} 根K線，壓縮比 {comp_ratio:.2f}），波動率進入蓄勢週期。"
    elif is_prev_squeeze and not is_curr_squeeze:
        # Fired breakout trigger
        if curr_mom > 0:
            squeeze_status = "FIRED_BULL"
            summary = f"[突破] TTM 擠壓多頭引爆！布林帶突破肯特納通道，動能正向釋放 ({curr_mom:+.2f})，勝率最高噴出點！"
        else:
            squeeze_status = "FIRED_BEAR"
            summary = f"[爆量] TTM 擠壓空頭向下崩解！布林帶向外擴張但動能深陷負值 ({curr_mom:+.2f})，警惕破位下跌！"
    else:
        # Normal open state
        if curr_mom > 0 and mom_dir == "ACCELERATING_UP":
            squeeze_status = "TRENDING_BULL"
            summary = f"[多方] 動量持續向上推升 (動能 {curr_mom:+.2f})，處於健康多頭趨勢。"
        elif curr_mom < 0 and mom_dir == "ACCELERATING_DOWN":
            squeeze_status = "TRENDING_BEAR"
            summary = f"[空方] 動量持續向下探底 (動能 {curr_mom:+.2f})，處於偏弱空頭走勢。"
        else:
            squeeze_status = "NORMAL"
            summary = f"常態波動無擠壓 (壓縮比 {comp_ratio:.2f}，動能 {curr_mom:+.2f})。"

    return {
        "is_squeeze": is_curr_squeeze,
        "squeeze_status": squeeze_status,
        "squeeze_bars": squeeze_bars,
        "compression_ratio": comp_ratio,
        "momentum": curr_mom,
        "prev_momentum": prev_mom,
        "momentum_direction": mom_dir,
        "bb_upper": round(bb_up[curr_idx], 2),
        "bb_lower": round(bb_lo[curr_idx], 2),
        "kc_upper": round(kc_up[curr_idx], 2),
        "kc_lower": round(kc_lo[curr_idx], 2),
        "summary": summary
    }

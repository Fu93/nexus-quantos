"""
技術指標模組
負責計算各種技術指標和技術面篩選
"""

import logging

import numpy as np
import pandas as pd
from pipelines import ta_compat as ta

logger = logging.getLogger(__name__)

# 技術過濾門檻
ATR_SPIKE_THRESHOLD = 2.0
PRICE_RANGE_WINDOW = 60
VOL_CLUSTER_HIGH_PCT = 80
VOL_CLUSTER_LOW_PCT = 20

# ATR 百分位滾動窗口參數
ATR_PCT_WINDOW = 250
ATR_PCT_MIN_PERIODS = 60

# 投票系統動能確認分門檻與權重
VOTE_RSI_OVERSOLD = 30.0
VOTE_RSI_OVERBOUGHT = 70.0
VOTE_RSI_NEUTRAL = 50.0

VOTE_SCORE_STRONG_BULL = 2
VOTE_SCORE_MILD_BULL = 1
VOTE_SCORE_MILD_BEAR = -1
VOTE_SCORE_STRONG_BEAR = -2


def _rolling_percentile(data_series, window=ATR_PCT_WINDOW, min_periods=ATR_PCT_MIN_PERIODS):
    """
    向量化計算資料在滾動窗口內的百分位（0-100）。
    支援滾動分位數動態閾值，避免絕對數值造成的過擬合。
    使用中點經驗分位數排名 (less + 0.5 * equal) / non_nan，以窗口內實際有效非 NaN 樣本數為分母。
    """
    data = np.asarray(data_series, dtype=float)
    n = len(data)
    if n == 0:
        return np.empty(0, dtype=float)

    from numpy.lib.stride_tricks import sliding_window_view

    pad = window - 1
    padded = np.concatenate([np.full(pad, np.nan), data])
    views = sliding_window_view(padded, window)  # shape (n, window)
    current = views[:, -1]
    curr_is_nan = np.isnan(current)

    less = np.nansum(views < current[:, None], axis=1)
    equal = np.nansum(views == current[:, None], axis=1)
    non_nan = np.sum(~np.isnan(views), axis=1)
    valid = (non_nan >= min_periods) & (~curr_is_nan) & (non_nan > 0)
    return np.where(valid, (less + 0.5 * equal) / np.maximum(non_nan, 1) * 100.0, np.nan)


def calc_indicators(df, last_row_only: bool = False):
    """
    計算技術指標
    
    Args:
        df: 股價 DataFrame，需包含 date, close, max, min 欄位
        last_row_only: 是否僅計算最後一列的 Lorentzian 預測（優化實盤速度）
    
    Returns:
        DataFrame: 加入技術指標的 DataFrame
    """
    df = df.sort_values("date").reset_index(drop=True)
    close = df["close"]
    high = df["high"] if "high" in df.columns else df.get("max")
    low = df["low"] if "low" in df.columns else df.get("min")
    
    # 移動平均線
    df["ema9"] = ta.ema(close, 9)
    df["ema21"] = ta.ema(close, 21)
    df["ema50"] = ta.ema(close, 50)
    
    # RSI
    df["rsi"] = ta.rsi(close, 14)
    
    # ADX
    adx_df = ta.adx(high, low, close, 14)
    df["adx"] = adx_df["ADX_14"] if adx_df is not None else np.nan
    
    # ATR
    df["atr"] = ta.atr(high, low, close, 14)
    df["atr_ma20"] = ta.sma(df["atr"], 20)
    df["atr_spike_ratio"] = df["atr"] / df["atr_ma20"].replace(0, np.nan)
    
    # VWAP
    volume_col = None
    for cand in ["Trading_Volume", "volume", "Volume"]:
        if cand in df.columns:
            volume_col = cand
            break
    
    if volume_col is not None:
        typical = (high + low + close) / 3
        tp_vol = typical * df[volume_col]
        vol_roll = df[volume_col].rolling(20).sum()
        df["vwap20"] = tp_vol.rolling(20).sum() / vol_roll.replace(0, np.nan)
        df["vwap_dev_pct"] = (close - df["vwap20"]) / df["vwap20"] * 100
        dev_std = df["vwap_dev_pct"].rolling(60, min_periods=20).std()
        df["vwap_z"] = df["vwap_dev_pct"] / dev_std.replace(0, np.nan)
    else:
        df["vwap_z"] = np.nan
    
    # ATR 百分位（向量化，取代緩慢的 rolling.apply）
    df["atr_percentile"] = _rolling_percentile(df["atr"])

    # 支援動態閾值，增加 RSI 滾動分位數
    if "rsi" in df.columns:
        df["rsi_percentile"] = _rolling_percentile(df["rsi"], window=120, min_periods=30)
    
    # —— 羅倫茲分類法特徵與預測 ——
    tp = (high + low + close) / 3.0
    tp_sma = tp.rolling(20).mean()
    
    # 向量化滾動平均偏差計算（比 rolling.apply 快 100 倍以上）
    from numpy.lib.stride_tricks import sliding_window_view
    tp_val = tp.values
    pad = 19
    padded = np.concatenate([np.full(pad, np.nan), tp_val])
    views = sliding_window_view(padded, 20)
    tp_sma_val = tp_sma.values
    md_val = np.mean(np.abs(views - tp_sma_val[:, None]), axis=1)
    
    df["cci"] = (tp - tp_sma) / (0.015 * pd.Series(md_val, index=df.index).replace(0, np.nan))
    df["ema_bias"] = (df["ema9"] - df["ema21"]) / close.replace(0, np.nan)
    
    # —— SuperTrend & Heikin Ashi (TradingView 經典指標) ——
    try:
        from taiwan_strategy.factors.tradingview_indicators import supertrend, heikin_ashi
        st_df = supertrend(df, period=10, multiplier=3.0)
        if not st_df.empty:
            df["supertrend_dir"] = st_df["supertrend_dir"]
        else:
            df["supertrend_dir"] = 1
            
        ha_df = heikin_ashi(df)
        if not ha_df.empty:
            df["ha_trend"] = ha_df["ha_trend"]
        else:
            df["ha_trend"] = 1
    except Exception:
        df["supertrend_dir"] = 1
        df["ha_trend"] = 1
        
    try:
        from taiwan_strategy.ml.lorentzian import calculate_lorentzian_prediction
        df["lorentzian_pred"] = calculate_lorentzian_prediction(df, last_row_only=last_row_only)
    except Exception as e:
        df["lorentzian_pred"] = 0.0
        
    return df


def technical_prescreen(df, regime="sideway", feature_flags=None):
    """
    技術面初篩
    
    Args:
        df: 帶有技術指標的 DataFrame
        regime: 市場環境 ("bull", "sideway", "bear")
        feature_flags: 功能開關字典
    
    Returns:
        bool: 是否通過技術初篩
    """
    if df is None or len(df) < 60:
        return False
    
    latest = df.iloc[-1]
    
    # 檢查必要指標是否存在
    if pd.isna(latest.get("ema9")) or pd.isna(latest.get("ema21")) or \
       pd.isna(latest.get("rsi")) or pd.isna(latest.get("adx")):
        return False
    
    # ATR 突波過濾
    if feature_flags and feature_flags.get("atr_spike_filter", True):
        spike = latest.get("atr_spike_ratio")
        if pd.notna(spike) and spike > ATR_SPIKE_THRESHOLD:
            return False
    
    # RSI 範圍（根據市場環境調整）
    if regime == "bull":
        rsi_lo, rsi_hi = (35, 75)
    elif regime == "bear":
        rsi_lo, rsi_hi = (25, 65)
    else:  # sideway
        rsi_lo, rsi_hi = (42, 68)
    
    # 判斷多空頭排列
    bullish = latest["ema9"] > latest["ema21"] and rsi_lo < latest["rsi"] < rsi_hi
    bearish = latest["ema9"] < latest["ema21"] and rsi_lo < latest["rsi"] < rsi_hi
    trending = latest["adx"] > 20
    
    return (bullish or bearish) and trending


def get_weekly_trend(daily_df, feature_flags=None):
    """
    判斷週線趨勢
    
    Args:
        daily_df: 日線 DataFrame
        feature_flags: 功能開關字典
    
    Returns:
        str: "up", "down", 或 "neutral"
    """
    if feature_flags and not feature_flags.get("weekly_trend_filter", True):
        return "neutral"
    
    if daily_df is None or len(daily_df) < 400:
        return "neutral"
    
    try:
        df = daily_df.copy()
        df = df.set_index(pd.to_datetime(df["date"]))
        weekly_close = df["close"].resample("W").last().dropna()
        
        if len(weekly_close) < 60:
            return "neutral"
        
        ema21_w = ta.ema(weekly_close, 21)
        ema55_w = ta.ema(weekly_close, 55)
        
        if pd.isna(ema21_w.iloc[-1]) or pd.isna(ema55_w.iloc[-1]):
            return "neutral"
        
        return "up" if ema21_w.iloc[-1] > ema55_w.iloc[-1] else "down"
    except Exception as e:
        # 2026-10-18 (靜默失敗可觀測化): 週線趨勢仍回 neutral (下游安全中性)，
        #   但「計算失敗」與「EMA 真的糾結」過去無法區分，現在留下原因與樣本長度。
        logger.warning(
            "get_weekly_trend CALC_FAILED rows=%s error=%s: %s",
            (len(daily_df) if daily_df is not None else None), type(e).__name__, e
        )
        return "neutral"


def get_price_range_position(df, window=PRICE_RANGE_WINDOW, feature_flags=None):
    """
    計算價格區間位置
    
    Args:
        df: 股價 DataFrame
        window: 計算窗口
        feature_flags: 功能開關字典
    
    Returns:
        float: 價格位置百分比 (0-100)，或 None
    """
    if feature_flags and not feature_flags.get("price_range_overlay", True):
        return None
    
    if df is None or len(df) < window:
        return None
    
    recent = df.tail(window)
    hi, lo = recent["max"].max(), recent["min"].min()
    
    if pd.isna(hi) or pd.isna(lo) or hi == lo:
        return None
    
    close = df.iloc[-1]["close"]
    return round(float((close - lo) / (hi - lo) * 100), 1)


def get_volatility_cluster_offset(atr_percentile, feature_flags=None):
    """
    根據波動率叢集調整信心
    
    Args:
        atr_percentile: ATR 百分位
        feature_flags: 功能開關字典
    
    Returns:
        float: 信心調整值
    """
    if feature_flags and not feature_flags.get("volatility_cluster_adjustment", True):
        return 0.0
    
    if atr_percentile is None or pd.isna(atr_percentile):
        return 0.0
    
    if atr_percentile >= VOL_CLUSTER_HIGH_PCT:
        return 0.5
    if atr_percentile <= VOL_CLUSTER_LOW_PCT:
        return -0.3
    
    return 0.0


def compute_sector_rotation(candidates, industry_map, feature_flags=None):
    """
    計算產業輪動排名
    
    Args:
        candidates: 候選股票字典 {stock_id: (name, df)}
        industry_map: 產業對應字典 {stock_id: industry}
        feature_flags: 功能開關字典
    
    Returns:
        dict: 產業輪動排名 {industry: {alpha_20d_pct, alpha_60d_pct}}
    """
    if feature_flags and not feature_flags.get("sector_rotation", True):
        return {}
    
    if len(candidates) < 10:
        return {}
    
    rows = []
    for sid, (name, df) in candidates.items():
        if len(df) < 61:
            continue
        industry = industry_map.get(sid, "未分類")
        ret20 = (df["close"].iloc[-1] / df["close"].iloc[-21] - 1) * 100 if len(df) >= 21 else np.nan
        ret60 = (df["close"].iloc[-1] / df["close"].iloc[-61] - 1) * 100 if len(df) >= 61 else np.nan
        rows.append({"industry": industry, "ret20": ret20, "ret60": ret60})
    
    if not rows:
        return {}
    
    sector_df = pd.DataFrame(rows).dropna()
    if sector_df["industry"].nunique() < 3:
        return {}
    
    agg = sector_df.groupby("industry")[["ret20", "ret60"]].median()
    result = {}
    
    for col, key in [("ret20", "alpha_20d_pct"), ("ret60", "alpha_60d_pct")]:
        ranks = agg[col].rank(pct=True) * 100
        for industry, pct in ranks.items():
            result.setdefault(industry, {})[key] = round(float(pct), 1)
    
    return result


def sector_rotation_adjustment(industry, sector_ranks):
    """
    根據產業輪動調整信心
    
    Args:
        industry: 產業名稱
        sector_ranks: 產業輪動排名
    
    Returns:
        tuple: (信心調整, 基本面調整)
    """
    if not sector_ranks or industry not in sector_ranks:
        return 0, 0
    
    pct = sector_ranks[industry].get("alpha_60d_pct")
    if pct is None:
        return 0, 0
    
    if pct >= 80:
        return 3, 5
    if pct <= 20:
        return -3, 0

    return 0, 0


# =============================================================================
#  SSOT 純 Python 標準技術指標庫 (Pure Python Standard Technical Indicators)
#  零外部依賴 (Zero Dependency)，統一收攏全庫經典與進階技術指標算法。
# =============================================================================
import statistics as _statistics
from typing import List, Optional, Tuple, Dict, Any, Iterable


def clean_series(vals: Iterable[Any]) -> List[Any]:
    """向前填充 (Forward Fill) 缺失的 None 值。若開頭為 None 則保持。"""
    out = []
    prev = None
    for x in vals:
        if x is None:
            out.append(prev)
        else:
            out.append(x)
            prev = x
    return out


def sma_series(vals: List[float], p: int) -> List[Optional[float]]:
    """簡單移動平均線 (SMA)。不足 p 根回傳全 None，前 p-1 根為 None。"""
    n = len(vals)
    if n < p or p <= 0:
        return [None] * n
    return [None] * (p - 1) + [sum(vals[i - p + 1 : i + 1]) / p for i in range(p - 1, n)]


def ema_series(vals: List[float], p: int) -> List[float]:
    """指數移動平均線 (EMA)。首個非空值為種子，平滑係數 k = 2 / (p + 1)。"""
    if not vals:
        return []
    k = 2.0 / (p + 1.0)
    out = []
    prev = None
    for v in vals:
        if v is None:
            out.append(prev if prev is not None else 0.0)
            continue
        prev = v if prev is None else (v * k + prev * (1.0 - k))
        out.append(prev)
    return out


def rsi_series(closes: List[float], p: int = 14) -> List[Optional[float]]:
    """
    Wilder RSI。回傳與輸入等長序列，out[i] 對齊 closes[0..i] (無前視偏差)。
    若全序列平坦無波動，慣例收斂回傳中性 50.0。
    """
    n = len(closes)
    if n <= p or p <= 0:
        return [None] * n

    g = []
    ls = []
    for i in range(1, n):
        c_curr = closes[i] or 0.0
        c_prev = closes[i - 1] or 0.0
        ch = c_curr - c_prev
        g.append(max(ch, 0.0))
        ls.append(max(-ch, 0.0))

    if len(g) < p:
        return [None] * n

    def _rsi_val(ag, al):
        if ag == 0.0 and al == 0.0:
            return 50.0
        if al == 0.0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + ag / al)

    ag = sum(g[:p]) / p
    al = sum(ls[:p]) / p
    out = [None] * n
    out[p] = _rsi_val(ag, al)
    for i in range(p, len(g)):
        ag = (ag * (p - 1.0) + g[i]) / p
        al = (al * (p - 1.0) + ls[i]) / p
        out[i + 1] = _rsi_val(ag, al)
    return out


def kdj_series(h: List[float], l: List[float], c: List[float], n: int = 9) -> Tuple[List[float], List[float], List[float]]:
    """標準 KDJ 指標 (2/3, 1/3 平滑)。回傳 (K, D, J)。"""
    K_arr = []
    D_arr = []
    J_arr = []
    k_val = 50.0
    d_val = 50.0
    length = len(c)
    for i in range(length):
        if i >= n - 1:
            sub_h = [x for x in h[i - n + 1 : i + 1] if x is not None]
            sub_l = [x for x in l[i - n + 1 : i + 1] if x is not None]
            hh = max(sub_h) if sub_h else c[i]
            ll = min(sub_l) if sub_l else c[i]
            rsv = 50.0 if hh == ll else ((c[i] - ll) / (hh - ll) * 100.0)
            k_val = (2.0 / 3.0) * k_val + (1.0 / 3.0) * rsv
            d_val = (2.0 / 3.0) * d_val + (1.0 / 3.0) * k_val
            j_val = 3.0 * k_val - 2.0 * d_val
        else:
            j_val = 3.0 * k_val - 2.0 * d_val
        K_arr.append(k_val)
        D_arr.append(d_val)
        J_arr.append(j_val)
    return K_arr, D_arr, J_arr


def bollinger_series(c: List[float], p: int = 20, m: float = 2.0) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """布林通道 (Bollinger Bands)。使用母體標準差 pstdev。回傳 (mid, up, lo)。"""
    mid = []
    up = []
    lo = []
    n = len(c)
    for i in range(n):
        if i >= p - 1:
            w = [x for x in c[i - p + 1 : i + 1] if x is not None]
            if len(w) == p:
                md = sum(w) / p
                sd = _statistics.pstdev(w)
                mid.append(md)
                up.append(md + m * sd)
                lo.append(md - m * sd)
            else:
                mid.append(None); up.append(None); lo.append(None)
        else:
            mid.append(None); up.append(None); lo.append(None)
    return mid, up, lo


def macd_series(c: List[float], fast: int = 12, slow: int = 26, sig: int = 9) -> Tuple[List[float], List[float], List[float]]:
    """標準 MACD 雙倍柱 (台灣市場慣例: hist = 2 * (dif - dea))。回傳 (dif, dea, hist)。"""
    ef = ema_series(c, fast)
    es = ema_series(c, slow)
    dif = [a - b for a, b in zip(ef, es)]
    dea = ema_series(dif, sig)
    hist = [2.0 * (a - b) for a, b in zip(dif, dea)]
    return dif, dea, hist


def adx_series(h: List[float], l: List[float], c: List[float], p: int = 14) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """標準 ADX 與方向指標 (+DI, -DI)。回傳 (adx_out, pdi, ndi)。"""
    n = len(c)
    tr = [None] * n
    pdm = [None] * n
    ndm = [None] * n
    for i in range(1, n):
        hi = h[i] if h[i] is not None else 0.0
        li = l[i] if l[i] is not None else 0.0
        ci_prev = c[i - 1] if c[i - 1] is not None else 0.0
        hi_prev = h[i - 1] if h[i - 1] is not None else 0.0
        li_prev = l[i - 1] if l[i - 1] is not None else 0.0

        hl = hi - li
        hpc = abs(hi - ci_prev)
        lpc = abs(li - ci_prev)
        tr[i] = max(hl, hpc, lpc)

        up = hi - hi_prev
        dn = li_prev - li
        pdm[i] = up if (up > dn and up > 0.0) else 0.0
        ndm[i] = dn if (dn > up and dn > 0.0) else 0.0

    def _wilder(vals, period):
        out = [None] * n
        sub = [x for x in vals[1 : period + 1] if x is not None]
        if len(sub) == period:
            seed = sum(sub) / period
            out[period] = seed
            for j in range(period + 1, n):
                if out[j - 1] is not None and vals[j] is not None:
                    out[j] = (out[j - 1] * (period - 1.0) + vals[j]) / period
        return out

    atr_vals = _wilder(tr, p)
    pdi_s = _wilder(pdm, p)
    ndi_s = _wilder(ndm, p)

    pdi = [None] * n
    ndi = [None] * n
    dx = [None] * n
    adx_out = [None] * n

    for i in range(p, n):
        a_i = atr_vals[i]
        p_i = pdi_s[i]
        n_i = ndi_s[i]
        if a_i and a_i > 0:
            pdi[i] = 100.0 * p_i / a_i if p_i is not None else 0.0
            ndi[i] = 100.0 * n_i / a_i if n_i is not None else 0.0
            den = pdi[i] + ndi[i]
            dx[i] = 100.0 * abs(pdi[i] - ndi[i]) / den if den > 0 else 0.0

    if n >= 2 * p and dx[p] is not None:
        sub_dx = [x for x in dx[p : p + p] if x is not None]
        if len(sub_dx) == p:
            adx_out[2 * p - 1] = sum(sub_dx) / p
            for i in range(2 * p, n):
                if adx_out[i - 1] is not None and dx[i] is not None:
                    adx_out[i] = (adx_out[i - 1] * (p - 1.0) + dx[i]) / p

    return adx_out, pdi, ndi


def obv_series(c: List[float], v: List[Optional[float]]) -> List[float]:
    """標準能量潮累加序列 (OBV)。"""
    n = len(c)
    out = [0.0] * n
    for i in range(1, n):
        ci = c[i] or 0.0
        ci_prev = c[i - 1] or 0.0
        vi = float(v[i] or 0.0)
        if ci > ci_prev:
            out[i] = out[i - 1] + vi
        elif ci < ci_prev:
            out[i] = out[i - 1] - vi
        else:
            out[i] = out[i - 1]
    return out


def vote_system_analysis(
    c: List[float],
    h: List[float],
    l: List[float],
    v: List[float],
    dif: List[float],
    dea: List[float],
    hist: List[float]
) -> Dict[str, Any]:
    """台股三維技術面投票系統分析 (趨勢 + 動能確認 + 量價)。"""
    ma5 = sma_series(c, 5)[-1]
    ma20 = sma_series(c, 20)[-1]
    ma60 = sma_series(c, 60)[-1] if len(c) >= 60 else None

    # 1. 趨勢分
    trend = 0
    if ma5 is not None and ma20 is not None:
        trend += 1 if ma5 > ma20 else -1
    if ma60 is not None:
        trend += 1 if c[-1] > ma60 else -1
    if dif and dea:
        trend += 1 if dif[-1] > dea[-1] else -1

    # 2. 動能確認分 (布林帶 + RSI)
    mid, up, lo = bollinger_series(c)
    r_list = rsi_series(c)
    r = r_list[-1] if r_list else VOTE_RSI_NEUTRAL
    r = r if r is not None else VOTE_RSI_NEUTRAL

    # 動能確認分 (布林帶 + RSI): 突破上軌或超買確認強動能 (+2)，中線上偏多 (+1)，中線下偏空 (-1)，跌破下軌或超賣確認弱動能 (-2)
    mean = 0
    if lo[-1] is not None and (c[-1] <= lo[-1] or r <= VOTE_RSI_OVERSOLD):
        mean = VOTE_SCORE_STRONG_BEAR
    elif up[-1] is not None and (c[-1] >= up[-1] or r >= VOTE_RSI_OVERBOUGHT):
        mean = VOTE_SCORE_STRONG_BULL
    elif r >= VOTE_RSI_NEUTRAL:
        mean = VOTE_SCORE_MILD_BULL
    else:
        mean = VOTE_SCORE_MILD_BEAR

    # 3. 量價分 (OBV 動能)
    ob = obv_series(c, v)
    obv_ma = sma_series(ob, 10)
    vol = 0
    if obv_ma[-1] is not None:
        vol += 1 if ob[-1] > obv_ma[-1] else -1
    if len(v) > 1 and v[-1] is not None and v[-2] is not None:
        if v[-1] > v[-2] and c[-1] > c[-2]:
            vol += 1
        elif v[-1] > v[-2] and c[-1] < c[-2]:
            vol -= 1

    total = trend + mean + vol
    if total >= 2:
        sig = "買進(偏多)"
    elif total <= -2:
        sig = "賣出(偏空)"
    else:
        sig = "觀望"

    return {"trend": trend, "mean": mean, "vol": vol, "total": total, "signal": sig}


def atr_series(h: List[float], l: List[float], c: List[float], p: int = 14) -> List[Optional[float]]:
    """真實波幅 (ATR): TR = max(H-L, |H-pC|, |L-pC|)，Wilder 平滑。"""
    n = len(c)
    tr = [None] * n
    out = [None] * n
    for i in range(1, n):
        hi = h[i] if h[i] is not None else 0.0
        li = l[i] if l[i] is not None else 0.0
        ci_prev = c[i - 1] if c[i - 1] is not None else 0.0
        tr[i] = max(hi - li, abs(hi - ci_prev), abs(li - ci_prev))
    if n <= p:
        return out
    seed = sum(x for x in tr[1 : p + 1] if x is not None) / p
    out[p] = seed
    for i in range(p + 1, n):
        if out[i - 1] is not None and tr[i] is not None:
            out[i] = (out[i - 1] * (p - 1.0) + tr[i]) / p
    return out


def vwap_series(h: List[float], l: List[float], c: List[float], v: List[float]) -> List[Optional[float]]:
    """累積成交量加權均價 (VWAP, 從 index 0 起算)。"""
    out = []
    tp_sum = 0.0
    vol_sum = 0.0
    for hi, li, ci, vi in zip(h, l, c, v):
        tp = ((hi or 0.0) + (li or 0.0) + (ci or 0.0)) / 3.0
        vv = float(vi or 0.0)
        tp_sum += tp * vv
        vol_sum += vv
        out.append(tp_sum / vol_sum if vol_sum > 0 else None)
    return out


def rolling_vwap_series(h: List[float], l: List[float], c: List[float], v: List[float], period: int = 20) -> List[Optional[float]]:
    """滾動窗口 VWAP: cumsum(TP*vol, window) / cumsum(vol, window)。"""
    out = [None] * len(c)
    tp_buf = []
    v_buf = []
    for i in range(len(c)):
        tp = ((h[i] or 0.0) + (l[i] or 0.0) + (c[i] or 0.0)) / 3.0
        vv = float(v[i] or 0.0)
        tp_buf.append(tp * vv)
        v_buf.append(vv)
        if len(tp_buf) > period:
            tp_buf.pop(0)
            v_buf.pop(0)
        sv = sum(v_buf)
        out[i] = sum(tp_buf) / sv if sv > 0 else None
    return out


def atr_pct_series(h: List[float], l: List[float], c: List[float], p: int = 14) -> List[Optional[float]]:
    """ATR 佔價格百分比 (ATR%)。"""
    a = atr_series(h, l, c, p)
    return [(a[i] / c[i] * 100.0) if (a[i] is not None and c[i] and c[i] > 0) else None for i in range(len(c))]


def mfi_series(h: List[float], l: List[float], c: List[float], v: List[float], p: int = 14) -> List[Optional[float]]:
    """資金流量指標 (Money Flow Index)。"""
    n = len(c)
    out = [None] * n
    if n <= p:
        return out
    mf = []
    for i in range(n):
        tp = ((h[i] or 0.0) + (l[i] or 0.0) + (c[i] or 0.0)) / 3.0
        mf.append(tp * float(v[i] or 0.0))
    pos = []
    neg = []
    for i in range(1, n):
        if mf[i] > mf[i - 1]:
            pos.append(mf[i])
            neg.append(0.0)
        elif mf[i] < mf[i - 1]:
            neg.append(mf[i])
            pos.append(0.0)
        else:
            pos.append(0.0)
            neg.append(0.0)
    for i in range(p, n):
        ps = sum(pos[i - p : i])
        ns = sum(neg[i - p : i])
        out[i] = 100.0 if ns == 0 else (100.0 - 100.0 / (1.0 + ps / ns) if ns else 50.0)
    return out


def cmf_series(h: List[float], l: List[float], c: List[float], v: List[float], p: int = 20) -> List[Optional[float]]:
    """蔡金資金流 (Chaikin Money Flow, CMF)。"""
    n = len(c)
    out = [None] * n
    for i in range(n - 1, -1, -1):
        if i < p - 1:
            continue
        mfv = 0.0
        vol = 0.0
        for j in range(i - p + 1, i + 1):
            hi = h[j] or 0.0
            li = l[j] or 0.0
            ci = c[j] or 0.0
            rng = hi - li
            if rng == 0.0:
                continue
            mlt = ((ci - li) - (hi - ci)) / rng
            vv = float(v[j] or 0.0)
            mfv += mlt * vv
            vol += vv
        out[i] = (mfv / vol) if vol > 0 else 0.0
    return out


def ad_line_series(h: List[float], l: List[float], c: List[float], v: List[float]) -> List[float]:
    """累積/派發線 (Accumulation/Distribution Line)。"""
    n = len(c)
    out = [0.0] * n
    for i in range(n):
        hi = h[i] or 0.0
        li = l[i] or 0.0
        ci = c[i] or 0.0
        rng = hi - li
        if rng == 0.0:
            mfv = 0.0
        else:
            mfv = ((ci - li) - (hi - ci)) / rng * float(v[i] or 0.0)
        out[i] = out[i - 1] + mfv if i > 0 else mfv
    return out


def chaikin_osc_series(h: List[float], l: List[float], c: List[float], v: List[float], fast: int = 3, slow: int = 10) -> List[float]:
    """蔡金振盪器 (Chaikin Oscillator): EMA(AD, fast) - EMA(AD, slow)。"""
    ad_vals = ad_line_series(h, l, c, v)
    ef = ema_series(ad_vals, fast)
    es = ema_series(ad_vals, slow)
    return [a - b for a, b in zip(ef, es)]


def stoch_rsi_series(c: List[float], p: int = 14, k: int = 3, d: int = 3) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """隨機 RSI (Stochastic RSI)。回傳 (K, D, J)。"""
    n = len(c)
    g = []
    ls = []
    for i in range(1, n):
        ci = c[i] or 0.0
        cip = c[i - 1] or 0.0
        ch = ci - cip
        g.append(max(ch, 0.0))
        ls.append(max(-ch, 0.0))
    if len(g) < p:
        return [None] * n, [None] * n, [None] * n
    ag = sum(g[:p]) / p
    al = sum(ls[:p]) / p
    rsi_vals = [None] * (p + 1)
    for i in range(p, len(g)):
        ag = (ag * (p - 1.0) + g[i]) / p
        al = (al * (p - 1.0) + ls[i]) / p
        rsi_vals.append(100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al))
    while len(rsi_vals) < n:
        rsi_vals.append(None)
    rsi_vals = rsi_vals[:n]

    stoch = [None] * n
    for i in range(p - 1, n):
        if rsi_vals[i] is None:
            continue
        window = [x for x in rsi_vals[i - p + 1 : i + 1] if x is not None]
        if not window:
            continue
        hi = max(window)
        lo = min(window)
        stoch[i] = 50.0 if hi == lo else (rsi_vals[i] - lo) / (hi - lo) * 100.0

    K_arr = [None] * n
    D_arr = [None] * n
    J_arr = [None] * n
    kk = 50.0
    dd = 50.0
    for i in range(n):
        if stoch[i] is not None:
            kk = (kk * (k - 1.0) + stoch[i]) / k
            dd = (dd * (d - 1.0) + kk) / d
            K_arr[i] = kk
            D_arr[i] = dd
            J_arr[i] = 3.0 * kk - 2.0 * dd
    return K_arr, D_arr, J_arr


def williams_r_series(h: List[float], l: List[float], c: List[float], p: int = 14) -> List[Optional[float]]:
    """威廉指標 (Williams %R): -100 ~ 0。"""
    n = len(c)
    out = [None] * n
    for i in range(p - 1, n):
        sub_h = [x for x in h[i - p + 1 : i + 1] if x is not None]
        sub_l = [x for x in l[i - p + 1 : i + 1] if x is not None]
        hh = max(sub_h) if sub_h else (c[i] or 0.0)
        ll = min(sub_l) if sub_l else (c[i] or 0.0)
        ci = c[i] or 0.0
        out[i] = -100.0 * ((hh - ci) / (hh - ll)) if hh != ll else -50.0
    return out


def cci_series(h: List[float], l: List[float], c: List[float], p: int = 20) -> List[Optional[float]]:
    """順勢指標 (Commodity Channel Index, CCI)。"""
    n = len(c)
    out = [None] * n
    tp = [((h[i] or 0.0) + (l[i] or 0.0) + (c[i] or 0.0)) / 3.0 for i in range(n)]
    for i in range(p - 1, n):
        w = tp[i - p + 1 : i + 1]
        ma = sum(w) / p
        md = sum(abs(x - ma) for x in w) / p
        out[i] = (tp[i] - ma) / (0.015 * md) if md > 0 else 0.0
    return out


def sar_series(h: List[float], l: List[float], c: List[float], af_step: float = 0.02, af_max: float = 0.2) -> List[Optional[float]]:
    """拋物線轉向系統 (Parabolic SAR)。"""
    n = len(c)
    out = [None] * n
    if n < 2:
        return out
    c0 = c[0] or 0.0
    c1 = c[1] or 0.0
    bull = c1 >= c0
    if bull:
        sar = l[0] or 0.0
        ep = h[0] or 0.0
        af = af_step
    else:
        sar = h[0] or 0.0
        ep = l[0] or 0.0
        af = af_step
    for i in range(1, n):
        prev_bull = bull
        hi = h[i] or 0.0
        li = l[i] or 0.0
        ci = c[i] or 0.0
        li_1 = l[i - 1] or 0.0
        li_2 = l[max(0, i - 2)] or 0.0
        hi_1 = h[i - 1] or 0.0
        hi_2 = h[max(0, i - 2)] or 0.0

        if prev_bull:
            sar = min(sar, li_1, li_2)
            if ci < sar:
                bull = False
                sar = ep
                ep = li
                af = af_step
            else:
                if hi > ep:
                    ep = hi
                    af = min(af + af_step, af_max)
                sar = sar + af * (ep - sar)
        else:
            sar = max(sar, hi_1, hi_2)
            if ci > sar:
                bull = True
                sar = ep
                ep = hi
                af = af_step
            else:
                if li < ep:
                    ep = li
                    af = min(af + af_step, af_max)
                sar = sar + af * (ep - sar)
        out[i] = sar
    return out


def ichimoku_series(
    h: List[float],
    l: List[float],
    c: List[float],
    tenkan: int = 9,
    kijun: int = 26,
    senkou_b: int = 52
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """一目均衡表 (Ichimoku Kinko Hyo)。回傳 (tenkan, kijun, senkouA, senkouB, chikou)。"""
    n = len(c)
    ten = [None] * n
    kij = [None] * n
    for i in range(n):
        if i >= tenkan - 1:
            sub_h = [x for x in h[i - tenkan + 1 : i + 1] if x is not None]
            sub_l = [x for x in l[i - tenkan + 1 : i + 1] if x is not None]
            if sub_h and sub_l:
                ten[i] = (max(sub_h) + min(sub_l)) / 2.0
        if i >= kijun - 1:
            sub_h = [x for x in h[i - kijun + 1 : i + 1] if x is not None]
            sub_l = [x for x in l[i - kijun + 1 : i + 1] if x is not None]
            if sub_h and sub_l:
                kij[i] = (max(sub_h) + min(sub_l)) / 2.0

    senA = [None] * n
    senB = [None] * n
    for i in range(kijun - 1, n):
        a = (ten[i] + kij[i]) / 2.0 if ten[i] is not None and kij[i] is not None else None
        if a is not None and i + kijun < n:
            senA[i + kijun] = a
        if i >= senkou_b - 1:
            sub_h = [x for x in h[i - senkou_b + 1 : i + 1] if x is not None]
            sub_l = [x for x in l[i - senkou_b + 1 : i + 1] if x is not None]
            if sub_h and sub_l:
                b = (max(sub_h) + min(sub_l)) / 2.0
                if i + kijun < n:
                    senB[i + kijun] = b

    chikou = [None] * n
    for i in range(n):
        idx = i - kijun
        chikou[i] = c[idx] if idx >= 0 else None

    return ten, kij, senA, senB, chikou


def all_advanced_dict(h: List[float], l: List[float], c: List[float], o: List[float], v: List[float]) -> Dict[str, Any]:
    """批次計算所有進階技術指標總成字典。"""
    atr = atr_series(h, l, c)
    atr_p = atr_pct_series(h, l, c)
    vwap = vwap_series(h, l, c, v)
    mfi = mfi_series(h, l, c, v)
    cmf = cmf_series(h, l, c, v)
    stK, stD, stJ = stoch_rsi_series(c)
    wr = williams_r_series(h, l, c)
    cci = cci_series(h, l, c)
    sar = sar_series(h, l, c)
    ten, kij, senA, senB, _ = ichimoku_series(h, l, c)
    ad_line = ad_line_series(h, l, c, v)
    cho = chaikin_osc_series(h, l, c, v)

    def _last(lst):
        for x in reversed(lst):
            if x is not None:
                return x
        return None

    return {
        "ATR": _last(atr), "ATR_pct": _last(atr_p), "VWAP": _last(vwap),
        "MFI": _last(mfi), "CMF": _last(cmf),
        "StochRSI_K": _last(stK), "StochRSI_D": _last(stD),
        "WilliamsR": _last(wr), "CCI": _last(cci), "SAR": _last(sar),
        "Ichimoku_tenkan": _last(ten), "Ichimoku_kijun": _last(kij),
        "Ichimoku_senA": _last(senA), "Ichimoku_senB": _last(senB),
        "AD": _last(ad_line), "ChaikinOsc": _last(cho),
        "_atr": atr, "_mfi": mfi, "_cmf": cmf, "_stK": stK, "_stD": stD,
        "_wr": wr, "_cci": cci, "_sar": sar,
        "_ten": ten, "_kij": kij, "_senA": senA, "_senB": senB,
        "_vwap": vwap, "_atr_p": atr_p, "_cho": cho,
    }


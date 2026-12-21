# -*- coding: utf-8 -*-
"""
法人籌碼因子 (Institutional Factors)
==================================
外資買賣超、融資餘額變化、三大法人淨買賣、連續買賣超天數、法人趨勢與背離。
"""

import pandas as pd
import numpy as np
from typing import Optional, Dict, Any, List, Tuple

# 法人趨勢分析倍數
INST_TREND_ACCELERATE_MULT = 1.2
INST_TREND_DECELERATE_MULT = 0.8

# 背離門檻參數 (%)
DIVERGENCE_PRICE_CHANGE_THRESHOLD = 2.0


def calc_foreign_flow(
    factors: Dict[str, Any],
    institutional_data: Optional[pd.DataFrame] = None,
) -> Optional[bool]:
    """外資買超是否為正。

    Args:
        factors: get_or_fetch_factors 的產物
        institutional_data: 籌碼 DataFrame (含 foreign_net 欄位)。

    2026-09-30 修復(閉環): 舊簽名只接受 factors, 而唯一的呼叫端
    `build_institutional_factors` 傳的是空字典 `{}` → `factors.get(
    "foreign_net_positive")` 恆為 None → result["foreign_net_positive"]
    永遠是 None, `institutional_score` 的 ±10 分外資項從未生效。
    實際的外資買賣超資料就在 institutional_data 的 foreign_net 欄位,
    這裡直接由它推導, 不再依賴上游是否先把值塞進 factors。
    """
    # 優先用 factors 既有值 (若有上游已算好)
    val = factors.get("foreign_net_positive")
    if val is not None:
        return bool(val)

    # 2026-09-30 新增: 直接由籌碼資料推導外資方向
    if institutional_data is not None and len(institutional_data) > 0:
        if "foreign_net" in institutional_data.columns:
            try:
                recent = float(institutional_data["foreign_net"].tail(5).sum())
                return recent > 0
            except (TypeError, ValueError):
                return None
        if "total_net" in institutional_data.columns:
            try:
                return float(institutional_data["total_net"].tail(5).sum()) > 0
            except (TypeError, ValueError):
                return None
    return None


def calc_margin_balance(
    margin_data: pd.DataFrame,
    window: int = 5,
) -> Optional[float]:
    """
    融資餘額變化率。

    Args:
        margin_data: 融資融券 DataFrame，需含 date 與 margin_balance 欄位
        window: 計算窗口

    Returns:
        融資餘額變化率（%），正=增加, 負=減少
    """
    if margin_data is None or len(margin_data) < window + 1:
        return None
    recent = margin_data["margin_balance"].tail(window + 1)
    if recent.iloc[0] == 0:
        return None
    return float((recent.iloc[-1] - recent.iloc[0]) / recent.iloc[0] * 100)


def calc_institutional_net(
    institutional_data: pd.DataFrame,
    window: int = 5,
) -> Optional[float]:
    """
    三大法人淨買超（外資+投信+自營商）。

    Args:
        institutional_data: 法人買賣超 DataFrame，需含 date 與 total_net 欄位
        window: 計算窗口

    Returns:
        近 window 日三大法人淨買賣加總
    """
    if institutional_data is None or len(institutional_data) == 0:
        return None
    recent = institutional_data.tail(window)
    return float(recent["total_net"].sum())


def calc_consecutive_days(
    institutional_data: pd.DataFrame,
    column: str = "total_net",
) -> Tuple[int, int]:
    """
    計算連續買超/賣超天數。

    Args:
        institutional_data: 法人買賣超 DataFrame，需含 date 與指定欄位
        column: 計算欄位名稱（預設 total_net）

    Returns:
        (consecutive_buy_days, consecutive_sell_days)
        如果最後一日是買超則 consecutive_buy_days > 0, consecutive_sell_days = 0
    """
    if institutional_data is None or institutional_data.empty or column not in institutional_data.columns:
        return 0, 0

    recent = institutional_data.tail(60).reset_index(drop=True)
    if len(recent) == 0:
        return 0, 0

    last_val = recent[column].iloc[-1]
    if last_val > 0:
        consecutive = 0
        for i in range(len(recent) - 1, -1, -1):
            if recent[column].iloc[i] > 0:
                consecutive += 1
            else:
                break
        return consecutive, 0
    elif last_val < 0:
        consecutive = 0
        for i in range(len(recent) - 1, -1, -1):
            if recent[column].iloc[i] < 0:
                consecutive += 1
            else:
                break
        return 0, consecutive
    else:
        return 0, 0


def calc_institutional_trend(
    institutional_data: pd.DataFrame,
    short_window: int = 5,
    long_window: int = 20,
) -> Optional[str]:
    """
    判斷法人買賣超趨勢（短期 vs 長期均線）。

    Args:
        institutional_data: 法人買賣超 DataFrame
        short_window: 短期均線窗口
        long_window: 長期均線窗口

    Returns:
        "bullish" | "bearish" | "neutral"
        bullish: 短期均線強於長期均線（法人持續加碼）
        bearish: 短期均線弱於長期均線（法人持續減碼）
    """
    if institutional_data is None or len(institutional_data) < long_window + 1:
        return None

    col = "total_net" if "total_net" in institutional_data.columns else ("net_buy" if "net_buy" in institutional_data.columns else None)
    if col is None:
        return None

    net = institutional_data[col].tail(long_window + short_window)
    short_ma = net.tail(short_window).mean()
    long_ma = net.tail(long_window).mean()

    if long_ma > 0:
        if short_ma > long_ma * INST_TREND_ACCELERATE_MULT:
            return "bullish"
        elif short_ma < long_ma * INST_TREND_DECELERATE_MULT:
            return "bearish"
        else:
            return "neutral"
    elif long_ma < 0:
        # 長期淨賣超：短均向上收斂（賣壓縮小）或翻正為偏多，短均向更負方向擴大為偏空
        if short_ma > long_ma * INST_TREND_DECELERATE_MULT:
            return "bullish"
        elif short_ma < long_ma * INST_TREND_ACCELERATE_MULT:
            return "bearish"
        else:
            return "neutral"
    else:
        if short_ma > 0:
            return "bullish"
        elif short_ma < 0:
            return "bearish"
        else:
            return "neutral"


def calc_institutional_divergence(
    price_data: pd.DataFrame,
    institutional_data: pd.DataFrame,
    window: int = 10,
) -> Optional[str]:
    """
    偵測價籌背離（股價上漲但法人賣超，或股價下跌但法人買超）。

    Args:
        price_data: 價格 DataFrame，需含 close 欄位
        institutional_data: 法人買賣超 DataFrame，需含 total_net 或 net_buy 欄位
        window: 計算窗口

    Returns:
        "bullish_divergence" | "bearish_divergence" | "no_divergence" | None
        bullish_divergence: 股價下跌但法人買超（底部訊號）
        bearish_divergence: 股價上漲但法人賣超（頂部訊號）
    """
    if price_data is None or institutional_data is None:
        return None
    if len(price_data) < window + 1 or len(institutional_data) < window:
        return None

    if "close" not in price_data.columns:
        return None
    net_col = "total_net" if "total_net" in institutional_data.columns else ("net_buy" if "net_buy" in institutional_data.columns else None)
    if net_col is None:
        return None

    prev_close = price_data["close"].iloc[-window - 1]
    if prev_close <= 0:
        return None
    price_change = (price_data["close"].iloc[-1] / prev_close - 1) * 100
    net_sum = float(institutional_data[net_col].tail(window).sum())

    if price_change > DIVERGENCE_PRICE_CHANGE_THRESHOLD and net_sum < 0:
        return "bearish_divergence"
    elif price_change < -DIVERGENCE_PRICE_CHANGE_THRESHOLD and net_sum > 0:
        return "bullish_divergence"
    else:
        return "no_divergence"


def build_institutional_factors(
    factors: Dict[str, Any],
    institutional_data: Optional[pd.DataFrame] = None,
    margin_data: Optional[pd.DataFrame] = None,
    price_data: Optional[pd.DataFrame] = None,
) -> Dict[str, Any]:
    """
    一次計算全部法人面因子。

    Args:
        factors: get_or_fetch_factors 返回的因子字典
        institutional_data: 法人買賣超 DataFrame（可選）
        margin_data: 融資融券 DataFrame（可選）
        price_data: 價格 DataFrame（用於背離偵測，可選）

    Returns:
        {
            "foreign_net_positive": bool | None,
            "margin_change_pct": float | None,
            "institutional_net_5d": float | None,
            "consecutive_buy_days": int,
            "consecutive_sell_days": int,
            "institutional_trend": str | None,
            "divergence": str | None,
            "institutional_score": float,
        }
    """
    result: Dict[str, Any] = {
        # 2026-09-30: 傳入 institutional_data, 讓外資方向能由真實籌碼推導
        "foreign_net_positive": calc_foreign_flow(factors, institutional_data),
        "margin_change_pct": None,
        "institutional_net_5d": None,
        "consecutive_buy_days": 0,
        "consecutive_sell_days": 0,
        "institutional_trend": None,
        "divergence": None,
        "institutional_score": 50.0,
    }

    score = 50.0

    # 外資方向
    if result["foreign_net_positive"] is True:
        score += 10
    elif result["foreign_net_positive"] is False:
        score -= 10

    # 融資變化
    if margin_data is not None:
        result["margin_change_pct"] = calc_margin_balance(margin_data)
        if result["margin_change_pct"] is not None:
            if result["margin_change_pct"] < -5:
                score += 8  # 融資減少（籌碼面正向）
            elif result["margin_change_pct"] > 10:
                score -= 8  # 融資大增（籌碼面負向）

    # 法人淨買超
    if institutional_data is not None:
        result["institutional_net_5d"] = calc_institutional_net(institutional_data)
        buy_days, sell_days = calc_consecutive_days(institutional_data)
        result["consecutive_buy_days"] = buy_days
        result["consecutive_sell_days"] = sell_days

        if result["institutional_net_5d"] is not None:
            if result["institutional_net_5d"] > 5000:
                score += 12
            elif result["institutional_net_5d"] < -5000:
                score -= 12

        if buy_days >= 3:
            score += min(buy_days * 3, 15)
        if sell_days >= 3:
            score -= min(sell_days * 3, 15)

        result["institutional_trend"] = calc_institutional_trend(institutional_data)
        if result["institutional_trend"] == "bullish":
            score += 8
        elif result["institutional_trend"] == "bearish":
            score -= 8

    # 價籌背離
    if price_data is not None and institutional_data is not None:
        result["divergence"] = calc_institutional_divergence(price_data, institutional_data)
        if result["divergence"] == "bullish_divergence":
            score += 10
        elif result["divergence"] == "bearish_divergence":
            score -= 10

    result["institutional_score"] = round(max(0.0, min(100.0, score)), 1)
    return result

"""
估值因子 (Valuation Factors)
============================
PER、PBR、EV/EBITDA、歷史百分位、估值綜合評分。
"""

import numpy as np
import pandas as pd
from typing import Optional, Dict, Any, List, Tuple

# 估值百分位與評分參數
MIN_VALUATION_HISTORY_SAMPLES: int = 3
NEUTRAL_VALUATION_PERCENTILE: float = 50.0


def calc_per(
    close_price: float,
    eps_annual: float,
) -> Optional[float]:
    """
    計算本益比 (PER)。

    Args:
        close_price: 收盤價
        eps_annual: 年化 EPS

    Returns:
        PER 值，EPS ≤ 0 時返回 None
    """
    if eps_annual <= 0 or close_price <= 0:
        return None
    return close_price / eps_annual


def calc_pbr(
    close_price: float,
    net_value_per_share: float,
) -> Optional[float]:
    """
    計算股價淨值比 (PBR)。

    Args:
        close_price: 收盤價
        net_value_per_share: 每股淨值

    Returns:
        PBR 值，淨值 ≤ 0 時返回 None
    """
    if net_value_per_share <= 0 or close_price <= 0:
        return None
    return close_price / net_value_per_share


def calc_ev_ebitda(
    market_cap: float,
    cash: float,
    debt: float,
    ebitda: float,
) -> Optional[float]:
    """
    計算 EV/EBITDA。

    EV = Market Cap + Debt - Cash

    Returns:
        EV/EBITDA 值，EBITDA ≤ 0 時返回 None
    """
    if ebitda <= 0:
        return None
    ev = market_cap + debt - cash
    return ev / ebitda


def calc_valuation_percentile(
    current_per: Optional[float],
    historical_pers: List[float],
) -> Optional[float]:
    """
    計算當前 PER 在歷史區間的百分位。

    Args:
        current_per: 當前 PER
        historical_pers: 歷史 PER 序列

    Returns:
        百分位 (0-100)，0=歷史最便宜, 100=歷史最貴
    """
    if current_per is None or not historical_pers:
        return None

    try:
        c_per = float(current_per)
        # 虧損企業 (EPS<=0, PER<=0) 本益比在計量經濟學上未定義，不可計入歷史百分位
        if c_per <= 0 or np.isnan(c_per):
            return None
    except (ValueError, TypeError):
        return None

    valid = []
    for p in historical_pers:
        if p is None:
            continue
        try:
            p_val = float(p)
            if not np.isnan(p_val) and p_val > 0:
                valid.append(p_val)
        except (ValueError, TypeError):
            continue
    if len(valid) < MIN_VALUATION_HISTORY_SAMPLES:
        # 樣本過少時，極值百分位不具統計代表性，回傳中性 50.0 分位
        return NEUTRAL_VALUATION_PERCENTILE

    # 計量經濟學標準經驗分位數排名 (Empirical Percentile Rank)，中點平滑杜絕單一極端值扭曲
    less = sum(1 for p in valid if p < c_per)
    equal = sum(1 for p in valid if p == c_per)
    pct = (less + 0.5 * equal) / len(valid) * 100.0
    return float(np.clip(pct, 0.0, 100.0))


def calc_valuation_score(
    per: Optional[float] = None,
    pbr: Optional[float] = None,
    per_percentile: Optional[float] = None,
    pbr_percentile: Optional[float] = None,
) -> Tuple[float, str]:
    """
    估值綜合評分。

    評分邏輯：
        - PER 百分位 < 25 → 偏低（加分）
        - PER 百分位 > 75 → 偏高（減分）
        - PBR < 1 → 超賣
        - PBR > 2 → 超買

    Args:
        per: 當前 PER
        pbr: 當前 PBR
        per_percentile: PER 歷史百分位 (0-100)
        pbr_percentile: PBR 歷史百分位 (0-100)

    Returns:
        (score 0-100, position_label)
    """
    score = 50.0
    reasons = []

    if per is not None and per > 0:
        if per < 12:
            score += 15
            reasons.append("PER<12 低估")
        elif per < 20:
            score += 8
            reasons.append("PER<20 合理偏低")
        elif per > 35:
            score -= 15
            reasons.append("PER>35 高估")
        elif per > 25:
            score -= 8
            reasons.append("PER>25 偏高")

    if per_percentile is not None:
        if per_percentile < 20:
            score += 10
            reasons.append("PER 歷史低位")
        elif per_percentile > 80:
            score -= 10
            reasons.append("PER 歷史高位")

    if pbr is not None and pbr > 0:
        if pbr < 0.8:
            score += 12
            reasons.append("PBR<0.8 超賣")
        elif pbr < 1.2:
            score += 5
            reasons.append("PBR<1.2 偏低")
        elif pbr > 3.0:
            score -= 12
            reasons.append("PBR>3.0 超買")
        elif pbr > 2.0:
            score -= 5
            reasons.append("PBR>2.0 偏高")

    if pbr_percentile is not None:
        if pbr_percentile < 20:
            score += 8
            reasons.append("PBR 歷史低位")
        elif pbr_percentile > 80:
            score -= 8
            reasons.append("PBR 歷史高位")

    score = max(0.0, min(100.0, score))

    if score >= 70:
        label = "undervalued"
    elif score >= 55:
        label = "fair_low"
    elif score >= 45:
        label = "fair"
    elif score >= 30:
        label = "fair_high"
    else:
        label = "overvalued"

    return score, label


def build_valuation_factors(
    close_price: float,
    eps_annual: float = 0.0,
    net_value_per_share: float = 0.0,
    historical_pers: Optional[List[float]] = None,
    historical_pbrs: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """
    一鍵計算全部估值因子。

    Args:
        close_price: 收盤價
        eps_annual: 年化 EPS
        net_value_per_share: 每股淨值
        historical_pers: 歷史 PER 序列（用於百分位）
        historical_pbrs: 歷史 PBR 序列

    Returns:
        {
            "per": float | None,
            "pbr": float | None,
            "per_percentile": float | None,
            "pbr_percentile": float | None,
            "valuation_score": float,
            "valuation_position": str,
        }
    """
    per = calc_per(close_price, eps_annual) if eps_annual > 0 else None
    pbr = calc_pbr(close_price, net_value_per_share) if net_value_per_share > 0 else None

    per_pct = calc_valuation_percentile(per, historical_pers) if historical_pers else None
    pbr_pct = calc_valuation_percentile(pbr, historical_pbrs) if historical_pbrs else None

    score, label = calc_valuation_score(per, pbr, per_pct, pbr_pct)

    return {
        "per": round(per, 2) if per else None,
        "pbr": round(pbr, 2) if pbr else None,
        "per_percentile": round(per_pct, 1) if per_pct else None,
        "pbr_percentile": round(pbr_pct, 1) if pbr_pct else None,
        "valuation_score": round(score, 1),
        "valuation_position": label,
    }

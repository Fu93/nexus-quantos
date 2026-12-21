"""
基本面因子 (Fundamental Factors)
================================
EPS 成長率、營收成長率、ROE、負債比、杜邦分析、現金轉換循環、盈餘品質。
"""

import pandas as pd
import numpy as np
from typing import Optional, Dict, Any, Tuple


def calc_eps_growth(
    factors: Dict[str, Any],
) -> float:
    """
    計算 EPS 季成長率。

    Args:
        factors: get_or_fetch_factors 回傳的因子字典

    Returns:
        EPS 成長率（%）
    """
    eps_q = factors.get("eps_q")
    eps_qq = factors.get("eps_qq")
    if eps_q is None or eps_qq is None:
        return 0.0
    try:
        q_val = float(eps_q)
        qq_val = float(eps_qq)
        if qq_val == 0 or np.isnan(q_val) or np.isnan(qq_val):
            return 0.0
        return float((q_val - qq_val) / abs(qq_val) * 100)
    except (ValueError, TypeError):
        return 0.0


def calc_revenue_growth(
    factors: Dict[str, Any],
) -> float:
    """
    取得月營收年增率。

    Returns:
        營收 YoY（%）
    """
    rev_yoy = factors.get("rev_yoy")
    if rev_yoy is None:
        return 0.0
    try:
        val = float(rev_yoy)
        return val if not np.isnan(val) else 0.0
    except (ValueError, TypeError):
        return 0.0


def calc_roe(
    factors: Dict[str, Any],
) -> Optional[float]:
    """
    取得真實 ROE（淨利 / 股東權益，%）。

    使用基本面深化後的同季損益表/資產負債表資料（factors["roe"]）。
    若無資料回傳 None。

    Returns:
        ROE（%），或 None
    """
    roe = factors.get("roe")
    if roe is None:
        return None
    try:
        return float(roe)
    except (TypeError, ValueError):
        return None


def calc_roa(
    factors: Dict[str, Any],
) -> Optional[float]:
    """
    取得 ROA（淨利 / 總資產，%）。

    Returns:
        ROA（%），或 None
    """
    roa = factors.get("roa")
    if roa is None:
        return None
    try:
        return float(roa)
    except (TypeError, ValueError):
        return None


def calc_roe_dupont(
    factors: Dict[str, Any],
) -> Tuple[Optional[float], Dict[str, Any]]:
    """
    杜邦分析拆解：ROE = 淨利率(NPM) × 資產週轉率(ATO) × 權益乘數(EM)。

    Args:
        factors: get_factors_at_date 回傳的因子字典（含 dupont_npm/ato/em）

    Returns:
        (roe_decomposed, components)
        roe_decomposed: 由三因子相乘得到的 ROE（%）
        components: {net_profit_margin, asset_turnover, equity_multiplier}
    """
    npm = factors.get("dupont_npm")
    ato = factors.get("dupont_ato")
    em = factors.get("dupont_em")

    def _f(v):
        if v is None:
            return None
        try:
            f = float(v)
            return f if f == f else None  # NaN → None
        except (TypeError, ValueError):
            return None

    npm = _f(npm)
    ato = _f(ato)
    em = _f(em)
    components = {
        "net_profit_margin": npm,
        "asset_turnover": ato,
        "equity_multiplier": em,
    }
    if npm is None or ato is None or em is None:
        return None, components
    # npm 已為 %，ato×em 為倍數 → 相乘即 ROE(%)
    return round(npm * ato * em, 2), components


def calc_cash_conversion_cycle(
    factors: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """
    現金轉換循環 CCC = DSO + DIO - DPO（天數）。

    縮短 CCC 代表營運資金效率高、現金回收快。

    Args:
        factors: 因子字典（含 dso/dio/dpo/ccc）

    Returns:
        {dso, dio, dpo, ccc}，任一缺失時該欄位為 None；三者齊備才回傳 ccc
    """
    dso = factors.get("dso")
    dio = factors.get("dio")
    dpo = factors.get("dpo")
    ccc = factors.get("ccc")

    def _f(v):
        if v is None:
            return None
        try:
            f = float(v)
            return f if f == f else None
        except (TypeError, ValueError):
            return None

    dso = _f(dso)
    dio = _f(dio)
    dpo = _f(dpo)
    ccc = _f(ccc)
    if dso is not None and dio is not None and dpo is not None and ccc is None:
        ccc = round(dso + dio - dpo, 1)
    return {"dso": dso, "dio": dio, "dpo": dpo, "ccc": ccc}


def calc_earnings_quality(
    factors: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """
    盈餘品質：營運現金流 / 稅後淨利 (OCF/NI)。

    - OCF/NI > 1：盈餘含金量高（獲利有現金支撐）
    - OCF/NI < 1：盈餘含金量低（可能是應收帳款或存貨堆積）
    - 另提供 ocf_to_assets（現金 ROA）評估資產現金產出效率

    Args:
        factors: 因子字典（含 ocf_to_ni, ocf_to_assets）

    Returns:
        {ocf_to_ni, ocf_to_assets}
    """
    ocf_to_ni = factors.get("ocf_to_ni")
    ocf_to_assets = factors.get("ocf_to_assets")

    def _f(v):
        if v is None:
            return None
        try:
            f = float(v)
            return f if f == f else None
        except (TypeError, ValueError):
            return None

    return {
        "ocf_to_ni": _f(ocf_to_ni),
        "ocf_to_assets": _f(ocf_to_assets),
    }


def calc_debt_ratio(
    factors: Dict[str, Any],
) -> Optional[float]:
    """
    取得負債比。

    Returns:
        負債比（%），或 None
    """
    debt = factors.get("debt")
    if debt is None:
        return None
    try:
        val = float(debt)
        return val if not np.isnan(val) else None
    except (ValueError, TypeError):
        return None

"""
組合風控 (Portfolio Risk)
=========================
VaR 計算、產業集中度、相關性矩陣。
"""

import numpy as np
import pandas as pd
from typing import Dict, List, Tuple, Optional


VAR_CONFIDENCE = 0.95
VAR_LOOKBACK_DAYS = 60
MAX_SECTOR_PCT = 0.30
MAX_SINGLE_POSITION_PCT = 0.08

MAX_INDUSTRY_STOCK_COUNT = 3
MAX_CORRELATION_THRESHOLD = 0.70
CORRELATION_LOOKBACK_DAYS = 60
MAX_SECTOR_GROUP_PCT = 0.35


def calc_portfolio_var(
    positions: Dict[str, float],
    returns_data: Dict[str, pd.Series],
    confidence: float = VAR_CONFIDENCE,
    lookback: int = VAR_LOOKBACK_DAYS,
) -> float:
    """
    計算組合 VaR (Value at Risk)。

    Args:
        positions: {stock_id: position_value}
        returns_data: {stock_id: daily_returns_series}
        confidence: 信心水準 (0.95 或 0.99)
        lookback: 回看天數

    Returns:
        VaR 金額（正值，代表最大預期虧損）
    """
    if not positions or not returns_data:
        return 0.0

    gross_value = sum(abs(v) for v in positions.values())
    if gross_value <= 0:
        return 0.0

    # 建構多空組合日報酬序列 (支援做多正權重與做空負權重)
    weighted_returns = pd.Series(dtype=float)
    for sid, value in positions.items():
        if sid in returns_data and value != 0:
            weight = value / gross_value
            ret = returns_data[sid].tail(lookback) * weight
            weighted_returns = weighted_returns.add(ret, fill_value=0)

    clean_rets = weighted_returns.dropna()
    if len(clean_rets) < 10:
        return 0.0

    percentile = (1 - confidence) * 100
    var_return = float(np.percentile(clean_rets, percentile))
    # 金融標準 VaR: 度量下行情境潛在損失。若最差分位數報酬仍為正，代表無下行損失，VaR 為 0.0
    if var_return >= 0.0:
        return 0.0
    return float(-var_return * gross_value)


def check_sector_concentration(
    positions: Dict[str, Tuple[str, float]],
    total_equity: float,
    max_sector_pct: float = MAX_SECTOR_PCT,
) -> Tuple[bool, Dict[str, float]]:
    """
    檢查產業集中度是否超限。

    Args:
        positions: {stock_id: (sector, market_value)}
        total_equity: 總權益
        max_sector_pct: 單一產業上限

    Returns:
        (is_ok, {sector: exposure_pct})
    """
    if total_equity <= 0:
        return True, {}

    sector_exposure: Dict[str, float] = {}
    for sid, (sector, value) in positions.items():
        sector_exposure[sector] = sector_exposure.get(sector, 0) + value

    sector_pct = {s: v / total_equity for s, v in sector_exposure.items()}
    is_ok = all(p <= max_sector_pct for p in sector_pct.values())

    return is_ok, sector_pct


def check_industry_concentration(
    industry: str,
    industry_count: Dict[str, int],
    max_limit: int = MAX_INDUSTRY_STOCK_COUNT,
) -> bool:
    """
    檢查指定產業已下單檔數是否達上限。

    Args:
        industry: 產業名稱
        industry_count: {industry_name: count}
        max_limit: 單一產業最大持倉股票檔數上限（預設 3 檔）

    Returns:
        True if under limit, False if limit reached
    """
    current_cnt = industry_count.get(industry, 0)
    return current_cnt < max_limit



def calc_cvar(
    returns: pd.Series,
    confidence: float = 0.95,
) -> float:
    """
    計算 Conditional Value at Risk (CVaR / Expected Shortfall)。

    Args:
        returns: 收益率序列
        confidence: 信心水準 (0.95 或 0.99)

    Returns:
        CVaR 損失比例 (正值)
    """
    clean_ret = returns.dropna()
    if len(clean_ret) < 10:
        return 0.0

    alpha = 1.0 - confidence
    var_threshold = np.percentile(clean_ret, alpha * 100)
    cvar_tail = clean_ret[clean_ret <= var_threshold]
    if len(cvar_tail) == 0:
        tail_mean = float(var_threshold)
    else:
        tail_mean = float(cvar_tail.mean())

    if tail_mean >= 0.0:
        return 0.0
    return float(-tail_mean)


def filter_high_correlation_stocks(
    stock_candidates: List[str],
    returns_data: Dict[str, pd.Series],
    max_corr: float = MAX_CORRELATION_THRESHOLD,
    lookback: int = CORRELATION_LOOKBACK_DAYS,
) -> List[str]:
    """
    對候選股票進行成對相關性剪枝 (Correlation Pruning)。
    若兩檔候選股相關係數 > max_corr (預設 0.70)，剔除排序較後者。

    Args:
        stock_candidates: 已排序之候選股票列表
        returns_data: {stock_id: return_series}
        max_corr: 相關係數上限門檻
        lookback: 回看天數

    Returns:
        剪枝過濾後的股票列表
    """
    if len(stock_candidates) <= 1 or not returns_data:
        return stock_candidates

    corr_matrix = calc_correlation_matrix(returns_data, lookback=lookback)
    if corr_matrix.empty:
        return stock_candidates

    selected: List[str] = []
    for sid in stock_candidates:
        should_keep = True
        for kept_sid in selected:
            if sid in corr_matrix.columns and kept_sid in corr_matrix.index:
                r_val = corr_matrix.loc[kept_sid, sid]
                if pd.notna(r_val) and r_val > max_corr:
                    should_keep = False
                    break
        if should_keep:
            selected.append(sid)

    return selected



SECTOR_GROUPS = {
    "半導體群": ["半導體", "半導體設備", "封測", "IC設計"],
    "電子群": ["電子零組件", "電腦及週邊", "光電", "通信網路"],
    "傳統產業群": ["鋼鐵", "航運", "塑膠", "紡織", "建材營造"],
    "金融群": ["金融保險"],
}


def check_sector_group_exposure(
    positions: Dict[str, Tuple[str, float]],
    total_equity: float,
    max_group_limit: float = MAX_SECTOR_GROUP_PCT,
) -> Tuple[bool, Dict[str, float]]:
    """
    大產業群聚曝險控管 (Sector Group Cap <= 35%)
    防範半導體、封測、IC設計等相關產業總和過度集中。

    Args:
        positions: {stock_id: (sector_name, position_value)}
        total_equity: 總權益
        max_group_limit: 產業群上限 (預設 35%)

    Returns:
        (is_ok, {group_name: exposure_pct})
    """
    if total_equity <= 0 or not positions:
        return True, {}

    group_exposure: Dict[str, float] = {}

    for sid, (sector, val) in positions.items():
        matched_group = "其他群"
        for g_name, member_sectors in SECTOR_GROUPS.items():
            if any(m in sector for m in member_sectors):
                matched_group = g_name
                break
        group_exposure[matched_group] = group_exposure.get(matched_group, 0.0) + val

    group_pct = {g: v / total_equity for g, v in group_exposure.items()}
    is_ok = all(pct <= max_group_limit for pct in group_pct.values())
    return is_ok, group_pct


def calc_correlation_matrix(
    returns_data: Dict[str, pd.Series],
    lookback: int = 60,
) -> pd.DataFrame:
    """
    計算股票間報酬相關性矩陣。

    Args:
        returns_data: {stock_id: daily_returns_series}
        lookback: 回看天數

    Returns:
        相關性矩陣 DataFrame
    """
    if not returns_data:
        return pd.DataFrame()

    df = pd.DataFrame(returns_data)
    df = df.tail(lookback)
    return df.corr()


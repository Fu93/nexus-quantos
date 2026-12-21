"""
部位大小控制 (Position Sizing)
==============================
Kelly 公式、ATR 風險定位、風險平權。
"""

import numpy as np
import pandas as pd
from typing import Tuple, Dict, List, Optional


# 2026-10-12 SSOT: Rf 一律取 core.macro_params（原硬編 0.02 與 SSOT 的 0.016 矛盾，
# 且為死常數；改為自權威來源匯入，保留對外名稱以免破壞既有匯入端）。
from core.macro_params import RISK_FREE_RATE  # noqa: F401

MAX_KELLY_FRACTION = 0.25

DEFAULT_TIER1_COUNT = 5
DEFAULT_TIER2_COUNT = 5
DEFAULT_TIER1_TARGET_PCT = 0.10
DEFAULT_TIER2_TARGET_PCT = 0.06
DEFAULT_CASH_RESERVE_PCT = 0.20


def calc_kelly_size(
    win_rate: float,
    avg_win: float,
    avg_loss: float,
    max_fraction: float = MAX_KELLY_FRACTION,
) -> float:
    """
    Kelly 公式計算最佳倉位比例。

    f* = (p*b - q) / b
    其中 p=勝率, q=1-p, b=盈虧比

    Args:
        win_rate: 勝率 (0~1)
        avg_win: 平均獲利
        avg_loss: 平均虧損（正值）
        max_fraction: Kelly 上限（避免全押）

    Returns:
        建議倉位比例 (0~max_fraction)
    """
    if avg_loss <= 0 or win_rate <= 0 or win_rate >= 1:
        return 0.0

    b = avg_win / avg_loss
    p = win_rate
    q = 1 - p
    kelly = (p * b - q) / b

    # 使用半 Kelly 降低風險
    kelly *= 0.5
    return max(0.0, min(kelly, max_fraction))


def calc_kelly_confidence_multiplier(
    confidence: float,
    payoff_ratio: float = 1.2,
    ref_confidence: float = 70.0,
    min_multiplier: float = 0.6,
    max_multiplier: float = 1.5,
) -> float:
    """
    凱利部位乘數：將信心值映射為勝率，以「半 Kelly」公式計算部位規模調整乘數。

    f*(p) = 0.5 * (p*b - (1-p)) / b   （半 Kelly，b=盈虧比）
    乘數 = f*(p) / f*(p_ref)，p_ref 對應中性信心 (ref_confidence)。

    - 高信心 → 乘數 > 1（加大部位，Kelly 肯定高邊際優勢）
    - 低信心 → 乘數 < 1（縮小部位）
    - ref_confidence → 1.0（向後相容的基準錨點）

    Args:
        confidence: 訊號信心值 (0~100)
        payoff_ratio: 盈虧比 b（預設 1.2，對應引擎 TP1=1×stop、TP2=2×stop 的保守均值）
        ref_confidence: 乘數=1.0 的參考信心值（預設 70）
        min_multiplier: 乘數下限
        max_multiplier: 乘數上限

    Returns:
        部位規模乘數 (min_multiplier ~ max_multiplier)
    """
    try:
        conf = float(confidence)
    except (TypeError, ValueError):
        return 1.0
    if conf != conf:  # NaN → 中性
        return 1.0

    def _p(c: float) -> float:
        # Heuristic mapping (not empirically calibrated probability):
        # clips confidence score into [0.55, 0.85] for relative sizing tilt.
        return float(np.clip(c / 100.0, 0.55, 0.85))

    def _half_kelly(pp: float) -> float:
        b = float(payoff_ratio)
        if b <= 0:
            return 0.0
        k = (pp * b - (1.0 - pp)) / b
        return max(0.0, 0.5 * k)

    base = _half_kelly(_p(ref_confidence))
    if base <= 0:
        return 1.0
    mult = _half_kelly(_p(conf)) / base
    return round(float(np.clip(mult, min_multiplier, max_multiplier)), 3)


def calc_atr_position_size(
    equity: float,
    entry_price: float,
    atr: float,
    stop_multiplier: float = 2.0,
    risk_per_trade: float = 0.008,
    max_position_pct: float = 0.08,
    confidence_score: Optional[float] = None,
) -> Tuple[int, float]:
    """
    ATR 風險定位：依停損距離計算倉位大小。

    Args:
        equity: 總權益
        entry_price: 進場價
        atr: ATR 值
        stop_multiplier: 停損倍數
        risk_per_trade: 每筆交易風險比例
        max_position_pct: 單股最大倉位比例
        confidence_score: 信心值 (0~100)。提供時以「凱利乘數」縮放風險預算；
                          未提供 (None) 時維持原風險預算（向後相容）。

    Returns:
        (shares, position_value)
    """
    stop_distance = stop_multiplier * atr
    # 2026-10-26 (NaN 傳播): 舊碼只擋 <=0；NaN 穿過比較後在 int(NaN) 丢 ValueError。
    try:
        finite_inputs = bool(np.isfinite([equity, entry_price, stop_distance]).all())
    except (TypeError, ValueError):
        finite_inputs = False
    if not finite_inputs or stop_distance <= 0 or entry_price <= 0:
        return 0, 0.0

    if confidence_score is not None:
        risk_per_trade = risk_per_trade * calc_kelly_confidence_multiplier(confidence_score)

    stop_pct = stop_distance / entry_price
    position_value = equity * risk_per_trade / stop_pct
    position_value = min(position_value, equity * max_position_pct)
    shares = int(position_value / entry_price)
    return max(shares, 0), shares * entry_price


def calc_risk_parity_weights(
    volatilities: Dict[str, float],
    max_weight: float = 0.15,
) -> Dict[str, float]:
    """
    風險平權：依波動率反比分配權重。

    Args:
        volatilities: {stock_id: volatility}
        max_weight: 單一資產權重上限

    Returns:
        {stock_id: weight}
    """
    if not volatilities:
        return {}

    inv_vol = {sid: 1.0 / v for sid, v in volatilities.items() if v > 0}
    if not inv_vol:
        return {}

    n = len(inv_vol)
    # 若資產數量過少使得 n * max_weight < 1.0，提高上限至 1.0 / n 以維持凸單純形可解性
    effective_max = max(max_weight, 1.0 / n)

    # 初始權重依逆波動率分配
    total = sum(inv_vol.values())
    w = {sid: iv / total for sid, iv in inv_vol.items()}

    # 精確迭代邊界投影 (Exact Iterative Bounded Projection)，嚴禁除以總和擊穿上限
    capped = set()
    for _ in range(n):
        new_capped = {sid for sid, weight in w.items() if weight > effective_max and sid not in capped}
        if not new_capped:
            break
        capped.update(new_capped)
        for sid in capped:
            w[sid] = effective_max
        uncapped = [sid for sid in w if sid not in capped]
        if not uncapped:
            break
        remaining_target = 1.0 - len(capped) * effective_max
        uncapped_total = sum(inv_vol[sid] for sid in uncapped)
        if uncapped_total > 0:
            for sid in uncapped:
                w[sid] = remaining_target * (inv_vol[sid] / uncapped_total)
        else:
            for sid in uncapped:
                w[sid] = remaining_target / len(uncapped)

    return {sid: round(float(weight), 6) for sid, weight in w.items()}


def calc_portfolio_risk_budget_sizing(
    total_equity: float,
    current_cash: float,
    entry_price: float,
    atr: float,
    confidence_score: float = 50.0,
    stop_multiplier: float = 2.0,
    risk_per_trade: float = 0.008,
    max_position_pct: float = 0.08,
    min_cash_pct: float = 0.20,
) -> Tuple[int, float]:
    """
    結合 ATR 風險平價、凱利信心部位（Kelly Fraction 連動）與強制現金保留 (≥20%) 的部位大小計算。

    Args:
        total_equity: 總資產權益
        current_cash: 當前可用現金
        entry_price: 進場價格
        atr: ATR 波動值
        confidence_score: 訊號信心值 (0~100)
        stop_multiplier: 停損倍數
        risk_per_trade: 基準交易風險比例
        max_position_pct: 單股最大持倉比例
        min_cash_pct: 最低現金保留比例 (預設 20%)

    Returns:
        (shares, position_value)
    """
    # 現金保留上限：可用金額不可超過 (現有現金 - 總權益 * min_cash_pct)
    # 2026-10-26 (NaN 傳播): 同 calc_atr_position_size —— 非有限輸入回 (0, 0.0)，
    #   不得讓 NaN 走到 int(final_value / entry_price) 抛錯中斷整批回測。
    try:
        finite_inputs = bool(np.isfinite([total_equity, current_cash, entry_price, atr, stop_multiplier]).all())
    except (TypeError, ValueError):
        finite_inputs = False
    max_usable_cash = max(0.0, current_cash - total_equity * min_cash_pct)
    if not finite_inputs or max_usable_cash <= 0 or entry_price <= 0 or atr <= 0:
        return 0, 0.0

    # 信心值權重調整因子：以「半 Kelly」公式將信心值映射為部位乘數
    # （信心 70 → 1.0x，信心 80+ → 1.4x~1.5x，低信心 → 縮小至 0.6x）
    confidence_mult = calc_kelly_confidence_multiplier(confidence_score)
    effective_risk = risk_per_trade * confidence_mult

    stop_distance = stop_multiplier * atr
    stop_pct = stop_distance / entry_price
    if stop_pct <= 0:
        return 0, 0.0

    # 依風險計算理想頭寸金額
    ideal_value = total_equity * effective_risk / stop_pct
    max_single_value = total_equity * max_position_pct

    # 限制在單股上限與可用現金範圍內
    final_value = min(ideal_value, max_single_value, max_usable_cash)
    shares = int(final_value / entry_price)

    return max(shares, 0), shares * entry_price


def calc_tiered_position_sizing(
    ranked_stock_ids: List[str],
    total_equity: float,
    cash_reserve: float = DEFAULT_CASH_RESERVE_PCT,
    tier1_pct: float = DEFAULT_TIER1_TARGET_PCT,
    tier2_pct: float = DEFAULT_TIER2_TARGET_PCT,
    tier1_count: int = DEFAULT_TIER1_COUNT,
    tier2_count: int = DEFAULT_TIER2_COUNT,
) -> Dict[str, float]:
    """
    階梯式下注分配 (Tiered Allocation)：
    依目標權重分配前 N 名資金，嚴格維持現金流緩衝，杜絕尾部斷崖截斷。

    Args:
        ranked_stock_ids: 已依信心值/評分降序排序之股票代碼
        total_equity: 總資產金額
        cash_reserve: 最低現金保留比例 (預設 20%)
        tier1_pct: 第 1 梯隊基準分配比例 (預設 10%)
        tier2_pct: 第 2 梯隊基準分配比例 (預設 6%)
        tier1_count: 第 1 梯隊檔數上限 (預設 5 檔)
        tier2_count: 第 2 梯隊檔數上限 (預設 5 檔)

    Returns:
        {stock_id: target_position_value}
    """
    if not ranked_stock_ids or total_equity <= 0:
        return {}

    usable_equity = max(0.0, total_equity * (1.0 - cash_reserve))
    if usable_equity <= 0:
        return {}

    base_budget = (tier1_count * tier1_pct + tier2_count * tier2_pct) * total_equity
    scale_factor = usable_equity / base_budget if base_budget > 0 else 1.0

    allocations: Dict[str, float] = {}
    total_allocated = 0.0

    for rank, sid in enumerate(ranked_stock_ids, 1):
        if rank <= tier1_count:
            pct = tier1_pct * scale_factor
        elif rank <= tier1_count + tier2_count:
            pct = tier2_pct * scale_factor
        else:
            break

        val = total_equity * pct
        if total_allocated + val > usable_equity:
            val = max(0.0, usable_equity - total_allocated)

        if val > 0:
            allocations[sid] = round(val, 2)
            total_allocated += val

    return allocations



# -*- coding: utf-8 -*-
"""
core/risk_budget.py
================================================================================
機構級風險預算與部位尺度計算引擎 (Institutional Risk Budget & Position Sizing Protocol)
嚴格落實量化工程不變量：
1. 0.5% (或自訂 0.25%~1.0%) 帳戶淨值硬風險預算。
2. 基準止損距離: delta_p = max(0.01, |Entry - Stop|)。
3. 台股精確零股支援: 精確至 1 股 (盤中零股合規)，嚴禁無償補足 1000 股以防單筆風險膨脹。
4. 單票 20% 資金上限硬限制。
5. 總曝險 50% 帳戶上限守衛。
================================================================================
"""

import math
from dataclasses import dataclass
from typing import Dict, Any, Optional

# 2026-10-20 (成本數學 SSOT): 手續費、證交稅與預設折讓一律自單一事實來源取用。
from core.trading_constants import (
    DEFAULT_BROKER_DISCOUNT,
    STATUTORY_COMMISSION_RATE,
    SWING_TAX_RATE,
)


@dataclass
class PositionSizeResult:
    shares: int                         # 最終建議部位股數
    invest_amount: float                # 預估建倉金額
    risk_amount: float                  # 單筆承擔硬風險金額
    position_pct: float                 # 占總資產百分比 (0~100%)
    risk_per_share: float               # 每股風險距離
    is_odd_lot: bool                    # 是否為零股 (1~999 股)
    is_capped_by_max_position: bool     # 是否觸發 20% 單票上限
    is_blocked: bool                    # 是否因資金/風險過小被阻擋
    block_reason: str = ""              # 阻擋原因說明


class RiskBudgetEngine:
    """統一風險預算與部位尺度計算器"""

    @staticmethod
    def calculate_position(
        capital: float,
        entry_price: float,
        stop_price: float,
        risk_pct: float = 0.005,           # 預設 0.5% 淨值風險
        max_position_pct: float = 0.20,    # 預設單票不超過 20%
        allow_odd_lot: bool = True,        # 支援台股盤中零股
        is_crypto: bool = False,
        include_friction: bool = False,    # 是否內生化進出場交易摩擦(手續費+證交稅)
        broker_discount: float = DEFAULT_BROKER_DISCOUNT,
        tax_rate: float = SWING_TAX_RATE,
        is_short: bool = False             # 是否為融券放空 (台股法定嚴禁零股放空)
    ) -> PositionSizeResult:
        """
        計算標準化機構部位規模。
        """
        if capital <= 0 or entry_price <= 0 or stop_price <= 0:
            return PositionSizeResult(
                shares=0, invest_amount=0.0, risk_amount=0.0, position_pct=0.0,
                risk_per_share=0.0, is_odd_lot=False, is_capped_by_max_position=False,
                is_blocked=True, block_reason="無效參數: 資本或價格小於等於 0"
            )

        base_risk = abs(entry_price - stop_price)
        if base_risk <= 0:
            return PositionSizeResult(
                shares=0, invest_amount=0.0, risk_amount=0.0, position_pct=0.0,
                risk_per_share=0.0, is_odd_lot=False, is_capped_by_max_position=False,
                is_blocked=True, block_reason="進場價與停損價相同，風險距離為 0"
            )

        if include_friction and not is_crypto:
            comm_rate = STATUTORY_COMMISSION_RATE * broker_discount
            # 做空進場為賣出(課證交稅)，出場為買進回補
            if is_short:
                friction_entry = entry_price * (comm_rate + tax_rate)
                friction_exit = stop_price * comm_rate
            else:
                friction_entry = entry_price * comm_rate
                friction_exit = stop_price * (comm_rate + tax_rate)
            risk_per_share = base_risk + friction_entry + friction_exit
        else:
            risk_per_share = base_risk

        # 1. 計算硬風險預算
        risk_budget = capital * risk_pct
        raw_shares = risk_budget / risk_per_share

        # 2. 股數規格化 (台股融券與借券賣出依規定嚴禁零股，必須向下取整至 1,000 股)
        effective_allow_odd = allow_odd_lot and not (is_short and not is_crypto)
        if is_crypto or effective_allow_odd:
            target_shares = int(math.floor(raw_shares))
        else:
            # 整張模式 (嚴禁無條件補足 1000 股以防風險膨脹)
            target_shares = int(math.floor(raw_shares / 1000.0)) * 1000

        if target_shares <= 0:
            return PositionSizeResult(
                shares=0, invest_amount=0.0, risk_amount=0.0, position_pct=0.0,
                risk_per_share=round(risk_per_share, 2), is_odd_lot=False,
                is_capped_by_max_position=False, is_blocked=True,
                block_reason=f"資金不足以在 {risk_pct*100:.2f}% 風險預算下買入最小單位"
            )

        # 3. 單票倉位上限約束 (Penfold 20% 硬規則)
        max_capital_for_single = capital * max_position_pct
        is_capped = False
        if target_shares * entry_price > max_capital_for_single:
            is_capped = True
            if is_crypto or effective_allow_odd:
                target_shares = int(math.floor(max_capital_for_single / entry_price))
            else:
                target_shares = int(math.floor(max_capital_for_single / entry_price / 1000.0)) * 1000

        if target_shares <= 0:
            return PositionSizeResult(
                shares=0, invest_amount=0.0, risk_amount=0.0, position_pct=0.0,
                risk_per_share=round(risk_per_share, 2), is_odd_lot=False,
                is_capped_by_max_position=True, is_blocked=True,
                block_reason=f"單票受限於 {max_position_pct*100:.0f}% 倉位上限無法成立部位"
            )

        invest_amount = target_shares * entry_price
        actual_risk = target_shares * risk_per_share
        pos_pct = (invest_amount / capital) * 100.0
        is_odd = bool(target_shares % 1000 != 0)

        return PositionSizeResult(
            shares=target_shares,
            invest_amount=round(invest_amount, 2),
            risk_amount=round(actual_risk, 2),
            position_pct=round(pos_pct, 2),
            risk_per_share=round(risk_per_share, 2),
            is_odd_lot=is_odd,
            is_capped_by_max_position=is_capped,
            is_blocked=False,
            block_reason=""
        )


@dataclass
class PortfolioExposureResult:
    allowed: bool
    adjusted_shares: int
    current_exposure_pct: float
    projected_exposure_pct: float
    reason: str = ""


class PortfolioRiskBudgetGuard:
    """
    帳戶級總部位曝險與多標的並發准入守衛
    落實不變量 5: 總曝險 50% 帳戶上限硬規則
    """
    MAX_TOTAL_EXPOSURE_PCT: float = 0.50   # 50% 帳戶總曝險硬上限
    MAX_SINGLE_POSITION_PCT: float = 0.20  # 20% 單票上限

    @classmethod
    def evaluate_new_entry(
        cls,
        account_equity: float,
        current_invested_capital: float,
        target_shares: int,
        entry_price: float,
        max_total_exposure_pct: Optional[float] = None
    ) -> PortfolioExposureResult:
        """
        評估新進場部位是否穿透帳戶總曝險上限。
        若穿透，動態向下調降股數至剩餘可用曝險額度，或完全阻擋。
        """
        if account_equity <= 0:
            return PortfolioExposureResult(
                allowed=False, adjusted_shares=0,
                current_exposure_pct=0.0, projected_exposure_pct=0.0,
                reason="INVALID_ACCOUNT_EQUITY: 帳戶淨值小於等於 0"
            )

        limit_pct = max_total_exposure_pct if max_total_exposure_pct is not None else cls.MAX_TOTAL_EXPOSURE_PCT
        new_val = float(target_shares) * float(entry_price)
        curr_exp = current_invested_capital / account_equity
        proj_exp = (current_invested_capital + new_val) / account_equity

        if proj_exp > limit_pct + 1e-6:
            available_cap = max(0.0, account_equity * limit_pct - current_invested_capital)
            adjusted_shares = int(math.floor(available_cap / max(0.01, entry_price)))
            if adjusted_shares <= 0:
                return PortfolioExposureResult(
                    allowed=False, adjusted_shares=0,
                    current_exposure_pct=round(curr_exp * 100.0, 2),
                    projected_exposure_pct=round(proj_exp * 100.0, 2),
                    reason=f"TOTAL_EXPOSURE_EXCEEDED: 總曝險將達 {proj_exp*100.0:.1f}%，超過 {limit_pct*100.0:.0f}% 硬上限且無剩餘可用額度"
                )
            else:
                adj_proj_exp = (current_invested_capital + adjusted_shares * entry_price) / account_equity
                return PortfolioExposureResult(
                    allowed=True, adjusted_shares=adjusted_shares,
                    current_exposure_pct=round(curr_exp * 100.0, 2),
                    projected_exposure_pct=round(adj_proj_exp * 100.0, 2),
                    reason=f"EXPOSURE_CAPPED: 依 {limit_pct*100.0:.0f}% 總曝險上限調降股數至 {adjusted_shares} 股"
                )

        return PortfolioExposureResult(
            allowed=True, adjusted_shares=target_shares,
            current_exposure_pct=round(curr_exp * 100.0, 2),
            projected_exposure_pct=round(proj_exp * 100.0, 2),
            reason=""
        )

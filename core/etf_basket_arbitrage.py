# -*- coding: utf-8 -*-
"""
core/etf_basket_arbitrage.py
================================================================================
台灣 ETF 現貨合成籃子與期貨基差套利引擎
(Taiwan ETF Synthetic Basket & Cash-Futures Arbitrage Engine)
================================================================================
1. 0050 / 0056 / 00878 合成籃子申贖現貨與台指期 (TXF) 基差定價:
   - F_t^* = S_{basket, t} * exp(r_f * (T - t)) - sum(D_i * exp(r_f * (T - t_i)))
2. 離散現金拖累 (Cash Drag) 與追蹤偏離度 (Tracking Error) 補償
3. 上下無套利邊界 (No-Arbitrage Bands) 嚴格考慮全市場摩擦力:
   - 正價差套利邊界 (買現貨合成籃子 + 賣出期貨):
     F_t - S_t > Cost_buy(0.1425% * 折讓) + Cost_fut_sell(0.002%稅 + 佣金) + Slippage + 2 * TE
   - 逆價差套利邊界 (放空現貨合成籃子 + 買入期貨):
     S_t - F_t > Cost_sell(0.30% 證交稅 + 0.1425% * 折讓) + SBL_borrow + Cost_fut_buy + Slippage + 2 * TE
4. 100% 嚴格零 Emoji 規範。
"""

import sys
import math
from typing import Dict, Any, List, Optional, Tuple
import numpy as np

from core.institutional_friction_engine import (
    TaiwanFrictionEngine,
    InstrumentType,
    CommissionTier
)
# 2026-10-12 SSOT: 無風險利率一律取 core.macro_params, 不硬編 0.015。
from core.macro_params import RISK_FREE_RATE

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


class ETFBasketArbitrageEngine:
    """
    機構級 ETF 合成籃子與期貨無套利邊界計算器
    """
    def __init__(
        self,
        risk_free_rate: float = RISK_FREE_RATE,
        friction_tier: CommissionTier = CommissionTier.DMA_VIP_15,
        sbl_annual_rate: float = 0.025
    ):
        self.rf = risk_free_rate
        self.sbl_rate = sbl_annual_rate
        self.friction_engine = TaiwanFrictionEngine(
            tier=friction_tier,
            sbl_annual_rate=sbl_annual_rate
        )

    def calculate_fair_futures_basis(
        self,
        basket_spot: float,
        days_to_expiry: int,
        expected_dividend_points: float = 0.0
    ) -> Dict[str, Any]:
        """
        計算持有成本模型 (Cost of Carry) 之期貨理論合理價格
        F* = S * exp(r_f * tau) - Dividends
        """
        if (not isinstance(days_to_expiry, int) or isinstance(days_to_expiry, bool)
                or days_to_expiry <= 0 or not math.isfinite(basket_spot) or basket_spot <= 0
                or not 0 <= expected_dividend_points < basket_spot):
            raise ValueError("Invalid spot, maturity or dividend points")
        tau = days_to_expiry / 365.0
        interest_carry = basket_spot * (math.exp(self.rf * tau) - 1.0)
        fair_futures = basket_spot + interest_carry - expected_dividend_points
        theoretical_basis = fair_futures - basket_spot

        return {
            "basket_spot": round(basket_spot, 2),
            "days_to_expiry": days_to_expiry,
            "interest_carry_points": round(interest_carry, 2),
            "expected_dividend_points": round(expected_dividend_points, 2),
            "fair_futures_price": round(fair_futures, 2),
            "theoretical_basis": round(theoretical_basis, 2)
        }

    def compute_arbitrage_bands(
        self,
        basket_spot: float,
        futures_price: float,
        days_to_expiry: int,
        tracking_error_bps: float = 12.0,
        expected_dividend_points: float = 0.0,
        adv_basket: float = 5_000_000.0,
        order_size_basket: float = 50_000.0,
        daily_vol: float = 0.012,
        is_etf: bool = True
    ) -> Dict[str, Any]:
        """
        計算上下無套利邊界與即時套利訊號
        """
        if (not all(math.isfinite(x) and x > 0 for x in (futures_price, adv_basket, order_size_basket))
                or not all(math.isfinite(x) and x >= 0 for x in (tracking_error_bps, daily_vol, self.sbl_rate))):
            raise ValueError("Invalid liquidity, volatility, futures quote or cost assumption")
        fair_res = self.calculate_fair_futures_basis(
            basket_spot, days_to_expiry, expected_dividend_points
        )
        fair_fut = fair_res["fair_futures_price"]
        actual_basis = futures_price - basket_spot

        # 摩擦力評估
        # 依臺灣證券交易稅條例：ETF 受益憑證稅率為 0.1% (InstrumentType.ETF)，股票現貨籃子為 0.3% (InstrumentType.STOCK)
        target_inst = InstrumentType.ETF if is_etf else InstrumentType.STOCK
        # 買入現貨成本: 手續費 + 滑價
        cost_basket_buy = self.friction_engine.evaluate_order_cost(
            target_inst, False, basket_spot, order_size_basket, adv_basket, daily_vol
        )
        # 賣出現貨成本 (正價差到期平倉，自有現貨無借券費): 證交稅 (0.1% / 0.3%) + 手續費 + 滑價
        cost_basket_sell_unwind = self.friction_engine.evaluate_order_cost(
            target_inst, True, basket_spot, order_size_basket, adv_basket, daily_vol,
            holding_days=0
        )
        # 借券賣出現貨成本 (逆價差建倉，含持有天數借券利息): 證交稅 (0.1% / 0.3%) + 手續費 + 滑價 + 借券利息
        cost_basket_short_sell = self.friction_engine.evaluate_order_cost(
            target_inst, True, basket_spot, order_size_basket, adv_basket, daily_vol,
            holding_days=days_to_expiry,
            is_short=True,
        )

        # 期貨每口乘數 (TXF 每點 NT$200)
        # 換算完整來回 (建倉 + 到期平倉) 摩擦點數
        basket_buy_bps = cost_basket_buy["friction_bps"]
        basket_sell_unwind_bps = cost_basket_sell_unwind["friction_bps"]
        basket_short_sell_bps = cost_basket_short_sell["friction_bps"]

        # One standard TX contract. Reprice tax on both legs and use the model
        # fair value as an explicit exit assumption. The stock tick ladder does
        # not apply to index futures, so assume half a point on each leg.
        multiplier = 200
        legs = [self.friction_engine.evaluate_order_cost(
            InstrumentType.INDEX_FUTURES, sell, price, multiplier, multiplier, 0, contracts=1,
        ) for sell, price in ((True, futures_price), (False, fair_fut))]
        tax_points = sum(leg["tax"] for leg in legs) / multiplier
        fee_points = sum(leg["commission"] for leg in legs) / multiplier
        spread_points = 2 * 0.5
        round_trip_fut_pts = tax_points + fee_points + spread_points
        te_points = basket_spot * (tracking_error_bps / 10000.0)

        # 上邊界 (正價差套利門檻: 買現貨 + 賣期貨，到期賣現貨含證交稅 + 期貨結算)
        upper_spot_bps = basket_buy_bps + basket_sell_unwind_bps
        upper_cost_pts = (basket_spot * (upper_spot_bps / 10000.0)) + round_trip_fut_pts + (2.0 * te_points)
        upper_bound = fair_fut + upper_cost_pts

        # 下邊界 (逆價差套利門檻: 借券賣現貨 + 買期貨，到期買回現貨還券 + 期貨結算)
        lower_spot_bps = basket_short_sell_bps + basket_buy_bps
        lower_cost_pts = (basket_spot * (lower_spot_bps / 10000.0)) + round_trip_fut_pts + (2.0 * te_points)
        lower_bound = fair_fut - lower_cost_pts
        if not all(math.isfinite(x) for x in (upper_bound, lower_bound, actual_basis)):
            raise ValueError("Non-finite basis estimate")

        # 判斷信號
        signal = "NEUTRAL"
        edge_points = 0.0
        if futures_price > upper_bound:
            signal = "CASH_AND_CARRY_ARBITRAGE"  # 正價差套利: 買現貨/空期貨
            edge_points = futures_price - upper_bound
        elif futures_price < lower_bound:
            signal = "REVERSE_CASH_AND_CARRY_ARBITRAGE"  # 逆價差套利: 空現貨/多期貨
            edge_points = lower_bound - futures_price

        return {
            "basket_spot": round(basket_spot, 2),
            "futures_price": round(futures_price, 2),
            "fair_futures_price": round(fair_fut, 2),
            "actual_basis": round(actual_basis, 2),
            "upper_arbitrage_bound": round(upper_bound, 2),
            "lower_arbitrage_bound": round(lower_bound, 2),
            "upper_band_cost_points": round(upper_cost_pts, 2),
            "lower_band_cost_points": round(lower_cost_pts, 2),
            "tracking_error_points": round(te_points, 2),
            "futures_round_trip_points": round(round_trip_fut_pts, 4),
            "futures_tax_points": round(tax_points, 4),
            "futures_fee_points": round(fee_points, 4),
            "futures_spread_points": spread_points,
            "reference_exit_points": fair_fut,
            "annual_risk_free_rate": self.rf,
            "annual_borrow_rate": self.sbl_rate,
            "basket_commission_rate": self.friction_engine.commission_rate,
            "basket_adv": adv_basket,
            "basket_order_size": order_size_basket,
            "assumed_daily_vol": daily_vol,
            "signal": signal,
            "edge_points": round(edge_points, 2),
            "is_actionable": bool(edge_points > 0.0)
        }

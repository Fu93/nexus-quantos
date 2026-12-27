# -*- coding: utf-8 -*-
"""
core/trading_friction.py
Taiwan Stock Market Realistic Trading Friction & Net Risk-Reward Engine

Solves Backtest & Planning Illusion:
1. Calculates true Net Risk-Reward Ratio (Net RR) after deducting:
   - Buyer broker commission: 0.1425% * discount (min NT$20)
   - Seller broker commission: 0.1425% * discount (min NT$20)
   - Securities Transaction Tax (證券交易稅): 0.3% (swing) or 0.15% (day-trade)
   - Microstructure Discrete Tick Slippage (from order book depth)
2. Flags "Friction Dominated" trades where gross RR looks positive (e.g. 1.5:1)
    but net RR collapses below viable institutional threshold (e.g. < 1.3:1).
"""

import math
from typing import Dict, Optional
from numbers import Real
from dataclasses import dataclass
from core.tick_mesh import get_tick_size
# 2026-10-11 (摩擦 SSOT, 深度審計 Phase 3): 本引擎曾是第二份稅費真相（自有 0.001425 /
#   0.0030 / 0.0015 / 0.60 / 20 常數），任何法規調整都會與 institutional_friction_engine
#   漂移。現全面改引用單一事實來源；類別屬性保留同名以維持既有呼叫端相容。
from core.trading_constants import (
    STATUTORY_COMMISSION_RATE,
    SWING_TAX_RATE,
    DAY_TRADE_TAX_RATE,
    DEFAULT_BROKER_DISCOUNT,
    BROKER_MIN_COMMISSION_TWD,
    IMPACT_ETA,
    IMPACT_GAMMA,
    sell_tax_rate,
    classify_instrument,
)
from core.institutional_friction_engine import InstrumentType, TaiwanFrictionEngine

@dataclass
class NetRiskRewardResult:
    gross_rr: float
    net_rr: float
    entry_price: float
    stop_loss: float
    take_profit: float
    gross_risk: float
    gross_reward: float
    net_risk: float
    net_reward: float
    total_friction_entry: float
    total_friction_exit_tp: float
    total_friction_exit_sl: float
    total_roundtrip_friction: float
    friction_drag_pct: float     # Percentage reduction from gross to net RR
    is_viable: bool              # Net RR >= MIN_VIABLE_NET_RR
    tactical_verdict: str

class TradingFrictionEngine:
    """Taiwan Stock Realistic Commission, Tax & Slippage Engine"""

    MIN_VIABLE_NET_RR = 1.3
    # 2026-10-11 (摩擦 SSOT): 以下常數全部自單一事實來源取用（值不變，只消除重複定義）。
    DEFAULT_COMMISSION_RATE = STATUTORY_COMMISSION_RATE   # 法定手續費 0.1425%
    DEFAULT_SWING_TAX_RATE = SWING_TAX_RATE               # 證券交易稅 0.3%
    DEFAULT_DAY_TRADE_TAX_RATE = DAY_TRADE_TAX_RATE       # 當沖交易稅 0.15%
    DEFAULT_DISCOUNT = DEFAULT_BROKER_DISCOUNT            # 常態電子下單 6 折
    DEFAULT_MIN_COMMISSION = BROKER_MIN_COMMISSION_TWD    # 單筆最低手續費 20 元
    DEFAULT_SAMPLE_SHARES = 1000         # 標準 1 張 (1,000 股)

    @classmethod
    def calculate_market_impact(
        cls,
        price: float,
        shares: int,
        adv_shares: float,
        atr: Optional[float] = None,
        gamma: Optional[float] = None,
        daily_volatility: Optional[float] = None,
        *,
        is_etf: bool = False,
    ) -> Dict[str, float]:
        """
        Almgren-Chriss 市場衝擊 (2026-10-20 改為單一實作，不再自寫一份)。

        權威公式在 TaiwanFrictionEngine.calculate_market_impact_slippage：
            Cost_per_share = 0.5*tick + eta*sigma*sqrt(Q/ADV)*P + 0.5*gamma*sigma*(Q/ADV)*P
        本方法只負責把它轉成「每股金額 / 檔數 / 參與率」的介面，供
        calculate_net_rr 使用；係數 eta/gamma 一律來自 core.trading_constants。

        舊版是 `gamma*sigma*sqrt(Q/ADV)*P`（自帶 2.5% 預設波動、gamma=0.314、
        半檔地板 `max(0.5, ticks)`），與機構引擎對同一筆單給出不同價格，
        已移除。波動必須由呼叫端提供（ATR 或 daily_volatility）：
        沒有波動估計就沒有衝擊估計，不以 2.5% 代打。

        :param price: 當前價格 (元)
        :param shares: 委託股數 (1張 = 1,000股)
        :param adv_shares: 20日均量 (股數)；必須提供，不以 shares*100 代打
        :param atr: 日線真實波動度 ATR (元)；與 daily_volatility 擇一
        :param gamma: 相容舊參數；舊版的平方根係數，對應新模型的 η (預設 IMPACT_ETA)
        :param daily_volatility: 日波動率 (小數，例 0.025)
        :return: {"impact_per_share", "impact_ticks", "participation_rate_pct", "daily_volatility", "model"}
        """
        if price <= 0 or shares <= 0:
            return {
                "impact_per_share": 0.0,
                "impact_ticks": 0.0,
                "participation_rate_pct": 0.0,
                "daily_volatility": None,
                "model": "ALMGREN_CHRISS",
            }

        if not adv_shares or adv_shares <= 0:
            raise ValueError("MISSING_ADV: 市場衝擊需要 20 日均量；不以 shares*100 代打")
        adv = float(adv_shares)

        if daily_volatility is not None and daily_volatility > 0:
            sigma = float(daily_volatility)
        elif atr and atr > 0:
            sigma = float(atr) / price
        else:
            raise ValueError(
                "MISSING_VOLATILITY: 市場衝擊需要波動估計 (atr 或 daily_volatility)；"
                "不以 2.5% 常態日波幅代打"
            )

        eta = float(gamma) if gamma is not None else IMPACT_ETA
        engine = TaiwanFrictionEngine(impact_eta=eta, impact_gamma=IMPACT_GAMMA)
        impact_per_share = round(
            engine.calculate_market_impact_slippage(
                price, shares, adv, sigma, instrument=InstrumentType.ETF if is_etf else InstrumentType.STOCK
            ), 4
        )

        tick_size = get_tick_size(price, is_etf=is_etf)
        impact_ticks = round(impact_per_share / tick_size, 2) if tick_size > 0 else 0.5

        return {
            "impact_per_share": impact_per_share,
            # 半檔點差是公式的一部分，因此下限 0.5 檔不是遮羞布，而是結構值。
            "impact_ticks": max(0.5, impact_ticks),
            "participation_rate_pct": round((shares / adv) * 100.0, 3),
            "daily_volatility": sigma,
            "model": "ALMGREN_CHRISS_HALF_SPREAD_TEMP_PERM",
        }

    @classmethod
    def leg_cost_per_share(
        cls, price: float, shares: int, *, is_sell: bool, code: Optional[str],
        slippage_ticks: float = 0.5, broker_discount: float = DEFAULT_DISCOUNT,
        is_day_trade: bool = False,
    ) -> float:
        """Unrounded cost of one projected fill, including this leg's commission floor."""
        if (type(is_sell) is not bool or type(is_day_trade) is not bool
                or any(isinstance(v, bool) or not isinstance(v, Real) or not math.isfinite(v)
                       for v in (price, shares, slippage_ticks, broker_discount))
                or price <= 0 or shares <= 0 or int(shares) != shares
                or slippage_ticks < 0 or not 0 <= broker_discount <= 1):
            raise ValueError("INVALID_LEG_INPUT")
        etf = classify_instrument(code) == InstrumentType.ETF
        tick = get_tick_size(price, is_etf=etf)
        fee = max(price * cls.DEFAULT_COMMISSION_RATE * broker_discount, cls.DEFAULT_MIN_COMMISSION / shares)
        tax = price * sell_tax_rate(code=code, is_day_trade=is_day_trade) if is_sell else 0.0
        return fee + slippage_ticks * tick + tax

    @classmethod
    def calculate_net_rr(
        cls,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        shares: int = DEFAULT_SAMPLE_SHARES,
        slippage_ticks_entry: float = 0.5,
        slippage_ticks_exit: float = 0.5,
        broker_discount: float = DEFAULT_DISCOUNT,
        is_day_trade: bool = False,
        adv_shares: Optional[float] = None,
        atr: Optional[float] = None,
        daily_volatility: Optional[float] = None,
        gamma: Optional[float] = None,
        is_short: bool = False,
        code: Optional[str] = None
    ) -> NetRiskRewardResult:
        """
        Calculate realistic Net Risk-Reward ratio accounting for Taiwan stock frictions.
        支援 Almgren-Chriss 平方根動態滑點衝擊。
        """
        invalid_order = (
            any(isinstance(v, bool) or not math.isfinite(v) for v in
                (entry_price, stop_loss, take_profit, shares, slippage_ticks_entry, slippage_ticks_exit, broker_discount))
            or shares <= 0 or int(shares) != shares or min(slippage_ticks_entry, slippage_ticks_exit, broker_discount) < 0
            or (is_short and (stop_loss <= entry_price or take_profit >= entry_price))
            or (not is_short and (stop_loss >= entry_price or take_profit <= entry_price))
        )
        if entry_price <= 0 or stop_loss <= 0 or take_profit <= 0 or invalid_order:
            return NetRiskRewardResult(
                gross_rr=0.0, net_rr=0.0, entry_price=entry_price, stop_loss=stop_loss,
                take_profit=take_profit, gross_risk=0.0, gross_reward=0.0, net_risk=0.0,
                net_reward=0.0, total_friction_entry=0.0, total_friction_exit_tp=0.0,
                total_friction_exit_sl=0.0, total_roundtrip_friction=0.0,
                friction_drag_pct=0.0, is_viable=False, tactical_verdict="無效價格參數"
            )

        # 若提供 ADV 且有波動估計，啟動 Almgren-Chriss 動態衝擊滑點修正。
        # 2026-10-20: 沒有 ATR / daily_volatility 就不套衝擊模型，
        #   不再用 2.5% 常態日波幅替呼叫端假設一個波動。
        is_etf = classify_instrument(code) == InstrumentType.ETF
        has_vol = (daily_volatility is not None and daily_volatility > 0) or (atr is not None and atr > 0)
        tp_ticks = slippage_ticks_exit
        if adv_shares and adv_shares > 0 and has_vol:
            impact_e = cls.calculate_market_impact(
                entry_price, shares, adv_shares, atr, gamma, daily_volatility, is_etf=is_etf
            )
            slippage_ticks_entry = max(slippage_ticks_entry, impact_e["impact_ticks"])
            impact_x = cls.calculate_market_impact(
                stop_loss, shares, adv_shares, atr, gamma, daily_volatility, is_etf=is_etf
            )
            slippage_ticks_exit = max(slippage_ticks_exit, impact_x["impact_ticks"])
            impact_tp = cls.calculate_market_impact(
                take_profit, shares, adv_shares, atr, gamma, daily_volatility, is_etf=is_etf
            )
            tp_ticks = max(tp_ticks, impact_tp["impact_ticks"])

        options = {"shares": shares, "code": code, "broker_discount": broker_discount, "is_day_trade": is_day_trade}
        total_friction_entry = cls.leg_cost_per_share(
            entry_price, is_sell=is_short, slippage_ticks=slippage_ticks_entry, **options
        )
        total_friction_sl = cls.leg_cost_per_share(
            stop_loss, is_sell=not is_short, slippage_ticks=slippage_ticks_exit, **options
        )
        total_friction_tp = cls.leg_cost_per_share(
            take_profit, is_sell=not is_short, slippage_ticks=tp_ticks, **options
        )

        gross_risk = max(0.01, stop_loss - entry_price) if is_short else max(0.01, entry_price - stop_loss)
        gross_reward = max(0.0, entry_price - take_profit) if is_short else max(0.0, take_profit - entry_price)
        gross_rr = round(gross_reward / gross_risk, 2) if gross_risk > 0 else 0.0

        # Net risk/reward follows the cash-flow direction of the position.
        if is_short:
            net_risk = (stop_loss + total_friction_sl) - (entry_price - total_friction_entry)
            net_reward = (entry_price - total_friction_entry) - (take_profit + total_friction_tp)
        else:
            net_risk = (entry_price + total_friction_entry) - (stop_loss - total_friction_sl)
            net_reward = (take_profit - total_friction_tp) - (entry_price + total_friction_entry)
        net_risk = max(0.01, net_risk)
        net_reward = max(0.0, net_reward)

        net_rr = round(net_reward / net_risk, 2) if net_risk > 0 else 0.0

        # 摩擦拖累損耗 %
        roundtrip_frict = total_friction_entry + total_friction_tp
        drag_pct = round(((gross_rr - net_rr) / max(0.01, gross_rr)) * 100.0, 1) if gross_rr > 0 else 0.0

        viability_threshold = cls.MIN_VIABLE_NET_RR
        is_viable = (net_rr >= viability_threshold)

        # A payoff ratio alone says nothing about the probability of either exit.
        verdict = (
            f"計入稅費與滑價後，淨報酬風險比 {net_rr:.2f}:1（毛比率 {gross_rr:.2f}:1），"
            f"{'達到' if is_viable else '低於'}模型門檻 {viability_threshold:g}:1。未估計勝率及期望值。"
        )

        return NetRiskRewardResult(
            gross_rr=gross_rr,
            net_rr=net_rr,
            entry_price=round(entry_price, 2),
            stop_loss=round(stop_loss, 2),
            take_profit=round(take_profit, 2),
            gross_risk=round(gross_risk, 2),
            gross_reward=round(gross_reward, 2),
            net_risk=round(net_risk, 2),
            net_reward=round(net_reward, 2),
            total_friction_entry=round(total_friction_entry, 2),
            total_friction_exit_tp=round(total_friction_tp, 2),
            total_friction_exit_sl=round(total_friction_sl, 2),
            total_roundtrip_friction=round(roundtrip_frict, 2),
            friction_drag_pct=drag_pct,
            is_viable=is_viable,
            tactical_verdict=verdict
        )

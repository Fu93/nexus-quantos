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

from typing import Dict, Any, Optional
from dataclasses import dataclass
from core.tick_mesh import get_tick_size, floor_to_tick, round_to_tick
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
)
from core.institutional_friction_engine import TaiwanFrictionEngine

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
        daily_volatility: Optional[float] = None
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
            engine.calculate_market_impact_slippage(price, shares, adv, sigma), 4
        )

        tick_size = get_tick_size(price)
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
            (is_short and (stop_loss <= entry_price or take_profit >= entry_price))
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
        has_vol = (daily_volatility is not None and daily_volatility > 0) or (atr is not None and atr > 0)
        if adv_shares and adv_shares > 0 and has_vol:
            impact_e = cls.calculate_market_impact(
                entry_price, shares, adv_shares, atr, gamma, daily_volatility
            )
            slippage_ticks_entry = max(slippage_ticks_entry, impact_e["impact_ticks"])
            impact_x = cls.calculate_market_impact(
                stop_loss, shares, adv_shares, atr, gamma, daily_volatility
            )
            slippage_ticks_exit = max(slippage_ticks_exit, impact_x["impact_ticks"])

        if code:
            tax_rate = sell_tax_rate(code=code, is_day_trade=is_day_trade)
        else:
            tax_rate = cls.DEFAULT_DAY_TRADE_TAX_RATE if is_day_trade else cls.DEFAULT_SWING_TAX_RATE
        tick_entry = get_tick_size(entry_price)
        tick_sl = get_tick_size(stop_loss)
        tick_tp = get_tick_size(take_profit)

        # Entry friction is always represented as a positive per-share cost.
        comm_entry_raw = entry_price * cls.DEFAULT_COMMISSION_RATE * broker_discount
        comm_entry = max(comm_entry_raw, cls.DEFAULT_MIN_COMMISSION / max(1, shares))
        slip_entry = slippage_ticks_entry * tick_entry
        tax_entry = entry_price * tax_rate if is_short else 0.0
        total_friction_entry = comm_entry + slip_entry + tax_entry

        # 2. 止損賣出成本 (Per share)
        comm_exit_sl_raw = stop_loss * cls.DEFAULT_COMMISSION_RATE * broker_discount
        comm_exit_sl = max(comm_exit_sl_raw, cls.DEFAULT_MIN_COMMISSION / max(1, shares))
        tax_exit_sl = 0.0 if is_short else stop_loss * tax_rate
        slip_exit_sl = slippage_ticks_exit * tick_sl
        total_friction_sl = comm_exit_sl + tax_exit_sl + slip_exit_sl

        # 3. 停利賣出成本 (Per share)
        comm_exit_tp_raw = take_profit * cls.DEFAULT_COMMISSION_RATE * broker_discount
        comm_exit_tp = max(comm_exit_tp_raw, cls.DEFAULT_MIN_COMMISSION / max(1, shares))
        tax_exit_tp = 0.0 if is_short else take_profit * tax_rate
        slip_exit_tp = slippage_ticks_exit * tick_tp
        total_friction_tp = comm_exit_tp + tax_exit_tp + slip_exit_tp

        # 4. 毛盈虧比 vs 淨盈虧比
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

        if net_rr < 1.0:
            verdict = f"[禁止] 摩擦吞噬警告: 扣除稅費滑價後淨 RR 僅 {net_rr:.2f}:1 (毛 RR {gross_rr:.2f}:1)，交易期望值為負，嚴禁進場！"
        elif net_rr < viability_threshold:
            verdict = f"[注意] 狹窄邊際警告: 淨 RR {net_rr:.2f}:1 (受摩擦耗損 {drag_pct}%)，利潤空間不足以抵禦逆向波動，建議觀望。"
        else:
            verdict = f"[正常] 實質正期望值: 扣除雙向手續費({broker_discount*10:.1f}折)、證交稅與滑價後，淨 RR 達 {net_rr:.2f}:1 (實戰達標)。"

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

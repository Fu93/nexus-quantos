# -*- coding: utf-8 -*-
"""
core/execution_cost_engine.py
執行層流動性與非線性衝擊成本引擎 (Almgren-Chriss Execution & Market Impact Engine)
================================================================================
純 Python 標準庫實作，零外部依賴。

理論背景：
1. 平方根法則 (Square-Root Law of Market Impact)：
   Barra, Grinold & Kahn (2000), Almgren & Chriss (2000), Bouchaud et al. (2007)
   市場衝擊不隨交易量呈線性增長，而是與相對於日均成交量的參與率開平方根成正比：
     Temporary Impact: I_temp = η * σ_daily * sqrt(Q / ADV_20)
     Permanent Impact: I_perm = α * σ_daily * (Q / ADV_20)
2. 流動性開倉容量剛性約束 (ADV Liquidity Cap)：
   - 單筆或單日開倉股數 Q 若超過 20 日均量 (ADV_20) 的 2.0%，會引發顯著的逆向滑價，
     吞噬策略的 Alpha 超額收益。
   - 剛性限額：Q_cap = min(Q_target, 0.02 * ADV_20)。
   - 當某檔標的之最優權重超標時，多餘權重被削平，並平滑溢出（Spillover Redistribution）
     至具備充裕流動性的次優標的。
"""

import math
from typing import Dict, Any, Optional, List, Tuple
from dataclasses import dataclass, field, asdict

# 2026-10-20 (成本數學 SSOT): 衝擊係數與每股衝擊公式只有一份定義。
#   本引擎不再自帶 η=0.28 / α=0.15 的第二套校準，也不以 2.2% 代打波動。
from core.trading_constants import IMPACT_ETA, IMPACT_GAMMA
from core.institutional_friction_engine import TaiwanFrictionEngine


@dataclass
class MarketImpactResult:
    """市場衝擊成本試算結果

    2026-10-20: 缺少波動率或 ADV 時，衝擊欄位為 None 且 ``available=False`` /
    ``status="DATA_UNAVAILABLE"``；呼叫端不得把 None 當 0 或代入常數。
    ADV 容量上限只依賴 ADV/價格/資金，即使波動率缺席仍可計算。
    """
    symbol: str
    target_shares: float               # 擬開倉股數
    target_notional: float             # 擬開倉金額 ($)
    adv_20_shares: float               # 20日日均成交股數 (ADV_20)
    participation_rate: float          # 預期市場參與率 (Q / ADV_20)
    temporary_impact_bps: Optional[float]        # 預期臨時性衝擊 (基點 bps, 1 bps = 0.01%)
    permanent_impact_bps: Optional[float]        # 預期永久性衝擊 (基點 bps)
    half_spread_bps: Optional[float]             # 半個法定跳動檔位 (跨價成本)
    total_expected_slippage_bps: Optional[float] # 總預期執行成本 (bps) = 三者之和
    available: bool                    # 衝擊數字是否可用 (False = DATA_UNAVAILABLE)
    status: str                        # "success" | "DATA_UNAVAILABLE"
    unavailable_reason: Optional[str]  # MISSING_VOLATILITY / MISSING_ADV / INVALID_INPUT
    is_liquidity_capped: bool          # 是否觸發 ADV 剛性容量上限
    capped_shares: Optional[float]     # 截斷後的安全開倉股數
    capped_notional: Optional[float]   # 截斷後的安全開倉金額 ($)
    max_safe_single_order_shares: Optional[float] # 單筆演算法拆單安全上限 (0.2% ADV)
    narrative: str                     # 衝擊分析報告
    diagnostics: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ExecutionCostEngine:
    """執行層非線性衝擊成本與流動性約束引擎"""

    # 衝擊係數：唯一校準在 core.trading_constants (IMPACT_ETA/IMPACT_GAMMA)。
    ETA_TEMP = IMPACT_ETA              # 相容舊屬性名；數值由 SSOT 決定 (0.60)
    ALPHA_PERM = 0.5 * IMPACT_GAMMA    # 永久項實際乘上的係數 ½γ (0.15)
    MAX_ADV_PCT = 0.02  # 單日安全開倉上限：ADV 2.0%（容量約束，與校準無關）
    MAX_SLICING_PCT = 0.002 # 單筆拆單上限：ADV 0.2%

    @classmethod
    def _unavailable(
        cls,
        symbol: str,
        target_notional: float,
        price: float,
        adv_20_shares: float,
        reason: str,
        message: str,
    ) -> "MarketImpactResult":
        return MarketImpactResult(
            symbol=symbol,
            target_shares=0.0,
            target_notional=round(max(0.0, target_notional), 2),
            adv_20_shares=round(max(0.0, adv_20_shares), 2),
            participation_rate=0.0,
            temporary_impact_bps=None,
            permanent_impact_bps=None,
            half_spread_bps=None,
            total_expected_slippage_bps=None,
            available=False,
            status="DATA_UNAVAILABLE",
            unavailable_reason=reason,
            is_liquidity_capped=False,
            capped_shares=None,
            capped_notional=None,
            max_safe_single_order_shares=None,
            narrative=f"【{symbol} 執行層衝擊分析】DATA_UNAVAILABLE: {message}",
            diagnostics=[f"{reason}: {message}"],
        )

    @classmethod
    def calculate_market_impact(
        cls,
        symbol: str,
        target_notional: float,
        price: float,
        adv_20_shares: float,
        daily_volatility: Optional[float] = None,
        max_adv_pct: Optional[float] = None
    ) -> MarketImpactResult:
        """
        計算單一標的之非線性市場衝擊成本與安全容量截斷。

        2026-10-20: 衝擊公式與係數改由 core.trading_constants + TaiwanFrictionEngine
        單一提供：
            cost_per_share = 0.5*tick + eta*sigma*sqrt(Q/ADV)*P + 0.5*gamma*sigma*(Q/ADV)*P
        本引擎只把它換算成 bps 並加上 ADV 容量上限。舊版 η=0.28 / α=0.15 的第二套
        校準已刪除；缺少 daily_volatility 時回傳 DATA_UNAVAILABLE，不再以 2.2% 代打。

        參數:
            symbol: 股票或合約代號
            target_notional: 計劃投資金額 ($)
            price: 當前預期成交價
            adv_20_shares: 20日日均成交股數 (股)
            daily_volatility: 日度波動率 (例 0.02 表示 2%)；缺失即無法計算衝擊
            max_adv_pct: 最大允許佔 ADV 比例 (默認 0.02 即 2%)
        """
        try:
            price = float(price)
            target_notional = float(target_notional)
            adv_20_shares = float(adv_20_shares)
        except (TypeError, ValueError):
            return cls._unavailable(symbol, 0.0, 0.0, 0.0, "INVALID_INPUT", "價格/金額/ADV 不是數值。")

        if not (math.isfinite(price) and price > 0 and math.isfinite(target_notional) and target_notional >= 0):
            return cls._unavailable(
                symbol, target_notional, price, adv_20_shares, "INVALID_INPUT",
                "價格必須為正且有限，計劃金額必須為非負有限值。",
            )
        if not (math.isfinite(adv_20_shares) and adv_20_shares > 0):
            return cls._unavailable(
                symbol, target_notional, price, adv_20_shares, "MISSING_ADV",
                "缺少 20 日均量，無法計算市場衝擊或 ADV 容量上限；不以 100 股代打。",
            )

        cap_ratio = max_adv_pct if max_adv_pct is not None else cls.MAX_ADV_PCT
        target_shares = target_notional / price
        participation_rate = target_shares / adv_20_shares

        # ADV 容量剛性上限（只依賴 ADV/價格/資金，不需要波動率）
        max_allowed_shares = adv_20_shares * cap_ratio
        is_liquidity_capped = target_shares > max_allowed_shares
        capped_shares = max_allowed_shares if is_liquidity_capped else target_shares
        capped_notional = capped_shares * price
        max_safe_single_order_shares = math.floor(adv_20_shares * cls.MAX_SLICING_PCT)

        sigma = None
        if daily_volatility is not None:
            try:
                candidate = float(daily_volatility)
            except (TypeError, ValueError):
                candidate = float("nan")
            if math.isfinite(candidate) and candidate > 0:
                sigma = candidate

        if sigma is None:
            return MarketImpactResult(
                symbol=symbol,
                target_shares=round(target_shares, 2),
                target_notional=round(target_notional, 2),
                adv_20_shares=round(adv_20_shares, 2),
                participation_rate=round(participation_rate, 4),
                temporary_impact_bps=None,
                permanent_impact_bps=None,
                half_spread_bps=None,
                total_expected_slippage_bps=None,
                available=False,
                status="DATA_UNAVAILABLE",
                unavailable_reason="MISSING_VOLATILITY",
                is_liquidity_capped=is_liquidity_capped,
                capped_shares=round(capped_shares, 2),
                capped_notional=round(capped_notional, 2),
                max_safe_single_order_shares=round(max_safe_single_order_shares, 2),
                narrative=(
                    f"【{symbol} 執行層衝擊分析】DATA_UNAVAILABLE: 缺少日波動率，無法計算市場衝擊；"
                    "容量上限仍依 ADV 計算，不以 2.2% 常態波動代打。"
                ),
                diagnostics=["MISSING_VOLATILITY: 未提供 daily_volatility，衝擊數字不存在。"],
            )

        # 唯一實作：與 institutional_friction_engine 相同的每股衝擊公式
        friction = TaiwanFrictionEngine()
        per_share = friction.calculate_market_impact_slippage(
            price, target_shares, adv_20_shares, sigma
        )
        half_spread_bps = (0.5 * friction.get_tick_size(price) / price) * 10000.0
        temp_impact_bps = cls.ETA_TEMP * sigma * math.sqrt(max(0.0, participation_rate)) * 10000.0
        perm_impact_bps = cls.ALPHA_PERM * sigma * participation_rate * 10000.0
        total_slippage_bps = (per_share / price) * 10000.0

        diagnostics = []
        if is_liquidity_capped:
            diagnostics.append(
                f"開倉規模 ({target_shares:.0f}股) 超過 ADV 20日均量 {cap_ratio*100:.1f}% 上限 ({max_allowed_shares:.0f}股)，"
                f"已剛性截斷開倉金額至 ${capped_notional:,.0f}。"
            )
        if total_slippage_bps > 50.0:
            diagnostics.append(f"預期滑價衝擊偏高 ({total_slippage_bps:.1f} bps > 50 bps)，建議採用 TWAP/VWAP 冰山拆單。")

        narrative_parts = [
            f"【{symbol} 執行層衝擊分析】",
            f"計劃金額: ${target_notional:,.0f} ({target_shares:.0f} 股) ｜ 20日均量: {adv_20_shares:,.0f} 股",
            f"市場參與率: {participation_rate*100:.2f}% (法定安全上限: {cap_ratio*100:.1f}%)",
            f"預期執行成本: {total_slippage_bps:.1f} bps "
            f"(半檔: {half_spread_bps:.1f}, 臨時: {temp_impact_bps:.1f}, 永久: {perm_impact_bps:.1f})",
        ]
        if is_liquidity_capped:
            narrative_parts.append(
                f"[緊急警戒] 【流動性容量熔斷】開倉規模過大，強制截斷至安全金額: ${capped_notional:,.0f} ({capped_shares:.0f} 股)！"
            )
        else:
            narrative_parts.append(f"[通過] 【流動性充裕】在安全容量內，建議單筆委託上限 {max_safe_single_order_shares:,.0f} 股。")

        return MarketImpactResult(
            symbol=symbol,
            target_shares=round(target_shares, 2),
            target_notional=round(target_notional, 2),
            adv_20_shares=round(adv_20_shares, 2),
            participation_rate=round(participation_rate, 4),
            temporary_impact_bps=round(temp_impact_bps, 2),
            permanent_impact_bps=round(perm_impact_bps, 2),
            half_spread_bps=round(half_spread_bps, 2),
            total_expected_slippage_bps=round(total_slippage_bps, 2),
            available=True,
            status="success",
            unavailable_reason=None,
            is_liquidity_capped=is_liquidity_capped,
            capped_shares=round(capped_shares, 2),
            capped_notional=round(capped_notional, 2),
            max_safe_single_order_shares=round(max_safe_single_order_shares, 2),
            narrative="\n".join(narrative_parts),
            diagnostics=diagnostics
        )

    @classmethod
    def apply_portfolio_liquidity_constraints(
        cls,
        symbols: List[str],
        weights: List[float],
        prices: List[float],
        adv_20_shares: List[float],
        portfolio_capital: float,
        max_adv_pct: float = 0.02,
        daily_volatilities: Optional[List[float]] = None,
        max_single_weight: Optional[float] = None,
    ) -> Tuple[List[float], Dict[str, Any]]:
        """
        對投資組合優化後的權重矩陣應用流動性容量約束，
        若有標的被削平，將多餘資本平滑溢出（Spillover）再分配至未超標標的。

        參數:
            symbols: 標的代號列表
            weights: 原始優化權重 (加總為 1.0)
            prices: 各標的當前價格
            adv_20_shares: 各標的 20日均量 (股)
            portfolio_capital: 投資組合總資金規模 ($)
            max_adv_pct: 單日佔 ADV 最大比例 (默認 0.02)
            daily_volatilities: 各標的實測日波動率；缺值時該標的的衝擊回
                DATA_UNAVAILABLE（權重約束不受影響）
        """
        n = len(symbols)
        if n == 0 or portfolio_capital <= 0:
            return weights, {"status": "NO_CAPITAL_OR_SYMBOLS"}

        # 計算各標的允許的最大資金上限
        # 2026-10-11 修復(P0-7, 深度審計): 舊碼 `max(0.005, max_notionals[i]/capital)` 是硬編碼
        #   0.5% 權重「地板」—— 它無條件覆蓋真實 ADV 容量上限。實測 [2330,2454] w=[0.5,0.5],
        #   price=1000, adv=1000股, capital=1e7, max_adv_pct=0.02 時真實上限為 0.002，
        #   舊碼輸出 [0.005,0.005] → 每檔超限 2.50 倍，且 any_capped=True 仍照常回報，
        #   報表看起來完全合規(靜默違反剛性約束)。改為忠實反映 ADV 容量，不設人工地板。
        max_notionals = [adv_20_shares[i] * max_adv_pct * prices[i] for i in range(n)]
        max_weights = [max_notionals[i] / portfolio_capital for i in range(n)]
        if max_single_weight is not None and max_single_weight > 0:
            max_weights = [min(mw, float(max_single_weight)) for mw in max_weights]

        constrained_weights = list(weights)
        is_capped = [False] * n
        impact_results = []

        # 迭代修剪與溢出再分配 (最多 5 次收斂)
        for _ in range(5):
            excess_weight = 0.0
            unconstrained_indices = []

            for i in range(n):
                if constrained_weights[i] > max_weights[i]:
                    excess_weight += (constrained_weights[i] - max_weights[i])
                    constrained_weights[i] = max_weights[i]
                    is_capped[i] = True
                elif not is_capped[i]:
                    unconstrained_indices.append(i)

            if excess_weight <= 1e-6 or not unconstrained_indices:
                break

            # 將多餘權重按原始比例再分配給未受限的標的
            unc_sum = sum(constrained_weights[i] for i in unconstrained_indices)
            if unc_sum > 0:
                for i in unconstrained_indices:
                    constrained_weights[i] += excess_weight * (constrained_weights[i] / unc_sum)
            else:
                # 若無權重比例，均分
                for i in unconstrained_indices:
                    constrained_weights[i] += excess_weight / len(unconstrained_indices)

        # 2026-09-29 修復(debug-deep9): 舊碼無條件歸一到 1.0 — (a)優化器刻意留的現金緩衝
        #   (total<1)被悄悄槓桿化回 100% 且 cash_weight 回報不同步; (b)全部標的已 cap 時,
        #   renormalize 把已 cap 權重放大超過 ADV 上限(靜默違反剛性約束)。
        #   改: 僅在超額(total>1)時收斂回 1.0; 不足額即為現金緩衝, 保留。
        total_w = sum(constrained_weights)
        if total_w > 1.0 + 1e-9:
            constrained_weights = [round(w / total_w, 4) for w in constrained_weights]

        # 產出衝擊報告（波動率缺值時回 DATA_UNAVAILABLE，不以常數代打）
        for i in range(n):
            alloc_notional = portfolio_capital * constrained_weights[i]
            vol = (
                daily_volatilities[i]
                if daily_volatilities is not None and i < len(daily_volatilities)
                else None
            )
            res = cls.calculate_market_impact(
                symbol=symbols[i],
                target_notional=alloc_notional,
                price=prices[i],
                adv_20_shares=adv_20_shares[i],
                daily_volatility=vol,
                max_adv_pct=max_adv_pct
            )
            impact_results.append(res.to_dict())

        return constrained_weights, {
            "any_capped": any(is_capped),
            "capped_symbols": [symbols[i] for i in range(n) if is_capped[i]],
            "impact_details": impact_results
        }

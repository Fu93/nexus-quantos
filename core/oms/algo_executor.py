# -*- coding: utf-8 -*-
"""
core/oms/algo_executor.py - 智慧演算法執行調度器 (Execution Management System, EMS)
================================================================================
實作頂級自營部之母單智慧拆解與子單執行調度：
1. Almgren-Chriss 衝擊最小化最佳執行軌跡排程 (Optimal Execution Trajectory)。
2. 線性 TWAP 時間切片與日內動態量能跟隨 (Volume Curve VWAP)。
3. 微觀結構自適應動態掛單 (Adaptive Microstructure Pegging, Cartea & Jaimungal 模型):
   - 基於 L2/MBO 訂單簿排隊佇列深度、Microprice 微觀價格與訂單流不平衡量 (OFI)。
   - 考量知情交易毒性 (VPIN / Adverse Selection Risk)，動態切換：
     * 高毒性或逆向巨單 (Toxicity Spike)：退居深層被動防守掛單 (Deep Passive Pegging) 或暫停。
     * 低毒性且有利流動性 (Favorable Liquidity)：最佳買賣盤被動咬合 (Best Bid/Ask Pegging) 或主動跨價差獵取 (Spread Crossing)。
4. 自動生成具備父子單層級 (Parent-Child Hierarchy) 的子委託單鏈。

參考理論：
- Cartea, A., & Jaimungal, S. (2015). Algorithmic and High-Frequency Trading.
- Cartea, A., Jaimungal, S., & Ricci, J. (2018). High-Frequency Trading with Short-Term Alpha and Adverse Selection.
- Easley, D., López de Prado, M., & O'Hara, M. (2012). Flow Toxicity and Liquidity in a High-Frequency World.
"""

import logging
from typing import List, Dict, Any, Optional
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

from core.oms.order import Order, OrderStatus, OrderAction, OrderPriceType, ExecutionAlgoType
from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine
from core.tick_mesh import round_to_tick, tick_step, tw_tick_flags
from core.mbo_orderbook_engine import L2Snapshot
# 2026-10-12 SSOT: 券商折讓自單一事實來源取用 (0.60)。舊碼本地硬編 0.30,
#   使 Almgren-Chriss 的執行成本/滑價/VaR 系統性低估約 50%。
from core.trading_constants import DEFAULT_BROKER_DISCOUNT


@dataclass
class MicrostructureTacticalAdvice:
    """微觀結構動態戰術建議"""
    target_price: float
    tactical_action: str             # "PASSIVE_PEG", "DEEP_DEFENSE", "CROSS_SPREAD", "PAUSE_EXECUTION"
    suggested_order_type: OrderPriceType
    imbalance_ratio: float
    toxicity_score: float
    queue_depth_ahead: int
    price_drift_ticks: int
    rationale: str
    details: Dict[str, Any] = field(default_factory=dict)


class AdaptiveMicrostructurePegger:
    """
    微觀結構自適應掛單調度器 (Cartea-Jaimungal Adverse Selection Mitigation)
    ========================================================================
    針對即將送出的子單切片，根據即時 L2Snapshot 微觀結構訊號動態計算最優限價與戰術。
    """

    @classmethod
    def evaluate_tactical_peg(
        cls,
        order: Order,
        l2_snapshot: L2Snapshot,
        toxicity_threshold: float = 0.65,
        imbalance_skew_threshold: float = 0.40,
        urgency_factor: float = 1.0
    ) -> MicrostructureTacticalAdvice:
        """
        評估該子單在當前微觀盤口下的最優掛單點位與戰術。
        """
        side = order.action
        bids = l2_snapshot.bids
        asks = l2_snapshot.asks

        # 邊界保護：若盤口為空，降級為安全基準價
        if not bids or not asks or l2_snapshot.ofi is None:
            return MicrostructureTacticalAdvice(
                target_price=order.price,
                tactical_action="PASSIVE_PEG",
                suggested_order_type=order.order_type,
                imbalance_ratio=0.0,
                toxicity_score=0.0,
                queue_depth_ahead=0,
                price_drift_ticks=0,
                rationale="缺少雙邊深度或相鄰報價，維持原委託價與屬性。"
            )

        best_bid = bids[0].price
        best_ask = asks[0].price
        microprice = l2_snapshot.microprice
        book_imbalance = l2_snapshot.book_imbalance  # (BidVol - AskVol) / (BidVol + AskVol)

        # 1. 估算即時知情交易毒性指標 (Toxicity Score, 結合 OFI 與深度失衡)
        # OFI 為正代表買方主動流湧入，為負代表賣方主動流壓迫
        tot_vol = max(1, l2_snapshot.total_bid_volume + l2_snapshot.total_ask_volume)
        normalized_ofi = max(-1.0, min(1.0, l2_snapshot.ofi / tot_vol)) if tot_vol > 0 else 0.0

        # 當做買方 (BUY 或空單回補 BUY_TO_COVER) 時，嚴重的負向 OFI 與負向 book_imbalance
        # 代表有知情大賣單狂砸 (Adverse Selection)
        is_buy_side = side in (OrderAction.BUY, OrderAction.BUY_TO_COVER)
        if is_buy_side:
            toxicity_score = max(0.0, -normalized_ofi * 0.6 - book_imbalance * 0.4)
            favorable_imbalance = book_imbalance > imbalance_skew_threshold
        else: # SELL / SHORT_SELL
            toxicity_score = max(0.0, normalized_ofi * 0.6 + book_imbalance * 0.4)
            favorable_imbalance = book_imbalance < -imbalance_skew_threshold

        # 2. 微觀結構自適應戰術決策 (Cartea-Jaimungal 模型)
        # 情境 A: 毒性尖峰 (Toxicity Spike) -> 掠食者狂砸，若掛在買一會被逆向選擇擊穿
        if toxicity_score >= toxicity_threshold and urgency_factor < 1.5:
            # 戰術：退居深層被動防守掛單 (例如 Best Bid 向下退 1~2 檔)
            if is_buy_side:
                safe_price = tick_step(best_bid, -2, **tw_tick_flags(order.stock_id))
                queue_depth = sum(b.total_volume for b in bids[:2])
            else:
                safe_price = tick_step(best_ask, 2, **tw_tick_flags(order.stock_id))
                queue_depth = sum(a.total_volume for a in asks[:2])

            return MicrostructureTacticalAdvice(
                target_price=safe_price,
                tactical_action="DEEP_DEFENSE",
                suggested_order_type=OrderPriceType.LMT,
                imbalance_ratio=book_imbalance,
                toxicity_score=round(toxicity_score, 4),
                queue_depth_ahead=queue_depth,
                price_drift_ticks=-2 if is_buy_side else 2,
                rationale=f"高知情交易毒性 ({toxicity_score:.2f} >= {toxicity_threshold})，啟動深層被動防守掛單防逆向選擇。"
            )

        # 情境 B: 急迫性極高，或微觀價格強烈偏向對手盤 (>=85% 價差) 且流動性有利 -> 主動跨價差成交
        # (註: microprice 為 bid/ask 凸組合，必然介於 [best_bid, best_ask]，舊式 > best_ask 永不成立)
        spread = max(1e-9, best_ask - best_bid)
        strong_buy_micro = favorable_imbalance and microprice >= best_bid + 0.85 * spread
        strong_sell_micro = favorable_imbalance and microprice <= best_ask - 0.85 * spread
        if urgency_factor >= 2.0 or (is_buy_side and strong_buy_micro) or ((not is_buy_side) and strong_sell_micro):
            target_price = best_ask if is_buy_side else best_bid
            return MicrostructureTacticalAdvice(
                target_price=target_price,
                tactical_action="CROSS_SPREAD",
                suggested_order_type=OrderPriceType.LMT,
                imbalance_ratio=book_imbalance,
                toxicity_score=round(toxicity_score, 4),
                queue_depth_ahead=0,
                price_drift_ticks=1 if is_buy_side else -1,
                rationale="高執行急迫度或微觀價格突破價差門檻，採主動跨價差立即鎖定成交。"
            )

        # 情境 C: 常態最佳排隊掛單 (Passive Queue Pegging)
        if is_buy_side:
            # 咬合最佳買價
            target_price = best_bid
            queue_depth = bids[0].total_volume
        else:
            # 咬合最佳賣價
            target_price = best_ask
            queue_depth = asks[0].total_volume

        return MicrostructureTacticalAdvice(
            target_price=target_price,
            tactical_action="PASSIVE_PEG",
            suggested_order_type=OrderPriceType.LMT,
            imbalance_ratio=book_imbalance,
            toxicity_score=round(toxicity_score, 4),
            queue_depth_ahead=queue_depth,
            price_drift_ticks=0,
            rationale="微觀盤口處於常態，以最佳報價排隊等待流動性提供 (Passive Maker)。"
        )


class AlgoExecutor:
    """演算法執行調度器"""

    @staticmethod
    def allocate_quantity_conserving(total_qty: int, weights: List[float]) -> List[int]:
        """
        將總股數依權重分配為整數切片，且總和**嚴格等於** total_qty（最大餘數法 Hamilton）。

        2026-10-10 修復(核心孤兒模組研究 O-1):
          舊碼對每一切片獨立 `int(round(trade_shares))`，並直接丟棄 trade_shares<=0 的切片，
          兩者都會讓「母單總量 = 子單切片總和」失效。實測 6 切片下 4/5 筆母單出現 ±1 股漂移，
          而部位守恒與事後對帳（含 PostTradeTCA）皆依賴此不變量。
          本分配器為唯一進出口：小數餘量一律由最大餘數承接，不做四捨五入丟棄。

        Args:
            total_qty: 母單總量（整數）
            weights: 各切片權重（可為小數，僅相對比例有意義）

        Returns:
            與 weights 等長的整數列表，總和必等於 total_qty（total_qty<=0 時全為 0）
        """
        total_qty = int(total_qty)
        n = len(weights)
        if n == 0:
            return []
        if total_qty <= 0:
            return [0] * n

        def _safe_weight(value) -> float:
            """權重清洗: 非數值 / NaN / Inf 一律視為 0。

            2026-10-10 邊界審計: 舊寫法只擋 None，遇到 Inf 權重會讓
            weight_sum = inf → raw = inf/inf = NaN → int(NaN) 丟 ValueError，
            整條拆單流程崩潰；NaN 權重則會靜默傳染到後續比較。
            """
            if value is None:
                return 0.0
            try:
                w = float(value)
            except (TypeError, ValueError) as e:
                # 2026-10-18 (靜默失敗可觀測化): 權重被歸零會改變各子單配額，
                #   下單路徑不得無痕；仍歸零 (安全) 但留下原始值與原因。
                logger.warning(
                    "allocate_quantity_conserving INVALID_WEIGHT value=%r error=%s: %s",
                    value, type(e).__name__, e
                )
                return 0.0
            if w != w or w in (float("inf"), float("-inf")):  # NaN 或 Inf
                logger.warning(
                    "allocate_quantity_conserving NON_FINITE_WEIGHT value=%r (treated as 0)", value
                )
                return 0.0
            if w < 0.0:
                logger.warning(
                    "allocate_quantity_conserving NEGATIVE_WEIGHT value=%r (clamped to 0)", value
                )
            return max(0.0, w)

        clean = [_safe_weight(w) for w in weights]
        if sum(clean) <= 0.0:
            clean = [1.0] * n

        # 2026-10-10 邊界審計(第二次 Inf 獵捕): 即使逐個權重都有限，
        #   sum([1e308, 1e308]) 仍會溢位成 inf → raw = inf/inf = NaN → int(NaN) 崩潰。
        #   先以最大值正規化（max 必為 1.0），總和便永不溢位。
        peak = max(clean)
        if peak > 0.0:
            clean = [w / peak for w in clean]

        weight_sum = sum(clean)
        raw = [total_qty * w / weight_sum for w in clean]
        alloc = [int(x) for x in raw]
        remainder = total_qty - sum(alloc)

        if remainder > 0:
            # 餘數依「小數部分」由大到小逐片補 1（最大餘數法），保證不多不少
            order = sorted(range(n), key=lambda i: raw[i] - alloc[i], reverse=True)
            for k in range(remainder):
                alloc[order[k % n]] += 1
        elif remainder < 0:
            # 向下取整理論上不會超額，此為防禦性回補
            order = sorted(range(n), key=lambda i: alloc[i], reverse=True)
            for k in range(-remainder):
                idx = order[k % n]
                if alloc[idx] > 0:
                    alloc[idx] -= 1

        return alloc

    @classmethod
    def decompose_order_almgren_chriss(
        cls,
        parent_order: Order,
        duration_minutes: float = 240.0,
        num_slices: int = 12,
        execution_mode: str = "SWING",
        risk_aversion: float = 1e-7,
        broker_discount: float = DEFAULT_BROKER_DISCOUNT,
        *,
        adv_override: Optional[float] = None,
        vol_override: Optional[float] = None,
    ) -> List[Order]:
        """
        將母單依據 Almgren-Chriss 模型分解為 N 筆子單切片。
        """
        parent_order.algo_type = ExecutionAlgoType.ALMGREN_CHRISS
        parent_order.total_slices = num_slices

        traj_res = OptimalExecutionTrajectoryEngine.solve_trajectory(
            symbol=parent_order.stock_id,
            total_shares=parent_order.quantity,
            side=parent_order.action.value,
            execution_mode=execution_mode,
            duration_minutes=duration_minutes,
            num_slices=num_slices,
            risk_aversion=risk_aversion,
            broker_discount=broker_discount,
            price_override=parent_order.price,
            adv_override=adv_override,
            vol_override=vol_override,
        )

        # 2026-10-10 修復(核心孤兒模組研究 O-1): 切片量改由最大餘數法統一分配，
        #   保證「母單總量 = 子單切片總和」，不再逐片四捨五入造成漂移。
        slices = [s for s in traj_res.slices if s.trade_shares and s.trade_shares > 0]
        if not slices:
            return []
        qty_alloc = cls.allocate_quantity_conserving(
            parent_order.quantity, [float(s.trade_shares) for s in slices]
        )

        child_orders: List[Order] = []
        for s, child_qty in zip(slices, qty_alloc):
            if child_qty <= 0:
                continue
            child_id = f"CHLD-{parent_order.order_id[-6:]}-{s.step:02d}"
            c_details = dict(parent_order.details)
            c_details.update({
                "time_minutes": s.time_minutes,
                "expected_bps": s.temp_impact_bps + s.perm_impact_bps,
                "est_commission": s.broker_commission,
                "est_tax": s.transaction_tax
            })
            child_order = Order(
                order_id=child_id,
                stock_id=parent_order.stock_id,
                action=parent_order.action,
                quantity=child_qty,
                price=round_to_tick(s.discrete_tick_price, **tw_tick_flags(parent_order.stock_id)),
                status=OrderStatus.PENDING,
                order_type=parent_order.order_type,
                algo_type=ExecutionAlgoType.ALMGREN_CHRISS,
                parent_order_id=parent_order.order_id,
                slice_index=s.step,
                total_slices=num_slices,
                details=c_details
            )
            child_orders.append(child_order)

        return child_orders

    @classmethod
    def decompose_order_twap(
        cls,
        parent_order: Order,
        duration_minutes: float = 120.0,
        num_slices: int = 10,
        interval_minutes: float = 12.0
    ) -> List[Order]:
        """
        將母單均勻分解為 N 筆 TWAP 時間切片子單。
        """
        num_slices = max(1, int(num_slices))
        parent_order.algo_type = ExecutionAlgoType.TWAP
        parent_order.total_slices = num_slices

        total_qty = parent_order.quantity
        base_slice_qty = total_qty // num_slices
        remainder = total_qty % num_slices

        child_orders: List[Order] = []
        for i in range(1, num_slices + 1):
            qty = base_slice_qty + (remainder if i == num_slices else 0)
            if qty <= 0:
                continue
            child_id = f"TWAP-{parent_order.order_id[-6:]}-{i:02d}"
            c_details = dict(parent_order.details)
            c_details["scheduled_minute"] = (i - 1) * interval_minutes
            child_order = Order(
                order_id=child_id,
                stock_id=parent_order.stock_id,
                action=parent_order.action,
                quantity=qty,
                price=parent_order.price,
                status=OrderStatus.PENDING,
                order_type=parent_order.order_type,
                algo_type=ExecutionAlgoType.TWAP,
                parent_order_id=parent_order.order_id,
                slice_index=i,
                total_slices=num_slices,
                details=c_details
            )
            child_orders.append(child_order)

        return child_orders

    @classmethod
    def apply_adaptive_microstructure_pegging(
        cls,
        child_order: Order,
        l2_snapshot: L2Snapshot,
        urgency_factor: float = 1.0
    ) -> MicrostructureTacticalAdvice:
        """
        對即將送出執行的子單切片套用微觀結構動態調校。
        更新委託價格並附帶微觀戰術細節。
        """
        advice = AdaptiveMicrostructurePegger.evaluate_tactical_peg(
            order=child_order,
            l2_snapshot=l2_snapshot,
            urgency_factor=urgency_factor
        )

        child_order.price = round_to_tick(advice.target_price, **tw_tick_flags(child_order.stock_id))
        child_order.order_type = advice.suggested_order_type
        child_order.details["tactical_advice"] = {
            "action": advice.tactical_action,
            "rationale": advice.rationale,
            "toxicity_score": advice.toxicity_score,
            "imbalance_ratio": advice.imbalance_ratio,
            "queue_depth_ahead": advice.queue_depth_ahead
        }
        return advice

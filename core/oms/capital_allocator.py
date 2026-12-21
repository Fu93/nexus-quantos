# -*- coding: utf-8 -*-
"""
core/oms/capital_allocator.py
================================================================================
多標的並發資金競態分配器 (Concurrent Capital Allocator & Race Scheduler)
================================================================================
解決量化交易中「開盤瞬間/急拉穿價多檔標的同時觸發 SIGNAL_PENDING 時，平庸標的搶佔
資金導致頂級阿爾法標的被拒之逆向選擇漏洞 (Capital Allocation Adverse Selection)」。

核心設計：
1. 競態優先級評分模型 (Competitive Priority Scoring):
   Score = w_ic * RankIC + w_win * WinRate + w_rr * min(RR, 5.0) + w_str * SignalStrength
   動態融合滾動 Rank IC、預期勝率、淨盈虧比與多策略共振強度。
2. 資金水位與總曝險競態排程 (Dynamic Exposure & Capital Scheduling):
   - 依優先級降序排序 (Highest Quality First)，高勝率、高 Rank IC 優先分配。
   - 遵守帳戶總曝險 50% 上限與單票 20% 資金上限。
   - 支援動態降規配額 (Graceful Degradation):
     * 現貨買進: 若剩餘額度不足以全額買進，但在風險範圍內可降規買進零股 (>= 1 股)。
     * 融券放空: 嚴守台股法規，必須向下取整至 1,000 股整張，若額度不足 1,000 股則拒絕放空。
3. 微批次開盤窗口聚集器 (MicroBatchRaceAccumulator):
   支援將開盤瞬間或突發 50ms~200ms 窗口內觸發的穿價事件聚合成微批次並行競態裁決。
================================================================================
"""

import time
import math
import logging
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional
from datetime import datetime

from core.oms.order import OrderAction
from core.oms.policy import MAX_SINGLE_POSITION_PCT, MAX_TOTAL_EXPOSURE_PCT
from core.trading_constants import commission_rate, BROKER_MIN_COMMISSION_TWD, sell_tax_rate

logger = logging.getLogger("oms.capital_allocator")


@dataclass
class AllocationCandidate:
    """參與資金競態之候選委託標的"""
    symbol: str
    action: OrderAction
    price: float
    shares: int
    stop_price: float = 0.0
    tp1_price: Optional[float] = None
    rank_ic: float = 0.0                  # 該標的或因子群動態 Rank IC
    win_rate: float = 0.50                # 模型或歷史預期勝率 (0.0~1.0)
    reward_risk: float = 1.5              # 預估淨盈虧比
    signal_strength: float = 1.0          # 訊號共振強度 (如 MACD 策略分 1.0~3.0)
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp_ns: int = field(default_factory=time.time_ns)
    priority_score: float = 0.0           # 最終計算之綜合優先級得分


@dataclass
class AllocationDecision:
    """單一標的資金競態分配決策結果"""
    symbol: str
    action: OrderAction
    requested_shares: int
    allocated_shares: int
    allocated_amount: float
    allowed: bool
    priority_rank: int
    priority_score: float
    is_partially_scaled: bool
    rejection_reason: str = ""
    details: Dict[str, Any] = field(default_factory=dict)


class ConcurrentCapitalAllocator:
    """
    多標的並發資金競態分配器
    """
    def __init__(
        self,
        weight_rank_ic: float = 0.35,
        weight_win_rate: float = 0.35,
        weight_reward_risk: float = 0.20,
        weight_signal_strength: float = 0.10,
        max_total_exposure_pct: float = MAX_TOTAL_EXPOSURE_PCT,
        max_single_position_pct: float = MAX_SINGLE_POSITION_PCT
    ):
        self.w_ic = weight_rank_ic
        self.w_win = weight_win_rate
        self.w_rr = weight_reward_risk
        self.w_str = weight_signal_strength
        self.max_total_exposure_pct = max_total_exposure_pct
        self.max_single_position_pct = max_single_position_pct

    def compute_priority_score(self, cand: AllocationCandidate) -> float:
        """
        計算單一候選標的的綜合品質優先級分數。
        分數越高，在資金有限時越具備優先開倉特權。
        """
        # Rank IC 映射 (負 IC 截斷為 0，正 IC 放大到 0~10 分)
        ic_score = max(0.0, float(cand.rank_ic)) * 10.0
        # 勝率映射 (50% 為 5分，70% 為 7分，最大 10分)
        win_score = max(0.0, min(1.0, float(cand.win_rate))) * 10.0
        # 盈虧比映射 (1.5R 為 3分，3.0R 為 6分，封頂 5.0R -> 10分)
        rr_score = max(0.0, min(5.0, float(cand.reward_risk))) * 2.0
        # 訊號共振強度映射 (1.0~3.0 映射為 3.3~10分)
        str_score = max(0.0, min(3.0, float(cand.signal_strength))) * (10.0 / 3.0)

        total_score = (
            self.w_ic * ic_score +
            self.w_win * win_score +
            self.w_rr * rr_score +
            self.w_str * str_score
        )
        return round(total_score, 4)

    def allocate_batch(
        self,
        candidates: List[AllocationCandidate],
        total_equity: float,
        available_cash: float,
        current_invested_capital: float,
        allow_partial_scaling: bool = True
    ) -> List[AllocationDecision]:
        """
        對一批競態候選標的執行資金水位與曝險配額分配。
        
        步驟：
        1. 計算每筆優先級分數，由高至低嚴格排序。
        2. 計算可用現金與剩餘總曝險額度：
           rem_exposure_cap = total_equity * max_total_exposure_pct - current_invested_capital
           rem_cash = available_cash
        3. 依優先級逐筆滿足：
           - 單票上限截斷 (max_single = total_equity * 20%)
           - 若剩餘資金/曝險充足，全額核准。
           - 若剩餘資金/曝險不足，但大於最小安全單位：
             * 現貨買進: 降規核准零股 (>= 1 股)。
             * 融券放空: 嚴格依台股法規截斷至 1,000 股整張，若不足 1,000 股則阻擋。
           - 若剩餘額度小於最小單位，標記阻擋原因並拒絕。
        """
        if not candidates:
            return []

        # 2026-10-17 修復(獨立探針 probe_friction): 舊碼只擋 total_equity <= 0，+inf 會一路
        #   通過 → max_single_notional = inf → `req_notional > inf` 恆為 False，單一標的 20%
        #   上限被靜默停用；nan 則讓所有比較失去意義。非有限淨值一律 fail-closed（全面拒絕開倉）。
        if not math.isfinite(total_equity) or total_equity <= 0:
            logger.error("[CapitalAllocator] 帳戶淨值小於等於 0 或非有限數值，全面拒絕開倉")
            return [
                AllocationDecision(
                    symbol=c.symbol,
                    action=c.action,
                    requested_shares=c.shares,
                    allocated_shares=0,
                    allocated_amount=0.0,
                    allowed=False,
                    priority_rank=i + 1,
                    priority_score=0.0,
                    is_partially_scaled=False,
                    rejection_reason=(
                        f"INVALID_EQUITY: 帳戶淨值小於等於 0 或非有限數值 (收到 {total_equity!r})"
                    )
                )
                for i, c in enumerate(candidates)
            ]

        # 1. 評分並排序 (品質高者排前面，同分者先到先得)
        scored_candidates: List[AllocationCandidate] = []
        for cand in candidates:
            cand.priority_score = self.compute_priority_score(cand)
            scored_candidates.append(cand)

        # 依 priority_score 降序排序；同分時依 timestamp_ns 升序
        sorted_candidates = sorted(
            scored_candidates,
            key=lambda c: (-c.priority_score, c.timestamp_ns)
        )

        max_exposure_cap = total_equity * self.max_total_exposure_pct
        rem_exposure_quota = max(0.0, max_exposure_cap - current_invested_capital)
        rem_cash = max(0.0, available_cash)
        max_single_notional = total_equity * self.max_single_position_pct

        decisions: List[AllocationDecision] = []

        for rank, cand in enumerate(sorted_candidates, start=1):
            sym = cand.symbol
            # 2026-10-17 修復(獨立探針 probe_friction): 舊碼 `max(0.01, float(cand.price))`
            #   把 NaN/非有限價格偽造成 0.01 元，再以「捏造價」核准委託（違反本專案
            #   「嚴禁合成價格」紅線）；`int(cand.shares)` 對 NaN/inf 直接拋例外，讓整個
            #   競態批次陪葬。改為先驗證有限性，任一項非有限即 fail-closed 拒絕該筆。
            try:
                raw_price = float(cand.price)
            except (TypeError, ValueError):
                raw_price = float("nan")
            try:
                raw_shares = float(cand.shares)
            except (TypeError, ValueError):
                raw_shares = float("nan")

            price_is_usable = math.isfinite(raw_price) and raw_price > 0.0
            shares_is_usable = math.isfinite(raw_shares) and raw_shares >= 1.0
            price = raw_price if price_is_usable else 0.0
            req_shares = int(raw_shares) if math.isfinite(raw_shares) else 0
            is_short = (cand.action == OrderAction.SHORT_SELL)

            if not price_is_usable or not shares_is_usable:
                decisions.append(AllocationDecision(
                    symbol=sym,
                    action=cand.action,
                    requested_shares=req_shares,
                    allocated_shares=0,
                    allocated_amount=0.0,
                    allowed=False,
                    priority_rank=rank,
                    priority_score=cand.priority_score,
                    is_partially_scaled=False,
                    rejection_reason=(
                        f"INVALID_INPUT: 股數或價格無效 (price={cand.price!r}, shares={cand.shares!r})"
                    )
                ))
                continue

            # 2. 檢驗單票 20% 資金上限約束
            target_shares = req_shares
            req_notional = target_shares * price
            # 2026-10-17: 天量股數 × 價格可能溢位成 inf，同樣屬不可下單的輸入 → fail-closed。
            if not math.isfinite(req_notional):
                decisions.append(AllocationDecision(
                    symbol=sym,
                    action=cand.action,
                    requested_shares=req_shares,
                    allocated_shares=0,
                    allocated_amount=0.0,
                    allowed=False,
                    priority_rank=rank,
                    priority_score=cand.priority_score,
                    is_partially_scaled=False,
                    rejection_reason="INVALID_INPUT: 委託名目曝險非有限數值"
                ))
                continue
            is_scaled_by_single_cap = False
            if req_notional > max_single_notional:
                is_scaled_by_single_cap = True
                if is_short:
                    target_shares = int(math.floor(max_single_notional / price / 1000.0)) * 1000
                else:
                    target_shares = int(math.floor(max_single_notional / price))

            if target_shares <= 0:
                decisions.append(AllocationDecision(
                    symbol=sym,
                    action=cand.action,
                    requested_shares=req_shares,
                    allocated_shares=0,
                    allocated_amount=0.0,
                    allowed=False,
                    priority_rank=rank,
                    priority_score=cand.priority_score,
                    is_partially_scaled=False,
                    rejection_reason=f"SINGLE_POSITION_CAP_EXCEEDED: 單票金額超過 {self.max_single_position_pct*100:.0f}% 上限且無法分配最小單位"
                ))
                continue

            # 3. 計算該筆委託所需的名目曝險與現金
            # 放空: 曝險為 notional，現金需 90% 保證金 + 摩擦稅費
            # 買進: 曝險為 notional，現金需 100% 價款 + 手續費
            comm_rate = commission_rate()
            tax_r = sell_tax_rate(code=sym)
            est_comm = max(BROKER_MIN_COMMISSION_TWD, target_shares * price * comm_rate)
            if is_short:
                est_tax = target_shares * price * tax_r
                needed_cash = (target_shares * price * 0.90) + est_comm + est_tax
            else:
                needed_cash = (target_shares * price) + est_comm
            needed_exposure = target_shares * price

            # 4. 檢驗資金與總曝險剩餘額度
            can_fully_fund = (needed_cash <= rem_cash) and (needed_exposure <= rem_exposure_quota)

            if can_fully_fund:
                # 全額批准
                allocated_shares = target_shares
                allocated_amt = allocated_shares * price
                rem_cash -= needed_cash
                rem_exposure_quota -= needed_exposure

                decisions.append(AllocationDecision(
                    symbol=sym,
                    action=cand.action,
                    requested_shares=req_shares,
                    allocated_shares=allocated_shares,
                    allocated_amount=round(allocated_amt, 2),
                    allowed=True,
                    priority_rank=rank,
                    priority_score=cand.priority_score,
                    is_partially_scaled=is_scaled_by_single_cap,
                    rejection_reason="",
                    details={
                        "needed_cash": round(needed_cash, 2),
                        "remaining_cash": round(rem_cash, 2),
                        "remaining_exposure_quota": round(rem_exposure_quota, 2)
                    }
                ))
            elif allow_partial_scaling:
                # 嘗試動態降規部位尺度 (Graceful Scaling)
                # 可用最大金額受限於 min(可用現金換算股數, 剩餘曝險額度換算股數)
                if is_short:
                    # 放空需 90% 保證金 + 證交稅 + 手續費
                    cash_per_share = price * (0.90 + comm_rate + tax_r)
                    max_shares_prop = int(math.floor(rem_cash / max(0.01, cash_per_share)))
                    max_shares_min_fee = int(math.floor(max(0.0, rem_cash - BROKER_MIN_COMMISSION_TWD) / max(0.01, price * (0.90 + tax_r))))
                    max_shares_by_cash = min(max_shares_prop, max_shares_min_fee)
                    max_shares_by_exp = int(math.floor(rem_exposure_quota / price))
                    max_allowed_shares = min(target_shares, max_shares_by_cash, max_shares_by_exp)
                    # 台股法定放空嚴禁零股: 向下取整至 1000 股
                    allocated_shares = int(math.floor(max_allowed_shares / 1000.0)) * 1000
                else:
                    cash_per_share = price * (1.0 + comm_rate)
                    max_shares_prop = int(math.floor(rem_cash / max(0.01, cash_per_share)))
                    max_shares_min_fee = int(math.floor(max(0.0, rem_cash - BROKER_MIN_COMMISSION_TWD) / max(0.01, price)))
                    max_shares_by_cash = min(max_shares_prop, max_shares_min_fee)
                    max_shares_by_exp = int(math.floor(rem_exposure_quota / price))
                    allocated_shares = min(target_shares, max_shares_by_cash, max_shares_by_exp)

                if allocated_shares > 0:
                    # 重新計提實際消耗現金與曝險
                    actual_comm = max(BROKER_MIN_COMMISSION_TWD, allocated_shares * price * comm_rate)
                    if is_short:
                        actual_tax = allocated_shares * price * tax_r
                        actual_cash = (allocated_shares * price * 0.90) + actual_comm + actual_tax
                    else:
                        actual_cash = (allocated_shares * price) + actual_comm
                    actual_exp = allocated_shares * price

                    rem_cash = max(0.0, rem_cash - actual_cash)
                    rem_exposure_quota = max(0.0, rem_exposure_quota - actual_exp)
                    allocated_amt = allocated_shares * price

                    decisions.append(AllocationDecision(
                        symbol=sym,
                        action=cand.action,
                        requested_shares=req_shares,
                        allocated_shares=allocated_shares,
                        allocated_amount=round(allocated_amt, 2),
                        allowed=True,
                        priority_rank=rank,
                        priority_score=cand.priority_score,
                        is_partially_scaled=True,
                        rejection_reason="",
                        details={
                            "scaled_down_reason": "CAPITAL_RACE_SCALED: 受限於剩餘資金或總曝險配額，依優先級降規分配",
                            "needed_cash": round(actual_cash, 2),
                            "remaining_cash": round(rem_cash, 2),
                            "remaining_exposure_quota": round(rem_exposure_quota, 2)
                        }
                    ))
                else:
                    # 無法分配最小單位
                    reason = (
                        f"REJECT_CAPITAL_PREEMPTION: 資金池或 50% 總曝險額度已被更高優先級標的分配完畢 "
                        f"(剩餘現金 {rem_cash:,.0f} 元, 剩餘曝險額度 {rem_exposure_quota:,.0f} 元不足以建立最小單位)"
                    )
                    decisions.append(AllocationDecision(
                        symbol=sym,
                        action=cand.action,
                        requested_shares=req_shares,
                        allocated_shares=0,
                        allocated_amount=0.0,
                        allowed=False,
                        priority_rank=rank,
                        priority_score=cand.priority_score,
                        is_partially_scaled=False,
                        rejection_reason=reason
                    ))
            else:
                # 不允許縮減部位且資金不足，直接拒絕
                reason = "REJECT_INSUFFICIENT_FUNDS_NO_SCALING: 資金或總曝險額度不足且禁止部分建倉"
                decisions.append(AllocationDecision(
                    symbol=sym,
                    action=cand.action,
                    requested_shares=req_shares,
                    allocated_shares=0,
                    allocated_amount=0.0,
                    allowed=False,
                    priority_rank=rank,
                    priority_score=cand.priority_score,
                    is_partially_scaled=False,
                    rejection_reason=reason
                ))

        logger.info(
            f"[CapitalAllocator] 競態分配完成: 候選 {len(candidates)} 筆, "
            f"核准 {sum(1 for d in decisions if d.allowed)} 筆, "
            f"阻擋 {sum(1 for d in decisions if not d.allowed)} 筆"
        )
        return decisions


class MicroBatchRaceAccumulator:
    """
    開盤競價與盤中穿價微批次累積器 (Micro-Batch Race Accumulator)
    在突發微秒/毫秒時間窗（例如開盤 100ms 或同秒內）累積競態事件，
    以消除網路/執行緒搶佔產生的阿爾法逆向選擇。
    """
    def __init__(self, window_sec: float = 0.05, allocator: Optional[ConcurrentCapitalAllocator] = None):
        self.window_sec = max(0.001, window_sec)
        self.allocator = allocator or ConcurrentCapitalAllocator()
        self._buffer: List[AllocationCandidate] = []
        self._first_arrival_time: Optional[float] = None

    def add_candidate(self, cand: AllocationCandidate):
        now = time.perf_counter()
        if self._first_arrival_time is None:
            self._first_arrival_time = now
        self._buffer.append(cand)

    def is_window_expired(self) -> bool:
        if self._first_arrival_time is None or not self._buffer:
            return False
        return (time.perf_counter() - self._first_arrival_time) >= self.window_sec

    def flush_and_allocate(
        self,
        total_equity: float,
        available_cash: float,
        current_invested_capital: float
    ) -> List[AllocationDecision]:
        """結算當前窗口內的所有候選標的並重置計時器"""
        if not self._buffer:
            return []
        batch = list(self._buffer)
        self._buffer.clear()
        self._first_arrival_time = None
        return self.allocator.allocate_batch(
            candidates=batch,
            total_equity=total_equity,
            available_cash=available_cash,
            current_invested_capital=current_invested_capital
        )

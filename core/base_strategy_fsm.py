# -*- coding: utf-8 -*-
"""
core/base_strategy_fsm.py
================================================================================
機構級策略有限狀態機 (Unified Strategy FSM & KeyBar Lifecycle Protocol)
基於量化金融工程不變量與事件驅動架構設計：

四態生命週期：
  FLAT -> SIGNAL_PENDING -> ACTIVE_POSITION -> EXIT -> FLAT

核心守衛機制：
  1. KeyBarTracker: 候選訊號觸發當根鎖定 key_high / key_low。
  2. 突破確認 (Confirmation): 收盤必須突破 key_high 始得轉為 ACTIVE_POSITION (次根開盤成交)。
  3. 結構失效 (Invalidation): 收盤跌破 key_low 即刻作廢 (回到 FLAT)。
  4. 時間半衰與逾時 (Decay & Expiration): 超過 max_signal_bars (預設 5 根) 未突破自動過期。
  5. 避免重複洗訊號 (Signal Churn Elimination)。
================================================================================
"""

from enum import Enum
from dataclasses import dataclass, field, asdict
from typing import List, Dict, Any, Optional


class StrategyState(str, Enum):
    FLAT = "FLAT"                       # 空倉 / 無有效結構
    SIGNAL_PENDING = "SIGNAL_PENDING"   # 候選訊號觸發，鎖定 KeyBar，等待突破確認
    ACTIVE_POSITION = "ACTIVE_POSITION" # 確認突破，持有部位中 (多/空)
    EXIT = "EXIT"                       # 觸發停損/停利/動能轉向，待次根結算


@dataclass
class KeyBarTracker:
    """關鍵 K 線追蹤物件"""
    bar_index: int
    timestamp: str
    key_high: float
    key_low: float
    trigger_price: float
    stop_reference: float
    direction: str = "LONG"             # "LONG" | "SHORT"
    age: int = 0
    max_bars: int = 5                   # 預設 5 根 K 棒生命週期半衰期

    def is_expired(self) -> bool:
        return self.age > self.max_bars

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class FSMTransitionEvent:
    """狀態機躍遷事件紀錄"""
    bar_index: int
    timestamp: str
    from_state: StrategyState
    to_state: StrategyState
    reason: str
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseStrategyFSM:
    """
    通用策略有限狀態機基類。
    所有具備進出場結構之策略（MACD, Wyckoff, Harmonic, Breakout）均可繼承或包裝此狀態機。
    """

    def __init__(
        self,
        strategy_id: str,
        symbol: str = "ASSET",
        max_signal_bars: int = 5,
        stop_atr_multiple: float = 1.0,
        direction: str = "LONG"
    ):
        self.strategy_id = strategy_id
        self.symbol = symbol
        self.max_signal_bars = max_signal_bars
        self.stop_atr_multiple = stop_atr_multiple
        self.direction = direction.upper()

        self.state: StrategyState = StrategyState.FLAT
        self.key_bar: Optional[KeyBarTracker] = None
        self.history_transitions: List[FSMTransitionEvent] = []
        self.entry_intent: Optional[Dict[str, Any]] = None

    def on_bar_close(
        self,
        bar_idx: int,
        timestamp: str,
        high: float,
        low: float,
        close: float,
        atr_val: Optional[float],
        is_candidate_signal: bool,
        exit_condition_met: bool = False
    ) -> StrategyState:
        """
        逐棒收盤事件處理：
        嚴格無前視因果演進。
        """
        atr = atr_val or (close * 0.02)

        # 狀態 1: FLAT
        if self.state == StrategyState.FLAT:
            if is_candidate_signal:
                stop_ref = (low - atr * self.stop_atr_multiple) if self.direction == "LONG" else (high + atr * self.stop_atr_multiple)
                self.key_bar = KeyBarTracker(
                    bar_index=bar_idx,
                    timestamp=timestamp,
                    key_high=high,
                    key_low=low,
                    trigger_price=high if self.direction == "LONG" else low,
                    stop_reference=stop_ref,
                    direction=self.direction,
                    age=0,
                    max_bars=self.max_signal_bars
                )
                self._transition_to(StrategyState.SIGNAL_PENDING, bar_idx, timestamp, "candidate_triggered")

        # 狀態 2: SIGNAL_PENDING
        elif self.state == StrategyState.SIGNAL_PENDING:
            if self.key_bar is None:
                self._transition_to(StrategyState.FLAT, bar_idx, timestamp, "corrupted_key_bar")
                return self.state

            self.key_bar.age += 1

            # 檢驗 1: 結構破位失效 (跌破 key_low / 做空升破 key_high)
            is_broken = (close < self.key_bar.key_low) if self.direction == "LONG" else (close > self.key_bar.key_high)
            if is_broken:
                self._transition_to(StrategyState.FLAT, bar_idx, timestamp, "structure_invalidation")
                self.key_bar = None
                return self.state

            # 檢驗 2: 時間半衰過期 (超過 max_signal_bars)
            if self.key_bar.is_expired():
                self._transition_to(StrategyState.FLAT, bar_idx, timestamp, "signal_expired_time_decay")
                self.key_bar = None
                return self.state

            # 檢驗 3: 收盤確認突破 KeyBar
            is_confirmed = (close > self.key_bar.key_high) if self.direction == "LONG" else (close < self.key_bar.key_low)
            if is_confirmed:
                self.entry_intent = {
                    "signal_bar": bar_idx,
                    "target_fill_bar": bar_idx + 1,
                    "trigger_price": self.key_bar.trigger_price,
                    "stop_price": self.key_bar.stop_reference,
                    "direction": self.direction
                }
                self._transition_to(StrategyState.ACTIVE_POSITION, bar_idx, timestamp, "breakout_confirmed")

        # 狀態 3: ACTIVE_POSITION
        elif self.state == StrategyState.ACTIVE_POSITION:
            if exit_condition_met:
                self._transition_to(StrategyState.EXIT, bar_idx, timestamp, "exit_condition_triggered")

        # 狀態 4: EXIT
        elif self.state == StrategyState.EXIT:
            self._transition_to(StrategyState.FLAT, bar_idx, timestamp, "cleared_to_flat")
            self.key_bar = None
            self.entry_intent = None

        return self.state

    def _transition_to(self, new_state: StrategyState, bar_idx: int, timestamp: str, reason: str):
        evt = FSMTransitionEvent(
            bar_index=bar_idx,
            timestamp=timestamp,
            from_state=self.state,
            to_state=new_state,
            reason=reason
        )
        self.history_transitions.append(evt)
        self.state = new_state

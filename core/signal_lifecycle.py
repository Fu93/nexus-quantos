# -*- coding: utf-8 -*-
"""
core/signal_lifecycle.py
機構級信號生命週期與發條動力半衰期狀態機 (Signal Lifecycle & Mainspring Decay Engine)

理念:
在真實微觀市場中，交易信號具有物理發條般的能量半衰期 (Half-life Decay)。
任何靜態價格區間若脫離了「時效性 (Time Validity)」與「結構未破壞前提 (Structural Invariance)」，
就會淪為盲目逆勢承接的殭屍信號。

兩大核心作廢閥門 (Hard Invalidation Circuit Breakers):
  1. 未踩先噴提前作廢 (Premature Surge Cancellation):
     標的若未回踩進場區間即提前噴出、觸碰或突破第一目標價 (Target 1)，
     隨後的拉回不再是健康的「回踩確認」，而是主力高檔出貨派發 (Distribution)，信號即刻熔斷作廢！
  2. K 線時間棒數半衰期 (Bar Age Half-Life):
     - 1 ~ 2 根 K 棒: FRESH (全新滿格動能，標準部位)
     - 3 ~ 4 根 K 棒: DECAYING (能量半衰，僅限 1/3 先遣偵察倉)
     - >= 5 根 K 棒: EXPIRED_TIME_DECAY (發條能量釋放完畢，自動封存作廢)
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Tuple

class SignalLifeState(str, Enum):
    DATE_MISMATCH = "DATE_MISMATCH"
    FRESH = "FRESH"                                       # 全新信號 (1~2 Bars, 滿格動能)
    DECAYING = "DECAYING"                                 # 發條半衰 (3~4 Bars, 能量衰退)
    TRIGGERED = "TRIGGERED"                               # 已進入回踩區間 (持倉/進場中)
    EXPIRED_TIME_DECAY = "EXPIRED_TIME_DECAY"             # 超過5根K棒未回踩 (發條耗盡過期)
    EXPIRED_TARGET_HIT = "EXPIRED_TARGET_HIT"             # 未踩先噴破目標 (主力出貨防追高套牢作廢)
    EXPIRED_STRUCTURE_BROKEN = "EXPIRED_STRUCTURE_BROKEN" # 尚未進場即提前跌破止損線 (結構破位作廢)

@dataclass
class SignalAuditResult:
    state: SignalLifeState
    bars_elapsed: int
    half_life_ratio: float           # 1.0 (滿格) -> 0.5 (半衰) -> 0.0 (過期)
    is_actionable: bool
    status_label: str                # 人性化標籤 (e.g. "[多] FRESH (Day 1/5)")
    action_directive: str            # 實戰操作指令
    cancellation_reason: str = ""    # 作廢原因說明
    highest_since: float = 0.0
    lowest_since: float = 0.0

class SignalLifecycleEngine:
    @staticmethod
    def last_closed_session(now):
        """Return the most recent TW close observable at the given Taipei time."""
        from core.trading_calendar import current_session_day, previous_trading_day

        today = current_session_day(now)
        if today == now.date() and (now.hour, now.minute) < (13, 30):
            today = previous_trading_day(today)
        return today.isoformat()

    @classmethod
    def audit_publication(cls, signal_date, now):
        """Check the data day before calling a newly generated card fresh.

        The card has no subsequent observations at publication. A timestamp
        mismatch cannot establish whether it triggered or expired in between.
        """
        closed = cls.last_closed_session(now)
        current = signal_date == closed
        state = SignalLifeState.FRESH if current else SignalLifeState.DATE_MISMATCH
        return {
            "state": state.value, "as_of_date": signal_date, "last_closed_session": closed,
            "label": "最近收盤日" if current else "非最近收盤日",
            "directive": "依下方風控狀態判斷" if current else "歷史觀察",
        }

    @staticmethod
    def _normalize_direction(direction: Any) -> str:
        """Normalize string/enum direction values without changing the legacy default."""
        value = getattr(direction, "value", direction)
        normalized = str(value or "LONG").strip().upper()
        if normalized in {"SHORT", "SELL", "空", "空頭"}:
            return "SHORT"
        return "LONG"

    @staticmethod
    def audit_lifecycle(
        entry_low: float,
        entry_high: float,
        stop_loss: float,
        take_profit: float,
        bars_high: List[float],
        bars_low: List[float],
        bars_close: List[float],
        max_valid_bars: int = 5,
        direction: Any = "LONG"
    ) -> SignalAuditResult:
        """
        審計信號自發布以來的生命週期歷程：
          bars_high, bars_low, bars_close: 自信號發布日之後 (不含發布當日) 的歷根 K 棒數據
        """
        direction_name = SignalLifecycleEngine._normalize_direction(direction)
        is_short = direction_name == "SHORT"
        bars_elapsed = len(bars_close)
        
        # 若當日剛發布 (bars_elapsed == 0)
        if bars_elapsed == 0:
            return SignalAuditResult(
                state=SignalLifeState.FRESH,
                bars_elapsed=0,
                half_life_ratio=1.0,
                is_actionable=True,
                status_label=f"[{direction_name}] 【發條滿格 (FRESH 0/{max_valid_bars})】",
                action_directive="信號剛生成，動能充沛，嚴密等待進場區間回踩",
                cancellation_reason=""
            )

        highest_since = max(bars_high) if bars_high else 0.0
        lowest_since = min(bars_low) if bars_low else 999999.0

        # 檢驗 1: 結構提前破位 (尚未進場即穿越方向相反的止損線)
        structure_broken = highest_since >= stop_loss if is_short else lowest_since <= stop_loss
        if structure_broken:
            return SignalAuditResult(
                state=SignalLifeState.EXPIRED_STRUCTURE_BROKEN,
                bars_elapsed=bars_elapsed,
                half_life_ratio=0.0,
                is_actionable=False,
                status_label=f"[{direction_name}] 【結構破位作廢 (BROKEN)】",
                action_directive=(
                    "價格尚未進場即提前突破關鍵結構止損線，信號全面作廢"
                    if is_short else
                    "股價尚未進場即提前跌破關鍵結構止損底線，信號全面作廢"
                ),
                cancellation_reason=(
                    f"自發布以來最高觸及 {highest_since:.2f}，已突破止損防線 {stop_loss:.2f}"
                    if is_short else
                    f"自發布以來最低觸及 {lowest_since:.2f}，已灌破止損防線 {stop_loss:.2f}"
                ),
                highest_since=highest_since,
                lowest_since=lowest_since
            )

        # 檢驗 2: 未踩先噴提前作廢 (Premature Surge Cancellation)
        # 2026-09-29 修復(debug-deep8): 作廢前提是「進場區從未被觸發過」— 舊碼只看最高價
        #   >= 目標價, 若先前已回踩觸發(正常獲利路徑)後才達標, 會被誤判「主力派發」追溯作廢。
        #   逐棒掃描: 觸區在前 → 視為已觸發, 跳過本檢驗; 未觸區先越目標 → 作廢。
        target_reached = lowest_since <= take_profit if is_short else highest_since >= take_profit
        if take_profit and take_profit > 0 and target_reached:
            _touched_zone = False
            for _bh, _bl in zip(bars_high, bars_low):
                if _bl <= entry_high and _bh >= entry_low:
                    _touched_zone = True
                    break
                reached_target = _bl <= take_profit if is_short else _bh >= take_profit
                if reached_target:
                    break
            if not _touched_zone:
                return SignalAuditResult(
                    state=SignalLifeState.EXPIRED_TARGET_HIT,
                    bars_elapsed=bars_elapsed,
                    half_life_ratio=0.0,
                    is_actionable=False,
                    status_label=f"[{direction_name}] 【未踩先噴作廢 (SURGE_VOID)】",
                    action_directive=(
                        "標的未反彈即提前跌破第一目標價，後續反彈不再追空，信號全面作廢！"
                        if is_short else
                        "標的未回踩即提前暴衝突破第一目標價，後續拉回視為主力派發，嚴禁盲目承接！"
                    ),
                    cancellation_reason=(
                        f"自發布後最低跌至 {lowest_since:.2f} (已越過目標價 {take_profit:.2f})，原反彈結構已被空頭釋放"
                        if is_short else
                        f"自發布後最高衝至 {highest_since:.2f} (已越過目標價 {take_profit:.2f})，原回踩結構已被多頭釋放"
                    ),
                    highest_since=highest_since,
                    lowest_since=lowest_since
                )

        # 檢驗 3: 是否已回踩進場區間 (觸發中)
        latest_low = bars_low[-1]
        latest_high = bars_high[-1]
        latest_close = bars_close[-1]
        # 只要當前 K 棒有觸碰或落入 entry_low ~ entry_high
        in_zone = (latest_low <= entry_high and latest_high >= entry_low)
        if in_zone:
            decay_ratio = 1.0 if bars_elapsed <= 2 else 0.5
            return SignalAuditResult(
                state=SignalLifeState.TRIGGERED,
                bars_elapsed=bars_elapsed,
                half_life_ratio=decay_ratio,
                is_actionable=True,
                status_label=f"[{direction_name}] 【回踩觸發中 (TRIGGERED Day {bars_elapsed})】",
                action_directive=(
                    "價格已反彈進入進場防禦區間，嚴格檢視成交量是否量縮 (逆向選擇檢定)"
                    if is_short else
                    "價格已回踩進入進場防禦區間，嚴格檢視成交量是否量縮 (逆向選擇檢定)"
                ),
                cancellation_reason="",
                highest_since=highest_since,
                lowest_since=lowest_since
            )

        # 檢驗 4: 時間棒數半衰期審計
        if bars_elapsed >= max_valid_bars:
            return SignalAuditResult(
                state=SignalLifeState.EXPIRED_TIME_DECAY,
                bars_elapsed=bars_elapsed,
                half_life_ratio=0.0,
                is_actionable=False,
                status_label=f" 【發條耗盡過期 (EXPIRED {bars_elapsed}/{max_valid_bars})】",
                action_directive="超過 5 根 K 棒未回踩進場區，原籌碼動能已隨時間發散，信號自動過期作廢",
                cancellation_reason=f"歷經 {bars_elapsed} 交易日仍未回踩，發條動能完全消散",
                highest_since=highest_since,
                lowest_since=lowest_since
            )
        elif bars_elapsed >= 3:
            # 3 ~ 4 根 K 棒: 發條半衰
            return SignalAuditResult(
                state=SignalLifeState.DECAYING,
                bars_elapsed=bars_elapsed,
                half_life_ratio=0.5,
                is_actionable=True,
                status_label=f"[觀望] 【發條半衰預警 (DECAYING {bars_elapsed}/{max_valid_bars})】",
                action_directive="信號已維持 3~4 交易日未回踩，發條動能衰減，若回踩僅允許先遣偵察倉 (1/3 部位)",
                cancellation_reason="",
                highest_since=highest_since,
                lowest_since=lowest_since
            )
        else:
            # 1 ~ 2 根 K 棒: FRESH
            return SignalAuditResult(
                state=SignalLifeState.FRESH,
                bars_elapsed=bars_elapsed,
                half_life_ratio=1.0,
                is_actionable=True,
                status_label=f"[{direction_name}] 【發條滿格 (FRESH {bars_elapsed}/{max_valid_bars})】",
                action_directive=(
                    "信號新鮮度高，空方動能充足，維持標準倉位掛單佈局"
                    if is_short else
                    "信號新鮮度高，多方動能充足，維持標準倉位掛單佈局"
                ),
                cancellation_reason="",
                highest_since=highest_since,
                lowest_since=lowest_since
            )


# -*- coding: utf-8 -*-
"""
core/position_lifecycle_engine.py
動態持倉生命週期與波幅棘輪防守引擎 (Position Lifecycle & Volatility-Ratchet Stop Engine)
================================================================================
純 Python 標準庫實作，零外部依賴。

理論背景：
1. 盈虧坐過山車痛點（Profit Give-back Dilemma）：
   - 靜態停損點在建倉後固定不變，價格即使大漲觸碰 TP1 (Virgin POC / 磁吸流動性缺口)，
     若後續行情反轉，原本已實現的大額浮盈容易化為烏有甚至停損出場。
2. Breakeven Lock（保本推損）：
   - 價格一旦在日內或波段觸及 TP1，第一任務是保證該筆交易成為「無風險交易 (Free-Roll)」。
   - 停損線強制推升至：Entry Price + 1 * TickUnit (含交易摩擦成本之法定保本點)。
3. Chandelier Exit 2.0（波幅棘輪機制）：
   - 當價格進一步突破 TP2 或續創新高時，以歷史峰值 (High-Water Mark) 為基準，
     向下扣除 k * ATR_14 (默認 k=2.5)。
   - 棘輪剛性特徵：DynamicStop_t = max(DynamicStop_{t-1}, ChandelierStop_t, BreakevenStop)。
   - 停損軌道單調非遞減（Monotonically Non-decreasing），永不向下放寬。
"""

import math
from typing import Dict, Any, Optional, List, Tuple
from dataclasses import dataclass, field, asdict


def observed_atr14(symbol: str) -> float:
    """Mean of 14 true ranges, with one prior close for the first range."""
    from core.data_provider import DataProvider

    k = DataProvider.get_kline(symbol, days=20)
    if not k or not (len(k.highs) == len(k.lows) == len(k.closes) >= 15):
        raise ValueError("Need 15 bars for ATR(14)")
    ranges = []
    for high, low, prev, close in zip(k.highs[-14:], k.lows[-14:], k.closes[-15:-1], k.closes[-14:]):
        if not all(math.isfinite(v) and v > 0 for v in (high, low, prev, close)) or not low <= close <= high:
            raise ValueError("Invalid OHLC")
        ranges.append(max(high, prev) - min(low, prev))
    result = math.fsum(ranges) / 14
    if result <= 0:
        raise ValueError("ATR(14) must be positive for a trailing stop")
    return result


@dataclass
class TrailingStopState:
    """動態追蹤停損狀態物件"""
    symbol: str
    entry_price: float
    current_price: float
    peak_high: float
    initial_stop: float
    breakeven_stop: float
    chandelier_stop: float
    effective_stop: float            # 當前生效的最嚴格防守停損線
    is_breakeven_triggered: bool     # 是否已觸發保本推損
    is_chandelier_active: bool       # 是否已進入波幅棘輪追蹤階段
    ratchet_stage: str               # 'INITIAL_DEFENSE' | 'BREAKEVEN_LOCKED' | 'CHANDELIER_RATCHET'
    unrealized_pnl_pct: float        # 當前浮動盈虧率 (%)
    peak_pnl_pct: float              # 歷史最高浮動盈虧率 (%)
    locked_profit_pct: float         # 當前停損線鎖定的最低利潤率 (%)
    drawdown_from_peak_pct: float    # 自最高峰值之回撤幅度 (%)
    narrative: str                   # 人類可讀防守指引
    details: Dict[str, Any] = field(default_factory=dict)
    direction: str = "LONG"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class PositionLifecycleEngine:
    """動態持倉生命週期與棘輪追蹤停損引擎"""

    @staticmethod
    def compute_dynamic_stop(
        symbol: str,
        entry_price: float,
        current_price: float,
        peak_high: float,
        initial_stop: float,
        tp1_price: float,
        tp2_price: Optional[float] = None,
        atr_14: Optional[float] = None,
        tick_unit: float = 0.5,
        atr_multiplier: float = 2.5,
        is_short: bool = False,
        peak_low: Optional[float] = None,
        tick_flags: Optional[dict] = None,
    ) -> TrailingStopState:
        """
        計算單一標的動態棘輪停損線。

        參數:
            symbol: 股票代號或合約代碼
            entry_price: 開倉進場均價
            current_price: 當前最新市價
            peak_high: 建倉以來的歷史最高價 (High-Water Mark)
            initial_stop: 初始結構防守線
            tp1_price: 第一獲利目標價 (如 Virgin POC / 流動性缺口)
            tp2_price: 第二獲利目標價 (可選，默認為 tp1 + 2 * atr)
            atr_14: 實測或明確指定的 14 日真實波幅
            tick_unit: 法定最小升降單位 (Tick Size)
            atr_multiplier: Chandelier 吊燈係數 k (默認 2.5)
        """
        # 參數校驗與清洗
        if any(v is None or not math.isfinite(v) or v <= 0 for v in
               (entry_price, current_price, initial_stop, tp1_price, tick_unit, atr_14, atr_multiplier)):
            raise ValueError("Positive prices, ATR, multiplier and tick size required")
        direction = "SHORT" if is_short else "LONG"
        if is_short:
            favorable_extreme = min(
                value for value in (peak_low, current_price, entry_price)
                if value is not None and value > 0
            )
        else:
            favorable_extreme = max(peak_high, current_price, entry_price)
        peak_high = favorable_extreme
        initial_stop = float(initial_stop)
        atr_14 = float(atr_14)

        if tp2_price is None or (not is_short and tp2_price <= tp1_price) or (is_short and tp2_price >= tp1_price):
            tp2_price = tp1_price - 2.0 * atr_14 if is_short else tp1_price + 2.0 * atr_14

        # 1. 計算損益兩平保本點 (含交易摩擦: 稅費約 0.5~0.6%，咬合法定 Tick)
        # 台股買賣摩擦約 0.6%，因此至少向上推升 0.6% 且補足 1 個 Tick
        fee_adjusted = entry_price * (0.994 if is_short else 1.006)
        raw_chandelier = peak_high + (atr_multiplier * atr_14) if is_short else peak_high - (atr_multiplier * atr_14)
        if tick_flags is not None:
            from core.tick_mesh import ceil_to_tick, floor_to_tick, tick_step
            aligned = (floor_to_tick if is_short else ceil_to_tick)(fee_adjusted, **tick_flags)
            breakeven_stop = tick_step(aligned, -1 if is_short else 1, **tick_flags)
            chandelier_stop = (ceil_to_tick if is_short else floor_to_tick)(raw_chandelier, **tick_flags)
        else:
            # Explicit constant tick markets.
            ticks_be = math.floor(fee_adjusted / tick_unit) - 1 if is_short else math.ceil(fee_adjusted / tick_unit) + 1
            ticks_ch = math.ceil(raw_chandelier / tick_unit) if is_short else math.floor(raw_chandelier / tick_unit)
            breakeven_stop = round(ticks_be * tick_unit, 4)
            chandelier_stop = round(ticks_ch * tick_unit, 4)

        # 3. 狀態機判定 (State Machine)
        is_breakeven_triggered = (peak_high <= tp1_price) if is_short else (peak_high >= tp1_price)
        is_chandelier_active = (peak_high <= tp2_price) if is_short else (peak_high >= tp2_price)

        if is_chandelier_active:
            # 階段 3：波幅棘輪全力追蹤
            # 停損線必須嚴格 >= 保本線，且只升不降
            effective_stop = min(breakeven_stop, chandelier_stop, initial_stop) if is_short else max(breakeven_stop, chandelier_stop, initial_stop)
            ratchet_stage = "CHANDELIER_RATCHET"
            narrative = (
                f"【波幅棘輪追蹤 (Stage 3)】最高衝至 ${peak_high:.2f} (突破TP2)，"
                f"啟動 Chandelier 2.0 棘輪防線: ${effective_stop:.2f} "
                f"(距高點回撤容忍 {atr_multiplier:.1f}x ATR)。"
            )
        elif is_breakeven_triggered:
            # 階段 2：觸碰 TP1，保本上鎖
            # 停損線保證 >= 保本線
            effective_stop = min(breakeven_stop, initial_stop) if is_short else max(breakeven_stop, initial_stop)
            ratchet_stage = "BREAKEVEN_LOCKED"
            narrative = (
                f"【保本推損鎖定 (Stage 2)】已觸及 TP1 (${tp1_price:.2f})，"
                f"防守線強制推升至損益兩平點: ${effective_stop:.2f}，鎖定零風險部位。"
            )
        else:
            # 階段 1：初始結構防守
            effective_stop = initial_stop
            ratchet_stage = "INITIAL_DEFENSE"
            narrative = (
                f"【初始結構防守 (Stage 1)】尚未觸及 TP1 (${tp1_price:.2f})，"
                f"嚴守初始結構停損: ${effective_stop:.2f}。"
            )

        # 4. 指標計算
        if is_short:
            unrealized_pnl_pct = ((entry_price - current_price) / entry_price) * 100.0
            peak_pnl_pct = ((entry_price - peak_high) / entry_price) * 100.0
            locked_profit_pct = ((entry_price - effective_stop) / entry_price) * 100.0
            drawdown_from_peak_pct = ((current_price - peak_high) / peak_high) * 100.0 if peak_high > 0 else 0.0
        else:
            unrealized_pnl_pct = ((current_price - entry_price) / entry_price) * 100.0
            peak_pnl_pct = ((peak_high - entry_price) / entry_price) * 100.0
            locked_profit_pct = ((effective_stop - entry_price) / entry_price) * 100.0
            drawdown_from_peak_pct = ((peak_high - current_price) / peak_high) * 100.0 if peak_high > 0 else 0.0

        details = {
            "atr_14": round(atr_14, 2),
            "atr_multiplier": atr_multiplier,
            "tp1_target": round(tp1_price, 2),
            "tp2_target": round(tp2_price, 2),
            "tick_unit": tick_unit,
            "distance_to_stop_pct": round(((effective_stop - current_price) / current_price) * 100.0, 2) if is_short else round(((current_price - effective_stop) / current_price) * 100.0, 2),
            "direction": direction,
        }

        return TrailingStopState(
            symbol=symbol,
            entry_price=round(entry_price, 2),
            current_price=round(current_price, 2),
            peak_high=round(peak_high, 2),
            initial_stop=round(initial_stop, 2),
            breakeven_stop=round(breakeven_stop, 2),
            chandelier_stop=round(chandelier_stop, 2),
            effective_stop=round(effective_stop, 2),
            is_breakeven_triggered=is_breakeven_triggered,
            is_chandelier_active=is_chandelier_active,
            ratchet_stage=ratchet_stage,
            unrealized_pnl_pct=round(unrealized_pnl_pct, 2),
            peak_pnl_pct=round(peak_pnl_pct, 2),
            locked_profit_pct=round(locked_profit_pct, 2),
            drawdown_from_peak_pct=round(drawdown_from_peak_pct, 2),
            narrative=narrative,
            details=details,
            direction=direction
        )

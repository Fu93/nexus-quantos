# -*- coding: utf-8 -*-
"""
core/limit_fill_engine.py
Taiwan Stock Discrete Limit Order Penetration & Queue Fill Engine

Solves Backtest Illusions:
1. Eliminates naive "touch-fill" (碰價即成交): requires true discrete tick penetration (穿價成交).
2. Distinguishes between gap-down open fills vs queue priority fills.
3. Models intraday adverse selection & immediate same-day stop-out risk.
"""

import math
from typing import Dict, Any, Optional, List
from dataclasses import dataclass
from core.tick_mesh import get_tick_size, floor_to_tick, ceil_to_tick, round_to_tick

@dataclass
class LimitFillResult:
    is_filled: bool
    fill_status: str          # "FILLED_PENETRATION", "FILLED_GAP_OPEN", "FILLED_QUEUE_DEPLETED", "PARTIAL_FILLED_QUEUE", "UNFILLED_TOUCH_ONLY", "UNFILLED_QUEUE_EXHAUSTED", "UNFILLED_MISSED", "STOPPED_OUT_INTRADAY"
    fill_price: float         # Actual execution price aligned to discrete tick
    penetration_ticks: int    # Ticks traded below limit_price
    queue_risk: str           # "SAFE_PENETRATION", "QUEUE_DEPENDENT", "HIGH_ADVERSE_SELECTION"
    executed_day_index: int   # Day index on which order filled (0 = first day)
    exit_price: Optional[float] = None
    exit_status: Optional[str] = None
    fill_ratio: float = 1.0   # 成交比例 (0.0 ~ 1.0)
    filled_shares: int = 0    # 實際成交股數
    queue_depleted_volume: float = 0.0  # 估計被消耗之排隊量 (股)

class LimitFillEngine:
    """Microstructure Limit Order Matching Engine"""

    @staticmethod
    def evaluate_single_bar_fill(
        limit_price: float,
        open_price: float,
        high_price: float,
        low_price: float,
        close_price: float,
        volume: float,
        avg_volume: float = 0.0,
        min_penetration_ticks: int = 1,
        stop_loss: Optional[float] = None,
        is_short: bool = False
    ) -> LimitFillResult:
        """
        Evaluate if a limit BUY order at `limit_price` was genuinely filled on a single bar.
        
        Rules:
        1. If Open <= limit_price: Filled at Open (Gap-down entry).
        2. If Low > limit_price: Missed completely (Unfilled).
        3. If Low == limit_price: Touch-only without penetration. In real LOB, sitting at tail of queue.
           Treated as UNFILLED under conservative institutional backtesting.
        4. If Low < limit_price:
           Ticks penetrated = (limit_price - low_price) / tick_size.
           If penetration >= min_penetration_ticks: Confirmed FILLED at limit_price.
        5. Stop-loss check: If stop_loss is provided and Low <= stop_loss:
           If Open <= stop_loss, stopped out at Open.
           Otherwise stopped out at stop_loss (Intraday stop-out).
        """
        tick_size = get_tick_size(limit_price)
        # Buy limits are rounded down; sell limits are rounded up so the order
        # never silently becomes more aggressive than the requested price.
        from core.tick_mesh import ceil_to_tick as _ceil_tick
        from core.tick_mesh import floor_to_tick as _floor_tick
        norm_limit = _ceil_tick(limit_price) if is_short else _floor_tick(limit_price)

        # 1. Price never reached limit
        if (high_price < norm_limit) if is_short else (low_price > norm_limit):
            return LimitFillResult(
                is_filled=False,
                fill_status="UNFILLED_MISSED",
                fill_price=0.0,
                penetration_ticks=0,
                queue_risk="NONE",
                executed_day_index=-1
            )

        # 2. Gap down open at or below limit
        opened_through_limit = open_price >= norm_limit if is_short else open_price <= norm_limit
        if opened_through_limit:
            # Check if opened below stop_loss
            opened_through_stop = bool(stop_loss) and (open_price >= stop_loss if is_short else open_price <= stop_loss)
            if stop_loss and opened_through_stop:
                return LimitFillResult(
                    is_filled=True,
                    fill_status="STOPPED_OUT_INTRADAY",
                    fill_price=round_to_tick(open_price),
                    penetration_ticks=int((high_price - norm_limit) / tick_size) if is_short else int((norm_limit - low_price) / tick_size),
                    queue_risk="HIGH_ADVERSE_SELECTION",
                    executed_day_index=0,
                    exit_price=round_to_tick(open_price),
                    exit_status="STOPPED_OUT_GAP_DOWN"
                )
            # Normal gap fill at Open
            fill_p = round_to_tick(open_price)
            pen_ticks = int(round((high_price - norm_limit) / tick_size)) if is_short else int(round((norm_limit - low_price) / tick_size))
            
            # Check intraday stop-out
            hit_stop = bool(stop_loss) and (high_price >= stop_loss if is_short else low_price <= stop_loss)
            if stop_loss and hit_stop:
                return LimitFillResult(
                    is_filled=True,
                    fill_status="STOPPED_OUT_INTRADAY",
                    fill_price=fill_p,
                    penetration_ticks=pen_ticks,
                    queue_risk="HIGH_ADVERSE_SELECTION",
                    executed_day_index=0,
                    exit_price=_ceil_tick(stop_loss) if is_short else floor_to_tick(stop_loss),
                    exit_status="STOPPED_OUT_INTRADAY"
                )

            return LimitFillResult(
                is_filled=True,
                fill_status="FILLED_GAP_OPEN",
                fill_price=fill_p,
                penetration_ticks=pen_ticks,
                queue_risk="SAFE_PENETRATION",
                executed_day_index=0
            )

        # 3. Touch only (Low == limit_price)
        touched_only = abs(high_price - norm_limit) < (tick_size * 0.5) if is_short else abs(low_price - norm_limit) < (tick_size * 0.5)
        if touched_only:
            return LimitFillResult(
                is_filled=False,
                fill_status="UNFILLED_TOUCH_ONLY",
                fill_price=0.0,
                penetration_ticks=0,
                queue_risk="QUEUE_DEPENDENT",
                executed_day_index=-1
            )

        # 4. Penetration (Low < limit_price)
        pen_ticks = int(round((high_price - norm_limit) / tick_size)) if is_short else int(round((norm_limit - low_price) / tick_size))
        if pen_ticks < min_penetration_ticks:
            return LimitFillResult(
                is_filled=False,
                fill_status="UNFILLED_TOUCH_ONLY",
                fill_price=0.0,
                penetration_ticks=pen_ticks,
                queue_risk="QUEUE_DEPENDENT",
                executed_day_index=-1
            )

        # Check if penetrated all the way to stop loss
        hit_stop = bool(stop_loss) and (high_price >= stop_loss if is_short else low_price <= stop_loss)
        if stop_loss and hit_stop:
            return LimitFillResult(
                is_filled=True,
                fill_status="STOPPED_OUT_INTRADAY",
                fill_price=norm_limit,
                penetration_ticks=pen_ticks,
                queue_risk="HIGH_ADVERSE_SELECTION",
                executed_day_index=0,
                exit_price=_ceil_tick(stop_loss) if is_short else floor_to_tick(stop_loss),
                exit_status="STOPPED_OUT_INTRADAY"
            )

        # Adverse selection check: Volume surge during down day
        queue_risk = "SAFE_PENETRATION"
        adverse_close = close_price > norm_limit if is_short else close_price < norm_limit
        if avg_volume > 0 and volume > avg_volume * 2.2 and adverse_close:
            queue_risk = "HIGH_ADVERSE_SELECTION"

        return LimitFillResult(
            is_filled=True,
            fill_status="FILLED_PENETRATION",
            fill_price=norm_limit,
            penetration_ticks=pen_ticks,
            queue_risk=queue_risk,
            executed_day_index=0
        )

    @staticmethod
    def match_multi_day_window(
        limit_price: float,
        daily_kbars: List[Dict[str, float]],
        max_wait_days: int = 3,
        min_penetration_ticks: int = 1,
        stop_loss: Optional[float] = None,
        is_short: bool = False
    ) -> LimitFillResult:
        """
        Simulate a limit order sitting on the book for up to `max_wait_days`.
        `daily_kbars`: list of dicts with keys 'open', 'high', 'low', 'close', 'volume', 'avg_volume'.
        """
        for day_idx in range(min(max_wait_days, len(daily_kbars))):
            kb = daily_kbars[day_idx]
            res = LimitFillEngine.evaluate_single_bar_fill(
                limit_price=limit_price,
                open_price=kb['open'],
                high_price=kb['high'],
                low_price=kb['low'],
                close_price=kb['close'],
                volume=kb.get('volume', 0),
                avg_volume=kb.get('avg_volume', 0),
                min_penetration_ticks=min_penetration_ticks,
                stop_loss=stop_loss,
                is_short=is_short
            )
            if res.is_filled:
                res.executed_day_index = day_idx
                return res

        return LimitFillResult(
            is_filled=False,
            fill_status="UNFILLED_MISSED",
            fill_price=0.0,
            penetration_ticks=0,
            queue_risk="EXPIRED",
            executed_day_index=-1
        )

    @staticmethod
    def evaluate_queue_depletion_fill(
        limit_price: float,
        open_price: float,
        high_price: float,
        low_price: float,
        close_price: float,
        volume: float,
        order_shares: int = 1000,
        adv_20_shares: float = 0.0,
        is_short: bool = False,
        stop_loss: Optional[float] = None,
        queue_ahead_ratio: float = 0.50,
    ) -> LimitFillResult:
        """
        微觀結構訂單簿排隊佇列消耗模型 (Order Book Queue Depletion Model)
        -------------------------------------------------------------
        依據 Biais, Hillion & Spatt (1995), Bouchaud et al. (2002) 與 Cont & de Larrard (2013):
        消除「碰價即成交 (Naive Touch Fill)」回測作弊幻覺，精確判定：
        1. 實質穿價 (Low < Limit - 1 tick): 100% 完全成交
        2. 未及限價 (Low > Limit): 0% 未成交
        3. 碰價未穿 (Low == Limit): 訂單處於隊尾，需滿足：
           觸價成交量 V_touch > 前置排隊量 Q_ahead，方可依剩餘容量部分成交或完全成交。
        """
        norm_limit = ceil_to_tick(limit_price) if is_short else floor_to_tick(limit_price)
        tick_size = get_tick_size(norm_limit)

        # 1. 價格未觸及限價
        if (high_price < norm_limit) if is_short else (low_price > norm_limit):
            return LimitFillResult(
                is_filled=False,
                fill_status="UNFILLED_MISSED",
                fill_price=0.0,
                penetration_ticks=0,
                queue_risk="NONE",
                executed_day_index=-1,
                fill_ratio=0.0,
                filled_shares=0,
                queue_depleted_volume=0.0
            )

        # 2. 開盤跳空開過限價 (Gap Open)
        opened_through_limit = open_price >= norm_limit if is_short else open_price <= norm_limit
        if opened_through_limit:
            opened_through_stop = bool(stop_loss) and (open_price >= stop_loss if is_short else open_price <= stop_loss)
            if stop_loss and opened_through_stop:
                return LimitFillResult(
                    is_filled=True,
                    fill_status="STOPPED_OUT_INTRADAY",
                    fill_price=round_to_tick(open_price),
                    penetration_ticks=int((high_price - norm_limit) / tick_size) if is_short else int((norm_limit - low_price) / tick_size),
                    queue_risk="HIGH_ADVERSE_SELECTION",
                    executed_day_index=0,
                    exit_price=round_to_tick(open_price),
                    exit_status="STOPPED_OUT_GAP_DOWN",
                    fill_ratio=1.0,
                    filled_shares=order_shares,
                    queue_depleted_volume=float(order_shares)
                )

            hit_stop = bool(stop_loss) and (high_price >= stop_loss if is_short else low_price <= stop_loss)
            if stop_loss and hit_stop:
                return LimitFillResult(
                    is_filled=True,
                    fill_status="STOPPED_OUT_INTRADAY",
                    fill_price=round_to_tick(open_price),
                    penetration_ticks=int(round((high_price - norm_limit) / tick_size)) if is_short else int(round((norm_limit - low_price) / tick_size)),
                    queue_risk="HIGH_ADVERSE_SELECTION",
                    executed_day_index=0,
                    exit_price=ceil_to_tick(stop_loss) if is_short else floor_to_tick(stop_loss),
                    exit_status="STOPPED_OUT_INTRADAY",
                    fill_ratio=1.0,
                    filled_shares=order_shares,
                    queue_depleted_volume=float(order_shares)
                )

            return LimitFillResult(
                is_filled=True,
                fill_status="FILLED_GAP_OPEN",
                fill_price=round_to_tick(open_price),
                penetration_ticks=int(round((high_price - norm_limit) / tick_size)) if is_short else int(round((norm_limit - low_price) / tick_size)),
                queue_risk="SAFE_PENETRATION",
                executed_day_index=0,
                fill_ratio=1.0,
                filled_shares=order_shares,
                queue_depleted_volume=float(order_shares)
            )

        # 3. 實質穿價檢查 (至少穿透 1 個完整 tick)
        is_penetrated = (high_price >= norm_limit + tick_size * 0.99) if is_short else (low_price <= norm_limit - tick_size * 0.99)
        if is_penetrated:
            pen_ticks = int(round((high_price - norm_limit) / tick_size)) if is_short else int(round((norm_limit - low_price) / tick_size))
            hit_stop = bool(stop_loss) and (high_price >= stop_loss if is_short else low_price <= stop_loss)
            if stop_loss and hit_stop:
                return LimitFillResult(
                    is_filled=True,
                    fill_status="STOPPED_OUT_INTRADAY",
                    fill_price=norm_limit,
                    penetration_ticks=pen_ticks,
                    queue_risk="HIGH_ADVERSE_SELECTION",
                    executed_day_index=0,
                    exit_price=ceil_to_tick(stop_loss) if is_short else floor_to_tick(stop_loss),
                    exit_status="STOPPED_OUT_INTRADAY",
                    fill_ratio=1.0,
                    filled_shares=order_shares,
                    queue_depleted_volume=float(order_shares)
                )

            return LimitFillResult(
                is_filled=True,
                fill_status="FILLED_PENETRATION",
                fill_price=norm_limit,
                penetration_ticks=pen_ticks,
                queue_risk="SAFE_PENETRATION",
                executed_day_index=0,
                fill_ratio=1.0,
                filled_shares=order_shares,
                queue_depleted_volume=float(order_shares)
            )

        # 4. 碰價未穿 (Touch-Only: Low == Limit Price) -> 啟動排隊佇列消耗精算
        price_range = max(tick_size, high_price - low_price)
        ratio_val = min(1.0, tick_size / price_range)
        # U-Shape / Arcsine volume partition for boundary tick
        v_touch = volume * (2.0 / math.pi) * math.asin(math.sqrt(ratio_val))

        # 估計該檔位委託簿深度 (Book Depth) 與前置排隊量 (Queue Ahead)
        base_depth = adv_20_shares * 0.005 if adv_20_shares > 0 else volume * 0.005
        book_depth = max(1000.0, base_depth)
        queue_ahead = queue_ahead_ratio * book_depth

        surplus_vol = v_touch - queue_ahead
        if surplus_vol <= 0:
            # 觸價成交量甚至不足以消化前面排隊的單子 -> 0% 未成交
            return LimitFillResult(
                is_filled=False,
                fill_status="UNFILLED_QUEUE_EXHAUSTED",
                fill_price=0.0,
                penetration_ticks=0,
                queue_risk="QUEUE_DEPENDENT",
                executed_day_index=-1,
                fill_ratio=0.0,
                filled_shares=0,
                queue_depleted_volume=round(v_touch, 1)
            )

        # 有剩餘成交量可供消化本單
        fill_ratio = min(1.0, max(0.0, surplus_vol / max(1.0, float(order_shares))))
        fill_ratio = round(fill_ratio, 4)
        filled_shares = int(order_shares * fill_ratio)

        if fill_ratio >= 1.0:
            return LimitFillResult(
                is_filled=True,
                fill_status="FILLED_QUEUE_DEPLETED",
                fill_price=norm_limit,
                penetration_ticks=0,
                queue_risk="QUEUE_DEPENDENT",
                executed_day_index=0,
                fill_ratio=1.0,
                filled_shares=order_shares,
                queue_depleted_volume=round(v_touch, 1)
            )
        elif filled_shares > 0:
            return LimitFillResult(
                is_filled=True,
                fill_status="PARTIAL_FILLED_QUEUE",
                fill_price=norm_limit,
                penetration_ticks=0,
                queue_risk="QUEUE_DEPENDENT",
                executed_day_index=0,
                fill_ratio=fill_ratio,
                filled_shares=filled_shares,
                queue_depleted_volume=round(v_touch, 1)
            )
        else:
            return LimitFillResult(
                is_filled=False,
                fill_status="UNFILLED_QUEUE_EXHAUSTED",
                fill_price=0.0,
                penetration_ticks=0,
                queue_risk="QUEUE_DEPENDENT",
                executed_day_index=-1,
                fill_ratio=0.0,
                filled_shares=0,
                queue_depleted_volume=round(v_touch, 1)
            )

    @staticmethod
    def estimate_queue_fill_probability(
        limit_price: float,
        bar_high: float,
        bar_low: float,
        bar_volume: float,
        book_depth: float = 500.0,
        avg_bar_volume: float = 0.0
    ) -> Dict[str, Any]:
        """
        微觀結構排隊成交機率連續模型 (Queue Position Fill Probability)
        -------------------------------------------------------------
        消除二元「碰價未穿即未成交」過度悲觀偏誤，建立連續 FIFO 排隊估算：
        - 實質穿價 (Low < Limit): 100% 成交
        - 未及限價 (Low > Limit): 0% 成交
        - 碰價未穿 (Low == Limit): 依據觸價成交量 vs 盤口前置排隊深度的比值動態求解機率
        """
        tick_size = get_tick_size(limit_price)
        norm_limit = round_to_tick(limit_price)

        if bar_low > norm_limit:
            return {
                "fill_probability": 0.0,
                "status": "UNTOUCHED",
                "estimated_queue_ahead": int(book_depth),
                "desc": "價格未觸及限價，成交機率 0%"
            }

        if bar_low < (norm_limit - tick_size * 0.5):
            return {
                "fill_probability": 1.0,
                "status": "CONFIRMED_PENETRATION",
                "estimated_queue_ahead": 0,
                "desc": "實質穿價成交，成交機率 100%"
            }

        # 碰價未穿 (Touch-Only)
        price_range = max(tick_size, bar_high - bar_low)
        vol_at_touch = bar_volume * (tick_size / price_range)
        est_queue_ahead = max(10.0, book_depth * 0.5)

        if vol_at_touch >= (est_queue_ahead + book_depth * 0.3):
            prob = 0.85
        elif vol_at_touch > est_queue_ahead:
            surplus = vol_at_touch - est_queue_ahead
            prob = 0.30 + 0.55 * min(1.0, surplus / max(1.0, book_depth * 0.3))
        else:
            ratio = vol_at_touch / est_queue_ahead
            prob = max(0.05, round(0.30 * ratio, 3))

        return {
            "fill_probability": round(prob, 3),
            "status": "QUEUE_TOUCH_ESTIMATE",
            "estimated_queue_ahead": int(est_queue_ahead),
            "estimated_touch_volume": round(vol_at_touch, 1),
            "desc": f"碰價未穿，觸價估計成交量 {vol_at_touch:.0f} 張 / 排隊估計 {est_queue_ahead:.0f} 張，預估排隊成交機率 {prob*100:.1f}%"
        }

    @staticmethod
    def measure_adverse_selection(
        fill_price: float,
        post_fill_prices: List[float],
        is_short: bool = False,
        atr: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        微觀逆向選擇毒性分析 (Post-Trade Adverse Selection & Winner's Curse)
        ------------------------------------------------------------------
        度量限價單成交後 1~5 期之短線價格滑落漂移度，破譯是否遭遇毒性流動性倒貨。
        """
        if not post_fill_prices or fill_price <= 0:
            return {
                "adverse_drift_pct": 0.0,
                "is_toxic_flow": False,
                "winner_curse_level": "NEUTRAL",
                "desc": "後續行情數據不足"
            }

        drifts = []
        for p in post_fill_prices[:5]:
            if p is None or p <= 0:
                continue
            d = ((fill_price - p) / fill_price * 100.0) if is_short else ((p - fill_price) / fill_price * 100.0)
            drifts.append(d)

        if not drifts:
            return {
                "adverse_drift_pct": 0.0,
                "is_toxic_flow": False,
                "winner_curse_level": "NEUTRAL",
                "desc": "有效行情數據不足"
            }

        immediate_drift = drifts[0]
        min_drift = min(drifts)

        # 門檻判定: 若首根下挫超過 1.2% 或 ATR 的 0.6 倍，判定為毒性拋售
        atr_pct = (atr / fill_price * 100.0) if (atr and atr > 0) else 2.0
        toxic_threshold = max(1.2, atr_pct * 0.6)

        is_toxic = (min_drift <= -toxic_threshold)
        if min_drift <= -toxic_threshold * 1.5:
            curse_level = "CRITICAL_TOXIC"
            desc = f"[緊急警戒] 極度毒性逆向選擇！成交後瞬時崩跌 {min_drift:.2f}%，遭遇機構大單無情市價洗劫！"
        elif is_toxic:
            curse_level = "MODERATE_ADVERSE"
            desc = f"[警告] 中度逆向選擇警報：成交後出現不利漂移 {min_drift:.2f}%，贏家詛咒顯著。"
        elif min_drift > 0:
            curse_level = "POSITIVE_MOMENTUM"
            desc = f"[通過] 良性流動性成交：成交後價格立即正向拉升 +{min_drift:.2f}%，主力被動承接成功。"
        else:
            curse_level = "NORMAL_CHOP"
            desc = f"常態盤口波動：成交後短線漂移 {min_drift:.2f}%，處於健康噪聲區間。"

        return {
            "immediate_drift_pct": round(immediate_drift, 2),
            "max_adverse_drift_pct": round(min_drift, 2),
            "is_toxic_flow": is_toxic,
            "winner_curse_level": curse_level,
            "desc": desc
        }



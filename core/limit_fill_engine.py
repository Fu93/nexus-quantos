"""Daily-bar limit order simulations for Taiwan stocks and ETFs.

A daily range can prove a trade through a limit, but it does not reveal the
opening auction allocation or queue priority. All quantities are in shares.
"""
from dataclasses import dataclass
import math
from numbers import Real
from typing import Any, Dict, List, Optional

from core.tick_mesh import ceil_to_tick, floor_to_tick, is_valid_tick_price, tick_distance, tw_tick_flags


@dataclass
class LimitFillResult:
    is_filled: bool
    fill_status: str
    fill_price: float
    penetration_ticks: int
    queue_risk: str
    executed_day_index: int
    exit_price: Optional[float] = None
    exit_status: Optional[str] = None
    fill_ratio: float = 0.0
    filled_shares: int = 0
    queue_depleted_volume: float = 0.0


def _miss(reason, ticks=0, queue="NONE", consumed=0.0):
    return LimitFillResult(False, reason, 0.0, ticks, queue, -1, queue_depleted_volume=consumed)


def _number(value):
    return isinstance(value, Real) and not isinstance(value, bool) and -1e15 < value < 1e15


def _match(limit_price, opening, high, low, close, volume, *, symbol, short, stop, shares, lot,
           avg_volume, penetration, queue_ratio=None):
    if (not _number(limit_price) or limit_price <= 0 or type(short) is not bool
            or type(shares) is not int or shares <= 0 or type(lot) is not int or lot <= 0 or shares % lot
            or type(penetration) is not int or penetration < 0
            or not _number(avg_volume) or avg_volume < 0
            or (stop is not None and (not _number(stop) or stop <= 0))
            or (queue_ratio is not None and (not _number(queue_ratio) or not 0 <= queue_ratio <= 1))):
        return _miss("UNFILLED_INVALID_ORDER")
    flags = tw_tick_flags(symbol)
    if (not _number(volume) or volume < 0 or int(volume) != volume
            or not all(_number(x) and is_valid_tick_price(x, **flags) for x in (opening, high, low, close))
            or not low <= opening <= high or not low <= close <= high):
        return _miss("UNFILLED_INVALID_BAR")
    if not volume:
        return _miss("UNFILLED_NO_VOLUME")

    align = ceil_to_tick if short else floor_to_tick
    limit = align(limit_price, **flags)
    stop = align(stop, **flags) if stop is not None else None
    side = -1 if short else 1
    if limit <= 0 or (stop is not None and (stop <= 0 or side * (limit - stop) <= 0)):
        return _miss("UNFILLED_INVALID_ORDER")
    extreme = high if short else low
    if side * (extreme - limit) > 0:
        return _miss("UNFILLED_MISSED")

    ticks = tick_distance(limit, extreme, **flags)
    # Opening exactly at a limit does not guarantee auction priority.
    through = side * (opening - limit) < 0
    risk = "SAFE_PENETRATION"
    fill = opening if through else limit
    capacity = int(volume)
    consumed = 0.0
    if through:
        status = "FILLED_GAP_OPEN"
    elif ticks >= penetration:
        status = "FILLED_PENETRATION" if ticks else "FILLED_TOUCH"
        if not ticks:
            risk = "QUEUE_DEPENDENT"
    elif queue_ratio is None:
        return _miss("UNFILLED_TOUCH_ONLY", ticks, "QUEUE_DEPENDENT")
    else:
        if avg_volume <= 0:
            return _miss("UNFILLED_MISSING_HISTORY", ticks, "QUEUE_DEPENDENT")
        # An arcsine volume profile is a sensitivity assumption. Use observed
        # volume to bound execution only after the order size has been fixed.
        levels = 1 + tick_distance(low, high, **flags)
        consumed = min(float(volume), volume * (2 / math.pi) * math.asin(math.sqrt(1 / levels)))
        ahead = queue_ratio * max(1000.0, avg_volume * .005)
        capacity = math.floor(max(0.0, consumed - ahead))
        risk, status = "QUEUE_DEPENDENT", "FILLED_QUEUE_DEPLETED"

    filled = min(capacity, shares) // lot * lot
    if not filled:
        reason = "UNFILLED_QUEUE_EXHAUSTED" if consumed else "UNFILLED_BELOW_LOT"
        return _miss(reason, ticks, risk, consumed)
    if filled < shares:
        status = "PARTIAL_FILLED_QUEUE" if consumed else "PARTIAL_FILLED_VOLUME"
    if avg_volume > 0 and volume > avg_volume * 2.2 and side * (close - limit) < 0:
        risk = "HIGH_ADVERSE_SELECTION"
    exit_price = exit_status = None
    if stop is not None and side * (extreme - stop) <= 0:
        gap = side * (opening - stop) <= 0
        exit_price = opening if gap else stop
        exit_status = ("STOPPED_OUT_GAP_UP" if short else "STOPPED_OUT_GAP_DOWN") if gap else "STOPPED_OUT_INTRADAY"
        status, risk = "STOPPED_OUT_INTRADAY", "HIGH_ADVERSE_SELECTION"
    return LimitFillResult(
        True, status, float(fill), ticks, risk, 0, exit_price=exit_price, exit_status=exit_status,
        filled_shares=filled, fill_ratio=filled / shares, queue_depleted_volume=consumed,
    )


class LimitFillEngine:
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
        is_short: bool = False,
        *,
        symbol: str = "",
        order_shares: int = 1,
        lot_size: int = 1,
    ) -> LimitFillResult:
        """Use a strict trade-through unless the caller requests optimistic touch fills."""
        return _match(limit_price, open_price, high_price, low_price, close_price, volume,
                      symbol=symbol, short=is_short, stop=stop_loss, shares=order_shares, lot=lot_size,
                      avg_volume=avg_volume, penetration=min_penetration_ticks)

    @staticmethod
    def match_multi_day_window(
        limit_price: float,
        daily_kbars: List[Dict[str, float]],
        max_wait_days: int = 3,
        min_penetration_ticks: int = 1,
        stop_loss: Optional[float] = None,
        is_short: bool = False,
        *,
        symbol: str = "",
        order_shares: int = 1,
        lot_size: int = 1,
    ) -> LimitFillResult:
        """Return the first fill. Cancel any remainder after a partial execution."""
        if type(max_wait_days) is not int or max_wait_days < 1:
            return _miss("UNFILLED_INVALID_ORDER")
        for index, bar in enumerate(daily_kbars[:max_wait_days]):
            if not isinstance(bar, dict):
                return _miss("UNFILLED_INVALID_BAR")
            result = LimitFillEngine.evaluate_single_bar_fill(
                limit_price, bar.get("open"), bar.get("high"), bar.get("low"), bar.get("close"),
                bar.get("volume"), bar.get("avg_volume", 0), min_penetration_ticks, stop_loss, is_short,
                symbol=symbol, order_shares=order_shares, lot_size=lot_size,
            )
            if result.is_filled:
                result.executed_day_index = index
                return result
            if result.fill_status.startswith("UNFILLED_INVALID"):
                return result
        return _miss("UNFILLED_MISSED", queue="EXPIRED")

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
        *,
        symbol: str = "",
        lot_size: int = 1,
    ) -> LimitFillResult:
        """At a touch, deduct estimated queue depth from the volume at that level."""
        if queue_ahead_ratio is None:
            return _miss("UNFILLED_INVALID_ORDER")
        return _match(limit_price, open_price, high_price, low_price, close_price, volume,
                      symbol=symbol, short=is_short, stop=stop_loss, shares=order_shares, lot=lot_size,
                      avg_volume=adv_20_shares, penetration=1, queue_ratio=queue_ahead_ratio)

    @staticmethod
    def estimate_queue_fill_probability(
        limit_price: float,
        bar_high: float,
        bar_low: float,
        bar_volume: float,
        book_depth: float = 500.0,
        avg_bar_volume: float = 0.0,
        *,
        symbol: str = "",
        is_short: bool = False,
    ) -> Dict[str, Any]:
        """An uncalibrated sensitivity estimate per share. Never used to book a fill."""
        flags = tw_tick_flags(symbol)
        if (type(is_short) is not bool or not _number(limit_price) or limit_price <= 0
                or not _number(book_depth) or book_depth <= 0 or not _number(bar_volume)
                or bar_volume <= 0 or int(bar_volume) != bar_volume
                or not _number(avg_bar_volume) or avg_bar_volume < 0
                or not all(_number(p) and is_valid_tick_price(p, **flags) for p in (bar_high, bar_low))
                or bar_high < bar_low):
            return {"status": "DATA_UNAVAILABLE", "fill_probability": None}
        norm_limit = (ceil_to_tick if is_short else floor_to_tick)(limit_price, **flags)
        if norm_limit <= 0:
            return {"status": "DATA_UNAVAILABLE", "fill_probability": None}
        delta = bar_high - norm_limit if is_short else norm_limit - bar_low
        if delta < 0:
            return {
                "fill_probability": 0.0, "status": "UNTOUCHED",
                "estimated_queue_ahead": int(book_depth), "desc": "價格未觸及限價",
            }
        if delta > 0:
            return {
                "fill_probability": 1.0, "status": "CONFIRMED_PENETRATION",
                "estimated_queue_ahead": 0, "desc": "已穿價，模型假設可成交",
            }
        levels = 1 + tick_distance(bar_low, bar_high, **flags)
        vol_at_touch = min(float(bar_volume), bar_volume * (2 / math.pi) * math.asin(math.sqrt(1 / levels)))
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
            "desc": f"碰價未穿，觸價估計成交量 {vol_at_touch:.0f} 股 / 排隊估計 {est_queue_ahead:.0f} 股，預估排隊成交機率 {prob*100:.1f}%"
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



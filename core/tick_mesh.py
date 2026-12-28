# -*- coding: utf-8 -*-
"""
core/tick_mesh.py
臺灣證券交易所 (TWSE) 與 櫃買中心 (TPEx) 法定跳動單位齒輪咬合引擎
依據: 臺灣證券交易所營業細則第 62 條 / 證券櫃檯買賣中心業務規則第 35 條

階梯跳動單位規範 (Discrete Tick Sizes):
  1. 未滿 10 元:            0.01 元
  2. 10 元至未滿 50 元:     0.05 元
  3. 50 元至未滿 100 元:    0.10 元
  4. 100 元至未滿 500 元:   0.50 元
  5. 500 元至未滿 1,000 元: 1.00 元
  6. 1,000 元以上:          5.00 元

精密製錶特性:
  - 徹底消除 IEEE 754 浮點數精度殘留 (如 0.10000000000000009)。
  - 提供針對交易方向嚴格對齊的 floor / ceil / round 模式。
  - 支援跨階梯連續跳動網格生成 (Tick Ladder)。
"""

import math
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING, ROUND_HALF_UP
from typing import Tuple, List, Optional

# (exclusive upper bound in cents, step in cents). Boundaries use the next band.
_STOCK_TICKS = ((1000, 1), (5000, 5), (10000, 10), (50000, 50), (100000, 100), (math.inf, 500))
_ETF_TICKS = ((5000, 1), (math.inf, 5))
_INDEX_FUTURE_TICKS = ((math.inf, 100),)


def _tick_bands(is_etf, is_futures):
    if is_futures:
        if is_etf:
            raise ValueError("A TWSE ETF cannot also be a TAIFEX index future")
        return _INDEX_FUTURE_TICKS
    return _ETF_TICKS if is_etf else _STOCK_TICKS


def get_tick_size(price: float, *, is_etf: bool = False, is_futures: bool = False) -> float:
    """Return the legal step from a price to the next higher level."""
    if isinstance(price, bool) or not math.isfinite(price):
        raise ValueError("Tick reference must be a finite price")
    p = abs(price)
    for boundary, step in _tick_bands(is_etf, is_futures):
        if p < boundary / 100:
            return step / 100
    raise ValueError("Tick reference outside the price ladder")


def tick_distance(a: float, b: float, *, is_etf: bool = False, is_futures: bool = False) -> int:
    """Number of legal steps between two quoted prices, in either direction."""
    if not all(is_valid_tick_price(p, is_etf=is_etf, is_futures=is_futures) for p in (a, b)):
        raise ValueError("Expected prices on the instrument's tick ladder")
    lo, hi = sorted((round(a * 100), round(b * 100)))
    steps = 0
    for boundary, size in _tick_bands(is_etf, is_futures):
        if lo >= boundary:
            continue
        stop = min(hi, boundary)
        steps += (stop - lo) // size
        if stop == hi:
            break
        lo = stop
    return steps


def tw_tick_flags(symbol: str) -> dict[str, bool]:
    """Symbol convention shared by the local paper desk and the execution models."""
    from core.trading_constants import ETF_CODE_PREFIX, futures_initial_margin

    code = str(symbol or '').strip().upper()
    future = futures_initial_margin(code) > 0
    return {'is_etf': not future and code.startswith(ETF_CODE_PREFIX), 'is_futures': future}


def _to_decimal(val: float) -> Decimal:
    # 消除微小浮點噪音但保留完整有效精度 (至小數點後 10 位)
    return Decimal(str(round(val, 10)))

def floor_to_tick(price: float, *, is_etf: bool = False, is_futures: bool = False) -> float:
    """
    無條件向下取整至最近法定跳動檔位。
    用途: 止損點 (Stop Loss) — 絕不向內壓縮原結構設定的安全緩衝空間。
    """
    if price <= 0:
        return 0.0
    tick = get_tick_size(price, is_etf=is_etf, is_futures=is_futures)
    d_price = _to_decimal(price)
    d_tick = _to_decimal(tick)
    
    units = (d_price / d_tick).to_integral_value(rounding=ROUND_FLOOR)
    res = float(units * d_tick)
    # 邊界跨階梯二度檢定 (例如若向下跨越階梯邊界)
    tick_after = get_tick_size(res, is_etf=is_etf, is_futures=is_futures)
    if tick_after != tick:
        d_tick_after = _to_decimal(tick_after)
        units_after = (d_price / d_tick_after).to_integral_value(rounding=ROUND_FLOOR)
        res = float(units_after * d_tick_after)
    res = round(res, 2 if is_etf or res < 500 else 1 if res < 1000 else 0)
    # 剛性不變量保證: floor 結果絕不能大於原輸入價
    if res > price and price > 0:
        res = tick_step(res, -1, is_etf=is_etf, is_futures=is_futures)
    return res

def ceil_to_tick(price: float, *, is_etf: bool = False, is_futures: bool = False) -> float:
    """
    無條件向上取整至最近法定跳動檔位。
    用途: 進場區間下緣 (Entry Low) — 確保掛單邊界在支撐實體之內。
    """
    if price <= 0:
        return 0.0
    tick = get_tick_size(price, is_etf=is_etf, is_futures=is_futures)
    d_price = _to_decimal(price)
    d_tick = _to_decimal(tick)
    
    units = (d_price / d_tick).to_integral_value(rounding=ROUND_CEILING)
    res = float(units * d_tick)
    tick_after = get_tick_size(res, is_etf=is_etf, is_futures=is_futures)
    if tick_after != tick:
        d_tick_after = _to_decimal(tick_after)
        units_after = (d_price / d_tick_after).to_integral_value(rounding=ROUND_CEILING)
        res = float(units_after * d_tick_after)
    res = round(res, 2 if is_etf or res < 500 else 1 if res < 1000 else 0)
    # 剛性不變量保證: ceil 結果絕不能小於原輸入價
    if res < price:
        res = tick_step(res, 1, is_etf=is_etf, is_futures=is_futures)
    return res

def round_to_tick(price: float, *, is_etf: bool = False, is_futures: bool = False) -> float:
    """
    四捨五入至最近法定跳動檔位。
    用途: 目標獲利價 (Take Profit) 或中軸參考價。
    """
    if price <= 0:
        return 0.0
    tick = get_tick_size(price, is_etf=is_etf, is_futures=is_futures)
    d_price = _to_decimal(price)
    d_tick = _to_decimal(tick)
    units = (d_price / d_tick).to_integral_value(rounding=ROUND_HALF_UP)
    res = float(units * d_tick)
    return round(res, 2 if is_etf or res < 500 else 1 if res < 1000 else 0)

def ordinary_equity_band(reference: float, *, session: str | None = None) -> Tuple[float, float]:
    """Inward tick rounding for a regular TWSE/TPEx cash stock session."""
    from core.trading_constants import TW_EQUITY_DAILY_LIMIT

    try:
        ref = float(reference)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("Invalid reference price") from None
    if not math.isfinite(ref) or ref <= 0 or isinstance(reference, bool):
        raise ValueError("Invalid reference price")
    # The standard equity band widened from 7% on 1 June 2015.
    limit = Decimal(str(TW_EQUITY_DAILY_LIMIT))
    if session is not None:
        from datetime import date
        if date.fromisoformat(session) < date(2015, 6, 1):
            limit = Decimal("0.07")
    base = _to_decimal(ref)
    low = ceil_to_tick(float(base * (1 - limit)))
    high = floor_to_tick(float(base * (1 + limit)))
    if low >= ref:
        low = max(0.01, tick_step(ref, -1))
    if high <= ref:
        high = tick_step(ref, 1)
    return low, high


def snap_entry_range(entry_low: float, entry_high: float, *, is_etf: bool = False) -> Tuple[float, float]:
    """
    進場區間法定跳動網格咬合：
      - entry_low: 向上靠攏 (ceil_to_tick)，確保在支撐強度核心內。
      - entry_high: 向下靠攏 (floor_to_tick)，杜絕追高越界。
    若咬合後 entry_high < entry_low，則兩者統一吸附至 round_to_tick。
    """
    low_snapped = ceil_to_tick(entry_low, is_etf=is_etf)
    high_snapped = floor_to_tick(entry_high, is_etf=is_etf)
    if high_snapped < low_snapped:
        mid = round_to_tick((entry_low + entry_high) / 2.0, is_etf=is_etf)
        low_snapped = mid
        high_snapped = mid
    return low_snapped, high_snapped

def align_trade_plan_ticks(
    entry_low: float,
    entry_high: float,
    stop_loss: float,
    take_profit: Optional[float] = None,
    *,
    is_etf: bool = False,
) -> Tuple[Tuple[float, float], float, Optional[float]]:
    """
    機構級一鍵交易計畫全點位齒輪咬合校準：
      回傳: ((aligned_entry_low, aligned_entry_high), aligned_stop_loss, aligned_take_profit)
    """
    low_aligned, high_aligned = snap_entry_range(entry_low, entry_high, is_etf=is_etf)
    sl_aligned = floor_to_tick(stop_loss, is_etf=is_etf)
    # 防呆：止損價絕不能大於或等於進場下緣 (精確向下退回 1 個法定跳動檔位，平滑跨越階梯邊界)
    if sl_aligned >= low_aligned:
        sl_aligned = tick_step(low_aligned, -1, is_etf=is_etf)

    tp_aligned = round_to_tick(take_profit, is_etf=is_etf) if take_profit and take_profit > 0 else None
    return (low_aligned, high_aligned), sl_aligned, tp_aligned

def tick_step(price: float, n_ticks: int, *, is_etf: bool = False, is_futures: bool = False) -> float:
    """
    自給定價格向上(+)或向下(-)步進 n 個法定 tick 檔位，支援自動平滑跨越階梯邊界。
    """
    cur = round_to_tick(price, is_etf=is_etf, is_futures=is_futures)
    step = 1 if n_ticks > 0 else -1
    remaining = abs(n_ticks)
    
    while remaining > 0:
        tick = get_tick_size(cur if step > 0 else cur - 0.0001, is_etf=is_etf, is_futures=is_futures)
        cur = round(cur + step * tick, 4)
        cur = round_to_tick(cur, is_etf=is_etf, is_futures=is_futures)
        remaining -= 1
        if cur <= 0:
            return 0.0
            
    return cur

def is_valid_tick_price(price: float, *, is_etf: bool = False, is_futures: bool = False) -> bool:
    """
    剛性校驗給定價格是否完全吻合台股法定跳動檔位 (Zero Deviation)
    """
    if isinstance(price, bool) or not math.isfinite(price) or price <= 0:
        return False
    tick = get_tick_size(price, is_etf=is_etf, is_futures=is_futures)
    d_price = _to_decimal(price)
    d_tick = _to_decimal(tick)
    remainder = d_price % d_tick
    return remainder == Decimal('0') or remainder < Decimal('1e-8') or (d_tick - remainder) < Decimal('1e-8')


def snap_order_matrix(
    entry_price: float,
    stop_loss: float,
    take_profit: Optional[float] = None,
    break_even: Optional[float] = None,
    *,
    is_etf: bool = False,
) -> dict:
    """
    將所有實戰價格剛性咬合至台股法定跳動檔位 (TWSE Tick Mesh):
    - entry_price: 買單採用 round_to_tick / floor_to_tick
    - stop_loss: 停損保護絕不提早觸發，採用 floor_to_tick
    - break_even: 全倉保本點絕不能低於成本，採用 ceil_to_tick (向上咬合)
    - take_profit: 停利採用 round_to_tick (或 floor_to_tick 保守取利)
    """
    snapped_entry = round_to_tick(entry_price, is_etf=is_etf) if entry_price > 0 else 0.0
    snapped_sl = floor_to_tick(stop_loss, is_etf=is_etf) if stop_loss > 0 else 0.0
    snapped_tp = round_to_tick(take_profit, is_etf=is_etf) if (take_profit and take_profit > 0) else None
    snapped_be = ceil_to_tick(break_even, is_etf=is_etf) if (break_even and break_even > 0) else None
    return {
        "entry_price": snapped_entry,
        "entry": snapped_entry,
        "stop_loss": snapped_sl,
        "take_profit": snapped_tp,
        "break_even": snapped_be
    }


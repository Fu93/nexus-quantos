"""Deterministic daily stop/target simulation for the local strategy.db ledger."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math

import pandas as pd

from core.tick_mesh import is_valid_tick_price, tw_tick_flags
from core.trading_calendar import next_trading_day
from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost


@dataclass(frozen=True)
class ExitLeg:
    day: str
    quantity: int
    price: float
    reason: str


def _price(value, flags):
    try:
        if isinstance(value, bool):
            return None
        value = float(value)
        return value if math.isfinite(value) and value > 0 and is_valid_tick_price(value, **flags) else None
    except (TypeError, ValueError, OverflowError):
        return None


def daily_path(data, code, start, end):
    """Stop at a missing, duplicate or invalid session. Never fill a gap with a close."""
    if data is None or data.empty or not {"date", "open", "close"} <= set(data):
        return
    flags = tw_tick_flags(code)
    days = pd.to_datetime(data["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    frame = data.assign(_day=days).loc[days.between(start, end)]
    expected = date.fromisoformat(start)
    for day, block in frame.groupby("_day", sort=True):
        if day != expected.isoformat() or len(block) != 1:
            return
        row = block.iloc[0]
        if "stock_id" in row and str(row["stock_id"]) != code:
            return
        open_, low, high, close = (
            _price(row.get(field), flags) for field in
            ("open", "min" if "min" in row else "low", "max" if "max" in row else "high", "close")
        )
        if (None in (open_, low, high, close) or low > min(open_, close)
                or high < max(open_, close)):
            return
        for col in ("volume", "Trading_Volume"):
            if col in row and pd.notna(row[col]):
                try:
                    volume = float(row[col])
                except (TypeError, ValueError, OverflowError):
                    return
                if not math.isfinite(volume) or volume <= 0:
                    return
                break
        yield day, open_, low, high, close
        expected = next_trading_day(expected)


def simulate(data, *, stock_id, entry_date, as_of_date, entry_price, quantity, direction,
             stop, target, max_hold, first_target=None, first_pct=50) -> list[ExitLeg]:
    """A T+1 open can hit a stop on day one. Prefer the adverse path on daily collisions.

    The entry session counts as day one. A moved stop takes effect from the
    next session. A time exit uses that session's close. Retain any partial
    realization even when the rest of the position remains open.
    """
    flags = tw_tick_flags(stock_id)
    if (type(quantity) is not int or quantity <= 0 or type(max_hold) is not int or max_hold < 1
            or direction not in (-1, 1) or isinstance(direction, bool)
            or not all(_price(v, flags) is not None for v in (entry_price, stop, target))
            or direction * (entry_price - stop) <= 0 or direction * (target - entry_price) <= 0):
        raise ValueError("INVALID_PAPER_EXIT")
    unit = 1000 if direction < 0 else 1
    if quantity % unit:
        raise ValueError("INVALID_SHORT_LOT")
    if first_target is not None and (
            not _price(first_target, flags) or not 0 < first_pct < 100
            or direction * (first_target - entry_price) <= 0 or direction * (target - first_target) <= 0):
        raise ValueError("INVALID_PARTIAL_EXIT")
    partial = int(quantity * first_pct / 100 // unit) * unit if first_target is not None else 0
    remaining = quantity
    legs = []
    for count, (day, opening, low, high, close) in enumerate(
            daily_path(data, stock_id, entry_date, as_of_date), 1):
        if count == 1 and not math.isclose(opening, entry_price, abs_tol=1e-8):
            # A revised or adjusted series must be reconciled to the fill basis.
            break
        adverse, favorable = (low, high) if direction == 1 else (high, low)
        if direction * (adverse - stop) <= 0:
            actual = min(opening, stop) if direction == 1 else max(opening, stop)
            legs.append(ExitLeg(day, remaining, actual, "停損觸發"))
            break
        if partial and not legs and direction * (favorable - first_target) >= 0:
            legs.append(ExitLeg(day, partial, first_target, "第一段停利"))
            remaining -= partial
            stop = entry_price
        if direction * (favorable - target) >= 0:
            legs.append(ExitLeg(day, remaining, target, "目標停利"))
            break
        if count == max_hold:
            legs.append(ExitLeg(day, remaining, close, "時間出場"))
            break
    return legs


def realized(stock_id, entry, direction, quantity, legs):
    """Return the actual weighted exit and net percentage. Charge each order separately."""
    if not legs or sum(leg.quantity for leg in legs) != quantity:
        raise ValueError("INCOMPLETE_EXIT")
    proceeds = math.fsum(leg.price * leg.quantity for leg in legs)
    costs = _calculate_trade_cost(stock_id, entry, quantity, is_sell=direction < 0)
    costs += math.fsum(_calculate_trade_cost(stock_id, leg.price, leg.quantity, is_sell=direction > 0)
                       for leg in legs)
    pnl = direction * (proceeds - entry * quantity) - costs
    return proceeds / quantity, 100 * pnl / (entry * quantity)

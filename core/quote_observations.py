"""Checks and metrics for sampled TWSE and TPEx quotes in Taipei time."""
from __future__ import annotations

from datetime import datetime, time
import math
from numbers import Real
import os

from core.tick_mesh import get_tick_size, tw_tick_flags


# Quotes are polled every five seconds. Stale books and sampling gaps break OFI.
MAX_AGE_SEC = 30
MAX_SAMPLES = 60


def market_open(now: datetime) -> bool:
    from core.trading_calendar import has_calendar_coverage, is_trading_day

    return (os.getenv("QUANTOS_OFFLINE") != "1" and os.getenv("QUANTOS_FROZEN_DEMO") != "1"
            and now.tzinfo is not None and time(9) <= now.time() <= time(13, 30)
            and has_calendar_coverage(now.date()) and is_trading_day(now.date()))


def fresh(snapshot, code: str, now: datetime) -> bool:
    return bool(snapshot and snapshot.symbol == code and market_open(now)
                and snapshot.data_date == now.date().isoformat()
                and (snapshot.update_ms is None or snapshot.update_ms <= now.timestamp() * 1000)
                and 0 <= now.timestamp() - snapshot.timestamp <= MAX_AGE_SEC
                and 0 <= (now - datetime.combine(now.date(), time.fromisoformat(snapshot.match_time),
                                                  tzinfo=now.tzinfo)).total_seconds() <= MAX_AGE_SEC)


def spread_ticks(symbol, bid, ask):
    """Count legal increments even on opposite sides of a tick-size boundary."""
    flags = tw_tick_flags(symbol)
    current, end = round(bid * 100), round(ask * 100)
    if not 0 < current < end:
        return None
    count = 0
    while current < end:
        step = round(100 * get_tick_size(current / 100, **flags))
        # Advance a whole price band at a time. Tick sizes never decrease here.
        if get_tick_size((end - 1) / 100, **flags) == step / 100:
            if (end - current) % step:
                return None
            count += (end - current) // step
            break
        current += step
        count += 1
    return count if current <= end else None


def top_of_book(snapshot) -> dict:
    """A single paired observation. It has no signed order flow on its own."""
    bid, bq = snapshot.bids[0]
    ask, aq = snapshot.asks[0]
    return {"timestamp_ms": round(snapshot.timestamp * 1000),
            "bid_price_1": bid, "bid_volume_1": bq, "ask_price_1": ask, "ask_volume_1": aq}


def quote_deltas(previous: dict, current: dict) -> tuple[float, float]:
    """Cont, Kukanov and Stoikov bid and ask contributions over one interval."""
    bp, bv = previous["bid_price_1"], previous["bid_volume_1"]
    ap, av = previous["ask_price_1"], previous["ask_volume_1"]
    bid, bq = current["bid_price_1"], current["bid_volume_1"]
    ask, aq = current["ask_price_1"], current["ask_volume_1"]
    delta_bid = (bq if bid >= bp else 0) - (bv if bid <= bp else 0)
    delta_ask = (aq if ask <= ap else 0) - (av if ask >= ap else 0)
    return float(delta_bid), float(delta_ask)


def validate_top(row):
    bid, ask = row["bid_price_1"], row["ask_price_1"]
    bq, aq = row["bid_volume_1"], row["ask_volume_1"]
    if (not all(isinstance(v, Real) and not isinstance(v, bool) and 0 < v < 1e12
                and math.isfinite(v) for v in (bid, ask, bq, aq))
            or bid >= ask or int(bq) != bq or int(aq) != aq):
        raise ValueError("Invalid two-sided quote")


def observed_flow(history: list[dict]) -> dict:
    """Measure consecutive changes. Duplicate snapshots are never new intervals."""
    latest = cumulative = None
    for i, current in enumerate(history):
        validate_top(current)
        if type(current["timestamp_ms"]) is not int or current["timestamp_ms"] <= 0:
            raise ValueError("Invalid exchange timestamp")
        if i:
            previous = history[i - 1]
            if not 0 < current["timestamp_ms"] - previous["timestamp_ms"] <= MAX_AGE_SEC * 1000:
                raise ValueError("Repeated, reversed or stale top of book")
            bid, ask = quote_deltas(previous, current)
            latest = bid - ask
            cumulative = (cumulative or 0.0) + latest
    return {
        "ofi": latest, "cum_ofi": cumulative, "ofi_intervals": max(0, len(history) - 1),
        "ofi_basis": "sampled_best_quotes", "ofi_unit": "lots",
        "ofi_window_start_ms": history[0]["timestamp_ms"] if latest is not None else None,
    }

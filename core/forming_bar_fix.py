"""Completion boundary for Taiwan end-of-day provider bars.

The exchange closes at 13:30 local time. Wait for the provider's settlement
buffer as well. Never replace an unsettled volume with a prior session.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Sequence

from core.market_time import market_now
from core.trading_calendar import current_session_day, previous_trading_day


def settled_session(now: datetime | None = None, settle_hour: int = 14) -> date:
    """Latest eligible daily provider bar. Naive local times use Taipei."""
    local = now or market_now()
    if local.tzinfo is not None:
        local = local.astimezone(timezone(timedelta(hours=8)))
    day = current_session_day(local.date())
    if day == local.date() and local.hour < settle_hour:
        return previous_trading_day(day)
    return day


def last_bar_is_forming(dates: Sequence[str], settle_hour: int = 14) -> bool:
    """A reported session after the completion boundary is not a usable close."""
    return bool(len(dates)) and dates[-1] > settled_session(settle_hour=settle_hour).isoformat()


def repair_forming_bar_volume(dates, volumes, now=None) -> dict:
    """Legacy diagnostic retained for callers. It never modifies observations."""
    valid = len(dates) > 0 and len(dates) == len(volumes)
    return {
        "patched": False,
        "date": dates[-1] if valid else None,
        "value": None,
        "reason": "volume_carry_disabled" if valid else "size_mismatch_or_empty",
    }

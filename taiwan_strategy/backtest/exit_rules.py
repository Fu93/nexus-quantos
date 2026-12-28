"""Price rules that use the orders in force before the session opens."""
from __future__ import annotations

import math

from core.tick_mesh import ordinary_equity_band, tw_tick_flags


def at_band(reference, session, side, symbol, price):
    if any(tw_tick_flags(symbol).values()):
        return False
    if (not isinstance(reference, (int, float)) or isinstance(reference, bool)
            or not math.isfinite(reference) or reference <= 0):
        return False
    low, high = ordinary_equity_band(reference, session=session)
    return abs(price - (high if side > 0 else low)) < 1e-8


def active_stop(side, fixed, trailing):
    """Only an already activated trailing stop can tighten the protective order."""
    if trailing > 0 and (trailing - fixed) * side > 0:
        return trailing, "Trailing stop 觸發"
    return fixed, "停損觸發"


def stop_precedes_target(policy, opening, stop, target):
    """A daily range cannot tell us which order filled first. Ties favor protection."""
    return policy == "sl_first" or abs(opening - stop) <= abs(opening - target)

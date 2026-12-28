"""Common close-to-close intervals for the allocator API and the HRP CLI."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime


class InsufficientCoverage(ValueError):
    """A valid universe can lack enough shared observations to fit a portfolio."""

    def __init__(self, counts, common, needed):
        self.counts, self.common, self.needed = counts, common, needed
        short = [s for s, count in counts.items() if count < needed]
        if short:
            text = f"Insufficient historical price data for {', '.join(short)} (need at least {needed} closes per symbol)"
        else:
            text = f"Insufficient overlapping prices for {', '.join(counts)} ({common} common closes, need {needed})"
        super().__init__(text)


def aligned_returns(
    series: Mapping[str, tuple[Sequence[str], Sequence[float]] | None],
    *,
    min_returns: int,
    window: int | None = None,
    allow_single: bool = False,
) -> tuple[list[str], list[list[float]]]:
    """Return close dates and one fewer returns, preserving the requested symbol order.

    Intersect *before* differencing. When one asset missed a session the next
    available return must span the very same interval for every asset.
    """
    if len(series) < 2 and not (allow_single and len(series) == 1):
        raise ValueError("Portfolio optimization requires at least 2 distinct symbols")
    if min_returns < 1 or (window is not None and window < min_returns):
        raise ValueError(f"At least {min_returns} common returns are required")
    needed = (window or min_returns) + 1
    prices: dict[str, dict[str, float]] = {}
    for symbol, data in series.items():
        if data is None:
            prices[symbol] = {}
            continue
        obs: dict[str, float] = {}
        try:
            for day, price in zip(*data, strict=True):
                key = day.date().isoformat() if isinstance(day, datetime) else str(day)
                if date.fromisoformat(key).isoformat() != key or isinstance(price, bool):
                    raise ValueError("invalid date or boolean price")
                value = float(price)
                if key in obs or not math.isfinite(value) or value <= 0:
                    raise ValueError("duplicate date or invalid closing price")
                obs[key] = value
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"Invalid price history for {symbol} ({exc})") from exc
        prices[symbol] = obs
    dates = sorted(set.intersection(*(set(d) for d in prices.values())))
    if len(dates) < needed:
        raise InsufficientCoverage({s: len(d) for s, d in prices.items()}, len(dates), needed)
    if window is not None:
        dates = dates[-needed:]
    returns = [[obs[end] / obs[start] - 1 for start, end in zip(dates, dates[1:])]
               for obs in prices.values()]
    if any(not math.isfinite(r) or r <= -1 for row in returns for r in row):
        raise ValueError("Invalid common return interval")
    return dates, returns

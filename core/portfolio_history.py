"""Common close-to-close intervals for the allocator API and the HRP CLI."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date


def aligned_returns(
    series: Mapping[str, tuple[Sequence[str], Sequence[float]] | None],
    *,
    min_returns: int,
    window: int | None = None,
) -> tuple[list[str], list[list[float]]]:
    """Return close dates and one fewer returns, preserving the requested symbol order.

    Intersect *before* differencing. When one asset missed a session the next
    available return must span the very same interval for every asset.
    """
    if len(series) < 2:
        raise ValueError("Portfolio optimization requires at least 2 distinct symbols")
    if min_returns < 1 or (window is not None and window < min_returns):
        raise ValueError(f"At least {min_returns} common returns are required")
    needed = (window or min_returns) + 1
    prices: dict[str, dict[str, float]] = {}
    missing = []
    for symbol, data in series.items():
        if data is None or min(len(data[0]), len(data[1])) < needed:
            missing.append(symbol)
            continue
        obs: dict[str, float] = {}
        try:
            for day, price in zip(*data, strict=True):
                key = date.fromisoformat(str(day)[:10]).isoformat()
                value = float(price)
                if key in obs or not math.isfinite(value) or value <= 0:
                    raise ValueError("duplicate date or invalid closing price")
                obs[key] = value
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Invalid price history for {symbol} ({exc})") from exc
        prices[symbol] = obs
    if missing:
        raise ValueError(f"Insufficient historical price data for {', '.join(missing)} "
                         f"(need at least {needed} closes per symbol)")
    dates = sorted(set.intersection(*(set(d) for d in prices.values())))
    if len(dates) < needed:
        raise ValueError(f"Insufficient overlapping prices for {', '.join(series)} "
                         f"({len(dates)} common closes, need {needed})")
    if window is not None:
        dates = dates[-needed:]
    returns = [[obs[end] / obs[start] - 1 for start, end in zip(dates, dates[1:])]
               for obs in prices.values()]
    return dates, returns

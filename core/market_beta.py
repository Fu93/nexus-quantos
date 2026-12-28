"""OLS on matched returns, independent of any policy for sizing a short overlay."""
from __future__ import annotations

from dataclasses import dataclass
from math import fsum, isfinite, sqrt
from numbers import Real

from core.market_time import parse_as_of_date
from core.trading_calendar import has_calendar_coverage, is_trading_day, next_trading_day


@dataclass(frozen=True)
class MarketFit:
    beta: float
    intercept: float
    r_squared: float | None
    residual_variance: float
    observations: int
    beta_se: float | None


def finite(value):
    try:
        return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)
    except (ValueError, OverflowError, TypeError):
        return False


def fit_returns(asset, market, *, minimum=5, require_variance=False) -> MarketFit:
    """Fit r_asset = intercept + beta * r_market. The intercept has the input time unit."""
    if len(asset) != len(market):
        raise ValueError("UNALIGNED_OBSERVATIONS")
    n = len(market)
    if n < max(minimum, 2):
        raise ValueError("INSUFFICIENT_ALIGNED_OBSERVATIONS")
    if any(not finite(x) or x <= -1 for row in (asset, market) for x in row):
        raise ValueError("INVALID_RETURN")
    try:
        mx, my = fsum(market) / n, fsum(asset) / n
        dx = [float(v) - mx for v in market]
        dy = [float(v) - my for v in asset]
        ssx = fsum(x*x for x in dx)
        ssy = fsum(y*y for y in dy)
        if ssx / (n - 1) < 1e-12:
            raise ValueError("BENCHMARK_VARIANCE_ZERO")
        if require_variance and ssy / (n - 1) < 1e-12:
            raise ValueError("ASSET_VARIANCE_ZERO")
        slope = fsum(x*y for x, y in zip(dx, dy)) / ssx
        intercept = my - slope * mx
        sse = fsum((y - slope*x)**2 for x, y in zip(dx, dy))
        if not all(isfinite(value) for value in (ssx, ssy, slope, intercept, sse)):
            raise ValueError("INVALID_REGRESSION")
        r2 = min(1., max(0., 1. - sse / ssy)) if ssy / (n - 1) >= 1e-12 else None
        se = sqrt(sse / (n - 2) / ssx) if n > 2 else None
        return MarketFit(slope, intercept, r2, sse / (n - 1), n, se)
    except OverflowError as exc:
        raise ValueError("INVALID_REGRESSION") from exc


def directional_beta(asset, market, *, downside):
    """Estimate slopes with a separate intercept in each direction. Omit flat sessions."""
    if len(asset) != len(market):
        raise ValueError("UNALIGNED_OBSERVATIONS")
    leg = "DOWNSIDE" if downside else "UPSIDE"
    pairs = [(a, m) for a, m in zip(asset, market) if (m < 0 if downside else m > 0)]
    count = len(pairs)
    if count < 5:
        return None, f"INSUFFICIENT_{leg}_OBSERVATIONS", count
    try:
        fit = fit_returns(*zip(*pairs))
    except ValueError as exc:
        if str(exc) != "BENCHMARK_VARIANCE_ZERO":
            raise
        return None, f"{leg}_VARIANCE_ZERO", count
    return fit.beta, "MEASURED", count


def _prices(values, dates, through):
    if len(values) != len(dates):
        raise ValueError("UNALIGNED_OBSERVATIONS")
    out = {}
    prior = None
    for key, price in zip(dates, values):
        day = parse_as_of_date(key)
        if through is not None and day > through:
            continue
        if prior is not None and day <= prior:
            raise ValueError("UNSORTED_OR_DUPLICATE_DATES")
        prior = day
        if price is None:
            continue
        if not finite(price) or price <= 0:
            raise ValueError("INVALID_CLOSE")
        if has_calendar_coverage(day) and is_trading_day(day):
            out[day] = float(price)
    return out


def paired_closes(asset, benchmark, *, asset_dates=None, benchmark_dates=None, window=60, minimum=10, through=None):
    """Use the latest contiguous sequence. Missing rows never shift other dates."""
    if asset is None or benchmark is None or not len(asset) or not len(benchmark):
        raise ValueError("INSUFFICIENT_ALIGNED_OBSERVATIONS")
    if asset_dates is None and benchmark_dates is None:
        if len(asset) != len(benchmark) or through is not None:
            raise ValueError("UNALIGNED_OBSERVATIONS")
        if len(asset) < minimum:
            raise ValueError("INSUFFICIENT_ALIGNED_OBSERVATIONS")
        if any(not finite(x) or x <= 0 for row in (asset, benchmark) for x in row[-window:]):
            raise ValueError("INVALID_CLOSE")
        return list(asset[-window:]), list(benchmark[-window:]), []
    if asset_dates is None or benchmark_dates is None:
        raise ValueError("UNALIGNED_OBSERVATIONS")
    last = parse_as_of_date(through) if through is not None else None
    stocks, index = _prices(asset, asset_dates, last), _prices(benchmark, benchmark_dates, last)
    if not stocks or not index:
        raise ValueError("INSUFFICIENT_ALIGNED_OBSERVATIONS")
    if last is None:
        last = parse_as_of_date(asset_dates[-1])
        if last != parse_as_of_date(benchmark_dates[-1]):
            raise ValueError("STALE_BENCHMARK_OR_ASSET")
    if last not in stocks or last not in index:
        raise ValueError("MISSING_FINAL_CLOSE")
    keep = []
    for day in sorted(stocks.keys() & index.keys(), reverse=True):
        if day > last:
            continue
        if keep and next_trading_day(day) != keep[-1]:
            break
        keep.append(day)
        if len(keep) == window:
            break
    if len(keep) < minimum:
        raise ValueError("INSUFFICIENT_ALIGNED_OBSERVATIONS")
    keep.reverse()
    return [stocks[d] for d in keep], [index[d] for d in keep], [d.isoformat() for d in keep]

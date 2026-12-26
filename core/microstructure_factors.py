"""Keep daily close statistics, sampled quotes and execution data separate."""
from __future__ import annotations

import logging
from numbers import Real
import re
from statistics import median, stdev

import numpy as np
import polars as pl

from core.chart_observations import daily_chart_window
from core.quote_observations import MAX_SAMPLES, observed_flow, quote_deltas, validate_top
from core.trading_constants import TRADING_DAYS_PER_YEAR

logger = logging.getLogger(__name__)


def calculate_ofi(quotes_df: pl.DataFrame, levels: int = 1) -> pl.DataFrame:
    """One row per time-stamped two-sided quote in a continuous sampling period.

    A first observation has no previous quote. Deeper levels of the same
    observation must never be supplied as extra rows.
    """
    if type(levels) is not int or levels != 1:
        raise ValueError("Only best-quote OFI is supported")
    rows = quotes_df.to_dicts()
    observed_flow(rows)  # Includes timestamp, order and gap checks.
    changes = [quote_deltas(prev, cur) for prev, cur in zip(rows, rows[1:])]
    return (
        quotes_df.with_columns(
            pl.Series("delta_bid_vol", [None] * bool(rows) + [x[0] for x in changes], dtype=pl.Float64),
            pl.Series("delta_ask_vol", [None] * bool(rows) + [x[1] for x in changes], dtype=pl.Float64),
        )
        .with_columns((pl.col("delta_bid_vol") - pl.col("delta_ask_vol")).alias("ofi"))
        .with_columns(pl.col("ofi").cum_sum().alias("cum_ofi"))
    )


def _positive_vector(values) -> np.ndarray:
    result = np.asarray(values)
    if (result.ndim != 1 or result.dtype.kind not in "iuf" or not np.isfinite(result).all()
            or (result <= 0).any() or (result > 1e12).any()):
        raise ValueError("Expected a vector of finite, positive observations")
    return result.astype(float)


def _whole_size(value, limit: int) -> int:
    if (not isinstance(value, Real) or isinstance(value, bool) or not 0 < value <= limit
            or int(value) != value):
        raise ValueError("Expected a positive whole quantity within bounds")
    return int(value)


def calculate_vpin(
    trade_prices: np.ndarray,
    trade_volumes: np.ndarray,
    bucket_size: float | None = None,
    window_buckets: int = 50,
) -> dict:
    """Tick-rule absolute volume imbalance for a single ordered execution stream.

    Set the bucket size in shares *before* this sample. Carry the last known
    price-change sign through ties. Count all volume against the clock, but
    reject windows containing unclassified shares or unfinished buckets.
    This statistic cannot identify trader intent or calibrate an alert.
    """
    prices = _positive_vector(trade_prices)
    sizes = _positive_vector(trade_volumes)
    window = _whole_size(window_buckets, 10_000)
    if sizes.size != prices.size or np.any(sizes % 1):
        raise ValueError("Each execution must have a price and a whole share count")
    result = {
        "current_vpin": None, "toxicity_regime": "UNAVAILABLE", "is_toxic_alert": None,
        "total_buckets": 0, "window_buckets": window, "bucket_size": None,
        "vpin_series": [], "unclassified_shares": None, "partial_shares": None,
        "basis": "tick_rule_absolute_imbalance", "volume_unit": "shares",
    }
    if bucket_size is None:
        return {**result, "reason": "BUCKET_SIZE_REQUIRED"}
    size = _whole_size(bucket_size, 10**12)
    volumes = sizes.astype(np.int64).tolist()
    total = sum(volumes)
    full, partial = divmod(total, size)
    first_move = next((i for i in range(1, len(prices)) if prices[i] != prices[i-1]), len(prices))
    unknown = sum(volumes[:first_move])
    start = (unknown + size - 1) // size
    result.update(bucket_size=size, total_buckets=full, partial_shares=partial,
                  unclassified_shares=unknown, excluded_buckets=min(full, start))
    if full - start < window:
        return {**result, "reason": "INSUFFICIENT_CLASSIFIED_VOLUME"}

    # Bound memory for a block much larger than the bucket size. Retain the
    # last 10,000 window values even if one print crosses billions of buckets.
    start = max(start, full - window - 9_999)
    left, right = start * size, full * size
    imbalances = []
    pos = unknown
    signed = sign = 0
    for i in range(first_move, len(prices)):
        if prices[i] != prices[i-1]:
            sign = 1 if prices[i] > prices[i-1] else -1
        end = pos + volumes[i]
        cursor = max(left, pos)
        while cursor < min(end, right):
            take = min(size - cursor % size, end - cursor)
            signed += sign * take
            cursor += take
            if cursor % size == 0:
                imbalances.append(abs(signed))
                signed = 0
        pos = end
        if pos >= right:
            break
    sums = np.cumsum([0, *imbalances], dtype=np.int64)
    series = ((sums[window:] - sums[:-window]) / (window * size)).tolist()
    return {**result, "reason": None, "current_vpin": series[-1], "vpin_series": series,
            "first_window_end_bucket": start + window}


def calculate_two_scale_realized_volatility(prices: np.ndarray, slow_k: int = 5) -> float | None:
    """Small-sample adjusted two-scale volatility over the supplied intraday span.

    Input is a single, regularly sampled interval. No annualization. Negative
    variance estimates cannot be reported as a zero-volatility observation.
    """
    k = _whole_size(slow_k, 100_000)
    if k < 2:
        raise ValueError("Need two distinct sampling scales")
    values = _positive_vector(prices)
    n = len(values) - 1
    if n < 2*k:
        return None
    logs = np.log(values)
    fast = np.sum(np.diff(logs)**2)
    slow = np.sum((logs[k:] - logs[:-k])**2) / k
    ratio = (n - k + 1) / (k * n)
    variance = (slow - ratio * fast) / (1 - ratio)
    return float(np.sqrt(variance)) if variance >= 0 else None


def _daily_summary(code: str) -> dict | None:
    """Show descriptive statistics on raw closes, using prior volume for comparison."""
    bars = daily_chart_window(code, 81)
    if not bars:
        return None
    returns = np.diff(np.log([bar["close"] for bar in bars])).tolist()
    for i, bar in enumerate(bars):
        prior = bars[i-1]["close"] if i else None
        typical = median(x["volume"] for x in bars[i-20:i]) if i >= 20 else None
        bar.update(
            return_fraction=bar["close"] / prior - 1 if prior else None,
            range_fraction=(bar["high"] - bar["low"]) / prior if prior else None,
            prior_median_shares_20=typical,
            relative_volume=bar["volume"] / typical if typical else None,
        )
        for window in (20, 60):
            bar[f"volatility_{window}"] = (
                stdev(returns[i-window:i]) * TRADING_DAYS_PER_YEAR ** 0.5 if i >= window else None
            )
    return {
        "observations": bars, "as_of": bars[-1]["time"], "volume_unit": "shares",
        "annual_sessions": TRADING_DAYS_PER_YEAR, "price_basis": "reported_close",
    }


def _book_summary(code: str) -> dict:
    from core.market_streamer import (
        PROVENANCE_SIMULATED, get_order_book, is_trusted_book_snapshot, snapshot_provenance,
    )

    result = {
        "latest_ofi": None, **observed_flow([]), "ofi_available": False, "ofi_data_quality": "UNAVAILABLE",
        "ofi_reason": "NO_CURRENT_BOOK", "rejected_sources": [], "top_imbalance": None,
        "best_bid_lots": None, "best_ask_lots": None, "timestamp_ms": None,
    }
    try:
        snap = get_order_book(code).get_snapshot()
        quality = result["ofi_data_quality"] = snapshot_provenance(snap)
        if quality == PROVENANCE_SIMULATED:
            logger.warning("REJECTED_SIMULATED_MARKET_DATA consumer=microstructure_ofi symbol=%s", code)
            result["rejected_sources"].append({
                "consumer": "microstructure_ofi", "symbol": code, "source": "SIMULATED",
                "reason": "simulated order book cannot produce OFI",
            })
        if not is_trusted_book_snapshot(snap):
            return result
        if snap.get("code") != code:
            raise ValueError("Book symbol mismatch")
        bid, ask = snap["bids"][0], snap["asks"][0]
        top = {
            "timestamp_ms": snap.get("timestamp_ms"), "bid_price_1": bid["price"],
            "bid_volume_1": bid["lots"], "ask_price_1": ask["price"], "ask_volume_1": ask["lots"],
        }
        validate_top(top)
        bq, aq = int(bid["lots"]), int(ask["lots"])
        stamp = top["timestamp_ms"]
        if type(stamp) is not int or stamp <= 0:
            raise ValueError("Missing quote time")
        result.update(top_imbalance=(bq-aq)/(bq+aq), best_bid_lots=bq, best_ask_lots=aq,
                      timestamp_ms=stamp, ofi_reason="NEED_NEXT_QUOTE")
        history = snap.get("best_quotes", [])
        if not isinstance(history, list) or len(history) > MAX_SAMPLES:
            raise ValueError("Invalid quote history")
        if history and any(history[-1][key] != value for key, value in top.items()):
            raise ValueError("Last observation differs from current top of book")
        flow = observed_flow(history)
        if flow["ofi"] is not None:
            result.update(**flow, latest_ofi=flow["ofi"], ofi_available=True, ofi_reason=None)
    except (OSError, AttributeError, TypeError, ValueError, LookupError, OverflowError) as exc:
        logger.warning("OFI_UNAVAILABLE symbol=%s error=%s", code, exc)
        result["ofi_reason"] = "INVALID_OBSERVATIONS"
    return result


def get_microstructure_factor_suite(symbol: str) -> dict:
    """Public snapshots and daily bars cannot establish tick metrics."""
    match = re.fullmatch(r"([A-Z0-9]{4,6})(?:\.TWO?)?", str(symbol).strip().upper())
    if not match:
        return {"status": "error", "message": "INVALID_SYMBOL"}
    code = match.group(1)
    try:
        daily = _daily_summary(code)
    except (OSError, AttributeError, TypeError, ValueError, LookupError, OverflowError) as exc:
        logger.warning("DAILY_HISTORY_UNAVAILABLE symbol=%s error=%s", code, exc)
        daily = None
    book = _book_summary(code)
    flow = book["latest_ofi"]
    label = f"{flow:+.0f} lots" if flow is not None else "N/A"
    available = daily is not None or book["top_imbalance"] is not None
    return {
        "status": "success" if available else "error", "symbol": code,
        **({} if available else {"message": "DATA_UNAVAILABLE"}),
        "daily": daily, "latest_price": daily["observations"][-1]["close"] if daily else None,
        "latest_price_basis": "reported_close" if daily else None,
        "vpin": None, "vpin_reason": "NO_EXECUTION_STREAM", "toxicity_regime": "UNAVAILABLE",
        "is_toxic_alert": None, "two_scale_realized_vol": None, "tsrv_reason": "NO_INTRADAY_GRID",
        **book, "comment": f"OFI: {label} · VPIN: N/A · TSRV: N/A",
    }

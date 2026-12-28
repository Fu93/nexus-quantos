"""Anchored, volume-weighted daily typical prices and estimated volume by price.

Each observation is a traded session. A daily candle cannot identify a trader's
holdings, execution prices or the intraday distribution of transactions.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date
import logging
import math
from numbers import Real
from pathlib import Path
import sqlite3
from typing import NamedTuple

from core.db_helper import db_session
from core.institutional_flows import clean_symbol, history
from core.trading_calendar import is_trading_day, next_trading_day

DB_PATH = str(Path(__file__).resolve().parents[1] / "data" / "institutional.db")
logger = logging.getLogger(__name__)


class _Bar(NamedTuple):
    high: float
    low: float
    close: float
    shares: int


def _date(value) -> str:
    if isinstance(value, date):
        return value.isoformat()[:10]
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected a calendar date in YYYY-MM-DD format")
    return value


def _bars(highs, lows, closes, volumes, start=0):
    if type(start) is not int or not 0 <= start < len(closes):
        raise ValueError("Missing observations or anchor outside history")
    if any(len(col) != len(closes) for col in (highs, lows, volumes)):
        raise ValueError("Unaligned price and volume histories")
    rows = []
    for h, low, c, v in zip(highs[start:], lows[start:], closes[start:], volumes[start:], strict=True):
        if not all(isinstance(x, Real) and not isinstance(x, bool) and math.isfinite(x) for x in (h, low, c, v)):
            raise ValueError("Prices and volumes must be finite numbers")
        if not (0 < low <= c <= h and v > 0 and v == int(v)):
            raise ValueError("An anchored observation requires a traded bar and a positive share count")
        rows.append(_Bar(float(h), float(low), float(c), int(v)))
    return rows


def _dated(dates, highs, lows, closes, volumes):
    if len(dates) != len(closes):
        raise ValueError("Unaligned date and price histories")
    days = [_date(d) for d in dates]
    if any(b <= a for a, b in zip(days, days[1:])):
        raise ValueError("Trading dates must be unique and increasing")
    return days, _bars(highs, lows, closes, volumes)


def _moments(rows):
    """Weighted population dispersion of daily typical prices (West's update)."""
    weight = 0
    mean = moment = 0.0
    for high, low, close, shares in rows:
        price = math.fsum((high, low, close)) / 3
        weight += shares
        delta = price - mean
        mean += (shares / weight) * delta
        moment += shares * delta * (price - mean)
        sigma = math.sqrt(max(0.0, moment / weight))
        if not math.isfinite(mean) or not math.isfinite(moment):
            raise ValueError("Non-finite anchored moments")
        yield mean, sigma


def _bands(mean: float, sigma: float) -> dict:
    return {
        "sigma": round(sigma, 2),
        "upper_1s": round(mean + sigma, 2), "lower_1s": round(mean - sigma, 2),
        "upper_2s": round(mean + 2 * sigma, 2), "lower_2s": round(mean - 2 * sigma, 2),
    }


def calc_anchored_vwap_with_bands(start_idx, highs, lows, closes, volumes):
    rows = _bars(highs, lows, closes, volumes, start_idx)
    mean, sigma = list(_moments(rows))[-1]
    return mean, sigma, _bands(mean, sigma)


def calc_anchored_vwap_for_index(start_idx, highs, lows, closes, volumes):
    return calc_anchored_vwap_with_bands(start_idx, highs, lows, closes, volumes)[0]


def _series(days, rows):
    points = []
    for day, (mean, sigma) in zip(days, _moments(rows), strict=True):
        points.append({"time": day, "vwap": round(mean, 2), **_bands(mean, sigma)})
    return points, mean, sigma


def calc_anchored_vwap_series(start_idx, dates, highs, lows, closes, volumes):
    days, rows = _dated(dates, highs, lows, closes, volumes)
    if type(start_idx) is not int or not 0 <= start_idx < len(days):
        raise ValueError("Invalid start index")
    return _series(days[start_idx:], rows[start_idx:])[0]


def detect_institutional_inflow_epoch(symbol, dates, db_path=DB_PATH):
    """Most recent observed nonpositive → positive foreign plus trust flow."""
    if len(dates) < 2:
        return None
    try:
        reports = history(db_path, symbol, as_of_date=dates[-1], limit=min(len(dates), 2500))
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.debug("Skipping flow anchor for %s (%s)", symbol, exc)
        return None
    for current, prior in zip(reports, reports[1:]):
        if current.foreign + current.trust <= 0 or prior.foreign + prior.trust > 0:
            continue
        idx = bisect_left(dates, current.day)
        if 0 < idx < len(dates) and (dates[idx - 1], dates[idx]) == (prior.day, current.day):
            return current.day, idx
    return None


def detect_corporate_event_anchor(symbol, dates, db_path=DB_PATH):
    """Use only an actual dated entry in the local event calendar."""
    if not dates or not Path(db_path).is_file():
        return None
    try:
        code = clean_symbol(symbol)
        with db_session(db_path, readonly=True) as db:
            if not db.execute("PRAGMA table_info(corporate_event_calendar)").fetchone():
                return None
            rows = db.execute("""
                SELECT DISTINCT event_date FROM corporate_event_calendar
                 WHERE symbol = ? AND event_date BETWEEN ? AND ?
                 ORDER BY event_date DESC
            """, (code, dates[0], dates[-1])).fetchall()
        for (day,) in rows:
            if day in dates:
                return day, dates.index(day)
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.debug("Skipping calendar anchor for %s (%s)", symbol, exc)
    return None


def detect_breakout_anchor(dates, highs, closes, volumes):
    """Close above all prior 20 highs, on at least 120% of their mean volume."""
    if len(dates) != len(closes) or len(highs) != len(dates) or len(volumes) != len(dates):
        raise ValueError("Unaligned breakout observations")
    for i in range(len(dates) - 1, 19, -1):
        prior = volumes[i - 20:i]
        if (all(v > 0 for v in prior) and closes[i] > max(highs[i - 20:i])
                and volumes[i] >= 1.2 * math.fsum(prior) / 20):
            return dates[i], i
    return None


def _volume_grid(rows, num_bins, bounds=None):
    """Estimated shares per bin by interval overlap, including flat candles."""
    if type(num_bins) is not int or not 1 <= num_bins <= 512:
        raise ValueError("Invalid number of volume bins")
    if bounds is not None:
        floor, ceiling = bounds
        if not (0 < floor < ceiling and math.isfinite(ceiling)):
            raise ValueError("Invalid price band")
    else:
        floor, ceiling = min(r.low for r in rows), max(r.high for r in rows)
    if floor == ceiling:
        return [floor, ceiling], [[r.shares] for r in rows]
    width = (ceiling - floor) / num_bins
    edges = [floor + i * width for i in range(num_bins)] + [ceiling]
    if any(b <= a for a, b in zip(edges, edges[1:])):
        raise ValueError("Price range cannot be resolved into bins")
    distribution = []
    for bar in rows:
        if bar.high == bar.low:
            weights = [0.0] * num_bins
            if floor <= bar.low <= ceiling:
                weights[min(num_bins - 1, bisect_right(edges, bar.low) - 1)] = bar.shares
        else:
            weights = [
                max(0.0, min(bar.high, b) - max(bar.low, a)) / (bar.high - bar.low) * bar.shares
                for a, b in zip(edges, edges[1:])
            ]
        distribution.append(weights)
    return edges, distribution


def daily_volume_grid(highs, lows, closes, volumes, num_bins=35, *, bounds=None):
    """Shared price edges and one vector of share estimates per trading day."""
    return _volume_grid(_bars(highs, lows, closes, volumes), num_bins, bounds)


def _profile(rows, num_bins):
    edges, grid = _volume_grid(rows, num_bins)
    amounts = [math.fsum(bucket) for bucket in zip(*grid, strict=True)]
    total = sum(r.shares for r in rows)
    peak = max(amounts)
    maxima = [i for i, value in enumerate(amounts) if math.isclose(value, peak, rel_tol=1e-10)]
    result = {
        "basis": "uniform_daily_range", "unit": "shares", "volume_shares": total,
        "observations": len(rows), "edges": edges, "estimated_shares": amounts,
        "peak_bins": maxima, "poc_volume": round(peak, 1),
    }
    if len(maxima) != 1:
        return {
            **result, "poc": None, "val": None, "vah": None, "is_lvn": None,
            "value_bins": [], "value_fraction": None, "node_type": "NO_UNIQUE_PEAK",
            "node_desc": "多個價位區間並列量峰，無法選定單一峰值與價值區。",
        }
    lower = upper = peak_idx = maxima[0]
    poc = (edges[peak_idx] + edges[peak_idx + 1]) / 2
    cumulative = peak
    while cumulative < total * 0.7 and (lower > 0 or upper < len(amounts) - 1):
        above = amounts[upper + 1] if upper < len(amounts) - 1 else -1.0
        below = amounts[lower - 1] if lower else -1.0
        if above >= below:
            upper += 1
            cumulative += above
        else:
            lower -= 1
            cumulative += below
    val, vah = edges[lower], edges[upper + 1]
    close = rows[-1].close
    current = min(len(amounts) - 1, bisect_right(edges, close) - 1)
    sparse = amounts[current] < 0.35 * peak
    if close > vah:
        node, note = "VA_EXPANSION_BULL", "收盤高於估算價值區上緣。"
    elif close < val:
        node, note = "VA_BREAKDOWN_BEAR", "收盤低於估算價值區下緣。"
    elif abs(close - poc) <= 0.015 * poc:
        node, note = "NEAR_PEAK", "收盤與估算量峰相差不超過 1.5%。"
    elif sparse:
        node, note = "LOW_VOLUME_BIN", "收盤所在區間的估算量低於量峰的 35%。"
    else:
        node, note = "VALUE_AREA_INTERIOR", "收盤位於估算價值區內。"
    return {
        **result, "poc": round(poc, 2), "vah": round(vah, 2), "val": round(val, 2),
        "value_bins": list(range(lower, upper + 1)), "value_fraction": min(cumulative / total, 1.0),
        "is_lvn": sparse, "node_type": node, "node_desc": note,
    }


def calc_anchored_volume_profile(start_idx, highs, lows, closes, volumes, num_bins=20):
    """Estimate a contiguous 70% value area only when the peak is unique."""
    return _profile(_bars(highs, lows, closes, volumes, start_idx), num_bins)


def _anchor(days, rows, index):
    selected = rows[index:]
    points, mean, sigma = _series(days[index:], selected)
    close = selected[-1].close
    return {
        "anchor_date": days[index], "anchor_index": index, "data_date": days[-1],
        "observations": len(selected), "bars_ago": len(selected) - 1,
        "basis": "daily_hlc3_weighted_by_shares", "volume_shares": sum(r.shares for r in selected),
        "avwap": round(mean, 2), "sigma": round(sigma, 2),
        "bands": _bands(mean, sigma), "vp": _profile(selected, 20),
        "z_score": round((close - mean) / sigma, 2) if sigma > 0 else None,
        "deviation_pct": round((close / mean - 1) * 100, 1), "series": points,
        "position": "ABOVE" if close > mean else "BELOW" if close < mean else "AT_AVWAP",
    }


def calc_custom_anchor_vwap(dates, highs, lows, closes, volumes, anchor_date):
    """Roll forward within coverage. Do not substitute another lookback."""
    try:
        target = _date(anchor_date)
    except (ValueError, TypeError):
        return {"status": "DATA_UNAVAILABLE", "reason": "INVALID_ANCHOR_DATE"}
    if not len(dates):
        return {"status": "DATA_UNAVAILABLE", "reason": "NO_TRADED_BARS"}
    days, rows = _dated(dates, highs, lows, closes, volumes)
    bounds = {"requested_date": target, "first_date": days[0], "data_date": days[-1]}
    if target > days[-1]:
        return {**bounds, "status": "DATA_UNAVAILABLE", "reason": "ANCHOR_AFTER_HISTORY"}
    if target < days[0]:
        requested = date.fromisoformat(target)
        if is_trading_day(requested) or next_trading_day(requested).isoformat() != days[0]:
            return {**bounds, "status": "DATA_UNAVAILABLE", "reason": "ANCHOR_BEFORE_HISTORY"}
    index = bisect_left(days, target)
    return {
        **bounds, "status": "OK", "rolled_forward": days[index] != target,
        **_anchor(days, rows, index),
    }


def calc_anchored_vwap_profile(symbol, dates, highs, lows, closes, volumes, db_path=DB_PATH):
    """Present observed event anchors, or a labelled trailing-low reference."""
    try:
        days, rows = _dated(dates, highs, lows, closes, volumes)
    except (TypeError, ValueError, OverflowError):
        return {"status": "DATA_UNAVAILABLE", "anchors": [], "reason": "INVALID_TRADED_BARS"}
    if len(days) < 5:
        return {"status": "INSUFFICIENT_DATA", "anchors": []}
    events = (
        ("INST_INFLOW", "外資與投信合計轉買", detect_institutional_inflow_epoch(symbol, days, db_path)),
        ("CORP_EVENT", "公司行事曆事件", detect_corporate_event_anchor(symbol, days, db_path)),
        ("BREAKOUT", "放量突破起攻錨點", detect_breakout_anchor(days, highs, closes, volumes)),
    )
    choices = [(key, label, event[1]) for key, label, event in events if event is not None]
    if not choices:
        width = min(60, len(days))
        low_idx = min(range(len(days) - width, len(days)), key=lambda i: (rows[i].close, -i))
        choices.append(("CYCLE_LOW", f"近 {width} 日收盤低點", low_idx))
    anchors = []
    for key, label, idx in choices:
        metrics = _anchor(days, rows, idx)
        note = f"{label}起算 AVWAP {metrics['avwap']:.2f}，收盤偏離 {metrics['deviation_pct']:+.1f}%"
        anchors.append({**metrics, "name": label, "type": key, "status": metrics["position"], "desc": note})
    primary = anchors[0]
    position = {"ABOVE": "收盤高於", "BELOW": "收盤低於", "AT_AVWAP": "收盤等於"}[primary["position"]]
    return {
        "status": "OK", "current_price": rows[-1].close, "anchors": anchors,
        "primary_anchor": primary, "primary_cost": primary["avwap"],  # Compatibility field.
        "primary_avwap": primary["avwap"], "primary_deviation": primary["deviation_pct"],
        "primary_z_score": primary["z_score"], "primary_bands": primary["bands"],
        "primary_vp": primary["vp"], "regime_label": position + "錨定均價",
        "detail_desc": primary["desc"] + "。日線典型價依股數加權，無法推算特定投資人的持倉。",
    }

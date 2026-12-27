"""Compare a Taiwan opening gap estimate with the previous close in chronological order."""
from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from core.exchange_quotes import _valid_bar
from core.forming_bar_fix import settled_session
from core.paths import DATA_DIR
from core.trading_calendar import (
    has_calendar_coverage, is_trading_day, next_trading_day, previous_trading_day,
)

INDEX = DATA_DIR / "tw_cache" / "TWII_index.json"
FEATURES = ("TSM", "SOXX", "QQQ")
TRAIN, TEST = 120, 60
TAIPEI = ZoneInfo("Asia/Taipei")


def exchange_bars(path, through):
    """Use only the dates independently reconciled by core.taiex_history."""
    try:
        doc = json.loads(Path(path).read_bytes())
        dates, certified = doc["dates"], doc["twse_sessions"]
        if (doc["sym"] != "^TWII" or doc["twse_volume_basis"] != "FMTQIK_MARKET_SHARES"
                or not isinstance(dates, list) or not isinstance(certified, list)
                or sorted(set(dates)) != dates or sorted(set(certified)) != certified
                or set(certified) - set(dates) or doc.get("n") != len(dates)
                or not all(isinstance(doc[k], list) and len(doc[k]) == len(dates) for k in "ohlcv")):
            return {}
        chosen, out = set(certified), {}
        for i, label in enumerate(dates):
            if label not in chosen or label > through:
                continue
            day = date.fromisoformat(label)
            bar = tuple(doc[k][i] for k in "ohlcv")
            if (not _valid_bar(bar) or bar[1] == bar[2] or label != day.isoformat()
                    or not has_calendar_coverage(day) or not is_trading_day(day)):
                return {}
            out[label] = (bar[0], bar[3])
        return out
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return {}


def _us_at_cutoff(prices, local):
    """Ensure that a replay can neither see future sessions nor read a forming US bar."""
    eastern = local.astimezone(ZoneInfo("America/New_York"))
    cutoff = eastern.date()
    if eastern.hour < 18:
        cutoff -= timedelta(days=1)
    result = {}
    for symbol in FEATURES:
        if not isinstance(prices[symbol], dict):
            return {}
        series = {}
        previous = ""
        for day, close in prices[symbol].items():
            try:
                stamp = date.fromisoformat(day)
            except (TypeError, ValueError):
                return {}
            if stamp > cutoff:
                continue
            if (day != stamp.isoformat() or stamp.weekday() >= 5 or type(close) not in (float, int)
                    or not 0 < close < 10**9 or day <= previous):
                return {}
            series[day] = close
            previous = day
        if not series:
            return {}
        result[symbol] = series
    return result


def _features(prices, bars):
    """Day D US prices become known after Taiwan closes on D, before the next Taiwan open."""
    us = {key: list(prices[key]) for key in FEATURES}
    for day, (_, close) in bars.items():
        stamp = date.fromisoformat(day)
        prev = previous_trading_day(stamp).isoformat()
        target = next_trading_day(stamp).isoformat()
        if prev not in bars or not has_calendar_coverage(date.fromisoformat(target)):
            continue
        values = []
        for symbol, dates in us.items():
            i = bisect_right(dates, day) - 1
            # Exclude unequal return windows and additional US sessions during a Taiwan closure.
            if (i < 1 or dates[i] != day or dates[i-1] != prev
                    or i+1 < len(dates) and dates[i+1] < target):
                break
            values.append(100 * (prices[symbol][day] / prices[symbol][prev] - 1))
        if len(values) == len(FEATURES):
            gap = 10000 * (bars[target][0] / close - 1) if target in bars else None
            yield day, target, [1., *values], gap


def _predict(training, inputs):
    x, y = np.array([r[2] for r in training]), np.array([r[3] for r in training])
    coefficients, _, rank, singular = np.linalg.lstsq(x, y, rcond=None)
    if rank != len(inputs) or singular[-1] < 1e-8 * singular[0]:
        raise ValueError("GAP_UNSTABLE_FIT")
    value = float(np.dot(inputs, coefficients))
    if not np.isfinite(value):
        raise ValueError("GAP_UNSTABLE_FIT")
    return value


def review(prices, now: datetime, *, path=None):
    """Audit the last 60 holdouts. No estimate after the target open or without a better MAE."""
    local = now.astimezone(TAIPEI) if now.tzinfo else now.replace(tzinfo=TAIPEI)
    last = settled_session(local).isoformat()
    summary = {"training": TRAIN, "features": list(FEATURES), "holdouts": 0,
               "estimate_points": None, "range_points": None}
    if not all(prices.get(k) for k in FEATURES):
        return {**summary, "status": "MISSING_US_CLOSES"}
    bars = exchange_bars(path or INDEX, last)
    if not bars:
        return {**summary, "status": "MISSING_EXCHANGE_INDEX"}
    summary["index_through"] = max(bars)
    try:
        prices = _us_at_cutoff(prices, local)
        if not prices:
            return {**summary, "status": "INVALID_US_CLOSES"}
        features = list(_features(prices, bars))
        history = [r for r in features if r[3] is not None]
        summary["eligible"] = len(history)
        if len(history) < TRAIN + TEST:
            return {**summary, "status": "INSUFFICIENT_HISTORY"}
        history = history[-TRAIN-TEST:]
        errors, naive, ledger = [], [], []
        for i in range(TRAIN, len(history)):
            day, target, x, actual = history[i]
            predicted = _predict(history[i-TRAIN:i], x)
            errors.append(abs(predicted - actual))
            naive.append(abs(actual))
            ledger.append({
                "first_training_open": history[i-TRAIN][1], "last_training_open": history[i-1][1],
                "feature_date": day, "target_date": target, "index_close": bars[day][1],
                "index_open": bars[target][0], "estimate_bps": predicted, "actual_bps": actual,
                "absolute_error_bps": errors[-1], "unchanged_error_bps": naive[-1],
            })
        mae, benchmark = float(np.mean(errors)), float(np.mean(naive))
        radius = float(np.quantile(errors, .8, method="higher"))
        summary.update(holdouts=TEST, observations=ledger, first_open=history[TRAIN][1], last_open=history[-1][1],
                       mae_bps=mae, unchanged_mae_bps=benchmark, absolute_error_p80_bps=radius,
                       better_count=sum(a < b for a, b in zip(errors, naive)),
                       worst_error_bps=max(errors), worst_open=ledger[errors.index(max(errors))]["target_date"])
        if mae >= benchmark:
            return {**summary, "status": "NO_IMPROVEMENT"}
        day, target, x, actual = features[-1]
        if day != last or actual is not None or any(max(prices[k]) != last for k in FEATURES):
            return {**summary, "status": "NO_MATCHING_CLOSE"}
        opening = datetime.combine(date.fromisoformat(target), time(9), tzinfo=TAIPEI)
        if local >= opening:
            return {**summary, "status": "SESSION_OPENED"}
        # A Taiwan holiday may span more US sessions. Wait out every intervening weekday.
        pending = opening.date() - timedelta(days=1)
        while pending.weekday() >= 5:
            pending -= timedelta(days=1)
        if local < datetime.combine(pending, time(18), tzinfo=ZoneInfo("America/New_York")):
            return {**summary, "status": "US_CLOSE_PENDING"}
        summary.update(feature_date=day, target_date=target, index_close=bars[day][1])
        training = history[-TRAIN:]
        if any(not min(r[2][j] for r in training) <= value <= max(r[2][j] for r in training)
               for j, value in enumerate(x)):
            return {**summary, "status": "OUTSIDE_HISTORY"}
        expected = _predict(training, x)
        scale = bars[day][1] / 10000
        return {**summary, "status": "RESEARCH_ONLY", "estimate_points": expected * scale,
                "range_points": [(expected - radius) * scale, (expected + radius) * scale]}
    except (TypeError, ValueError, ArithmeticError, np.linalg.LinAlgError):
        return {**summary, "status": "UNSTABLE_MODEL"}

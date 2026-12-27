"""Dated fixed-horizon research outcomes. This module never touches account P&L."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import math
import os
import re

from core import market_time, paths
from core.position_advice import (
    finite, iso_day, observation_key, prediction_sessions, recorded_before_open, symbol_token,
)

FOUR_HOURS = 4 * 3600 * 1000
CRYPTO_WINDOW = 6  # One day to touch the band.
CRYPTO_HOLD = 30  # Five full days from the eligible opening bar.
TW_WINDOW = 5
TW_HOLD = 5       # Five sessions after the fill day.
TAIPEI = timezone(timedelta(hours=8))
CRYPTO_CODE = re.compile(r"[A-Z0-9]{1,24}(?:USDT|USDC|BUSD)")
TW_CODE = re.compile(r"[0-9]{4,6}[A-Z]?(?:\.TWO?)?")


class Unsettled(ValueError):
    """The forecast remains pending. The message is a stable, non-sensitive reason."""


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    volume: float

    def validate(self, *, index=False):
        if (not all(finite(x) for x in (self.open, self.high, self.low, self.close))
                or not 0 < self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high
                or not index and (not finite(self.volume) or self.volume <= 0)):
            raise Unsettled("UNVERIFIED_BAR")
        return self


def _daily(symbol):
    from tw_technical import fetch_ohlcv

    result = fetch_ohlcv(symbol)
    if (not isinstance(result, (list, tuple)) or len(result) != 6 or not result[0]
            or any(len(col) != len(result[0]) for col in result)):
        raise Unsettled("INCOMPLETE_PRICE_HISTORY")
    history = {}
    previous = None
    for raw, *values in zip(*result, strict=True):
        day = iso_day(raw)
        if not day or previous is not None and day <= previous:
            raise Unsettled("AMBIGUOUS_TRADING_DATES")
        history[day] = Bar(*values)
        previous = day
    return history


def _crypto_4h(code, start):
    """Use exchange timestamps, never elapsed machine time or an undated OHLC array."""
    if paths.FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        raise Unsettled("OFFLINE_CRYPTO_HISTORY")
    if not CRYPTO_CODE.fullmatch(code):
        raise Unsettled("UNKNOWN_CRYPTO_SYMBOL")
    from core.crypto.fetcher import _get

    count = CRYPTO_WINDOW + CRYPTO_HOLD - 1
    url = (f"https://fapi.binance.com/fapi/v1/klines?symbol={code}&interval=4h"
           f"&startTime={start}&limit={count}")
    rows = _get(url)
    if not isinstance(rows, list) or not rows:
        raise Unsettled("INCOMPLETE_PRICE_HISTORY")
    history = {}
    for item in rows:
        if (not isinstance(item, list) or len(item) < 7 or type(item[0]) is not int or type(item[6]) is not int
                or item[0] != start + len(history) * FOUR_HOURS or item[6] != item[0] + FOUR_HOURS - 1
                or any(isinstance(v, bool) for v in item[1:6])):
            raise Unsettled("AMBIGUOUS_CANDLE_TIMES")
        history[item[0]] = Bar(*(float(v) for v in item[1:6]))
    return history


def _tw_symbol(row):
    token = symbol_token(row)
    if not TW_CODE.fullmatch(token):
        raise Unsettled("UNKNOWN_TW_SYMBOL")
    code, _, suffix = token.partition(".")
    board = row.get("board")
    if suffix and board and "." + suffix != board:
        raise Unsettled("AMBIGUOUS_BOARD")
    if suffix:
        board = "." + suffix
    elif not board:
        from core.securities_master import SecuritiesMaster

        sec = SecuritiesMaster.get().lookup(code)
        board = sec.board if sec else None
    if board not in (".TW", ".TWO"):
        raise Unsettled("UNKNOWN_BOARD")
    return code + board


def _plan(row):
    raw = row.get("action")
    action = raw.strip().upper() if isinstance(raw, str) else ""
    short = action in ("SELL", "SHORT") or any(k in action for k in ("做空", "追空", "開空", "放空"))
    long = action in ("BUY", "LONG") or any(k in action for k in ("做多", "買進", "買入", "開多"))
    if (short == long or row.get("plan_status") != "ACTIVE" or not finite(row.get("price")) or row["price"] <= 0
            or not finite(row.get("confidence")) or not 0 <= row["confidence"] <= 100):
        raise Unsettled("UNVERIFIED_PLAN")
    band = row.get("entry_range")
    if band is not None and (not isinstance(band, (list, tuple)) or len(band) != 2
                             or not all(finite(x) for x in band) or not 0 < band[0] <= band[1]):
        raise Unsettled("INVALID_ENTRY_ZONE")
    if any(v is not None and (not finite(v) or v <= 0) for v in (row.get("stop_loss"), row.get("take_profit"))):
        raise Unsettled("INVALID_BARRIER")
    return short, band


def _touch(bar, band):
    """Use the open inside the band, otherwise the first boundary crossed. Gaps can miss."""
    if band is None:
        return bar.open
    lo, hi = band
    if bar.high < lo or bar.low > hi:
        return None
    return min(hi, max(lo, bar.open))


def _cost(symbol, price_ratio, *, short, crypto):
    if crypto:
        from core.crypto.constants import COST_TAKER

        return 100 * COST_TAKER * (1 + price_ratio), "TWO_TAKER_FEES"
    from core.trading_constants import STATUTORY_COMMISSION_RATE, classify_instrument, sell_tax_rate

    tax = sell_tax_rate(instrument=classify_instrument(symbol))
    charges = (1 + price_ratio) * STATUTORY_COMMISSION_RATE + (1 if short else price_ratio) * tax
    return 100 * charges, "STATUTORY_NOTIONAL"


def _metrics(row, symbol, entry, bars, *, short, crypto):
    """Fixed holding return with separate, conservative barrier observations."""
    sign = -1 if short else 1
    stop, target = row.get("stop_loss"), row.get("take_profit")
    if ((stop is not None and sign * (entry - stop) <= 0)
            or (target is not None and sign * (target - entry) <= 0)):
        raise Unsettled("INVALID_BARRIER")
    last = bars[-1].close
    cost, basis = _cost(symbol, last / entry, short=short, crypto=crypto)

    def change(price):
        return sign * 100 * (price - entry) / entry

    favorable = adverse = 0.
    outcome = "T5_SETTLED"
    at_open = bars[0].open == entry
    for i, bar in enumerate(bars):
        good, bad = (bar.low, bar.high) if short else (bar.high, bar.low)
        # An intrabar touch cannot collect a high/low that may predate entry.
        if i == 0 and not at_open:
            good = bar.close
        favorable = max(favorable, change(good))
        adverse = max(adverse, -change(bad))
        if outcome == "T5_SETTLED":
            if stop is not None and sign * (bad - stop) <= 0:
                outcome = "SL_HIT"
            elif target is not None and sign * (good - target) >= 0:
                outcome = "TP_HIT"
    offsets = (5, 17) if crypto else (1, 3)
    values = {
        "t1_return_pct": change(bars[offsets[0]].close),
        "t3_return_pct": change(bars[offsets[1]].close),
        "t5_return_pct": change(last), "t5_net_return_pct": change(last) - cost,
        "cost_pct": cost, "mfe_pct": favorable, "mae_pct": adverse,
    }
    if not all(finite(x) for x in values.values()):
        raise Unsettled("INVALID_SETTLEMENT")
    return {
        **{key: round(value, 6) for key, value in values.items()},
        "exit_price": last, "entry_ref": entry, "outcome": outcome, "cost_basis": basis,
        "entry_mode": "zone_touch" if row.get("entry_range") is not None else "next_bar_open",
        "side": "short" if short else "long", "at_open": at_open,
        "return_basis": "FIXED_HORIZON", "bar_count": len(bars),
    }


def _taipei(ts):
    return datetime.fromtimestamp(ts / 1000, tz=TAIPEI)


def _crypto_start(row):
    try:
        stamp = row.get("updated_at") if "updated_at" in row else row["timestamp"]
        if not isinstance(stamp, str) or len(stamp) < 16:
            raise ValueError
        dt = datetime.fromisoformat(stamp)
        dt = dt.astimezone(TAIPEI) if dt.tzinfo else dt.replace(tzinfo=TAIPEI)
        if dt.date() != iso_day(row["date"]):
            raise ValueError
    except (ValueError, KeyError, OverflowError) as exc:
        raise Unsettled("INVALID_PREDICTION_TIME") from exc
    return (int(dt.timestamp() * 1000) // FOUR_HOURS + 1) * FOUR_HOURS


def valid_measurement(row, *, crypto):
    """Reconcile newly written prices, side, costs and returns before using a label."""
    if "settlement_version" not in row:
        return True
    if (row.get("settlement_version") != 2 or row.get("return_basis") != "FIXED_HORIZON"
            or row.get("outcome") not in ("T5_SETTLED", "SL_HIT", "TP_HIT")
            or row.get("bar_count") != (CRYPTO_HOLD if crypto else TW_HOLD + 1)
            or type(row.get("at_open")) is not bool):
        return False
    entry, exit_price = row.get("entry_ref"), row.get("exit_price")
    if not all(finite(x) and x > 0 for x in (entry, exit_price)):
        return False
    try:
        short, band = _plan(row)
        symbol = symbol_token(row).removeprefix("CRYPTO:") if crypto else _tw_symbol(row)
        if (row.get("instrument") != symbol or row.get("side") != ("short" if short else "long")
                or band and (row.get("entry_mode") != "zone_touch" or not band[0] <= entry <= band[1])
                or not band and (row.get("entry_mode") != "next_bar_open" or not row["at_open"])):
            return False
        gross = (-1 if short else 1) * 100 * (exit_price - entry) / entry
        cost, basis = _cost(symbol, exit_price / entry, short=short, crypto=crypto)
        checks = {"t5_return_pct": gross, "t5_net_return_pct": gross - cost, "cost_pct": cost}
        if row.get("benchmark_status") == "MATCHED_OPEN_TO_CLOSE":
            benchmark = row.get("benchmark_return_pct")
            if not row["at_open"] or not finite(benchmark):
                return False
            checks["t5_alpha_pct"] = gross - cost - (-benchmark if short else benchmark)
        elif (row.get("benchmark_status") != ("MISSING_MATCHED_BENCHMARK" if row["at_open"] else "INTRABAR_ENTRY")
              or row.get("benchmark_return_pct") is not None or row.get("t5_alpha_pct") is not None):
            return False
        return basis == row.get("cost_basis") and all(
            finite(row.get(k)) and abs(x - row[k]) <= .000002 for k, x in checks.items()
        )
    except (Unsettled, ArithmeticError):
        return False


def valid_crypto_result(row, as_of):
    """Only forecasts aligned to a complete 30-bar period can enter a current audit."""
    if not CRYPTO_CODE.fullmatch(symbol_token(row).removeprefix("CRYPTO:")) or not valid_measurement(row, crypto=True):
        return False
    if "settlement_version" not in row:
        # Older exports recorded a relative exit label instead of timestamps.
        # Keep them visible for historical review, never infer missing costs.
        return bool(re.fullmatch(r"4h\+[1-9][0-9]{1,5}", str(row.get("exit_date", "")))
                    and int(row["exit_date"][3:]) >= CRYPTO_HOLD
                    and iso_day(str(row.get("settled_at", ""))[:10])
                    and row["date"] <= row["settled_at"][:10] <= as_of.isoformat())
    try:
        first = _crypto_start(row)
        fill = datetime.fromisoformat(row["fill_at"])
        exit_at = datetime.fromisoformat(row["exit_at"])
        if not fill.tzinfo or not exit_at.tzinfo:
            return False
        lag = fill.astimezone(TAIPEI) - _taipei(first)
        return (0 <= lag.total_seconds() < CRYPTO_WINDOW * 4 * 3600 and lag.total_seconds() % (4 * 3600) == 0
                and row.get("entry_mode") in ("next_bar_open", "zone_touch")
                and (row["entry_mode"] == "zone_touch" or not lag)
                and exit_at - fill == timedelta(hours=4 * CRYPTO_HOLD)
                and row.get("bar_count") == CRYPTO_HOLD
                and fill.astimezone(TAIPEI).date() == iso_day(row.get("fill_date"))
                and exit_at.astimezone(TAIPEI).date() == iso_day(row.get("exit_date"))
                and exit_at.astimezone(TAIPEI).date() <= as_of
                and exit_at <= market_time.market_now().astimezone(TAIPEI))
    except (TypeError, KeyError, ValueError, OverflowError):
        return False


class ForecastReview:
    """One fixed cutoff and one cached series per instrument during a review."""

    def __init__(self, closed_session):
        self.now = market_time.market_now()
        if self.now.tzinfo is None:
            self.now = self.now.replace(tzinfo=TAIPEI)
        self.cutoff = closed_session
        self.candles = {}

    def _prices(self, symbol, start=None):
        key = symbol, start
        if key not in self.candles:
            try:
                history = _daily(symbol) if start is None else _crypto_4h(symbol, start)
            except Unsettled as exc:
                history = str(exc)
            except (OSError, RuntimeError, ValueError, TypeError, IndexError, KeyError, ArithmeticError):
                history = "PRICE_HISTORY_UNAVAILABLE"
            self.candles[key] = history
        result = self.candles[key]
        if isinstance(result, str):
            raise Unsettled(result)
        return result

    def _benchmark(self, start, fill, end, result, short):
        # Match actual instants. A close-to-close proxy would use a different entry time.
        result.update(benchmark_return_pct=None, t5_alpha_pct=None)
        if not result["at_open"]:
            result["benchmark_status"] = "INTRABAR_ENTRY"
            return
        try:
            prices = self._prices("^TWII" if start is None else "BTCUSDT", start)
            base = prices[fill].validate(index=start is None).open
            final = prices[end].validate(index=start is None).close
            change = 100 * (final / base - 1)
            if not finite(change):
                raise Unsettled("UNVERIFIED_BENCHMARK")
        except (Unsettled, KeyError, ArithmeticError):
            result["benchmark_status"] = "MISSING_MATCHED_BENCHMARK"
            return
        result.update(benchmark_return_pct=round(change, 6), benchmark_status="MATCHED_OPEN_TO_CLOSE",
                      t5_alpha_pct=round(result["t5_net_return_pct"] - (-change if short else change), 6))

    def settle(self, row):
        short, band = _plan(row)
        token = symbol_token(row)
        crypto = token.startswith("CRYPTO:") or token.endswith(("USDT", "USDC", "BUSD"))
        start = None
        if crypto:
            symbol = token.removeprefix("CRYPTO:")
            if not CRYPTO_CODE.fullmatch(symbol):
                raise Unsettled("UNKNOWN_CRYPTO_SYMBOL")
            start = _crypto_start(row)
            window, hold = CRYPTO_WINDOW, CRYPTO_HOLD - 1
            elapsed = (int(self.now.timestamp() * 1000) - start) // FOUR_HOURS
            keys = [start + i * FOUR_HOURS for i in range(min(elapsed, window + hold))]
        else:
            from core.trading_calendar import has_calendar_coverage

            signal = iso_day(row.get("date"))
            if not signal or not has_calendar_coverage(signal):
                raise Unsettled("UNVERIFIED_SESSION")
            sessions = prediction_sessions(signal)
            if not sessions or not recorded_before_open(row, signal, sessions[0]):
                raise Unsettled("INVALID_PREDICTION_TIME")
            window, hold = TW_WINDOW, TW_HOLD
            symbol = _tw_symbol(row)
            keys = [k for k in sessions if k <= self.cutoff and has_calendar_coverage(k)]
        if len(keys) < (window if band else hold + 1):
            raise Unsettled("NOT_MATURE")
        history = self._prices(symbol, start)

        def observed(key):
            if key not in history:
                raise Unsettled("MISSING_REQUIRED_BAR")
            return history[key].validate()

        if not crypto:
            close = observed(signal).close
            if not math.isclose(row["price"], close, abs_tol=.005001, rel_tol=1e-8):
                raise Unsettled("SIGNAL_CLOSE_MISMATCH")
        base = {
            "settlement_version": 2, "settled": True,
            "settled_at": self.now.astimezone(TAIPEI).isoformat(timespec="seconds"),
            "instrument": symbol,
        }
        for i in range(window if band else 1):
            entry = _touch(observed(keys[i]), band)
            if entry is not None:
                break
        else:
            end = _taipei(keys[window-1] + FOUR_HOURS).date() if crypto else keys[window-1]
            return {**base, "entry_mode": "zone_not_touched", "outcome": "ZONE_NOT_TOUCHED",
                    "exit_date": end.isoformat()}

        if i + hold >= len(keys):
            raise Unsettled("NOT_MATURE")
        fill, end = keys[i], keys[i + hold]
        bars = [observed(key) for key in keys[i:i + hold + 1]]
        result = {**base, **_metrics(row, symbol, entry, bars, short=short, crypto=crypto)}
        if crypto:
            opened, closed = _taipei(fill), _taipei(end + FOUR_HOURS)
            result.update(fill_date=opened.date().isoformat(), exit_date=closed.date().isoformat(),
                          fill_at=opened.isoformat(), exit_at=closed.isoformat())
        else:
            result.update(fill_date=fill.isoformat(), exit_date=end.isoformat())
        self._benchmark(start, fill, end, result, short)
        return result

    def evaluate(self, rows):
        counts = Counter(map(observation_key, rows))
        changes, pending = {}, Counter()
        for index, row in enumerate(rows):
            if row.get("settled") is True:
                continue
            if row.get("settled") is not False:
                pending["UNVERIFIED_STATUS"] += 1
            elif counts[observation_key(row)] != 1:
                pending["DUPLICATE_OBSERVATION"] += 1
            else:
                try:
                    changes[index] = self.settle(row)
                except Unsettled as exc:
                    pending[str(exc)] += 1
        return changes, dict(sorted(pending.items()))

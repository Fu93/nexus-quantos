"""Read TSM and USD/TWD independently of brokers.

Recent price pairs expire together. Daily data uses the provider's exchange
date, not a UTC calendar date. Never backfill a missing FX close with spot FX.
"""
from datetime import date, datetime
import json
import logging
import math
import threading
import time
import urllib.request
from zoneinfo import ZoneInfo

from core.atomic_storage import atomic_write
from core.data_router import _offline
from core.paths import DATA_DIR, FROZEN_DEMO

logger = logging.getLogger(__name__)
CACHE_FILE = DATA_DIR / "macro_live_cache.json"
CACHE_TTL_SECONDS = 300
SESSION_FILE = DATA_DIR / "macro_adr_sessions.json"
_SOURCE = {
    "TSM": ("EQUITY", "USD", "America/New_York"),
    "TWD=X": ("CURRENCY", "TWD", "Europe/London"),
}
_MARKETS = {
    **_SOURCE,
    "SOXX": ("ETF", "USD", "America/New_York"),
    "QQQ": ("ETF", "USD", "America/New_York"),
    "SPY": ("ETF", "USD", "America/New_York"),
    "^VIX": ("INDEX", "USD", "America/Chicago"),
    "^TNX": ("INDEX", "USD", "America/Chicago"),
    "DX-Y.NYB": ("INDEX", "USD", "America/New_York"),
}
_snapshot_lock = threading.Lock()
_history_lock = threading.Lock()


def _positive(number):
    return type(number) in (int, float) and 0 < number < 1e12 and math.isfinite(number)


def _valid_at(stamp, now, seconds):
    return _positive(stamp) and 0 <= now - stamp < seconds


def _read(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return payload
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        logger.warning("Cannot read macro observations %s (%s)", path.name, exc)
    return {}


def _publish(path, obj):
    try:
        atomic_write(path, json.dumps(obj, allow_nan=False).encode("utf-8"))
        return True
    except OSError as exc:
        logger.warning("Cannot save macro observations %s (%s)", path.name, exc)
        return False


def _meta(data, symbol):
    meta = data.get("meta") if isinstance(data, dict) else None
    if not isinstance(meta, dict) or meta.get("symbol") != symbol or symbol not in _MARKETS:
        return {}
    if tuple(meta.get(k) for k in ("instrumentType", "currency", "exchangeTimezoneName")) != _MARKETS[symbol]:
        return {}
    return meta


def _daily(data, symbol, now, *, close_hour=24):
    """Exclude unfinished market dates, missing closes and ambiguous series."""
    meta = _meta(data, symbol)
    if not meta:
        return {}
    try:
        zone = ZoneInfo(meta["exchangeTimezoneName"])
        local = datetime.fromtimestamp(now, zone)
        today = local.date()
        stamps = data["timestamp"]
        closes = data["indicators"]["quote"][0]["close"]
        if not isinstance(stamps, list) or not isinstance(closes, list) or len(stamps) != len(closes):
            return {}
        bars = {}
        previous = None
        for stamp, close in zip(stamps, closes, strict=True):
            if not _positive(stamp) or stamp > now:
                return {}
            day = datetime.fromtimestamp(stamp, zone).date()
            if previous is not None and day <= previous:
                return {}
            previous = day
            if close is None or (day == today and local.hour < close_hour) or day.weekday() >= 5:
                continue
            if not _positive(close):
                return {}
            rounded = round(close, 2 if _MARKETS[symbol][0] in ("EQUITY", "ETF") else 6)
            if rounded <= 0:
                return {}
            bars[day.isoformat()] = rounded
        return bars
    except (KeyError, TypeError, IndexError, ValueError, OSError, OverflowError):
        return {}


def _saved_days(payload, now):
    updated = payload.get("updated_at")
    if not _valid_at(updated, now, math.inf) or payload.get("symbols") != list(_SOURCE):
        return []
    try:
        cutoff = min(datetime.fromtimestamp(updated, ZoneInfo(v[2])).date() for v in _SOURCE.values())
        rows = payload["history"]
        previous = ""
        for row in rows:
            day = date.fromisoformat(row["date"])
            if (day.isoformat() != row["date"] or row["date"] <= previous
                    or day.weekday() >= 5 or day >= cutoff
                    or not _positive(row["adr_usd"]) or not _positive(row["usdtwd_rate"])):
                return []
            previous = row["date"]
        return rows if isinstance(rows, list) else []
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return []


def _recent_pair(values, now):
    if (not _valid_at(values.get("updated_at"), now, CACHE_TTL_SECONDS)
            or not all(_positive(values.get(k)) for k in ("tsm_adr_usd", "usdtwd_rate"))
            or not all(_valid_at(values.get(k), now, 24 * 3600) for k in ("adr_timestamp", "fx_timestamp"))
            or abs(values["adr_timestamp"] - values["fx_timestamp"]) > 6 * 3600):
        return {}
    return values


def same_adr_session(pair, tw_day):
    """The US observation must refer to the same calendar date as the Taiwan close."""
    try:
        stamp = datetime.fromtimestamp(pair["adr_timestamp"], ZoneInfo(_SOURCE["TSM"][2]))
        return stamp.date().isoformat() == tw_day
    except (KeyError, ValueError, OSError, TypeError, OverflowError):
        return False


class MacroDataFetcher:
    @classmethod
    def _fetch_yahoo_chart_data(cls, symbol: str, range_str: str = "1mo", interval: str = "1d", *, timeout=5):
        if _offline() or symbol not in _MARKETS:
            return None
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={range_str}&interval={interval}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 NexusQuantOS/2.2 public market research"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.load(response)
            result = data["chart"]["result"]
            if (isinstance(result, list) and len(result) == 1 and not data["chart"].get("error")
                    and _meta(result[0], symbol)):
                return result[0]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("No quote from Yahoo Finance for %s (%s)", symbol, exc)
        return None

    @classmethod
    def get_live_adr_and_fx(cls, force_refresh: bool = False) -> dict:
        """Only a complete pair may renew the cache. Never mix refresh attempts."""
        if _offline():
            return {}
        with _snapshot_lock:
            if not force_refresh:
                cached = _recent_pair(_read(CACHE_FILE), time.time())
                if cached:
                    return cached
            adr, fx = [_meta(cls._fetch_yahoo_chart_data(s, range_str="5d"), s) for s in _SOURCE]
            now = time.time()
            pair = _recent_pair({
                "tsm_adr_usd": adr.get("regularMarketPrice"), "adr_timestamp": adr.get("regularMarketTime"),
                "usdtwd_rate": fx.get("regularMarketPrice"), "fx_timestamp": fx.get("regularMarketTime"),
                "updated_at": now,
            }, now)
            if pair:
                _publish(CACHE_FILE, pair)
            return pair

    @classmethod
    def get_adr_history(cls, days: int = 60, *, force_refresh: bool = False) -> list[dict]:
        """Match final daily closes by exchange date. Missing dates stay missing."""
        if FROZEN_DEMO or type(days) is not int or not 1 <= days <= 500:
            return []
        with _history_lock:
            saved = _read(SESSION_FILE)
            now = time.time()
            previous = _saved_days(saved, now)
            if _offline():
                return [] if force_refresh else previous[-days:]
            if previous and not force_refresh and _valid_at(saved["updated_at"], now, 3600):
                return previous[-days:]
            raw = {s: cls._fetch_yahoo_chart_data(s, range_str="2y") for s in _SOURCE}
            now = time.time()
            adr, fx = [_daily(raw[s], s, now) for s in _SOURCE]
            history = [{"date": day, "adr_usd": value, "usdtwd_rate": fx[day]}
                       for day, value in adr.items() if day in fx and value > 0 and fx[day] > 0]
            if not history or (previous and history[-1]["date"] < previous[-1]["date"]):
                return [] if force_refresh else previous[-days:]
            saved = _publish(SESSION_FILE, {"symbols": list(_SOURCE), "updated_at": now, "history": history})
            if force_refresh and not saved:
                return []
            return history[-days:]

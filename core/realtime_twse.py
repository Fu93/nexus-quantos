import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests

from core.paths import FROZEN_DEMO
from core.data_router import _offline

_cache = {
    "timestamp": 0,
    "data": None
}

CACHE_TTL = 60  # seconds

_MARKET_OPEN_TIME = datetime.strptime("09:00:00", "%H:%M:%S").time()
_MARKET_CLOSE_TIME = datetime.strptime("13:30:00", "%H:%M:%S").time()


def _taipei_now() -> datetime:
    """台北牆鐘時間 (naive)。tzdata 不可用時回退固定 UTC+8（台灣無日光節約）。"""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Taipei")).replace(tzinfo=None)
    except Exception:
        try:
            return (datetime.now(timezone.utc) + timedelta(hours=8)).replace(tzinfo=None)
        except Exception:
            return datetime.now()


def _is_tw_session_open(now_tpe: Optional[datetime] = None) -> bool:
    """台股現貨是否正在交易時段（09:00–13:30，且當日為交易日）。

    2026-10-17 修復(獨立探針 probe_failclosed): 舊碼用 naive datetime.now()（機器本地時鐘）
    且只看 weekday() < 5 ——
      (1) 非台北時區機器上，台北 10:00 會被判成收盤（倫敦 03:00）、台北 20:00 判成開盤；
      (2) 國定休市日（如 config/trading_calendar.json 的 2026-10-09）若是平日，仍回報開盤。
    改為一律以台北時間 + core.trading_calendar 判定；日曆不可用時至少不得在週末宣稱開盤。
    """
    now_tpe = now_tpe or _taipei_now()
    try:
        from core.trading_calendar import is_trading_day
        if not is_trading_day(now_tpe.date()):
            return False
    except Exception:
        if now_tpe.weekday() >= 5:
            return False
    current_time = now_tpe.time()
    return _MARKET_OPEN_TIME <= current_time <= _MARKET_CLOSE_TIME


_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; NexusQuantOS/2.2)",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.7",
}
_quote_lock = threading.Lock()
_tpex_lock = threading.Lock()
_tpex_cache = {"timestamp": 0, "data": None}
logger = logging.getLogger(__name__)


def _positive(value: object) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def _index_quote(channel: str) -> Optional[dict[str, Any]]:
    """Keep the price, date and denominator from one exchange observation."""
    url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={channel}.tw"
    try:
        response = requests.get(url, headers=_HEADERS, timeout=5)
        response.raise_for_status()
        info = response.json()["msgArray"][0]
        if info.get("c") != channel.split("_")[1]:
            return None
        raw_day = str(info.get("d", ""))
        if len(raw_day) != 8:
            return None
        day = datetime.strptime(raw_day, "%Y%m%d").date()
        observed = datetime.combine(day, datetime.strptime(info.get("t", ""), "%H:%M:%S").time())
        current = _positive(info.get("z"))
        if current is None:
            return None
        previous = _positive(info.get("y"))
        change = (current - previous) / previous * 100 if previous else None
        return {
            "index": round(current, 2),
            "yesterday_close": previous,
            "change_pct": round(change, 2) if change is not None and math.isfinite(change) else None,
            "quote_date": day.isoformat(),
            "timestamp": observed.replace(tzinfo=timezone(timedelta(hours=8))).timestamp(),
            "received_at": time.time(),
        }
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        logger.warning("MIS quote unavailable for %s: %s", channel, type(exc).__name__)
        return None


def _mis_turnover(quote_date: str) -> Optional[float]:
    """MIS turnover in NT$100m. tlong is a timestamp and share counts are not TWD."""
    try:
        response = requests.get(
            "https://mis.twse.com.tw/stock/data/mis_ohlc_TSE.txt", headers=_HEADERS, timeout=3
        )
        response.raise_for_status()
        totals = response.json()["staticObj"]
        if totals.get("key") != "tse_" + quote_date.replace("-", ""):
            return None
        amount = _positive(totals.get("tz"))
        return round(amount / 100_000_000, 2) if amount is not None else None
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("MIS turnover unavailable: %s", type(exc).__name__)
        return None


def _cached_quote(cache: dict, channel: str) -> Optional[dict[str, Any]]:
    if cache["data"] is None or time.monotonic() - cache["timestamp"] >= CACHE_TTL:
        quote = _index_quote(channel)
        if quote is None:
            return None
        cache.update(timestamp=time.monotonic(), data=quote, turnover_checked=False)
    quote = cache["data"]
    now = _taipei_now()
    age = now.replace(tzinfo=timezone(timedelta(hours=8))).timestamp() - quote["timestamp"]
    from core.trading_calendar import current_session_day, previous_trading_day
    session = current_session_day(now)
    if session == now.date() and now.time() < _MARKET_OPEN_TIME:
        session = previous_trading_day(session)
    if quote["quote_date"] != session.isoformat() or age < -5 or (_is_tw_session_open(now) and age > 120):
        return None
    return quote


def get_realtime_index(include_ohlc: bool = True) -> Optional[dict[str, Any]]:
    """Read TAIEX, with at most one optional turnover lookup per 60-second quote.

    A quick price check can precede a detailed request. The latter still gets
    the dated MIS turnover, without changing an earlier caller's result.
    """
    if FROZEN_DEMO or _offline():
        return None
    with _quote_lock:
        quote = _cached_quote(_cache, "tse_t00")
        if quote is None:
            return None
        if include_ohlc and not _cache["turnover_checked"]:
            quote["volume_100m"] = _mis_turnover(quote["quote_date"])
            _cache["turnover_checked"] = True
        return {"volume_100m": None, **quote, "is_open": _is_tw_session_open()}


def get_realtime_tpex() -> Optional[dict[str, Any]]:
    """Return TPEx's observed level. Missing trades and prior closes stay unknown."""
    if FROZEN_DEMO or _offline():
        return None
    with _tpex_lock:
        quote = _cached_quote(_tpex_cache, "otc_o00")
        return dict(quote) if quote is not None else None

"""Reconcile actual TAIEX ranges against the exchange's market activity table."""
from __future__ import annotations

from datetime import date
import re
import json
import os
from pathlib import Path
import time

from core.exchange_quotes import _integer, _price, _valid_bar, quote_day
from core.trading_calendar import get_trading_days, previous_trading_day

PRICES = "https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST"
ACTIVITY = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
_FIELDS = ["日期", "開盤指數", "最高指數", "最低指數", "收盤指數"]
_MARKET = ["日期", "成交股數", "成交金額", "成交筆數", "發行量加權股價指數", "漲跌點數"]
_KEYS = ("o", "h", "l", "c", "v")


def _rows(doc, fields, until):
    if (not isinstance(doc, dict) or doc.get("stat") != "OK" or doc.get("fields") != fields
            or doc.get("date") != until.strftime("%Y%m01") or not isinstance(doc.get("data"), list)
            or doc.get("total", len(doc["data"])) != len(doc["data"])):
        raise ValueError("Invalid TAIEX monthly report")
    rows = {}
    for row in doc["data"]:
        if not isinstance(row, list) or len(row) != len(fields):
            raise ValueError("Incomplete TAIEX observation")
        raw = str(row[0])
        if not re.fullmatch(rf"{until.year - 1911}/{until.month:02}/[0-9]{{2}}", raw):
            raise ValueError("Wrong TAIEX period")
        day = until.replace(day=int(raw[-2:]))
        if day > until:
            continue
        if day in rows:
            raise ValueError("Duplicate TAIEX session")
        rows[day] = row
    return rows


def parse_month(prices, activity, until):
    """Use observed OHLC only. Volume refers to the entire TWSE market."""
    bars = _rows(prices, _FIELDS, until)
    volume = _rows(activity, _MARKET, until)
    expected = get_trading_days(until.replace(day=1).isoformat(), until.isoformat())
    if not expected or list(bars) != expected or list(volume) != expected:
        raise ValueError("TAIEX dates do not match the exchange calendar")
    result = {}
    for day in expected:
        o, h, low, c = (_price(v) for v in bars[day][1:])
        qty = _integer(volume[day][1])
        if (not _valid_bar((o, h, low, c, qty)) or h == low or c != _price(volume[day][4])
                or not 0 < _integer(volume[day][3]) <= qty):
            raise ValueError(f"TAIEX price or market volume mismatch for {day}")
        result[day.isoformat()] = (o, h, low, c, qty)
    return result


def _merge(original, incoming):
    """Preserve other verified dates. A historical repair never deletes newer observations."""
    data = dict(incoming)
    original = {} if original is None else original
    if not isinstance(original, dict) or original.get("sym", "^TWII") not in ("TWII", "^TWII"):
        raise ValueError("Not a TAIEX cache")
    if any(isinstance(value, list) and key not in (*_KEYS, "dates", "twse_sessions")
           for key, value in original.items()):
        raise ValueError("Unsupported series in TAIEX cache")
    dates = original.get("dates", [])
    if (not isinstance(dates, list) or not all(isinstance(day, str) for day in dates)
            or sorted(set(dates)) != dates):
        raise ValueError("Unordered TAIEX cache dates")
    if dates and not all(isinstance(original.get(k), list) and len(original[k]) == len(dates) for k in _KEYS):
        raise ValueError("Unaligned TAIEX cache")
    for i, day in enumerate(dates):
        if day in incoming:
            continue
        bar = tuple(original[k][i] for k in _KEYS)
        if date.fromisoformat(day).isoformat() != day or not _valid_bar(bar) or bar[1] == bar[2]:
            raise ValueError("Unverified TAIEX cache. Refresh the affected period first.")
        data[day] = bar
    days = sorted(data)
    payload = {"sym": "^TWII", "dates": days, "n": len(days)}
    for i, key in enumerate(_KEYS):
        payload[key] = [data[day][i] for day in days]
    # Do not relabel legacy observations as verified exchange activity.
    previous = original.get("twse_sessions", [])
    if not isinstance(previous, list) or not all(isinstance(x, str) for x in previous):
        raise ValueError("Invalid TAIEX provenance")
    payload["twse_sessions"] = sorted(set(incoming) | (set(previous) & set(dates)))
    payload["twse_volume_basis"] = "FMTQIK_MARKET_SHARES"
    return payload


def update(path, through, *, months=1, expected_close=None, progress=None):
    """Read two public reports per month, publishing only after all months reconcile."""
    from core.market_data_sync import _atomic_write_json, _http_json

    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        raise ValueError("TAIEX update disabled offline")
    if type(months) is not int or not 1 <= months <= 60:
        raise ValueError("Expected 1 to 60 calendar months")
    last = date.fromisoformat(quote_day(through))
    cursor = last
    incoming = {}
    for i in range(months):
        if i:
            time.sleep(2)
        if progress:
            progress(f"  [{i + 1}/{months}] 加權指數 {cursor:%Y-%m}")
        params = f"?date={cursor:%Y%m01}&response=json"
        quotes = _http_json(PRICES + params)
        if not quotes:
            raise ValueError(f"No TAIEX prices for {cursor:%Y-%m}")
        monthly = parse_month(quotes, _http_json(ACTIVITY + params), cursor)
        incoming.update(monthly)
        cursor = previous_trading_day(cursor.replace(day=1))
    if expected_close is not None and incoming[last.isoformat()][3] != expected_close:
        raise ValueError("The TAIEX close differs from MI_INDEX")
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Refusing a symbolic link for the index cache")
    original = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    payload = _merge(original, incoming)
    if not _atomic_write_json(str(path), payload, indent=None):
        raise OSError("TAIEX cache write failed")
    return {"sessions": len(incoming), "start": min(incoming), "end": max(incoming)}

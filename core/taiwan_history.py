"""Dated, unadjusted Taiwan observations. No padding of missing prices or ESB opens."""

from __future__ import annotations

import gzip
import json
import os
import re
import tempfile
import time
import zipfile
from collections import defaultdict
from datetime import date
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock, Thread

from core.exchange_quotes import _integer, _price
from core.taiwan_board import (
    BAD_REPORT,
    dates,
    download,
    frozen,
    offline,
    root,
    save,
    session,
)

DES010 = "https://www.tpex.org.tw/www/zh-tw/emerging/des010?response=json&date="
FIELDS = [
    "證券代號",
    "證券名稱",
    "最後最佳報買價",
    "最後最佳報賣價",
    "日均價",
    "前日均價",
    "漲跌",
    "漲跌幅",
    "最高",
    "最低",
    "最後",
    "成交量",
    "成交金額",
    "筆數",
]
COLUMNS = ["board", "open", "high", "low", "price", "volume", "amount", "average"]


def parse_daily(doc, day):
    dt = date.fromisoformat(day)
    (table,) = doc["tables"]
    rows = table["data"]
    if (
        doc["stat"] != "ok"
        or doc["date"] != dt.strftime("%Y%m%d")
        or table["date"] != f"{dt.year - 1911}/{dt:%m/%d}"
        or table["subtitle"] != "日行情表(電腦議價點選成交)"
        or table["fields"][:14] != FIELDS
        or not rows
        or table["totalCount"] != len(rows)
    ):
        raise ValueError("INVALID_ESB_DAY")
    totals = [0, 0, 0]
    records = {}
    for r in rows:
        code = r[0].strip()
        if not re.fullmatch("[0-9]{4}", code) or code in records or not r[1].strip():
            raise ValueError("INVALID_ESB_SECURITY")
        bar = {"code": code, "name": r[1].strip(), "board": "ESB", "price": None}
        records[code] = bar
        if all(r[i] == "-" for i in (4, 8, 9, 10, 11, 12, 13)):
            continue
        average, high, low, last = (_price(r[i]) for i in (4, 8, 9, 10))
        volume, amount, _trades = counts = [_integer(r[i]) for i in (11, 12, 13)]
        if not (0 < low <= last <= high and low <= average <= high and min(counts) > 0):
            raise ValueError("INVALID_ESB_PRICES")
        for i, n in enumerate(counts):
            totals[i] += n
        bar.update(
            price=last,
            high=high,
            low=low,
            average=average,
            volume=volume,
            amount=amount,
        )
    (summary,) = table["summary"]
    if summary[0] != "合計" or totals != list(map(_integer, summary[11:14])):
        raise ValueError("ESB_TOTAL_MISMATCH")
    return records


def esb_day(day, *, fetch=False):
    if frozen():
        raise ValueError("FROZEN")
    path = root() / (day + "-des010.json.gz")
    if path.is_file() and not path.is_symlink():
        try:
            with gzip.open(path, "rb") as stream:
                return parse_daily(json.load(stream), day)
        except BAD_REPORT:
            if not fetch:
                raise
    if not fetch or offline():
        raise ValueError("NO_ESB_REPORT")
    doc = download(DES010 + day.replace("-", "/"), timeout=55)
    records = parse_daily(doc, day)
    save(path, doc)
    return records


_index_lock = Lock()
_repair_lock = Lock()
_repairing = None
_retry_after = {}


def build_index(last):
    with _index_lock:
        return _build_index(last, root())


def _build_index(last, directory, *, preserve=False):
    """Atomic derived index. Rebuild from validated reports only, never by joining tickers across venues."""
    series = defaultdict(dict)
    evidence = defaultdict(dict)
    available = {"regular": [], "ESB": []}
    for day in dates(last, 250):
        if root() != directory or frozen():
            raise ValueError("WORKSPACE_CHANGED")
        for label, verified in available.items():
            try:
                rows = esb_day(day) if label == "ESB" else session(day)["items"]
            except BAD_REPORT:
                continue
            verified.append(day)
            for code, r in rows.items():
                evidence[code].setdefault(day, []).append([r["board"], r["name"]])
                if r["price"] is not None:
                    series[code][day] = [r.get(k) for k in COLUMNS]
    if not series:
        raise ValueError("NO_VERIFIED_BARS")
    if preserve:
        existing = directory / "history-v1.zip"
        if existing.is_file() and not existing.is_symlink():
            try:
                with zipfile.ZipFile(existing) as archive:
                    old = json.loads(archive.read("days"))
                window = set(dates(last, 250))
                if any((set(old[k]) & window) - set(days) for k, days in available.items()):
                    return None
            except BAD_REPORT + (zipfile.BadZipFile,):
                pass
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
        path = Path(tmp.name)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as out:
            out.writestr("days", json.dumps(available))
            for code, details in evidence.items():
                out.writestr("evidence/" + code, json.dumps(details, ensure_ascii=False, separators=(",", ":")))
            for code, entries in series.items():
                out.writestr(code, json.dumps(entries, allow_nan=False, separators=(",", ":")))
        if root() != directory or frozen():
            raise ValueError("WORKSPACE_CHANGED")
        os.replace(path, directory / "history-v1.zip")
    finally:
        path.unlink(missing_ok=True)
    return {label: len(days) for label, days in available.items()}


@lru_cache(maxsize=1)
def _archive(path, revision):
    # Pin one immutable generation, without holding the on-disk file open
    # during atomic publication. Avoid rescanning thousands of entries per ticker.
    if path.is_symlink() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("INVALID_INDEX")
    return zipfile.ZipFile(BytesIO(path.read_bytes()))


@lru_cache(maxsize=128)
def _series(path, revision, code, label):
    archive = _archive(path, revision)
    days = set(json.loads(archive.read("days"))[label])
    rows = json.loads(archive.read(code)) if code in archive.NameToInfo else {}
    result = {day: dict(zip(COLUMNS, values, strict=True)) for day, values in rows.items()}
    return days, result


def _short_name(name):
    # TWSE innovation-board markers are part of the displayed label.
    return re.sub(r"(?:-創|(?<=-KY)創)$", "", name)


def _same_issuer(code, venue, name, day, previous, old_name):
    if _short_name(name) == _short_name(old_name):
        return True
    # TWSE 1150004780, company ID 69651695. Listed as 世紀風電 on
    # 2026-03-26, renamed 世紀能源 (issuer announcement, 2026-08-26).
    return ((code, venue, name, previous, old_name) == ("2072", "TSE", "世紀能源", "ESB", "世紀風電")
            and day < "2026-03-26")


def _repair_index(path, last):
    """Share one local rebuild across all tabs after an interrupted download."""
    global _repairing
    directory = path.parent
    with _repair_lock:
        if _repairing is not None and _repairing.is_alive():
            return True
        if time.monotonic() < _retry_after.get(directory, 0):
            return False
        revision = path.stat().st_mtime_ns if path.is_file() else None

        def rebuild():
            try:
                with _index_lock:
                    if revision == (path.stat().st_mtime_ns if path.is_file() else None):
                        _build_index(last, directory, preserve=True)
            except BAD_REPORT:
                pass
            finally:
                # Avoid looping on a malformed report or a read-only workspace.
                with _repair_lock:
                    _retry_after[directory] = time.monotonic() + 300

        _repairing = Thread(target=rebuild, daemon=True)
        _repairing.start()
        return True


def history(code, venue, last, limit, *, name=None, background=False):
    if frozen() or not 1 <= limit <= 250:
        raise ValueError("UNAVAILABLE")
    path = root() / "history-v1.zip"
    esb = venue == "ESB"
    try:
        revision = path.stat().st_mtime_ns
        indexed, rows = _series(path, revision, code, "ESB" if esb else "regular")
        archive = _archive(path, revision)
        key = "evidence/" + code
        evidence = json.loads(archive.read(key)) if key in archive.NameToInfo else {}
    except BAD_REPORT + (zipfile.BadZipFile,):
        indexed, rows, evidence = set(), {}, {}
    days = list(dates(last, limit))
    waiting = set()
    rebuilding = False
    if background:
        suffix = "-des010.json.gz" if esb else ".json.gz"
        local = [day for day in days if day not in indexed and (path.parent / (day + suffix)).is_file()]
        # Never decode a year of unindexed reports on the web request thread.
        waiting = set(local[3:])
        if waiting:
            rebuilding = _repair_index(path, last)
    bars, previous = [], []
    verified = 0
    on_current_market = False
    for day in days:
        row = None
        gap = "NO_TRADE_RECORD"
        if day in indexed:
            verified += 1
            row = rows.get(day)
            matches = evidence.get(day, [])
            if evidence and not matches:
                gap = "NOT_IN_REPORT"
            if any(board == venue for board, _ in matches):
                on_current_market = True
            elif (on_current_market and venue in ("TSE", "OTC") and name and row
                  and row["board"] != venue and len(matches) == 1 and matches[0][0] == row["board"]
                  and _same_issuer(code, venue, name, day, row["board"], matches[0][1])):
                # Keep the earlier market separate, including its own price convention.
                previous.append({"date": day, "name": matches[0][1], **row})
            if row and row["board"] == venue:
                on_current_market = True
        elif day in waiting:
            gap = "INDEX_PENDING"
        else:
            try:
                row = (esb_day(day) if esb else session(day)["items"]).get(code)
                verified += 1
                if not row:
                    gap = "NOT_IN_REPORT"
                elif row["board"] == venue:
                    on_current_market = True
            except BAD_REPORT:
                gap = "MISSING_REPORT"
        if row and row["board"] == venue and row["price"] is not None:
            bars.append({"date": day, **row})
        else:
            bars.append({"date": day, "price": None, "gap": "OTHER_VENUE" if row and row["board"] != venue else gap})
    # Only earlier segments qualify. Never treat an intervening venue as a predecessor.
    current = [b["date"] for b in bars if b["price"] is not None]
    previous = [b for b in previous if current and b["date"] < current[-1]]
    return {
        "bars": bars[::-1],
        "previous": previous[::-1],
        "rebuilding": rebuilding,
        "verified": verified,
        "status": "CACHED" if verified == limit else "PARTIAL",
    }


def sync_days(days, *, progress=None):
    missing = []
    last_request = -100
    for day in days:
        for label, read in (("TWSE+TPEx", session), ("DES010", esb_day)):
            if progress:
                progress(day + " · " + label, len(missing))
            try:
                try:
                    read(day)
                except BAD_REPORT:
                    time.sleep(max(0, 5 - (time.monotonic() - last_request)))
                    last_request = time.monotonic()
                    read(day, fetch=True)
                print(day, label, "OK", flush=True)
            except BAD_REPORT as exc:
                missing.append((day, label))
                print(day, label, type(exc).__name__, flush=True)
    if progress:
        progress("INDEX", len(missing))
    print("Indexed", build_index(days[0]), flush=True)
    if missing:
        raise ValueError("INCOMPLETE_MARKET_HISTORY")


def indexed_kline(code):
    """Read one continuous tail from the market index for display and allocation only."""
    from core.data_provider import StockKlineData
    from core.exchange_quotes import _valid_bar, quote_day
    from core.securities_master import SecuritiesMaster
    from core.stock_history import supports_history

    path = root() / "history-v1.zip"
    if frozen() or not path.is_file() or path.is_symlink() or not re.fullmatch(r"[0-9]{4,6}[A-Z]?", code):
        return None
    sec = SecuritiesMaster.get().lookup(code)
    if not supports_history(sec) or sec.code != code:
        return None
    venue = "TSE" if sec.board == ".TW" else "OTC"
    try:
        target = quote_day()
        indexed, rows = _series(path, path.stat().st_mtime_ns, code, "regular")
        # Require the same last indexed session for every security. Stop on a
        # suspension, a missing report or a transfer rather than joining gaps.
        sessions = list(dates(target, 250))
        last = next((day for day in sessions if day in indexed), None)
        if not last:
            return None
        newest = session(last)["items"].get(code)
        if not newest or newest["board"] != venue or newest["price"] is None:
            return None
        bars = []
        keys = ("open", "high", "low", "price", "volume")
        for day in sessions[sessions.index(last):]:
            row = rows.get(day)
            if day not in indexed or not row or row["board"] != venue:
                break
            bar = tuple(row[k] for k in keys)
            if not _valid_bar(bar) or bar[-1] >= 2**53:
                return None
            bars.append((day, *bar))
        if not bars or bars[0][1:] != tuple(newest[k] for k in keys):
            return None
        times, opens, highs, lows, closes, volumes = map(list, zip(*reversed(bars), strict=True))
        return StockKlineData(
            code, sec.name, sec.board, times, opens, highs, lows, closes, volumes,
            closes.copy(), closes[-1], last, is_cached=True, is_stale=last != target, volume_basis="exchange",
        )
    except BAD_REPORT + (zipfile.BadZipFile,):
        return None


@lru_cache(maxsize=2)
def _classifications(path, revision, day):
    from core.taiwan_board import valuations

    with gzip.open(path, "rb") as source:
        return valuations(day, json.load(source))


def indexed_sector(prices):
    """Read classification for the same session and venue without starting feed workers."""
    day = prices.latest_date
    path = root() / (day + "-ratios.json.gz")
    if frozen() or path.is_symlink():
        return None
    try:
        record = _classifications(path, path.stat().st_mtime_ns, day).get(prices.code)
        if record and record["date"] == day and record["venue"] == ("TSE" if prices.board == ".TW" else "OTC"):
            return record.get("sector")
    except BAD_REPORT:
        pass
    return None


def trends(venues, last):
    """Twenty dated closes per row. Missing prices and previous venues are gaps."""
    if frozen():
        return {}
    path = root() / "history-v1.zip"
    output = {}
    try:
        revision = path.stat().st_mtime_ns
        days = list(dates(last, 20))[::-1]
        for code, venue in venues.items():
            indexed, rows = _series(path, revision, code, "ESB" if venue == "ESB" else "regular")
            values = []
            for day in days:
                row = rows.get(day)
                close = row["price"] if day in indexed and row and row["board"] == venue else None
                values.append(close if type(close) in (int, float) and 0 < close < 1e9 else None)
            if len(days) == 20 and any(values):
                output[code] = values
    except BAD_REPORT + (zipfile.BadZipFile,):
        return {}
    return output

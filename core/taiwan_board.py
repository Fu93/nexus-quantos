"""Read-only Taiwan market. Daily exchange pairs never update trading inputs."""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import re
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock, Thread

import requests

from core.exchange_quotes import _integer, _table, parse_tpex, parse_twse, quote_day
from core.market_time import market_now
from core.paths import FROZEN_DEMO
from core.trading_calendar import (
    has_calendar_coverage,
    is_trading_day,
    previous_trading_day,
)
from core.trading_constants import is_foreign_currency_etf

LOG = logging.getLogger(__name__)
TWSE = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALLBUT0999&date="
TPEX = "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?response=json&date="
ESB = "https://www.tpex.org.tw/openapi/v1/tpex_esb_latest_statistics"
CODE = re.compile(r"[0-9]{4,6}[A-Z]?|[0-9]{4}[A-Z][0-9]")
BAD_REPORT = (
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    AttributeError,
    OverflowError,
    OSError,
    EOFError,
    zlib.error,
)


def frozen():
    return FROZEN_DEMO or os.getenv("QUANTOS_FROZEN_DEMO") == "1"


def offline():
    return frozen() or os.getenv("QUANTOS_OFFLINE") == "1"


def download(url, *, key=None, timeout=12):
    if offline():
        raise ValueError("OFFLINE")
    # Never forward an opt-in data key via a redirect. No brokerage SDK or account.
    headers = {"X-API-KEY": key} if key else {}
    response = requests.get(url, headers=headers, timeout=(4, timeout), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("SOURCE_UNAVAILABLE")
    return json.loads(response.content)


def kind(code):
    if code.startswith("00"):
        return "ETF"
    if code.startswith("02"):
        return "ETN"
    if code.startswith("01"):
        return "REIT"
    if code.startswith("91"):
        return "TDR"
    if len(code) == 5 and code[-1].isalpha():
        return "PREFERRED"
    return "STOCK" if len(code) == 4 else "OTHER"


def change(row, listed):
    """Exchange reference delta only. Never infer a flat day from a missing sign."""
    if listed:
        sign = re.sub("<[^>]*>", "", str(row[9])).strip()
        raw = str(row[10]).strip().replace(",", "")
        if sign not in ("+", "-", "") or (not sign and raw not in ("0", "0.00", "0.0")):
            return None
        raw = sign + raw
    else:
        raw = str(row[3]).strip().replace(",", "")
    if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", raw) and abs(float(raw)) < 1e9:
        return float(raw)
    return None


def parse_pair(tw, otc, day):
    listed, index = parse_twse(tw, day)
    other = parse_tpex(otc, day)
    records = {}
    for board, doc, title, quotes in (("TSE", tw, "每日收盤行情", listed), ("OTC", otc, "上櫃股票行情", other)):
        for r in _table(doc, title)["data"]:
            c = r[0].strip()
            # The TPEx report includes thousands of warrant series.
            if board == "OTC" and len(c) > 5 and not c.startswith(("00", "02", "91")):
                continue
            if is_foreign_currency_etf(c):
                continue
            if not CODE.fullmatch(c) or c in records:
                raise ValueError("AMBIGUOUS_INSTRUMENT")
            b = quotes.get(c, {})
            delta = change(r, board == "TSE") if b else None
            records[c] = {
                "code": c,
                "name": r[1].strip(),
                "board": board,
                "kind": kind(c),
                "price": b.get("c"),
                "open": b.get("o"),
                "high": b.get("h"),
                "low": b.get("l"),
                "delta": delta,
                "volume": _integer(r[2 if board == "TSE" else 8]),
                "amount": _integer(r[4 if board == "TSE" else 9]),
            }
    return {"date": day, "taiex": index, "items": records}


def emerging(rows, now):
    """TPEx emerging board publishes latest trades vs previous weighted average."""
    result = {}
    stamps = set()
    for r in rows:
        c, name = r["SecuritiesCompanyCode"], r["CompanyName"]
        if not re.fullmatch("[0-9]{4}", c) or c in result or not isinstance(name, str) or not name.strip():
            raise ValueError("BAD_ESB_ID")
        dt = str(r["Date"])
        stamp = datetime.strptime(str(int(dt[:3]) + 1911) + dt[3:] + r["Time"], "%Y%m%d%H%M%S")
        if stamp > now.replace(tzinfo=None) or not is_trading_day(stamp.date()):
            raise ValueError("BAD_ESB_DATE")
        stamps.add(stamp)
        price, ref, high, low = [
            float(r[k]) for k in ("LatestPrice", "PreviousAveragePrice", "Highest", "Lowest")
        ]
        volume = _integer(r["TransactionVolume"])
        if (
            not all(math.isfinite(v) and 0 <= v < 1e9 for v in (price, ref, high, low))
            or bool(price) != bool(volume)
            or (price and not 0 < low <= price <= high)
        ):
            raise ValueError("BAD_ESB_TRADE")
        result[c] = {
            "code": c,
            "name": name,
            "board": "ESB",
            "kind": "STOCK",
            "price": price or None,
            "high": high or None,
            "low": low or None,
            "volume": volume,
            "delta": round(price - ref, 6) if price and ref else None,
        }
    if len(stamps) != 1:
        raise ValueError("MIXED_ESB_DATES")
    return {"asof": stamps.pop().isoformat(), "items": result}


def root():
    return Path(os.getenv("QUANTOS_MARKET_DIR") or Path.home() / ".quantos" / "market-v1")


def save(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = gzip.compress(json.dumps(data, ensure_ascii=False, allow_nan=False).encode(), compresslevel=2)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@lru_cache(maxsize=32)
def _read(path, revision):
    with gzip.open(path, "rb") as f:
        tw, otc = json.load(f)
    return parse_pair(tw, otc, path.name[:10])


def session(day, *, fetch=False):
    if frozen():
        raise ValueError("FROZEN")
    path = root() / (day + ".json.gz")
    if path.is_file() and not path.is_symlink():
        try:
            return _read(path, path.stat().st_mtime_ns)
        except BAD_REPORT:
            if not fetch:
                raise
    if not fetch or offline():
        raise ValueError("NO_PAIR")
    with ThreadPoolExecutor(2) as pool:
        tw = pool.submit(download, TWSE + day.replace("-", ""))
        otc = pool.submit(download, TPEX + day.replace("-", "/"), timeout=55)
        docs = tw.result(), otc.result()
    result = parse_pair(*docs, day)
    try:
        save(path, docs)
    except OSError:
        LOG.warning("Daily cache unavailable, using memory only")
    return result


def dates(last, count):
    dt = date.fromisoformat(last)
    for _ in range(count):
        if not has_calendar_coverage(dt):
            break
        yield dt.isoformat()
        dt = previous_trading_day(dt)


def backfill(count):
    if offline() or not 1 <= count <= 250:
        raise ValueError("Requires online mode and 1–250 sessions")
    days = list(dates(quote_day(), count))
    if len(days) != count:
        raise ValueError("CALENDAR_UNAVAILABLE")
    last = -100
    for day in days:
        if not (root() / (day + ".json.gz")).exists():
            time.sleep(max(0, 5 - (time.monotonic() - last)))
            last = time.monotonic()
        data = session(day, fetch=True)
        print(day, len(data["items"]), "TWSE + TPEx", flush=True)


class Board:
    """Read the last verified pair immediately, refresh each source independently."""

    def __init__(self):
        self.lock = Lock()
        self.context = None
        self.pair = self.esb = None
        self.pending = set()
        self.errors = set()
        self.retry = {}

    def _load(self, target, now):
        self.pair = self.esb = None
        self.pending.clear()
        self.errors.clear()
        self.retry.clear()
        for day in dates(target, 15):
            try:
                self.pair = session(day)
                break
            except BAD_REPORT:
                continue
        path = root() / "esb.json.gz"
        if path.is_file() and not path.is_symlink():
            try:
                with gzip.open(path, "rb") as f:
                    self.esb = emerging(json.load(f), now)
            except BAD_REPORT:
                self.errors.add("ESB_UNAVAILABLE")

    def _refresh(self, source, context):
        result = None
        try:
            if source == "CLOSE":
                result = session(context[1], fetch=True)
            else:
                rows = download(ESB)
                result = emerging(rows, market_now())
                save(context[0] / "esb.json.gz", rows)
        except BAD_REPORT as exc:
            LOG.warning("%s update unavailable (%s)", source, type(exc).__name__)
        finally:
            with self.lock:
                if context == self.context:
                    self.pending.discard(source)
                    self.retry[source] = time.monotonic() + 60
                    if result is None:
                        self.errors.add(source + "_UNAVAILABLE")
                    else:
                        self.errors.discard(source + "_UNAVAILABLE")
                        if source == "CLOSE":
                            self.pair = result
                        else:
                            self.esb = result

    def read(self):
        with self.lock:
            now = market_now()
            if frozen():
                return None, None, ["FROZEN"]
            if not has_calendar_coverage(now.date()):
                return None, None, ["CALENDAR_UNAVAILABLE"]
            target = quote_day()
            context = (root(), target, offline())
            if context != self.context:
                self.context = context
                self._load(target, now)
            stale = not self.pair or self.pair["date"] != target
            if not offline():
                for name in ["CLOSE", "ESB"] if stale else ["ESB"]:
                    if name not in self.pending and time.monotonic() >= self.retry.get(name, 0):
                        self.pending.add(name)
                        Thread(target=self._refresh, args=(name, context), daemon=True).start()
            errors = self.errors | {s + "_PENDING" for s in self.pending}
            if stale:
                errors.add("OLD_CLOSE" if self.pair else "NO_CLOSE")
            esb = self.esb
            if self.pair and esb and self.pair["items"].keys() & esb["items"].keys():
                # Securities can transfer boards. Never attach an old venue's price.
                errors.add("VENUE_CONFLICT")
                esb = None
            return self.pair, esb, sorted(errors)


board = Board()

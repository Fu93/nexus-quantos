"""Public time and sales for one instrument. Each response replaces the window.

The publisher provides no event IDs. Never join successive windows, deduplicate
equal rows or advance the exchange trade cursor from this source.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, time as clock
from html.parser import HTMLParser

import requests

from core.market_time import market_now
from core.quote_observations import market_open
from core.taiwan_board import BAD_REPORT, CODE, download, offline
from core.taiwan_tape import MIS, VENUES
from core.trading_calendar import has_calendar_coverage, is_trading_day, previous_trading_day

PAGE = "https://ww2.money-link.com.tw/TWStock/StockTick.aspx?SymId="
MAX_BYTES = 512_000


class _Window(HTMLParser):
    def __init__(self):
        super().__init__()
        self.symbols = []
        self.stamps = []
        self.rows = []
        self.windows = 0
        self.inside = self.cell = self.stamp = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "div" and a.get("id") == "SubMain":
            self.symbols.append(a.get("title", "").split()[0])
        if tag == "div" and a.get("id") == "TickHeight":
            self.windows += 1
            self.inside = True
        if tag == "td" and a.get("class") == "day L":
            self.stamp = True
        if self.inside:
            if tag == "tr":
                self.rows.append([])
            if tag == "td":
                self.rows[-1].append("")
                self.cell = True

    def handle_data(self, data):
        if self.stamp:
            self.stamps.append(data.strip())
        if self.cell:
            self.rows[-1][-1] += data

    def handle_endtag(self, tag):
        if tag == "td":
            self.cell = self.stamp = False
        if self.inside and tag == "div":
            self.inside = False


def _day(now):
    if not has_calendar_coverage(now.date()):
        raise ValueError("UNKNOWN_CALENDAR")
    if now.time() >= clock(9) and is_trading_day(now.date()):
        return now.date()
    return previous_trading_day(now.date())


def parse_window(raw, code, now):
    if len(raw) > MAX_BYTES:
        raise ValueError("OVERSIZE_SALES")
    # The header sits in the preceding table. Verify the column order before
    # interpreting the final column as lots.
    labels = re.findall(r"<td\b[^>]*>\s*([^<]*?)\s*</td>", raw.decode("utf-8").split('id="TickHeight"', 1)[0])
    if "時間|買進|賣出|成交價|漲跌|單量" not in "|".join(labels):
        raise ValueError("UNKNOWN_SALES_COLUMNS")
    parser = _Window()
    parser.feed(raw.decode("utf-8"))
    parser.close()
    if (parser.symbols != [code] or parser.windows != 1 or parser.inside
            or len(parser.stamps) != 1 or not 1 <= len(parser.rows) <= 300):
        raise ValueError("INVALID_SALES_WINDOW")
    stamp = datetime.strptime(parser.stamps[0], "%Y/%m/%d %H:%M:%S").replace(tzinfo=now.tzinfo)
    if stamp.date() != _day(now) or stamp > now or not clock(9) <= stamp.time() <= clock(14, 30):
        raise ValueError("WRONG_SALES_SESSION")
    rows = []
    previous = stamp.time()
    for fields in parser.rows:
        when, _, _, price, _, lots = (s.strip() for s in fields)
        t = datetime.strptime(when, "%H:%M:%S").time()
        if (t > previous or not (_regular(t) or t == clock(14, 30))
                or not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,4})?", price)
                or float(price) <= 0 or not re.fullmatch(r"[1-9][0-9]{0,8}", lots)):
            raise ValueError("INVALID_SALE")
        previous = t
        # The 14:30 fixed-price session is separate from the continuous market.
        if t != clock(14, 30):
            rows.append({"time": t.isoformat(), "price": float(price), "lots": int(lots)})
    if not rows:
        raise ValueError("NO_REGULAR_SALES")
    return {"symbol": code, "date": stamp.date().isoformat(), "asOf": stamp.isoformat(),
            "source": "MoneyLink", "url": PAGE + code, "rows": rows}


def _regular(t):
    # The exchange can defer the closing auction to 13:33.
    return clock(9) <= t <= clock(13, 30) or t == clock(13, 33)


def mis_match(doc, code, venue, now):
    """Confirm the published trade, including on a later book-only update."""
    if doc.get("rtcode") != "0000" or len(doc.get("msgArray", [])) != 1:
        return None
    row = doc["msgArray"][0]
    trade = row.get("trade")
    day = _day(now)
    if (not trade or row.get("ex") != VENUES[venue] or row.get("c") != code
            or row.get("ch") != code + ".tw" or row.get("d") != day.strftime("%Y%m%d")):
        return None
    try:
        stamp, match = (clock.fromisoformat(r["t"]) for r in (row, trade))
        price, size = trade["z"], trade["v"]
        if (not _regular(stamp) or not _regular(match) or match > stamp
                or datetime.combine(day, stamp, now.tzinfo) > now
                or not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,4})?", price)
                or not 0 < float(row["l"]) <= float(price) <= float(row["h"])
                or type(size) is not int or not 0 < size <= int(row["v"])
                or (row["z"] != "-" and
                    (match != stamp or float(row["z"]) != float(price) or int(row["tv"]) != size))):
            return None
        return {"time": match.isoformat(), "price": float(price), "lots": size}
    except BAD_REPORT:
        return None


def no_regular_match(doc, code, venue, day):
    if doc.get("rtcode") != "0000" or len(doc.get("msgArray", [])) != 1:
        return False
    row = doc["msgArray"][0]
    return (row.get("v") == "0" and row.get("trade") is None and row.get("z") == "-"
            and row.get("tv") == "-" and row.get("ch") == code + ".tw" and row.get("c") == code
            and row.get("ex") == VENUES[venue] and row.get("d") == day.strftime("%Y%m%d"))


def _fetch(code):
    with requests.get(PAGE + code, timeout=(3, 7), allow_redirects=False, stream=True) as res:
        if res.status_code != 200:
            raise ValueError("SALES_UNAVAILABLE")
        raw = bytearray()
        for chunk in res.iter_content(16384):
            raw.extend(chunk)
            if len(raw) > MAX_BYTES:
                raise ValueError("OVERSIZE_SALES")
    return raw


class Sales:
    """One local, on-demand reader shared by tabs. Do not poll on symbol rotation."""
    def __init__(self):
        self.lock = threading.Lock()
        self.next = 0.0
        self.cached = None

    def read(self, code, venue):
        if offline() or venue not in VENUES or not CODE.fullmatch(code):
            raise ValueError("SALES_UNAVAILABLE")
        with self.lock:
            now = market_now()
            key = (code, venue, _day(now))
            if self.cached and self.cached[0] == key and time.monotonic() < self.cached[1]:
                return self.cached[2]
            if time.monotonic() < self.next:
                raise ValueError("SALES_COOLDOWN")
            self.next = time.monotonic() + 5
            try:
                window = parse_window(_fetch(code), code, market_now())
            except BAD_REPORT:
                window = None
            empty = False
            try:
                doc = download(MIS + VENUES[venue] + "_" + code + ".tw&json=1&delay=0", timeout=4)
                match = mis_match(doc, code, venue, market_now())
                empty = no_regular_match(doc, code, venue, key[2])
            except BAD_REPORT:
                match = None
            now = market_now()
            if offline() or _day(now) != key[2]:
                raise ValueError("SALES_SESSION_CHANGED")
            if not window:
                if not match and not empty:
                    raise ValueError("SALES_UNAVAILABLE")
                window = dict(symbol=code, date=key[2].isoformat(), source="MIS", rows=[])
            first = window["rows"][0] if window["rows"] else None
            comparable = match and first and match["time"] == first["time"]
            result = dict(window, mis=match, noRegularMatch=empty, active=market_open(now),
                          comparison=("same" if match == first else "different") if comparable else "unmatched")
            self.cached = (key, time.monotonic() + (12 if result["active"] else 60), result)
            return result


sales = Sales()

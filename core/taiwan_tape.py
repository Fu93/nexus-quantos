"""Shared, demand-driven Taiwan quote polling. No account, order or trade actions."""

from __future__ import annotations

import logging
import math
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import time as clock
from threading import Lock

from core.market_time import market_now
from core.quote_observations import MAX_AGE_SEC, fresh, market_open
from core.realtime_orderbook_engine import RealtimeOrderBookEngine
from core.taiwan_board import BAD_REPORT, download, offline
from core.trading_calendar import has_calendar_coverage, is_trading_day

MIS = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch="
FUGLE = "https://api.fugle.tw/marketdata/v1.0/stock/snapshot/quotes/"
VENUES = {"TSE": "tse", "OTC": "otc"}
LOG = logging.getLogger(__name__)
BATCH = 120
PRIORITY = 20
RECENT_SEC = 300


def _recent_trade(snap, code, now):
    if not snap or not market_open(now) or snap.symbol != code or snap.data_date != now.date().isoformat():
        return False
    match = datetime.combine(now.date(), clock.fromisoformat(snap.match_time), tzinfo=now.tzinfo)
    return (
        0 <= now.timestamp() - snap.timestamp <= RECENT_SEC
        and (snap.update_ms is None or snap.update_ms <= now.timestamp() * 1000)
        and MAX_AGE_SEC < (now - match).total_seconds() <= RECENT_SEC
    )


def parse_mis(doc, requested, now, *, include_recent=False):
    if doc["rtcode"] != "0000" or not isinstance(doc["msgArray"], list) or not doc["msgArray"]:
        raise ValueError("MIS_UNAVAILABLE")
    rows = [x for x in doc["msgArray"] if isinstance(x, dict) and x.get("c") in requested]
    counts = Counter(x["c"] for x in rows)
    parser = RealtimeOrderBookEngine()
    quotes = {}
    for r in rows:
        c = r["c"]
        if counts[c] != 1 or r.get("ex") != VENUES[requested[c]["board"]]:
            continue
        snap = parser.parse_mis_data(r)
        if not fresh(snap, c, now) and not (include_recent and _recent_trade(snap, c, now)):
            continue
        quotes[c] = {
            "price": snap.match_price,
            "delta": round(snap.match_price - snap.prev_close, 6),
            "open": snap.open_price,
            "high": snap.high_price,
            "low": snap.low_price,
            "volume": snap.cum_volume,
            "time": snap.match_time,
            "unit": "lots",
            "bid": snap.bids[:5],
            "ask": snap.asks[:5],
            "source": "MIS",
        }
    return quotes


def _numeric(n):
    return type(n) in (float, int) and math.isfinite(n) and abs(n) < 1e15


def parse_snapshot(doc, venue, universe, now):
    """Fugle closePrice excludes indicative lastPrice. lastUpdated is Unix microseconds."""
    if (
        doc["date"] != now.date().isoformat()
        or doc["market"] != venue
        or not isinstance(doc["data"], list)
        or not doc["data"]
    ):
        raise ValueError("INVALID_SNAPSHOT")
    header = datetime.strptime(doc["time"], "%H%M%S").time()
    age = (now - datetime.combine(now.date(), header, tzinfo=now.tzinfo)).total_seconds()
    if not 0 <= age <= MAX_AGE_SEC:
        raise ValueError("STALE_SNAPSHOT")
    quotes = {}
    seen = set()
    for row in doc["data"]:
        c = row.get("symbol")
        if c not in universe or universe[c]["board"] != ("TSE" if venue == "TIB" else venue):
            continue
        if c in seen:
            raise ValueError("DUPLICATE_SNAPSHOT")
        seen.add(c)
        stamp = row.get("lastUpdated")
        if type(stamp) is not int or not 0 <= now.timestamp() - stamp / 1e6 <= MAX_AGE_SEC:
            continue
        at = datetime.fromtimestamp(stamp / 1e6, now.tzinfo)
        if not clock(9) <= at.time() <= (clock(15) if venue == "ESB" else clock(13, 30)):
            continue
        price, hi, lo, op, vol, delta = [
            row.get(k) for k in ("closePrice", "highPrice", "lowPrice", "openPrice", "tradeVolume", "change")
        ]
        if (
            not all(_numeric(n) for n in (price, hi, lo, op, vol, delta))
            or not 0 < lo <= min(op, price) <= max(op, price) <= hi < 1e9
            or price <= delta
            or vol <= 0
            or not float(vol).is_integer()
        ):
            continue
        quotes[c] = {
            "price": price,
            "delta": delta,
            "open": op,
            "high": hi,
            "low": lo,
            "volume": vol,
            "time": at.strftime("%H:%M:%S"),
            "unit": "lots",
            "source": "Fugle",
        }
    return quotes


class Tape:
    """At most one shared refresh per five seconds, including concurrent tabs."""

    def __init__(self):
        self.lock = Lock()
        self.context = None
        self.pending = []
        self.next = 0
        self.quotes = {}
        self.errors = []
        self.checked = set()
        self.batch_size = BATCH

    def _mis(self, items, selected):
        regular = {c: row for c, row in items.items() if row["board"] in VENUES}
        if not regular:
            return {}
        batch = {c: regular[c] for c in selected[:PRIORITY] if c in regular}
        if not self.pending:
            self.pending = list(reversed(regular))
            self.checked.clear()
        popped = []
        while self.pending and len(batch) < self.batch_size:
            c = self.pending.pop()
            popped.append(c)
            batch[c] = regular[c]
        channels = "%7C".join(f"{VENUES[r['board']]}_{c}.tw" for c, r in batch.items())
        try:
            data = download(MIS + channels, timeout=12)
            updates = parse_mis(data, batch, market_now(), include_recent=True)
        except BAD_REPORT:
            # A slow or refused batch must not silently skip the unobserved symbols.
            self.pending.extend(reversed(popped))
            self.batch_size = max(32, self.batch_size // 2)
            raise
        self.batch_size = min(BATCH, self.batch_size + 16)
        self.checked.update(batch)
        return updates

    def _bulk(self, key, items, venues):
        updates = {}
        self.checked.clear()
        with ThreadPoolExecutor(4) as pool:
            jobs = {
                v: pool.submit(download, FUGLE + v + "?type=ALLBUT0999", key=key, timeout=4) for v in venues
            }
            for v, job in jobs.items():
                try:
                    doc = job.result()
                    part = parse_snapshot(doc, v, items, market_now())
                    self.checked.update(
                        r["symbol"]
                        for r in doc["data"]
                        if r.get("symbol") in items
                        and items[r["symbol"]]["board"] == ("TSE" if v == "TIB" else v)
                    )
                    updates.update(part)
                except BAD_REPORT:
                    self.errors.append("FUGLE_" + v)
        return updates

    def read(self, items, selected, revision):
        with self.lock:
            now = market_now()
            key = os.getenv("QUANTOS_FUGLE_API_KEY", "").strip()
            regular = market_open(now)
            esb = (
                not offline()
                and has_calendar_coverage(now.date())
                and is_trading_day(now.date())
                and clock(9) <= now.time() < clock(15)
            )
            mode = "OFFLINE" if offline() else "Fugle" if key else "MIS"
            context = (now.date(), revision, mode, regular, esb)
            if self.context != context:
                self.context = context
                self.next = 0
                self.batch_size = BATCH
                self.pending.clear()
                self.checked.clear()
                self.quotes.clear()
                self.errors = []
            active = regular or (esb and bool(key))
            if active and items and time.monotonic() >= self.next:
                self.next = time.monotonic() + 5
                self.errors = []
                if key:
                    venues = (["TSE", "OTC", "TIB"] if regular else []) + (["ESB"] if esb else [])
                    updates = self._bulk(key, items, venues)
                else:
                    try:
                        updates = self._mis(items, selected)
                    except BAD_REPORT as exc:
                        LOG.warning("MIS unavailable (%s)", type(exc).__name__)
                        updates = {}
                        self.errors.append("MIS_UNAVAILABLE")
                if self.errors and not updates:
                    self.next = time.monotonic() + 30
                for c, q in updates.items():
                    prev = self.quotes.get(c)
                    if not prev or (q["time"] >= prev["time"] and q["volume"] >= prev["volume"]):
                        self.quotes[c] = q
            now = market_now()
            seconds = now.hour * 3600 + now.minute * 60 + now.second

            def current(c, q, limit):
                h, m, s = map(int, q["time"].split(":"))
                end = 15 * 3600 if items[c]["board"] == "ESB" else 13 * 3600 + 1800
                return (
                    now.date() == context[0]
                    and seconds <= end
                    and active
                    and 0 <= seconds - h * 3600 - m * 60 - s + now.microsecond / 1e6 <= limit
                )

            self.quotes = {c: q for c, q in self.quotes.items() if c in items and current(c, q, RECENT_SEC)}
            live = {c: q for c, q in self.quotes.items() if current(c, q, MAX_AGE_SEC)}
            # A recent match is useful context, but cannot supply a current book or enter live rankings.
            earlier = {
                c: {k: v for k, v in q.items() if k not in ("bid", "ask")}
                for c, q in self.quotes.items()
                if c not in live
            }
            return {
                "at": now.isoformat(timespec="seconds"),
                "source": mode,
                "active": active,
                "regular": regular,
                "maxAge": MAX_AGE_SEC,
                "checked": len(self.checked),
                "errors": list(self.errors),
                "quotes": live,
                "earlier": earlier,
                "recentAge": RECENT_SEC,
            }


tape = Tape()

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
from threading import RLock, Thread

from requests.exceptions import ProxyError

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
            row.get(k)
            for k in (
                "closePrice",
                "highPrice",
                "lowPrice",
                "openPrice",
                "tradeVolume",
                "change",
            )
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
        self.lock = RLock()
        self.context = None
        self.worker = self.fast = None
        self.timeout = 12
        self.priority_turn = self.broad_retry = self.fast_retry = self.fast_failures = 0
        self.priority_latency = None
        self.nonce = ""
        self.priority = {}
        self.failures = 0
        self.fallback = False
        self.last_success = None
        self.latency = None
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
        # Keep room for the rotation even after repeated timeouts shrink a batch.
        slots = min(PRIORITY, max(1, self.batch_size // 2)) if self.nonce else PRIORITY
        batch = {c: regular[c] for c in selected[: min(slots, self.batch_size)] if c in regular}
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
            data = download(MIS + channels + self.nonce, timeout=self.timeout)
            updates = parse_mis(data, batch, market_now(), include_recent=True)
            # A successful HTTP response can belong to another session or channel.
            # A quiet symbol with today's date is valid even without a recent trade.
            today = market_now().strftime("%Y%m%d")
            if not any(
                isinstance(row, dict)
                and row.get("c") in batch
                and row.get("ex") == VENUES[batch[row["c"]]["board"]]
                and row.get("d") == today
                for row in data["msgArray"]
            ):
                raise ValueError("MIS_UNMATCHED_BATCH")
        except BAD_REPORT:
            # A slow or refused batch must not silently skip the unobserved symbols.
            self.pending.extend(reversed(popped))
            self.batch_size = max(8, self.batch_size // 2)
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

    def _sample(self, job, items, selected, key, venues, started):
        # Only the main worker can advance the cursor. Never hold the web reader lock over I/O.
        updates = {}
        try:
            if key:
                updates = job._bulk(key, items, venues)
                # On venue failure, cover affected regular symbols via the public feed only.
                # The vendor key must never be sent to MIS.
                unavailable = {
                    "TSE" if v == "TIB" else v
                    for v in venues
                    if v in ("TSE", "OTC", "TIB") and "FUGLE_" + v in job.errors
                }
                subset = {
                    c: r for c, r in items.items() if r["board"] in unavailable and c not in job.checked
                }
                if subset:
                    job.fallback = True
                    job.pending = [c for c in job.pending if c in subset]
                    checked = job.checked.copy()
                    updates.update(job._mis(subset, selected))
                    job.checked.update(checked)
            else:
                updates = job._mis(items, selected)
        except BAD_REPORT as exc:
            LOG.warning("Quote sampling unavailable (%s)", type(exc).__name__)
            if isinstance(exc, ProxyError) and not key:
                job.errors.append("MIS_PROXY_ERROR")
            else:
                job.errors.append("FUGLE_UNAVAILABLE" if key and not job.fallback else "MIS_UNAVAILABLE")
        finally:
            with self.lock:
                if self.worker is job:
                    self.worker = None
                    self.pending, self.checked = job.pending, job.checked
                    self.fallback = job.fallback
                    self.batch_size, self.errors = job.batch_size, job.errors
                    ended = time.monotonic()
                    self.latency = round((ended - started) * 1000)
                    if self.errors and not updates:
                        self.failures += 1
                        delay = min(30, 5 * 2 ** min(3, self.failures - 1))
                        self.broad_retry = ended + delay if job.nonce else 0
                        if not job.nonce:
                            self.next = ended + delay
                    else:
                        self.failures = 0
                        self.last_success = market_now().isoformat(timespec="seconds")
                    self._merge(updates)
                elif self.fast is job:
                    self.fast = None
                    ended = time.monotonic()
                    self.priority_latency = round((ended - started) * 1000)
                    if job.errors:
                        self.fast_failures += 1
                        self.fast_retry = ended + min(30, 5 * 2 ** min(3, self.fast_failures - 1))
                    else:
                        self.fast_failures = self.fast_retry = 0
                        self.last_success = market_now().isoformat(timespec="seconds")
                        self._merge(updates)

    def _merge(self, updates):
        for c, q in updates.items():
            prev = self.quotes.get(c)
            if not prev or (q["time"] >= prev["time"] and q["volume"] >= prev["volume"]):
                self.quotes[c] = q

    def read(self, items, selected, revision, *, background=False):
        with self.lock:
            now = market_now()
            key = os.getenv("QUANTOS_FUGLE_API_KEY", "").strip()
            regular = not offline() and market_open(now)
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
                self.worker = self.fast = None
                self.priority.clear()
                self.fallback = False
                self.next = self.failures = 0
                self.priority_turn = self.broad_retry = self.fast_retry = self.fast_failures = 0
                self.priority_latency = None
                self.latency = self.last_success = None
                self.batch_size = BATCH
                self.pending.clear()
                self.checked.clear()
                self.quotes.clear()
                self.errors = []
            active = regular or (esb and bool(key))
            started = time.monotonic()
            if active and items:
                self.priority = {c: t for c, t in self.priority.items() if started - t < 20}
                self.priority.update(dict.fromkeys(selected, started))
            if active and items and started >= self.next:
                # Independent cooldowns, one shared start budget. A blocked sweep
                # cannot starve a selected quote or advance its own cursor.
                public = background and not key
                sweep_ready = self.worker is None and started >= self.broad_retry
                picks = list(self.priority)[:PRIORITY]
                top = {
                    c: items[c] for c in dict.fromkeys([*selected, *picks])
                    if c in items and items[c]["board"] in VENUES
                }
                # Reduce priority payload on failures before backing off to one selected symbol.
                size = max(1, 8 >> min(3, self.fast_failures))
                top = dict(list(top.items())[:size])
                nonce = f"&json=1&delay=0&_={int(time.time()*1000)}" if public else ""
                if (public and top and self.fast is None and started >= self.fast_retry
                        and (not sweep_ready or self.priority_turn)):
                    self.priority_turn = False
                    self.next = started + 5
                    self.fast = Tape()
                    self.fast.nonce = nonce
                    args = (self.fast, top, list(top), "", [], started)
                    Thread(target=self._sample, args=args, daemon=True).start()
                elif sweep_ready:
                    self.next = started + 5
                    job = self.worker = Tape()
                    job.batch_size = min(48, self.batch_size) if public else self.batch_size
                    if public:
                        self.priority_turn = True
                        job.nonce = nonce
                        job.timeout = 20
                    job.started = started
                    job.pending, job.checked = self.pending.copy(), self.checked.copy()
                    for code in picks:
                        del self.priority[code]
                    venues = (["TSE", "OTC", "TIB"] if regular else []) + (["ESB"] if esb else [])
                    args = (job, items, picks, key, venues, started)
                    if background:
                        Thread(target=self._sample, args=args, daemon=True).start()
                    else:
                        self._sample(*args)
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
                "sampling": self.worker is not None or self.fast is not None,
                "priorityPending": self.fast is not None,
                "priorityLatencyMs": self.priority_latency,
                "priorityFailures": self.fast_failures,
                "sweepRetryIn": max(0, math.ceil(self.broad_retry - time.monotonic())),
                "fallback": self.fallback,
                "retryIn": max(0, math.ceil(self.next - time.monotonic())),
                "failures": self.failures,
                "lastSuccess": self.last_success,
                "latencyMs": self.latency,
                "fraction": now.microsecond / 1e6,
                "checked": len(self.checked),
                "errors": list(self.errors),
                "quotes": live,
                "earlier": earlier,
                "recentAge": RECENT_SEC,
            }


tape = Tape()

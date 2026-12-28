"""Shared Taiwan market fan-out. Quote snapshots and exchange prints have separate channels."""

from __future__ import annotations

import asyncio
import json
import math
import os
import threading
import time
from datetime import datetime
from datetime import time as clock

from core.market_time import market_now
from core.taiwan_board import frozen, offline
from core.trading_calendar import has_calendar_coverage, is_trading_day

URL = "wss://api.fugle.tw/marketdata/v1.0/stock/streaming"
VENUES = {"TSE": {"TSE", "TIB"}, "OTC": {"OTC"}, "ESB": {"ESB"}}


def _open(now, venue):
    end = clock(15) if venue == "ESB" else clock(13, 30)
    return clock(9) <= now.time() <= end


def session_active(now):
    return (
        not offline()
        and not frozen()
        and now.tzinfo is not None
        and clock(9) <= now.time() <= clock(15, 0, 30)
        and has_calendar_coverage(now.date())
        and is_trading_day(now.date())
    )


def _settings():
    # No trade subscriptions without explicit, per-connection entitlement limits.
    try:
        size = int(os.getenv("QUANTOS_FUGLE_TRADES_PER_CONNECTION", "0"))
        count = int(os.getenv("QUANTOS_FUGLE_TRADE_CONNECTIONS", "1"))
    except ValueError:
        return 0, 0
    if (
        not 1 <= size <= 2000
        or not 1 <= count <= 3
        or not os.getenv("QUANTOS_FUGLE_API_KEY", "").strip()
    ):
        return 0, 0
    return size, count


def parse_trade(row, venues, now):
    """Fugle trades channel, regular session only. Retain the provider's raw volume unit."""
    if not isinstance(row, dict):
        return None
    code = row.get("symbol")
    venue = venues.get(code) if isinstance(code, str) else None
    if (
        not venue
        or row.get("type") != "EQUITY"
        or row.get("market") not in VENUES[venue]
        or row.get("isTrial", False) is not False
        or row.get("isDelayedOpen")
        or row.get("isDelayedClose")
        or row.get("isOddLot")
        or row.get("isAfterHours")
    ):
        return None
    stamp, serial, size, volume = (
        row.get(k) for k in ("time", "serial", "size", "volume")
    )
    price = row.get("price")
    if (
        not all(
            type(v) is int and 0 < v <= 2**53 - 1 for v in (stamp, serial, size, volume)
        )
        or volume < size
        or type(price) not in (int, float)
        or not 0 < price < 1e9
        or not math.isfinite(price)
        or not 0 <= int(now.timestamp() * 1_000_000) - stamp <= 30_000_000
    ):
        return None
    when = datetime.fromtimestamp(stamp // 1_000_000, now.tzinfo).replace(
        microsecond=stamp % 1_000_000
    )
    # A print stamped at the auction can arrive after the bell. The 30 s
    # transport check above applies, but only the exchange stamp sets eligibility.
    # A deferred closing auction publishes a final isClose print at 13:33.
    # An isDelayedClose notification alone is not a trade.
    deferred = (venue in ("TSE", "OTC") and when.time() == clock(13, 33)
                and row.get("isClose") is True)
    if when.date() != now.date() or not (_open(when, venue) or deferred):
        return None
    return {
        "symbol": code,
        "market": venue,
        "time": stamp,
        "serial": serial,
        "price": price,
        "size": size,
        "volume": volume,
    }


class TradeJournal:
    """A bounded local cursor. Provider serials need not be consecutive per instrument."""

    def __init__(self, venues, capacity=65536):
        self.venues = venues
        self.capacity = capacity
        self.lock = threading.Lock()
        self.events = {}
        self.cursor = 0
        self.last = {}
        self.first_unobserved = {}
        self.gap_volume = {}
        self.received_volume = {}
        self.gaps = 0
        self.rejected = 0
        self.reconnects = 0
        self.ack = {}
        self.errors = {}

    def append(self, row, now):
        trade = parse_trade(row, self.venues, now)
        with self.lock:
            if not trade:
                self.rejected += 1
                return
            code = trade["symbol"]
            prev = self.last.get(code)
            if not prev:
                # The first cumulative counter can include trades before subscription.
                self.first_unobserved[code] = trade["volume"] - trade["size"]
            else:
                if (
                    trade["serial"] <= prev["serial"]
                    or trade["time"] < prev["time"]
                    or trade["volume"] < prev["volume"] + trade["size"]
                ):
                    self.rejected += 1
                    return
                missed = trade["volume"] - prev["volume"] - trade["size"]
                if missed:
                    self.gaps += 1
                    self.gap_volume[code] = self.gap_volume.get(code, 0) + missed
                    trade["missingVolume"] = missed
            self.received_volume[code] = self.received_volume.get(code, 0) + trade["size"]
            self.cursor += 1
            trade["cursor"] = self.cursor
            self.events[self.cursor] = self.last[code] = trade
            self.events.pop(self.cursor - self.capacity, None)

    def read(self, after, selected=None, limit=2048):
        with self.lock:
            floor = max(0, self.cursor - self.capacity)
            start = max(floor, after)
            end = min(start + limit, self.cursor)
            items = [self.events[i] for i in range(start + 1, end + 1)]
        if selected is not None:
            items = [x for x in items if x["symbol"] == selected]
        return {"cursor": end, "lost": max(0, floor - after), "trades": items}

    def status(self, focus=None):
        """Report accepted trades, separately from connections and quote observations."""
        with self.lock:
            audit = None
            if focus in self.last:
                audit = {
                    "symbol": focus,
                    "preceding": self.first_unobserved[focus],
                    "received": self.received_volume[focus],
                    "missing": self.gap_volume.get(focus, 0),
                    "cumulative": self.last[focus]["volume"],
                    "asOf": self.last[focus]["time"],
                }
            return {
                "subscribed": sum(self.ack.values()),
                "symbolsWithTrades": len(self.last),
                "symbolsWithoutTrades": len(self.venues) - len(self.last),
                "symbolsWithPriorVolume": sum(v > 0 for v in self.first_unobserved.values()),
                "symbolsWithGaps": len(self.gap_volume),
                "volumeAudit": audit,
                "events": self.cursor,
                "gaps": self.gaps,
                "rejected": self.rejected,
                "reconnects": self.reconnects,
                "errors": sorted(set(self.errors.values())),
            }


class FeedError(Exception):
    pass


def _listen(ws, key, symbols, journal, index, active):
    """Subscribe once, bind every data frame to its acknowledged channel, ignore snapshots."""

    def send(event, **data):
        ws.send(json.dumps({"event": event, "data": data}))

    send("auth", apikey=key)
    welcome = json.loads(ws.recv(timeout=8))
    if welcome.get("event") != "authenticated":
        raise FeedError("AUTH")
    channels = {}
    confirmed = set()
    expected = set(symbols)
    started = last = time.monotonic()
    for i in range(0, len(symbols), 100):
        send("subscribe", channel="trades", symbols=symbols[i : i + 100])
    while active():
        now = time.monotonic()
        if now - last > 65 or (len(confirmed) < len(expected) and now - started > 30):
            raise FeedError(
                "INCOMPLETE" if len(confirmed) < len(expected) else "TIMEOUT"
            )
        try:
            doc = json.loads(ws.recv(timeout=1))
        except TimeoutError:
            continue
        last = time.monotonic()
        event = doc.get("event")
        row = doc.get("data")
        if event == "error":
            raise FeedError("SUBSCRIPTION")
        if event == "subscribed":
            for item in row if isinstance(row, list) else [row]:
                code, ident = item.get("symbol"), item.get("id")
                if (
                    item.get("channel") != "trades"
                    or code not in expected
                    or not isinstance(ident, str)
                    or not ident
                    or (ident in channels and channels[ident] != code)
                ):
                    raise FeedError("CHANNEL")
                channels[ident] = code
                confirmed.add(code)
            with journal.lock:
                journal.ack[index] = len(confirmed)
                if confirmed == expected:
                    journal.errors.pop(index, None)
        elif event == "unsubscribed":
            raise FeedError("UNSUBSCRIBED")
        elif event == "data" and doc.get("channel") == "trades":
            if (
                not isinstance(row, dict)
                or doc.get("id") not in channels
                or channels[doc["id"]] != row.get("symbol")
            ):
                raise FeedError("CHANNEL")
            journal.append(row, market_now())


class TradeFeed:
    def __init__(self, venues, priority, now, settings):
        self.day = now.date()
        self.closed = threading.Event()
        self.journal = TradeJournal(venues)
        size, count = settings
        self.settings = settings
        symbols = list(dict.fromkeys([*priority, *venues]))
        self.groups = (
            [
                symbols[i : i + size]
                for i in range(0, min(len(symbols), size * count), size)
            ]
            if size
            else []
        )
        self.clients = 0

    def active(self):
        now = market_now()
        return (
            not self.closed.is_set() and self.day == now.date() and session_active(now)
        )

    def start(self):
        for index, symbols in enumerate(self.groups):
            threading.Thread(
                target=self._worker, args=(index, symbols), daemon=True
            ).start()

    def _worker(self, index, symbols):
        attempts = 0
        while self.active():
            key = os.getenv("QUANTOS_FUGLE_API_KEY", "").strip()
            if not key:
                return
            started = time.monotonic()
            reason = "DISCONNECTED"
            try:
                from websockets.exceptions import WebSocketException
                from websockets.sync.client import connect

                with connect(
                    URL, open_timeout=8, close_timeout=2, max_size=2**20
                ) as ws:
                    if not self.active():
                        return
                    _listen(ws, key, symbols, self.journal, index, self.active)
            except ImportError:
                reason = "WEBSOCKETS_MISSING"
            except FeedError as exc:
                reason = str(exc)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                RuntimeError,
            ):
                pass
            except WebSocketException:
                # The transport's close reason may contain private server text.
                reason = "TRANSPORT"
            finally:
                with self.journal.lock:
                    self.journal.ack.pop(index, None)
                    self.journal.errors[index] = reason
            if reason in ("AUTH", "SUBSCRIPTION", "WEBSOCKETS_MISSING"):
                return
            attempts = 1 if time.monotonic() - started > 60 else min(attempts + 1, 6)
            if self.closed.wait(min(60, 2**attempts)):
                return
            with self.journal.lock:
                self.journal.reconnects += 1

    def status(self, focus=None):
        return {
            "requested": sum(map(len, self.groups)),
            "universe": len(self.journal.venues),
            "connections": len(self.groups),
            **self.journal.status(focus),
        }


class SharedFeed:
    def __init__(self):
        self.feed = None
        self.lock = threading.Lock()

    def acquire(self, items, priority, now):
        settings = _settings()
        venues = {c: r["board"] for c, r in items.items() if r["board"] in VENUES}
        with self.lock:
            if (
                not self.feed
                or self.feed.day != now.date()
                or self.feed.settings != settings
                or self.feed.journal.venues != venues
            ):
                if self.feed:
                    self.feed.closed.set()
                self.feed = TradeFeed(
                    venues, [c for c in priority if c in venues], now, settings
                )
                cursor = 0
                self.feed.start()
            else:
                cursor = self.feed.journal.status()["events"]
            self.feed.clients += 1
            return self.feed, cursor

    def release(self, feed):
        with self.lock:
            feed.clients -= 1
            if not feed.clients:
                feed.closed.set()
                if feed is self.feed:
                    self.feed = None


shared = SharedFeed()


def packet(name, data):
    return (
        "event: "
        + name
        + "\ndata: "
        + json.dumps(data, separators=(",", ":"), allow_nan=False)
        + "\n\n"
    )


async def events(request, items, priority, revision, tape, focus=None):
    """A snapshot establishes the baseline. Each patch carries changed quotes and expiries."""
    now = market_now()
    if not session_active(now):
        yield packet("closed", {"reason": "INACTIVE"})
        return
    feed, cursor = shared.acquire(items, priority, now)
    try:
        previous = {}
        fresh_seen = set()
        next_board = next_status = 0
        first = True
        while feed.active() and not await request.is_disconnected():
            if time.monotonic() >= next_board:
                data = await asyncio.to_thread(
                    tape.read, items, priority, revision, background=True
                )
                if not feed.active():
                    break
                fresh = data.pop("quotes")
                fresh_seen.update(fresh)
                now_by_symbol = {**data.pop("earlier"), **fresh}
                changes = {
                    c: q for c, q in now_by_symbol.items() if previous.get(c) != q
                }
                expired = sorted(previous.keys() - now_by_symbol.keys())
                if first or changes or expired or time.monotonic() >= next_status:
                    status = feed.status(focus)
                    status.update(freshNow=len(fresh), freshSinceConnect=len(fresh_seen))
                    data.update(changes=changes, expired=expired, stream=status)
                    yield packet("baseline" if first else "quotes", data)
                    first = False
                    next_status = time.monotonic() + 5
                previous = now_by_symbol
                next_board = time.monotonic() + 1
            if feed.groups:
                batch = feed.journal.read(cursor, focus)
                if batch["lost"] or batch["trades"]:
                    yield packet("trades", batch)
                cursor = batch["cursor"]
            await asyncio.sleep(0.1 if feed.groups else 0.5)
        if not await request.is_disconnected():
            yield packet("closed", {"reason": "END"})
    finally:
        shared.release(feed)

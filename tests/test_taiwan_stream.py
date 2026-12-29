"""Message integrity, local permissions, lifecycle and cursor loss."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api.routers import market
from core import taiwan_board
from core import taiwan_stream as stream

NOW = datetime(2026, 12, 24, 11, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
VENUES = {"2330": "TSE", "6488": "OTC", "1260": "ESB"}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for flag in (
        "QUANTOS_FUGLE_API_KEY",
        "QUANTOS_FUGLE_TRADES_PER_CONNECTION",
        "QUANTOS_FUGLE_TRADE_CONNECTIONS",
        "QUANTOS_OFFLINE",
        "QUANTOS_FROZEN_DEMO",
    ):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setattr(taiwan_board, "FROZEN_DEMO", False)
    monkeypatch.setattr(stream, "market_now", lambda: NOW)
    monkeypatch.setattr(stream, "shared", stream.SharedFeed())


def tick(**extra):
    return {
        "symbol": "2330",
        "market": "TSE",
        "type": "EQUITY",
        "price": 900.5,
        "size": 2,
        "volume": 100,
        "time": int(NOW.timestamp() * 1_000_000),
        "serial": 100,
        **extra,
    }


def test_strict_trade_identity_and_time():
    for data in (
        tick(price=True),
        tick(size=2.0),
        tick(price=float("nan")),
        tick(symbol="1234"),
        tick(volume=1),
        tick(time=tick()["time"] + 1),
        tick(time=tick()["time"] - 30000001),
        tick(isTrial=True),
        tick(isOddLot=True),
        tick(isAfterHours=True),
        tick(market="ESB"),
        tick(type="WARRANT"),
        tick(serial=0),
        tick(symbol=[]),
        tick(isDelayedClose=True),
    ):
        assert stream.parse_trade(data, VENUES, NOW) is None
    assert stream.parse_trade(tick(market="TIB"), VENUES, NOW)["price"] == 900.5
    close = NOW.replace(hour=13, minute=30)
    auction = tick(time=int(close.timestamp() * 1e6), isClose=True)
    assert stream.parse_trade(auction, VENUES, close.replace(second=3))
    assert not stream.parse_trade(
        {**auction, "time": auction["time"] + 1}, VENUES, close.replace(second=3)
    )
    assert not stream.parse_trade(auction, VENUES, close.replace(second=31))
    deferred = close.replace(minute=33)
    final = tick(time=int(deferred.timestamp() * 1e6), isClose=True)
    assert stream.parse_trade(final, VENUES, deferred)
    for patch in (dict(isClose=False), dict(isTrial=True), dict(isDelayedClose=True),
                  dict(time=final["time"] - 1)):
        assert not stream.parse_trade({**final, **patch}, VENUES, deferred)
    late = NOW.replace(hour=14)
    assert (
        stream.parse_trade(tick(time=int(late.timestamp() * 1e6)), VENUES, late) is None
    )
    assert stream.parse_trade(
        tick(symbol="1260", market="ESB", time=int(late.timestamp() * 1e6)),
        VENUES,
        late,
    )


def test_market_cursor_preserves_distinct_same_time_trades_and_signals_gaps():
    book = stream.TradeJournal(VENUES, capacity=3)
    for row in (
        tick(),
        tick(),
        tick(serial=340, volume=102),
        tick(serial=339, volume=104),
        tick(serial=344, volume=101),
        tick(serial=345, volume=110),
        tick(serial=346, volume=112),
    ):
        book.append(row, NOW)
    data = book.read(0)
    assert data["lost"] == 1 and [e["serial"] for e in data["trades"]] == [
        340,
        345,
        346,
    ]
    assert data["trades"][1]["missingVolume"] == 6 and book.status()["gaps"] == 1
    assert book.status()["rejected"] == 3
    assert book.read(1, "6488") == {"cursor": 4, "lost": 0, "trades": []}


class Socket:
    def __init__(self, frames):
        self.out = []
        self.frames = frames

    def send(self, data):
        self.out.append(json.loads(data))

    def recv(self, timeout):
        return json.dumps(self.frames.pop(0))


def test_all_market_frames_require_acknowledgement_per_symbol():
    codes = [str(i) for i in range(1000, 3800)]
    venues = {s: ("TSE", "OTC", "ESB")[i % 3] for i, s in enumerate(codes)}
    book = stream.TradeJournal(venues)
    for i, group in enumerate([codes[:2000], codes[2000:]]):
        frames = [
            {"event": "authenticated"},
            {
                "event": "subscribed",
                "data": [
                    {"channel": "trades", "symbol": s, "id": "id" + s} for s in group
                ],
            },
        ]
        for s in group:
            payload = {
                "id": "id" + s,
                "channel": "trades",
                "data": tick(symbol=s, market=venues[s]),
            }
            frames.extend(
                [{"event": "snapshot", **payload}, {"event": "data", **payload}]
            )
        ws = Socket(frames)
        stream._listen(ws, "key", group, book, i, lambda ws=ws: bool(ws.frames))
        assert ws.out[0] == {"event": "auth", "data": {"apikey": "key"}}
        assert [
            s for command in ws.out[1:] for s in command["data"]["symbols"]
        ] == group
        assert all(len(command["data"]["symbols"]) <= 100 for command in ws.out[1:])
    status = book.status()
    assert (
        status["events"] == status["symbolsWithTrades"] == status["subscribed"] == 2800
    )
    assert status["gaps"] == status["rejected"] == 0
    assert len(book.read(0)["trades"]) == 2048
    assert len(book.read(2048)["trades"]) == 752


def test_mismatched_channels_never_enter_trade_tape():
    for payload in [
        [{"event": "error", "data": {"message": "secret"}}],
        [
            {"event": "authenticated"},
            {
                "event": "subscribed",
                "data": {"channel": "trades", "symbol": "6488", "id": "x"},
            },
        ],
        [
            {"event": "authenticated"},
            {"event": "data", "channel": "trades", "id": "orphan", "data": tick()},
        ],
    ]:
        book = stream.TradeJournal(VENUES)
        with pytest.raises(stream.FeedError) as err:
            stream._listen(Socket(payload), "secret", ["2330"], book, 0, lambda: True)
        assert "secret" not in str(err.value) and book.cursor == 0


def test_entitlements_and_shared_lifetime(monkeypatch):
    items = {c: {"board": v} for c, v in VENUES.items()}
    monkeypatch.setattr(stream.TradeFeed, "start", lambda _: None)
    monkeypatch.setenv("QUANTOS_FUGLE_API_KEY", "test")
    assert stream._settings() == (0, 0)
    monkeypatch.setenv("QUANTOS_FUGLE_TRADES_PER_CONNECTION", "1")
    monkeypatch.setenv("QUANTOS_FUGLE_TRADE_CONNECTIONS", "2")
    a, seq = stream.shared.acquire(items, ["6488"], NOW)
    assert seq == 0 and a.groups == [["6488"], ["2330"]]
    a.journal.append(tick(), NOW)
    b, seq = stream.shared.acquire(items, [], NOW)
    assert a is b and seq == 1
    stream.shared.release(a)
    assert b.active()
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    assert not b.active()
    stream.shared.release(b)
    assert b.closed.is_set() and stream.shared.feed is None
    monkeypatch.setenv("QUANTOS_FUGLE_TRADES_PER_CONNECTION", "2001")
    assert stream._settings() == (0, 0)


def request(host="127.0.0.1", client="127.0.0.1", origin="http://127.0.0.1"):
    return Request(
        {
            "type": "http",
            "scheme": "http",
            "path": "/api/market/taiwan/stream",
            "server": (host, 80),
            "client": (client, 9000),
            "headers": [(b"host", host.encode()), (b"origin", origin.encode())],
        }
    )


def test_route_rejects_remote_cross_origin_duplicates_and_offline(monkeypatch):
    items = {c: {"board": v} for c, v in VENUES.items()}
    monkeypatch.setattr(
        market, "_taiwan_universe", lambda: ({"date": "2026-12-24"}, None, [], items)
    )
    for req in (
        request(host="other.example"),
        request(client="192.0.2.4"),
        request(origin="https://other.example"),
    ):
        with pytest.raises(HTTPException) as err:
            market.taiwan_stream(req)
        assert err.value.status_code == 403
    for symbols in ("2330,2330", "0000", "../../"):
        with pytest.raises(HTTPException) as err:
            market.taiwan_stream(request(), symbols)
        assert err.value.status_code == 422
    assert market.taiwan_stream(request(), "2330").media_type == "text/event-stream"
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    with pytest.raises(HTTPException):
        market.taiwan_stream(request())


def test_quote_delta_and_expiry_do_not_create_trade_events(monkeypatch):
    async def disconnected():
        return False

    async def run():
        states = [{"2330": {"price": 100}}, {"2330": {"price": 101}}, {}]

        def read(*args, **kwargs):
            return {"quotes": states.pop(0), "earlier": {}, "active": True}

        simulated = [10]

        async def advance(delay):
            simulated[0] += 2

        monkeypatch.setattr(
            stream, "time", SimpleNamespace(monotonic=lambda: simulated[0])
        )
        monkeypatch.setattr(
            stream,
            "asyncio",
            SimpleNamespace(sleep=advance, to_thread=asyncio.to_thread),
        )
        gen = stream.events(
            SimpleNamespace(is_disconnected=disconnected),
            {"2330": {"board": "TSE"}},
            [],
            None,
            SimpleNamespace(read=read),
        )
        packets = [await anext(gen) for _ in range(3)]
        assert packets[0].startswith("event: baseline") and packets[1].startswith(
            "event: quotes"
        )
        assert '"expired":["2330"]' in packets[2] and all(
            '"events":0' in frame for frame in packets
        )
        assert '"freshNow":1' in packets[0] and '"freshNow":0' in packets[2]
        assert all('"freshSinceConnect":1' in frame for frame in packets)
        assert not any("event: trades" in frame for frame in packets)
        monkeypatch.setenv("QUANTOS_OFFLINE", "1")
        assert (await anext(gen)).startswith("event: closed")
        await gen.aclose()
        assert stream.shared.feed is None

    asyncio.run(run())


def test_real_loopback_websocket_auth_to_cursor(monkeypatch):
    import threading

    from websockets.sync.server import serve

    completed = threading.Event()
    release = threading.Event()
    messages = []

    def provider(ws):
        messages.append(json.loads(ws.recv(timeout=3)))
        ws.send(json.dumps({"event": "authenticated"}))
        messages.append(json.loads(ws.recv(timeout=3)))
        channel = {"channel": "trades", "symbol": "2330", "id": "channel"}
        ws.send(json.dumps({"event": "subscribed", "data": [channel]}))
        for kind in ["snapshot", "data", "data"]:
            ws.send(json.dumps({"event": kind, **channel, "data": tick()}))
        completed.set()
        release.wait(5)

    monkeypatch.setenv("QUANTOS_FUGLE_API_KEY", "loopback-test")
    monkeypatch.setenv("QUANTOS_FUGLE_TRADES_PER_CONNECTION", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with serve(provider, "127.0.0.1", 0) as server:
        monkeypatch.setattr(
            stream, "URL", f"ws://127.0.0.1:{server.socket.getsockname()[1]}"
        )
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        feed, cursor = stream.shared.acquire({"2330": {"board": "TSE"}}, [], NOW)
        try:
            assert completed.wait(4)
            for _ in range(150):
                if feed.status()["rejected"]:
                    break
                release.wait(0.01)
            assert messages == [
                {"event": "auth", "data": {"apikey": "loopback-test"}},
                {
                    "event": "subscribe",
                    "data": {"channel": "trades", "symbols": ["2330"]},
                },
            ]
            assert feed.status()["subscribed"] == feed.status()["rejected"] == 1
            entries = feed.journal.read(cursor)["trades"]
            assert len(entries) == 1 and entries[0]["serial"] == 100
        finally:
            stream.shared.release(feed)
            release.set()
            server.shutdown()
            runner.join(3)


def test_subscription_and_receipt_are_distinct_and_volume_survives_eviction():
    journal = stream.TradeJournal({"2330": "TSE", "6488": "OTC"}, capacity=1)
    journal.ack[0] = 2
    empty = journal.status("2330")
    assert empty["subscribed"] == 2 and empty["symbolsWithTrades"] == 0
    assert empty["volumeAudit"] is None and empty["symbolsWithoutTrades"] == 2
    journal.append(tick(), NOW)
    journal.append(tick(serial=101, volume=109, size=3), NOW)
    journal.append(tick(serial=101, volume=109, size=3), NOW)
    journal.append(tick(serial=102, volume=111), NOW)
    status = journal.status("2330")
    assert status["symbolsWithPriorVolume"] == status["symbolsWithGaps"] == 1
    assert status["symbolsWithTrades"] == status["symbolsWithoutTrades"] == 1
    assert status["rejected"] == 1
    assert status["volumeAudit"] == {
        "symbol": "2330", "preceding": 98, "received": 7,
        "missing": 6, "cumulative": 111, "asOf": tick()["time"],
    }
    assert journal.status("6488")["volumeAudit"] is None

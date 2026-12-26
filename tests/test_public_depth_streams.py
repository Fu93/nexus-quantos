"""WebSocket and SSE isolate user replay and out-of-order subscriptions."""
import asyncio
import json
import threading
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from api.routers import streams
from core import market_streamer, paths


WS = "/ws/terminal/stream/mbo/"


def quote(code):
    return {
        "code": code, "status": "success", "is_live": True, "is_simulated": False,
        "source": "TWSE_MIS_LIVE", "data_quality": "LIVE",
        "current_price": 2120 if code == "2330" else 256,
        "bids": [{"level": 1, "price": 2115 if code == "2330" else 255.5, "lots": 95}],
        "asks": [{"level": 1, "price": 2120 if code == "2330" else 256, "lots": 306}],
        "ofi": None, "cumulative_cvd_lots": None, "last_tick": None,
    }


@pytest.fixture
def session(monkeypatch):
    from app import app

    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(market_streamer, "get_order_book",
                        lambda code: SimpleNamespace(next_tick=lambda: quote(code)))
    return TestClient(app)


def receive(ws, predicate):
    for _ in range(8):
        data = ws.receive_json()
        if predicate(data):
            return data
    pytest.fail("Missing expected stream event")


def test_public_levels_and_time_sales_cannot_be_overwritten_by_a_replay(session):
    event = {"action": "order_event", "action_type": 1, "order_id": 91001,
             "price": 2000.0, "side": 1, "volume": 9999}
    with session.websocket_connect(WS + "2330") as first, session.websocket_connect(WS + "2330") as other:
        for ws in (first, other):
            assert ws.receive_json()["data"]["status"] == "PENDING"
        for ws, size in [(first, 9999), (other, 3)]:
            ws.send_json({**event, "volume": size})
            replay = receive(ws, lambda m: m.get("trigger") == "order_event")["data"]
            assert replay["source"] == "CLIENT_REPLAY" and replay["is_simulated"] and not replay["is_live"]
            assert replay["orders_in_book"] == 1 and replay["bids"][0]["volume"] == size
        for ws in (first, other):
            public = receive(ws, lambda m: m["type"] == "l2_update" and not m.get("trigger"))["data"]
            assert public == {**quote("2330"), "mbo_available": False}
            assert public["ofi"] is public["cumulative_cvd_lots"] is None


def test_resubscribing_while_a_quote_is_in_flight_drops_the_old_update(session, monkeypatch):
    started, release, done = threading.Event(), threading.Event(), threading.Event()

    def delayed(symbol):
        if symbol == "2330":
            started.set()
            assert release.wait(10)
            done.set()
        return quote(symbol)

    monkeypatch.setattr(streams, "_market_snapshot", delayed)
    with session.websocket_connect(WS + "2330") as ws:
        assert ws.receive_json()["symbol"] == "2330"
        try:
            assert started.wait(10)
            ws.send_json({"action": "subscribe", "symbol": "2603.TW"})
            ack = ws.receive_json()
            assert ack["type"] == "snapshot" and ack["symbol"] == "2603"
        finally:
            release.set()
        assert done.wait(10)
        response = ws.receive_json()
        assert response["symbol"] == response["data"]["code"] == "2603"
        assert response["data"]["current_price"] == 256


def test_rejected_messages_do_not_kill_subscription_or_seed_order_state(session):
    event = {"action": "order_event", "action_type": 1, "order_id": 91,
             "price": 2100, "side": 1, "volume": 10}
    with session.websocket_connect("/ws/terminal/stream/ticks/2330") as ws:
        assert ws.receive_json()["type"] == "snapshot"
        for raw, reason in [
            ("invalid", "INVALID_MESSAGE"), ("[1]", "INVALID_MESSAGE"),
            (" " * 8193, "PAYLOAD_TOO_LARGE"), ('{"action":"abc"}', "UNKNOWN_ACTION"),
            ('{"action":"subscribe","symbol":"9999"}', "SYMBOL_NOT_IDENTIFIED"),
        ]:
            ws.send_text(raw)
            assert receive(ws, lambda msg: msg["type"] == "error")["code"] == reason
        for change in ({"volume": 1.3}, {"volume": True}, {"volume": -1}, {"order_id": 0},
                       {"symbol": "2603"}, {"side": 0}, {"action_type": 99}):
            ws.send_json({**event, **change})
            assert receive(ws, lambda msg: msg["type"] == "error")["code"] == "INVALID_OR_CAPPED_ORDER_EVENT"
        ws.send_json({"action": "ping", "time": 25})
        assert receive(ws, lambda msg: msg["type"] == "pong")["client_time"] == 25
        ws.send_json(event)
        message = receive(ws, lambda msg: msg.get("trigger") == "order_event")
        assert message["symbol"] == "2330" and message["data"]["orders_in_book"] == 1
        assert message["data"]["bids"][0]["volume"] == 10


def test_frozen_stream_has_no_side_effects_and_sse_matches_public_websocket(session, monkeypatch):
    async def events():
        async def connected():
            return False
        response = await streams.stream_terminal_l2_route("2330", SimpleNamespace(is_disconnected=connected))
        source = response.body_iterator
        try:
            assert (await anext(source)).startswith("event: connected")
            raw = await anext(source)
            assert raw.startswith("event: l2_update")
            return json.loads(raw.split("data: ", 1)[1])
        finally:
            await source.aclose()

    assert asyncio.run(events()) == {**quote("2330"), "mbo_available": False}
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(market_streamer, "get_order_book", lambda code: pytest.fail("No feed in demo"))
    result = asyncio.run(events())
    assert result["reason"] == "NO_SNAPSHOT_DEPTH" and result["frozen"]
    assert result["bids"] == result["asks"] == []


@pytest.mark.parametrize("change", [{"is_simulated": True}, {"code": "2603"}])
def test_wrong_symbol_and_simulated_quotes_cannot_reach_live_channel(session, monkeypatch, change):
    monkeypatch.setattr(market_streamer, "get_order_book",
                        lambda code: SimpleNamespace(next_tick=lambda: {**quote(code), **change}))
    snap = streams._market_snapshot("2330")
    assert snap["reason"] == "INVALID_PUBLIC_QUOTE" and not snap["bids"] and not snap["is_live"]

# -*- coding: utf-8 -*-
"""
api/routers/streams.py
Server-Sent Events (SSE) streaming endpoints: events, live logs, and L2 DOM ticks.
Zero-emoji compliant.
"""
import json
import time
import asyncio
import logging
from datetime import datetime
from urllib.parse import urlparse
import anyio
from fastapi import APIRouter, Request, Depends, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from api.middleware.security import parse_cors_origins

from api.dependencies import (
    EventBroadcaster,
    get_event_bus,
    ProcessTaskManager,
    get_task_manager,
)
from api.services.terminal_symbol_guard import require_terminal_symbol_from_path

logger = logging.getLogger("twquant.api")

# 2026-10-20 (fail-closed class): L2 串流路由的 {code} 也先過身分閘門。
router = APIRouter(tags=["streams"], dependencies=[Depends(require_terminal_symbol_from_path)])


@router.get("/api/stream/events")
async def stream_events(request: Request, bus: EventBroadcaster = Depends(get_event_bus)):
    """即時事件串流 (SSE)，推送選股更新、任務狀態與心跳。"""
    q = bus.subscribe()

    async def event_generator():
        try:
            yield f"event: connected\ndata: {json.dumps({'status': 'connected', 'time': datetime.now().isoformat()})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield f"event: heartbeat\ndata: {json.dumps({'time': datetime.now().isoformat()})}\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


@router.get("/api/stream/logs")
async def stream_logs(request: Request, tm: ProcessTaskManager = Depends(get_task_manager)):
    """即時任務日誌串流 (SSE)，採非阻塞 async generator 避免耗盡 AnyIO 執行緒池。"""
    async def log_generator():
        with tm._lock:
            log_file = tm._current_log_file
            proc = tm._active_process
        if not log_file or not log_file.exists():
            yield "data: --- No active task logs ---\n\n"
            return
        try:
            with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                while True:
                    if await request.is_disconnected():
                        break
                    line = await asyncio.to_thread(f.readline)
                    if line:
                        clean_line = line.rstrip("\r\n")
                        yield f"data: {clean_line}\n\n"
                    else:
                        if proc is not None and proc.poll() is not None:
                            yield "event: done\ndata: [TASK_FINISHED]\n\n"
                            break
                        await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("[stream/logs] log stream ended: %s", exc)

    return StreamingResponse(
        log_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


def _market_snapshot(code: str) -> dict:
    """The public channel never consumes a client-supplied order book."""
    from core.market_streamer import get_order_book, snapshot_provenance, PROVENANCE_SIMULATED
    from core.paths import FROZEN_DEMO

    unavailable = {
        "code": code, "is_live": False, "is_simulated": False, "status": "DATA_UNAVAILABLE",
        "source": "UNAVAILABLE", "data_quality": "UNAVAILABLE",
        "bids": [], "asks": [], "recent_trades": [], "mbo_available": False,
    }
    if FROZEN_DEMO:
        return {**unavailable, "frozen": True, "reason": "NO_SNAPSHOT_DEPTH"}
    tick = get_order_book(code).next_tick()
    if (not isinstance(tick, dict) or tick.get("code") != code
            or snapshot_provenance(tick) == PROVENANCE_SIMULATED):
        return {**unavailable, "reason": "INVALID_PUBLIC_QUOTE"}
    return {**tick, "mbo_available": False}


@router.get("/api/terminal/stream/l2/{code}")
async def stream_terminal_l2_route(code: str, request: Request):
    """Stream the same public, dated book as the REST depth endpoint."""
    from api.services.terminal_symbol_guard import require_equity_symbol

    clean_code = require_equity_symbol(code, context="l2.stream").code

    async def l2_generator():
        yield f"event: connected\ndata: {json.dumps({'status': 'connected', 'code': clean_code})}\n\n"
        while not await request.is_disconnected():
            tick = await asyncio.to_thread(_market_snapshot, clean_code)
            yield f"event: l2_update\ndata: {json.dumps(tick, ensure_ascii=False, allow_nan=False)}\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        l2_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


def _is_ws_origin_allowed(websocket: WebSocket) -> bool:
    """Validate browser Origin header on WebSocket handshake to prevent CSWSH."""
    origin = (websocket.headers.get("origin") or "").strip()
    if not origin:
        return True
    if origin in set(parse_cors_origins()):
        return True
    try:
        parsed_origin = urlparse(origin)
        req_host = (websocket.headers.get("host") or "").strip().lower()
        if req_host and (parsed_origin.netloc or "").lower() == req_host:
            return True
    except ValueError:
        return False
    return False


@router.websocket("/ws/terminal/stream/mbo/{symbol}")
async def websocket_mbo_stream(websocket: WebSocket, symbol: str):
    """Public data plus optional, explicitly marked connection-local order replay."""
    from api.routers.terminal import MBOOrderEventRequest
    from api.services.terminal_symbol_guard import SymbolNotIdentified, SymbolRegistryUnavailable, require_equity_symbol
    from core.mbo_orderbook_engine import MBOOrderBookReconstructor

    if not _is_ws_origin_allowed(websocket):
        await websocket.close(code=1008)
        return
    current_sym = require_equity_symbol(symbol, context="ws.stream").code
    await websocket.accept()
    revision = 0
    replay = MBOOrderBookReconstructor(current_sym, enforce_tw_ticks=True)
    send_lock = asyncio.Lock()

    async def send(payload: dict, *, expected_revision=None):
        async with send_lock:
            if expected_revision is None or expected_revision == revision:
                await websocket.send_json(payload)

    async def subscribe_ack():
        await send({
            "type": "snapshot", "symbol": current_sym, "timestamp_ns": time.time_ns(),
            "data": {"code": current_sym, "symbol": current_sym, "status": "PENDING",
                     "is_live": False, "source": "UNAVAILABLE", "bids": [], "asks": []},
        })

    async def error(code):
        await send({"type": "error", "code": code, "symbol": current_sym})

    async def receive_loop():
        nonlocal current_sym, revision, replay
        while True:
            text = await websocket.receive_text()
            if len(text) > 8192:
                await error("PAYLOAD_TOO_LARGE")
                continue
            try:
                msg = json.loads(text)
                if not isinstance(msg, dict):
                    raise ValueError("Expected an object")
            except (ValueError, RecursionError):
                await error("INVALID_MESSAGE")
                continue
            action = msg.get("action")
            if action == "ping":
                client_time = msg.get("time")
                if type(client_time) is not int:
                    client_time = None
                await send({"type": "pong", "timestamp_ns": time.time_ns(), "client_time": client_time})
            elif action == "subscribe":
                try:
                    target = require_equity_symbol(msg.get("symbol"), context="ws.subscribe").code
                except SymbolRegistryUnavailable:
                    await error("SYMBOL_REGISTRY_UNAVAILABLE")
                    continue
                except SymbolNotIdentified:
                    await error("SYMBOL_NOT_IDENTIFIED")
                    continue
                revision += 1
                current_sym = target
                replay = MBOOrderBookReconstructor(current_sym, enforce_tw_ticks=True)
                await subscribe_ack()
            elif action == "order_event":
                try:
                    if "symbol" in msg and msg["symbol"] != current_sym:
                        raise ValueError("Wrong subscription")
                    event = MBOOrderEventRequest.model_validate(
                        {**msg, "action": msg.get("action_type", 1), "symbol": current_sym}, strict=True,
                    )
                    snap = replay.process_order_event(
                        action=event.action, order_id=event.order_id, side=event.side, price=event.price,
                        volume=event.volume, order_type=event.order_type,
                    )
                except (TypeError, ValueError, OverflowError):
                    await error("INVALID_OR_CAPPED_ORDER_EVENT")
                    continue
                await send({
                    "type": "l2_update", "symbol": current_sym, "trigger": "order_event",
                    "timestamp_ns": time.time_ns(),
                    "data": {**snap.to_dict(), "code": current_sym, "source": "CLIENT_REPLAY",
                             "is_live": False, "is_simulated": True, "data_quality": "SIMULATED",
                             "orders_in_book": snap.orders_in_book},
                })
            else:
                await error("UNKNOWN_ACTION")

    async def send_loop():
        while True:
            await asyncio.sleep(0.5)
            watched, pending = current_sym, revision
            snap = await asyncio.to_thread(_market_snapshot, watched)
            await send({"type": "l2_update", "symbol": watched, "timestamp_ns": time.time_ns(), "data": snap},
                       expected_revision=pending)

    await subscribe_ack()
    # Match Starlette's cancellation scope. Both loops must finish before
    # the connection is released, even on a simultaneous client disconnect.
    async with anyio.create_task_group() as workers:
        async def run(loop):
            try:
                await loop()
            except (WebSocketDisconnect, ConnectionError):
                pass
            finally:
                workers.cancel_scope.cancel()

        workers.start_soon(run, send_loop)
        await run(receive_loop)


@router.websocket("/ws/terminal/stream/ticks/{symbol}")
async def websocket_ticks_stream(websocket: WebSocket, symbol: str):
    """[T-Terminal WebSocket] 即時 Ticks 串流別名"""
    await websocket_mbo_stream(websocket, symbol)

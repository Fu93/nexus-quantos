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


@router.get("/api/terminal/stream/l2/{code}")
async def stream_terminal_l2_route(code: str, request: Request):
    """
    [T-Terminal <L2 STREAM>]
    Server-Sent Events (SSE) 即時推送最佳五檔與逐筆撮合成交數據，整合 MBO 訂單流失衡與微觀價格。
    """
    clean_code = code.replace(".TWO", "").replace(".TW", "").strip()
    from core.market_streamer import get_order_book
    from api.routers.terminal import _get_mbo_reconstructor
    ob = await asyncio.to_thread(get_order_book, clean_code)
    recon = await asyncio.to_thread(_get_mbo_reconstructor, clean_code)

    async def l2_generator():
        try:
            yield f"event: connected\ndata: {json.dumps({'status': 'connected', 'code': clean_code})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                tick_data = await asyncio.to_thread(ob.next_tick)
                n_mbo = len(recon.orders)
                tick_data["mbo_available"] = n_mbo > 0
                tick_data["mbo_orders_in_book"] = n_mbo
                if n_mbo > 0:
                    try:
                        mbo_snap = recon.get_l2_snapshot().to_dict()
                        tick_data["microprice"] = mbo_snap.get("microprice", tick_data.get("current_price", 0.0))
                        tick_data["ofi"] = mbo_snap.get("ofi", 0.0)
                        tick_data["book_imbalance"] = mbo_snap.get("book_imbalance", 0.0)
                        tick_data["spread_ticks"] = mbo_snap.get("spread_ticks", 0.0)
                        tick_data["spread_bps"] = mbo_snap.get("spread_bps", 0.0)
                        tick_data["mid_price"] = mbo_snap.get("mid_price", tick_data.get("current_price", 0.0))
                        if "bids" in mbo_snap and mbo_snap["bids"]:
                            tick_data["mbo_depth_bids"] = mbo_snap["bids"]
                        if "asks" in mbo_snap and mbo_snap["asks"]:
                            tick_data["mbo_depth_asks"] = mbo_snap["asks"]
                    except Exception as exc:
                        logger.debug("[stream/l2] MBO snapshot merge error for %s: %s", clean_code, exc)

                payload = f"event: l2_update\ndata: {json.dumps(tick_data, ensure_ascii=False)}\n\n"
                yield payload
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("[stream/l2] L2 stream terminated for %s: %s", clean_code, exc)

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
    """
    [T-Terminal WebSocket]
    雙向全雙工 WebSocket 串流閘道：直連 MBOOrderBookReconstructor 與 SharedMemoryRingBuffer。
    支援：
    1. 即時推送微秒級 MBO 重建之五檔深度、Microprice 與 OFI。
    2. 心跳 Ping-Pong 與雙向事件指令 (subscribe, order_event, ping)。
    3. 超低延遲異步非阻塞分發。
    """
    if not _is_ws_origin_allowed(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    current_sym = symbol.replace(".TWO", "").replace(".TW", "").strip()
    from api.routers.terminal import _get_mbo_reconstructor
    recon = _get_mbo_reconstructor(current_sym)

    ws_lock = asyncio.Lock()
    async def safe_send_json(payload: dict):
        async with ws_lock:
            await websocket.send_json(payload)

    try:
        init_snap = recon.get_l2_snapshot().to_dict()
        await safe_send_json({
            "type": "snapshot",
            "symbol": current_sym,
            "timestamp_ns": time.time_ns(),
            "data": init_snap
        })
    except Exception:
        return

    async def receive_loop():
        nonlocal current_sym, recon
        try:
            while True:
                msg_text = await websocket.receive_text()
                if len(msg_text) > 8192:
                    await safe_send_json({"type": "error", "code": "PAYLOAD_TOO_LARGE"})
                    continue
                try:
                    msg = json.loads(msg_text)
                    action = msg.get("action", "")
                    if action == "ping":
                        await safe_send_json({
                            "type": "pong",
                            "timestamp_ns": time.time_ns(),
                            "client_time": msg.get("time")
                        })
                    elif action == "subscribe":
                        new_sym = str(msg.get("symbol", "")).replace(".TWO", "").replace(".TW", "").strip()
                        if new_sym:
                            try:
                                from api.services.terminal_symbol_guard import require_equity_symbol
                                new_sym = require_equity_symbol(new_sym, context="ws.subscribe").code
                            except Exception as sym_err:
                                await safe_send_json({
                                    "type": "error",
                                    "code": "SYMBOL_NOT_IDENTIFIED",
                                    "symbol": new_sym,
                                    "detail": str(sym_err),
                                })
                                continue
                            current_sym = new_sym
                            recon = _get_mbo_reconstructor(current_sym)
                            snap = recon.get_l2_snapshot().to_dict()
                            await safe_send_json({
                                "type": "snapshot",
                                "symbol": current_sym,
                                "timestamp_ns": time.time_ns(),
                                "data": snap
                            })
                    elif action == "order_event":
                        act = int(msg.get("action_type", 1))
                        oid = int(msg.get("order_id", 0))
                        side = int(msg.get("side", 1))
                        px = float(msg.get("price", 0.0))
                        vol = int(msg.get("volume", 0))
                        otype = int(msg.get("order_type", 1))
                        import math as _math
                        if (
                            not _math.isfinite(px)
                            or px < 0
                            or vol < 0
                            or vol > 1_000_000_000
                            or (act == 1 and len(recon.orders) >= 5000)
                        ):
                            await safe_send_json({"type": "error", "code": "INVALID_OR_CAPPED_ORDER_EVENT"})
                            continue
                        snap = recon.process_order_event(
                            action=act,
                            order_id=oid,
                            side=side,
                            price=px,
                            volume=vol,
                            order_type=otype
                        )
                        await safe_send_json({
                            "type": "l2_update",
                            "symbol": current_sym,
                            "trigger": "order_event",
                            "timestamp_ns": time.time_ns(),
                            "data": snap.to_dict()
                        })
                except json.JSONDecodeError:
                    pass
        except WebSocketDisconnect:
            pass
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def send_loop():
        from core.market_streamer import get_order_book
        try:
            while True:
                await asyncio.sleep(0.1)
                ob = await asyncio.to_thread(get_order_book, current_sym)
                live_tick = await asyncio.to_thread(ob.next_tick)
                n_mbo = len(recon.orders)
                snap = recon.get_l2_snapshot().to_dict()
                snap["mbo_available"] = n_mbo > 0
                snap["orders_in_book"] = n_mbo
                snap["current_price"] = live_tick.get("current_price") or (snap.get("mid_price", 0.0) if n_mbo > 0 else 0.0)
                snap["prev_close"] = live_tick.get("prev_close", 0.0)
                snap["change_twd"] = live_tick.get("change_twd", 0.0)
                snap["change_pct"] = live_tick.get("change_pct", 0.0)
                snap["total_volume_lots"] = live_tick.get("total_volume_lots", 0)
                snap["cumulative_cvd_lots"] = live_tick.get("cumulative_cvd_lots", 0)
                snap["recent_trades"] = live_tick.get("recent_trades", [])
                snap["last_tick"] = live_tick.get("last_tick")
                snap["is_live"] = live_tick.get("is_live", False)
                # 2026-10-17: 盤口來源必須隨串流轉發，前端/預演路徑才知道是否為模擬或 EOD 快照。
                snap["data_quality"] = live_tick.get("data_quality", "UNAVAILABLE")
                snap["source"] = live_tick.get("source", "UNAVAILABLE")
                snap["is_simulated"] = bool(live_tick.get("is_simulated", False))
                snap["buy_pressure_pct"] = live_tick.get("buy_pressure_pct", 50.0)
                snap["sell_pressure_pct"] = live_tick.get("sell_pressure_pct", 50.0)

                await safe_send_json({
                    "type": "l2_update",
                    "symbol": current_sym,
                    "timestamp_ns": time.time_ns(),
                    "data": snap
                })
        except WebSocketDisconnect:
            pass
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    rx_task = asyncio.create_task(receive_loop())
    tx_task = asyncio.create_task(send_loop())
    try:
        done, pending = await asyncio.wait(
            [rx_task, tx_task],
            return_when=asyncio.FIRST_COMPLETED
        )
        for p in pending:
            p.cancel()
    finally:
        rx_task.cancel()
        tx_task.cancel()


@router.websocket("/ws/terminal/stream/ticks/{symbol}")
async def websocket_ticks_stream(websocket: WebSocket, symbol: str):
    """[T-Terminal WebSocket] 即時 Ticks 串流別名"""
    await websocket_mbo_stream(websocket, symbol)

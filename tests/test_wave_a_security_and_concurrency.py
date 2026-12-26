# -*- coding: utf-8 -*-
"""
tests/test_wave_a_security_and_concurrency.py
================================================================================
Adversarial regression tests locking down all Wave A P0 security, concurrency,
and Docker data-integrity fixes:
  1. Unauthenticated /static/vendor/.. path traversal blocked (403).
  2. Chunked (>max_body_bytes, no Content-Length) request returns 413 even when
     require_terminal_symbols_from_body runs.
  3. SecurityHeadersMiddleware emits Content-Security-Policy & conditional HSTS.
  4. TokenBucketRateLimitMiddleware uses accurate prefixes & O(1) LRU cap.
  5. WebSocket invalid symbol closes cleanly (no ASGI crash) & cross-origin CSWSH blocked.
  6. MBOOrderBookReconstructor & REST MBO reject negative/NaN/over-capacity orders safely.
  7. CircuitBreaker.check_pre_trade() fails closed without shared-flag race.
  8. /api/health hides host filesystem paths (base_dir, meta_path) & /api/schedules is private.
  9. cron_runner.cmd_backup() respects STRATEGY_DB_PATH & propagates failures non-zero.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def test_static_vendor_path_traversal_blocked():
    from app import app

    client = TestClient(app)
    for bad_path in (
        "/static/vendor/../terminal.html",
        "/static/vendor/..%2Fterminal.html",
        "/static/vendor/..%2Fapp/package.json",
        "/static/vendor/..%2Fapp/src/App.tsx",
        "/static/..%2Fapp.py",
    ):
        resp = client.get(bad_path)
        assert resp.status_code in (403, 404), f"Traversal allowed for {bad_path}: {resp.status_code}"
        assert "Nexus QuantOS" not in resp.text and "devDependencies" not in resp.text

    # Legitimate allowlisted assets still succeed
    r_css = client.get("/static/shared.css")
    assert r_css.status_code == 200
    r_vendor = client.get("/static/vendor/lightweight-charts.standalone.production.js")
    assert r_vendor.status_code == 200


def test_chunked_request_over_limit_returns_413_and_not_swallowed():
    import asyncio
    from api.middleware.security import RequestSizeLimitMiddleware
    from app import app

    # Wrap app with a small 2 KiB body limit to test chunked (no Content-Length) streaming
    limited_app = RequestSizeLimitMiddleware(app, max_body_bytes=2048)

    async def _run_chunked_post():
        chunks = [b'{"symbol":"2330","pad":"' + (b"A" * 1500), (b"B" * 1500) + b'"}']
        idx = 0

        async def receive():
            nonlocal idx
            if idx < len(chunks):
                body = chunks[idx]
                idx += 1
                return {"type": "http.request", "body": body, "more_body": idx < len(chunks)}
            return {"type": "http.request", "body": b"", "more_body": False}

        sent = []

        async def send(msg):
            sent.append(msg)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/terminal/mbo/order_event",
            "raw_path": b"/api/terminal/mbo/order_event",
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1:8501"),
                (b"content-type", b"application/json"),
                (b"transfer-encoding", b"chunked"),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8501),
        }
        await limited_app(scope, receive, send)
        return sent

    messages = asyncio.run(_run_chunked_post())
    starts = [m for m in messages if m.get("type") == "http.response.start"]
    assert starts, f"Expected HTTP response start, got: {messages}"
    assert starts[0]["status"] == 413, f"Chunked payload bypassed 413 guard: {starts[0]}"


def test_security_headers_include_csp_and_conditional_hsts():
    from app import app

    client = TestClient(app)
    r = client.get("/health", headers={"Accept": "application/json"})
    assert r.status_code == 200
    csp = r.headers.get("content-security-policy", "")
    assert "frame-ancestors 'self'" in csp
    assert "object-src 'none'" in csp
    assert "strict-transport-security" not in r.headers

    r_tls = client.get("/health", headers={"Accept": "application/json", "X-Forwarded-Proto": "https"})
    assert r_tls.status_code == 200
    assert "max-age=" in r_tls.headers.get("strict-transport-security", "")


def test_rate_limiter_accurate_prefixes_and_lru_memory_cap():
    from api.middleware.security import (
        MAX_RATE_LIMIT_BUCKETS,
        RATE_LIMITED_PREFIXES,
        TokenBucketRateLimitMiddleware,
    )

    assert "/api/terminal/oms/rebalance_plan" in RATE_LIMITED_PREFIXES
    assert "/api/terminal/mbo/order_event" in RATE_LIMITED_PREFIXES
    assert "/api/terminal/batch_order" not in RATE_LIMITED_PREFIXES
    assert "/api/charts/generate" not in RATE_LIMITED_PREFIXES

    mw = TokenBucketRateLimitMiddleware(app=None, rate_limit_rpm=60, burst=5)
    for i in range(MAX_RATE_LIMIT_BUCKETS + 250):
        mw._allow(f"10.0.{i // 256}.{i % 256}")
    assert len(mw._buckets) <= MAX_RATE_LIMIT_BUCKETS


def test_websocket_invalid_symbol_and_cswsh_origin_rejected_cleanly():
    from app import app
    from starlette.websockets import WebSocketDisconnect

    client = TestClient(app)

    # 1. Invalid symbol must close cleanly with policy violation (no ASGI http.response.start crash)
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws/terminal/stream/mbo/NOTAREALSYMBOL999") as ws:
            ws.receive_text()
    assert exc_info.value.code in (1008, 1011, 1000)

    # 2. Cross-origin browser WebSocket must be blocked with 1008 (CSWSH defense)
    with pytest.raises(WebSocketDisconnect) as exc_cswsh:
        with client.websocket_connect(
            "/ws/terminal/stream/mbo/2330",
            headers={"Origin": "https://evil-attacker.example"},
        ) as ws:
            ws.receive_text()
    assert exc_cswsh.value.code == 1008


def test_mbo_bounds_capacity_and_thread_safety():
    from core.mbo_orderbook_engine import MBOAction, MBOOrderBookReconstructor, MBOSide

    recon = MBOOrderBookReconstructor(symbol="2330")
    with pytest.raises(ValueError, match="INVALID_MBO_PRICE"):
        recon.process_order_event(MBOAction.ADD, 1, MBOSide.BUY, -10.0, 100)
    with pytest.raises(ValueError, match="INVALID_MBO_PRICE"):
        recon.process_order_event(MBOAction.ADD, 2, MBOSide.BUY, float("nan"), 100)
    with pytest.raises(ValueError, match="INVALID_MBO_SIDE"):
        recon.process_order_event(MBOAction.ADD, 3, 99, 1000.0, 100)

    # Capacity guard
    recon.MAX_ACTIVE_ORDERS = 5
    for oid in range(1, 6):
        recon.process_order_event(MBOAction.ADD, oid, MBOSide.BUY, 1000.0 + oid, 10)
    with pytest.raises(ValueError, match="MBO_BOOK_CAPACITY_EXCEEDED"):
        recon.process_order_event(MBOAction.ADD, 99, MBOSide.BUY, 995.0, 10)

    # Concurrent snapshot + event updates must not raise RuntimeError (dict changed size)
    recon2 = MBOOrderBookReconstructor(symbol="2330")
    errors = []

    def writer():
        try:
            for i in range(1, 80):
                recon2.process_order_event(MBOAction.ADD, i, MBOSide.BUY if i % 2 else MBOSide.SELL, 1000.0 + (i % 5), 10)
        except Exception as e:
            errors.append(e)

    def reader():
        try:
            for _ in range(80):
                recon2.get_l2_snapshot()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"Concurrent MBO errors: {errors}"


def test_circuit_breaker_fail_closed_no_shared_flag_race():
    from core.circuit_breaker import CircuitBreaker, CircuitBreakerQueryError

    cb = CircuitBreaker()
    assert not hasattr(cb, "_pnl_query_failed")

    def boom(*args, **kwargs):
        if kwargs.get("_raise_on_error"):
            raise CircuitBreakerQueryError("simulated disk IO error")
        return 0.0

    cb._get_daily_pnl = boom
    allowed, reason = cb.check_pre_trade(equity=1_000_000.0)
    assert allowed is False
    assert "不可用" in reason


def test_api_health_no_host_path_leak_and_private_schedules():
    from app import app
    from api.middleware.security import APP_VERSION

    client = TestClient(app)
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["version"] == APP_VERSION
    assert "base_dir" not in data
    prov = data.get("ml_model_provenance")
    if isinstance(prov, dict):
        assert "meta_path" not in prov

    r_sch = client.get("/api/schedules")
    assert r_sch.status_code == 200
    assert "private" in (r_sch.headers.get("cache-control") or "").lower()


def test_cron_backup_respects_strategy_db_path_and_fails_closed(tmp_path, monkeypatch):
    import sqlite3
    import cron_runner
    import core.paths as cp

    strat_db = tmp_path / "custom_strategy.db"
    conn = sqlite3.connect(str(strat_db))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    backup_root = tmp_path / "backups"
    monkeypatch.setattr(cp, "STRATEGY_DB_PATH", strat_db)
    monkeypatch.setattr(cron_runner, "BACKUPDIR", str(backup_root))
    monkeypatch.setattr(cron_runner, "_backup_plan", lambda: ([], []))
    monkeypatch.setattr(cron_runner, "PWD", str(tmp_path))

    rc = cron_runner.cmd_backup()
    assert rc == 0
    backed_up = list(backup_root.rglob("strategy.db"))
    assert len(backed_up) == 1

    # Simulate DB backup error -> must return non-zero (fail-closed)
    monkeypatch.setattr(cron_runner, "_backup_sqlite", lambda s, d: (_ for _ in ()).throw(OSError("disk full")))
    rc_fail = cron_runner.cmd_backup()
    assert rc_fail == 1

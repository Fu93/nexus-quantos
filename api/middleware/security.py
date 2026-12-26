# -*- coding: utf-8 -*-
"""
api/middleware/security.py
================================================================================
Pure-ASGI Security & Production Hardening Middleware Suite
--------------------------------------------------------------------------------
1. `APP_VERSION` — Single source of truth for FastAPI & /health version reporting.
2. `sanitize_error_detail()` — Logs full traceback server-side with an 8-char
   correlation ID and returns a sanitized client message (prevents SQLite path,
   SQL query, and stack trace disclosure).
3. `SecurityHeadersMiddleware` — Outermost pure-ASGI middleware guaranteeing
   `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
   `Permissions-Policy`, and UTF-8 JSON charset even on 401/403/413/429/500.
4. `RequestSizeLimitMiddleware` — Pure-ASGI request body byte cap (default 2 MB,
   env `QUANTOS_MAX_BODY_BYTES`) enforced on both `Content-Length` and streaming
   chunks BEFORE FastAPI dependencies call `await request.body()`.
5. `TokenBucketRateLimitMiddleware` — Pure-ASGI per-IP token bucket rate limiter
   on compute-heavy and mutating routes (env `QUANTOS_RATE_LIMIT_RPM`, default
   120 req/min, burst 30), returning `429 Too Many Requests` + `Retry-After`.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

APP_VERSION = "2.2.0"

DEFAULT_MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB
DEFAULT_RATE_LIMIT_RPM = 120
DEFAULT_RATE_LIMIT_BURST = 30
MAX_RATE_LIMIT_BUCKETS = 10_000

DEFAULT_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "frame-src 'self' blob:; "
    "frame-ancestors 'self'; "
    "base-uri 'self'; "
    "object-src 'none'"
)

DEFAULT_SECURITY_HEADERS: Dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": DEFAULT_CSP_POLICY,
}

RATE_LIMITED_PREFIXES: Tuple[str, ...] = (
    "/api/terminal/order",
    "/api/terminal/optimize_portfolio",
    "/api/terminal/oms/rebalance_plan",
    "/api/terminal/execution/almgren_chriss",
    "/api/terminal/mbo/order_event",
    "/api/terminal/rebuild",
    "/api/terminal/statarb/",
    "/api/terminal/chart/",
    "/api/terminal/whales_screener",
    "/api/walkforward",
    "/api/signals/macd_candidates",
    "/api/trigger/",
    "/api/task/",
)


def sanitize_error_detail(
    log: logging.Logger,
    context: str,
    exc: BaseException,
) -> str:
    """Log full internal exception server-side and return an opaque reference token."""
    err_id = uuid.uuid4().hex[:8].upper()
    log.error("[%s] unhandled_error ref=%s: %s", context, err_id, exc, exc_info=True)
    return f"Internal server error (ref: {err_id})"


def parse_cors_origins() -> List[str]:
    """Read CORS origins from QUANTOS_CORS_ORIGINS (comma-separated), defaulting to local Vite dev."""
    raw = os.environ.get("QUANTOS_CORS_ORIGINS", "").strip()
    if not raw:
        return [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    origins = [item.strip() for item in raw.split(",") if item.strip() and item.strip() != "*"]
    return origins or ["http://localhost:5173", "http://127.0.0.1:5173"]


async def _send_json_error(
    send: Callable[[Dict[str, Any]], Awaitable[None]],
    status_code: int,
    payload: Dict[str, Any],
    extra_headers: Optional[List[Tuple[bytes, bytes]]] = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: List[Tuple[bytes, bytes]] = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class SecurityHeadersMiddleware:
    """Outermost pure-ASGI middleware injecting institutional HTTP security headers & UTF-8 charset."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                header_keys = {k.lower() for k, _ in raw_headers}

                updated: List[Tuple[bytes, bytes]] = []
                for k, v in raw_headers:
                    if k.lower() == b"content-type":
                        v_str = v.decode("latin-1", errors="ignore")
                        if v_str.lower().startswith("application/json") and "charset" not in v_str.lower():
                            v = f"{v_str}; charset=utf-8".encode("latin-1")
                    updated.append((k, v))

                defaults = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"SAMEORIGIN"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                    (b"content-security-policy", DEFAULT_CSP_POLICY.encode("ascii")),
                ]
                is_https = scope.get("scheme") == "https" or any(
                    hk.lower() == b"x-forwarded-proto" and hv.strip().lower() == b"https"
                    for hk, hv in (scope.get("headers") or [])
                )
                if is_https:
                    defaults.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                for hk, hv in defaults:
                    if hk not in header_keys:
                        updated.append((hk, hv))

                message = {**message, "headers": updated}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class _BodyTooLargeError(Exception):
    """Internal sentinel raised when streamed request body exceeds cap."""


class RequestSizeLimitMiddleware:
    """Pure-ASGI HTTP request body size cap preventing unbounded memory allocation DoS."""

    def __init__(self, app: Any, max_body_bytes: Optional[int] = None) -> None:
        self.app = app
        if max_body_bytes is not None:
            self.max_body_bytes = max(1024, int(max_body_bytes))
        else:
            env_val = os.environ.get("QUANTOS_MAX_BODY_BYTES", "").strip()
            try:
                self.max_body_bytes = max(1024, int(env_val)) if env_val else DEFAULT_MAX_BODY_BYTES
            except ValueError:
                self.max_body_bytes = DEFAULT_MAX_BODY_BYTES

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        # Fast-path header check
        for hk, hv in scope.get("headers") or []:
            if hk.lower() == b"content-length":
                try:
                    cl = int(hv.decode("ascii").strip())
                except ValueError:
                    cl = -1
                if cl > self.max_body_bytes:
                    await _send_json_error(
                        send,
                        413,
                        {
                            "status": "error",
                            "code": "PAYLOAD_TOO_LARGE",
                            "detail": f"Request body exceeds limit of {self.max_body_bytes} bytes.",
                        },
                    )
                    return

        received_bytes = 0
        response_started = False
        limit_exceeded = False

        async def guarded_send(message: Dict[str, Any]) -> None:
            nonlocal response_started
            if limit_exceeded and not response_started:
                raise _BodyTooLargeError()
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        async def guarded_receive() -> Dict[str, Any]:
            nonlocal received_bytes, limit_exceeded
            if limit_exceeded:
                raise _BodyTooLargeError()
            msg = await receive()
            if msg.get("type") == "http.request":
                chunk = msg.get("body") or b""
                received_bytes += len(chunk)
                if received_bytes > self.max_body_bytes:
                    limit_exceeded = True
                    raise _BodyTooLargeError()
            return msg

        try:
            await self.app(scope, guarded_receive, guarded_send)
        except _BodyTooLargeError:
            if not response_started:
                await _send_json_error(
                    send,
                    413,
                    {
                        "status": "error",
                        "code": "PAYLOAD_TOO_LARGE",
                        "detail": f"Request body exceeds limit of {self.max_body_bytes} bytes.",
                    },
                )
                return

        if limit_exceeded and not response_started:
            await _send_json_error(
                send,
                413,
                {
                    "status": "error",
                    "code": "PAYLOAD_TOO_LARGE",
                    "detail": f"Request body exceeds limit of {self.max_body_bytes} bytes.",
                },
            )


class TokenBucketRateLimitMiddleware:
    """Pure-ASGI per-client-IP token bucket rate limiter for expensive/mutating endpoints."""

    def __init__(
        self,
        app: Any,
        rate_limit_rpm: Optional[int] = None,
        burst: Optional[int] = None,
        prefixes: Tuple[str, ...] = RATE_LIMITED_PREFIXES,
    ) -> None:
        self.app = app
        if rate_limit_rpm is not None:
            self.rpm = max(0, int(rate_limit_rpm))
        else:
            env_val = os.environ.get("QUANTOS_RATE_LIMIT_RPM", "").strip()
            try:
                self.rpm = max(0, int(env_val)) if env_val else DEFAULT_RATE_LIMIT_RPM
            except ValueError:
                self.rpm = DEFAULT_RATE_LIMIT_RPM
        self.burst = max(1, int(burst if burst is not None else min(DEFAULT_RATE_LIMIT_BURST, max(1, self.rpm))))
        self.prefixes = prefixes
        self._lock = threading.Lock()
        # OrderedDict for O(1) LRU eviction: ip -> (tokens, last_monotonic_ts)
        self._buckets: "OrderedDict[str, Tuple[float, float]]" = OrderedDict()

    def _allow(self, client_key: str) -> Tuple[bool, int]:
        now = time.monotonic()
        refill_per_sec = self.rpm / 60.0
        with self._lock:
            entry = self._buckets.get(client_key)
            if entry is not None:
                tokens, last_ts = entry
                self._buckets.move_to_end(client_key)
            else:
                tokens, last_ts = float(self.burst), now
                while len(self._buckets) >= MAX_RATE_LIMIT_BUCKETS:
                    self._buckets.popitem(last=False)
            elapsed = max(0.0, now - last_ts)
            tokens = min(float(self.burst), tokens + elapsed * refill_per_sec)
            if tokens >= 1.0:
                self._buckets[client_key] = (tokens - 1.0, now)
                return True, 0
            retry_after = max(1, int((1.0 - tokens) / max(refill_per_sec, 1e-6)) + 1)
            self._buckets[client_key] = (tokens, now)
            return False, retry_after

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or self.rpm <= 0:
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        if not any(path.startswith(pfx) for pfx in self.prefixes):
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        client_ip = str(client[0]) if client and len(client) > 0 else "unknown"

        # Allow fast in-process TestClient suites unless explicitly testing rate limit
        force_test = False
        for hk, hv in scope.get("headers") or []:
            if hk.lower() == b"x-force-rate-limit-test" and hv.strip() == b"1":
                force_test = True
                break
        if client_ip == "testclient" and not force_test:
            await self.app(scope, receive, send)
            return

        allowed, retry_after = self._allow(client_ip)
        if not allowed:
            await _send_json_error(
                send,
                429,
                {
                    "status": "error",
                    "code": "RATE_LIMIT_EXCEEDED",
                    "detail": "Rate limit exceeded on compute/order endpoint. Retry shortly.",
                    "retry_after_seconds": retry_after,
                },
                extra_headers=[(b"retry-after", str(retry_after).encode("ascii"))],
            )
            return

        await self.app(scope, receive, send)

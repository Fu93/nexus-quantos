# -*- coding: utf-8 -*-
"""
api/auth.py
================================================================================
API 存取控制：環境變數閘控 + 對外綁定時強制
================================================================================
2026-10-03 審計發現: app.py 有 69 個端點，完全沒有認證。任何能連到該服務的人
都能讀取交易信號、觸發 `/api/trigger/*` 動作端點、甚至呼叫 `/api/terminal/order`。

需要同時尊重兩個事實，否則修了等於沒修:

  1. **日常流程必須零摩擦。** 這是本機單人使用的交易控制台，預設綁
     127.0.0.1。硬性要求 token 會讓使用者每天都要設環境變數，然後他們會
     把它從指令裡拿掉，於是什麼都沒改變。

  2. **一旦刻意對外暴露，就不能是裸奔的。** `--host` 是自由字串，`--host 0.0.0.0`
     會把 69 個未認證端點暴露到 LAN。這是需要被**阻止**的，不是需要被警告的。

所以採用兩段式:

    loopback 綁定 + 無 token  -> auth_mode = "disabled"（完全保持原狀，零摩擦）
    非 loopback 綁定          -> 必須有 token，否則**拒絕啟動**（fail-closed）

注意 CORS 不是安全機制：`allow_origins` 只影響瀏覽器，對 curl 與任何非瀏覽器
client 完全無效。因此真正的邊界必須在伺服器端做，且必須綁定服務實際監聽的
位址 —— 那就是 `--host`。

設計說明：使用**純 ASGI middleware**而非 `@app.middleware("http")`。
Starlette 的 BaseHTTPMiddleware 只處理 `scope["type"] == "http"`，
WebSocket 連線會直接繞過。目前 app.py 沒有 WebSocket 端點，但 `/api/terminal/stream/l2`
是 SSE，未來若有人加一個 WebSocket 端點，http middleware 會安靜地不保護它。
"""

from __future__ import annotations

import os
import secrets
from typing import Any, Dict, FrozenSet, Optional

__all__ = [
    "TOKEN_ENV",
    "ApiBindRefused",
    "auth_mode",
    "get_configured_token",
    "is_loopback_host",
    "describe_auth_state",
    "assert_bind_is_safe",
    "extract_request_token",
    "is_path_exempt",
    "ApiTokenMiddleware",
    "install_api_auth",
]

#: 設定 token 的環境變數名稱
TOKEN_ENV = "QUANTOS_API_TOKEN"

#: 永遠不需要認證的路徑。
#:
#: 這裡只放「瀏覽器載入頁面本身必需」與「純存活探測」的項目。所有真正的資料
#: 都走 /api/*，那些一律受保護。放行 /terminal /decision 等 HTML 外殼，因為它們
#: 不含交易資料；放行它們才能讓前端載入後自己去拿 token 呼叫 /api/*。
EXEMPT_PATHS: FrozenSet[str] = frozenset({
    "/",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
    "/terminal",
    "/terminal/popout",
    "/decision",
    # React SPA HTML5 History client routes (serve static index.html shell only;
    # all data flows through authenticated /api/* and /ws/* endpoints)
    "/signals",
    "/charts",
    "/research",
    "/ops",
    "/performance",
    "/strat-health",
    "/execution",
    "/command",
    "/walkforward",
    "/factors",
})

#: 靜態資源前綴（前端 build 產物），不需認證
EXEMPT_PREFIXES = ("/assets/", "/charts/", "/media/charts/", "/reports/", "/static/")


class ApiBindRefused(RuntimeError):
    """請求的綁定設定不安全，拒絕啟動。"""


def is_loopback_host(host: Optional[str]) -> bool:
    """判斷 host 是否只會讓本機連線進來。

    刻意採白名單：無法確定的一律視為非 loopback（fail-closed）。
    判定錯方向的後果不對稱 —— 把 `0.0.0.0` 誤判成 loopback 等於放行全網，
    而把 `localhost` 誤判成非 loopback 只是多要求設定一個 token。
    """
    if not host:
        return False
    h = str(host).strip().lower()
    if h in ("localhost", "localhost.localdomain"):
        return True
    if h in ("::1", "[::1]", "0:0:0:0:0:0:0:1"):
        return True
    # 127.0.0.0/8 整段都是 loopback
    parts = h.split(".")
    if len(parts) == 4 and parts[0] == "127":
        try:
            return all(0 <= int(p) <= 255 for p in parts)
        except ValueError:
            return False
    return False


def get_configured_token() -> Optional[str]:
    """讀取環境變數中的 token；未設定或空字串回傳 None。"""
    raw = os.environ.get(TOKEN_ENV, "")
    raw = raw.strip() if isinstance(raw, str) else ""
    return raw or None


def auth_mode() -> str:
    """回傳 "token" 或 "disabled"。"""
    return "token" if get_configured_token() else "disabled"


def describe_auth_state(host: Optional[str] = "127.0.0.1") -> Dict[str, Any]:
    """供 /api/health 與 CLI 顯示的認證狀態描述。"""
    token = get_configured_token()
    loopback = is_loopback_host(host)
    if not token:
        effective = "loopback_only_unauthenticated"
    else:
        effective = "token_required"
    return {
        "configured": bool(token),
        "token_env": TOKEN_ENV,
        "bind_host": host,
        "loopback": loopback,
        "effective": effective,
        # 明確標示，讓健康檢查不會把「沒設 token」誤讀成安全
        "authenticated_endpoints": 0 if not token else "all /api/*",
        "note": (
            f"未設定 {TOKEN_ENV}。服務僅可信賴 loopback 連線；"
            "任何非 loopback 綁定都會被拒絕啟動。"
            if not token else
            f"已設定 {TOKEN_ENV}，所有 /api/* 端點皆需認證。"
        ),
    }


def assert_bind_is_safe(host: str, port: int = 8000) -> None:
    """fail-closed 綁定檢查。

    非 loopback 綁定卻沒有 token → 拋出 ApiBindRefused，服務**不啟動**。
    這是整套機制唯一真正擋住事情的地方 —— 中間件只是在守一個已經對外開放的
    服務，而提示與警告對急著看盤的人不起作用。
    """
    if is_loopback_host(host):
        return
    if get_configured_token():
        return

    raise ApiBindRefused(
        f"拒絕以未認證方式綁定 {host}:{port}。\n"
        f"\n"
        f"  {host} 讓區域網路上任何裝置都能連進來，而本服務的 69 個端點"
        f"完全沒有認證，包含 /api/trigger/* (觸發盤前/盤後動作) 與\n"
        f"  /api/terminal/order (下單)。CORS 不是安全機制 —— allow_origins "
        f"只影響瀏覽器，對 curl\n  或任何非瀏覽器 client 完全無效。\n"
        f"\n"
        f"  三種解法 (擇一):\n"
        f"    1. 設一個 token（建議）:\n"
        f"         set {TOKEN_ENV}=<隨機長字串>\n"
        f"       呼叫端以  X-API-Token: <token>  或  "
        f"Authorization: Bearer <token>  呼叫\n"
        f"    2. 維持本機使用:  --host 127.0.0.1\n"
        f"    3. 真的需要對外，就在前面放一層會做 TLS 與認證的反向代理，"
        f"並綁 127.0.0.1\n"
    )


def is_path_exempt(path: str) -> bool:
    """該路徑是否不需要 token。"""
    if path in EXEMPT_PATHS:
        return True
    return any(path.startswith(p) for p in EXEMPT_PREFIXES)


#: 僅供瀏覽器原生 EventSource (SSE) 與 WebSocket 連線使用的串流路徑前綴。
#: 瀏覽器原生 API 無法在握手階段附加自訂 HTTP Header，因此僅針對下列串流路徑
#: 允許透過 `?token=` 查詢參數傳遞 token（仍以常數時間 secrets.compare_digest 驗證）。
STREAM_QUERY_TOKEN_PREFIXES = ("/api/stream/", "/api/terminal/stream/", "/ws/")


def _extract_query_token(query_string: bytes) -> Optional[str]:
    """從 ASGI query_string 取出 token 參數。"""
    if not query_string:
        return None
    from urllib.parse import parse_qs
    try:
        parsed = parse_qs(query_string.decode("latin-1"), keep_blank_values=False)
        vals = parsed.get("token")
        if vals and vals[0].strip():
            return vals[0].strip()
    except (UnicodeDecodeError, ValueError):
        return None
    return None


def extract_request_token(headers: Any) -> Optional[str]:
    """從請求標頭取出 token。支援 X-API-Token 與 Authorization: Bearer。"""
    # ASGI headers 是 bytes tuple
    def _get(name: bytes) -> Optional[str]:
        for k, v in headers:
            if k.lower() == name:
                return v.decode("latin-1") if isinstance(v, bytes) else str(v)
        return None

    direct = _get(b"x-api-token")
    if direct:
        return direct.strip()

    auth = _get(b"authorization")
    if auth:
        parts = auth.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
    return None


class ApiTokenMiddleware:
    """純 ASGI middleware，同時保護 http 與 websocket scope。

    刻意不用 BaseHTTPMiddleware：它只處理 http scope，WebSocket 會直接繞過，
    而 `/api/terminal/stream/l2` 已經是 SSE，未來加 WS 是很自然的事。
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        # 每次請求都重讀環境變數：測試與多進程部署會在啟動後才設定它
        expected = get_configured_token()
        if not expected:
            # 2026-10-16 安全強化: 若未配置 TOKEN，僅允許來自 loopback (127.0.0.1, ::1, testclient) 的本地存取
            client = scope.get("client")
            client_host = client[0] if client else ""
            if (not client_host) or (client_host != "testclient" and not is_loopback_host(client_host)):
                if scope.get("type") == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                await send({
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [(b"content-type", b"application/json; charset=utf-8")]
                })
                await send({
                    "type": "http.response.body",
                    "body": b'{"detail":"Forbidden: External access requires QUANTOS_API_TOKEN"}'
                })
                return
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if is_path_exempt(path):
            await self.app(scope, receive, send)
            return

        provided = extract_request_token(scope.get("headers", []))
        if not provided and (
            scope.get("type") == "websocket"
            or any(path.startswith(p) for p in STREAM_QUERY_TOKEN_PREFIXES)
        ):
            provided = _extract_query_token(scope.get("query_string", b""))
        # secrets.compare_digest 為常數時間比較，避免逐字元試探 token
        ok = bool(provided) and secrets.compare_digest(provided, expected)

        if ok:
            await self.app(scope, receive, send)
            return

        if scope.get("type") == "websocket":
            # 握手階段直接拒絕；close code 1008 = Policy Violation
            await send({"type": "websocket.close", "code": 1008})
            return

        await self._reject(send)

    @staticmethod
    async def _reject(send: Any) -> None:
        body = (
            '{"detail":"缺少或無效的 API token。請以 X-API-Token: <token> '
            '或 Authorization: Bearer <token> 提供。"}'
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("latin-1")),
                (b"www-authenticate", b'Bearer realm="quantos-api"'),
            ],
        })
        await send({"type": "http.response.body", "body": body})


def install_api_auth(app: Any) -> bool:
    """把 middleware 掛到 app 上。回傳是否真的啟用了認證。"""
    enabled = auth_mode() == "token"
    app.add_middleware(ApiTokenMiddleware)
    return enabled
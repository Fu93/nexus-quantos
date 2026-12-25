# -*- coding: utf-8 -*-
"""
Nexus QuantOS Unified API Server (FastAPI)
Modular Application Entrypoint

Decoupled DAG Architecture:
- api.compat: Python 3.14 event loop & concurrency compatibility patches
- api.database: SQLite WAL mode configuration and thread-safe database helpers
- api.dependencies: Background process lifecycle management and SSE broadcasting
- api.routers: Domain-isolated endpoint routers
  * health_router: Liveness, readiness, and schedule telemetry
  * tasks_router: Background pipeline execution and status tracking
  * streams_router: Real-time SSE event & log streaming
  * market_router: Real-time TWSE/TPEx quotes, overview, and unified cross-asset portfolio
  * signals_router: Quantitative stock & crypto signals, backtest performance, factors
  * views_router: Cockpit, Terminal, and Decision HTML views
  * charts_router: High-performance chart generation, AVWAP, footprint, and liquidity heatmaps
  * terminal_router: Institutional Bloomberg-grade terminal trading, chips, FA, derivatives, risk
"""


import os as _os, sys as _sys
_PIPELINES_BOOT = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'pipelines')
if _os.path.isdir(_PIPELINES_BOOT) and _PIPELINES_BOOT not in _sys.path:
    _sys.path.insert(0, _PIPELINES_BOOT)
import logging
from pathlib import Path
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

# 1. Compatibility patch (Python 3.14 + anyio/sniffio threadpool fix)
import api.compat  # noqa: F401

# 2. Database WAL mode initialization
from api.database import init_sqlite_wal
init_sqlite_wal()

# 3. Router imports
from api.routers import (
    health_router,
    tasks_router,
    streams_router,
    market_router,
    signals_router,
    views_router,
    charts_router,
    terminal_router,
)

# 4. Shared dependencies & backward-compatible exports
from api.dependencies import (
    get_event_bus,
    get_task_manager,
    get_terminal_broker,
    EventBroadcaster,
    ProcessTaskManager,
)

# 未知標的的拒絕 payload 只在這裡產生一次；閘門丟例外，HTTP 形狀統一。
#
# 2026-10-21 (P0): body 身分閘門掛在 **app 層**，不是逐條路由。任何 router 的
#   新端點只要 JSON body 使用 code/symbol/symbols 等欄位，預設就被擋；
#   path 閘門仍是 terminal router 層 (見 api/routers/terminal.py)，兩者互補。
from api.services.terminal_symbol_guard import (  # noqa: E402
    SymbolNotIdentified,
    SymbolRegistryUnavailable,
    registry_unavailable_payload,
    require_terminal_symbols_from_body,
    symbol_refusal_payload,
)

# Initialize FastAPI instance
app = FastAPI(
    title="Nexus QuantOS API",
    version="1.0.0",
    dependencies=[Depends(require_terminal_symbols_from_body)],
)


@app.exception_handler(SymbolNotIdentified)
async def _symbol_not_identified_handler(request: Request, exc: SymbolNotIdentified):
    return JSONResponse(
        status_code=404,
        content=symbol_refusal_payload(
            exc.code, context=exc.context, reason=getattr(exc, "reason", "SYMBOL_NOT_IDENTIFIED")
        ),
    )


@app.exception_handler(SymbolRegistryUnavailable)
async def _symbol_registry_unavailable_handler(request: Request, exc: SymbolRegistryUnavailable):
    # 主檔沒載入時，不能把「無法驗證」講成「此代號不存在」。
    return JSONResponse(status_code=503, content=registry_unavailable_payload(exc.context))

# Institutional logger configuration
logger = logging.getLogger("twquant.api")
if not logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s"))
    logger.addHandler(_h)
    logger.propagate = False
logger.setLevel(logging.INFO)

# Middleware: Force UTF-8 charset on JSON responses + institutional security headers
@app.middleware("http")
async def ensure_utf8_charset(request: Request, call_next):
    resp = await call_next(request)
    ct = resp.headers.get("content-type", "")
    if ct.startswith("application/json") and "charset" not in ct.lower():
        resp.headers["content-type"] = f"{ct}; charset=utf-8"
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return resp

# Middleware: Institutional API authentication (fail-closed: never boot unauthenticated on error)
from api.auth import install_api_auth
_auth_enabled = install_api_auth(app)

if _auth_enabled:
    logger.info("[api/auth] API token authentication enabled (QUANTOS_API_TOKEN)")

# Middleware: CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static file mounts
base_dir = Path(__file__).resolve().parent
frontend_dir = base_dir / "frontend"
frontend_dir.mkdir(exist_ok=True)
charts_dir = base_dir / "reports" / "charts"
charts_dir.mkdir(parents=True, exist_ok=True)

# /media/charts 服務靜態圖檔，釋放 /charts 給 React BrowserRouter SPA
app.mount("/media/charts", StaticFiles(directory=str(charts_dir)), name="charts")
# /static 改由 views_router 白名單路由服務，嚴禁直接掛載整個 frontend/ 暴露 frontend/app/src 原始碼

# Mount decoupled domain routers
app.include_router(health_router)
app.include_router(tasks_router)
app.include_router(streams_router)
app.include_router(market_router)
app.include_router(signals_router)
app.include_router(views_router)
app.include_router(charts_router)
app.include_router(terminal_router)

# Backward-compatible symbols for external callers and test suites
event_bus = get_event_bus()
task_manager = get_task_manager()

ACTIVE_PROCESS = None
ACTIVE_PROCESS_START = None
ACTIVE_TASK_NAME = None
CURRENT_LOG_FILE = None
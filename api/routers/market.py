# -*- coding: utf-8 -*-
"""
api/routers/market.py
Market overview, TAIEX realtime index, and unified cross-asset portfolio endpoints.
Zero-emoji compliant.
"""
import time
import asyncio
import threading
import weakref
import logging
import math
from fastapi import APIRouter, Request

logger = logging.getLogger("twquant.api.market")
router = APIRouter(tags=["market"])

_OVERVIEW_CACHE: dict = {"ts": 0.0, "data": None}
_OVERVIEW_LOCK = threading.Lock()
# A contended asyncio.Lock holds its loop. Weak values let both go after the last request.
_OVERVIEW_ASYNC_LOCKS: weakref.WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakValueDictionary()
_OVERVIEW_TTL = 15


def _get_overview_async_lock() -> asyncio.Lock:
    """為當前執行中的 event loop 取得專屬 asyncio.Lock（避免跨執行緒死鎖）。"""
    loop = asyncio.get_running_loop()
    lock = _OVERVIEW_ASYNC_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _OVERVIEW_ASYNC_LOCKS[loop] = lock
    return lock


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def get_live_taiex():
    """即時加權指數。失敗時回傳明確的 unavailable 狀態，不假造 0.0% 漲跌。

    2026-10-20 (靜默失效 BUILD): 舊碼 `except Exception: pass` 後回傳 change=0.0，
    前端把它渲染成「+0%」——一個看起來像真的事實的假平盤。price=0.0 是既有
    的哨兵值（呼叫端會改用持久化收盤價），但漲跌幅沒有對應的真實值，因此改為
    None 並帶上 reason；終端 (Overview.tsx / index.html) 已能渲染非數值狀態。
    """
    try:
        from core.realtime_twse import get_realtime_index
        res = get_realtime_index(include_ohlc=False)
        price = _number(res.get("index")) if res else None
        if price is not None and price > 0:
            return {
                "price": price,
                "change": _number(res.get("change_pct")),
                "volume": _number(res.get("volume_100m")),
                "date": res.get("quote_date"),
                "status": "success",
            }
        from core.data_router import _offline
        if _offline():
            reason = "OFFLINE"
        else:
            logger.warning("[live_taiex] 即時指數回傳空值或非正數: %r", res)
            reason = "NO_LIVE_QUOTE"
    except Exception as exc:
        logger.warning("[live_taiex] 即時指數取得失敗: %s: %s", type(exc).__name__, exc)
        reason = f"LIVE_QUOTE_ERROR:{type(exc).__name__}"
    return {
        "price": 0.0,
        "change": None,
        "volume": 0.0,
        "status": "DATA_UNAVAILABLE",
        "reason": reason,
    }


def _frozen_taiex_snapshot_quote(as_of_date: str | None = None) -> dict:
    """Compute deterministic EOD close & daily % change from frozen price_cache/TAIEX.csv."""
    try:
        import pandas as pd
        from core.paths import PRICE_CACHE_DIR
        taiex_path = PRICE_CACHE_DIR / "TAIEX.csv"
        if not taiex_path.exists():
            return {"price": 0.0, "change": None, "volume": 0.0, "status": "FROZEN_SNAPSHOT"}
        df = pd.read_csv(taiex_path)
        if df.empty or "close" not in df.columns:
            return {"price": 0.0, "change": None, "volume": 0.0, "status": "FROZEN_SNAPSHOT"}
        df["date"] = df["date"].astype(str).str[:10]
        if as_of_date:
            df = df[df["date"] <= as_of_date[:10]]
        df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last")
        if df.empty:
            return {"price": 0.0, "change": None, "volume": 0.0, "status": "FROZEN_SNAPSHOT"}
        last_close = _number(df.iloc[-1]["close"])
        if last_close is None or last_close <= 0:
            raise ValueError("Missing TAIEX close")
        chg = None
        if len(df) >= 2:
            prev_close = _number(df.iloc[-2]["close"])
            if prev_close is not None and prev_close > 0:
                chg = round((last_close - prev_close) / prev_close * 100.0, 2)
        return {
            "price": round(last_close, 2),
            "date": df.iloc[-1]["date"],
            "change": chg,
            "volume": 0.0,
            "status": "FROZEN_SNAPSHOT",
        }
    except Exception as exc:
        logger.warning("[frozen_taiex] 無法讀取凍結快照 TAIEX: %s", exc)
        return {"price": 0.0, "change": None, "volume": 0.0, "status": "FROZEN_SNAPSHOT"}


def _compute_overview():
    """計算戰情室總覽（regime + 即時指數 + 成交量）。計算失敗時誠實回傳，不捏造指數。"""
    from api.services.report_health_service import build_report_health

    data_health = build_report_health()
    snap_mode = data_health.get("snapshot_mode") if isinstance(data_health, dict) else None
    is_demo = bool(isinstance(snap_mode, dict) and snap_mode.get("is_demo"))
    demo_as_of = snap_mode.get("as_of_date") if is_demo else None

    try:
        from taiwan_strategy.facade import get_market_regime_info
        if is_demo:
            # 凍結示範快照模式必須離線讀取，嚴禁背景抓 Yahoo 覆寫冷凍的 price_cache/TAIEX.csv
            regime_tuple = get_market_regime_info(as_of_date=demo_as_of, offline=True)
        else:
            regime_tuple = get_market_regime_info()
        regime_name = regime_tuple[0]
        info = regime_tuple[1]
    except Exception as e:
        logger.warning(f"[_compute_overview] 市場狀態感知異常: {e}")
        regime_name = "未知 (UNKNOWN)"
        info = {"current_close": None, "taiex_volume": None}

    live_data = _frozen_taiex_snapshot_quote(demo_as_of) if is_demo else get_live_taiex()
    is_index = info.get("source_symbol") == "TAIEX"
    price = _number(live_data.get("price"))
    observed = price is not None and price > 0
    if observed and not is_demo and is_index and info.get("source_date"):
        observed = str(live_data.get("date") or "") >= str(info["source_date"])[:10]
    if observed:
        source = "FROZEN_SNAPSHOT" if is_demo else "TWSE_MIS"
        quote_date = live_data.get("date")
    else:
        price = _number(info.get("current_close")) if is_index and info.get("source_date") else None
        source = "TAIEX_CLOSE" if price is not None and price > 0 else None
        quote_date = info.get("source_date") if source else None
    change = _number(live_data.get("change")) if observed else None
    # The historical volume series counts shares. Only MIS supplies a monetary amount.
    amount = _number(live_data.get("volume")) if source == "TWSE_MIS" else None
    rows = info.get("source_rows")
    rows = rows if type(rows) is int and rows > 0 else 0
    # A conservative trading fallback is not an observed market regime.
    limit = _number(info.get("exposure_limit"))
    if (rows < 60 or not info.get("source_date") or regime_name not in ("bull", "bear", "caution")
            or limit is None or not 0 <= limit <= 1):
        regime_name = "未知 (UNKNOWN)"
        limit = None
    sma = _number(info.get("sma200")) if is_index and rows >= 200 else None

    return {
        "status": "success",
        "data": {
            "regime": {"regime": regime_name},
            "regime_symbol": info.get("source_symbol"),
            "regime_date": info.get("source_date"),
            "regime_sessions": rows,
            "exposure": round(limit * 100, 1) if limit is not None and 0 <= limit <= 1 else None,
            "twse_close": round(price, 2) if source else None,
            "twse_change": round(change, 2) if change is not None else None,
            "twse_date": quote_date,
            "twse_source": source,
            "twse_status": live_data.get("status", "success") if observed else "DATA_UNAVAILABLE",
            "twse_reason": live_data.get("reason"),
            "sma200": round(sma, 2) if sma is not None and sma > 0 else None,
            "volume_billion": f"{amount:.2f}" if amount is not None and amount > 0 else "N/A",
            # Persisted-report truth, shared with /api/health and the terminal
            # diagnostics. Missing/stale/partial must stay visible here.
            "data_health": data_health,
        }
    }


@router.get("/api/realtime_market")
async def get_realtime_market():
    try:
        from api.services.report_health_service import build_report_health
        dh = build_report_health()
        if isinstance(dh, dict) and (dh.get("snapshot_mode") or {}).get("is_demo"):
            return {
                "status": "ok",
                "data": {
                    "index": None,
                    "change_pct": None,
                    "volume_100m": None,
                    "is_open": False,
                    "timestamp": time.time(),
                    "stale": True,
                },
            }
        from core.realtime_twse import get_realtime_index
        data = await asyncio.to_thread(get_realtime_index)
        if data:
            return {"status": "ok", "data": data}
        else:
            return {
                "status": "ok",
                "data": {
                    "index": None,
                    "change_pct": None,
                    "volume_100m": None,
                    "is_open": False,
                    "timestamp": time.time(),
                    "stale": True
                }
            }
    except Exception as e:
        from api.middleware.security import sanitize_error_detail
        import logging as _lg
        return {
            "status": "ok",
            "data": {
                "index": None,
                "change_pct": None,
                "volume_100m": None,
                "is_open": False,
                "timestamp": time.time(),
                "stale": True
            },
            "error": sanitize_error_detail(_lg.getLogger("twquant.api"), "api/market/live", e)
        }


def _read_or_compute_overview() -> dict:
    """Coalesce cold reads across event loops, including a cancelled first request."""
    # Only worker threads acquire this lock. No event loop blocks on a slow feed.
    from core.data_loader import price_revision
    with _OVERVIEW_LOCK:
        revision = (price_revision("TAIEX"), price_revision("0050"))
        cached = _OVERVIEW_CACHE["data"]
        if (cached is not None and revision == _OVERVIEW_CACHE.get("revision")
                and time.monotonic() - _OVERVIEW_CACHE["ts"] < _OVERVIEW_TTL):
            return cached
        result = _compute_overview()
        _OVERVIEW_CACHE.update(ts=time.monotonic(), data=result, revision=revision)
        return result


@router.get("/api/overview")
async def get_overview():
    # Idle servers and CLI imports must never start a quote poller. Queue waiters
    # on their own event loop before handing work to the shared thread pool.
    async with _get_overview_async_lock():
        return await asyncio.to_thread(_read_or_compute_overview)


@router.get("/api/portfolio/unified")
async def get_unified_portfolio_route(symbols: str | None = None, days: int = 60, cap_pct: float = 40):
    """Unleveraged, read-only risk allocation over matched Taiwan sessions."""
    try:
        from core.cross_asset_orchestrator import get_unified_portfolio_allocation
        from fastapi.responses import JSONResponse
        report = await asyncio.to_thread(get_unified_portfolio_allocation, symbols, days=days, cap_pct=cap_pct)
        return JSONResponse(content=report, headers={"Cache-Control": "no-store"})
    except Exception as e:
        from api.middleware.security import sanitize_error_detail
        import logging as _lg
        return {"status": "error", "message": sanitize_error_detail(_lg.getLogger("twquant.api"), "api/portfolio/unified", e)}


@router.get("/api/market/specs")
async def get_market_specs_route():
    """Return pluggable global MarketSpec registry (TWSE / LSE / US / BINANCE_PERP)."""
    from core.market_spec import list_market_specs
    return {"status": "success", "markets": list_market_specs()}


@router.get("/api/market/friction_quote")
async def get_cross_market_friction_quote(
    market: str = "TWSE",
    price: float = 100.0,
    shares: float = 1000.0,
    side: str = "BUY",
    is_etf: bool = False,
    is_day_trade: bool = False,
    is_futures: bool = False,
    is_maker: bool = False,
    adv_shares: float = 1_000_000.0,
    daily_vol: float = 0.02,
):
    """Evaluate exact statutory friction & market-impact cost across TWSE, LSE (SDRT), US (SEC/FINRA), and Binance Perp."""
    from fastapi import HTTPException
    from core.institutional_friction_engine import TaiwanFrictionEngine

    side_norm = str(side or "").strip().upper()
    if side_norm in ("BUY", "LONG"):
        is_sell = False
    elif side_norm in ("SELL", "SHORT", "SHORT_SELL"):
        is_sell = True
    else:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid side {side!r}. Expected BUY, LONG, SELL, SHORT, or SHORT_SELL.",
        )

    try:
        eng = TaiwanFrictionEngine()
        quote = eng.evaluate_market_order_cost(
            market=market,
            price=price,
            shares=shares,
            is_sell=is_sell,
            adv_shares=adv_shares,
            daily_vol=daily_vol,
            is_etf=is_etf,
            is_day_trade=is_day_trade,
            is_futures=is_futures,
            is_maker=is_maker,
        )
        quote["impact_assumptions"] = {"adv_shares": adv_shares, "daily_vol": daily_vol}
        return {"status": "success", "data": quote}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _taiwan_universe():
    from core.taiwan_board import board

    pair, esb, errors = board.read()
    rows = dict(pair["items"]) if pair else {}
    if esb:
        rows.update(esb["items"])
    return pair, esb, errors, rows


@router.get("/api/market/taiwan")
def taiwan_market():
    """Dated close and emerging-market statistics. Never read the demo or a paper account."""
    from fastapi.responses import JSONResponse
    from core.market_time import market_now
    from core.taiwan_board import offline

    pair, esb, errors, items = _taiwan_universe()
    return JSONResponse({
        "at": market_now().isoformat(timespec="seconds"), "offline": offline(),
        "date": pair and pair["date"], "taiex": pair and pair["taiex"],
        "esb": esb and esb["asof"], "errors": errors, "items": list(items.values()),
    }, headers={"Cache-Control": "no-store"})


@router.get("/api/market/taiwan/trends")
def taiwan_trends(symbols: str):
    """Visible rows only. Never fetch upstream while drawing a sparkline."""
    from fastapi import HTTPException
    from core.taiwan_history import trends

    codes = symbols.split(",")
    if len(codes) > 14 or len(set(codes)) != len(codes):
        raise HTTPException(422, "INVALID_SELECTION")
    pair, _, _, items = _taiwan_universe()
    if any(code not in items for code in codes):
        raise HTTPException(422, "UNKNOWN_INSTRUMENT")
    if not pair:
        return {"date": None, "series": {}}
    current = {code: items[code]["board"] for code in codes}
    return {"date": pair["date"], "series": trends(current, pair["date"])}


@router.get("/api/market/taiwan/tape")
def taiwan_quotes(symbols: str = ""):
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse
    from core.taiwan_tape import PRIORITY, tape

    selected = symbols.split(",") if symbols else []
    if len(selected) > PRIORITY or len(selected) != len(set(selected)):
        raise HTTPException(422, "Invalid priority list")
    pair, esb, _, items = _taiwan_universe()
    if any(c not in items for c in selected):
        raise HTTPException(422, "Unknown instrument")
    revision = (pair and pair["date"], tuple(esb["items"]) if esb else ())
    return JSONResponse(tape.read(items, selected, revision, background=True), headers={"Cache-Control": "no-store"})


def _require_online_workspace(request):
    from fastapi import HTTPException
    from api.auth import is_loopback_host
    from core.taiwan_board import frozen, offline

    if (offline() or frozen() or not request.client or not is_loopback_host(request.client.host)
            or not is_loopback_host(request.url.hostname)
            or request.headers.get("origin", str(request.base_url).rstrip("/")) != str(request.base_url).rstrip("/")
            or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")):
        raise HTTPException(403, "LOCAL_ONLINE_ONLY")


@router.get("/api/market/taiwan/sales")
def taiwan_sales(request: Request, symbol: str):
    """Selected symbol's public sales window, separate from real-time stream counters."""
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse
    from core.taiwan_board import BAD_REPORT
    from core.taiwan_sales import sales

    _require_online_workspace(request)
    _, _, _, items = _taiwan_universe()
    if symbol not in items or items[symbol]["board"] not in ("TSE", "OTC"):
        raise HTTPException(422, "UNKNOWN_OR_UNSUPPORTED_INSTRUMENT")
    try:
        result = sales.read(symbol, items[symbol]["board"])
    except BAD_REPORT as exc:
        if str(exc) == "SALES_COOLDOWN":
            raise HTTPException(429, "SALES_COOLDOWN", headers={"Retry-After": "5"}) from exc
        raise HTTPException(503, "SALES_UNAVAILABLE") from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/api/market/taiwan/stream")
def taiwan_stream(request: Request, symbols: str = "", focus: str = ""):
    """Same-origin local stream. Public quotes and licensed trade prints use distinct events."""
    from fastapi import HTTPException
    from fastapi.responses import StreamingResponse
    from core.taiwan_stream import events
    from core.taiwan_tape import PRIORITY, tape

    _require_online_workspace(request)
    priority = symbols.split(",") if symbols else []
    if len(priority) > PRIORITY or len(set(priority)) != len(priority):
        raise HTTPException(422, "INVALID_PRIORITY")
    pair, esb, _, items = _taiwan_universe()
    if (focus and focus not in items) or any(c not in items for c in priority):
        raise HTTPException(422, "UNKNOWN_INSTRUMENT")
    revision = (pair and pair["date"], tuple(esb["items"]) if esb else ())
    return StreamingResponse(
        events(request, items, priority, revision, tape, focus or None),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/api/market/taiwan/history")
def taiwan_history(symbol: str, limit: int = 21, request: Request = None):
    from fastapi import HTTPException
    from core.taiwan_history import history

    pair, _, _, items = _taiwan_universe()
    if symbol not in items:
        raise HTTPException(404, "Unknown instrument")
    if not 1 <= limit <= 250:
        raise HTTPException(422, "History range must be 1–250")
    if not pair:
        return {"bars": [], "verified": 0, "status": "NO_DAILY_PAIR"}
    from core.broker_branch_pipeline import ranking_history

    row = items[symbol]
    result = history(symbol, row["board"], pair["date"], limit, name=row["name"], background=True)
    window = {bar["date"] for bar in result["bars"]}
    if row["board"] != "ESB":
        result["rankings"] = [
            entry for entry in ranking_history(symbol, pair["date"], limit=limit) if entry["date"] in window
        ]
    if request is not None and request.client:
        from api.auth import is_loopback_host
        from core.taiwan_branches import share_history
        from core.taiwan_branch_archive import reports

        if is_loopback_host(request.client.host) and is_loopback_host(request.url.hostname):
            result["shareReports"] = [
                entry for entry in share_history(symbol, row["board"], pair["date"], limit=limit) if entry["date"] in window
            ]
            if row["board"] != "ESB":
                occupied = {v["date"] for v in result["rankings"] + result["shareReports"]}
                result["archivedBranches"] = reports(symbol, result, occupied)
            prior = {b["date"] for b in result.get("previous", []) if b["board"] == "ESB"}
            if prior and row["board"] != "ESB":
                result["previousShareReports"] = [
                    entry for entry in share_history(symbol, "ESB", pair["date"], limit=limit) if entry["date"] in prior
                ]
    return result


@router.get("/api/market/taiwan/statements")
def taiwan_statements(symbol: str):
    from fastapi import HTTPException
    from core.taiwan_statements import issuer

    _, _, _, items = _taiwan_universe()
    if symbol not in items:
        raise HTTPException(404, "Unknown instrument")
    row = items[symbol]
    if row["kind"] != "STOCK":
        return {"code": symbol, "status": "NOT_APPLICABLE", "reports": [], "monthly": None}
    return issuer(symbol, row["board"], row["name"])


@router.get("/api/market/taiwan/coverage")
def taiwan_coverage():
    from fastapi.responses import JSONResponse
    from core.taiwan_coverage import coverage

    return JSONResponse(coverage(), headers={"Cache-Control": "no-store"})


@router.get("/api/market/taiwan/downloads")
def taiwan_downloads():
    from fastapi.responses import JSONResponse
    from core.taiwan_board import frozen
    from core.taiwan_coverage import downloads

    return JSONResponse({"status": "idle"} if frozen() else downloads.read(), headers={"Cache-Control": "no-store"})


@router.post("/api/market/taiwan/downloads/{action}", status_code=202)
def taiwan_download(action: str, request: Request, symbol: str = ""):
    from fastapi import HTTPException
    from api.auth import is_loopback_host
    from core.taiwan_board import offline
    from core.taiwan_coverage import JOBS, downloads

    # Fixed, local jobs only. Browser requests must originate from this very workspace.
    if (offline() or not request.client or not is_loopback_host(request.client.host)
            or not is_loopback_host(request.url.hostname)
            or request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
            or request.headers.get("x-requested-with") != "QuantOS"):
        raise HTTPException(403, "LOCAL_ONLINE_ONLY")
    if action == "stop":
        return downloads.stop()
    if action not in JOBS:
        raise HTTPException(422, "UNKNOWN_JOB")
    try:
        if action in ("branches", "branch-symbol-year"):
            _, _, _, rows = _taiwan_universe()
            if symbol not in rows or (action == "branches" and rows[symbol]["board"] not in ("TSE", "OTC")):
                raise HTTPException(422, "INVALID_RANKING_SYMBOL")
            return downloads.start(action, symbol)
        return downloads.start(action)
    except RuntimeError as exc:
        raise HTTPException(409, "BUSY") from exc

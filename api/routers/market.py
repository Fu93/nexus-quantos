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
from fastapi import APIRouter

logger = logging.getLogger("twquant.api.market")
router = APIRouter(tags=["market"])

_OVERVIEW_CACHE: dict = {"ts": 0.0, "data": None}
_OVERVIEW_LOCK = threading.Lock()
_OVERVIEW_ASYNC_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_OVERVIEW_BG_STARTED = threading.Event()
_OVERVIEW_TTL = 60
_OVERVIEW_BG_SEC = 15


def _get_overview_async_lock() -> asyncio.Lock:
    """為當前執行中的 event loop 取得專屬 asyncio.Lock（避免跨執行緒死鎖）。"""
    loop = asyncio.get_running_loop()
    lock = _OVERVIEW_ASYNC_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _OVERVIEW_ASYNC_LOCKS[loop] = lock
    return lock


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
        if res and res.get("index", 0) > 0:
            return {
                "price": float(res.get("index", 0.0)),
                "change": float(res.get("change_pct", 0.0)),
                "volume": float(res.get("volume_100m", 0.0)),
                "status": "success",
            }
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
        last_close = float(df.iloc[-1]["close"])
        chg = None
        if len(df) >= 2:
            prev_close = float(df.iloc[-2]["close"])
            if prev_close > 0:
                chg = round((last_close - prev_close) / prev_close * 100.0, 2)
        return {
            "price": round(last_close, 2),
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

    _vol = info.get("taiex_volume")
    if _vol is not None and float(_vol) > 0:
        volume_billion = f"{float(_vol) / 1e8:.1f}"
    else:
        volume_billion = "N/A"

    live_data = _frozen_taiex_snapshot_quote(demo_as_of) if is_demo else get_live_taiex()
    has_live = bool(live_data.get("price") and live_data["price"] > 0)
    twse_close = round(live_data["price"] if has_live else (info.get("current_close") or 0.0), 2)
    # 沒有即時報價就沒有漲跌幅：舊碼填 0.0，前端顯示「+0%」。
    twse_change = round(float(live_data["change"]), 2) if has_live and live_data.get("change") is not None else None
    if live_data.get("volume") and live_data["volume"] > 0:
        volume_billion = f"{live_data['volume']:.1f}"

    return {
        "status": "success",
        "data": {
            "regime": {"regime": regime_name},
            "exposure": round(info.get("exposure_limit", 1.0) * 100, 1),
            "twse_close": twse_close,
            "twse_change": twse_change,
            "twse_status": live_data.get("status", "success"),
            "twse_reason": live_data.get("reason"),
            "sma200": round(info.get("sma200", 0), 2),
            "volume_billion": volume_billion,
            # Persisted-report truth, shared with /api/health and the terminal
            # diagnostics. Missing/stale/partial must stay visible here.
            "data_health": data_health,
        }
    }


def _overview_refresh():
    while True:
        try:
            result = _compute_overview()
            with _OVERVIEW_LOCK:
                _OVERVIEW_CACHE["ts"] = time.time()
                _OVERVIEW_CACHE["data"] = result
        except Exception as exc:
            # 背景更新器：不能讓例外殺掉執行緒，但也不要默默停在舊快取上。
            # 舊碼是裸 pass，於是「總覽已經十分鐘沒更新」在日誌裡完全看不出來。
            logger.warning(
                "[overview_refresh] 總覽更新失敗，保留上次快取 (ts=%s): %s: %s",
                _OVERVIEW_CACHE.get("ts"), type(exc).__name__, exc,
            )
        time.sleep(_OVERVIEW_BG_SEC)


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


@router.get("/api/overview")
async def get_overview():
    _now = time.time()
    with _OVERVIEW_LOCK:
        if _OVERVIEW_CACHE["data"] is not None and (_now - _OVERVIEW_CACHE["ts"]) < _OVERVIEW_TTL:
            return _OVERVIEW_CACHE["data"]
    # 使用 asyncio.Lock 防護併發冷啟動，絕不跨越 await 持有同步 threading.Lock
    async with _get_overview_async_lock():
        with _OVERVIEW_LOCK:
            if _OVERVIEW_CACHE["data"] is not None and (time.time() - _OVERVIEW_CACHE["ts"]) < _OVERVIEW_TTL:
                return _OVERVIEW_CACHE["data"]
        result = await asyncio.to_thread(_compute_overview)
        with _OVERVIEW_LOCK:
            _OVERVIEW_CACHE["ts"] = time.time()
            _OVERVIEW_CACHE["data"] = result
    return result


if not _OVERVIEW_BG_STARTED.is_set():
    _OVERVIEW_BG_STARTED.set()
    threading.Thread(target=_overview_refresh, daemon=True, name="overview-refresh").start()


@router.get("/api/portfolio/unified")
async def get_unified_portfolio_route():
    try:
        from core.cross_asset_orchestrator import get_unified_portfolio_allocation
        return await asyncio.to_thread(get_unified_portfolio_allocation)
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

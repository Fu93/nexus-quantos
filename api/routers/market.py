# -*- coding: utf-8 -*-
"""
api/routers/market.py
Market overview, TAIEX realtime index, unified portfolio, and VIP cockpit summary endpoints.
Zero-emoji compliant.
"""
import time
import asyncio
import threading
import logging
from fastapi import APIRouter

logger = logging.getLogger("twquant.api.market")
router = APIRouter(tags=["market"])

_OVERVIEW_CACHE: dict = {"ts": 0.0, "data": None}
_OVERVIEW_LOCK = threading.Lock()
_OVERVIEW_BG_STARTED = threading.Event()
_OVERVIEW_TTL = 60
_OVERVIEW_BG_SEC = 15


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


def _compute_overview():
    """計算戰情室總覽（regime + 即時指數 + 成交量）。計算失敗時誠實回傳，不捏造指數。"""
    from api.services.report_health_service import build_report_health

    try:
        from taiwan_strategy.facade import get_market_regime_info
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

    live_data = get_live_taiex()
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
            "data_health": build_report_health(),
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
            "error": str(e)
        }


@router.get("/api/overview")
async def get_overview():
    _now = time.time()
    if _OVERVIEW_CACHE["data"] is not None and (_now - _OVERVIEW_CACHE["ts"]) < _OVERVIEW_TTL:
        return _OVERVIEW_CACHE["data"]
    with _OVERVIEW_LOCK:
        if _OVERVIEW_CACHE["data"] is not None and (time.time() - _OVERVIEW_CACHE["ts"]) < _OVERVIEW_TTL:
            return _OVERVIEW_CACHE["data"]
        result = await asyncio.to_thread(_compute_overview)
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
        return {"status": "error", "message": str(e)}


@router.get("/api/vip/summary")
async def get_vip_summary():
    try:
        from core.cross_asset_orchestrator import get_unified_portfolio_allocation
        alloc_data = await asyncio.to_thread(get_unified_portfolio_allocation)
        summary = alloc_data.get("summary", {}) or {}
        allocs = alloc_data.get("allocations", []) or []
        return {
            "status": "success",
            "data": {
                "aum": alloc_data.get("total_market_value_twd"),
                "monthly_alpha": summary.get("expected_annual_return_pct"),
                "crypto_pairs_monitored": sum(1 for a in allocs if a.get("asset_class") == "CRYPTO_PERP") or None,
                "tw_winrate": None,
                "cvar_95": summary.get("cvar_95_daily_pct"),
                "allocations": allocs
            }
        }
    except Exception as e:
        return {
            "status": "error",
            "data": {
                "aum": None,
                "monthly_alpha": None,
                "crypto_pairs_monitored": None,
                "tw_winrate": None,
                "cvar_95": None,
                "allocations": []
            },
            "error": str(e)
        }

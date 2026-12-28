# -*- coding: utf-8 -*-
"""
api/routers/charts.py
Terminal charts, structured candlestick data, AVWAP, footprint, and liquidity heatmaps.
Zero-emoji compliant.
"""
import json
import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, HTTPException, Depends, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from api.dependencies import (
    EventBroadcaster,
    get_event_bus,
    ProcessTaskManager,
    get_task_manager,
)
from api.middleware.security import sanitize_error_detail
from api.services.terminal_symbol_guard import (
    data_unavailable_payload,
    require_supplied_symbol,
    require_terminal_symbol,
    require_terminal_symbol_from_path,
    resolve_terminal_alias,
    resolve_terminal_symbol,
)

logger = logging.getLogger("twquant.api")
# 2026-10-20 (fail-closed class): 圖表/足跡/熱圖路由同樣以 router 層閘門覆蓋 {code}。
router = APIRouter(tags=["charts"], dependencies=[Depends(require_terminal_symbol_from_path)])
REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class AvwapRequest(BaseModel):
    code: str
    anchor_date: Optional[str] = None
    anchor_type: Optional[str] = None
    model_config = {"extra": "forbid"}


@router.post("/api/terminal/rebuild")
def rebuild_terminal_route(
    tm: ProcessTaskManager = Depends(get_task_manager),
    bus: EventBroadcaster = Depends(get_event_bus)
):
    """手動觸發重新編譯決策終端 HTML。"""
    cooldown_msg = tm.check_cooldown("terminal_rebuild")
    if cooldown_msg:
        return {"status": "error", "message": cooldown_msg}
    try:
        from tools.build_decision_dashboard import main as build_main
        if not build_main():
            return {"status": "DATA_UNAVAILABLE", "message": "沒有可用的掃描名單。"}
        reports_dir = REPO_ROOT / "reports"
        dashboard_file = reports_dir / "decision_dashboard.html"
        if dashboard_file.exists():
            bus.broadcast("terminal_updated", {"time": datetime.now().isoformat(), "source": "rebuild"})
            return {"status": "success", "message": "決策終端已成功重新編譯", "file": str(dashboard_file)}
        return {"status": "error", "message": "編譯完成但未找到輸出檔案"}
    except Exception as e:
        return {"status": "error", "message": sanitize_error_detail(logger, "api/terminal/rebuild", e)}


def _load_terminal_data():
    from core.card_publication import terminal_cards

    return terminal_cards(REPO_ROOT / "reports")


@router.get("/api/terminal/data")
async def get_terminal_data_route():
    """提供精簡 JSON 決策卡資料 (<150KB)，避免 6.6MB HTML 龐大傳輸。"""
    data = await asyncio.to_thread(_load_terminal_data)
    return JSONResponse(content=data)


def _chart_is_valid(path: Path, dark: bool) -> bool:
    """檢查快取圖檔存在且底色符合主題。

    2026-10-20 (靜默失效 BUILD): 舊碼把驗證包在 `except Exception: pass` 裡，
    於是「PIL 解不開這個檔」被當成「驗證通過」
    (is_valid 先設 True) —— 壞掉的 PNG 會以 200 配 broken image 送到終端。
    現在：解不開一律視為無效（重新生成），只有「PIL 根本不存在」才放行，
    因為那時我們沒有驗證能力，不該讓所有圖表變成 404。
    """
    try:
        from PIL import Image
    except ImportError:
        logger.debug("[chart] 無 Pillow，跳過 %s 的主題底色驗證", path.name)
        return True
    try:
        with Image.open(path) as im:
            pix = im.getpixel((10, 10))
    except Exception as exc:
        logger.warning(
            "[chart] 快取圖檔無法解碼，視為無效 (%s): %s", path.name, exc
        )
        return False
    if not dark and (pix[0] < 100 and pix[1] < 100 and pix[2] < 100):
        return False
    if dark and (pix[0] > 200 and pix[1] > 200 and pix[2] > 200):
        return False
    return True


def _chart_pair(code, dark=False, days=120, refresh=False, lang="zh-TW", generation=None):
    """Serve either a specific publication or a validated pair for this request."""
    try:
        from api.services.chart_publication import ChartCache
        from core.chart_engine import InstitutionalChartEngine, _CHART_RENDER_LOCK

        cache = ChartCache(REPO_ROOT, code, days, dark, lang)
        if generation is not None:
            return cache.lookup(generation) if not refresh else None
        if not refresh:
            hit = cache.lookup()
            if hit:
                return hit
        with _CHART_RENDER_LOCK:
            # A parallel PNG or HTML request may have completed while we waited.
            return (None if refresh else cache.lookup()) or cache.render(InstitutionalChartEngine, _chart_is_valid)
    except Exception as exc:
        logger.warning("[chart] Cannot publish %s (%s days, %s): %s", code, days, lang, exc)
        return None


def _find_or_generate_chart(code_str, dark=False, days=120, refresh=False, lang="zh-TW"):
    """Compatibility for callers that need only the raster file."""
    pair = _chart_pair(code_str, dark, max(30, min(500, int(days or 120))), refresh, lang)
    return pair.png if pair else None


def _inspect_chart(png_path: Path) -> tuple:
    try:
        from PIL import Image

        with Image.open(png_path) as im:
            info = json.loads(im.info.get("QuantOS", "{}"))
            return int(im.size[0]), int(im.size[1]), info
    except Exception as exc:
        logger.debug("[chart] 無法讀取 %s 尺寸: %s", png_path.name, exc)
        return None, None, {}


@router.get("/api/terminal/chart/{code}")
async def get_terminal_chart_route(
    code: str,
    dark: bool = False,
    days: int = 120,
    refresh: bool = False,
    format: str = "png",
    lang: str = "zh-TW",
    generation: Optional[str] = None,
):
    """提供標的雙軌量化生圖服務：
    - `format=png` (預設): 串流 2K High-DPI 三面板量化實體圖 (`image/png`)
    - `format=html`: 串流 100% 離線自包含 TradingView v5.2 互動式量化交易儀表板 (`text/html`)
    - `format=meta`: 按需生成並回傳解析度、檔案大小、生成時間與雙軌端點資訊；若無真實行情則回傳 `DATA_UNAVAILABLE`
    - `lang`: 支援 `zh-TW`（預設）與 `en`（International English）
    """
    code_str = str(code).strip()
    unsupported = _unsupported_chart_currency(code_str)
    if unsupported is not None:
        if format.strip().lower() == "meta":
            return unsupported
        raise HTTPException(status_code=409, detail="UNSUPPORTED_QUOTE_CURRENCY")
    alias = resolve_terminal_alias(code_str)
    target = alias.code if alias is not None else code_str
    clamped_days = max(30, min(500, int(days or 120)))
    fmt = str(format or "png").strip().lower()
    is_en = str(lang or "zh-TW").strip().lower().startswith("en")
    norm_lang = "en" if is_en else "zh-TW"
    if fmt not in {"html", "meta", "png"}:
        raise HTTPException(status_code=400, detail="Unknown chart format")
    if refresh and generation is not None:
        raise HTTPException(status_code=400, detail="Refresh needs a new publication")
    pair = await asyncio.to_thread(_chart_pair, target, dark, clamped_days, refresh, norm_lang, generation)
    if generation is not None and pair is None:
        raise HTTPException(status_code=404, detail="Chart publication unavailable")
    if fmt == "html":
        if pair:
            return FileResponse(
                pair.html,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "private, max-age=300" if generation else "no-cache"},
            )
        raise HTTPException(status_code=404, detail=f"Interactive chart for {code} unavailable (no market data)")

    chart_path = pair.png if pair else None
    if fmt == "meta":
        if not chart_path or not chart_path.exists():
            return JSONResponse(
                content={
                    "status": "DATA_UNAVAILABLE",
                    "available": False,
                    "code": target,
                    "days": clamped_days,
                    "dark": bool(dark),
                    "reason": "NO_MARKET_DATA_FOR_CHART",
                }
            )
        html_path = pair.html
        w, h, observations = await asyncio.to_thread(_inspect_chart, chart_path)
        from core.market_time import market_now
        mtime_iso = datetime.fromtimestamp(chart_path.stat().st_mtime, tz=market_now().tzinfo).isoformat(timespec="seconds")
        dark_q = "true" if dark else "false"
        return JSONResponse(
            content={
                "status": "OK",
                "available": True,
                "code": target,
                "days": clamped_days,
                "dark": bool(dark),
                "lang": norm_lang,
                "width": w,
                "height": h,
                "png_filename": chart_path.name,
                "png_size_bytes": int(chart_path.stat().st_size),
                "html_available": bool(html_path.exists()),
                "html_size_bytes": int(html_path.stat().st_size) if html_path.exists() else 0,
                "generated_at": mtime_iso,
                "generation": pair.generation,
                "investor_flows": observations.get("investor_flows"),
                "volume_line": observations.get("volume_line"),
                "subject": observations.get("subject"),
                "unit": observations.get("unit"),
                "volume_profile": observations.get("volume_profile"),
                "anchor": observations.get("anchor"),
                "data_date": observations.get("data_date"),
                "bars": observations.get("bars"),
                "comparison": observations.get("comparison"),
                "trade_plan": observations.get("trade_plan"),
                "png_url": f"/api/terminal/chart/{target}?days={clamped_days}&dark={dark_q}&lang={norm_lang}&format=png&generation={pair.generation}",
                "html_url": f"/api/terminal/chart/{target}?days={clamped_days}&dark={dark_q}&lang={norm_lang}&format=html&generation={pair.generation}",
            }
        )

    if chart_path and chart_path.is_file():
        cache_hdr = "private, max-age=300" if generation else "no-cache"
        return FileResponse(chart_path, media_type="image/png", headers={"Cache-Control": cache_hdr})
    raise HTTPException(status_code=404, detail=f"Chart for {code} not found")


def _unsupported_chart_currency(code, *, coverage=False):
    from core.trading_constants import is_foreign_currency_etf

    sec = resolve_terminal_symbol(code)
    if not sec or not is_foreign_currency_etf(sec.code):
        return None
    result = data_unavailable_payload(
        sec.code, context="chart", reason="UNSUPPORTED_QUOTE_CURRENCY",
        missing=["currency_support"], detail="外幣 ETF 使用不同計價幣別及交易單位，無法套用台幣行情。",
    )
    if coverage:
        result["coverage"] = _chart_coverage(code)
    return JSONResponse(content=result)


def _chart_coverage(code):
    """Offer only recovery actions that apply to this security and workspace."""
    from core.chart_data_service import MIN_CHART_BARS
    from core.data_router import _offline
    from core.paths import FROZEN_DEMO
    from core.stock_history import supports_history

    sec = require_terminal_symbol(code, context="chart")
    supplied = code.strip().upper()
    if supplied.endswith((".TW", ".TWO")) and supplied != sec.code + sec.board:
        raise HTTPException(status_code=409, detail="SYMBOL_BOARD_MISMATCH")
    source = None
    if sec.kind == "INDEX" and sec.code == "TWII":
        source = "index"
    elif supports_history(sec):
        source = "history"
    return {
        "code": sec.code, "kind": sec.kind, "board": ".index" if sec.kind == "INDEX" else sec.board,
        "minimum_bars": MIN_CHART_BARS,
        "offline": _offline(), "frozen": FROZEN_DEMO, "import_type": None if FROZEN_DEMO else source,
    }


@router.get("/api/terminal/chart_data/{code}")
def get_terminal_chart_data_route(
    code: str, days: int = 260, include_plan: bool = True, coverage: bool = False,
):
    """提供標的高精度結構化量化圖表資料封包 (含日/週K、指標、SMC缺口、AVWAP軌道、執行計畫)"""
    try:
        from core.chart_data_service import ChartDataService
        unsupported = _unsupported_chart_currency(code, coverage=coverage and not include_plan)
        if unsupported is not None:
            return unsupported
        alias = resolve_terminal_alias(code)
        target = alias.code if alias is not None else code
        data = ChartDataService.get_symbol_chart_data(target, days=days, include_plan=include_plan)
        if not data and coverage and not include_plan and target == code:
            from core.taiwan_history import indexed_kline

            prices = indexed_kline(code)
            if prices:
                data = ChartDataService.from_kline(code, prices, days=max(1, min(500, days)), include_plan=False)
                if data:
                    data["basis"] = "MARKET_REPORTS"
        if not data and not include_plan and target == code:
            # Imported market reports can be sparse and do not store the exchange.
            # Serve them as independent records, never as signal or order inputs.
            from core.exchange_quotes import continuous_tail, session_quotes
            records = session_quotes(code, limit=max(1, min(500, days)))
            if records:
                return JSONResponse(content={
                    "code": code, "status": "PARTIAL", "basis": "SESSION_QUOTES",
                    **({"coverage": _chart_coverage(code)} if coverage else {}),
                    "data_date": records[-1][0], "current_price": records[-1][4],
                    "price_unit": "TWD", "volume_unit": "shares",
                    "contiguous_count": len(continuous_tail(records)), "observations": [
                        dict(zip(("time", "open", "high", "low", "close", "volume"), row, strict=True))
                        for row in records
                    ],
                })
        if not data and coverage and not include_plan:
            details = _chart_coverage(target)
            return JSONResponse(content={
                **data_unavailable_payload(
                    details["code"], context="chart", reason="PRICE_HISTORY_UNAVAILABLE",
                    missing=["verified_daily_bars"], detail="標的已識別，尚無足夠且可核對的成交日線。",
                ),
                "coverage": details,
            })
        if not data:
            raise HTTPException(status_code=404, detail=f"標的 {code} 查無量化圖表資料")
        return JSONResponse(content=data)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/chart_data] 處理失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/charts", e))


@router.post("/api/terminal/calc_avwap")
def post_calc_avwap_route(req: AvwapRequest):
    """前端點選任意日期時，動態生根計算該錨點之 AVWAP 軌道與價值區剖面

    Fail-closed: body 內的 code 也必須是主檔內的證券 (此路由無 {code} 路徑參數，
    router 層閘門看不到它)。
    """
    sec = require_supplied_symbol(req.code, context="chart/avwap", field="code")
    try:
        from core.chart_data_service import ChartDataService
        res = ChartDataService.calculate_dynamic_avwap(sec.code, req.anchor_date, req.anchor_type)
        if res.get("reason") in {"INVALID_ANCHOR_DATE", "INVALID_ANCHOR_TYPE", "CONFLICTING_ANCHOR"}:
            return JSONResponse(content=res, status_code=422)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/calc_avwap] 計算失敗 {req.code} @ {req.anchor_date}: {e}", exc_info=True)
        return JSONResponse(
            content={"status": "error", "message": sanitize_error_detail(logger, "api/charts", e)},
            status_code=500,
        )


@router.get("/api/terminal/footprint/{code}")
def get_terminal_footprint_route(
    code: str,
    bars: Annotated[int, Query(ge=1, le=60)] = 15,
    imbalance_ratio: Annotated[float, Query(gt=0, allow_inf_nan=False, deprecated=True)] = 3.0,
):
    """Daily ranges, close locations and estimated volume. No bid/ask attribution."""
    from core.chart_observations import daily_chart_window
    from core.footprint_engine import FootprintClusterEngine

    target = code.strip().upper().removesuffix(".TWO").removesuffix(".TW")
    try:
        candles = daily_chart_window(target, bars)
    except (ValueError, TypeError, OverflowError, AttributeError):
        return JSONResponse(content={
            "status": "DATA_UNAVAILABLE", "reason": "INVALID_TRADED_BARS", "code": target,
            "synthetic": True, "order_flow_available": False, "footprint_bars": [],
        })
    engine = FootprintClusterEngine(imbalance_ratio=imbalance_ratio)
    return JSONResponse(content=engine.generate_footprint_series(target, candles, num_bars=bars))


@router.get("/api/terminal/liquidity_heatmap/{code}")
def get_terminal_liquidity_heatmap_route(
    code: str,
    time_steps: Annotated[int, Query(ge=1, le=500)] = 50,
    price_range_pct: Annotated[Optional[float], Query(gt=0, lt=1)] = None,
):
    """Estimated volume by day and price. The optional band is a fraction of the last close."""
    from core.liquidity_heatmap_engine import LiquidityHeatmapEngine

    data = LiquidityHeatmapEngine().generate_liquidity_heatmap(code, time_steps, price_range_pct)
    if data["status"] != "success":
        return JSONResponse(content=data)
    return JSONResponse(content={"status": "success", "data": data})


@router.get("/api/terminal/orderflow/{code}")
def get_terminal_orderflow_route(code: str):
    """Observed trades, estimated direction coverage and classified CVD."""
    try:
        from core.market_streamer import get_order_book
        clean_code = code.strip().upper().removesuffix(".TWO").removesuffix(".TW")
        snap = get_order_book(clean_code).order_flow.get_order_flow_snapshot()
        if (snap.get("symbol") != clean_code or snap.get("status") != "success"
                or not snap.get("tick_count")):
            return JSONResponse(content={
                "status": "DATA_UNAVAILABLE", "reason": "NO_TICK_DATA",
                "code": clean_code, "order_flow": None,
            })
        return JSONResponse(content={"status": "success", "code": clean_code, "order_flow": snap})
    except Exception as e:
        logger.error(f"[api/terminal/orderflow] 訂單流查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/charts", e))


# -*- coding: utf-8 -*-
"""
api/routers/charts.py
Terminal charts, structured candlestick data, AVWAP, footprint, and liquidity heatmaps.
Zero-emoji compliant.
"""
import os
import re
import json
import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from api.dependencies import (
    EventBroadcaster,
    get_event_bus,
    ProcessTaskManager,
    get_task_manager,
)
from api.middleware.security import sanitize_error_detail
from core.db_helper import db_session
from api.services.terminal_symbol_guard import (
    require_supplied_symbol,
    require_terminal_symbol_from_path,
    resolve_terminal_alias,
)

logger = logging.getLogger("twquant.api")
# 2026-10-20 (fail-closed class): 圖表/足跡/熱圖路由同樣以 router 層閘門覆蓋 {code}。
router = APIRouter(tags=["charts"], dependencies=[Depends(require_terminal_symbol_from_path)])
REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class AvwapRequest(BaseModel):
    code: str
    anchor_date: Optional[str] = None
    anchor_type: Optional[str] = "YTD"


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
        build_main()
        reports_dir = REPO_ROOT / "reports"
        dashboard_file = reports_dir / "decision_dashboard.html"
        if dashboard_file.exists():
            bus.broadcast("terminal_updated", {"time": datetime.now().isoformat(), "source": "rebuild"})
            return {"status": "success", "message": "決策終端已成功重新編譯", "file": str(dashboard_file)}
        return {"status": "error", "message": "編譯完成但未找到輸出檔案"}
    except Exception as e:
        return {"status": "error", "message": sanitize_error_detail(logger, "api/terminal/rebuild", e)}


def _load_terminal_data():
    """讀取決策卡 JSON。

    2026-10-20 (靜默失效 BUILD): 兩層 `except Exception: pass` 讓「檔案壞掉」與
    「今天還沒產生卡片」在 API 上都表現為 `[]` —— 終端顯示空表格，沒有人知道
    是解析失敗還是沒有資料。現在逐層記錄檔名與原因；回傳形狀不變（前端契約）。
    """
    reports_dir = REPO_ROOT / "reports"
    enriched_file = reports_dir / "latest_enriched_cards.json"
    if enriched_file.exists():
        try:
            with open(enriched_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.warning(
                "[terminal_data] 讀取 %s 失敗 (%s: %s)，退回 raw cards",
                enriched_file.name, type(exc).__name__, exc,
            )
    raw_file = reports_dir / "latest_cards.json"
    if raw_file.exists():
        try:
            with open(raw_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.warning(
                "[terminal_data] 讀取 %s 失敗 (%s: %s)，回傳空卡表",
                raw_file.name, type(exc).__name__, exc,
            )
    else:
        logger.info("[terminal_data] 尚無 %s", raw_file.name)
    return []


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


def _find_or_generate_chart(
    code_str: str,
    dark: bool = False,
    days: int = 120,
    refresh: bool = False,
    lang: str = "zh-TW",
) -> Optional[Path]:
    """查找或即時渲染標的 2K 高解析度量化交易圖 (同時同步產出離線互動 HTML5 儀表板)。

    支援 `lang="en"` 與 `lang="zh-TW"` 獨立快取鍵。
    """
    clamped_days = max(30, min(500, int(days or 120)))
    is_en = str(lang or "zh-TW").strip().lower().startswith("en")
    lang_tag = "_en" if is_en else ""
    suffix = f"{lang_tag}_quant_dark.png" if dark else f"{lang_tag}_quant.png"
    charts_dir = REPO_ROOT / "reports" / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)

    if not refresh:
        best_file = None
        best_date = ""
        pat_days = re.compile(rf"^{re.escape(code_str)}_(\d{{8}})_{clamped_days}d{re.escape(suffix)}$")
        for fname in os.listdir(charts_dir):
            m = pat_days.match(fname)
            if m:
                d_str = m.group(1)
                if d_str > best_date:
                    best_date = d_str
                    best_file = fname

        if best_file:
            cand_p = charts_dir / best_file
            if _chart_is_valid(cand_p, dark):
                return cand_p

        if clamped_days in (90, 120) and not is_en:
            legacy_best = None
            legacy_date = ""
            pat_legacy = re.compile(rf"^{re.escape(code_str)}_(\d{{8}}){re.escape(suffix)}$")
            for fname in os.listdir(charts_dir):
                m = pat_legacy.match(fname)
                if m and m.group(1) > legacy_date:
                    legacy_date = m.group(1)
                    legacy_best = fname
            if legacy_best:
                cand_legacy = charts_dir / legacy_best
                if _chart_is_valid(cand_legacy, dark):
                    return cand_legacy

    try:
        from core.chart_engine import InstitutionalChartEngine, _CHART_RENDER_LOCK

        today_ymd = datetime.now().strftime("%Y%m%d")
        out_fname = f"{code_str}_{today_ymd}_{clamped_days}d{suffix}"
        html_fname = f"{code_str}_{today_ymd}_{clamped_days}d{lang_tag}_interactive.html"
        with _CHART_RENDER_LOCK:
            engine = InstitutionalChartEngine(output_dir=str(charts_dir))
            gen_path = engine.generate_chart(
                code_str,
                days=clamped_days,
                dark=dark,
                lang="en" if is_en else "zh-TW",
                output_filename=out_fname,
                html_filename=html_fname,
            )
        _prune_chart_cache(charts_dir, max_files=80)
        if gen_path and os.path.exists(gen_path):
            return Path(gen_path)
        logger.warning("[chart] 生成 %s 回傳空路徑（days=%s, dark=%s, lang=%s）", code_str, clamped_days, dark, lang)
    except Exception as exc:
        logger.warning("[chart] 生成 %s 失敗 (%s: %s)", code_str, type(exc).__name__, exc)

    return None


def _prune_chart_cache(charts_dir: Path, max_files: int = 80) -> None:
    """保留最近使用的圖表快取，防止 reports/charts 無限膨脹。"""
    try:
        files = [p for p in charts_dir.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".html")]
        if len(files) <= max_files:
            return
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old_p in files[max_files:]:
            try:
                old_p.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _find_or_generate_interactive_html(
    code_str: str,
    days: int = 120,
    dark: bool = True,
    refresh: bool = False,
    lang: str = "zh-TW",
) -> Optional[Path]:
    """確保當日 `{code}_{ymd}_{days}d[_en]_interactive.html` 離線互動圖表已按指定樣本窗與語系生成。"""
    clamped_days = max(30, min(500, int(days or 120)))
    is_en = str(lang or "zh-TW").strip().lower().startswith("en")
    lang_tag = "_en" if is_en else ""
    charts_dir = REPO_ROOT / "reports" / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    today_ymd = datetime.now().strftime("%Y%m%d")
    html_path = charts_dir / f"{code_str}_{today_ymd}_{clamped_days}d{lang_tag}_interactive.html"
    if not refresh and html_path.exists() and html_path.stat().st_size > 512:
        return html_path
    _find_or_generate_chart(code_str, dark=dark, days=clamped_days, refresh=True, lang=lang)
    if html_path.exists() and html_path.stat().st_size > 512:
        return html_path
    return None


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
):
    """提供標的雙軌量化生圖服務：
    - `format=png` (預設): 串流 2K High-DPI 三面板量化實體圖 (`image/png`)
    - `format=html`: 串流 100% 離線自包含 TradingView v5.2 互動式量化交易儀表板 (`text/html`)
    - `format=meta`: 按需生成並回傳解析度、檔案大小、生成時間與雙軌端點資訊；若無真實行情則回傳 `DATA_UNAVAILABLE`
    - `lang`: 支援 `zh-TW`（預設）與 `en`（International English）
    """
    code_str = str(code).strip()
    alias = resolve_terminal_alias(code_str)
    target = alias.code if alias is not None else code_str
    clamped_days = max(30, min(500, int(days or 120)))
    fmt = str(format or "png").strip().lower()
    is_en = str(lang or "zh-TW").strip().lower().startswith("en")
    norm_lang = "en" if is_en else "zh-TW"
    lang_tag = "_en" if is_en else ""

    if fmt == "html":
        html_path = await asyncio.to_thread(
            _find_or_generate_interactive_html, target, clamped_days, dark, refresh, norm_lang
        )
        if html_path and html_path.exists():
            return FileResponse(
                html_path,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )
        raise HTTPException(status_code=404, detail=f"Interactive chart for {code} unavailable (no market data)")

    chart_path = await asyncio.to_thread(_find_or_generate_chart, target, dark, clamped_days, refresh, norm_lang)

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
        today_ymd = datetime.now().strftime("%Y%m%d")
        html_path = REPO_ROOT / "reports" / "charts" / f"{target}_{today_ymd}_{clamped_days}d{lang_tag}_interactive.html"
        if not html_path.exists():
            html_path = await asyncio.to_thread(_find_or_generate_interactive_html, target, clamped_days, dark, False, norm_lang) or html_path
        w, h, observations = await asyncio.to_thread(_inspect_chart, chart_path)
        mtime_iso = datetime.fromtimestamp(chart_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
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
                "data_date": observations.get("data_date"),
                "bars": observations.get("bars"),
                "comparison": observations.get("comparison"),
                "trade_plan": observations.get("trade_plan"),
                "png_url": f"/api/terminal/chart/{target}?days={clamped_days}&dark={dark_q}&lang={norm_lang}&format=png",
                "html_url": f"/api/terminal/chart/{target}?days={clamped_days}&dark={dark_q}&lang={norm_lang}&format=html",
            }
        )

    if chart_path and os.path.exists(chart_path):
        cache_hdr = "no-cache" if refresh else "private, max-age=3600"
        return FileResponse(chart_path, media_type="image/png", headers={"Cache-Control": cache_hdr})
    raise HTTPException(status_code=404, detail=f"Chart for {code} not found")


@router.get("/api/terminal/chart_data/{code}")
def get_terminal_chart_data_route(code: str, days: int = 260, include_plan: bool = True):
    """提供標的高精度結構化量化圖表資料封包 (含日/週K、指標、SMC缺口、AVWAP軌道、執行計畫)"""
    try:
        from core.chart_data_service import ChartDataService
        alias = resolve_terminal_alias(code)
        target = alias.code if alias is not None else code
        data = ChartDataService.get_symbol_chart_data(target, days=days, include_plan=include_plan)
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
        from datetime import datetime
        target_date = req.anchor_date
        if not target_date:
            now_y = datetime.now().year
            if req.anchor_type == "YTD":
                target_date = f"{now_y}-01-02"
            elif req.anchor_type == "MTD":
                target_date = f"{now_y}-{datetime.now().month:02d}-01"
            else:
                target_date = f"{now_y}-01-02"

        res = ChartDataService.calculate_dynamic_avwap(sec.code, target_date)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/calc_avwap] 計算失敗 {req.code} @ {req.anchor_date}: {e}", exc_info=True)
        return JSONResponse(
            content={"status": "error", "message": sanitize_error_detail(logger, "api/charts", e)},
            status_code=500,
        )


@router.get("/api/terminal/footprint/{code}")
def get_terminal_footprint_route(code: str, bars: int = 15, imbalance_ratio: float = 3.0):
    """
    [T-Terminal <FP>]
    機構級訂單流足跡圖 (Order Flow Footprint)、POC 控制點與 Bid x Ask 價位撮合失衡
    """
    try:
        from core.chart_data_service import ChartDataService
        from core.footprint_engine import FootprintClusterEngine

        clean_code = code.replace('.TWO', '').replace('.TW', '').strip()
        chart_data = ChartDataService.get_symbol_chart_data(clean_code, days=45, include_plan=False)
        candles = []
        if chart_data and "daily" in chart_data and "candles" in chart_data["daily"]:
            candles = chart_data["daily"]["candles"]

        if not candles:
            db_path = REPO_ROOT / "data" / "institutional.db"
            if db_path.exists():
                with db_session(db_path) as conn:
                    rows = conn.execute(
                        "SELECT date, open, high, low, close, volume FROM daily_quotes "
                        "WHERE code = ? ORDER BY date ASC",
                        (clean_code,)
                    ).fetchall()
                    if rows:
                        candles = [
                            {"time": str(r[0]), "open": float(r[1]), "high": float(r[2]),
                             "low": float(r[3]), "close": float(r[4]), "volume": int(r[5])}
                            for r in rows[-bars:]
                        ]

        if not candles:
            return JSONResponse(status_code=404, content={
                "status": "error",
                "message": f"無標的 {clean_code} 之行情數據",
                "code": clean_code,
                "footprint_bars": []
            })

        engine = FootprintClusterEngine(imbalance_ratio=imbalance_ratio)
        res = engine.generate_footprint_series(clean_code, candles, num_bars=bars)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/footprint] 足跡圖計算失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/charts", e))


@router.get("/api/terminal/liquidity_heatmap/{code}")
def get_terminal_liquidity_heatmap_route(code: str, time_steps: int = 50, price_range_pct: float = 0.03):
    """
    [T-Terminal <HEATMAP>]
    查詢機構級限價委託簿流動性深度熱圖 (Bookmap 規格) 與大額主力掛單長城
    """
    try:
        from core.liquidity_heatmap_engine import LiquidityHeatmapEngine
        clean_code = code.replace(".TWO", "").replace(".TW", "").strip()
        engine = LiquidityHeatmapEngine()
        data = engine.generate_liquidity_heatmap(
            symbol=clean_code,
            time_steps=time_steps,
            price_range_pct=price_range_pct
        )
        return JSONResponse(content={"status": "success", "data": data})
    except Exception as e:
        logger.error(f"[api/terminal/liquidity_heatmap] 熱圖生成失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/charts", e))


@router.get("/api/terminal/orderflow/{code}")
def get_terminal_orderflow_route(code: str):
    """
    [T-Terminal <ORDERFLOW> / <CVD>]
    查詢機構級即時訂單流、微結構價格 (Micro-Price) 與累積量差 (CVD)
    """
    try:
        from core.market_streamer import get_order_book
        clean_code = code.replace(".TWO", "").replace(".TW", "").strip()
        ob = get_order_book(clean_code)
        snap = ob.order_flow.get_order_flow_snapshot()
        return JSONResponse(content={
            "status": "success",
            "code": clean_code,
            "order_flow": snap
        })
    except Exception as e:
        logger.error(f"[api/terminal/orderflow] 訂單流查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/charts", e))


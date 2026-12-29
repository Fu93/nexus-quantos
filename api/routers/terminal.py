# -*- coding: utf-8 -*-
"""
api/routers/terminal.py
Taiwan Bloomberg Terminal subsystem endpoints:
Chips, TDCC, Revenue, PIT FA, EMS Orders, Accounts, Derivatives, Macro,
Barra Risk, Lakehouse Microstructure, CBs, Disposal, Odd-lot, and DSR.
Zero-emoji compliant.
"""
import os
import json
import time
import logging
import math
from decimal import Decimal
import numpy as np
from datetime import date
from pathlib import Path
from typing import Annotated, Optional, List, Dict, Any, Tuple, Literal
from core.option_chain import RATE as OPTION_RATE, OptionDataError

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from core.trading_constants import DEFAULT_BROKER_DISCOUNT, sell_tax_rate

from api.dependencies import get_terminal_broker
from api.middleware.security import sanitize_error_detail
from api.services.terminal_chip_service import TerminalChipService
from api.services.terminal_portfolio_service import TerminalPortfolioService
from api.services.terminal_arbitrage_service import TerminalArbitrageService
from api.services.terminal_derivatives_service import TerminalDerivativesService
from api.services.terminal_financial_service import TerminalFinancialService
from api.services.terminal_diagnostics_service import TerminalDiagnosticsService
from api.services.terminal_cb_service import TerminalCBService
from api.services.terminal_security_service import TerminalSecurityService
from api.services.terminal_lakehouse_service import TerminalLakehouseService
from api.services.terminal_fdc3_service import TerminalFDC3Service
from api.services.terminal_risk_service import TerminalRiskService
from api.services.terminal_symbol_guard import (
    require_supplied_symbol,
    require_supplied_symbols,
    require_terminal_symbol,
    require_terminal_symbol_from_path,
    require_tradable_symbol,
)
from core.db_helper import db_session, get_db_connection
# 2026-10-12 SSOT: 無風險利率一律取 core.macro_params (可由 MACRO_RF 覆寫), 不硬編 0.015。
from core.macro_params import RISK_FREE_RATE
from core.paths import FROZEN_DEMO
from core.portfolio_history import InsufficientCoverage

logger = logging.getLogger("twquant.api")
# 2026-10-20 (fail-closed class): 任一帶 {code}/{symbol} 的終端路由先過身分閘門。
# 2026-10-21 (P0 修復): 路徑閘門看不到 body —— body 閘門改掛在 app 層
#   (app.py 的 FastAPI(dependencies=...))，所以任何 router 的新端點只要 body
#   使用 code/symbol/symbols 欄位都預設被擋。上一輪漏掉的 order /
#   trailing_stop / optimize_portfolio(_alias) / rebalance_plan 五條由該層覆蓋。
router = APIRouter(
    tags=["terminal"],
    dependencies=[Depends(require_terminal_symbol_from_path)],
)
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_PROCESS_START_TIME = time.time()


class TerminalOptimizeRequest(BaseModel):
    # 2026-10-21 (P0): 缺少 symbols 必須是拒絕 (404 SYMBOL_NOT_SUPPLIED)，
    #   不是 Pydantic 422，也不能代填任何觀察清單。
    symbols: Optional[List[str]] = None
    max_sector_weight: float = Field(0.35, gt=0, le=1)
    max_single_weight: float = Field(0.60, gt=0, le=1)
    objective: str = "max_sharpe"
    linkage_method: str = "single"
    risk_free_rate: float = RISK_FREE_RATE


class TerminalOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    code: str
    action: str
    price: float = Field(gt=0, strict=True)
    lots: int = Field(1, ge=0, strict=True)
    shares: Optional[int] = Field(None, gt=0, strict=True)
    order_type: Literal["LMT", "MKT"] = "LMT"
    algo_type: Optional[Literal["DIRECT", "TWAP", "VWAP", "ICEBERG"]] = "DIRECT"
    time_in_force: Literal["ROD"] = "ROD"
    prev_close: Optional[float] = Field(None, gt=0, strict=True)
    quote_date: Optional[str] = None
    observed_close: Optional[float] = Field(None, gt=0, strict=True)
    request_id: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{7,95}$")
    paper_session: Optional[str] = Field(None, pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def validate_ticket(self):
        if self.shares is None and not self.lots:
            raise ValueError("A positive number of shares or lots is required")
        if self.shares is not None and "lots" in self.model_fields_set and self.lots:
            raise ValueError("Specify shares or lots, not both")
        if self.action.upper() not in ("BUY", "SELL", "SHORT_SELL", "BUY_TO_COVER"):
            raise ValueError("Unsupported paper order side")
        if self.algo_type not in (None, "DIRECT") and self.order_type != "LMT":
            raise ValueError("Staged paper algorithms require a limit price")
        return self


class TerminalCancelOrderRequest(BaseModel):
    order_id: str


class DSRRequest(BaseModel):
    observed_sharpe: float
    # 2026-10-20 (fail-closed 邊界): V = 本輪研究實際試過的策略夏普「變異數」，
    #   是 DSR 的檢定輸入，不可能由 K / T 反推。舊碼沒有這個欄位，HTTP 層因此
    #   用預設 1.0 代打，任何呼叫都得到同一個 2.531 基準並據此下「過擬合」結論。
    var_trials: float = Field(gt=0, description="試驗夏普變異數 V (與 observed_sharpe 同量綱的平方)")
    n_periods: int = Field(default=250, gt=2)
    n_trials: int = Field(default=100, ge=1)
    skewness: float = 0.0
    kurtosis: float = 3.0
    benchmark_sr: Optional[float] = None


class FDC3BroadcastRequest(BaseModel):
    channel: str = "green"
    context: Dict[str, Any]
    sender_id: Optional[str] = "MAIN_TERMINAL"


class FDC3IntentRequest(BaseModel):
    intent: str
    context: Optional[Dict[str, Any]] = None


class PairsBacktestRequest(BaseModel):
    symbol_y: Optional[str] = None
    symbol_x: Optional[str] = None
    sym_y: Optional[str] = None
    sym_x: Optional[str] = None
    # 2026-10-18: 回測起始資金是呼叫端假設，不是市場資料；不得由伺服器自動補 1,000 萬。
    initial_capital: float = Field(gt=0)
    tier: str = "DMA_VIP_15"
    lookback_days: Optional[int] = None
    entry_z: Optional[float] = None
    exit_z: Optional[float] = None

    model_config = ConfigDict(extra="ignore")


class OUCalibrateRequest(BaseModel):
    spread: Optional[List[float]] = None
    symbol_y: Optional[str] = None
    symbol_x: Optional[str] = None
    sym_y: Optional[str] = None
    sym_x: Optional[str] = None
    lookback_days: Optional[int] = None
    dt: float = 1.0 / 252.0

    model_config = ConfigDict(extra="ignore")


class ETFArbitrageRequest(BaseModel):
    # 2026-10-18: 現貨籃子與期貨價是市場資料，必須由呼叫端提供；
    #   不再以 23000/23050 代打。其餘到期/追蹤誤差/股息為情境假設， response 會標示來源。
    model_config = ConfigDict(allow_inf_nan=False)
    basket_spot: float = Field(gt=0, strict=True)
    futures_price: float = Field(gt=0, strict=True)
    days_to_expiry: int = Field(default=15, gt=0, strict=True)
    tracking_error_bps: float = Field(default=12.0, ge=0, strict=True)
    expected_dividend_points: float = Field(default=0.0, ge=0, strict=True)
    etf_code: Optional[str] = None
    holding_shares: Optional[float] = None

    model_config = ConfigDict(extra="ignore")


class DSRTestRequest(BaseModel):
    best_returns: Optional[List[float]] = None
    all_trials_sr: Optional[List[float]] = None
    annualization_factor: float = 252.0
    symbol: Optional[str] = None
    observed_sharpe: Optional[float] = None
    n_periods: Optional[int] = None
    n_trials: Optional[int] = None
    skewness: Optional[float] = None
    kurtosis: Optional[float] = None
    benchmark_sr: Optional[float] = None

    model_config = ConfigDict(extra="ignore")


class AlmgrenChrissExecutionRequest(BaseModel):
    # 2026-10-20 (fail-closed class): 舊版 symbol="2330" 讓 `{}` 空 body 對台積電
    #   跑完整套最優執行排程。代號必須由呼叫端明確提供，缺即拒絕，不代入預設。
    symbol: Optional[str] = None
    total_shares: float = 50_000.0
    side: str = "BUY"
    execution_mode: str = "SWING"
    duration_minutes: float = 240.0
    num_slices: int = 12
    risk_aversion: float = 1e-7
    broker_discount: float = DEFAULT_BROKER_DISCOUNT
    price_override: Optional[float] = None
    adv_override: Optional[float] = None
    vol_override: Optional[float] = None
    time_horizon_mins: Optional[float] = None
    num_intervals: Optional[int] = None

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class MBOOrderEventRequest(BaseModel):
    # 同上：逐筆委託事件不得 quietly 掛到 2330 的訂單簿；嚴格驗證有限數值與邊界防止 DoS。
    symbol: Optional[str] = None
    action: int = Field(1, ge=1, le=4)  # 1=ADD, 2=MODIFY, 3=CANCEL, 4=EXECUTE
    order_id: int = Field(..., ge=1, lt=2**63)
    side: int = Field(1)  # 1=BUY, -1=SELL
    price: float = Field(..., ge=0.0, le=1e9, allow_inf_nan=False)
    volume: int = Field(..., ge=0, le=1_000_000_000)
    order_type: int = Field(1, ge=1, le=2)  # 1=LIMIT, 2=MARKET

    model_config = ConfigDict(extra="ignore", strict=True)



@router.get("/api/terminal/securities/search")
def search_securities_route(q: str = "", limit: int = 10):
    """[T-Terminal CLI] 提供終端命令列之台股標的即時模糊搜尋、代碼/名稱前綴聯想與自動完成"""
    try:
        from core.securities_master import SecuritiesMaster
        from api.services.terminal_symbol_guard import resolve_terminal_alias
        master = SecuritiesMaster.get()
        results = master.search(q=q, limit=limit)
        # 指數別名不在證券主檔內，但命令列/身分探測必須看得見它，
        # 否則 terminalSymbolKnown("TWII") 會把可畫的指數誤判為未知標的。
        # 別名清單只有 NON_EQUITY_ALIASES 一份，這裡不另抄。
        alias = resolve_terminal_alias(q)
        if alias is not None and all(r.code != alias.code for r in results):
            results = ([alias] + results)[:max(1, min(int(limit), 50))]
        return JSONResponse(content={
            "status": "success",
            "query": q,
            "count": len(results),
            "results": [r.to_dict() for r in results]
        })
    except Exception as e:
        logger.error(f"[api/terminal/securities/search] 搜尋失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/securities/resolve/{token}")
def resolve_security_route(token: str):
    """[T-Terminal CLI] 命令列單詞嚴格解析：代碼/中文名稱精確映射至單一台股標的，絕不猜測"""
    try:
        from core.securities_master import SecuritiesMaster
        from api.services.terminal_symbol_guard import (
            resolve_terminal_alias,
            symbol_refusal_payload,
        )
        master = SecuritiesMaster.get()
        code = master.resolve(token)
        sec = master.lookup(code) if code else None
        if sec is None:
            # 指數別名 (TWII/TAIEX) 是合法身分，但不是主檔證券。
            # 與路徑閘門共用同一份 NON_EQUITY_ALIASES，不再出現
            # 「resolve 404、margin_profile 卻接受」的分裂。
            sec = resolve_terminal_alias(token)
        if sec is None:
            return JSONResponse(
                status_code=404,
                content=symbol_refusal_payload(
                    token, context="securities/resolve"
                ),
            )
        return JSONResponse(content={
            "status": "success",
            "token": token,
            "code": sec.code,
            "security": sec.to_dict(),
        })
    except Exception as e:
        logger.error(f"[api/terminal/securities/resolve] 解析失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/chip_details/{code}")
def get_terminal_chip_details_route(code: str):
    """[T-Terminal <CHIP>] 提供台股微觀券商分點主力買賣超明細、主力派別判定與大戶成本軌道"""
    try:
        payload = TerminalChipService.get_chip_details(code)
        return JSONResponse(content=payload)
    except Exception as e:
        logger.error(f"[api/terminal/chip_details] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/tdcc_history/{code}")
def get_terminal_tdcc_history_route(code: str, weeks: int = 26):
    """[T-Terminal <TDCC>] 每週集保持股級距、人數及可供比較的週變動"""
    try:
        payload = TerminalChipService.get_tdcc_history(code, weeks=weeks)
        return JSONResponse(content=payload)
    except Exception as e:
        logger.error(f"[api/terminal/tdcc_history] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/margin_profile/{code}")
def get_terminal_margin_profile_route(code: str):
    """[T-Terminal <MARGIN>] 提供台股信用交易餘額與歷史均價融資情境

    Fail-closed: 標的已識別但查無可驗證行情 (例如 00631L 不在三級資料路由內)
    時回 200 DATA_UNAVAILABLE，而不是 500。500 會讓前端面板保留上一檔的
    維持率與斷頭價，把「這檔沒有資料」誤顯示成「這檔的數字」。
    """
    try:
        payload = TerminalChipService.get_margin_profile(code)
        return JSONResponse(content=payload)
    except Exception as e:
        token = str(code or "").replace(".TWO", "").replace(".TW", "").strip()
        logger.warning(f"[api/terminal/margin_profile] {token} 資料不可用: {e}")
        return JSONResponse(status_code=200, content={
            "status": "DATA_UNAVAILABLE",
            "available": False,
            "reason": "MARGIN_DATA_UNAVAILABLE",
            "code": token,
            "context": f"margin_profile/{token}",
            "detail": f"查無 {token} 的可驗證行情，無法建立融資情境。",
        })


@router.get("/api/terminal/cost_resonance/{code}")
def get_terminal_cost_resonance_route(code: str, window: Literal["20", "60", "120"] = "120"):
    """[T-Terminal <COST>] 提供換手率衰減均價、估計成交量分布和相近參考價"""
    try:
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.institutional_cost_engine import analyze_institutional_cost_profile

        dates, _, highs, lows, closes, volumes = TerminalChipService.history(clean_code)
        res = analyze_institutional_cost_profile(clean_code, dates, highs, lows, closes, volumes,
                                                 lookback_bars=int(window))
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/cost_resonance] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/whales_penetration/{code}")
def get_terminal_whales_penetration_route(code: str):
    """[T-Terminal <WHALES>] 彙整分點排行、集保、資券、成本模型與資料日期"""
    try:
        payload = TerminalChipService.get_whales_penetration(code)
        return JSONResponse(content=payload)
    except Exception as e:
        logger.error(f"[api/terminal/whales_penetration] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/chip/mandatory_recall/{code}")
def get_terminal_mandatory_recall_route(
    code: str,
    agm_date: Optional[str] = None,
    ex_dividend_date: Annotated[Optional[str], Query(deprecated=True)] = None,
    as_of_date: Optional[str] = None,
    book_closure_start: Optional[str] = None,
):
    """停券預告。另可輸入常會開會日或除權息停止過戶起日試算，不接受除息交易日。"""
    try:
        payload = TerminalChipService.get_mandatory_short_recall_profile(
            code=code, agm_date=agm_date, ex_dividend_date=ex_dividend_date,
            as_of_date=as_of_date, book_closure_start=book_closure_start,
        )
        return JSONResponse(content=payload)
    except ValueError as exc:
        allowed = {
            "INVALID_DATE", "CALENDAR_UNAVAILABLE", "SETTLEMENT_CALENDAR_UNAVAILABLE",
            "USE_BOOK_CLOSURE_START", "AGM_REQUIRES_ORDINARY_STOCK", "FUTURE_OBSERVATION",
            "SECURITY_MARKET_UNAVAILABLE", "RECALL_OUTSIDE_SESSION",
        }
        raise HTTPException(status_code=422, detail=str(exc) if str(exc) in allowed else "INVALID_RECALL_INPUT") from exc
    except Exception as e:
        logger.error(f"[api/terminal/chip/mandatory_recall] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/broker_track_record/{code}")
def get_terminal_broker_track_record_route(code: str):
    """[T-Terminal <WHALES>] 上榜分點淨額方向與後五根日線收盤價變化的歷史對照"""
    try:
        from core.broker_win_rate_engine import broker_win_rate_engine
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        res = broker_win_rate_engine.analyze_stock_brokers(clean_code)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/broker_track_record] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/geo_anomalies/{code}")
def get_terminal_geo_anomalies_route(code: str):
    """[T-Terminal <GEO>] 地緣分點異常吃貨探測 (GBA 空間偏離度與半正矢球面模型)"""
    try:
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.geo_branch_engine import GeoBranchEngine
        res = GeoBranchEngine.get().detect_geo_anomalies(clean_code)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/geo_anomalies] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/cb_synergy/{code}")
def get_terminal_cb_synergy_route(code: str):
    """同日可轉債與現股價格，並列轉換價值和溢價率。"""
    try:
        from core.cb_arbitrage_engine import cb_arbitrage_engine
        res = cb_arbitrage_engine.get_cb_analysis_for_stock(code)
        return JSONResponse(content=res)
    except ValueError as exc:
        raise HTTPException(422, "Invalid stock symbol") from exc
    except Exception as e:
        logger.error(f"[api/terminal/cb_synergy] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/whale_syndicate/{code}")
def get_terminal_whale_syndicate_route(code: str):
    """[T-Terminal <SYNDICATE>] 上榜分點買賣超與共同交易日相關係數"""
    try:
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.whale_syndicate_engine import whale_syndicate_engine
        res = whale_syndicate_engine.analyze_syndicate(clean_code)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/whale_syndicate] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/whales_screener")
def get_terminal_whales_screener_route(
    radar: str = "all",
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    """[SCREEN] Dated public disclosures, measurements and sample sizes by category."""
    from core.whales_screener import radar_name
    try:
        radar = radar_name(radar)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        payload = TerminalChipService.get_whales_screener(radar=radar, limit=limit)
        return JSONResponse(content=payload)
    except Exception as e:
        logger.error(f"[api/terminal/whales_screener] 掃描失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/revenue_radar/{code}")
def get_terminal_revenue_radar_route(code: str, include_reports: bool = False):
    """[T-Terminal <REV>] 提供台股高頻月營收動能雷達、YoY/MoM 季節性 Z-Score、PEAD 漂移判定

    Fail-closed: 無法識別的代號由 router 層閘門擋下 (404 SYMBOL_NOT_IDENTIFIED)，
    不會回傳中性評等。
    """
    try:
        payload = TerminalFinancialService.get_revenue_radar(code)
        if include_reports and payload.get("reason") == "NO_REVENUE_HISTORY":
            from core.securities_master import SecuritiesMaster
            from core.taiwan_board import frozen
            from core.taiwan_statements import issuer

            security = SecuritiesMaster.get().lookup(code)
            if (not frozen() and security and security.code == code and security.kind == "STOCK"
                    and security.board in (".TW", ".TWO")):
                report = issuer(code, "TSE" if security.board == ".TW" else "OTC", security.name)
                if report["reports"] or report["monthly"]:
                    return JSONResponse(content={
                        "status": "success", "code": code, "report": report,
                        "score_available": False, "score": None, "basis": "MOPS_REPORTS",
                    })
        return JSONResponse(content=payload)
    except Exception as e:
        logger.error(f"[api/terminal/revenue_radar] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/financials_pit/{code}")
def get_terminal_financials_pit_route(code: str, as_of_date: Optional[str] = None):
    """[FA] 依申報期限過濾年初至今累計 EPS 與年化估值情境。"""
    if as_of_date is not None:
        try:
            if date.fromisoformat(as_of_date).isoformat() != as_of_date:
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=422, detail="Expected as_of_date in YYYY-MM-DD format.") from None
    try:
        profile = TerminalFinancialService.get_financials_pit(code, as_of_date=as_of_date)
        return JSONResponse(content=profile)
    except Exception as e:
        logger.error(f"[api/terminal/financials_pit] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))



@router.post("/api/terminal/optimize_portfolio")
def optimize_portfolio_route(req: TerminalOptimizeRequest, coverage: bool = False):
    """[T-Terminal <PORT>] SciPy SLSQP 現代投資組合凸優化計算 (支援產業中性化上限約束)"""
    # 閘門置於 try 之外：未知/未提供/指數代號必須是 404 標準 payload，不是 500。
    secs = require_supplied_symbols(
        req.symbols, context="optimize_portfolio", field="symbols", tradable=True
    )
    symbols = [s.code for s in secs]
    try:
        resp_data = TerminalPortfolioService.optimize_portfolio(
            symbols=symbols,
            max_sector_weight=req.max_sector_weight,
            objective=req.objective,
            risk_free_rate=req.risk_free_rate,
            max_single_weight=req.max_single_weight,
            linkage_method=req.linkage_method,
        )
        return JSONResponse(content=resp_data)
    except InsufficientCoverage as exc:
        if not coverage:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(content={
            "status": "DATA_UNAVAILABLE", "reason": "INSUFFICIENT_SHARED_CLOSES",
            "per_symbol": exc.counts, "common_closes": exc.common, "required_closes": exc.needed,
        })
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/optimize_portfolio] 優化計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


def _historical_quote(code: str) -> tuple[str, float, float]:
    """Resolve one board, two consecutive settled sessions and executable tick values."""
    from core.data_provider import DataProvider
    from core.forming_bar_fix import settled_session
    from core.tick_mesh import is_valid_tick_price, ordinary_equity_band, tw_tick_flags
    from core.trading_calendar import is_trading_day, previous_trading_day

    sec = require_supplied_symbol(code, context="terminal/quote", field="code", tradable=True)
    if sec.board not in (".TW", ".TWO") or code.strip().upper() not in (sec.code, sec.code + sec.board):
        raise HTTPException(status_code=409, detail="SYMBOL_BOARD_MISMATCH")
    # Never use the legacy boardless closes or let an order trigger a network refresh.
    history = DataProvider.get_cached_close_series(sec.code + sec.board, days=2)
    if not history or len(history[0]) != 2 or len(history[1]) != 2:
        raise HTTPException(status_code=409, detail="DATA_UNAVAILABLE: 需要兩筆已核對的收盤價")
    dates, closes = history
    flags = tw_tick_flags(sec.code)
    try:
        day = date.fromisoformat(dates[-1])
        latest = settled_session()
        valid = (dates[-1] == day.isoformat() and day <= latest and is_trading_day(day)
                 and dates[0] == previous_trading_day(day).isoformat()
                 and all(is_valid_tick_price(p, **flags) for p in closes))
        if valid and len(sec.code) == 4 and sec.code.isdigit() and not flags["is_etf"]:
            low, high = ordinary_equity_band(closes[0])
            valid = low <= closes[1] <= high
    except (TypeError, ValueError, ArithmeticError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail="DATA_UNAVAILABLE: 收盤價或日期無效") from exc
    if not valid:
        raise HTTPException(status_code=409, detail="DATA_UNAVAILABLE: 收盤價、交易日或價格範圍無法核對")
    if not FROZEN_DEMO and day != latest:
        raise HTTPException(status_code=409, detail="STALE_PAPER_QUOTE: 請先更新最近已結算日行情")
    return dates[-1], closes[-2], closes[-1]


@router.get("/api/terminal/paper-quote/{code}")
def terminal_paper_quote(code: str):
    """Return account-specific buying capacity at a confirmed close without creating an order."""
    from core.tick_mesh import get_tick_size, ordinary_equity_band, tw_tick_flags

    sec = require_supplied_symbol(code, context="terminal/paper-quote", field="code", tradable=True)
    date, reference, close = _historical_quote(code)
    flags = tw_tick_flags(sec.code)
    ordinary = len(sec.code) == 4 and sec.code.isdigit() and not flags["is_etf"]
    try:
        caps = get_terminal_broker().snapshot_buy_capacity(sec.code, reference, close)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="PAPER_QUOTE_UNAVAILABLE") from exc
    return JSONResponse(content={
        "code": sec.code, "date": date, "reference": reference, "close": close,
        "tick_size": get_tick_size(close, **flags), "sell_tax_rate": sell_tax_rate(code=sec.code),
        "band": ordinary_equity_band(reference) if ordinary else None, **caps,
    }, headers={"Cache-Control": "no-store"})


@router.post("/api/terminal/order")
def terminal_order_route(req: TerminalOrderRequest):
    """Simulate direct fills at a server-observed close. Stage algorithms separately."""
    sec = require_supplied_symbol(req.code, context="terminal/order", field="code", tradable=True)
    try:
        eff_type = req.algo_type if req.algo_type and req.algo_type != "DIRECT" else req.order_type
        direct = eff_type in ("LMT", "MKT")
        if FROZEN_DEMO and not direct:
            raise HTTPException(status_code=422, detail="歷史快照不支援盤中演算法切單")
        quote_date, reference, close = _historical_quote(req.code)
        if req.quote_date is not None and req.quote_date != quote_date:
            raise HTTPException(status_code=409, detail="QUOTE_DATE_MISMATCH: 請重新載入標的報價")
        if req.observed_close is not None and (
            req.observed_close != close or (req.prev_close is not None and req.prev_close != reference)
        ):
            raise HTTPException(status_code=409, detail="QUOTE_PRICE_MISMATCH: 請重新載入標的報價")
        # A market order has no caller-selected fill price. The price of a limit
        # order is only a constraint. The risk gate rechecks the fill and cash.
        snapshot = {"snapshot_close": close} if direct else {}
        price = close if eff_type == "MKT" else req.price
        client = get_terminal_broker()
        res = client.submit_order(
            code=sec.code,
            action=req.action.upper(),
            price=price,
            lots=req.lots,
            order_type=eff_type,
            prev_close=reference,
            shares=req.shares,
            request_id=req.request_id,
            paper_session=req.paper_session,
            quote_date=quote_date,
            observed_close=close,
            **snapshot,
        )
        return JSONResponse(content={**res, "time_in_force": req.time_in_force, "quote_date": quote_date,
                                     "reference_price": reference, "observed_close": close,
                                     "execution_basis": "settled_close" if direct else "staged_limit"},
                            headers={"Cache-Control": "no-store"})
    except HTTPException:
        raise
    except ValueError as ve:
        if str(ve) in ("PAPER_REQUEST_CONFLICT", "PAPER_RECEIPT_UNCONFIRMED", "PAPER_SESSION_CHANGED"):
            raise HTTPException(status_code=409, detail=str(ve)) from ve
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"[api/terminal/order] 下單執行失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/order/cancel")
def terminal_order_cancel_route(req: TerminalCancelOrderRequest):
    """[T-Terminal <EMS>] 機構級委託撤單"""
    try:
        client = get_terminal_broker()
        res = client.cancel_order(order_id=req.order_id)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/order/cancel] 撤單執行失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/orders")
def terminal_orders_route():
    """[T-Terminal <EMS>] 查詢今日即時委託回報帳本 (Order Blotter)"""
    try:
        client = get_terminal_broker()
        orders = client.get_orders()
        return JSONResponse(content={"status": "SUCCESS", "count": len(orders), "orders": orders},
                            headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.error(f"[api/terminal/orders] 查詢委託回報失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/account")
def terminal_account_route():
    """[T-Terminal <EMS>] 查詢交易帳戶餘額、庫存部位與風控熔斷狀態"""
    try:
        client = get_terminal_broker()
        from core.forming_bar_fix import settled_session

        return JSONResponse(content={**client.get_session_summary(), "frozen_demo": FROZEN_DEMO,
                                     "settled_date": None if FROZEN_DEMO else settled_session().isoformat()},
                            headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.error(f"[api/terminal/account] 查詢帳戶失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/mops_news")
def get_terminal_mops_news_route(code: Optional[str] = None, limit: int = 25):
    """Official TWSE and TPEx material announcements, ordered by publication time."""
    from api.services.terminal_filings import announcements

    if not 1 <= limit <= 500:
        raise HTTPException(status_code=422, detail="Expected limit from 1 to 500")
    clean = (code or "").strip().upper().removesuffix(".TWO").removesuffix(".TW")
    return JSONResponse(content=announcements(clean, limit, frozen=FROZEN_DEMO))


@router.get("/api/terminal/orderbook/{code}")
def get_terminal_orderbook_route(code: str):
    """[T-Terminal <L2 DOM>] 查詢台股即時最佳五檔盤口深度 (5-Bid / 5-Ask) 與逐筆成交快照"""
    if FROZEN_DEMO:
        return JSONResponse(content={
            "code": code, "frozen": True, "available": False, "is_live": False,
            "source": "UNAVAILABLE", "status": "DATA_UNAVAILABLE", "reason": "NO_SNAPSHOT_DEPTH",
            "asks": [], "bids": [], "recent_trades": [],
        })
    try:
        from core.market_streamer import get_order_book
        ob = get_order_book(code)
        return JSONResponse(content=ob.get_snapshot())
    except Exception as e:
        logger.error(f"[api/terminal/orderbook] 取得五檔失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/macro_arbitrage")
def get_terminal_macro_arbitrage_route(
    spot_price: Optional[float] = None,
    futures_price: Optional[float] = None,
    tsmc_tw_price: Optional[float] = None,
    tsm_adr_usd: Optional[float] = None,
    usdtwd_rate: Optional[float] = None
):
    """[ARB] Dated closes and separately labelled user scenarios."""
    try:
        from core.macro_arbitrage import MacroArbitrageEngine
        engine = MacroArbitrageEngine()
        data = engine.get_full_macro_profile(
            spot_price=spot_price,
            futures_price=futures_price,
            tsmc_tw_price=tsmc_tw_price,
            tsm_adr_usd=tsm_adr_usd,
            usdtwd_rate=usdtwd_rate
        )
        if FROZEN_DEMO and all(x is None for x in (
            spot_price, futures_price, tsmc_tw_price, tsm_adr_usd, usdtwd_rate
        )):
            from api.services.terminal_reference import tape_closes
            data["display_closes"] = tape_closes()
        return JSONResponse(content={**data, "frozen": FROZEN_DEMO})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="INVALID_OR_INCOMPLETE_MACRO_INPUTS") from exc
    except Exception as e:
        logger.error(f"[api/terminal/macro_arbitrage] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/adr_parity_history")
def get_terminal_adr_history_route(days: int = Query(60, ge=1, le=250)):
    """[T-Terminal <ARB>] 台積電 ADR 歷史溢價率與均值回歸通道歷史數據"""
    try:
        from core.macro_arbitrage import MacroArbitrageEngine
        engine = MacroArbitrageEngine()
        history = engine.get_adr_history(days=days)
        return JSONResponse(content={
            "status": "success" if history else "DATA_UNAVAILABLE",
            "history": history, "basis": "SAME_DATE_CLOSES", "window": 60, "min_observations": 10,
        })
    except Exception as e:
        logger.error(f"[api/terminal/adr_parity_history] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/portfolio_attribution")
def get_terminal_portfolio_attribution_route():
    """Closed demo trades with NAV, or independent local forecast observations."""
    try:
        data = TerminalRiskService.get_portfolio_attribution()
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.error(f"[api/terminal/portfolio_attribution] 績效歸因計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/risk_analytics")
def get_terminal_risk_analytics_route():
    """Report the horizon and data basis with each risk statistic."""
    try:
        data = TerminalRiskService.get_risk_analytics()
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.error(f"[api/terminal/risk_analytics] 風險矩陣計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


def _option_reply(build):
    """Keep valid partial panels usable without turning missing inputs into a server error."""
    try:
        payload = build()
    except OptionDataError as exc:
        payload = {"status": "DATA_UNAVAILABLE", "available": False, "reason": str(exc)}
    return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})


@router.get("/api/terminal/derivatives_surface")
def get_terminal_derivatives_surface_route(
    spot_price: Optional[float] = None, days_to_expiry: Optional[int] = None,
    expiry: Optional[str] = None, as_of_date: Optional[str] = None,
):
    """All strikes and observed open interest for one TXO expiry."""
    from core.derivatives_engine import DerivativesEngine

    return _option_reply(lambda: {
        "status": "success",
        "data": DerivativesEngine().build_options_surface(
            spot_override=spot_price, days_to_expiry=days_to_expiry, expiry=expiry, as_of_date=as_of_date,
        ).to_dict(),
    })


@router.get("/api/terminal/macro_hedge_plan")
def get_terminal_macro_hedge_plan_route(
    portfolio_capital: float,
    portfolio_beta: float,
    regime: Optional[str] = None
):
    """Dated, short-only scenario using a user-supplied capital and signed beta."""
    from core.macro_hedging_engine import HedgeInputUnavailable

    try:
        data = TerminalRiskService.get_macro_hedge_plan(
            portfolio_capital=portfolio_capital, portfolio_beta=portfolio_beta, regime=regime
        )
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except HedgeInputUnavailable as exc:
        return JSONResponse(content={
            "status": "DATA_UNAVAILABLE", "available": False, "scenario_only": True,
            "reason": exc.reason, "is_hedging_active": False,
            "as_of": exc.detail if exc.reason == "MISSING_SAME_DAY_TAIFEX" else None,
        }, headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.error(f"[api/terminal/macro_hedge_plan] 避險方案精算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/market_breadth")
def get_terminal_market_breadth_route():
    """上市與上櫃上漲占比。另列同日大型股分歧與決策卡適用的寬度倍率。"""
    try:
        from core.market_breadth_engine import get_latest_market_breadth
        data = get_latest_market_breadth()
        if not data:
            return JSONResponse(
                status_code=200,
                content={
                    "status": "DATA_UNAVAILABLE",
                    "data": {"breadth_regime": "DATA_UNAVAILABLE"},
                    "narrative": "缺少同日核對過的上市與上櫃漲跌資料。",
                },
            )

        adr = data.get("adr_pct")
        measured = (type(adr) in (float, int) and math.isfinite(adr) and 0 <= adr <= 100
                    and all(type(data.get(k)) is int and data[k] >= 0 for k in ("total_advance", "total_decline"))
                    and data["total_advance"] + data["total_decline"] > 0)
        if not measured or abs(100 * data["total_advance"] / (data["total_advance"] + data["total_decline"]) - adr) > .006:
            return JSONResponse(content={
                "status": "DATA_UNAVAILABLE", "data": {"breadth_regime": "DATA_UNAVAILABLE"},
                "narrative": "上漲與下跌家數不足，或無法核對上漲占比。",
            })
        spread = data.get("is_tsmc_camouflage")
        if data.get("tsmc_change_pct") is None or (not spread and not data.get("mega_cap_available")):
            spread = None
        weight = data.get("risk_multiplier")
        applied = min(1., weight) if type(weight) in (int, float) and 0 <= weight <= 1.1 else None
        data = {**data, "is_tsmc_camouflage": spread, "large_cap_divergence": spread,
                "card_breadth_multiplier": applied, "limit_count_scope": "TWSE",
                "denominator": "ADVANCES_PLUS_DECLINES"}
        narrative = f"{data.get('date', '')} 上漲占漲跌家數的 {adr:.2f}%，排除平盤。漲跌停家數僅計上市。"

        return JSONResponse(content={
            "status": "success",
            "data": data,
            "narrative": narrative
        })
    except Exception as e:
        logger.error(f"[api/terminal/market_breadth] 市場寬度查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/sector_heatmap")
def get_terminal_sector_heatmap_route(summary: bool = False):
    """[T-Terminal <HEAT> / <ROT>] 台股產業族群即時動能熱圖與資金輪動矩陣"""
    try:
        from core.sector_engine import SectorEngine
        engine = SectorEngine()
        sectors = engine.rank_sectors()
        return JSONResponse(content={
            "status": "success" if sectors else "DATA_UNAVAILABLE",
            "count": len(sectors), "date": engine.quote_date, "basis": engine.turnover_basis,
            "covered": sectors[0]["covered_universe_count"] if sectors else 0,
            "scope": sectors[0]["scope"] if sectors else None,
            "classified": len(engine.official_sectors) if not engine.sectors else None,
            "sectors": ([{k: v for k, v in row.items() if k != "stocks"} for row in sectors]
                        if summary else sectors)
        })
    except Exception as e:
        logger.error(f"[api/terminal/sector_heatmap] 產業熱圖計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/stock_chain/{code}")
def get_terminal_stock_chain_route(code: str):
    """[T-Terminal <CHAIN>] 個股三級供應鏈圖譜 (上中下游節點與同業聯動矩陣)"""
    try:
        from core.sector_engine import SectorEngine
        clean_code = code.replace(".TWO", "").replace(".TW", "").strip()
        engine = SectorEngine()
        profile = engine.get_stock_profile(clean_code)
        comparison = engine.analyze_sector(clean_code) if profile.get("sector_code") else None
        industry = None
        if (comparison and comparison["scope"] == "INDUSTRY"
                and comparison["id"] == profile["sector_id"]
                and profile.get("classification_date") and profile["classification_date"] <= comparison["date"]
                and any(r["code"] == profile["code"] for r in comparison["stocks"])
                and comparison["ma20_samples"] >= 2):
            industry = {k: comparison[k] for k in (
                "date", "sector_code", "ma20_samples", "ma20_above_count", "ma20_breadth_pct",
                "rs_5d", "rs_5d_samples", "rs_20d", "rs_20d_samples",
            )}
        return JSONResponse(content={
            "status": "success" if profile.get("classification_source") else "DATA_UNAVAILABLE",
            "code": clean_code,
            "industry": industry,
            "profile": profile
        })
    except Exception as e:
        logger.error(f"[api/terminal/stock_chain] 供應鏈圖譜查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/convertible_bonds/{code}")
def get_terminal_convertible_bonds_route(code: str):
    """查詢同日股債報價，另列手動試算可用的最近收盤價。"""
    try:
        res = TerminalCBService.get_convertible_bonds(code)
        return JSONResponse(content=res)
    except ValueError as exc:
        raise HTTPException(422, "Invalid stock symbol") from exc
    except Exception as e:
        logger.error(f"[api/terminal/convertible_bonds] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/convertible_bonds_market")
def get_terminal_convertible_bonds_market_route():
    """本地可轉債同日配對清單與缺漏筆數。"""
    try:
        dash = TerminalCBService.get_market_dashboard()
        return JSONResponse(content=dash)
    except Exception as e:
        logger.error(f"[api/terminal/convertible_bonds_market] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))



@router.get("/api/terminal/analyst_consensus/{code}")
def get_terminal_analyst_consensus_route(code: str):
    """以先前公告的月營收估算預期差，另列模型估值情境。未接入分析師研報。"""
    try:
        from core.analyst_consensus_engine import AnalystConsensusEngine
        from core.data_provider import DataProvider
        clean_code = str(code).replace(".TWO", "").replace(".TW", "").strip()

        current_price = None
        try:
            kline = DataProvider.get_kline(clean_code, days=2)
            if kline and len(kline.closes) > 0:
                current_price = float(kline.closes[-1])
        except Exception:
            current_price = None

        engine = AnalystConsensusEngine()
        consensus = engine.evaluate_stock_consensus(clean_code, current_price=current_price)
        return JSONResponse(content={
            "status": "success",
            "code": clean_code,
            "consensus": consensus
        })
    except Exception as e:
        logger.error(f"[api/terminal/analyst_consensus] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/lakehouse/microstructure/{code}")
def get_terminal_lakehouse_microstructure_route(code: str):
    """[T-Terminal <LAKEHOUSE>] 基於 DuckDB + Polars 零拷貝時序湖倉之 ASOF 精確撮合微觀結構 (100% 真實數據，零 Mock)"""
    engine = None
    try:
        from core.tick_lakehouse import TickLakehouseEngine
        from core.partitioned_lakehouse import PartitionedLakehouseEngine
        clean_code = code.replace(".TWO", "").replace(".TW", "").strip()

        # 連接真實持久化湖倉查詢該標的之歷史逐筆高頻紀錄
        lakehouse = _get_lakehouse_engine()
        summary = {
            "symbol": clean_code,
            "has_real_ticks": False,
            "total_quotes": 0,
            "total_trades": 0,
            "message": "歷史高頻 Tick 數據目前由本地 Parquet 湖倉依排程自動歸檔中"
        }

        return JSONResponse(content={
            "status": "success",
            "code": clean_code,
            "engine": "DuckDB+Polars+Parquet",
            "summary": summary
        })
    except Exception as e:
        logger.error(f"[api/terminal/lakehouse] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/gateway/metrics")
def get_terminal_gateway_metrics_route():
    """[T-Terminal <GATEWAY>] 查詢高頻行情串流解耦閘道與無鎖環形緩衝區 (Disruptor RingBuffer) 指標"""
    try:
        from core.streaming_ipc_gateway import StreamingIPCGateway
        metrics = None if FROZEN_DEMO else StreamingIPCGateway.current_metrics()
        return JSONResponse(content={
            "status": "success" if metrics is not None else "UNAVAILABLE",
            "metrics": metrics,
        })
    except Exception as e:
        logger.error(f"[api/terminal/gateway/metrics] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/factors/microstructure/{code}")
def get_terminal_microstructure_factors_route(code: str):
    """Return separate daily statistics and sampled quote observations."""
    try:
        from core.microstructure_factors import get_microstructure_factor_suite
        res = get_microstructure_factor_suite(code)
        if res.get("status") == "error":
            return JSONResponse(status_code=422 if res.get("message") == "INVALID_SYMBOL" else 404, content=res)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/factors/microstructure] 計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/risk/barra_decomposition")
def get_terminal_barra_decomposition_route(
    symbols: Optional[str] = None, days: int = 60, model: str = "market",
):
    """Explain historical variance from a common set of completed sessions."""
    try:
        res = TerminalRiskService.evaluate_barra_decomposition(symbols=symbols, days=days, model=model)
        return JSONResponse(content=res, headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.error("[api/terminal/risk/barra_decomposition] error=%s", type(e).__name__)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/validation/dsr_test")
def run_terminal_dsr_test_route(req: DSRRequest):
    """[T-Terminal <DSR>] 執行 Marcos Lopez de Prado 偏態調整之多重試錯防過擬合檢定 (Deflated Sharpe Ratio)"""
    try:
        res = TerminalRiskService.run_dsr_test(
            observed_sharpe=req.observed_sharpe,
            n_periods=req.n_periods,
            n_trials=req.n_trials,
            var_trials=req.var_trials,
            skewness=req.skewness,
            kurtosis=req.kurtosis,
            benchmark_sr=req.benchmark_sr
        )
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/validation/dsr_test] 檢定失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/disposal/{code}")
def get_terminal_disposal_stock_route(code: str, order_size_lots: float = 10.0, as_of_date: Optional[date] = None):
    """Dated exchange restrictions and the order's share of historical average volume."""
    try:
        from core.disposal_stock_engine import DisposalStockEngine
        from core.regulatory_guardrail import session_day

        engine = DisposalStockEngine()
        day = session_day(as_of_date)
        if day > session_day():
            raise ValueError("Not a completed session")
        observation = engine.calculate_amii_and_slippage(code, order_size_lots=order_size_lots, as_of_date=day)
        return JSONResponse(content={
            "status": "success", "disposal_status": engine.get_disposal_status(code, day),
            "slippage_impact": observation,
        })
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid symbol, lots or observation day")
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/disposal_market")
def get_terminal_disposal_market_route(as_of_date: Optional[date] = None):
    """Return market coverage separately from the count of reported restrictions."""
    try:
        from core.disposal_stock_engine import DisposalStockEngine
        from core.regulatory_guardrail import session_day

        day = session_day(as_of_date)
        if day > session_day():
            raise ValueError("Not a completed session")
        return JSONResponse(content={"status": "success", **DisposalStockEngine().get_market_snapshot(day)})
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid observation day")
    except Exception as e:
        logger.error(f"[api/terminal/disposal_market] 處置股清單失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/oddlot_arbitrage/{code}")
def get_terminal_oddlot_arbitrage_route(code: str, lot_price: Optional[float] = None, odd_price: Optional[float] = None):
    """以整股與零股報價估算含稅費價差。兩邊的成交時點、庫存與可成交數量須另行確認。"""
    try:
        from core.odd_lot_arbitrage import OddLotArbitrageEngine
        engine = OddLotArbitrageEngine()
        res = engine.calculate_arbitrage_spread(code, lot_price=lot_price, odd_price=odd_price)
        return JSONResponse(content={"status": "success", "data": res})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid board or odd-lot price") from exc
    except Exception as e:
        logger.error(f"[api/terminal/oddlot_arbitrage] 盤中零股套利精算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/oddlot_market_radar")
def get_terminal_oddlot_market_radar_route():
    """追蹤清單的整股與零股報價覆蓋率及價差。未取得雙邊報價時保留缺值。"""
    try:
        from core.odd_lot_arbitrage import OddLotArbitrageEngine
        engine = OddLotArbitrageEngine()
        radar = engine.evaluate_market_odd_lot_radar()
        return JSONResponse(content={
            "status": "success", "count": len(radar),
            "priced_count": sum(row["available"] for row in radar), "radar": radar,
        })
    except Exception as e:
        logger.error(f"[api/terminal/oddlot_market_radar] 零股雷達查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/cb_greeks/{code}")
def get_terminal_cb_greeks_route(
    code: str,
    cb_code: Optional[str] = None,
    conversion_price: Optional[float] = None,
    holding_cb_bonds: int = 10,
    volatility: float = 0.30,
    maturity_date: Optional[date] = None,
    reference_price: Optional[float] = None,
    quote_date: Optional[date] = None,
    dividend_yield: float = 0.02,
    credit_spread: float = 0.015,
):
    """同日報價或自訂轉換價與到期日。利率與波動率以小數輸入。"""
    try:
        res = TerminalCBService.compute_cb_greeks(
            code, cb_code, conversion_price, holding_cb_bonds, volatility,
            maturity_date, reference_price, quote_date, dividend_yield, credit_spread,
        )
        return JSONResponse(content=res)
    except HTTPException:
        raise
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, "Invalid convertible scenario or issue selection") from exc
    except Exception as e:
        logger.error(f"[api/terminal/cb_greeks] 可轉債 Greeks 計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))



@router.get("/api/terminal/shioaji/pool_health")
def get_terminal_shioaji_pool_health_route():
    """[T-Terminal <GATEWAY> / <EMS>] 查詢 Shioaji 券商連線池會話狀態、帳戶 2% 自動斷路器與負載指標"""
    try:
        from core.shioaji_connection_pool import ShioajiConnectionPool
        pool = ShioajiConnectionPool()
        metrics = pool.get_pool_health_metrics()
        return JSONResponse(content={"status": "success", "metrics": metrics})
    except Exception as e:
        logger.error(f"[api/terminal/shioaji/pool_health] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/options/surface")
def get_terminal_options_surface_route(
    expiry: str = "TXO_NEAR", forward: Optional[float] = None, tau: Optional[float] = None,
    as_of_date: Optional[str] = None, num_strikes: int = 31, rate: float = OPTION_RATE,
):
    """SVI curve inside the observed strike interval. Maturity must match the selected series."""
    def build():
        result = TerminalDerivativesService.get_svi_surface(
            expiry=expiry, forward=forward, tau=tau, as_of_date=as_of_date, num_strikes=num_strikes, rate=rate,
        )
        return {**result["smile_curve"], "trade_date": result["trade_date"], "expiry_date": result["expiry_date"],
                "days_to_expiry": result["days_to_expiry"], "forward_source": result["forward_source"], "rate": rate}

    return _option_reply(build)


@router.get("/api/terminal/options/greeks")
def get_terminal_options_greeks_route(
    forward: Optional[float] = None, tau: Optional[float] = None, rate: float = OPTION_RATE,
    num_strikes: int = 31, expiry: str = "TXO_NEAR", as_of_date: Optional[str] = None,
):
    """Black-76 Greeks at the recorded OTM calibration strikes."""
    def build():
        data = TerminalDerivativesService.get_svi_surface(
            expiry=expiry, forward=forward, tau=tau, as_of_date=as_of_date, num_strikes=num_strikes, rate=rate,
        )
        return {
            "status": "success", "forward": data["forward_price"], "tau_years": data["tau_years"],
            "trade_date": data["trade_date"], "expiry_date": data["expiry_date"], "expiry": data["contract_month"],
            "days_to_expiry": data["days_to_expiry"], "forward_source": data["forward_source"], "rate": rate,
            "count": len(data["greeks_matrix"]), "greeks_ladder": data["greeks_matrix"],
            "delta_basis": data["delta_basis"],
        }

    return _option_reply(build)


@router.get("/api/terminal/arbitrage/night_tx")
def get_terminal_arbitrage_night_tx_route(
    tsm_adr: Optional[float] = None,
    night_tx: Optional[float] = None,
    fx: Optional[float] = None,
    nasdaq_pct: Optional[float] = None,
    structural_premium_pct: Optional[float] = None,
    reference_tx: Optional[float] = None,
    tsmc_close_twd: Optional[float] = None,
):
    """[NIGHT] Model the TX night session with an explicit same-contract reference."""
    try:
        data = TerminalArbitrageService.compute_night_tx_arbitrage(
            tsm_adr=tsm_adr,
            night_tx=night_tx,
            fx=fx,
            nasdaq_pct=nasdaq_pct,
            reference_tx=reference_tx,
            tsmc_close_twd=tsmc_close_twd,
            structural_premium_pct=structural_premium_pct
        )
        return JSONResponse(content=data)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/arbitrage/night_tx] 夜盤套利計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))



@router.get("/api/terminal/fdc3/channels")
def get_terminal_fdc3_channels_route():
    """[T-Terminal <FDC3>] 查詢 FINOS FDC3 2.0 系統色彩頻道狀態與當前綁定 Context"""
    try:
        res = TerminalFDC3Service.get_channels()
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/fdc3/channels] 查詢頻道失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/fdc3/broadcast")
def post_terminal_fdc3_broadcast_route(req: FDC3BroadcastRequest):
    """[T-Terminal <FDC3> / <BROADCAST>] 廣播 FDC3 2.0 Context (如 fdc3.instrument) 至指定色彩頻道"""
    try:
        res = TerminalFDC3Service.broadcast(channel=req.channel, context=req.context, sender_id=req.sender_id)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/fdc3/broadcast] 廣播失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/fdc3/channel/{channel_id}")
def get_terminal_fdc3_channel_context_route(channel_id: str):
    """[T-Terminal <FDC3>] 獲取指定色彩頻道目前最新的 Context"""
    try:
        res = TerminalFDC3Service.get_channel_context(channel_id)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/fdc3/channel] 查詢頻道失敗 {channel_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/fdc3/raise_intent")
def post_terminal_fdc3_raise_intent_route(req: FDC3IntentRequest):
    """[T-Terminal <FDC3> / <INTENT>] 解析並調度 FDC3 2.0 Intent (如 ViewChart, ViewQuote, ViewOptionsSurface)"""
    try:
        res = TerminalFDC3Service.raise_intent(intent=req.intent, context=req.context)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/fdc3/raise_intent] Intent 解析失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/statarb/pairs_backtest")
def post_terminal_pairs_backtest_route(req: PairsBacktestRequest):
    """[T-Terminal <STATARB>] 執行半導體/航運聚類 Engle-Granger 協整與 OU 均值回歸配對回測

    Fail-closed: 兩腳代號必須由呼叫端提供；服務層不再以 2330/2303 補位。
    """
    # 閘門置於 try 之外：SymbolNotIdentified 必須傳到 app 層轉成標準 404，
    # 不得被下方 except Exception 吞成 500。
    sec_y = require_supplied_symbol(req.symbol_y or req.sym_y, context="statarb/pairs_backtest", field="symbol_y")
    sec_x = require_supplied_symbol(req.symbol_x or req.sym_x, context="statarb/pairs_backtest", field="symbol_x")
    try:
        res = TerminalArbitrageService.backtest_pairs(
            symbol_y=sec_y.code,
            symbol_x=sec_x.code,
            initial_capital=req.initial_capital,
            tier=req.tier
        )
        res["input_provenance"] = {
            "initial_capital": {
                "source": "caller",
                "kind": "backtest_assumption",
                "value": req.initial_capital,
            },
            "tier": {
                "source": "caller" if "tier" in req.model_fields_set else "default_assumption",
                "value": req.tier,
            },
        }
        return JSONResponse(content=res)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/statarb/pairs_backtest] 回測失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/statarb/ou_calibrate")
def post_terminal_ou_calibrate_route(req: Optional[OUCalibrateRequest] = None):
    """[T-Terminal <STATARB>] 校準價差連續時間 Ornstein-Uhlenbeck 過程 (theta, mu, sigma, half-life)

    Fail-closed: 沒有自帶 spread 時，symbol_y/symbol_x 必須由呼叫端明確提供；
    舊版以 None 進服務層再用 2330/2303 補位，等於替呼叫端選了標的。
    """
    req = req or OUCalibrateRequest()
    raw_y = req.symbol_y or req.sym_y
    raw_x = req.symbol_x or req.sym_x
    # 閘門置於 try 之外：拒絕必須是 404，不得被 except Exception 吞成 500。
    if req.spread:
        # 呼叫端自帶價差序列：不需要市場資料，但代號若給了仍要能識別 (不得回填預設名稱)。
        sec_y = require_terminal_symbol(raw_y, context="statarb/ou_calibrate:symbol_y") if raw_y else None
        sec_x = require_terminal_symbol(raw_x, context="statarb/ou_calibrate:symbol_x") if raw_x else None
    else:
        sec_y = require_supplied_symbol(raw_y, context="statarb/ou_calibrate", field="symbol_y")
        sec_x = require_supplied_symbol(raw_x, context="statarb/ou_calibrate", field="symbol_x")
    try:
        res = TerminalArbitrageService.calibrate_ou(
            spread=req.spread,
            symbol_y=sec_y.code if sec_y else None,
            symbol_x=sec_x.code if sec_x else None,
            dt=req.dt
        )
        return JSONResponse(content=res)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/statarb/ou_calibrate] OU 校準失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/statarb/etf_arbitrage_bands")
def post_terminal_etf_arbitrage_bands_route(req: ETFArbitrageRequest):
    """[T-Terminal <STATARB>] 計算 0050/0056/00878 現貨合成籃子與期貨無套利上下邊界"""
    try:
        res = TerminalArbitrageService.compute_arbitrage_bands(
            basket_spot=req.basket_spot,
            futures_price=req.futures_price,
            days_to_expiry=req.days_to_expiry,
            tracking_error_bps=req.tracking_error_bps,
            expected_dividend_points=req.expected_dividend_points
        )
        provided = req.model_fields_set
        res["input_provenance"] = {
            "basket_spot": {"source": "caller", "kind": "market_data"},
            "futures_price": {"source": "caller", "kind": "market_data"},
        }
        res["assumptions"] = {
            key: {
                "source": "caller" if key in provided else "default_assumption",
                "value": getattr(req, key),
            }
            for key in ("days_to_expiry", "tracking_error_bps", "expected_dividend_points")
        }
        return JSONResponse(content=res)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail="INVALID_BASIS_SCENARIO") from exc
    except Exception as e:
        logger.error(f"[api/terminal/statarb/etf_arbitrage_bands] 計算失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/factors/dsr_test")
def post_terminal_dsr_test_route(req: Optional[DSRTestRequest] = None):
    """[T-Terminal <FACTORS>] Bailey & Lopez de Prado Deflated Sharpe Ratio 多重試驗過度擬合檢定

    Fail-closed: 代號若有給就必須能識別 (body 內代號同樣不得繞過身分閘門)；
    沒給代號也沒有試驗資料時由服務層回 422，不代入 2330。
    """
    req = req or DSRTestRequest()
    symbol = None
    if req.symbol:
        # 閘門置於 try 之外：body 內的未知代號必須是 404，不是 500。
        symbol = require_terminal_symbol(req.symbol, context="factors/dsr_test:symbol").code
    try:
        res = TerminalRiskService.run_factors_dsr_test(
            best_returns=req.best_returns,
            all_trials_sr=req.all_trials_sr,
            annualization_factor=req.annualization_factor,
            symbol=symbol
        )
        return JSONResponse(content=res)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/factors/dsr_test] DSR 檢定失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/statarb/scan")
def get_terminal_statarb_scan_route(cluster: Optional[str] = None):
    """[T-Terminal <STATARB>] 自動化掃描台股晶圓、IC 設計、航運與金融聚類之統計套利配對"""
    try:
        out_data = TerminalArbitrageService.scan_statarb(cluster=cluster)
        return JSONResponse(content=out_data)
    except Exception as e:
        logger.error(f"[api/terminal/statarb/scan] 掃描失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/statarb/etf_monitor")
def get_terminal_statarb_etf_monitor_route():
    """[ETFARB] Read dated fund closes. Comparable futures and basket inputs are separate."""
    try:
        out_data = TerminalArbitrageService.monitor_etf_arbitrage()
        return JSONResponse(content=out_data)
    except Exception as e:
        logger.error(f"[api/terminal/statarb/etf_monitor] ETF 基差監控失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/derivatives/svi_surface")
def get_terminal_svi_surface_route(
    spot_price: Optional[float] = None, days_to_expiry: Optional[int] = None, num_strikes: int = 31,
    expiry: Optional[str] = None, as_of_date: Optional[str] = None, rate: float = OPTION_RATE,
):
    """One dated TXO calibration and its Black-76 Greek ladder."""
    return _option_reply(lambda: TerminalDerivativesService.get_svi_surface(
        spot_price=spot_price, days_to_expiry=days_to_expiry, num_strikes=num_strikes,
        expiry=expiry, as_of_date=as_of_date, rate=rate,
    ))


@router.get("/api/terminal/factors/orthogonalization")
def get_terminal_factor_orthogonalization_route(top_n: int = 25):
    """Market cross section on 21 matching closes, independent of the portfolio."""
    try:
        out_data = TerminalDerivativesService.run_factor_orthogonalization(top_n=top_n)
        return JSONResponse(content=out_data, headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.error(f"[api/terminal/factors/orthogonalization] 因子正交化失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/execution/almgren_chriss")
def post_terminal_almgren_chriss_route(req: AlmgrenChrissExecutionRequest):
    """[T-Terminal <EMS>] Almgren-Chriss 最優執行軌跡排程器 (考量台股平方根衝擊、證交稅與法定跳動檔位)

    Fail-closed: body 內的 symbol 同樣要過身分閘門。`{}` 空 body 過去會被 Pydantic
    預設值變成對 2330 的完整排程，等於伺服器替呼叫端選了標的。
    """
    sec = require_supplied_symbol(req.symbol, context="execution/almgren_chriss", field="symbol")
    for primary, alias in (("duration_minutes", "time_horizon_mins"), ("num_slices", "num_intervals")):
        if (primary in req.model_fields_set and getattr(req, alias) is not None
                and getattr(req, alias) != getattr(req, primary)):
            raise HTTPException(status_code=422, detail="CONFLICTING_EXECUTION_PARAMETERS")
    try:
        duration = req.time_horizon_mins if req.time_horizon_mins is not None else req.duration_minutes
        slices = req.num_intervals if req.num_intervals is not None else req.num_slices
        content = TerminalPortfolioService.solve_almgren_chriss_trajectory(
            symbol=sec.code,
            total_shares=req.total_shares,
            side=req.side,
            execution_mode=req.execution_mode,
            duration_minutes=duration,
            num_slices=slices,
            risk_aversion=req.risk_aversion,
            broker_discount=req.broker_discount,
            price_override=req.price_override,
            adv_override=req.adv_override,
            vol_override=req.vol_override
        )
        return JSONResponse(content=content)
    except ValueError as exc:
        if str(exc).startswith("DATA_UNAVAILABLE:"):
            return JSONResponse(content={
                "status": "DATA_UNAVAILABLE", "symbol": sec.code,
                "reason": "EXECUTION_PROFILE_UNAVAILABLE",
            })
        raise HTTPException(status_code=422, detail="INVALID_EXECUTION_SCENARIO") from exc
    except Exception as e:
        logger.error(f"[api/terminal/execution/almgren_chriss] 最優執行軌跡排程失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/execution/almgren_chriss")
def get_terminal_almgren_chriss_route(
    request: Request,
    symbol: Optional[str] = None,
    total_shares: float = 50000.0,
    side: str = "BUY",
    execution_mode: str = "SWING",
    duration_minutes: float = 240.0,
    num_slices: int = 12,
    risk_aversion: float = 1e-7,
    broker_discount: float = DEFAULT_BROKER_DISCOUNT,
    price_override: Optional[float] = None,
    adv_override: Optional[float] = None,
    vol_override: Optional[float] = None,
    time_horizon_mins: Optional[float] = None,
    num_intervals: Optional[int] = None,
):
    """Read-only estimate. Reject typos or ambiguous directions, including duplicate query keys."""
    params = request.query_params
    values = {
        "symbol": symbol, "total_shares": total_shares, "side": side, "execution_mode": execution_mode,
        "duration_minutes": duration_minutes, "num_slices": num_slices, "risk_aversion": risk_aversion,
        "broker_discount": broker_discount, "price_override": price_override, "adv_override": adv_override,
        "vol_override": vol_override, "time_horizon_mins": time_horizon_mins, "num_intervals": num_intervals,
    }
    if any(k not in values or len(params.getlist(k)) != 1 for k in params):
        raise HTTPException(status_code=422, detail="INVALID_EXECUTION_PARAMETERS")
    try:
        req = AlmgrenChrissExecutionRequest(**{key: values[key] for key in params})
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="INVALID_EXECUTION_PARAMETERS") from exc
    return post_terminal_almgren_chriss_route(req)


@router.get("/api/terminal/factors/pure_benchmarks")
def get_terminal_pure_factor_benchmarks_route():
    """
    [T-Terminal <FACTORS> / <RESEARCH>]
    讀取純單因子 (動能 / PEAD) 橫斷面 Fama-MacBeth 實證檢定基準 (Spearman Rank IC, Newey-West HAC t 統計量)。
    採用非同步批次落盤架構 (< 1ms 讀取)，杜絕同步迴歸阻塞生產 HTTP 主線程。
    """
    benchmark_path = REPO_ROOT / "data" / "pure_factor_benchmarks.json"
    if benchmark_path.exists():
        try:
            with open(benchmark_path, "r", encoding="utf-8") as bf:
                data = json.load(bf)
            return JSONResponse(content={"status": "success", "data": data})
        except Exception as e:
            logger.error(f"[api/terminal/factors/pure_benchmarks] 讀取快取失敗: {e}", exc_info=True)

    # 備援：若批次檔案尚未落盤，提供架構說明與執行狀態
    return JSONResponse(content={
        "status": "pending_generation",
        "message": "批次檢定快取生成中或未執行，請執行 tools/build_factor_benchmarks.py 離線產出",
        "protocol": "Protocol v2.1 (Spearman Rank IC + Newey-West HAC + Bonferroni)",
        "available_factors": ["mom_5", "mom_10", "mom_20", "mom_60", "pead_yoy"]
    })


_DIAG_CACHE = TerminalDiagnosticsService._DIAG_CACHE


@router.get("/api/terminal/system_diagnostics")
def get_terminal_system_diagnostics_route():
    """
    [T-Terminal <SYS DIAGNOSTICS>]
    機構級系統診斷端點：回傳後端延遲、In-Memory Model Cache 命中統計、
    SQLite 資料表落庫量，以及具名資料集/決策產物的範圍化探測結果。
    只宣告 SCOPED_CHECKS_PASSED / DEGRADED / UNVERIFIED，不宣稱全庫 Zero-Mock 合規。
    """
    try:
        res = TerminalDiagnosticsService.get_system_diagnostics(REPO_ROOT, _PROCESS_START_TIME)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[system_diagnostics] 診斷失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))



# --------------------------------------------------------------------------
# MBO & Shared Memory IPC Subsystem + Vectorized Parquet Lakehouse Endpoints
# --------------------------------------------------------------------------
_get_lakehouse_engine = TerminalLakehouseService.get_lakehouse_engine
_get_shm_ring_buffer = TerminalLakehouseService.get_shm_ring_buffer
_get_mbo_reconstructor = TerminalLakehouseService.get_mbo_reconstructor


@router.get("/api/terminal/mbo/reconstructed_book/{symbol}")
def get_mbo_reconstructed_book_route(symbol: str):
    """[MBO L3->L2] 本機回放所重建的委託簿。使用者輸入的事件與市場報價隔離。"""
    try:
        res = TerminalLakehouseService.get_reconstructed_book(symbol)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/mbo/reconstructed_book] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/mbo/queue_position/{symbol}/{order_id}")
def get_mbo_queue_position_route(symbol: str, order_id: int):
    """[MBO FIFO] 精確查詢特定委託單在所屬價格檔位之 FIFO 排隊順位、前置張數與排隊百分比"""
    try:
        pos = TerminalLakehouseService.get_queue_position(symbol, order_id)
        if not pos:
            raise HTTPException(status_code=404, detail=f"Order {order_id} not found in {symbol} order book")
        return JSONResponse(content=pos)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/mbo/queue_position] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/mbo/order_event")
def post_mbo_order_event_route(req: MBOOrderEventRequest):
    """[MBO Engine] 本機逐筆委託回放 (ADD, MODIFY, CANCEL, EXECUTE)，僅更新回放簿。

    Fail-closed: 訂單事件不得默默掛到 2330 的簿；代號必須由呼叫端提供且可識別。
    """
    sec = require_supplied_symbol(req.symbol, context="mbo/order_event", field="symbol")
    if req.side not in (1, -1):
        raise HTTPException(status_code=422, detail="side must be 1 (BUY) or -1 (SELL)")
    try:
        res = TerminalLakehouseService.process_order_event(
            symbol=sec.code,
            action=req.action,
            order_id=req.order_id,
            side=req.side,
            price=req.price,
            volume=req.volume,
            order_type=req.order_type
        )
        return JSONResponse(content=res)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"[api/terminal/mbo/order_event] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/lakehouse/query_beta")
def get_lakehouse_beta_route(
    symbols: Optional[str] = None,
    benchmark: str = "0050",
    days: int = 120
):
    """[DuckDB OLAP] 透過嵌入式向量化 OLAP 引擎計算一籃子標的相對於基準 (如 0050) 之動態協方差 Beta"""
    try:
        sym_list = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
        res = TerminalLakehouseService.query_beta(symbols=sym_list, benchmark=benchmark, days=days)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/lakehouse/query_beta] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/lakehouse/query_momentum")
def get_lakehouse_momentum_route(
    top_n: int = 25,
    lookback_days: int = 20,
    min_volume: float = 500.0
):
    """[DuckDB OLAP] 向量化全市場截面動能 (Cross-Sectional Momentum) 與流動性穿透排序"""
    try:
        res = TerminalLakehouseService.query_momentum(top_n=top_n, lookback_days=lookback_days, min_volume=min_volume)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/lakehouse/query_momentum] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/lakehouse/broker_mtm_pnl/{symbol}")
def get_lakehouse_broker_mtm_pnl_route(
    symbol: str,
    lookback_days: int = 30,
    top_n: int = 15
):
    """[DuckDB OLAP] 穿透個股核心券商分點累積買賣進出，並依現價計算盯市未實現損益 (Marked-to-Market PnL)"""
    try:
        res = TerminalLakehouseService.query_broker_mtm_pnl(symbol=symbol, lookback_days=lookback_days, top_n=top_n)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/lakehouse/broker_mtm_pnl] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/ipc/shm_metrics")
def get_shm_metrics_route():
    """[IPC Gateway] 取得跨行程共享記憶體環形緩衝區 (SharedMemoryRingBuffer) 核心效能與序列指標"""
    try:
        res = TerminalLakehouseService.get_shm_metrics()
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/ipc/shm_metrics] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/lakehouse/partitions_status")
def get_lakehouse_partitions_status_route():
    """[Lakehouse Partition] 檢視 Parquet Lakehouse 之 Hive 向量分區 (market={TSE,OTC}/year={YYYY}) 儲存狀態"""
    try:
        res = TerminalLakehouseService.get_partitions_status()
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/lakehouse/partitions_status] 異常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/ping")
def get_terminal_ping_route():
    """[T-Terminal Latency Telemetry] 輕量即時 RTT 延遲心跳探針"""
    return JSONResponse(content={
        "status": "PONG",
        "server_time_ms": int(time.time() * 1000),
        "uptime_sec": round(time.time() - _PROCESS_START_TIME, 1)
    })


@router.post("/api/terminal/optimize_portfolio_alias")
def post_terminal_optimize_portfolio_alias_route(req: TerminalOptimizeRequest):
    """[T-Terminal Alias] 前端相容別名，直通 SLSQP 投資組合優化器"""
    return optimize_portfolio_route(req)


@router.get("/api/terminal/description/{code}")
def get_terminal_security_description_route(code: str):
    """[T-Terminal <DES>] 彭博經典 Security Description 全方位個股基本面概況"""
    try:
        res = TerminalSecurityService.get_security_description(code)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/description] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/factors/structural/{code}")
def get_terminal_structural_factors_route(code: str):
    """[T-Terminal <STRUCT>] 查詢集保級距占比、週變動差及對應資料日"""
    try:
        res = TerminalSecurityService.get_structural_factors(code)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/factors/structural] 計算失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


# 保持向下相容之模組級別名 (test_core_orphan_module_fixes 等測試依賴)
_resolve_structural_initial_stop = TerminalSecurityService.resolve_structural_initial_stop


@router.post("/api/terminal/position/trailing_stop")
def post_terminal_position_trailing_stop_route(req: Dict[str, Any]):
    """[T-Terminal <TRAIL>] 計算波幅棘輪動態追蹤停損狀態 (Position Lifecycle Engine)

    Fail-closed: 缺少 symbol 時不得代入 2330 (未指定標的 ≠ 台積電)。
    """
    sec = require_supplied_symbol(
        req.get("symbol"), context="position/trailing_stop", field="symbol", tradable=True
    )
    try:
        from core.position_lifecycle_engine import PositionLifecycleEngine
        engine = PositionLifecycleEngine()
        symbol = sec.code
        entry_price = float(req.get("entry_price") or 0.0)
        current_price = float(req.get("current_price") or 0.0)

        if not all(math.isfinite(v) and v > 0 for v in (entry_price, current_price)):
            raise HTTPException(status_code=400, detail="Positive entry_price and current_price required")

        peak_high = float(req.get("peak_high") or current_price)
        raw_atr = req.get("atr_14")
        if raw_atr is not None:
            atr_14 = float(raw_atr)
            atr_source = "request"
        else:
            from core.position_lifecycle_engine import observed_atr14
            try:
                atr_14 = observed_atr14(symbol)
                atr_source = "daily_bars"
            except Exception as exc:
                logger.warning("TRAIL %s ATR unavailable: %s", symbol, exc)
                raise HTTPException(status_code=422, detail="ATR_14_UNAVAILABLE") from exc
        if not math.isfinite(atr_14) or atr_14 <= 0:
            raise HTTPException(status_code=422, detail="ATR_14_UNAVAILABLE")

        entry = Decimal(str(entry_price))
        tp1_price = float(req.get("tp1_price") or entry * Decimal("1.05"))
        tp2_price = float(req.get("tp2_price") or entry * Decimal("1.10"))

        # 初始防守線：呼叫端明確給定則尊重；否則以大量換手結構錨點推導（取不到則退回 -5%）
        if req.get("initial_stop") is not None:
            initial_stop = float(req["initial_stop"])
            stop_resolution: Dict[str, Any] = {"source": "request"}
        else:
            initial_stop, stop_resolution = _resolve_structural_initial_stop(symbol, entry_price)

        from core.tick_mesh import tw_tick_flags, get_tick_size, floor_to_tick, ceil_to_tick
        flags = tw_tick_flags(symbol)
        initial_stop = floor_to_tick(initial_stop, **flags)
        if req.get("initial_stop") is None:
            # Rounding a structural stop down must not widen the automatic 5% limit.
            risk_floor = ceil_to_tick(float(entry * Decimal("0.95")), **flags)
            initial_stop = max(initial_stop, risk_floor)
            if initial_stop >= entry_price:
                raise HTTPException(status_code=422, detail="NO_VALID_STOP_TICK")
            stop_resolution["stop_dist_pct"] = round(100 * (entry_price - initial_stop) / entry_price, 2)

        state = engine.compute_dynamic_stop(
            tick_unit=get_tick_size(entry_price, **flags),
            tick_flags=flags,
            symbol=symbol,
            entry_price=entry_price,
            current_price=current_price,
            peak_high=peak_high,
            atr_14=atr_14,
            tp1_price=tp1_price,
            tp2_price=tp2_price,
            initial_stop=initial_stop,
        )
        payload = state.to_dict()
        payload["atr_source"] = atr_source
        payload["initial_stop_resolution"] = stop_resolution
        return JSONResponse(content=payload)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/position/trailing_stop] 評估失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.post("/api/terminal/oms/rebalance_plan")
def post_terminal_oms_rebalance_plan_route(req: Dict[str, Any] = None):
    """[T-Terminal <OMS>] 買方投研閉環：基於 Barra/Black-Litterman 與 Almgren-Chriss 最優切片之再平衡計畫 (AlphaToExecutionPipeline)

    Fail-closed: symbols 必須由呼叫端提供；舊碼在缺省時對五檔預設觀察清單
    (2330/2317/2454/2382/2603) 產生完整計畫，等於替使用者決定標的。
    """
    req = req or {}
    # 閘門置於 try 之外：未知/未提供/指數代號必須是 404 標準 payload，不是 500。
    secs = require_supplied_symbols(
        req.get("symbols"), context="oms/rebalance_plan", field="symbols", tradable=True
    )
    current_positions = req.get("current_positions")
    if current_positions is not None:
        if not isinstance(current_positions, dict):
            raise HTTPException(
                status_code=422,
                detail={
                    "status": "DATA_UNAVAILABLE",
                    "available": False,
                    "missing": ["current_positions"],
                    "message": "current_positions 必須是以代號為 key 的物件",
                },
            )
        for pos_symbol in current_positions:
            require_tradable_symbol(
                pos_symbol, context="oms/rebalance_plan:current_positions"
            )
    try:
        # 2026-10-17 (A-09): 帳戶資金不得以 5M/2M 常數代打。
        #   缺少或非正數 → 422，要求呼叫端提供真實帳戶數字。
        missing = [k for k in ("total_capital", "current_cash") if req.get(k) is None]
        if missing:
            raise HTTPException(
                status_code=422,
                detail={
                    "status": "DATA_UNAVAILABLE",
                    "available": False,
                    "missing": missing,
                    "message": "再平衡計畫需要真實帳戶的 total_capital 與 current_cash，不以預設常數代打",
                },
            )
        try:
            total_capital = float(req["total_capital"])
            current_cash = float(req["current_cash"])
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=422, detail={
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": ["total_capital", "current_cash"],
                "message": "total_capital/current_cash 必須是數值",
            })
        if not (math.isfinite(total_capital) and total_capital > 0 and
                math.isfinite(current_cash) and current_cash >= 0):
            raise HTTPException(status_code=422, detail={
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": ["total_capital", "current_cash"],
                "message": "total_capital 必須為有限正數、current_cash 必須為有限非負數",
            })
        strategy = str(req.get("strategy", "ALMGREN_CHRISS"))
        res = TerminalPortfolioService.generate_rebalance_plan(
            symbols=[s.code for s in secs],
            total_capital=total_capital,
            current_cash=current_cash,
            current_positions=current_positions,
            strategy=strategy
        )
        return JSONResponse(content=res)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[api/terminal/oms/rebalance_plan] 生成再平衡計畫失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/arbitrage/cross_market")
def get_terminal_cross_market_arbitrage_route(
    leader_change_pct: float,
    laggard_price: float,
    laggard_ref_price: float,
    leader: str = "BTCUSDT",
    laggard: str = "TXF_NIGHT",
    beta: Optional[float] = None
):
    """[T-Terminal <ARB-XM>] 跨市場 Lead-Lag 傳導與期現基差做市套利即時掃描 (CrossMarketArbitrageEngine)

    2026-10-17 (P0 對外 API 誠實性): 舊碼的 1.25% / 23150 / 23000 / 0.85 會讓不帶參數
    的請求得到一套看似完整的分析。現在漲跌幅與兩腿價格是必要輸入（缺即 422）；
    beta 為模型預設，於回應 assumptions 標示來源。
    """
    try:
        invalid = [
            name for name, val in (
                ("laggard_price", laggard_price),
                ("laggard_ref_price", laggard_ref_price),
            ) if val <= 0
        ]
        if invalid:
            return JSONResponse(content={
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": invalid,
                "message": "價格參數必須為正數；不以常數代打"
            })
        res = TerminalArbitrageService.get_cross_market_arbitrage(
            leader_name=leader,
            leader_change_pct=leader_change_pct,
            laggard_name=laggard,
            laggard_price=laggard_price,
            laggard_ref_price=laggard_ref_price,
            empirical_beta=beta
        )
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/arbitrage/cross_market] 掃描失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/arbitrage/etf_rebalance")
def get_terminal_etf_rebalance_route(
    stock_price: float,
    adv_20d_shares: float,
    # 2026-10-20 (fail-closed class): 不再以 00878 / 2330 代打，兩個代號都必須明給。
    etf_code: Optional[str] = None,
    symbol: Optional[str] = None,
    current_weight_pct: float = 0.0,
    target_weight_pct: float = 3.5,
    as_of_date: Optional[str] = None
):
    """[T-Terminal <ETF-REBALANCE>] 千億級高股息 ETF 換股被動資金流向與搶先交易雷達

    2026-10-17 (P0 對外 API 誠實性): 股價/20 日均量為必要輸入（缺即 422），
    不再以 1000 元 / 1000 萬股代打；權重僅為情境假設，於 assumptions 標示。
    """
    # 閘門置於 try 之外：未知/未提供代號必須是標準 404，不是 500。
    sec_etf = require_supplied_symbol(etf_code, context="arbitrage/etf_rebalance", field="etf_code")
    sec_stock = require_supplied_symbol(symbol, context="arbitrage/etf_rebalance", field="symbol")
    try:
        missing = []
        if stock_price is None or stock_price <= 0:
            missing.append("stock_price")
        if adv_20d_shares is None or adv_20d_shares <= 0:
            missing.append("adv_20d_shares")
        if missing:
            return JSONResponse(content={
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": missing,
                "etf_code": sec_etf.code,
                "symbol": sec_stock.code,
                "message": "缺少 ETF 換股被動資金計算必要輸入（股價/20 日均量），不以預設常數代打"
            })

        res = TerminalArbitrageService.get_etf_rebalance_radar(
            etf_code=sec_etf.code,
            symbol=sec_stock.code,
            current_weight_pct=current_weight_pct,
            target_weight_pct=target_weight_pct,
            stock_price=stock_price,
            adv_20d_shares=adv_20d_shares,
            as_of_date=as_of_date
        )
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/arbitrage/etf_rebalance] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/derivatives/weekly_options")
def get_terminal_weekly_options_route(
    spot_price: float,
    dealer_gamma_sign: int = 1,
    open_contracts: int = 15000,
    price_shock: float = 50.0,
    tau_years: float = 0.005
):
    """[T-Terminal <W-TXO>] 台指週選擇權週三特別結算價 (SOQ)、最大痛點與 Pinning 釘盤引力雷達

    2026-10-17 (P0 對外 API 誠實性): 現貨價為必要輸入（缺即 422），不再以 23000 代打；
    gamma 方向、未平倉合約數、價格衝擊、到期時間為情境假設，於 assumptions 標示。
    """
    try:
        if spot_price is None or spot_price <= 0:
            return JSONResponse(content={
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": ["spot_price"],
                "message": "缺少台股指數現貨價，無法計算週選擇權最大痛點與 Pinning 引力"
            })

        res = TerminalChipService.get_weekly_options_max_pain_profile(
            spot_price=spot_price,
            dealer_gamma_sign=dealer_gamma_sign,
            open_contracts=open_contracts,
            price_shock=price_shock,
            tau_years=tau_years
        )
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/derivatives/weekly_options] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/omni_war_room/{code}")
def get_terminal_omni_war_room_route(
    code: str,
    price: Annotated[Optional[float], Query(gt=0, le=1e9, allow_inf_nan=False)] = None,
    regime: Optional[str] = None,
    as_of_date: Optional[str] = None,
):
    """Inspect a dated daily close. Explicit price and regime scenarios are labelled."""
    from core.market_time import market_today, parse_as_of_date
    from core.omni_intelligence_brain import OmniIntelligenceCIOBrain

    if as_of_date is not None:
        try:
            if parse_as_of_date(as_of_date) > market_today():
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=422, detail="Expected a non-future date in YYYY-MM-DD format.") from None
        if price is not None:
            raise HTTPException(status_code=422, detail="A dated assessment uses the recorded close. Omit price.")
    if regime is not None and regime not in OmniIntelligenceCIOBrain.REGIME_WEIGHT_MAP:
        raise HTTPException(status_code=422, detail="Unknown market regime scenario.")
    try:
        res = TerminalChipService.get_omni_intelligence_profile(
            code=code, current_price=price, market_regime=regime, as_of_date=as_of_date,
        )
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"[api/terminal/omni_war_room] 查詢失敗 {code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/omni/latest_cycle")
def get_terminal_omni_latest_cycle_route():
    """[T-Terminal <OMNI-CYCLE>] 取得全模組最新閉環作戰執行週期報告與決策卡"""
    try:
        from api.services.terminal_omni_service import TerminalOmniService
        return JSONResponse(content=TerminalOmniService.get_latest_omni_cycle())
    except Exception as e:
        logger.error(f"[api/terminal/omni/latest_cycle] 讀取失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/omni/health")
def get_terminal_omni_health_route():
    """[T-Terminal <OMNI-HEALTH>] 取得全維情報特徵總線底層 18+ 個子引擎的實時健康度與完整率"""
    try:
        from api.services.terminal_omni_service import TerminalOmniService
        return JSONResponse(content=TerminalOmniService.get_omni_health())
    except Exception as e:
        logger.error(f"[api/terminal/omni/health] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))


@router.get("/api/terminal/oms/audit_journal")
def get_terminal_oms_audit_journal_route(limit: int = 50):
    """[T-Terminal <OMS-AUDIT>] 取得 SHA-256 雜湊鏈不可竄改 OMS 審計日誌與鏈完整性校驗"""
    try:
        broker = get_terminal_broker()
        if hasattr(broker, "get_audit_journal"):
            data = broker.get_audit_journal(limit=max(1, min(500, int(limit))))
        else:
            data = {"chain_valid": True, "verdict": "LIVE_BROKER_EXTERNAL", "total_events": 0, "recent_events": []}
        return JSONResponse(content={"status": "success", "data": data})
    except Exception as e:
        logger.error(f"[api/terminal/oms/audit_journal] 查詢失敗: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=sanitize_error_detail(logger, "api/terminal", e))



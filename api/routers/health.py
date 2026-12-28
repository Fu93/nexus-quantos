# -*- coding: utf-8 -*-
"""
api/routers/health.py
Health, diagnostic probes, and system schedules endpoints.
Zero-emoji compliant.
"""
import os
import sys
import re
import json
import time
import asyncio
import importlib.util
import logging
import subprocess
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("twquant.api.health")

from api.database import db_query
from core.paths import PRICE_CACHE_DIR, FROZEN_DEMO

router = APIRouter(tags=["health"])
REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_SCHEDULE_LABELS = {
    "Crypto_0830": "加密自動流 · 晨",
    "Crypto_1430": "加密自動流 · 午",
    "Crypto_2230": "加密自動流 · 晚",
    "Crypto_PaperDaily_0100": "加密紙上交易日誌",
    "Crypto_Weekly_1800": "加密前向驗證週報",
    "TW_ChipScan_0805": "台股主力籌碼掃描",
    "TW_Dashboard_1435": "台股深度整合總覽",
    "TW_FundRefresh_1030UK": "台股籌碼面刷新",
    "TW_Intraday_0255UK": "台股盤中提醒 · 早",
    "TW_Intraday_0425UK": "台股盤中提醒 · 午",
    "TW_Premarket_0030UK": "台股盤前情報晨報",
}


_SCHEDULES_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_SCHEDULES_LOCK = threading.Lock()
_SCHEDULES_TTL = 60.0


def _query_registered_schedules() -> List[Dict[str, Any]]:
    if sys.platform != "win32":
        return []
    now = time.time()
    with _SCHEDULES_LOCK:
        if _SCHEDULES_CACHE["data"] is not None and (now - _SCHEDULES_CACHE["ts"]) < _SCHEDULES_TTL:
            return _SCHEDULES_CACHE["data"]
    ps = (
        "Get-ScheduledTask -TaskName Crypto_*,TW_* -ErrorAction SilentlyContinue | "
        "ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; "
        "$n = if($i.NextRunTime){$i.NextRunTime.ToString('yyyy-MM-ddTHH:mm:ss')}else{$null}; "
        "$l = if($i.LastRunTime){$i.LastRunTime.ToString('yyyy-MM-ddTHH:mm:ss')}else{$null}; "
        "[PSCustomObject]@{ name=$_.TaskName; next=$n; last=$l; "
        "result=$i.LastTaskResult; state=[string]$_.State } } | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        raw = proc.stdout.strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        rows = []
        for d in data:
            name = d.get("name")
            if name not in _SCHEDULE_LABELS:
                continue
            rows.append({
                "task": name,
                "label": _SCHEDULE_LABELS[name],
                "next_run": d.get("next"),
                "last_run": d.get("last"),
                "last_result": d.get("result"),
                "state": d.get("state"),
            })
        rows.sort(key=lambda r: str(r["next_run"] or ""))
        with _SCHEDULES_LOCK:
            _SCHEDULES_CACHE["ts"] = time.time()
            _SCHEDULES_CACHE["data"] = rows
        return rows
    except Exception:
        return []


_TEST_CACHE = {"ts": 0.0, "result": None}
_TEST_TTL = 1800  # 30 mins
_TEST_RUNNING = {"flag": False}
_TEST_LOCK = threading.Lock()
_PYTEST_HISTORY_FILE = REPO_ROOT / "data" / "pytest_history.json"
_PYTEST_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)


def _append_pytest_history(result: dict) -> None:
    history = []
    try:
        if _PYTEST_HISTORY_FILE.exists():
            history = json.loads(_PYTEST_HISTORY_FILE.read_text(encoding="utf-8"))
    except Exception:
        history = []
    history.append({
        "date": result.get("last_run", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        "ok": result.get("ok", False),
        "passed": result.get("passed", 0),
        "failed": result.get("failed", 0),
    })
    history = history[-30:]
    try:
        _PYTEST_HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _load_pytest_history() -> list:
    try:
        if _PYTEST_HISTORY_FILE.exists():
            return json.loads(_PYTEST_HISTORY_FILE.read_text(encoding="utf-8"))[-7:]
    except Exception:
        pass
    return []


def _is_running_inside_pytest() -> bool:
    argv = " ".join(sys.argv)
    return ("pytest" in argv) or ("py.test" in argv)


FAST_TESTS = (
    "tests/test_core_invariants.py",
    "tests/test_oms_cash_conservation.py",
    "tests/test_db_helper.py",
)


def _run_pytest(env: dict) -> None:
    try:
        out = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-m", "not live_data", *FAST_TESTS],
            capture_output=True, text=True, timeout=300,
            cwd=str(REPO_ROOT),
            env=env,
        )
        text = (out.stdout or "") + (out.stderr or "")
        m_pass = re.findall(r"(\d+) passed", text)
        m_fail = re.findall(r"(\d+) failed", text)
        passed = int(m_pass[-1]) if m_pass else 0
        failed = int(m_fail[-1]) if m_fail else 0
        lines = [ln for ln in text.strip().splitlines() if ln.strip()]
        result = {
            "passed": passed,
            "failed": failed,
            "total": passed + failed,
            "ok": (out.returncode == 0 and failed == 0 and passed > 0),
            "last_run": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "detail": lines[-1] if lines else "無輸出",
        }
    except Exception as e:
        logger.warning("[api/health] pytest background probe failed: %s", e)
        result = {
            "passed": 0, "failed": 0, "total": 0, "ok": False,
            "last_run": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "detail": f"pytest 執行失敗 ({type(e).__name__})",
        }
    _TEST_CACHE["result"] = result
    _TEST_CACHE["ts"] = time.time()
    _TEST_RUNNING["flag"] = False
    _append_pytest_history(result)


def _running_placeholder(detail: str) -> dict:
    cached = _TEST_CACHE.get("result")
    return {
        "running": True,
        "ok": None,
        "passed": 0, "failed": 0, "total": 0,
        "last_run": cached["last_run"] if cached else None,
        "detail": detail,
    }


def _run_pytest_cached() -> dict:
    reason = None
    if FROZEN_DEMO:
        reason = "DEMO_MODE"
    elif not all((REPO_ROOT / name).is_file() for name in FAST_TESTS) or importlib.util.find_spec("pytest") is None:
        reason = "TEST_SUITE_NOT_INSTALLED"
    elif os.getenv("QUANTOS_OFFLINE") == "1":
        reason = "OFFLINE_MODE"
    if reason:
        return {"running": False, "ok": None, "passed": 0, "failed": 0,
                "total": 0, "last_run": None, "reason": reason, "detail": "Local tests not run"}
    now = time.time()
    cached = _TEST_CACHE.get("result")
    if cached is not None and now - _TEST_CACHE.get("ts", 0) < _TEST_TTL:
        return cached
    if os.environ.get("TWQ_PYTEST_RUNNING") == "1":
        return _running_placeholder("pytest 執行中（巢狀呼叫略過）")
    if _is_running_inside_pytest():
        return _running_placeholder("pytest 執行中（測試環境略過）")
    with _TEST_LOCK:
        if _TEST_RUNNING["flag"]:
            return _running_placeholder("pytest 正在背景執行中，稍候更新")
        _TEST_RUNNING["flag"] = True
    env = dict(os.environ)
    env["TWQ_PYTEST_RUNNING"] = "1"
    t = threading.Thread(target=_run_pytest, args=(env,), daemon=True)
    t.start()
    return _running_placeholder("pytest 正在背景執行中（首次執行需數秒至數分鐘）")


@router.get("/health")
async def health(request: Request):
    """
    純存活探測：不觸發 DB / 外部服務，供負載平衡與 Docker healthcheck 使用。
    若請求者為瀏覽器頁面導航（Accept: text/html），則回傳 SPA index.html。
    """
    accept = request.headers.get("accept", "")
    if "text/html" in accept and "application/json" not in accept:
        from api.routers.views import serve_index
        return serve_index()
    from api.middleware.security import APP_VERSION
    return {"status": "ok", "service": "nexus-quantos", "version": APP_VERSION}


@router.get("/api/schedules")
async def get_schedules():
    return JSONResponse(
        content={"status": "success", "data": await asyncio.to_thread(_query_registered_schedules)},
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/api/local/history")
def local_history(symbol: str | None = None):
    """Small read-only sample for installations without the Command Center."""
    from api.services.local_history import imported_securities
    from core.stock_history import resolve_codes

    headers = {"Cache-Control": "no-store"}
    if FROZEN_DEMO:
        return JSONResponse({"status": "unavailable", "data": None}, status_code=409, headers=headers)
    preferred = None
    if symbol is not None:
        try:
            if not re.fullmatch(r"[0-9]{4,6}[A-Z]?(?:\.TWO?)?", symbol):
                raise ValueError("INVALID_HISTORY_SYMBOL")
            preferred = next(iter(resolve_codes(symbol)))
        except ValueError:
            return JSONResponse({"status": "invalid", "data": None}, status_code=400, headers=headers)
    result = imported_securities(preferred=preferred)
    result["preferred"] = preferred
    return JSONResponse({"status": "success", "data": result}, headers=headers)


@router.get("/api/screen/inputs")
def screen_inputs(code: str):
    """Read only. Never use this endpoint to populate a cache or initiate a scan."""
    from core.scan_inputs import examine, symbols
    headers = {"Cache-Control": "no-store"}
    if FROZEN_DEMO:
        return JSONResponse({"status": "unavailable", "data": None, "reason": "FROZEN_DEMO"},
                            status_code=409, headers=headers)
    try:
        if not re.fullmatch(r"[1-8][0-9]{3}", code):
            raise ValueError("BAD_SYMBOL")
        symbols(code)
    except ValueError:
        return JSONResponse({"status": "invalid", "data": None, "reason": "INVALID_SCREEN_SYMBOL"},
                            status_code=400, headers=headers)
    try:
        return JSONResponse({"status": "success", "data": examine(code)}, headers=headers)
    except (LookupError, TypeError, ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        logger.warning("SCREEN_READ_FAILED %s", type(exc).__name__)
        return JSONResponse({"status": "unavailable", "data": None, "reason": "SCREEN_READ_FAILED"},
                            status_code=503, headers=headers)


@router.get("/api/health")
async def get_health():
    from api.data_bridge import get_system_health
    from api.services.report_health_service import build_report_health

    bridge_health = await asyncio.to_thread(get_system_health)
    report_health = await asyncio.to_thread(build_report_health, REPO_ROOT)
    def _scan_price_cache():
        price_cache_dir = PRICE_CACHE_DIR
        if price_cache_dir.exists():
            csvs = list(price_cache_dir.glob("*.csv"))
            if csvs:
                latest_file = max(csvs, key=os.path.getmtime)
                return datetime.fromtimestamp(os.path.getmtime(latest_file)).strftime("%Y-%m-%d %H:%M"), len(csvs)
        return "無資料", 0

    cache_mtime, cache_count = await asyncio.to_thread(_scan_price_cache)

    runs = await asyncio.to_thread(
        db_query,
        "SELECT run_date, finished_at, status, regime, signal_count, universe_size FROM pipeline_runs ORDER BY started_at DESC LIMIT 1"
    )
    last_run = runs[0] if runs else {}

    # 模型檔存在 != 推論能力可用；必須確認 xgboost 可 import 並連同 Purged-CV 血統與過期警告一併揭露。
    ml_provenance = None
    ml_available = False
    try:
        from taiwan_strategy.ml.alpha_model import model_capability
        ml_cap = await asyncio.to_thread(model_capability)
        ml_status = str(ml_cap.get("status") or "Unavailable")
        ml_available = bool(ml_cap.get("available"))
        raw_prov = ml_cap.get("provenance")
        if isinstance(raw_prov, dict):
            # Never expose absolute host filesystem path over public/authenticated JSON
            ml_provenance = {k: v for k, v in raw_prov.items() if k != "meta_path"}
            if "meta_path" in raw_prov and raw_prov["meta_path"]:
                ml_provenance["meta_file"] = Path(str(raw_prov["meta_path"])).name
    except Exception as exc:
        logger.warning("[api/health] ML 能力探測失敗: %s", exc)
        ml_status = "Unavailable (probe failed)"

    try:
        finmind_status = (
            "Installed"
            if importlib.util.find_spec("FinMind") is not None
            else "Not installed (Using CSV fallback)"
        )
    except Exception:
        finmind_status = "Not installed (Using CSV fallback)"

    db_ok = len(await asyncio.to_thread(db_query, "SELECT 1")) > 0

    # A missing/stale/failing data-chain or partial fundamentals report means the
    # overall health surface must not claim healthy, even if the old probes pass.
    overall_status = bridge_health["status"]
    if report_health.get("status") != "ok":
        overall_status = "degraded"

    from api.middleware.security import APP_VERSION
    pytest_hist = await asyncio.to_thread(_load_pytest_history)
    from api.services.local_history import imported_securities
    local_history = None if FROZEN_DEMO else await asyncio.to_thread(imported_securities)

    return {
        "status": "success",
        "data": {
            "version": APP_VERSION,
            "offline": FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1",
            "local_history": local_history,
            "price_cache_time": cache_mtime,
            "price_cache_count": cache_count,
            "db_status": "connected" if db_ok else "error",
            "pipeline_status": last_run.get("status", "未知"),
            "pipeline_last_run": last_run.get("finished_at", "未知"),
            "pipeline_regime": last_run.get("regime", "未知"),
            "pipeline_signal_count": last_run.get("signal_count", 0),
            "pipeline_universe_size": last_run.get("universe_size", 0),
            "ml_model_status": ml_status,
            "ml_model_available": ml_available,
            "ml_model_provenance": ml_provenance,
            "finmind_status": finmind_status,
            "status": overall_status,
            "data_health_status": report_health.get("status"),
            "data_health": report_health,
            "active_modules_count": bridge_health["active_modules_count"],
            "paper_only": bridge_health["paper_only"],
            "readiness": bridge_health["readiness"],
            "databases": bridge_health["databases"],
            "pytest": {**_run_pytest_cached(), "history": pytest_hist},
        }
    }


@router.get("/api/strategy_health")
async def get_strategy_health():
    import pandas as pd
    from taiwan_strategy.risk.drawdown_control import DrawdownGuard
    from taiwan_strategy.risk.health_monitor import HealthMonitor

    rows = await asyncio.to_thread(
        db_query,
        "SELECT date, exit_date, pnl_pct, confidence_effective, confidence, regime_at_entry, short, mid, long "
        "FROM trade_records WHERE pnl_pct IS NOT NULL AND exit_date IS NOT NULL ORDER BY exit_date, id"
    )
    closed_trades = pd.DataFrame(rows) if rows else pd.DataFrame()

    if closed_trades.empty:
        try:
            from core.paths import TRADE_RECORDS
            if TRADE_RECORDS.exists():
                closed_trades = await asyncio.to_thread(pd.read_csv, TRADE_RECORDS)
        except Exception as exc:
            # 2026-10-20 (靜默失效 BUILD): 健康監控的權益曲線完全依賴這份 CSV。
            # 舊碼裸 pass → 讀檔失敗被當成「沒有任何平倉交易」，
            # drawdown guard 因此永遠回報健康。
            logger.warning(
                "[strategy_health] 讀取 trade_records CSV 失敗，權益曲線將不含歷史交易 "
                "(%s: %s)", type(exc).__name__, exc,
            )

    closed_count = 0
    if not closed_trades.empty and "pnl_pct" in closed_trades.columns:
        try:
            closed_trades = closed_trades.copy()
            closed_trades["pnl_pct"] = pd.to_numeric(closed_trades["pnl_pct"], errors="coerce")
            closed_trades = closed_trades.dropna(subset=["pnl_pct"])
            if "exit_date" in closed_trades.columns:
                closed_trades = closed_trades.sort_values("exit_date", kind="stable")
            closed_count = len(closed_trades)
        except Exception:
            closed_count = 0

    has_closed = closed_count > 0

    if not has_closed:
        no_data_reasons = ["尚無已平倉交易紀錄，無法評估策略健康度 (INSUFFICIENT_DATA)"]
        return {
            "status": "success",
            "data": {
                "health_score": None,
                "status": "INSUFFICIENT_DATA",
                "sizing_multiplier": None,
                "closed_trades_count": 0,
                "metrics": {
                    "win_rate_short": None,
                    "win_rate_long": None,
                    "profit_factor_short": None,
                    "avg_pnl_short": None,
                    "consecutive_losses": None,
                    "high_conf_hit_rate": None,
                },
                "warnings": no_data_reasons,
                "last_updated": datetime.now().isoformat(),
                "has_closed_data": False,
                "closed_trade_count": 0,
                "score": None,
                "level": "INSUFFICIENT_DATA",
                "win_rate_short": None,
                "win_rate_long": None,
                "position_size_factor": None,
                "can_open_new": None,
                "drawdown_pct": None,
                "drawdown_state": "INSUFFICIENT_DATA",
                "avg_pnl_short": None,
                "profit_factor": None,
                "consecutive_losses": None,
                "reasons": no_data_reasons,
                "rolling_history": [],
            },
        }

    from api.services.equity_service import health_history
    nav_query = ("SELECT date, total_equity FROM demo_equity ORDER BY date" if FROZEN_DEMO
                 else "SELECT date, total_equity FROM portfolio_equity ORDER BY date")
    observations = await asyncio.to_thread(db_query, nav_query, strict=FROZEN_DEMO)
    daily, rolling_history = health_history(observations, closed_trades)
    cum_equity = daily[-1]["total_equity"] if daily else 0.0
    peak_eq = max((row["total_equity"] for row in daily), default=0.0)
    dd_guard = DrawdownGuard(peak_equity=peak_eq, current_equity=cum_equity)
    monitor = HealthMonitor(drawdown_guard=dd_guard)
    if not closed_trades.empty:
        monitor.record_trades_from_df(closed_trades)

    health_status = monitor.evaluate(equity=cum_equity)
    status_dict = health_status.to_dict()
    sizing_mult = status_dict["position_size_factor"]
    dd_pct = dd_guard.drawdown_pct if daily else None
    dd_state = dd_guard.state if daily else "UNAVAILABLE"
    can_open = status_dict.get("can_open_new") if daily else None
    if FROZEN_DEMO and daily:
        regime = await asyncio.to_thread(
            db_query, "SELECT regime FROM pipeline_runs ORDER BY run_date DESC LIMIT 1", strict=True,
        )
        if not regime or regime[0]["regime"] == "bear":
            can_open = False

    return {
        "status": "success",
        "data": {
            "health_score": status_dict["score"],
            "status": status_dict["level"],
            "sizing_multiplier": sizing_mult,
            "closed_trades_count": closed_count,
            "metrics": {
                "win_rate_short": status_dict["win_rate_short"],
                "win_rate_long": status_dict["win_rate_long"],
                "profit_factor_short": status_dict["profit_factor_short"],
                "avg_pnl_short": status_dict["avg_pnl_short"],
                "consecutive_losses": status_dict["consecutive_losses"],
                "high_conf_hit_rate": status_dict["high_conf_hit_rate"],
            },
            "warnings": status_dict["reasons"],
            "last_updated": status_dict["timestamp"] or datetime.now().isoformat(),

            # 前端 StratHealth.tsx 相容平鋪欄位
            "has_closed_data": has_closed,
            "closed_trade_count": closed_count,
            "score": status_dict["score"],
            "level": status_dict["level"],
            "win_rate_short": status_dict["win_rate_short"],
            "win_rate_long": status_dict["win_rate_long"],
            "position_size_factor": sizing_mult,
            "can_open_new": can_open,
            "drawdown_pct": round(float(dd_pct), 2) if dd_pct is not None else None,
            "drawdown_state": dd_state,
            "avg_pnl_short": status_dict["avg_pnl_short"],
            "profit_factor": status_dict.get("profit_factor_short", 1.0),
            "consecutive_losses": status_dict["consecutive_losses"],
            "reasons": status_dict["reasons"],
            "rolling_history": rolling_history,
            "daily_equity": daily[-120:],
        }
    }

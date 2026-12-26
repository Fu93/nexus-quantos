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


def _run_pytest(env: dict) -> None:
    FAST_TESTS = [
        "tests/test_core_invariants.py",
        "tests/test_oms_cash_conservation.py",
        "tests/test_db_helper.py",
    ]
    repo_root = Path(__file__).resolve().parent.parent.parent
    try:
        out = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-m", "not live_data", *FAST_TESTS],
            capture_output=True, text=True, timeout=300,
            cwd=str(repo_root),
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
    if FROZEN_DEMO:
        return {"running": False, "ok": None, "passed": 0, "failed": 0,
                "total": 0, "last_run": None, "detail": "Not run in demo mode"}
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

    return {
        "status": "success",
        "data": {
            "version": APP_VERSION,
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
        "SELECT date, exit_date, pnl_pct, confidence_effective, confidence, regime_at_entry, short, mid, long FROM trade_records WHERE pnl_pct IS NOT NULL ORDER BY date ASC"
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
            closed_count = len(closed_trades)
        except Exception:
            closed_count = 0

    # 依交易紀錄真實「倉位權重」計算歷史峰值與當前淨值（缺 position_value 時採保守 10% 單倉權重）
    start_capital = 1_000_000.0
    cum_equity = start_capital
    peak_eq = start_capital
    has_pos_val = (not closed_trades.empty) and ("position_value" in closed_trades.columns)
    if not closed_trades.empty and "pnl_pct" in closed_trades.columns:
        for idx in range(len(closed_trades)):
            row = closed_trades.iloc[idx]
            pnl_p = float(row["pnl_pct"])
            pos_v = float(row["position_value"]) if (has_pos_val and pd.notna(row["position_value"]) and float(row["position_value"]) > 0) else (cum_equity * 0.10)
            cum_equity = max(1.0, cum_equity + pos_v * (pnl_p / 100.0))
            if cum_equity > peak_eq:
                peak_eq = cum_equity

    dd_guard = DrawdownGuard(peak_equity=peak_eq, current_equity=cum_equity)
    monitor = HealthMonitor(drawdown_guard=dd_guard)
    if not closed_trades.empty:
        monitor.record_trades_from_df(closed_trades)

    health_status = monitor.evaluate(equity=cum_equity)
    status_dict = health_status.to_dict()
    sizing_mult = status_dict["position_size_factor"]
    dd_status = dd_guard.get_status() if hasattr(dd_guard, "get_status") else {}
    dd_pct = status_dict.get("drawdown_pct", dd_status.get("drawdown_pct", 0.0))
    dd_state = status_dict.get("drawdown_state", dd_status.get("state", "NORMAL"))
    can_open = status_dict.get("can_open_new", sizing_mult > 0)
    has_closed = closed_count > 0

    # Build rolling_history from closed trades if available (position-weighted + per-trade Sharpe scaling)
    rolling_history = []
    if not closed_trades.empty and "pnl_pct" in closed_trades.columns:
        w_size = 20
        cum_eq = start_capital
        # 依平均每筆持有天數推估年化交易頻率 (預設 5 日持倉 => 50 筆/年，而非錯誤套用日頻 252)
        est_trades_per_year = 50.0
        for idx in range(len(closed_trades)):
            row = closed_trades.iloc[idx]
            pnl_p = float(row["pnl_pct"])
            pos_v = float(row["position_value"]) if (has_pos_val and pd.notna(row["position_value"]) and float(row["position_value"]) > 0) else (cum_eq * 0.10)
            cum_eq = max(1.0, cum_eq + pos_v * (pnl_p / 100.0))
            window = closed_trades.iloc[max(0, idx - w_size + 1):idx + 1]
            pnls = window["pnl_pct"].values
            w_rate = float((pnls > 0).mean() * 100.0)
            std_pnl = float(pnls.std(ddof=1)) if len(pnls) > 1 else 0.0
            sh_val = float(pnls.mean() / std_pnl * (est_trades_per_year ** 0.5)) if std_pnl > 0 else 0.0
            d_val = str(row.get("exit_date") or row.get("date") or f"T+{idx}")[:10]
            rolling_history.append({
                "date": d_val,
                "win_rate_20t": round(w_rate, 1),
                "sharpe_20t": round(sh_val, 2),
                "equity": round(cum_eq, 2)
            })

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
            "drawdown_pct": round(float(dd_pct), 2),
            "drawdown_state": dd_state,
            "avg_pnl_short": status_dict["avg_pnl_short"],
            "profit_factor": status_dict.get("profit_factor_short", 1.0),
            "consecutive_losses": status_dict["consecutive_losses"],
            "reasons": status_dict["reasons"],
            "rolling_history": rolling_history[-60:],
        }
    }

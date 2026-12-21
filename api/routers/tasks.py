# -*- coding: utf-8 -*-
"""
api/routers/tasks.py
Process lifecycle management, background task execution, and pipeline history endpoints.
Zero-emoji compliant.
"""
import sys
from pathlib import Path
from fastapi import APIRouter, Depends

from api.database import db_query
from api.dependencies import (
    ProcessTaskManager,
    get_task_manager,
    TriggerResponse,
)

router = APIRouter(tags=["tasks"])


@router.post("/api/trigger/pipeline", response_model=TriggerResponse)
def trigger_pipeline(tm: ProcessTaskManager = Depends(get_task_manager)):
    ok, msg, log_file = tm.start_task(
        "pipeline",
        [sys.executable, "-u", "pipelines/pipeline.py"],
        Path("data/logs/live_pipeline.log"),
        "Daily Pipeline"
    )
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.post("/api/trigger/premarket", response_model=TriggerResponse)
def trigger_premarket(tm: ProcessTaskManager = Depends(get_task_manager)):
    ok, msg, log_file = tm.start_task(
        "premarket",
        [sys.executable, "-u", "pipelines/pre_market.py", "--push"],
        Path("data/logs/live_premarket.log"),
        "Premarket Brief"
    )
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.post("/api/trigger/scan_macd", response_model=TriggerResponse)
def trigger_scan_macd(tm: ProcessTaskManager = Depends(get_task_manager)):
    """手動觸發 MACD 策略全市場候選即時掃描並刷新快照"""
    ok, msg, log_file = tm.start_task(
        "scan_macd",
        [sys.executable, "-c", "from api.routers.signals import refresh_macd_candidates_cache; refresh_macd_candidates_cache(limit_universe=300, persist=True)"],
        Path("data/logs/live_scan_macd.log"),
        "MACD Candidates Scan"
    )
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.post("/api/trigger/backfill", response_model=TriggerResponse)
def trigger_backfill(tm: ProcessTaskManager = Depends(get_task_manager)):
    ok, msg, log_file = tm.start_task(
        "backfill",
        [sys.executable, "-u", "pipelines/auto_backfill.py", "--lookback", "30"],
        Path("data/logs/live_backfill.log"),
        "Auto Backfill"
    )
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.post("/api/trigger/data_chain", response_model=TriggerResponse)
def trigger_data_chain(tm: ProcessTaskManager = Depends(get_task_manager)):
    """手動觸發官方每日資料鏈同步 (TWSE / TPEx / MOPS / TAIFEX)"""
    ok, msg, log_file = tm.start_task(
        "data_chain",
        [sys.executable, "-u", "-m", "core.daily_data_chain"],
        Path("data/logs/live_data_chain.log"),
        "Official Daily Data Chain (TWSE/TPEx/TAIFEX)"
    )
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.post("/api/trigger/fundamentals", response_model=TriggerResponse)
def trigger_fundamentals(tm: ProcessTaskManager = Depends(get_task_manager)):
    """手動觸發全市場 ROE / Piotroski F-Score 基本面回填"""
    ok, msg, log_file = tm.start_task(
        "fundamentals",
        [sys.executable, "-u", "-m", "core.fundamentals_backfill", "--all", "--workers", "4"],
        Path("data/logs/live_fundamentals.log"),
        "Fundamentals Backfill (ROE/F-Score)"
    )
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.post("/api/trigger/weekend", response_model=TriggerResponse)
def trigger_weekend(tm: ProcessTaskManager = Depends(get_task_manager)):
    ok, msg, log_file = tm.start_task(
        "weekend",
        [sys.executable, "-u", "pipelines/crypto_weekly_validate.py"],
        Path("data/logs/live_weekend.log"),
        "Weekend Full Scan"
    )
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.post("/api/trigger/stop", response_model=TriggerResponse)
def trigger_stop(tm: ProcessTaskManager = Depends(get_task_manager)):
    """停止目前執行中的任務（Daily Pipeline / Premarket Brief 等）。"""
    ok, msg, log_file = tm.stop_task()
    return {"status": "success" if ok else "error", "message": msg, "log_file": log_file}


@router.get("/api/task/status")
def get_task_status(tm: ProcessTaskManager = Depends(get_task_manager)):
    """回傳目前任務執行狀態、剩餘時間估算與真實進度。"""
    return tm.get_status()


@router.get("/api/pipeline_runs")
def get_pipeline_runs():
    """查詢最近 20 次 Pipeline 執行記錄。"""
    runs = db_query(
        "SELECT run_id, run_date, started_at, finished_at, status, regime, signal_count, universe_size, error_message "
        "FROM pipeline_runs ORDER BY started_at DESC LIMIT 20"
    )
    return {"status": "success", "data": runs}

"""
跨進程任務進度回報模組 (Task Progress)

被執行任務（daily_pipeline.py / premarket_brief.py 等 subprocess）與後端
app.py 屬於不同進程，無法直接共享記憶體，因此透過本模組以 JSON 檔交換進度。

- 任務腳本呼叫 report_progress(pct, stage, message) 撰寫「真實執行進度」。
- app.py 的 /api/task/status 呼叫 read_progress() 讀取並回傳前端顯示。

檔路徑指向 data/logs/task_progress.json，由 core.paths 統一管理。
不含任何硬編碼/推測進度：唯有任務腳本真正寫入時才會有值。
"""

import os
import json
import threading
from datetime import datetime
from pathlib import Path

# 進度檔路徑（與 data/logs 一致）
from core.paths import CACHE_DIR

PROGRESS_FILE = Path(CACHE_DIR) / "logs" / "task_progress.json"

# 寫入鎖：避免多執行緒同時寫檔造成損毀
_write_lock = threading.Lock()


def _ensure_dir() -> None:
    """確保進度檔所在目錄存在（不存在則建立，失敗不阻斷任務）。"""
    try:
        PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def report_progress(pct: float, stage: str = "", message: str = "", task_name: str = "") -> None:
    """任務腳本撰寫真實執行進度。

    Args:
        pct: 0~100 的完成百分比（真實，由任務腳本依階段累計）。
        stage: 目前階段名稱（如 "掃描"、"財報更新"）。
        message: 補充說明文字。
        task_name: 任務代號 (pipeline / premarket)，供狀態端點辨識。
    """
    _ensure_dir()
    payload = {
        "pct": round(float(pct), 1),
        "stage": stage,
        "message": message,
        "task_name": task_name,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _write_lock:
        try:
            # 原子寫入：先寫暫存檔再改名，避免讀到半截 JSON
            tmp = PROGRESS_FILE.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, PROGRESS_FILE)
        except Exception:
            # 進度回報失敗不應阻斷任務本身
            pass


def read_progress() -> dict:
    """讀取目前任務的真實進度。

    Returns:
        dict，含 pct/stage/message/updated_at；無進度檔或解析失敗時回傳空 dict。
    """
    if not PROGRESS_FILE.exists():
        return {}
    try:
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def clear_progress() -> None:
    """清除進度檔。

    任務啟動或手動停止時呼叫，避免上一次任務的殘留進度干擾顯示。
    清除失敗不阻斷流程。
    """
    try:
        if PROGRESS_FILE.exists():
            PROGRESS_FILE.unlink()
    except Exception:
        pass
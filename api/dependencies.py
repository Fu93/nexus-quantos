# -*- coding: utf-8 -*-
"""
api/dependencies.py
Shared application state, process task management, and dependency injection providers.
Zero-emoji compliant, thread-safe institutional service layer.
"""
import os
import sys
import json
import time
import math
import subprocess
import threading
import asyncio
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Generator
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent

# Duration limits and labels
TASK_DURATION = {
    "pipeline": 3 * 3600,   # Daily Pipeline expected max 3 hours
    "premarket": 30 * 60,   # Premarket Brief expected max 30 mins
    "weekend": 3 * 3600,    # Weekend scan
    "scan_macd": 20 * 60,   # MACD scanner expected max 20 mins
    "data_chain": 25 * 60,  # Daily official data chain
    "fundamentals": 30 * 60,
}

TASK_HARD_TIMEOUT = {
    "pipeline": 3 * 3600 + 30 * 60,   # 3.5 hours
    "premarket": 40 * 60,             # 40 mins
    "backfill": 40 * 60,              # 40 mins
    "weekend": 3.5 * 3600,            # 3.5 hours
    "scan_macd": 30 * 60,             # 30 mins
    "data_chain": 35 * 60,            # 35 mins
    "fundamentals": 45 * 60,          # 45 mins
}

TASK_LABEL = {
    "pipeline": "Daily Pipeline",
    "premarket": "Premarket Brief",
    "backfill": "Auto Backfill",
    "weekend": "Weekend Full Scan",
    "scan_macd": "MACD Scanner",
    "data_chain": "Official Daily Data Chain",
    "fundamentals": "Fundamentals Refresh",
}

HARD_TIMEOUT_POLL_SEC = 20


class TriggerResponse(BaseModel):
    status: str
    message: str
    log_file: str = ""


class EventBroadcaster:
    """Thread-safe in-memory Server-Sent Events (SSE) broadcaster."""
    def __init__(self):
        self._listeners: List[tuple] = []
        self._lock = threading.Lock()

    def subscribe(self) -> asyncio.Queue:
        q = asyncio.Queue(maxsize=50)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._lock:
            if len(self._listeners) >= 64:
                self._listeners.pop(0)
            self._listeners.append((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue):
        with self._lock:
            self._listeners = [(lp, lq) for (lp, lq) in self._listeners if lq is not q]

    @staticmethod
    def _safe_put(q: asyncio.Queue, payload: str) -> None:
        try:
            q.put_nowait(payload)
        except Exception:
            pass

    def broadcast(self, event_type: str, data: Dict[str, Any]):
        payload = f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        with self._lock:
            snapshot = list(self._listeners)
        for loop, q in snapshot:
            try:
                if loop is not None and not loop.is_closed():
                    loop.call_soon_threadsafe(self._safe_put, q, payload)
                else:
                    q.put_nowait(payload)
            except Exception:
                pass


_event_bus = EventBroadcaster()


def get_event_bus() -> EventBroadcaster:
    return _event_bus


def _clear_task_progress() -> None:
    """Clear previous task progress state before starting a new run."""
    try:
        from core.task_progress import clear_progress
        clear_progress()
    except Exception:
        pass


def _force_kill_process_tree(proc: subprocess.Popen) -> None:
    """Terminate process tree completely to prevent zombie crawlers (Windows & POSIX process group)."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=15,
            )
        else:
            import signal
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except Exception:
                    os.killpg(pgid, signal.SIGKILL)
            except Exception:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except Exception:
                    proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class ProcessTaskManager:
    """Thread-safe background process lifecycle manager with hard timeout monitoring."""
    def __init__(self, event_bus: EventBroadcaster):
        self._lock = threading.Lock()
        self._active_process: Optional[subprocess.Popen] = None
        self._active_start: Optional[datetime] = None
        self._active_task_name: Optional[str] = None
        self._current_log_file: Optional[Path] = None
        self._last_trigger_times: Dict[str, float] = {}
        self._cooldown_sec = 5.0
        self._event_bus = event_bus

    @property
    def active_process(self) -> Optional[subprocess.Popen]:
        return self._active_process

    @property
    def active_process_start(self) -> Optional[datetime]:
        return self._active_start

    @property
    def active_task_name(self) -> Optional[str]:
        return self._active_task_name

    @property
    def current_log_file(self) -> Optional[Path]:
        return self._current_log_file

    def check_cooldown(self, task_name: str) -> Optional[str]:
        with self._lock:
            now = time.time()
            last_t = self._last_trigger_times.get(task_name, 0.0)
            if now - last_t < self._cooldown_sec:
                remaining = int(math.ceil(self._cooldown_sec - (now - last_t)))
                return f"觸發請求過於頻繁，請等待 {remaining} 秒後再試"
            self._last_trigger_times[task_name] = now
            return None

    def _mark_task_terminated(self, task_name: str, reason: str, limit: int) -> None:
        with self._lock:
            if self._active_task_name == task_name:
                self._active_process = None
                self._active_start = None
                self._active_task_name = None

        self._event_bus.broadcast("task_terminated", {
            "task": task_name, "reason": reason, "time": datetime.now().isoformat()
        })
        if task_name == "pipeline":
            self._event_bus.broadcast("terminal_updated", {
                "time": datetime.now().isoformat(), "source": "pipeline"
            })

        label = TASK_LABEL.get(task_name, "任務")
        if self._current_log_file and self._current_log_file.exists():
            try:
                with open(self._current_log_file, "a", encoding="utf-8") as f:
                    f.write(f"\n--- {label} 因{reason} ({int(limit)} 秒) 已強制終止 at {datetime.now()} ---\n")
            except Exception:
                pass

        try:
            from core.task_progress import report_progress, read_progress
            cur = read_progress()
            pct = cur.get("pct", 0.0)
            report_progress(pct, "已強制終止", f"{reason} ({int(limit)} 秒)", task_name=task_name)
        except Exception:
            pass

    def _start_hard_timeout_monitor(self, task_name: str, proc: subprocess.Popen, start_time: datetime, limit: int):
        def _monitor():
            while True:
                try:
                    if proc.poll() is not None:
                        return
                    elapsed = (datetime.now() - start_time).total_seconds()
                    if limit > 0 and elapsed >= limit:
                        _force_kill_process_tree(proc)
                        self._mark_task_terminated(task_name, "超過硬性逾時", limit)
                        return
                except Exception:
                    return
                threading.Event().wait(HARD_TIMEOUT_POLL_SEC)

        threading.Thread(target=_monitor, name=f"hard-timeout-{task_name}", daemon=True).start()

    def start_task(self, task_name: str, cmd_args: List[str], log_path: Path, header_title: str) -> Tuple[bool, str, str]:
        from core.paths import FROZEN_DEMO
        if FROZEN_DEMO:
            return False, "歷史示範模式不執行資料更新或排程任務", ""
        if os.environ.get("QUANTOS_OFFLINE") == "1":
            return False, "離線模式不執行資料更新或排程任務", ""
        cooldown_err = self.check_cooldown(task_name)
        if cooldown_err:
            return False, cooldown_err, ""

        with self._lock:
            if self._active_process and self._active_process.poll() is None:
                return False, "任務正在執行中", str(self._current_log_file or "")

            self._current_log_file = log_path
            self._current_log_file.parent.mkdir(parents=True, exist_ok=True)

            with open(self._current_log_file, "w", encoding="utf-8") as f:
                f.write(f"--- Starting {header_title} at {datetime.now()} ---\n")

            with open(self._current_log_file, "a", encoding="utf-8") as log_fh:
                popen_kwargs: Dict[str, Any] = {
                    "stdout": log_fh,
                    "stderr": subprocess.STDOUT,
                    "cwd": str(BASE_DIR),
                }
                if os.name == "nt":
                    popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
                else:
                    popen_kwargs["start_new_session"] = True
                self._active_process = subprocess.Popen(cmd_args, **popen_kwargs)
            self._active_start = datetime.now()
            self._active_task_name = task_name

        self._event_bus.broadcast("task_started", {"task": task_name, "time": datetime.now().isoformat()})

        _clear_task_progress()
        self._start_hard_timeout_monitor(
            self._active_task_name, self._active_process, self._active_start,
            TASK_HARD_TIMEOUT.get(self._active_task_name, 3 * 3600),
        )

        return True, f"{header_title} started.", str(self._current_log_file)

    def stop_task(self) -> Tuple[bool, str, str]:
        with self._lock:
            if not self._active_process or self._active_process.poll() is not None:
                return False, "目前沒有執行中的任務", str(self._current_log_file or "")

            task_label = TASK_LABEL.get(self._active_task_name or "", "任務")
            proc = self._active_process
            log_file = self._current_log_file

        try:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _force_kill_process_tree(proc)
            if log_file and log_file.exists():
                with open(log_file, "a", encoding="utf-8") as f:
                    f.write(f"\n--- {task_label} 已由使用者手動停止 at {datetime.now()} ---\n")
            with self._lock:
                self._active_process = None
                self._active_start = None
                self._active_task_name = None
            _clear_task_progress()
            return True, f"{task_label} 已送出停止指令", str(log_file or "")
        except Exception as e:
            import logging
            from api.middleware.security import sanitize_error_detail
            ref = sanitize_error_detail(logging.getLogger("twquant.api.dependencies"), "stop_task", e)
            return False, f"停止任務失敗 ({ref})", str(log_file or "")

    def get_status(self) -> Dict[str, Any]:
        progress = {}
        try:
            from core.task_progress import read_progress
            progress = read_progress()
        except Exception:
            progress = {}

        with self._lock:
            proc = self._active_process
            start_t = self._active_start
            t_name = self._active_task_name

        if proc and proc.poll() is None:
            elapsed = (datetime.now() - start_t).total_seconds() if start_t else 0
            expected = TASK_DURATION.get(t_name or "", 3 * 3600)
            remaining = max(expected - elapsed, 0)
            hard_timeout = TASK_HARD_TIMEOUT.get(t_name or "", 3 * 3600)
            return {
                "status": "success",
                "data": {
                    "running": True,
                    "task_name": t_name,
                    "task_label": TASK_LABEL.get(t_name or "", t_name),
                    "started_at": start_t.isoformat() if start_t else None,
                    "elapsed_sec": int(elapsed),
                    "remaining_sec": int(remaining),
                    "expected_sec": expected,
                    "hard_timeout_sec": hard_timeout,
                    "progress": progress,
                }
            }
        else:
            return {
                "status": "success",
                "data": {
                    "running": False,
                    "task_name": None,
                    "task_label": None,
                    "started_at": None,
                    "elapsed_sec": 0,
                    "remaining_sec": 0,
                    "expected_sec": 0,
                    "hard_timeout_sec": 0,
                    "progress": progress,
                }
            }

    def log_stream(self) -> Generator[str, None, None]:
        log_file = self._current_log_file
        proc = self._active_process

        if not log_file or not log_file.exists():
            yield "data: --- No active task logs ---\n\n"
            return

        with open(log_file, "r", encoding="utf-8") as f:
            while True:
                line = f.readline()
                if not line:
                    if proc is None or proc.poll() is not None:
                        yield "data: \n\n"
                        yield f"data: --- Task finished with code {proc.returncode if proc else 0} ---\n\n"
                        break
                    time.sleep(0.3)
                    continue
                yield f"data: {line.strip()}\n\n"


_task_manager = ProcessTaskManager(_event_bus)


def get_task_manager() -> ProcessTaskManager:
    return _task_manager


_terminal_broker = None


def get_terminal_broker():
    global _terminal_broker
    if _terminal_broker is None:
        from core.oms.router import UnifiedBrokerRouter
        _terminal_broker = UnifiedBrokerRouter.get_router(simulation=True)
    return _terminal_broker

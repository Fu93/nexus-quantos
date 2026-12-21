#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/taipei_job.py
Task Scheduler 的台北時間守門員。

用途
----
Windows Task Scheduler 的 trigger 只用機器本地時鐘；本機是 Europe/London，
所以「台北 14:35」在 GMT/BST 會是兩個不同的本地時間。這個 wrapper 只做兩件事：

1. 依 scripts/taipei_jobs.json 的 target（Asia/Taipei）等到正確時刻；
2. 執行該 job，並把 planned / actual / status 寫到
   data/health/schedule_<job>.json。

Task Scheduler 的 trigger 應設在 config 的 anchor_local（GMT/BST 兩種偏移下
都早於 target），真正的最終時間由本檔以台北時間決定。

用法
----
    python scripts/taipei_job.py --list
    python scripts/taipei_job.py --job twse --dry-run
    python scripts/taipei_job.py --job twse
    python scripts/taipei_job.py --job twse --no-wait   # 手動立即跑
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.market_time import MARKET_ZONE, market_now  # noqa: E402

CONFIG_PATH = Path(__file__).with_name("taipei_jobs.json")
DEFAULT_STATUS_DIR = ROOT / "data" / "health"
_WEEKDAYS = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}


def _tz():
    """Asia/Taipei；tzdata 缺失時固定 UTC+8（台灣無 DST）。"""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(MARKET_ZONE)
    except Exception:
        return timezone(timedelta(hours=8), name=MARKET_ZONE)


def load_config(path: Path = CONFIG_PATH) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        raise ValueError(f"invalid schedule config: {path}")
    return data


def parse_hhmm(value: str) -> dt_time:
    try:
        hour, minute = str(value).strip().split(":", 1)
        return dt_time(int(hour), int(minute))
    except Exception as exc:
        raise ValueError(f"invalid HH:MM value: {value!r}") from exc


def parse_days(value: Optional[str]) -> Set[int]:
    """'daily' / 'mon-fri' / 'fri' / 'mon,wed,fri' → weekday numbers."""
    if not value or str(value).strip().lower() == "daily":
        return set(range(7))
    spec = str(value).strip().lower()
    if "-" in spec:
        start, end = [p.strip() for p in spec.split("-", 1)]
        if start not in _WEEKDAYS or end not in _WEEKDAYS:
            raise ValueError(f"invalid day range: {value!r}")
        a, b = _WEEKDAYS[start], _WEEKDAYS[end]
        if a <= b:
            return set(range(a, b + 1))
        return set(range(a, 7)) | set(range(0, b + 1))
    days: Set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if part not in _WEEKDAYS:
            raise ValueError(f"invalid weekday: {part!r}")
        days.add(_WEEKDAYS[part])
    return days


def _combine(day: date, hhmm: str, tz) -> datetime:
    return datetime.combine(day, parse_hhmm(hhmm), tzinfo=tz)


def today_target(now: datetime, job: Dict[str, Any]) -> Optional[datetime]:
    """今天的 target；今天不是該 job 的星期就回 None。"""
    if now.weekday() not in parse_days(job.get("days")):
        return None
    return _combine(now.date(), str(job["target"]), now.tzinfo)


def next_target(now: datetime, job: Dict[str, Any]) -> datetime:
    """下一個符合 days 的 target（含今天尚未到達的時刻）。"""
    days = parse_days(job.get("days"))
    for offset in range(0, 8):
        day = now.date() + timedelta(days=offset)
        if day.weekday() not in days:
            continue
        cand = _combine(day, str(job["target"]), now.tzinfo)
        if cand >= now:
            return cand
    # 理論上不會到這裡（days 至少一天）；保守回今天 target。
    return _combine(now.date(), str(job["target"]), now.tzinfo)


def most_recent_target(now: datetime, job: Dict[str, Any]) -> Optional[datetime]:
    """今天不是該 job 的星期時，回最近一個已到的 target。

    這是 Task Scheduler trigger 尚未改成 anchor 前的過渡保護：例如 weekly 目前
    在倫敦週五 18:00 啟動，換算台北已是週六 01:00；沒有這個函式會被判定
    skipped_wrong_day 而整週不跑。呼叫端仍必須用 catch_up_minutes 限制可接受
    的延遲，不能讓兩天前的 target 被當成今天。
    """
    days = parse_days(job.get("days"))
    for offset in range(1, 8):
        day = now.date() - timedelta(days=offset)
        if day.weekday() not in days:
            continue
        cand = _combine(day, str(job["target"]), now.tzinfo)
        if cand <= now:
            return cand
    return None


def _now_from_arg(value: Optional[str], tz) -> datetime:
    if not value:
        return market_now()
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _status_path(job_name: str) -> Path:
    status_dir = Path(os.environ.get("QUANTOS_SCHEDULE_STATUS_DIR", str(DEFAULT_STATUS_DIR)))
    return status_dir / f"schedule_{job_name}.json"


def write_status(job_name: str, payload: Dict[str, Any]) -> Path:
    path = _status_path(job_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, default=str)
        fh.flush()
    os.replace(tmp, path)
    return path


def _decide(now: datetime, target: datetime, catch_up_minutes: int) -> str:
    if now < target:
        return "wait"
    late_seconds = (now - target).total_seconds()
    if late_seconds <= max(0, int(catch_up_minutes)) * 60:
        return "run_late"
    return "skip_late"


def _sleep_until(target: datetime, tz) -> None:
    """睡到 target；分段醒來重算，系統睡眠/時鐘跳動後仍以台北時間為準。"""
    while True:
        remaining = (target - market_now()).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(30.0, remaining))


def _run_job(job_name: str, cfg: Dict[str, Any], job: Dict[str, Any], target: datetime,
             now: datetime, action: str) -> int:
    command = job.get("command")
    if not isinstance(command, list) or not command:
        raise ValueError(f"job {job_name!r} has no command list")
    cmd = [sys.executable] + [str(x) for x in command]
    env = dict(os.environ)
    for key in ("PYTEST_CURRENT_TEST", "PYTEST_RUNNING", "TWQ_PYTEST_RUNNING"):
        env.pop(key, None)

    started = market_now()
    payload: Dict[str, Any] = {
        "job": job_name,
        "task_name": job.get("task_name"),
        "description": job.get("description"),
        "timezone": cfg.get("timezone", MARKET_ZONE),
        "target_taipei": target.isoformat(),
        "anchor_local": job.get("anchor_local"),
        "scheduled_seen_at": now.isoformat(),
        "started_at": started.isoformat(),
        "action": action,
        "command": cmd,
        "status": "running",
    }
    write_status(job_name, payload)

    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
        finished = market_now()
        payload.update({
            "finished_at": finished.isoformat(),
            "returncode": int(proc.returncode),
            "status": "success" if proc.returncode == 0 else "failed",
        })
        write_status(job_name, payload)
        return int(proc.returncode)
    except Exception as exc:
        finished = market_now()
        payload.update({
            "finished_at": finished.isoformat(),
            "returncode": None,
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
        })
        write_status(job_name, payload)
        print(f"[taipei_job] {job_name}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


def _print_list(cfg: Dict[str, Any], now: datetime) -> None:
    print(f"timezone: {cfg.get('timezone', MARKET_ZONE)}")
    print(f"{'job':24} {'target':8} {'anchor':8} {'days':10} {'next':25} task")
    for name, job in cfg["jobs"].items():
        nxt = next_target(now, job)
        print(
            f"{name:24} {str(job.get('target','')):8} "
            f"{str(job.get('anchor_local','')):8} "
            f"{str(job.get('days','daily')):10} "
            f"{nxt.strftime('%Y-%m-%d %H:%M'):18} "
            f"{job.get('task_name','')}"
        )


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run a scheduled job at its Asia/Taipei target time")
    parser.add_argument("--job", help="job name from scripts/taipei_jobs.json")
    parser.add_argument("--list", action="store_true", help="list jobs, targets, anchors and next run")
    parser.add_argument("--dry-run", action="store_true", help="print the decision without waiting/running")
    parser.add_argument("--no-wait", action="store_true", help="do not sleep; run immediately")
    parser.add_argument("--now", help="override current time (ISO 8601; for tests/diagnostics)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    cfg = load_config()
    tz = _tz()
    now = _now_from_arg(args.now, tz)

    if args.list:
        _print_list(cfg, now)
        return 0

    if not args.job:
        parser.error("--job is required unless --list is used")
    if args.job not in cfg["jobs"]:
        parser.error(f"unknown job {args.job!r}; use --list")

    job = cfg["jobs"][args.job]
    target = today_target(now, job)
    if target is None:
        # 過渡期：trigger 尚未改成 anchor_local 時，允許「跨日但仍在 catch-up
        # 窗口內」的最近 target；超過窗口就由下面的 _decide 判 skip_late。
        target = most_recent_target(now, job)
    if target is None:
        payload = {
            "job": args.job,
            "task_name": job.get("task_name"),
            "timezone": cfg.get("timezone", MARKET_ZONE),
            "target_taipei": next_target(now, job).isoformat(),
            "anchor_local": job.get("anchor_local"),
            "scheduled_seen_at": now.isoformat(),
            "status": "skipped_wrong_day",
            "days": job.get("days", "daily"),
        }
        if args.dry_run:
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        else:
            write_status(args.job, payload)
        return 0

    action = _decide(now, target, int(job.get("catch_up_minutes", 180)))
    wait_seconds = max(0, int((target - now).total_seconds()))
    payload = {
        "job": args.job,
        "task_name": job.get("task_name"),
        "description": job.get("description"),
        "timezone": cfg.get("timezone", MARKET_ZONE),
        "target_taipei": target.isoformat(),
        "anchor_local": job.get("anchor_local"),
        "scheduled_seen_at": now.isoformat(),
        "wait_seconds": wait_seconds,
        "action": action,
    }

    if args.dry_run:
        payload["status"] = "dry_run"
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0

    if action == "skip_late":
        payload["status"] = "skipped_late"
        payload["late_seconds"] = int((now - target).total_seconds())
        write_status(args.job, payload)
        print(f"[taipei_job] {args.job}: skipped_late (target {target.isoformat()})")
        return 0

    if action == "wait":
        if args.no_wait:
            action = "forced_early"
        else:
            print(f"[taipei_job] {args.job}: waiting until {target.isoformat()} (now {now.isoformat()})")
            _sleep_until(target, tz)

    return _run_job(args.job, cfg, job, target, now, action)


if __name__ == "__main__":
    sys.exit(main())

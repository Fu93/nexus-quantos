# -*- coding: utf-8 -*-
"""
Phase 0 scheduler contract:
- Task Scheduler anchors are before the Taipei target in both GMT and BST.
- ops.check_time() is evaluated in Asia/Taipei, not the host clock.
"""
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_taipei_job():
    path = ROOT / "scripts" / "taipei_job.py"
    spec = importlib.util.spec_from_file_location("taipei_job_phase0", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


try:
    from zoneinfo import ZoneInfo
    TAIPEI = ZoneInfo("Asia/Taipei")
    LONDON = ZoneInfo("Europe/London")
except Exception:  # pragma: no cover - tzdata-less environment
    TAIPEI = None
    LONDON = None


pytestmark = pytest.mark.skipif(TAIPEI is None, reason="zoneinfo Asia/Taipei unavailable")


def test_today_target_respects_weekday_and_target_time():
    mod = _load_taipei_job()
    cfg = mod.load_config()
    job = cfg["jobs"]["twse"]

    monday = datetime(2026, 10, 19, 12, 0, tzinfo=TAIPEI)
    target = mod.today_target(monday, job)
    assert target is not None
    assert target.strftime("%Y-%m-%d %H:%M") == "2026-10-19 14:35"

    sunday = datetime(2026, 10, 18, 12, 0, tzinfo=TAIPEI)
    assert mod.today_target(sunday, job) is None
    assert mod.next_target(sunday, job).strftime("%Y-%m-%d %H:%M") == "2026-10-19 14:35"


def test_next_target_moves_to_next_matching_day_after_target():
    mod = _load_taipei_job()
    job = mod.load_config()["jobs"]["twse"]
    monday_after = datetime(2026, 10, 19, 15, 0, tzinfo=TAIPEI)
    assert mod.next_target(monday_after, job).strftime("%Y-%m-%d %H:%M") == "2026-10-20 14:35"


def test_friday_weekly_target_rolls_to_next_friday():
    mod = _load_taipei_job()
    job = mod.load_config()["jobs"]["weekly"]
    friday_after = datetime(2026, 10, 16, 19, 0, tzinfo=TAIPEI)
    assert mod.next_target(friday_after, job).strftime("%Y-%m-%d %H:%M") == "2026-10-23 18:00"


def test_decision_window():
    mod = _load_taipei_job()
    target = datetime(2026, 10, 19, 14, 35, tzinfo=TAIPEI)
    assert mod._decide(target - timedelta(minutes=5), target, 240) == "wait"
    assert mod._decide(target + timedelta(minutes=5), target, 240) == "run_late"
    assert mod._decide(target + timedelta(hours=5), target, 240) == "skip_late"


def test_cross_day_weekly_catch_up_is_not_skipped_as_wrong_day():
    """Current trigger fires Saturday 01:00 Taipei; it must still reach Friday's job."""
    mod = _load_taipei_job()
    job = mod.load_config()["jobs"]["weekly"]
    saturday_0100 = datetime(2026, 10, 17, 1, 0, tzinfo=TAIPEI)
    assert mod.today_target(saturday_0100, job) is None
    target = mod.most_recent_target(saturday_0100, job)
    assert target.strftime("%Y-%m-%d %H:%M") == "2026-10-16 18:00"
    assert mod._decide(saturday_0100, target, 720) == "run_late"


def test_current_twse_trigger_is_still_within_transition_catch_up():
    """Current 14:35 London trigger is 21:35 Taipei; 10h window must still run it."""
    mod = _load_taipei_job()
    job = mod.load_config()["jobs"]["twse"]
    monday_2135 = datetime(2026, 10, 19, 21, 35, tzinfo=TAIPEI)
    target = mod.today_target(monday_2135, job)
    assert target is not None
    assert mod._decide(monday_2135, target, job["catch_up_minutes"]) == "run_late"


def test_config_anchors_are_before_target_in_gmt_and_bst():
    """anchor_local is a host-local clock time; it must precede target in both offsets."""
    mod = _load_taipei_job()
    cfg = mod.load_config()
    assert cfg["timezone"] == "Asia/Taipei"

    # A weekday matching each job's day spec, one in GMT and one in BST.
    sample_dates = {
        "default": (datetime(2026, 1, 15), datetime(2026, 7, 15)),
        "fri": (datetime(2026, 1, 16), datetime(2026, 7, 17)),
    }

    for name, job in cfg["jobs"].items():
        target_time = mod.parse_hhmm(job["target"])
        anchor_time = mod.parse_hhmm(job["anchor_local"])
        dates = sample_dates["fri" if str(job.get("days", "")).lower() == "fri" else "default"]
        for day in dates:
            target_tpe = datetime.combine(day.date(), target_time, tzinfo=TAIPEI)
            target_london = target_tpe.astimezone(LONDON)
            anchor_london = datetime.combine(target_london.date(), anchor_time, tzinfo=LONDON)
            assert anchor_london <= target_london - timedelta(minutes=30), (
                f"{name}: anchor {anchor_london} is not safely before target {target_london}"
            )


def test_status_file_is_written_atomically(tmp_path, monkeypatch):
    mod = _load_taipei_job()
    monkeypatch.setenv("QUANTOS_SCHEDULE_STATUS_DIR", str(tmp_path))
    path = mod.write_status("unit", {"job": "unit", "status": "success"})
    assert path == tmp_path / "schedule_unit.json"
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "success"


def test_run_job_executes_and_records_success(tmp_path, monkeypatch):
    mod = _load_taipei_job()
    monkeypatch.setenv("QUANTOS_SCHEDULE_STATUS_DIR", str(tmp_path))
    now = datetime(2026, 10, 19, 14, 40, tzinfo=TAIPEI)
    target = datetime(2026, 10, 19, 14, 35, tzinfo=TAIPEI)
    job = {
        "task_name": "unit",
        "command": ["-c", "print('ok')"],
    }
    rc = mod._run_job("unit", {"timezone": "Asia/Taipei"}, job, target, now, "run_late")
    assert rc == 0
    payload = json.loads((tmp_path / "schedule_unit.json").read_text(encoding="utf-8"))
    assert payload["status"] == "success"
    assert payload["returncode"] == 0


def test_check_time_uses_taipei_not_host_clock(monkeypatch):
    import ops

    class FakeNow:
        hour = 14
        minute = 35

        def strftime(self, fmt):
            return "14:35"

    monkeypatch.setattr(ops, "market_now", lambda: FakeNow())
    monkeypatch.setattr(ops, "log", lambda *args, **kwargs: None)
    assert ops.check_time(14, 30) is True

    class Early:
        hour = 13
        minute = 59

        def strftime(self, fmt):
            return "13:59"

    monkeypatch.setattr(ops, "market_now", lambda: Early())
    with pytest.raises(SystemExit) as exc:
        ops.check_time(14, 30)
    assert exc.value.code == 1

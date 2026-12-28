# -*- coding: utf-8 -*-
"""
tests/test_signals_scan_status.py

固定 /api/signals 的三態契約：
  - 逾時       -> status=error, data=None, meta.timed_out=True
  - worker 例外 -> status=error, data=None, meta.scan_failed=True + 原因
  - 真正空結果  -> status=success, data=[]

舊行為把逾時與例外都吞成 success + []，前端因此顯示「今日無觸發訊號」。
"""
import time

import pytest
from fastapi.testclient import TestClient

from app import app
import api.routers.signals as signals_module


@pytest.fixture()
def client():
    return TestClient(app)


def _force_live_scan(monkeypatch):
    """跳過快取，確保端點走到即時掃描路徑。"""
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(
        signals_module, "_load_latest_short_signals", lambda: (None, None, False)
    )


class TestSignalsScanStatusContract:
    def test_timeout_is_error_not_success_empty(self, client, monkeypatch):
        _force_live_scan(monkeypatch)
        monkeypatch.setattr(
            signals_module,
            "_run_scan_with_timeout",
            lambda *_: ([], True, None),
        )

        r = client.get("/api/signals")

        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "error"
        assert body["data"] is None
        assert body["meta"]["timed_out"] is True
        assert body["meta"]["scan_failed"] is False
        assert "逾時" in body["meta"]["reason"]

    def test_worker_exception_is_error_not_success_empty(self, client, monkeypatch):
        _force_live_scan(monkeypatch)
        monkeypatch.setattr(
            signals_module,
            "_run_scan_with_timeout",
            lambda *_: ([], False, "RuntimeError: injected worker failure"),
        )

        r = client.get("/api/signals")

        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "error"
        assert body["data"] is None
        assert body["meta"]["timed_out"] is False
        assert body["meta"]["scan_failed"] is True
        assert "injected worker failure" in body["meta"]["reason"]
        assert body["meta"]["error"] == "RuntimeError: injected worker failure"

    def test_genuine_empty_result_stays_success(self, client, monkeypatch):
        _force_live_scan(monkeypatch)
        monkeypatch.setattr(
            signals_module,
            "_run_scan_with_timeout",
            lambda *_: ([], False, None),
        )

        r = client.get("/api/signals")

        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "success"
        assert body["data"] == []
        assert body["meta"]["timed_out"] is False
        assert body["meta"]["scan_failed"] is False


class TestScanWorkerCapturesFailure:
    def test_worker_exception_is_captured(self, monkeypatch):
        def _boom(**kwargs):
            raise RuntimeError("scan exploded")

        monkeypatch.setattr("taiwan_strategy.facade.generate_signals", _boom)

        signals, timed_out, error = signals_module._run_scan_with_timeout(timeout_sec=5)

        assert signals == []
        assert timed_out is False
        assert error is not None
        assert "RuntimeError" in error
        assert "scan exploded" in error

    def test_worker_timeout_is_reported(self, monkeypatch):
        def _slow(**kwargs):
            time.sleep(0.25)
            return []

        monkeypatch.setattr("taiwan_strategy.facade.generate_signals", _slow)

        signals, timed_out, error = signals_module._run_scan_with_timeout(timeout_sec=0.01)

        assert signals == []
        assert timed_out is True
        assert error is None


@pytest.mark.parametrize(("action", "plan", "direction", "sign"), [
    ("強勢共振買進 / 回踩積極做多", "ACTIVE", "LONG", 1),
    ("反彈掛單做空", "ACTIVE", "SHORT", -1),
    ("觀望防守 / 嚴防補跌", "", "NEUTRAL", 0),
    ("等待站上做多", "", "NEUTRAL", 0),
    ("做多", "暫緩掛單 (ON-HOLD)", "NEUTRAL", 0),
    ("SHORT", "DEFENSIVE", "NEUTRAL", 0),
    ("禁止放空", "", "NEUTRAL", 0),
    ("UNKNOWN", "", None, None),
    ("", "", None, None),
])
def test_legacy_cards_preserve_wait_and_missing_fields(action, plan, direction, sign):
    import json
    from api.routers.signals import _card_signal

    row = _card_signal({
        "code": "2330", "alpha_score": 91, "close": "nan",
        "decision_card": {"action": action, "confidence": 0, "dimensions": [
            {"name": "技術面", "score": 0}, {"name": "Valuation", "score": "NaN"},
        ], "raw_data": {"plan_status": plan, "supertrend_dir": "nan"}},
    })
    assert row["direction"] == direction and row["short"] == sign
    assert row["confidence"] == 0 and row["fund_score"] is None
    assert row["score"] == 91 and row["valuation_position"] is None
    assert row["signal_details"]["tech_score"] == 0
    for key in ("supertrend_dir", "ml_enhanced", "close"):
        assert row["signal_details"][key] is None
    json.dumps(row, allow_nan=False)


def test_card_vintage_survives_a_later_export(tmp_path, monkeypatch):
    import json
    from datetime import datetime, timezone

    monkeypatch.setattr(signals_module, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(signals_module, "DAILY_SCAN_DIR", tmp_path / "scans")
    monkeypatch.setattr(signals_module, "market_now", lambda: datetime(2026, 12, 18, tzinfo=timezone.utc))
    monkeypatch.setattr(signals_module, "_ml_enhanced_available", lambda: True)
    file = tmp_path / "reports/latest_cards.json"
    file.parent.mkdir()
    cards = [{"code": "2330", "data_date": "2026-11-11"}, {"code": "2317", "data_date": "2026-12-18"}]
    file.write_text(json.dumps(cards), encoding="utf-8")
    rows, day, stale = signals_module._load_latest_short_signals()
    assert stale and day == "2026-11-11"
    assert all(r["signal_details"]["ml_enhanced"] is None for r in rows)
    assert all(r["confidence"] is None for r in rows)
    cards[0]["data_date"] = "broken"
    file.write_text(json.dumps(cards), encoding="utf-8")
    assert signals_module._load_latest_short_signals()[2]
    assert signals_module._SIGNAL_CACHE_STATE["status"] == "STALE_CHECK_ERROR"
    file.write_text("{}", encoding="utf-8")
    assert signals_module._load_latest_short_signals()[0] is None
    assert signals_module._SIGNAL_CACHE_STATE["status"] == "CARDS_PARSE_ERROR"


def test_no_default_bullish_reason_or_implicit_fundamental_score_in_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(signals_module, "DAILY_SCAN_DIR", tmp_path)
    file = tmp_path / "daily_short_signals_20261218.csv"
    file.write_text("stock_id,score,direction,short\n2330,88,NEUTRAL,0\n", encoding="utf-8")
    rows, day, _ = signals_module._load_latest_short_signals()
    row = rows[0]
    assert day == "2026-12-18" and row["direction"] == "NEUTRAL"
    assert row["fund_score"] is None and row["score"] == 88
    assert not row["tech_reason"] and row["signal_details"]["ml_enhanced"] is None


@pytest.mark.parametrize("damaged", [True, False])
def test_offline_does_not_turn_missing_or_damaged_cache_into_zero_picks(client, monkeypatch, tmp_path, damaged):
    monkeypatch.setattr(signals_module, "DAILY_SCAN_DIR", tmp_path)
    monkeypatch.setattr(signals_module, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(signals_module, "_run_scan_with_timeout", lambda *args: pytest.fail("unexpected scan"))
    if damaged:
        (tmp_path / "daily_short_signals_20261224.csv").write_bytes(b"\xff\xff")
    body = client.get("/api/signals").json()
    assert body["status"] == ("error" if damaged else "unavailable")
    assert body["data"] is None
    assert body["meta"]["scan_skipped"] is True
    assert body["meta"]["scan_failed"] is damaged
    assert body["meta"]["reason"] == ("SCAN_CACHE_UNREADABLE" if damaged else "OFFLINE_NO_SCAN")


def test_home_can_read_saved_scans_without_triggering_a_live_scan(client, monkeypatch, tmp_path):
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(signals_module, "DAILY_SCAN_DIR", tmp_path)
    monkeypatch.setattr(signals_module, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(signals_module, "_run_scan_with_timeout", lambda *args: pytest.fail("unexpected scan"))
    result = client.get("/api/signals?cached_only=true").json()
    assert result["data"] is None and result["meta"]["reason"] == "NO_SAVED_SCAN"
    (tmp_path / "daily_short_signals_20261224.csv").write_text("stock_id,close\n")
    result = client.get("/api/signals?cached_only=true").json()
    assert result["data"] == [] and result["meta"]["source"] == "cache"

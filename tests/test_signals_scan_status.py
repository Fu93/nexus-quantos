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

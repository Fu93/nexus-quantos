# -*- coding: utf-8 -*-
"""Negative tests for the persisted report health contract.

These reports are the only freshness truth: missing, stale, partial and failed
artifacts must surface as degraded/unknown, never as healthy.
"""
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import app
from api.services.report_health_service import (
    build_report_health,
    load_daily_chain_report,
    load_fundamentals_report,
)


def _write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _daily_report(*, overall="ok", target="2026-10-16", generated="2026-10-18T21:00:00+08:00",
                  domains=None):
    return {
        "generated_at": generated,
        "target_date": target,
        "expected_tw_date": target,
        "overall_status": overall,
        "domains": domains if domains is not None else [
            {
                "domain": "daily_quotes",
                "status": "ok",
                "latest": target,
                "expected": target,
                "coverage": {"latest_rows": 1958, "universe": 1997, "pct": 98.05},
                "source": "TWSE",
                "last_sync": generated,
                "error": None,
            },
        ],
        "summary": {"ok": 1, "stale": 0, "error": 0},
    }


def _fundamentals_report(*, status="complete", generated=None, reason="COMPLETE"):
    # 2026-10-19: 預設產生時間必須相對於執行日；寫死 2026-10-18 會讓報告在
    # 隔天被判定 stale，測試隨日期變紅。明確需要舊日期的案例自行傳入。
    if generated is None:
        generated = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    return {
        "schema_version": 1,
        "generated_at": generated,
        "status": status,
        "reason": reason,
        "universe": "data/name_map.json",
        "universe_size": 1997,
        "roe_covered": 1997,
        "fscore_covered": 1997,
        "both_covered": 1997,
        "coverage_pct": 100.0,
        "missing_both": 0,
    }


class TestReportNormalization:
    def test_missing_reports_are_unknown_not_healthy(self, tmp_path):
        result = build_report_health(tmp_path, expected_tw_date="2026-10-16")
        assert result["status"] == "unknown"
        assert result["ok"] is False
        assert result["degraded"] is True
        assert result["daily_chain"]["reason"] == "REPORT_MISSING"
        assert result["fundamentals"]["reason"] == "REPORT_MISSING"
        assert any("REPORT_MISSING" in r for r in result["reasons"])

    def test_malformed_report_is_unknown(self, tmp_path):
        path = tmp_path / "data" / "daily_chain_report.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        out = load_daily_chain_report(path, expected_tw_date="2026-10-16")
        assert out["status"] == "unknown"
        assert out["reason"].startswith("REPORT_UNREADABLE")

    def test_daily_chain_error_keeps_domain_reason(self, tmp_path):
        path = tmp_path / "data" / "daily_chain_report.json"
        _write(path, _daily_report(
            overall="error",
            domains=[
                {
                    "domain": "taifex",
                    "status": "error",
                    "latest": "2026-10-16",
                    "expected": "2026-10-16",
                    "coverage": {"latest_rows": 0, "universe": 1, "pct": 0.0},
                    "source": "TAIFEX",
                    "last_sync": "2026-10-18T20:50:56+08:00",
                    "error": "FUTURES_OI_EMPTY",
                },
            ],
        ))
        out = load_daily_chain_report(path, expected_tw_date="2026-10-16")
        assert out["status"] == "error"
        assert out["degraded_domains"] == ["taifex"]
        assert "FUTURES_OI_EMPTY" in out["reason"]
        assert out["domains"][0]["error"] == "FUTURES_OI_EMPTY"

    def test_domain_error_cannot_be_hidden_by_overall_ok(self, tmp_path):
        path = tmp_path / "data" / "daily_chain_report.json"
        _write(path, _daily_report(overall="ok", domains=[{
            "domain": "taifex", "status": "error", "latest": "2026-10-16",
            "expected": "2026-10-16", "coverage": {}, "source": "TAIFEX",
            "last_sync": None, "error": "FUTURES_OI_EMPTY",
        }]))
        out = load_daily_chain_report(path, expected_tw_date="2026-10-16")
        assert out["reported_status"] == "ok"
        assert out["status"] == "error"
        assert "FUTURES_OI_EMPTY" in out["reason"]

    def test_report_older_than_expected_day_is_stale_even_if_marked_ok(self, tmp_path):
        path = tmp_path / "data" / "daily_chain_report.json"
        _write(path, _daily_report(overall="ok", target="2026-10-15"))
        out = load_daily_chain_report(path, expected_tw_date="2026-10-16")
        assert out["reported_status"] == "ok"
        assert out["status"] == "stale"
        assert out["degraded"] is True
        assert "REPORT_STALE" in out["reason"]

    def test_partial_fundamentals_keeps_reason(self, tmp_path):
        path = tmp_path / "data" / "fundamentals_status.json"
        _write(path, _fundamentals_report(
            status="partial",
            reason="FINMIND_TOKEN_MISSING; PARTIAL_COVERAGE:145/1997",
        ))
        out = load_fundamentals_report(path, expected_tw_date="2026-10-16")
        assert out["status"] == "partial"
        assert out["degraded"] is True
        assert "PARTIAL_COVERAGE:145/1997" in out["reason"]

    def test_stale_fundamentals_is_not_complete(self, tmp_path):
        path = tmp_path / "data" / "fundamentals_status.json"
        _write(path, _fundamentals_report(status="complete", generated="2026-10-15T16:00:00"))
        out = load_fundamentals_report(path, expected_tw_date="2026-10-16")
        assert out["status"] == "stale"
        assert out["ok"] is False
        assert "REPORT_STALE" in out["reason"]

    def test_fresh_ok_reports_aggregate_to_ok(self, tmp_path):
        _write(tmp_path / "data" / "daily_chain_report.json", _daily_report())
        _write(tmp_path / "data" / "fundamentals_status.json", _fundamentals_report())
        result = build_report_health(tmp_path, expected_tw_date="2026-10-16")
        assert result["status"] == "ok"
        assert result["ok"] is True
        assert result["degraded"] is False
        assert result["reasons"] == []


class TestHealthSurfaces:
    @pytest.fixture(autouse=True)
    def _clear_diag_cache(self):
        from api.services.terminal_diagnostics_service import TerminalDiagnosticsService
        TerminalDiagnosticsService._DIAG_CACHE["data"] = None
        TerminalDiagnosticsService._DIAG_CACHE["ts"] = 0.0
        yield
        TerminalDiagnosticsService._DIAG_CACHE["data"] = None
        TerminalDiagnosticsService._DIAG_CACHE["ts"] = 0.0

    def test_api_health_missing_reports_is_unknown_not_healthy(self, tmp_path, monkeypatch):
        monkeypatch.setattr("api.routers.health.REPO_ROOT", tmp_path)
        body = TestClient(app).get("/api/health").json()["data"]
        assert body["status"] == "degraded"
        assert body["data_health_status"] == "unknown"
        assert body["data_health"]["daily_chain"]["status"] == "unknown"
        assert body["data_health"]["daily_chain"]["reason"] == "REPORT_MISSING"
        assert body["data_health"]["fundamentals"]["reason"] == "REPORT_MISSING"

    def test_api_health_surfaces_degraded_and_reasons(self, tmp_path, monkeypatch):
        _write(tmp_path / "data" / "daily_chain_report.json", _daily_report(
            overall="error",
            domains=[{
                "domain": "taifex", "status": "error", "latest": "2026-10-16",
                "expected": "2026-10-16", "coverage": {"latest_rows": 0, "universe": 1, "pct": 0.0},
                "source": "TAIFEX", "last_sync": "2026-10-18T20:50:56+08:00",
                "error": "FUTURES_OI_EMPTY",
            }],
        ))
        _write(tmp_path / "data" / "fundamentals_status.json", _fundamentals_report(
            status="partial", reason="PARTIAL_COVERAGE:145/1997",
        ))
        monkeypatch.setattr("api.routers.health.REPO_ROOT", tmp_path)

        body = TestClient(app).get("/api/health").json()["data"]
        dh = body["data_health"]
        assert body["status"] == "degraded"
        assert body["data_health_status"] == "degraded"
        assert dh["daily_chain"]["status"] == "error"
        assert dh["daily_chain"]["degraded_domains"] == ["taifex"]
        assert dh["fundamentals"]["status"] == "partial"
        assert "FUTURES_OI_EMPTY" in dh["reasons"][0]
        assert "PARTIAL_COVERAGE:145/1997" in dh["reasons"][1]

    def test_terminal_diagnostics_adds_report_checks(self, tmp_path, monkeypatch):
        _write(tmp_path / "data" / "daily_chain_report.json", _daily_report(
            overall="error",
            domains=[{
                "domain": "taifex", "status": "error", "latest": "2026-10-16",
                "expected": "2026-10-16", "coverage": {"latest_rows": 0, "universe": 1, "pct": 0.0},
                "source": "TAIFEX", "last_sync": "2026-10-18T20:50:56+08:00",
                "error": "FUTURES_OI_EMPTY",
            }],
        ))
        _write(tmp_path / "data" / "fundamentals_status.json", _fundamentals_report(
            status="partial", reason="PARTIAL_COVERAGE:145/1997",
        ))
        monkeypatch.setattr("api.routers.terminal.REPO_ROOT", tmp_path)

        payload = TestClient(app).get("/api/terminal/system_diagnostics").json()
        zmc = payload["zero_mock_compliance"]
        assert zmc["status"] == "DEGRADED"
        assert zmc["checks"]["daily_data_chain"]["state"] == "FAIL"
        assert "FUTURES_OI_EMPTY" in zmc["checks"]["daily_data_chain"]["reason"]
        assert zmc["checks"]["fundamental_coverage"]["state"] == "FAIL"
        assert "PARTIAL_COVERAGE:145/1997" in zmc["checks"]["fundamental_coverage"]["reason"]
        assert zmc["daily_data_chain_available"] is False
        assert zmc["fundamentals_complete"] is False
        assert payload["data_health"]["status"] == "degraded"

    def test_overview_includes_the_same_report_health(self, monkeypatch):
        from api.routers import market
        from api.services import report_health_service

        marker = {"status": "degraded", "reasons": ["daily_chain:taifex:FUTURES_OI_EMPTY"]}
        monkeypatch.setattr(report_health_service, "build_report_health", lambda *a, **k: marker)
        monkeypatch.setattr("taiwan_strategy.facade.get_market_regime_info", lambda: ("unknown", {}))
        monkeypatch.setattr(market, "get_live_taiex", lambda: {"status": "DATA_UNAVAILABLE"})
        out = market._compute_overview()["data"]
        assert out["data_health"] is marker

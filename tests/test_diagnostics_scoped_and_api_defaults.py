# -*- coding: utf-8 -*-
"""
tests/test_diagnostics_scoped_and_api_defaults.py
驗證：
  - /api/terminal/system_diagnostics 不再宣稱全庫 Zero-Mock 合規，且異常資料會降級。
  - PairsBacktestRequest / ETFArbitrageRequest 不再自動補市場資料或回測資金。
"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import app
from api.services.terminal_diagnostics_service import TerminalDiagnosticsService


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def _clear_diag_cache():
    TerminalDiagnosticsService._DIAG_CACHE["data"] = None
    TerminalDiagnosticsService._DIAG_CACHE["ts"] = 0.0


@pytest.fixture(autouse=True)
def _reset_diag_cache():
    _clear_diag_cache()
    yield
    _clear_diag_cache()


class TestScopedDiagnostics:
    def test_status_is_scoped_not_full_library_compliance(self, client):
        _clear_diag_cache()
        r = client.get("/api/terminal/system_diagnostics")
        assert r.status_code == 200
        z = r.json()["zero_mock_compliance"]
        assert z["status"] in ("SCOPED_CHECKS_PASSED", "DEGRADED", "UNVERIFIED")
        assert z["status"] != "VERIFIED_COMPLIANT"
        assert "100%" not in z["policy"]
        assert z["scope"]["certification"] == "NONE"
        assert "all core/api modules" in z["scope"]["not_checked"]
        assert set(z["checks"]) == {
            "taifex_options_oi",
            "market_breadth",
            "pure_factor_benchmarks",
            "decision_cycle_report",
            "daily_data_chain",
            "fundamental_coverage",
        }

    def test_injected_anomaly_cannot_pass_scoped_checks(self, client, tmp_path, monkeypatch):
        from api.routers import terminal as terminal_router

        data_dir = tmp_path / "data"
        reports_dir = tmp_path / "reports"
        data_dir.mkdir()
        reports_dir.mkdir()

        db_path = data_dir / "institutional.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("CREATE TABLE taifex_options_daily (trade_date TEXT, open_interest REAL)")
            conn.execute(
                "INSERT INTO taifex_options_daily VALUES (?, ?)",
                ("2026-10-18", -5.0),  # 異常：沒有任何正 OI
            )
            conn.execute("CREATE TABLE market_breadth_daily (date TEXT)")
            conn.execute("INSERT INTO market_breadth_daily VALUES (?)", ("2026-10-18",))
            conn.commit()
        finally:
            conn.close()

        (data_dir / "pure_factor_benchmarks.json").write_text(
            json.dumps({
                "status": "success",
                "generated_at": "2026-10-18",
                "stock_universe_count": 10,
                "factors": {"mom_5": {"mean_rank_ic": "not-a-number"}},
            }),
            encoding="utf-8",
        )
        (reports_dir / "latest_omni_cycle.json").write_text(
            json.dumps({
                "as_of_date": "2026-10-18",
                "data_coverage": 1.5,  # 異常：不可能大於 1
                "decision_cards": [{"perfect_storm_score": 50.0, "engine_health_gate": {}}],
                "engine_health": {"completeness_score": 1.0, "failed_engines": []},
            }),
            encoding="utf-8",
        )

        monkeypatch.setattr(terminal_router, "REPO_ROOT", tmp_path)
        _clear_diag_cache()
        r = client.get("/api/terminal/system_diagnostics")
        assert r.status_code == 200
        z = r.json()["zero_mock_compliance"]
        assert z["status"] == "DEGRADED"
        assert z["status"] != "SCOPED_CHECKS_PASSED"
        assert z["checks"]["taifex_options_oi"]["state"] == "FAIL"
        assert z["checks"]["pure_factor_benchmarks"]["state"] == "FAIL"
        assert z["checks"]["decision_cycle_report"]["state"] == "FAIL"


class TestApiRequestDefaults:
    def test_pairs_backtest_requires_initial_capital(self, client):
        r = client.post(
            "/api/terminal/statarb/pairs_backtest",
            json={"symbol_y": "2330", "symbol_x": "2303"},
        )
        assert r.status_code == 422
        assert any(e["loc"][-1] == "initial_capital" for e in r.json()["detail"])

    def test_pairs_backtest_with_capital_marks_caller_assumption(self, client, monkeypatch):
        from api.services.terminal_arbitrage_service import TerminalArbitrageService

        monkeypatch.setattr(
            TerminalArbitrageService,
            "backtest_pairs",
            classmethod(lambda cls, **kwargs: {"status": "success", "echo": kwargs}),
        )
        r = client.post(
            "/api/terminal/statarb/pairs_backtest",
            json={
                "symbol_y": "2330",
                "symbol_x": "2303",
                "initial_capital": 1_000_000.0,
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["echo"]["initial_capital"] == 1_000_000.0
        assert body["input_provenance"]["initial_capital"]["source"] == "caller"
        assert body["input_provenance"]["tier"]["source"] == "default_assumption"

    def test_etf_arbitrage_requires_market_inputs(self, client):
        r = client.post("/api/terminal/statarb/etf_arbitrage_bands", json={})
        assert r.status_code == 422
        missing = {e["loc"][-1] for e in r.json()["detail"]}
        assert {"basket_spot", "futures_price"} <= missing

    def test_etf_arbitrage_with_inputs_labels_assumptions(self, client):
        r = client.post(
            "/api/terminal/statarb/etf_arbitrage_bands",
            json={
                "basket_spot": 20000.0,
                "futures_price": 20050.0,
                "days_to_expiry": 10,
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["arbitrage"]["basket_spot"] == 20000.0
        assert body["arbitrage"]["futures_price"] == 20050.0
        assert body["input_provenance"]["basket_spot"] == {
            "source": "caller", "kind": "market_data",
        }
        assert body["assumptions"]["days_to_expiry"]["source"] == "caller"
        assert body["assumptions"]["tracking_error_bps"]["source"] == "default_assumption"

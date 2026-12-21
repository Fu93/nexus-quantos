# -*- coding: utf-8 -*-
"""
tests/test_terminal_oms_arbitrage_endpoints.py
驗證 Alpha-to-Execution 管線與跨市場套利 API 端點之生產契約與響應
"""
import pytest
from fastapi.testclient import TestClient
from app import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


class TestTerminalOmsAndArbitrageEndpoints:
    """驗證新接線的買方閉環與跨市場套利 API 端點"""

    def test_cross_market_arbitrage_endpoint(self, client):
        r = client.get(
            "/api/terminal/arbitrage/cross_market",
            params={
                "leader": "BTCUSDT",
                "leader_change_pct": 2.5,
                "laggard": "TXF_NIGHT",
                "laggard_price": 23250.0,
                "laggard_ref_price": 23000.0,
                "beta": 0.85
            }
        )
        assert r.status_code == 200
        data = r.json()
        assert data.get("status") == "success"
        sig = data.get("signal", {})
        assert "strategy_type" in sig
        assert "action" in sig
        assert "dynamic_beta" in sig
        assert "z_score" in sig
        assert "long_leg" in sig
        assert "short_leg" in sig

    @pytest.mark.live_data
    def test_oms_rebalance_plan_endpoint(self, client):
        payload = {
            "symbols": ["2330", "2317", "2454"],
            "total_capital": 3_000_000.0,
            "current_cash": 1_000_000.0,
            "current_positions": {"2330": 1000},
            "strategy": "ALMGREN_CHRISS"
        }
        r = client.post("/api/terminal/oms/rebalance_plan", json=payload)
        assert r.status_code == 200
        data = r.json()
        assert data.get("status") == "success"
        assert "plan_id" in data
        assert data.get("plan_id", "").startswith("PLAN-")
        assert "parent_orders_count" in data
        assert "child_orders_count" in data
        assert "delta_shares" in data
        assert "target_weights" in data

    def test_omni_cycle_and_health_endpoints(self, client):
        """驗證全模組最新閉環週期與健康度端點響應"""
        r_cycle = client.get("/api/terminal/omni/latest_cycle")
        assert r_cycle.status_code == 200
        cycle_data = r_cycle.json()
        assert "execution_status" in cycle_data or "status" in cycle_data

        r_health = client.get("/api/terminal/omni/health")
        assert r_health.status_code == 200
        health_data = r_health.json()
        assert "completeness_score" in health_data


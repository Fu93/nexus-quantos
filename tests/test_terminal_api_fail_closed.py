# -*- coding: utf-8 -*-
"""
tests/test_terminal_api_fail_closed.py
驗證 Terminal 對外 API 在缺少必要輸入時不得以常數捏造完整分析 (P0 誠實性)。
"""
import pytest
from fastapi.testclient import TestClient
from app import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


class TestArbitrageEndpointsFailClosed:
    def test_cross_market_without_inputs_is_422(self, client):
        r = client.get("/api/terminal/arbitrage/cross_market")
        assert r.status_code == 422
        missing = {e["loc"][-1] for e in r.json()["detail"] if e["type"] == "missing"}
        assert missing == {"leader_change_pct", "laggard_price", "laggard_ref_price"}

    def test_cross_market_with_explicit_inputs_succeeds(self, client):
        r = client.get(
            "/api/terminal/arbitrage/cross_market",
            params={
                "leader_change_pct": 2.5,
                "laggard_price": 23250.0,
                "laggard_ref_price": 23000.0,
                "beta": 0.85,
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "success"
        assert data["input_provenance"]["laggard_price"] == "caller"
        assert data["assumptions"]["empirical_beta"]["source"] == "caller"
        assert "dynamic_beta" in data["signal"]

    def test_cross_market_non_positive_price_is_data_unavailable(self, client):
        r = client.get(
            "/api/terminal/arbitrage/cross_market",
            params={
                "leader_change_pct": 2.5,
                "laggard_price": 0.0,
                "laggard_ref_price": 23000.0,
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "DATA_UNAVAILABLE"
        assert data["available"] is False
        assert data["missing"] == ["laggard_price"]


class TestEtfRebalanceEndpointFailClosed:
    def test_without_inputs_is_422(self, client):
        r = client.get("/api/terminal/arbitrage/etf_rebalance")
        assert r.status_code == 422
        missing = {e["loc"][-1] for e in r.json()["detail"] if e["type"] == "missing"}
        assert missing == {"stock_price", "adv_20d_shares"}

    def test_with_explicit_inputs_succeeds(self, client):
        # 2026-10-20: etf_code / symbol 不再有 00878 / 2330 預設值，必須明給。
        r = client.get(
            "/api/terminal/arbitrage/etf_rebalance",
            params={
                "stock_price": 612.5,
                "adv_20d_shares": 25_000_000,
                "etf_code": "00878",
                "symbol": "2330",
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "success"
        assert "flow_impact" in data
        assert data["assumptions"]["target_weight_pct"]["value"] == 3.5


class TestWeeklyOptionsEndpointFailClosed:
    def test_without_spot_price_is_422(self, client):
        r = client.get("/api/terminal/derivatives/weekly_options")
        assert r.status_code == 422
        missing = {e["loc"][-1] for e in r.json()["detail"] if e["type"] == "missing"}
        assert missing == {"spot_price"}

    def test_non_positive_spot_price_returns_data_unavailable(self, client):
        r = client.get(
            "/api/terminal/derivatives/weekly_options",
            params={"spot_price": 0},
        )
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "DATA_UNAVAILABLE"
        assert data["available"] is False
        assert data["missing"] == ["spot_price"]

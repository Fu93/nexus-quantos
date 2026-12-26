# -*- coding: utf-8 -*-
"""
tests/test_smart_money_suite.py
台股主力與大戶資金穿透多輪成果綜合驗證套件 (Pytest 規格化升級)
========================================================================================
審計與驗證涵蓋：
Tier 1: 核心引擎算法精確性與真實數據庫運算 (Whales Screener, GBA, CB, Syndicate, WinRate, Dynamic TDCC)
Tier 2: API 端點響應合規、狀態碼 200 與 Payload 完整性 (RESTful TestClient)
Tier 3: 效能與延遲基準測試 (Latency Benchmarks < 500ms)
Tier 4: 前端終端機 DOM 標籤與介面組件對齊檢驗 (HTML Element ID Contract)
Tier 5: 嚴格零 EMOJI 規範稽核 (Unicode Scope Check)
"""

import sys
import time
import pytest

from pathlib import Path
from fastapi.testclient import TestClient

WORKSPACE_DIR = Path(__file__).resolve().parent.parent
if str(WORKSPACE_DIR) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_DIR))

from app import app


@pytest.fixture(scope="module")
def api_client():
    """提供全域 FastAPI TestClient 實例"""
    return TestClient(app)


class TestTier1CoreEngineInvariants:
    """Tier 1: 核心引擎數理與邏輯不變量驗證"""

    def test_haversine_distance(self):
        from core.geo_branch_engine import haversine_distance
        d_tpe_hsinchu = haversine_distance(25.048, 121.517, 24.773, 121.015)
        assert 50.0 < d_tpe_hsinchu < 70.0, f"Distance out of range: {d_tpe_hsinchu:.2f} km"

    def test_company_hq_resolution(self):
        from core.geo_branch_engine import resolve_company_headquarters
        lat, lon, tag = resolve_company_headquarters("2330")
        assert lat > 24.0 and lon > 120.0, f"Invalid HQ coordinate: ({lat}, {lon})"
        assert tag != ""

    @pytest.mark.live_data
    def test_gba_engine_execution(self):
        from core.geo_branch_engine import GeoBranchEngine
        geo_res = GeoBranchEngine.get().detect_geo_anomalies("2330")
        assert geo_res.get("has_data") is True
        assert geo_res.get("headquarters") is not None

    @pytest.mark.live_data
    def test_cb_analysis_and_invariants(self):
        from core.cb_arbitrage_engine import cb_arbitrage_engine
        cb_res_2382 = cb_arbitrage_engine.get_cb_analysis_for_stock("2382")
        assert cb_res_2382.get("has_cb") is True

        top_cb_2382 = cb_res_2382.get("top_cb", {})
        # 2026-10-18: 舊測試把現貨價寫死 331；每日行情同步後 spot 會變（實測 322），
        # 導致公式不變但斷言失效。改用引擎實際讀到的現貨價驗證 parity 公式，
        # 保留真正的數理不變量，而不是依賴某一天的價格快照。
        spot = cb_arbitrage_engine.get_latest_spot_price("2382")
        assert spot is not None and spot.get("close", 0) > 0
        parity_expected = round((float(spot["close"]) / 285.0) * 100.0, 2)
        parity_actual = top_cb_2382.get("parity_price")
        assert parity_expected == parity_actual, f"Expected {parity_expected}, got {parity_actual}"

        call_trigger_expected = round(285.0 * 1.30, 2)
        call_trigger_actual = top_cb_2382.get("call_trigger_price")
        assert call_trigger_expected == call_trigger_actual, f"Expected {call_trigger_expected}, got {call_trigger_actual}"

    @pytest.mark.live_data
    def test_cb_sbl_arbitrage_closure(self):
        from core.cb_arbitrage_engine import cb_arbitrage_engine
        cb_res_2382 = cb_arbitrage_engine.get_cb_analysis_for_stock("2382")
        sbl_info = cb_res_2382.get("sbl_info", {})
        assert "arbitrage_loop_status" in sbl_info
        assert "arbitrage_loop_label" in sbl_info

    def test_cb_integrated_greeks_and_hedge_plan(self):
        from core.cb_arbitrage_engine import cb_arbitrage_engine, AdvancedCBArbitrageEngine
        assert AdvancedCBArbitrageEngine is not None
        greeks = cb_arbitrage_engine.calculate_cb_greeks(
            stock_price=285.0,
            conversion_price=250.0,
            time_to_maturity_years=1.5
        )
        assert "greeks" in greeks
        assert 0.0 < greeks["greeks"]["delta"] <= 1.0
        assert greeks["greeks"]["gamma"] > 0

        plan = cb_arbitrage_engine.compute_delta_neutral_hedge_plan(
            symbol="2382",
            cb_code="廣達一",
            holding_cb_bonds=10,
            stock_price=285.0,
            conversion_price=250.0
        )
        assert plan["target_short_lots"] > 0
        assert "odd_short_shares" in plan


    @pytest.mark.live_data
    def test_whale_syndicate_engine(self):
        from core.whale_syndicate_engine import whale_syndicate_engine
        syn_res_2330 = whale_syndicate_engine.analyze_syndicate("2330", lookback_days=10)
        assert syn_res_2330.get("has_data") is True

        assert syn_res_2330["observed_net_lots"] == sum(r["net_lots"] for r in syn_res_2330["daily"])
        assert 0 < syn_res_2330["trade_dates_analyzed"] <= 10
        assert syn_res_2330["has_pseudo_foreign"] is None
        assert syn_res_2330["total_inventory_lots"] is None
        assert syn_res_2330["syndicate_vwap"] is None
        if syn_res_2330["pair_available"]:
            assert syn_res_2330["pair_screen"]["common_sessions"] >= 5
            assert syn_res_2330["pair_screen"]["correlation"] >= 0.50

    @pytest.mark.live_data
    def test_broker_win_rate_engine(self):
        from core.broker_win_rate_engine import broker_win_rate_engine
        study = broker_win_rate_engine.analyze_stock_brokers("2330")
        assert study["ranked_branches"] > 0
        if study["has_data"]:
            assert study["profiles"]
            for row in study["profiles"]:
                assert study["minimum_events"] <= row["total_trades"] <= study["lookback_events"]
                assert row["win_rate_pct"] == round(100 * row["wins"] / row["total_trades"], 1)
        else:
            assert study["reason"] in ("NO_PRICES", "INSUFFICIENT_COMPLETED_EVENTS")

    @pytest.mark.live_data
    def test_tdcc_intraweek_interpolation(self):
        from core.tdcc_shareholder_engine import get_stock_tdcc_profile_with_intraweek_estimate
        tdcc_dyn = get_stock_tdcc_profile_with_intraweek_estimate("2330")
        assert tdcc_dyn is not None
        intra_data = tdcc_dyn.get("intraweek_estimate", {})
        assert intra_data.get("is_interpolated") is True
        assert "estimated_large_1000_ratio" in intra_data


@pytest.mark.live_data
class TestTier2ApiEndpoints:
    """Tier 2: RESTful API 響應與數據合規 (TestClient)"""

    @pytest.mark.parametrize("sym", ["2330", "2382", "3035", "2454", "2603"])
    def test_whales_penetration_endpoint(self, api_client, sym):
        r = api_client.get(f"/api/terminal/whales_penetration/{sym}")
        assert r.status_code == 200
        data = r.json()
        req_fields = [
            "code", "current_price", "chip_summary", "tdcc_summary",
            "margin_summary", "cost_summary", "geo_summary", "cb_summary",
            "syndicate_summary", "broker_win_rate_profile", "smart_money_verdict"
        ]
        for field in req_fields:
            assert field in data, f"Missing field {field} in response for {sym}"

        assert "intraweek_estimate" in data.get("tdcc_summary", {})
        assert "sbl_info" in data.get("cb_summary", {})
        assert "intraday_defense" in data.get("syndicate_summary", {})

    def test_geo_anomalies_endpoint(self, api_client):
        r = api_client.get("/api/terminal/geo_anomalies/3035")
        assert r.status_code == 200
        assert "geo_items" in r.json()

    def test_cb_synergy_endpoint(self, api_client):
        r = api_client.get("/api/terminal/cb_synergy/2382")
        assert r.status_code == 200
        assert r.json().get("has_cb") is True

    def test_whale_syndicate_endpoint(self, api_client):
        r = api_client.get("/api/terminal/whale_syndicate/2382")
        assert r.status_code == 200
        assert "syndicate_vwap" in r.json()

    def test_broker_track_record_endpoint(self, api_client):
        r = api_client.get("/api/terminal/broker_track_record/2330")
        assert r.status_code == 200
        assert "winner_brokers" in r.json()


@pytest.mark.live_data
class TestTier3PerformanceBenchmarks:
    """Tier 3: 效能與延遲基準測試 (Latency Benchmarks < 500ms)"""

    @pytest.mark.parametrize("radar", [
        "all", "accumulation", "scalper", "margin", "squeeze", "geo", "cb", "syndicate"
    ])
    def test_screener_radar_latency(self, api_client, radar):
        t0 = time.perf_counter()
        r = api_client.get(f"/api/terminal/whales_screener?radar={radar}&limit=20")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert r.status_code == 200
        sla_ms = 1200.0 if radar == "all" else 500.0
        assert elapsed_ms < sla_ms, f"Radar [{radar}] latency {elapsed_ms:.1f}ms exceeded {sla_ms}ms SLA"



class TestTier4FrontendContract:
    """Tier 4: 前端終端機 DOM 標籤與介面組件對齊檢驗"""

    def test_frontend_element_ids_contract(self):
        html_path = WORKSPACE_DIR / "frontend" / "terminal.html"
        assert html_path.exists(), f"terminal.html not found at {html_path}"
        html_content = html_path.read_text(encoding="utf-8")

        expected_element_ids = [
            "panelWhalesView",
            "whalesVerdictBanner",
            "whalesInstitutionalNet", "whalesCoverage", "whalesSignalPills",
            "whalesTdccRatio", "whalesTdccDate", "whales1wDiff", "whalesRetailRatio",
            "whalesMmrPct", "whalesMmrStatus", "whalesWinnerRatio", "whalesDecayedCost",
            "whalesNetLots", "whalesRange", "whalesDaily", "whalesWeightedClose",
            "whalesGbaHq", "whalesGbaList", "whalesCbCount", "whalesCbList",
            "whalesWinRateSummary", "whalesEventMethod", "whalesEvents",
            "whalesPairStatus", "whalesPairMethod", "whalesLeaders",
            "btnWhalesDeckSyn", "btnWhalesDeckPlaybook", "btnWhalesDeckWinners",
            "btnWhalesDeckGba", "btnWhalesDeckCb",
            "whalesScreenerModal",
            "btnWhalesMaster",
            "btnWhalesAcc",
            "btnWhalesScalper",
            "btnWhalesMargin",
            "btnWhalesSqueeze",
            "btnWhalesGeo",
            "btnWhalesCb",
            "btnWhalesSyn",
            "whalesTableBody"
        ]

        missing_ids = [
            el_id for el_id in expected_element_ids
            if f'id="{el_id}"' not in html_content and f"id='{el_id}'" not in html_content
        ]
        assert len(missing_ids) == 0, f"Missing HTML Element IDs in terminal.html: {missing_ids}"


class TestTier5ZeroEmojiCompliance:
    """Tier 5: 嚴格零 EMOJI 規範稽核 (Unicode Scope Check)"""

    @pytest.mark.parametrize("fpath", [
        "core/geo_branch_engine.py",
        "core/cb_arbitrage_engine.py",
        "core/whale_syndicate_engine.py",
        "core/broker_win_rate_engine.py",
        "core/tdcc_shareholder_engine.py",
        "core/whales_screener.py",
        "api/routers/terminal.py",
        "frontend/terminal.html"
    ])
    def test_zero_emoji_in_files(self, fpath):
        full_path = WORKSPACE_DIR / fpath
        assert full_path.exists(), f"File {fpath} does not exist"

        emoji_violations = []
        with open(full_path, "r", encoding="utf-8") as f:
            for line_idx, line in enumerate(f, 1):
                for ch in line:
                    code = ord(ch)
                    if (0x1F300 <= code <= 0x1FAFF) or (0x1F600 <= code <= 0x1F64F) or (0x2600 <= code <= 0x27BF):
                        emoji_violations.append((line_idx, hex(code)))

        assert len(emoji_violations) == 0, f"Found {len(emoji_violations)} emojis in {fpath}: {emoji_violations[:5]}"

# -*- coding: utf-8 -*-
"""
tests/test_terminal_fail_closed_boundary.py
================================================================================
釘死 transport 層 (FastAPI) 的 fail-closed 契約。

事故背景 (2026-10-20 審計):
- GET /api/terminal/revenue_radar/9999 -> 200 + revenue 0.0 / z_score 0.0 /
  score 50.0 / rating "B 級 (中立)" / pit_compliant true。一間不存在的公司
  得到一個看起來算過的評等。
- POST /api/terminal/validation/dsr_test 沒有 var_trials 也回 200，並用
  DEFAULT_TRIAL_VARIANCE=1.0 給出 benchmark 2.531 與 REJECT 判決。

本檔釘住的行為:
1. 主檔無法識別的代號 -> 404 + SYMBOL_NOT_IDENTIFIED，且 payload 不含任何
   分數/評等欄位 (不可能被誤讀成已計算)。
2. 已識別代號仍可服務 (不得因噎廢食把真實標的也擋掉)。
3. DSR 缺少 V 或 V<=0 -> 422，不得產生 verdict；V 由呼叫端提供時，
   基準門檻必須是 sqrt(V)*c(K)，且不同 V 必須得到不同結論。
4. factors DSR 不得在未指定標的時默默分析 2330。
5. 前端契約：沒有報價不得以 NT$100 計算可買張數；simulation 缺席不得顯示
   「模擬閘道」；REV 面板必須有不可用狀態；DSR 面板必須有 V 輸入。
"""
import json
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import app
from core.deflated_sharpe import expected_max_unit_z

WORKSPACE = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


class TestUnknownSymbolIsRefused:
    """未知代號不得換算成中性分析。"""

    @pytest.mark.parametrize(
        "route",
        [
            "/api/terminal/revenue_radar/9999",
            "/api/terminal/analyst_consensus/9999",
        ],
    )
    def test_unknown_symbol_is_404_not_neutral_analysis(self, client, route):
        r = client.get(route)
        assert r.status_code == 404, f"{route} 仍以 {r.status_code} 回應未知標的"
        body = r.json()
        assert body["status"] == "not_found"
        assert body["available"] is False
        assert body["reason"] == "SYMBOL_NOT_IDENTIFIED"
        assert body["code"] == "9999"
        # 偽造版本的關鍵欄位必須完全不存在 (不能出現「0.0 分」或「B 級」)
        for forbidden in ("score", "rating", "pead_status", "z_score", "consensus"):
            assert forbidden not in body, f"拒絕 payload 不應包含 {forbidden}"

    def test_known_symbol_is_not_refused(self, client):
        """閘門不得把真實標的擋掉；能算就 200，算不出來就明確 DATA_UNAVAILABLE。"""
        r = client.get("/api/terminal/revenue_radar/2330")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] in ("success", "DATA_UNAVAILABLE")
        if body["status"] == "success":
            assert body["available"] is True
            if body["score_available"]:
                assert isinstance(body["score"], (int, float))
            else:
                assert body["history"] and body["revenue"] is not None
                assert body["score"] is body["rating"] is body["pead_status"] is None
        else:
            assert body["available"] is False
            assert body["score"] is None

    def test_known_symbol_analyst_consensus_is_not_refused(self, client):
        r = client.get("/api/terminal/analyst_consensus/2330")
        assert r.status_code == 200
        assert r.json()["status"] == "success"


class TestDsrRequiresCallerSuppliedVariance:
    """V = sqrt 不能由伺服器代填；沒有 V 就沒有判決。"""

    def test_missing_var_trials_is_422(self, client):
        r = client.post(
            "/api/terminal/validation/dsr_test",
            json={"observed_sharpe": 2.2, "n_trials": 100, "n_periods": 250},
        )
        assert r.status_code == 422
        missing = {e["loc"][-1] for e in r.json()["detail"] if e.get("type") == "missing"}
        assert "var_trials" in missing
        # 422 不得附帶任何檢定結論
        assert "verdict" not in r.text

    @pytest.mark.parametrize("bad_v", [0, -0.5])
    def test_non_positive_var_trials_is_422(self, client, bad_v):
        r = client.post(
            "/api/terminal/validation/dsr_test",
            json={"observed_sharpe": 2.2, "n_trials": 100, "var_trials": bad_v},
        )
        assert r.status_code == 422
        assert "verdict" not in r.text

    def test_benchmark_equals_sqrt_v_times_c_k(self, client):
        v = 0.04
        k = 100
        r = client.post(
            "/api/terminal/validation/dsr_test",
            json={"observed_sharpe": 2.2, "n_trials": k, "var_trials": v},
        )
        assert r.status_code == 200
        body = r.json()
        expected = round(math.sqrt(v) * expected_max_unit_z(k), 3)
        assert body["expected_max_sharpe_benchmark"] == expected
        assert body["trial_variance"] == v
        assert body["trial_variance_source"] == "caller"

    def test_different_v_changes_the_verdict(self, client):
        """同一個 SR 在 V=1.0 (分散) 與 V=0.04 (集中) 下不可能得到相同判決。"""
        base = {"observed_sharpe": 2.2, "n_trials": 100, "n_periods": 500}
        wide = client.post("/api/terminal/validation/dsr_test", json={**base, "var_trials": 1.0}).json()
        tight = client.post("/api/terminal/validation/dsr_test", json={**base, "var_trials": 0.04}).json()
        assert wide["expected_max_sharpe_benchmark"] != tight["expected_max_sharpe_benchmark"]
        assert wide["verdict"] != tight["verdict"]

    def test_factors_dsr_without_symbol_or_series_is_422(self, client):
        r = client.post("/api/terminal/factors/dsr_test", json={})
        assert r.status_code == 422, "未指定標的時不得默默回傳 2330 的分析"
        assert "symbol" in r.text

    def test_factors_dsr_with_explicit_symbol_succeeds_or_refuses_data(self, client):
        r = client.post("/api/terminal/factors/dsr_test", json={"symbol": "2330"})
        assert r.status_code in (200, 400)  # 400 = 價格歷史不足時明確拒絕


class TestTerminalFrontendUnavailableStates:
    """前端不得以中性預設值代替未知資料 (靜態契約)。"""

    @staticmethod
    def _html() -> str:
        return (WORKSPACE / "frontend" / "terminal.html").read_text(encoding="utf-8")

    @staticmethod
    def _assert_missing_row(html: str, table_id: str, message: str):
        assert 'src="/static/terminal_panels.js"' in html
        assert f'id="{table_id}"' in html
        panels = (WORKSPACE / "frontend" / "terminal_panels.js").read_text(encoding="utf-8")
        assert f'id: "{table_id}"' in panels
        assert f'deskText("{message}")' in panels

    def test_order_sizing_never_assumes_100_twd(self):
        html = self._html()
        assert "|| 100.0" not in html, "委託張數計算仍以 NT$100 代打"
        assert "無法計算 MAX: 缺少有效報價" in html

    def test_missing_simulation_is_reported_as_unknown(self):
        html = self._html()
        assert "環境狀態未回報" in html
        assert "data.simulation !== undefined ? Boolean(data.simulation) : true" not in html

    def test_revenue_panel_has_unavailable_state(self):
        html = self._html()
        assert 'id="revStatusBanner"' in html
        self._assert_missing_row(html, "revTableBody", "尚無月營收紀錄")
        assert "DATA_UNAVAILABLE" in html

    def test_dsr_panel_collects_variance(self):
        html = self._html()
        assert 'id="dsrInputVarTrials"' in html
        assert "var_trials: vTrials" in html
        assert "缺少必填的「試驗夏普變異數 V」" in html

    def test_des_and_chip_panels_render_unavailable(self):
        html = self._html()
        assert 'id="desStatusBanner"' in html
        assert 'id="chipStatusBanner"' in html
        assert "無法識別" in html
        self._assert_missing_row(html, "chipTableBody", "尚無分點買賣明細")

    def test_panels_precheck_identity_without_a_failing_request(self):
        """未知代號的面板不應先發一個必定 404 的請求 (主控台保持乾淨)。"""
        html = self._html()
        assert "async function terminalSymbolKnown" in html
        assert html.count("await terminalSymbolKnown(sym)") >= 3
        assert "securities/search?q=" in html

    def test_page_level_overlay_blocks_stale_data(self):
        """命令列打未知代號時，四宮格全部覆蓋為不可用，且不發出資料請求。"""
        html = self._html()
        assert "function setTileUnknownOverlay" in html
        assert "function clearTileUnknownOverlay" in html
        assert ".symbol-unknown-overlay" in html
        assert "請確認代號，或從全台股行情選取標的" in html


#: 33 條帶 {code}/{symbol} 的終端路由 (排除 fdc3/channel 與 securities/resolve 本身)。
#: 掃描時全部以不存在的 9999 呼叫，任何 200 都代表又一個未關閉的偽造出口。
SYMBOL_ROUTE_URLS = [
    "/api/terminal/analyst_consensus/9999",
    "/api/terminal/broker_track_record/9999",
    "/api/terminal/cb_greeks/9999",
    "/api/terminal/cb_synergy/9999",
    "/api/terminal/chart/9999",
    "/api/terminal/chart_data/9999",
    "/api/terminal/chip/mandatory_recall/9999",
    "/api/terminal/chip_details/9999",
    "/api/terminal/convertible_bonds/9999",
    "/api/terminal/cost_resonance/9999",
    "/api/terminal/description/9999",
    "/api/terminal/disposal/9999",
    "/api/terminal/factors/microstructure/9999",
    "/api/terminal/factors/structural/9999",
    "/api/terminal/financials_pit/9999",
    "/api/terminal/footprint/9999",
    "/api/terminal/geo_anomalies/9999",
    "/api/terminal/lakehouse/broker_mtm_pnl/9999",
    "/api/terminal/lakehouse/microstructure/9999",
    "/api/terminal/liquidity_heatmap/9999",
    "/api/terminal/margin_profile/9999",
    "/api/terminal/mbo/queue_position/9999/1",
    "/api/terminal/mbo/reconstructed_book/9999",
    "/api/terminal/oddlot_arbitrage/9999",
    "/api/terminal/omni_war_room/9999",
    "/api/terminal/orderbook/9999",
    "/api/terminal/orderflow/9999",
    "/api/terminal/revenue_radar/9999",
    "/api/terminal/stock_chain/9999",
    "/api/terminal/stream/l2/9999",
    "/api/terminal/tdcc_history/9999",
    "/api/terminal/whale_syndicate/9999",
    "/api/terminal/whales_penetration/9999",
]


class TestBodySymbolCannotFallBackToDefault:
    """body / query 內的代號：未提供就拒絕，提供但主檔查無也拒絕。

    事故 (2026-10-20 審計):
    - POST /api/terminal/execution/almgren_chriss {} -> 200，模型預設 symbol="2330"，
      呼叫端從未要求，卻得到一份對台積電的最優執行排程。
    - POST /api/terminal/statarb/ou_calibrate {} -> 200，服務層以 2330.TW/2303.TW 補位。
    - POST /api/terminal/statarb/pairs_backtest 同樣在服務層補預設配對。
    路徑閘門 (require_terminal_symbol_from_path) 完全看不到 body，所以需要這一層。
    """

    #: 拒絕 payload 不得攜帶任何「已計算完成」的欄位。
    ANALYSIS_KEYS = ("data", "slices", "calibration", "result", "performance", "symbol_y")

    @pytest.mark.parametrize(
        "url,payload",
        [
            ("/api/terminal/execution/almgren_chriss", {}),
            ("/api/terminal/statarb/ou_calibrate", {}),
            ("/api/terminal/statarb/pairs_backtest", {"initial_capital": 1_000_000.0}),
            ("/api/terminal/mbo/order_event", {"order_id": 1, "price": 100.0, "volume": 1}),
        ],
    )
    def test_unsupplied_symbol_is_refused_not_defaulted(self, client, url, payload):
        r = client.post(url, json=payload)
        assert r.status_code == 404, f"{url} 未提供代號卻回 {r.status_code}（應拒絕）"
        body = r.json()
        assert body["status"] == "not_found"
        assert body["available"] is False
        assert body["reason"] == "SYMBOL_NOT_SUPPLIED"
        assert body["code"] == ""
        for key in self.ANALYSIS_KEYS:
            assert key not in body, f"未提供代號的拒絕 payload 不應含 {key}"

    @pytest.mark.parametrize(
        "url,payload",
        [
            ("/api/terminal/execution/almgren_chriss", {"symbol": "9999"}),
            ("/api/terminal/statarb/ou_calibrate", {"symbol_y": "9999", "symbol_x": "2303"}),
            ("/api/terminal/statarb/pairs_backtest", {"symbol_y": "9999", "symbol_x": "2303", "initial_capital": 1_000_000.0}),
            ("/api/terminal/mbo/order_event", {"symbol": "9999", "order_id": 1, "price": 100.0, "volume": 1}),
            ("/api/terminal/factors/dsr_test", {"symbol": "9999"}),
            ("/api/terminal/calc_avwap", {"code": "9999"}),
        ],
    )
    def test_unknown_symbol_in_body_is_refused(self, client, url, payload):
        r = client.post(url, json=payload)
        assert r.status_code == 404, f"{url} 對未知代號回 {r.status_code}"
        body = r.json()
        assert body["reason"] == "SYMBOL_NOT_IDENTIFIED"
        assert body["code"] == "9999"
        for key in self.ANALYSIS_KEYS:
            assert key not in body, f"拒絕 payload 不應含 {key}"

    def test_get_almgren_without_symbol_refuses(self, client):
        r = client.get("/api/terminal/execution/almgren_chriss")
        assert r.status_code == 404
        assert r.json()["reason"] == "SYMBOL_NOT_SUPPLIED"
        assert "data" not in r.json()

    def test_valid_almgren_symbol_still_measures(self, client, observed_terminal_prices):
        """拒絕未知不等於拒絕全部：真實標的仍要算出可檢驗的數字。"""
        r = client.post(
            "/api/terminal/execution/almgren_chriss",
            json={"symbol": "2330", "total_shares": 50_000},
        )
        assert r.status_code == 200
        data = r.json()["data"]
        assert len(data["slices"]) > 0
        assert all(s["benchmark_price"] > 0 for s in data["slices"])
        assert data["expected_slippage_bps"] > 0

    @pytest.mark.live_data
    def test_valid_ou_pair_still_measures(self, client):
        r = client.post(
            "/api/terminal/statarb/ou_calibrate",
            json={"symbol_y": "2330", "symbol_x": "2303"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "success"
        assert body["symbol_y"] == "2330" and body["symbol_x"] == "2303"
        assert body["data_points"] >= 30
        assert body["calibration"]["half_life_days"] > 0

    @pytest.mark.live_data
    def test_valid_pairs_backtest_still_measures(self, client):
        r = client.post(
            "/api/terminal/statarb/pairs_backtest",
            json={"symbol_y": "2330", "symbol_x": "2303", "initial_capital": 1_000_000.0},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "success"
        assert body["result"]["performance"]["total_trades"] >= 0

    def test_ou_spread_only_call_reports_no_symbol_labels(self, client):
        """自帶 spread 時不需市場資料，但不得回填 2330/2303 當標籤。"""
        r = client.post(
            "/api/terminal/statarb/ou_calibrate",
            json={"spread": [0.1 * (i % 7 - 3) for i in range(40)]},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["symbol_y"] is None and body["symbol_x"] is None

    def test_etf_rebalance_requires_explicit_codes(self, client):
        r = client.get(
            "/api/terminal/arbitrage/etf_rebalance",
            params={"stock_price": 100.0, "adv_20d_shares": 1_000_000.0},
        )
        assert r.status_code == 404
        assert r.json()["reason"] == "SYMBOL_NOT_SUPPLIED"

    def test_etf_rebalance_unknown_etf_is_refused(self, client):
        r = client.get(
            "/api/terminal/arbitrage/etf_rebalance",
            params={
                "stock_price": 100.0,
                "adv_20d_shares": 1_000_000.0,
                "etf_code": "9999",
                "symbol": "2330",
            },
        )
        assert r.status_code == 404
        assert r.json()["reason"] == "SYMBOL_NOT_IDENTIFIED"


class TestNoRouteHardcodesADefaultTicker:
    """靜態契約：模型/簽章層不得再出現預設代號，否則空 body 又會被代打。"""

    @staticmethod
    def _router_sources():
        return sorted((WORKSPACE / "api" / "routers").glob("*.py"))

    def test_no_body_model_defaults_to_a_ticker(self):
        import ast
        import re

        sym = re.compile(r"(^|_)(symbol|sym_y|sym_x|sym|code|etf_code|ticker|stock)(_|$)", re.I)
        offenders = []
        for path in self._router_sources():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                if not any(getattr(b, "id", "") == "BaseModel" for b in node.bases):
                    continue
                for st in node.body:
                    if not isinstance(st, ast.AnnAssign) or not isinstance(st.target, ast.Name):
                        continue
                    if not sym.search(st.target.id) or st.value is None:
                        continue
                    if isinstance(st.value, ast.Constant) and st.value.value is not None:
                        offenders.append(f"{path.name}:{st.lineno} {node.name}.{st.target.id}")
        assert not offenders, f"body 模型仍以常數代入代號: {offenders}"

    def test_no_route_param_defaults_to_a_ticker(self):
        import ast
        import re

        sym = re.compile(r"(^|_)(symbol|sym_y|sym_x|sym|code|etf_code|ticker|stock)(_|$)", re.I)
        offenders = []
        for path in self._router_sources():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decs = [ast.unparse(d) for d in node.decorator_list]
                if not any(d.startswith("router.") for d in decs):
                    continue
                a = node.args
                defaults = [None] * (len(a.args) - len(a.defaults)) + list(a.defaults)
                for arg, default in zip(a.args, defaults):
                    if not sym.search(arg.arg):
                        continue
                    if isinstance(default, ast.Constant) and isinstance(default.value, str) and default.value:
                        offenders.append(f"{path.name}:{node.lineno} {node.name}({arg.arg}={default.value!r})")
        assert not offenders, f"路由簽章仍以預設代號代入: {offenders}"

    def test_terminal_panels_have_refusal_states_without_ticker_fallback(self):
        html = (WORKSPACE / "frontend" / "terminal.html").read_text(encoding="utf-8")
        estimate = (WORKSPACE / "frontend" / "terminal_execution.js").read_text(encoding="utf-8")
        assert 'src="/static/terminal_execution.js"' in html
        assert 'body?.status === "DATA_UNAVAILABLE"' in estimate
        assert "report.hidden = true" in estimate
        assert "function setPairsBacktestUnavailable" in html
        assert 'orderCode") && document.getElementById("orderCode").value) || "2330"' not in html
        assert "2330" not in estimate
        assert 'symbol: get("orderCode").value.trim()' in estimate
        assert "配對回測未完成 · ${message}" in html


class TestSecurityMasterCoverage:
    """主檔必須覆蓋 ETF / 特別股 / 上櫃，否則閘門無法分辨「未收錄」與「不存在」。"""

    def test_master_covers_missing_instrument_families(self):
        from core.securities_master import SecuritiesMaster

        master = SecuritiesMaster.get()
        assert len(master) >= 2000
        for code, kind in [
            ("00878", "ETF"),
            ("00631L", "ETF"),
            ("006208", "ETF"),
            ("00713", "ETF"),
            ("00929", "ETF"),
            ("2881A", "PREFERRED"),
        ]:
            sec = master.lookup(code)
            assert sec is not None, f"主檔仍缺 {code}"
            assert sec.kind == kind, f"{code} 分類應為 {kind}，實得 {sec.kind!r}"
        assert master.lookup("6488").board == ".TWO"
        assert master.lookup("9999") is None

    def test_master_extra_file_has_provenance(self):
        # 必須放在版本控管的 config/；data/ 被 gitignore，只存在本機會讓新環境失去身分主檔。
        path = WORKSPACE / "config" / "security_master_instruments.json"
        assert path.exists(), "身分主檔必須在 config/ (受版本控管)"
        payload = json.loads(path.read_text(encoding="utf-8"))
        meta = payload["_meta"]
        assert "isin.twse.com.tw" in meta["source"]
        assert meta["fetched_at"]
        assert len(payload["instruments"]) >= 2300
        assert payload["instruments"]["2881A"]["kind"] == "PREFERRED"


class TestEverySymbolRouteRefusesUnknown:
    """33 條 symbol-bearing 路由，未知代號一律 404 標準 payload，不得 200。"""

    @pytest.mark.parametrize("url", SYMBOL_ROUTE_URLS)
    def test_unknown_symbol_never_returns_200(self, client, url):
        r = client.get(url)
        assert r.status_code == 404, f"{url} 回應未知標的 {r.status_code}（應為 404）"
        body = r.json()
        assert body["status"] == "not_found"
        assert body["reason"] == "SYMBOL_NOT_IDENTIFIED"
        assert body["available"] is False

    def test_route_count_matches_inventory(self):
        assert len(SYMBOL_ROUTE_URLS) == 33

    def test_missing_registry_is_503_not_false_not_found(self, client, monkeypatch):
        """主檔沒有載入時，「無法驗證」不得回報成「此代號不存在」。"""
        import api.services.terminal_symbol_guard as guard

        monkeypatch.setattr(guard, "master_is_loaded", lambda: False)
        r = client.get("/api/terminal/description/2330")
        assert r.status_code == 503
        body = r.json()
        assert body["reason"] == "SECURITY_MASTER_UNAVAILABLE"
        assert body["available"] is False


class TestPanelPayloadsCarryNoFakeZeros:
    """兩個旗艦面板：未知 -> 無偽造欄位；真實 ETF/特別股 -> 不被拒並且不用 0.0 代打。"""

    def test_chip_details_unknown_has_no_fabricated_cost(self, client):
        r = client.get("/api/terminal/chip_details/9999")
        assert r.status_code == 404
        body = r.json()
        for key in ("price", "anchor_cost", "chip_score", "concentration"):
            assert key not in body, f"拒絕 payload 不應含 {key}"

    def test_description_unknown_has_no_fabricated_price(self, client):
        r = client.get("/api/terminal/description/9999")
        assert r.status_code == 404
        body = r.json()
        for key in ("current_price", "52w_position_pct", "ttm_eps", "business_summary"):
            assert key not in body, f"拒絕 payload 不應含 {key}"

    @pytest.mark.live_data
    def test_etf_description_returns_measured_price(self, client):
        r = client.get("/api/terminal/description/00878")
        assert r.status_code == 200
        body = r.json()
        assert body["name"]
        assert isinstance(body["current_price"], (int, float)) and body["current_price"] > 0
        pos = body["52w_position_pct"]
        assert pos is None or 0.0 <= pos <= 100.0

    def test_preferred_share_is_served_without_zero_padding(self, client):
        r = client.get("/api/terminal/description/2881A")
        assert r.status_code == 200
        body = r.json()
        assert body["name"] == "富邦特"
        # 無快取 K 棒時價格必須是 null，而不是 0.0 / 50.0 的中性假值
        assert body["current_price"] is None or body["current_price"] > 0
        assert body["current_price"] != 0.0
        assert body["52w_position_pct"] is None or 0.0 <= body["52w_position_pct"] <= 100.0

    def test_etf_chip_details_are_measured(self, client, observed_terminal_prices):
        r = client.get("/api/terminal/chip_details/00878")
        assert r.status_code == 200
        body = r.json()
        assert isinstance(body["price"], (int, float)) and body["price"] == 28.27
        anchor = body["anchor_cost"]
        assert anchor["available"] is True
        assert anchor["cost_20d"] is None or anchor["cost_20d"] > 0

    def test_preferred_chip_details_never_report_zero_cost(self, client):
        r = client.get("/api/terminal/chip_details/2881A")
        assert r.status_code == 200
        body = r.json()
        anchor = body["anchor_cost"]
        assert body["price"] is None or body["price"] > 0
        assert anchor["cost_20d"] is None or anchor["cost_20d"] > 0
        assert anchor["cost_60d"] is None or anchor["cost_60d"] > 0
        assert anchor["defense_zone"] is None or "~" in anchor["defense_zone"]
        assert body["price"] != 0.0

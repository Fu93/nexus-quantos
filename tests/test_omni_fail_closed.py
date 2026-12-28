# -*- coding: utf-8 -*-
"""
Fail-Closed 不變量負向測試 (金融不變量 #5: Bad Data >> No Data)

涵蓋:
  - EngineHealthTracker 完整度分數不得 > 1.0
  - OmniFeatureBus 無真實價格 → 資料不可用，嚴禁 100.0 假價格
  - OmniIntelligenceCIOBrain 引擎失敗維度不得被當 50 分中性值計入 PSS；可用維度不足 → DATA_UNAVAILABLE 否決
  - OmniMasterOrchestrator 空候選池 / 覆蓋率不足 → DATA_UNAVAILABLE 且不下單；
    持倉與資金取自真實帳戶，不得硬編碼 {} / 10M
全程離線 (不連網、不寫入正式 reports/ 與 data/)。
"""
import math

import pytest

from core.engine_health import EngineHealthTracker
from core.omni_feature_bus import OmniFeatureBus
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain
from core.omni_master_orchestrator import OmniMasterOrchestrator, STATUS_DATA_UNAVAILABLE
from core.oms.router import PaperBrokerClient


# ---------------------------------------------------------------- health
class TestEngineHealthBounds:
    def test_score_never_exceeds_one_when_recorded_gt_declared(self):
        h = EngineHealthTracker(total_engines=18)
        for i in range(22):
            h.record(f"engine_{i}", True)
        assert h.completeness_score() == pytest.approx(1.0)
        assert h.to_dict()["total_engines"] == 22

    def test_failures_lower_score_against_effective_total(self):
        h = EngineHealthTracker(total_engines=10)
        for i in range(5):
            h.record(f"ok_{i}", True)
        for i in range(5):
            h.record(f"bad_{i}", False, RuntimeError("x"))
        assert h.completeness_score() == pytest.approx(0.5)
        assert h.should_downgrade(0.7) is True

    def test_empty_tracker_is_zero_not_error(self):
        assert EngineHealthTracker(total_engines=0).completeness_score() == 0.0


# ------------------------------------------------------------ feature bus
class TestFeatureBusNoSyntheticPrice:
    def test_no_price_returns_unavailable_not_100(self, monkeypatch):
        import core.data_router as dr

        class _Boom:
            def get_ohlcv(self, *_a, **_k):
                raise RuntimeError("offline")

        monkeypatch.setattr(dr, "DataRouter", _Boom)
        bus = OmniFeatureBus()
        feats, px = bus.harvest_symbol_features("2330")
        assert px == 0.0
        assert px != 100.0
        assert feats["_data_unavailable"] is True
        assert "data_router_ohlcv" in feats["_failed_engines"]

    @pytest.mark.usefixtures("frozen_omni_market", "unavailable_realtime_feeds")
    def test_explicit_price_is_used_verbatim(self, monkeypatch):
        import core.data_router as dr

        class _Empty:
            def get_ohlcv(self, *_a, **_k):
                raise RuntimeError("offline")

        monkeypatch.setattr(dr, "DataRouter", _Empty)
        # 外部提供真實價格時不應被判為不可用 (引擎失敗另由 _failed_engines 反映)
        feats, px = OmniFeatureBus().harvest_symbol_features("2330", current_price=612.5)
        assert px == 612.5
        assert not feats.get("_data_unavailable")
        assert "data_router_ohlcv" in feats["_failed_engines"]


# ------------------------------------------------------------------ brain
ALL_DIMS = OmniIntelligenceCIOBrain.DIMENSION_KEYS


@pytest.mark.live_data
class TestBrainExcludesFailedDimensions:
    def test_failed_engine_dim_is_excluded_and_weights_renormalized(self):
        r = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0,
            {"_failed_engines": ["margin_chip_engine"], "ofi_normalized": .2, "vpin_toxicity": .15,
             "disposition_tier": 0, "mmr_status": "HEALTHY", "tdcc_whale_change_pct": .2,
             "foreign_tx_net_oi": -150, "macd_golden_cross": False},
            market_regime_override="RANGE_CHOP",
        )
        assert r.unavailable_dims == ["dim4_credit_margin_squeeze"]
        assert r.dynamic_weights["dim4_credit_margin_squeeze"] == 0.0
        assert math.isclose(sum(r.dynamic_weights.values()), 1.0, abs_tol=1e-9)
        assert r.orthogonal_alphas["dim4_credit_margin_squeeze"] == 0.0
        assert all(w >= 0.0 for w in r.dynamic_weights.values())

    def test_too_few_dims_available_vetoes_with_data_unavailable(self):
        failed = [
            "margin_chip_engine", "disposal_stock_engine",
            "cb_arbitrage_engine", "tw_etf_rebalance_engine", "taifex_macro_engine",
        ]
        r = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, {"_failed_engines": failed}
        )
        assert len(ALL_DIMS) - len(r.unavailable_dims) < OmniIntelligenceCIOBrain.MIN_AVAILABLE_DIMS
        assert r.is_hard_veto_triggered is True
        assert any("DATA_UNAVAILABLE" in v for v in r.veto_reasons)
        assert r.strategic_action == "AVOID_HOLD"
        assert r.target_position_pct == 0.0

    def test_data_unavailable_flag_marks_all_dims_and_zero_pss(self):
        r = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, {"_data_unavailable": True}
        )
        assert sorted(r.unavailable_dims) == sorted(ALL_DIMS)
        assert r.perfect_storm_score == 0.0
        assert r.is_hard_veto_triggered is True
        assert r.target_position_pct == 0.0

    def test_absent_dimensions_cannot_be_declared_healthy(self):
        r = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 600.0, {})
        assert set(r.unavailable_dims) == set(ALL_DIMS)
        assert all(w == 0.0 for w in r.dynamic_weights.values())
        assert r.target_position_pct == 0


# ----------------------------------------------------------- orchestrator
class _StubPlan:
    plan_id = "stub-plan"

    def __init__(self):
        self.target_shares = {}


def _make_orch(tmp_path, **kw):
    o = OmniMasterOrchestrator(simulation=True, **kw)
    o.reports_dir = str(tmp_path)
    o.pipeline.router = PaperBrokerClient(initial_cash=3_000_000.0)
    return o


class TestOrchestratorFailClosed:
    def test_empty_universe_is_data_unavailable_no_orders(self, tmp_path, monkeypatch):
        o = _make_orch(tmp_path)
        monkeypatch.setattr(o, "load_candidate_universe", lambda *a, **k: [])
        called = {"plan": 0}
        monkeypatch.setattr(
            o.pipeline, "generate_plan_from_omni_reports",
            lambda **k: called.__setitem__("plan", called["plan"] + 1),
        )
        res = o.run_cycle()
        assert res["execution_status"] == STATUS_DATA_UNAVAILABLE
        assert res["decision_cards"] == []
        assert called["plan"] == 0

    def test_all_prices_missing_is_data_unavailable(self, tmp_path, monkeypatch):
        o = _make_orch(tmp_path)
        monkeypatch.setattr(
            o.feature_bus, "harvest_batch",
            lambda syms, as_of_date=None: {
                s: ({"_data_unavailable": True, "_data_unavailable_reason": "NO_VALID_PRICE"}, 0.0)
                for s in syms
            },
        )
        res = o.run_cycle(symbols=["2330", "2317", "2454"], dry_run=True)
        assert res["execution_status"] == STATUS_DATA_UNAVAILABLE
        assert res["decision_cards"] == []
        assert set(res["skipped_symbols"]) == {"2330", "2317", "2454"}

    def test_low_coverage_blocks_even_with_some_prices(self, tmp_path, monkeypatch):
        o = _make_orch(tmp_path)  # 1/3 有價 = 33% < 70%

        def _harvest(syms, as_of_date=None):
            return {
                s: (({}, 600.0) if s == "2330" else ({"_data_unavailable": True}, 0.0))
                for s in syms
            }

        monkeypatch.setattr(o.feature_bus, "harvest_batch", _harvest)
        res = o.run_cycle(symbols=["2330", "2317", "2454"], dry_run=True)
        assert res["execution_status"] == STATUS_DATA_UNAVAILABLE
        assert res["decision_cards"] == []
        assert "2317" in res["skipped_symbols"]

    def test_missing_symbol_never_priced_at_100(self, tmp_path, monkeypatch):
        o = _make_orch(tmp_path, min_data_coverage=0.5)

        def _harvest(syms, as_of_date=None):
            return {
                s: (({}, 612.0) if s != "2454" else ({"_data_unavailable": True}, 0.0))
                for s in syms
            }

        seen = {}

        def _plan(**k):
            seen.update(k)
            return _StubPlan()

        monkeypatch.setattr(o.feature_bus, "harvest_batch", _harvest)
        monkeypatch.setattr(o.pipeline, "generate_plan_from_omni_reports", _plan)
        monkeypatch.setattr(o.pipeline, "execute_rebalance_plan", lambda **k: {"status": "DRY_RUN"})
        res = o.run_cycle(symbols=["2330", "2317", "2454"], dry_run=True)
        assert "2454" not in seen["current_prices"]
        assert 100.0 not in seen["current_prices"].values()
        assert all(c["symbol"] != "2454" for c in res["decision_cards"])
        assert res["skipped_symbols"] == {"2454": "NO_VALID_PRICE"}

    def test_positions_and_capital_come_from_account_not_hardcoded(self, tmp_path, monkeypatch):
        o = _make_orch(tmp_path)
        o.pipeline.router.positions["2330"] = {"shares": 2000, "avg_cost": 500.0}
        o.pipeline.router.cash = 3_000_000.0

        monkeypatch.setattr(
            o.feature_bus, "harvest_batch",
            lambda syms, as_of_date=None: {s: ({}, 600.0) for s in syms},
        )
        seen = {}

        def _plan(**k):
            seen.update(k)
            return _StubPlan()

        monkeypatch.setattr(o.pipeline, "generate_plan_from_omni_reports", _plan)
        monkeypatch.setattr(o.pipeline, "execute_rebalance_plan", lambda **k: {"status": "DRY_RUN"})
        o.run_cycle(symbols=["2330", "2317", "2454"], dry_run=True)

        assert seen["current_positions"] == {"2330": 2000}
        assert seen["current_cash"] == pytest.approx(3_000_000.0)
        # 淨值 = 現金 + 持倉盯市(2000 * 600) ，絕非固定 10M
        assert seen["total_portfolio_capital"] == pytest.approx(3_000_000.0 + 2000 * 600.0)
        assert seen["total_portfolio_capital"] != 10_000_000.0

    def test_explicit_capital_is_respected(self, tmp_path, monkeypatch):
        o = _make_orch(tmp_path, target_capital=5_000_000.0, current_cash=4_000_000.0)
        monkeypatch.setattr(
            o.feature_bus, "harvest_batch",
            lambda syms, as_of_date=None: {s: ({}, 600.0) for s in syms},
        )
        seen = {}
        monkeypatch.setattr(
            o.pipeline, "generate_plan_from_omni_reports",
            lambda **k: (seen.update(k), _StubPlan())[1],
        )
        monkeypatch.setattr(o.pipeline, "execute_rebalance_plan", lambda **k: {"status": "DRY_RUN"})
        o.run_cycle(symbols=["2330", "2317", "2454"], dry_run=True)
        assert seen["total_portfolio_capital"] == 5_000_000.0
        assert seen["current_cash"] == 4_000_000.0


# ------------------------------------------------------- universe loader
def _make_quotes_db(tmp_path, rows):
    """以與 data/institutional.db 相同的真實 schema (code,date,open,high,low,close,volume) 建立暫存庫。"""
    import sqlite3
    db = tmp_path / "institutional.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE daily_quotes (code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)"
    )
    conn.executemany(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?)",
        [(c, d, px, px, px, px, v) for (c, d, px, v) in rows],
    )
    conn.commit()
    conn.close()
    return db


class TestUniverseLoader:
    def test_fresh_data_ranks_by_turnover_and_filters_non_common(self, tmp_path, monkeypatch):
        from datetime import date
        import core.omni_master_orchestrator as om

        today = date.today().isoformat()
        _make_quotes_db(tmp_path, [
            ("2330", today, 600.0, 30_000_000),   # 成交值最大
            ("2317", today, 100.0, 20_000_000),
            ("2454", today, 900.0, 1_000_000),
            ("0050", today, 150.0, 90_000_000),   # ETF (0 開頭) 排除
            ("030001", today, 5.0, 99_000_000),   # 權證 (6 位數) 排除
            ("1101", today, 9.0, 99_000_000),     # 價格 <= 10 排除
        ])
        monkeypatch.setattr(om, "DATA_DIR", str(tmp_path))
        o = _make_orch(tmp_path)
        assert o.load_candidate_universe(max_candidates=10) == ["2330", "2317", "2454"]

    def test_stale_quotes_fail_closed_returns_empty(self, tmp_path, monkeypatch):
        import core.omni_master_orchestrator as om

        _make_quotes_db(tmp_path, [("2330", "2020-01-02", 600.0, 30_000_000)] * 1)
        monkeypatch.setattr(om, "DATA_DIR", str(tmp_path))
        o = _make_orch(tmp_path)
        assert o.load_candidate_universe() == []

    def test_missing_db_returns_empty_not_bluechip_fallback(self, tmp_path, monkeypatch):
        import core.omni_master_orchestrator as om

        monkeypatch.setattr(om, "DATA_DIR", str(tmp_path))  # 目錄內無 institutional.db
        o = _make_orch(tmp_path)
        assert o.load_candidate_universe() == []

    def test_wrong_schema_returns_empty_not_bluechip_fallback(self, tmp_path, monkeypatch):
        import sqlite3
        import core.omni_master_orchestrator as om

        conn = sqlite3.connect(tmp_path / "institutional.db")
        conn.execute("CREATE TABLE daily_quotes (x TEXT)")
        conn.commit()
        conn.close()
        monkeypatch.setattr(om, "DATA_DIR", str(tmp_path))
        o = _make_orch(tmp_path)
        assert o.load_candidate_universe() == []


# ------------------------------------------------------- paper ledger
class TestPaperLedgerPersistence:
    def test_roundtrip_preserves_cash_positions_hwm(self, tmp_path):
        a = PaperBrokerClient(initial_cash=2_000_000.0)
        a.cash = 1_250_000.5
        a.high_water_mark = 2_100_000.0
        a.realized_pnl_twd = 3_210.0
        a.positions["2330"] = {"shares": 1000, "avg_cost": 600.0, "last_price": 610.0}
        path = str(tmp_path / "ledger.json")
        a.save_state(path)

        b = PaperBrokerClient(initial_cash=10_000_000.0)
        assert b.load_state(path) is True
        assert b.cash == pytest.approx(1_250_000.5)
        assert b.high_water_mark == pytest.approx(2_100_000.0)
        assert b.initial_equity == pytest.approx(2_000_000.0)
        assert b.realized_pnl_twd == pytest.approx(3_210.0)
        assert b.positions["2330"]["shares"] == 1000

    def test_missing_file_means_new_account_not_error(self, tmp_path):
        b = PaperBrokerClient(initial_cash=1_000_000.0)
        assert b.load_state(str(tmp_path / "nope.json")) is False
        assert b.cash == 1_000_000.0

    @pytest.mark.parametrize("payload", [
        "{not json",
        "{}",
        '{"version": 99, "cash": 1, "initial_equity": 1, "high_water_mark": 1, "realized_pnl_twd": 0, "positions": {}}',
        '{"version": 1, "cash": -5, "initial_equity": 1, "high_water_mark": 1, "realized_pnl_twd": 0, "positions": {}}',
        '{"version": 1, "cash": 1, "initial_equity": 1, "high_water_mark": 1, "realized_pnl_twd": 0, "positions": {"2330": {"shares": -1, "avg_cost": 1}}}',
    ])
    def test_corrupt_ledger_raises_and_never_resets_account(self, tmp_path, payload):
        path = tmp_path / "ledger.json"
        path.write_text(payload, encoding="utf-8")
        b = PaperBrokerClient(initial_cash=1_000_000.0)
        b.cash = 777.0
        with pytest.raises(ValueError):
            b.load_state(str(path))
        assert b.cash == 777.0  # 失敗時不得動到既有狀態

    def test_orchestrator_blocks_when_ledger_corrupt(self, tmp_path, monkeypatch):
        bad = tmp_path / "ledger.json"
        bad.write_text("{broken", encoding="utf-8")
        o = _make_orch(tmp_path, ledger_path=str(bad))
        monkeypatch.setattr(
            o.feature_bus, "harvest_batch",
            lambda syms, as_of_date=None: {s: ({}, 600.0) for s in syms},
        )
        res = o.run_cycle(symbols=["2330", "2317", "2454"], dry_run=False)
        assert res["execution_status"] == STATUS_DATA_UNAVAILABLE
        assert any("LEDGER_CORRUPT" in n for n in res["account_notes"])
        assert res["executed_fills"] == 0


# ------------------------------------------- pipeline fail-closed inputs
class _R:
    """最小 OmniReport 替身 (只含 pipeline 讀取的欄位)。"""

    def __init__(self, symbol):
        self.symbol = symbol
        self.is_hard_veto_triggered = False
        self.strategic_action = "TACTICAL_BUY"
        self.perfect_storm_score = 78.0
        self.orthogonal_alphas = {}


def _varied_returns(k):
    return [0.001 * (((i * (k + 3)) % 11) - 5) for i in range(30)]


@pytest.mark.usefixtures("frozen_omni_market")
class TestPipelineFailClosedInputs:
    def _pipe(self):
        from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline
        p = AlphaToExecutionPipeline()
        p.router = PaperBrokerClient(initial_cash=5_000_000.0)
        return p

    def test_symbol_without_real_returns_is_dropped_not_fabricated(self):
        p = self._pipe()
        plan = p.generate_plan_from_omni_reports(
            reports=[_R("2330"), _R("2317"), _R("2454")],
            total_portfolio_capital=5_000_000.0, current_cash=5_000_000.0,
            current_positions={},
            current_prices={"2330": 600.0, "2317": 105.0, "2454": 1200.0},
            returns_by_symbol={"2330": _varied_returns(0), "2317": _varied_returns(1), "2454": [0.01] * 3},
        )
        assert "2454" not in plan.target_weights
        assert any("2454" in d and "DATA_UNAVAILABLE" in d for d in plan.diagnostics)

    def test_symbol_without_price_is_dropped_never_priced_at_100(self):
        p = self._pipe()
        plan = p.generate_plan_from_omni_reports(
            reports=[_R("2330"), _R("2317"), _R("2454")],
            total_portfolio_capital=5_000_000.0, current_cash=5_000_000.0,
            current_positions={},
            current_prices={"2330": 600.0, "2317": 105.0},
            returns_by_symbol={"2330": _varied_returns(0), "2317": _varied_returns(1), "2454": _varied_returns(2)},
        )
        assert "2454" not in plan.target_weights
        assert 100.0 not in plan.prices.values()
        assert any("2454" in d and "DATA_UNAVAILABLE" in d for d in plan.diagnostics)

    def test_generate_rebalance_plan_raises_on_missing_price(self):
        p = self._pipe()
        with pytest.raises(ValueError, match="DATA_UNAVAILABLE"):
            p.generate_rebalance_plan(
                symbols=["2330", "2317"],
                historical_returns=[_varied_returns(0), _varied_returns(1)],
                current_positions={}, current_prices={"2330": 600.0},
                total_portfolio_capital=1_000_000.0, current_cash=1_000_000.0,
            )

    def test_all_dropped_gives_empty_plan_no_orders(self, monkeypatch):
        import core.data_loader as dl
        monkeypatch.setattr(dl, "get_price_cached", lambda *a, **k: None)  # 隔離離線快取，確認「無真實報酬」情境
        p = self._pipe()
        plan = p.generate_plan_from_omni_reports(
            reports=[_R("2330")],
            total_portfolio_capital=1_000_000.0, current_cash=1_000_000.0,
            current_positions={}, current_prices={"2330": 600.0},
            returns_by_symbol={"2330": []},
        )
        assert plan.child_orders == [] and plan.parent_orders == []


# ------------------------------------------------ paper end-to-end loop
@pytest.mark.usefixtures("frozen_omni_market")
class TestPaperEndToEnd:
    """非 dry-run: risk_gate -> router(Paper) -> fills -> TCA -> 帳本持久化 -> 下一輪讀回。"""

    def _force_buy(self, monkeypatch):
        from core.omni_intelligence_brain import OmniIntelligenceCIOBrain as B
        orig = B.evaluate_omni_intelligence

        def fake(symbol, current_price, raw_dim_data=None, market_regime_override=None):
            r = orig(symbol, current_price, raw_dim_data, market_regime_override)
            r.strategic_action = "TACTICAL_BUY"
            r.perfect_storm_score = 78.0
            r.target_position_pct = 0.10
            r.risk_multiplier = 1.0
            r.regime_name = "RANGE_CHOP"
            r.is_hard_veto_triggered = False
            r.veto_reasons = []
            return r

        monkeypatch.setattr(B, "evaluate_omni_intelligence", staticmethod(fake))

    def _harvest(self):
        from core.data_router import DataRouter

        def _h(syms, as_of_date=None):
            out = {}
            for s in syms:
                days, *_, closes, volumes = DataRouter().get_ohlcv(s)
                end = days.index(as_of_date) + 1
                window = slice(end - 31, end)
                out[s] = ({"_closes": closes[window], "_close_dates": days[window],
                           "_volumes": volumes[window], "_failed_engines": [],
                           "_pit": {"applied": True, "requested_as_of": as_of_date,
                                    "latest_bar": as_of_date}}, closes[end - 1])
            return out

        return _h

    def test_fills_tca_and_ledger_roundtrip(self, tmp_path, monkeypatch):
        self._force_buy(monkeypatch)
        ledger = str(tmp_path / "paper_omni_ledger.json")
        o = _make_orch(tmp_path, ledger_path=ledger)
        monkeypatch.setattr(o.feature_bus, "harvest_batch", self._harvest())
        init_cash = o.pipeline.router.cash

        res = o.run_cycle(symbols=["2330", "2317", "2454"], as_of_date="2026-09-30", dry_run=False)

        assert res["execution_status"] in ("COMPLETED", "PARTIAL"), res["execution_details"].get("risk_rejections")
        assert res["executed_fills"] > 0
        assert res["has_tca_report"] is True
        assert res["ledger_saved"] is True

        # 資產守恆: 現金 + 持倉盯市 + 摩擦 = 初始 (這裡 cash+mkt 只能 <= 初始，且差額 = 摩擦 > 0 且很小)
        acct = o.pipeline.router.get_account_summary()
        equity = acct["total_equity_twd"]
        assert equity <= init_cash + 1e-6
        assert equity >= init_cash * 0.99
        assert acct["cash_balance_twd"] < init_cash
        assert acct["positions_count"] >= 1

        # 下一輪 (新行程語意): 全新 router + 新 orchestrator 讀回同一本帳
        fresh = PaperBrokerClient(initial_cash=10_000_000.0)
        assert fresh.load_state(ledger) is True
        assert fresh.cash == pytest.approx(o.pipeline.router.cash)
        assert {k: v["shares"] for k, v in fresh.positions.items()} == \
               {k: v["shares"] for k, v in o.pipeline.router.positions.items()}

        o2 = _make_orch(tmp_path, ledger_path=ledger)
        o2.pipeline.router = PaperBrokerClient(initial_cash=10_000_000.0)  # 模擬新行程的空白記憶體
        monkeypatch.setattr(o2.feature_bus, "harvest_batch", self._harvest())
        seen = {}
        real_plan = o2.pipeline.generate_plan_from_omni_reports

        def _spy(**k):
            seen.update(k)
            return real_plan(**k)

        monkeypatch.setattr(o2.pipeline, "generate_plan_from_omni_reports", _spy)
        res2 = o2.run_cycle(symbols=["2330", "2317", "2454"], as_of_date="2026-09-30", dry_run=True)
        assert "LEDGER_LOADED" in res2["account_notes"]
        assert seen["current_positions"] == {k: v["shares"] for k, v in fresh.positions.items()}
        assert seen["current_cash"] == pytest.approx(fresh.cash)

    def test_dry_run_never_writes_ledger(self, tmp_path, monkeypatch):
        self._force_buy(monkeypatch)
        import os
        ledger = str(tmp_path / "paper_omni_ledger.json")
        o = _make_orch(tmp_path, ledger_path=ledger)
        monkeypatch.setattr(o.feature_bus, "harvest_batch", self._harvest())
        res = o.run_cycle(symbols=["2330", "2317", "2454"], as_of_date="2026-09-30", dry_run=True)
        assert res["ledger_saved"] is False
        assert not os.path.exists(ledger)


# -------------------------------------------------------- slice 1 invariants
class TestDisposalStockInvariants:
    """法規邊界不變量: 嚴禁常態無處置標的被誤判為出關真突破 (85分)"""

    def test_normal_undisposed_stock_is_neutral_50(self):
        # 模擬正常股票 (如台積電 2330、鴻海 2317): 無處置，days_remaining 為 0
        raw = {
            "disposition_tier": 0,
            "is_disposed": False,
            "disposal_days_remaining": 0,
            "unfreeze_dump_index": 0.0,
        }
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data=raw)
        dim2 = rep.dimension_scores["dim2_regulatory_boundary"]
        assert dim2 == 50.0
        assert not any("出關" in v or "處置" in v for v in rep.key_verdicts)

    def test_tier_2_disposition_is_hard_vetoed(self):
        raw = {
            "disposition_tier": 2,
            "is_disposed": True,
            "disposal_days_remaining": 8,
            "unfreeze_dump_index": 0.0,
        }
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("3035", 100.0, raw_dim_data=raw)
        assert rep.dimension_scores["dim2_regulatory_boundary"] <= 15.0
        assert rep.is_hard_veto_triggered is True
        assert any("二次處置" in v for v in rep.veto_reasons)

    def test_unfreezing_low_pressure_is_descriptive_only(self):
        raw = {
            "disposition_tier": 1,
            "is_disposed": True,
            "disposal_days_remaining": 1,
            "unfreeze_dump_index": 0.12,
        }
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("1234", 100.0, raw_dim_data=raw)
        assert rep.dimension_scores["dim2_regulatory_boundary"] == 85.0
        assert any("處置即將結束" in v and "0.12" in v for v in rep.key_verdicts)
        assert rep.target_position_pct == 0 and rep.is_hard_veto_triggered

    def test_unfreezing_dump_index_triggers_veto(self):
        raw = {
            "disposition_tier": 1,
            "is_disposed": True,
            "disposal_days_remaining": 1,
            "unfreeze_dump_index": 0.78,
        }
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("1234", 100.0, raw_dim_data=raw)
        assert rep.dimension_scores["dim2_regulatory_boundary"] == 25.0
        assert rep.is_hard_veto_triggered is True
        assert any("賣壓指標 0.78" in v for v in rep.veto_reasons)


class TestSmartMoneyDim3Invariants:
    """主力與分點穿透不變量: 常勝分點與合謀網絡實質影響評分"""

    def test_winner_broker_boosts_dim3(self):
        raw = {
            "top_broker_win_rate": 78.5,
            "has_winner_broker": True,
            "is_syndicate_pumping": False,
        }
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data=raw)
        dim3 = rep.dimension_scores["dim3_whale_forensics"]
        assert dim3 >= 65.0
        assert any("歷史正報酬比率為 78.5%" in v for v in rep.key_verdicts)

    def test_contrarian_trap_broker_penalizes_dim3(self):
        raw = {
            "top_broker_win_rate": 28.0,
            "has_contrarian_trap": True,
        }
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data=raw)
        dim3 = rep.dimension_scores["dim3_whale_forensics"]
        assert dim3 == 40.0
        assert any("歷史正報酬比率 28.0%" in v for v in rep.key_verdicts)

    def test_syndicate_pumping_by_score_or_flag(self):
        raw1 = {"is_syndicate_pumping": True}
        raw2 = {"syndicate_score": 75.0}
        rep1 = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data=raw1)
        rep2 = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data=raw2)
        assert rep1.dimension_scores["dim3_whale_forensics"] >= 65.0
        assert rep2.dimension_scores["dim3_whale_forensics"] >= 65.0
        assert any("多分點的買入條件" in v and "合謀" not in v for v in rep1.key_verdicts)
        assert any("多分點的買入條件" in v and "合謀" not in v for v in rep2.key_verdicts)


class TestDerivativesAndRecallInvariants:
    """衍生品與強制回補日曆不變量"""

    def test_cb_near_130_fallback_keys_both_work(self):
        rep1 = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data={"cb_near_130_target": True})
        rep2 = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data={"cb_near_130": True})
        assert rep1.dimension_scores["dim5_derivatives_etf_flow"] == 65.0
        assert rep2.dimension_scores["dim5_derivatives_etf_flow"] == 65.0
        assert any("可轉債接近設定的 130%" in v for v in rep1.key_verdicts)

    def test_imminent_recall_and_financing_alone_cannot_establish_short_demand(self):
        raw = {
            "mandatory_recall_days": 5,
            "margin_utilization_pct": 35.0,
            "true_squeeze_index": 60.0,
        }
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", 100.0, raw_dim_data=raw)
        assert rep.dimension_scores["dim4_credit_margin_squeeze"] is None
        assert rep.dynamic_weights["dim4_credit_margin_squeeze"] == 0
        assert any("無法由時程推論" in v for v in rep.key_verdicts)
        assert rep.target_position_pct == 0
        assert "GEO_SQUEEZE_RESONANCE_BOOST" not in rep.resonance_boosters


class TestPreTradeRiskGateToxicityInvariants:
    """微觀訂單流與知情毒性前置風控不變量 (Slice 2)"""

    def test_toxic_buy_order_is_strictly_rejected(self):
        from core.oms.risk_gate import PreTradeRiskGate
        from core.oms.order import OrderAction
        gate = PreTradeRiskGate()
        res = gate.evaluate_order(
            symbol="2330",
            action=OrderAction.BUY,
            price=100.0,
            quantity=1000,
            cash_balance=1_000_000.0,
            is_flow_veto_triggered=True,
            veto_reason="知情大單雪崩下殺熔斷"
        )
        assert res.passed is False
        assert res.gate_code == "REJECT_TOXIC_FLOW"
        assert "知情大單雪崩下殺熔斷" in res.reason

    def test_high_vpin_rejection(self):
        from core.oms.risk_gate import PreTradeRiskGate
        from core.oms.order import OrderAction
        gate = PreTradeRiskGate()
        res = gate.evaluate_order(
            symbol="2330",
            action=OrderAction.BUY,
            price=100.0,
            quantity=1000,
            cash_balance=1_000_000.0,
            vpin_toxicity=0.52
        )
        assert res.passed is False
        assert res.gate_code == "REJECT_TOXIC_FLOW"

    def test_healthy_flow_buy_order_passes(self):
        from core.oms.risk_gate import PreTradeRiskGate
        from core.oms.order import OrderAction
        gate = PreTradeRiskGate()
        res = gate.evaluate_order(
            symbol="2330",
            action=OrderAction.BUY,
            price=100.0,
            quantity=1000,
            cash_balance=1_000_000.0,
            vpin_toxicity=0.18
        )
        assert res.passed is True
        assert res.gate_code == "PASS"

    def test_toxic_flow_does_not_block_risk_reducing_sell(self):
        from core.oms.risk_gate import PreTradeRiskGate
        from core.oms.order import OrderAction
        gate = PreTradeRiskGate()
        # 當面臨知情毒性下殺時，平倉/減碼賣單必須放行 (不得被逆向選擇攔截阻礙停損)
        res = gate.evaluate_order(
            symbol="2330",
            action=OrderAction.SELL,
            price=100.0,
            quantity=1000,
            held_shares=1000,
            cash_balance=1_000_000.0,
            is_flow_veto_triggered=True,
            vpin_toxicity=0.55
        )
        assert res.passed is True
        assert res.gate_code == "PASS"

    def test_buy_momentum_vpin_does_not_block_buy_order(self):
        from core.oms.risk_gate import PreTradeRiskGate
        from core.oms.order import OrderAction
        gate = PreTradeRiskGate()
        # 當知情高毒性 (vpin >= 0.45) 但為買盤主導知情掃貨時，買單必須放行 (不得誤殺機構推進動能)
        res = gate.evaluate_order(
            symbol="2330",
            action=OrderAction.BUY,
            price=100.0,
            quantity=1000,
            cash_balance=1_000_000.0,
            vpin_toxicity=0.55,
            vpin_flow_direction="BUY_DOMINANT",
            details={"is_toxic_sell_hazard": False, "vpin_flow_direction": "BUY_DOMINANT"}
        )
        assert res.passed is True
        assert res.gate_code == "PASS"

    def test_vpin_daily_scale_bucket_auto_calibration(self):
        from core.order_flow_toxicity_engine import OrderFlowToxicityEngine
        # 20 根日K線，均量 100,000 股
        closes = [100.0 + (i * 0.5 if i % 2 == 0 else -i * 0.4) for i in range(30)]
        volumes = [100_000.0] * 30
        adv_vol = 100_000.0
        res = OrderFlowToxicityEngine.compute_vpin_from_bars(closes, volumes, adv_20_volume=adv_vol, num_buckets=20)
        # 驗證日K時態自動定桶為 1.0 * ADV，桶容量為 100,000 股而非 5,000 股
        assert res.bucket_volume == 100_000.0
        assert res.flow_direction == "BALANCED"
        assert not res.is_toxic_sell_hazard



@pytest.mark.usefixtures("frozen_omni_market")
class TestMacroHedgingPipelineInvariants:
    """宏觀避險期貨委託生成與路由撮合閉環不變量 (Slice 3)"""

    def test_active_hedging_overlay_generates_futures_orders_and_fills(self, monkeypatch):
        from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline
        from core.portfolio_optimizer import InstitutionalPortfolioOptimizer, PortfolioOptimizationResult
        from core.oms.router import PaperBrokerClient
        from core.oms.order import OrderAction

        pipeline = AlphaToExecutionPipeline(router=PaperBrokerClient(initial_cash=10_000_000.0))

        # 模擬優化器回傳需要對沖台指期 (TXF: 1 口, MTX: 2 口)
        fake_opt = PortfolioOptimizationResult(
            objective="MAX_SHARPE",
            symbols=["2330"],
            weights=[1.0],
            bl_expected_returns=[0.15],
            expected_portfolio_return=15.0,
            expected_portfolio_volatility=18.0,
            expected_sharpe_ratio=0.83,
            diversification_ratio=1.0,
            max_weight=1.0,
            min_weight=1.0,
            herfindahl_index=1.0,
            summary="Test",
            hedging_overlay={
                "is_hedging_active": True,
                "taifex_overlay": {
                    "txf_contracts": 1,
                    "mtx_contracts": 2,
                    "txf_price": 22500.0
                }
            }
        )
        monkeypatch.setattr(InstitutionalPortfolioOptimizer, "optimize", lambda *a, **k: fake_opt)

        plan = pipeline.generate_rebalance_plan(
            symbols=["2330"],
            historical_returns=[[0.01 * (i % 3 - 1) for i in range(20)]],
            current_positions={},
            current_prices={"2330": 600.0},
            total_portfolio_capital=5_000_000.0,
            current_cash=5_000_000.0
        )

        hedge_orders = [o for o in plan.child_orders if o.details.get("asset_class") == "TAIFEX_FUTURE"]
        assert len(hedge_orders) == 2
        symbols = [o.stock_id for o in hedge_orders]
        assert "TXF" in symbols
        assert "MTX" in symbols
        assert all(o.action == OrderAction.SHORT_SELL for o in hedge_orders)

        # 執行再平衡計畫並檢驗撮合
        exec_res = pipeline.execute_rebalance_plan(plan, dry_run=False)
        assert exec_res["rejected_children"] == 0
        positions = pipeline.router.positions
        assert "TXF" in positions
        assert positions["TXF"]["side"] == "SHORT"
        assert positions["TXF"]["shares"] == 1000
        assert "MTX" in positions
        assert positions["MTX"]["side"] == "SHORT"
        assert positions["MTX"]["shares"] == 2000


class TestP0DetoxAndMathematicalIntegrity:
    """P0 假數據與致命數學錯誤排毒驗證"""

    def test_portfolio_attribution_chronological_max_drawdown(self, tmp_path, monkeypatch):
        from core.portfolio_attribution import PortfolioAttributionEngine
        import json
        ledger_file = tmp_path / "prediction_ledger.json"
        # 構造平倉順序：+10%, -5%, +10%, -5%
        # 真實最大回撤應為 5% (110 -> 104.5 或 114.95 -> 109.2)
        # 若被錯誤 sort 成 -5%, -5%, +10%, +10%，回撤會被放大成 9.75%
        recs = [
            {"settled": True, "t5_return_pct": 10.0},
            {"settled": True, "t5_return_pct": -5.0},
            {"settled": True, "t5_return_pct": 10.0},
            {"settled": True, "t5_return_pct": -5.0},
        ]
        ledger_file.write_text(json.dumps(recs), encoding="utf-8")
        monkeypatch.setattr("core.portfolio_attribution.LEDGER_FILE", str(ledger_file))
        # The fixture contains returns with no dates to match to a benchmark.
        monkeypatch.setattr(PortfolioAttributionEngine, "_get_benchmark_date_map", lambda self: {})
        res = PortfolioAttributionEngine().calculate_risk_metrics()
        assert res["status"] == "success"
        # 驗證回撤必須接近 5.0%，絕不能是排序後的 9.75%
        assert abs(res["max_drawdown_pct"] - 5.0) < 0.2

    def test_funnel_screener_fails_closed_without_fake_100_prices(self, monkeypatch):
        from core.funnel_screener import InstitutionalFunnelScreener
        engine = InstitutionalFunnelScreener()
        # 模擬官方接口完全斷線且本地資料庫無資料
        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(Exception("Network Down")))
        monkeypatch.setattr("os.path.exists", lambda path: False if "institutional.db" in str(path) else True)
        stocks = engine.tier1_full_market_universe()
        # 驗證不得捏造任何 100.0 元與 1 億元假數據
        for cand in stocks.values():
            assert cand.tier_tag != "T1_FALLBACK"
            assert cand.trade_value != 100_000_000.0

    def test_terminal_portfolio_service_excludes_empty_symbols_fail_closed(self):
        from api.services.terminal_portfolio_service import TerminalPortfolioService
        # 傳入完全不存在歷史行情的幽靈標的
        res = TerminalPortfolioService.generate_rebalance_plan(
            symbols=["9999", "8888"],
            total_capital=1000000.0,
            current_cash=1000000.0
        )
        # 必須 Fail-Closed 告知 DATA_UNAVAILABLE，不得以 100 元與 [0.001]*30 假回報欺瞞
        assert res["status"] == "DATA_UNAVAILABLE"
        assert res["plan"] is None

    def test_market_overview_unknown_regime_on_failure(self, monkeypatch):
        import api.routers.market as market_router
        def _raise_error(*args, **kwargs):
            raise RuntimeError("Engine Crash")
        # 模擬戰情室 facade 崩潰
        monkeypatch.setattr("taiwan_strategy.facade.get_market_regime_info", _raise_error)
        monkeypatch.setattr(market_router, "get_live_taiex", lambda: {})
        res = market_router._compute_overview()
        # 驗證不得虛假宣告為多頭
        regime_val = res["data"]["regime"]["regime"]
        assert "Bull" not in regime_val
        assert regime_val == "未知 (UNKNOWN)"

    def test_disposal_stock_engine_fails_closed_without_kline(self, monkeypatch):
        from core.disposal_stock_engine import DisposalStockEngine
        engine = DisposalStockEngine()
        # 模擬完全查無 K 線的幽靈股票
        monkeypatch.setattr("core.data_provider.DataProvider.get_kline", lambda *a, **k: None)
        res = engine.calculate_amii_and_slippage("9999", order_size_lots=5.0)
        assert res["status"] == "DATA_UNAVAILABLE"
        assert "No valid price history" in res["error"]

    def test_friction_ssot_etf_vs_stock_and_min_fee(self):
        from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost
        from core.trading_constants import sell_tax_rate, BROKER_MIN_COMMISSION_TWD
        
        # 1. 驗證 ETF 賣出稅率 0.1% vs 個股 0.3%
        assert sell_tax_rate(code="0050") == 0.0010
        assert sell_tax_rate(code="2330") == 0.0030
        
        # 2. 驗證小額零股交易 (1股 @ 25元) 之低消守衛 (手續費必須為 20 元，非 0.03 元)
        cost_stock_buy = _calculate_trade_cost("2330", price=25.0, qty=1, is_sell=False)
        assert cost_stock_buy >= BROKER_MIN_COMMISSION_TWD
        
        # 3. 驗證 1000 股 0050 @ 100 元賣出成本：
        #    notional = 100,000, 稅 = 100 (0.1%), 手續費 = max(20, 100000 * 0.001425 * 0.6) = 85.5
        #    總成本 = 185.5，若為股票則稅為 300，總成本 385.5
        cost_etf_sell = _calculate_trade_cost("0050", price=100.0, qty=1000, is_sell=True)
        cost_stock_sell = _calculate_trade_cost("2330", price=100.0, qty=1000, is_sell=True)
        assert cost_etf_sell < cost_stock_sell
        assert abs(cost_etf_sell - (85.5 + 100.0)) < 0.1

    def test_broker_shioaji_wires_stop_loss_and_day_trade(self):
        from core.broker_shioaji import ShioajiBrokerClient
        client = ShioajiBrokerClient(simulation=True)
        # 買入 1 張 2330，帶有停損停利與當沖旗標
        res = client.submit_order(
            symbol="2330",
            action="BUY",
            price=1000.0,
            lots=1,
            stop_loss=950.0,
            take_profit=1100.0,
            is_day_trade=True
        )
        assert res["status"] == "FILLED"
        assert res["stop_loss"] == 950.0
        assert res["take_profit"] == 1100.0
        assert res["is_day_trade"] is True

        # 當沖賣出平倉：驗證證券交易稅為減半稅率 0.15% (1,000,000 * 0.0015 = 1,500)
        # 若為波段賣出則為 0.3% (3,000)
        res_sell = client.submit_order(
            symbol="2330",
            action="SELL",
            price=1000.0,
            lots=1,
            is_day_trade=True
        )
        assert res_sell["status"] == "FILLED"
        assert res_sell["is_day_trade"] is True
        tax_applied = client._calc_sell_tax("2330", 1_000_000.0, is_day_trade=True)
        assert tax_applied == 1500  # 0.15% 減半

    def test_ledoit_wolf_shrinkage_targets(self):
        from core.factor_risk_model import ledoit_wolf_shrinkage_cov
        rets = [
            [0.01, 0.02, -0.01],
            [-0.02, 0.01, 0.03],
            [0.03, -0.01, 0.00],
            [0.00, 0.02, -0.02],
            [0.01, -0.01, 0.01],
        ]
        cov_diag, alpha_d = ledoit_wolf_shrinkage_cov(rets, shrinkage_target="diagonal")
        cov_scalar, alpha_s = ledoit_wolf_shrinkage_cov(rets, shrinkage_target="scalar_identity")
        # 兩種目標矩陣應各自生效
        assert cov_diag is not None
        assert cov_scalar is not None
        assert alpha_d >= 0.0 and alpha_s >= 0.0

    def test_macro_arbitrage_cost_of_carry_deduction(self):
        from core.macro_arbitrage import MacroArbitrageEngine
        # spot=20000, fut=20200, days=30, dividend=0
        # raw_basis = 200
        # 如果無息 (Rf=0)，net_basis 扣除現貨稅與手續費
        res_zero_rf = MacroArbitrageEngine.calculate_txf_basis(
            spot_price=20000.0,
            futures_price=20200.0,
            days_to_expiry=30,
            risk_free_rate=0.0,
            expected_div_points=0.0
        )
        # 如果有息 (Rf=3%)，net_basis 必須額外扣除 20000 * 0.03 * 30 / 365 = 49.32 點
        res_with_rf = MacroArbitrageEngine.calculate_txf_basis(
            spot_price=20000.0,
            futures_price=20200.0,
            days_to_expiry=30,
            risk_free_rate=0.03,
            expected_div_points=0.0
        )
        assert res_with_rf.net_basis < res_zero_rf.net_basis
        diff = res_zero_rf.net_basis - res_with_rf.net_basis
        assert abs(diff - 49.32) < 0.5


# ------------------------------------------------ war room / feature path
class TestWarRoomUsesFeatureBus:
    """omni_war_room 必須沿用 OmniFeatureBus 的 fail-closed 契約。

    舊碼在 service 內另寫一套 except: pass 預設值（IN_LINE / NEUTRAL / 0），
    繞過 _failed_engines 與 resolve_unavailable_dims，讓無資料維度以 50 分參與加權。
    """

    @staticmethod
    def _stub(monkeypatch, feats, px=100.0):
        import core.omni_feature_bus as bus_mod
        from api.services.terminal_chip_service import TerminalChipService

        monkeypatch.setattr(
            TerminalChipService, "get_adr_parity_context",
            staticmethod(lambda *args: {"available": False}),
        )
        monkeypatch.setattr(
            bus_mod.OmniFeatureBus,
            "harvest_symbol_features",
            lambda self, *_a, **_k: (dict(feats), px),
        )
        return TerminalChipService

    def test_failed_engine_dim_is_excluded_not_scored_50(self, monkeypatch):
        svc = self._stub(monkeypatch, {
            "ofi_normalized": 0.10, "vpin_toxicity": 0.20,
            "disposition_tier": 0,
            "foreign_tx_net_oi": 0,
            "_failed_engines": ["margin_chip_engine"],
        })
        res = svc.get_omni_intelligence_profile("2330")
        assert "dim4_credit_margin_squeeze" in res["unavailable_dims"]
        assert res["dimension_scores"]["dim4_credit_margin_squeeze"] is None
        assert res["dynamic_weights"]["dim4_credit_margin_squeeze"] == 0.0

    def test_mmr_data_unavailable_sentinel_is_not_neutral_50(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "9999", 100.0, {"mmr_status": "DATA_UNAVAILABLE"}
        )
        assert rep.dimension_scores["dim4_credit_margin_squeeze"] is None
        assert "dim4_credit_margin_squeeze" in rep.unavailable_dims
        assert rep.dynamic_weights["dim4_credit_margin_squeeze"] == 0.0

    def test_all_dims_unavailable_returns_no_trade(self, monkeypatch):
        svc = self._stub(monkeypatch, {
            "_data_unavailable": True,
            "_data_unavailable_reason": "NO_VALID_PRICE",
        })
        res = svc.get_omni_intelligence_profile("9999")
        assert res["status"] == "DATA_UNAVAILABLE"
        assert all(v is None for v in res["dimension_scores"].values())
        assert res["perfect_storm_score"] == 0.0
        assert res["strategic_action"] == "AVOID_HOLD"
        assert res["target_position_pct"] == 0.0


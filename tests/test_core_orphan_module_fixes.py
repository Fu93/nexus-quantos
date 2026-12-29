# -*- coding: utf-8 -*-
"""
tests/test_core_orphan_module_fixes.py
核心孤兒模組整併與修復之不變量測試
============================================================================
對應 docs/CORE_ORPHAN_MODULES_DEEP_RESEARCH_2026-10-10.md 的 P0/P1 修復：

O-1 母單總量 = 子單切片總和（Almgren-Chriss 拆單不再逐片四捨五入漂移）
O-2 alpha_to_execution：狀態誠實度（不得恆報 COMPLETED）＋ 成交回報寫回（TCA 才有輸入）
O-3 cross_market：venue 前綴比對、真實價格、狀態由雙腿結果推導（不得假成功）
     ＋ CryptoBrokerClient 支援分數顆委託且硬拒絕非正數量
O-4 volume_cost_anchor 接線：初始防守線只能收緊或持平（不得比舊 -5% 更寬）
"""
import pathlib
import re
import unittest

import pytest
from unittest.mock import patch

from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline, RebalanceStrategy
from core.cross_market_arbitrage_engine import CrossMarketArbitrageEngine
from core.oms.algo_executor import AlgoExecutor
from core.oms.order import Order, OrderAction, OrderPriceType
from core.oms.router import UnifiedBrokerRouter


def _parent(order_id: str, qty: int, action=OrderAction.BUY) -> Order:
    return Order(
        order_id=order_id,
        stock_id="2330",
        action=action,
        quantity=qty,
        price=600.0,
        order_type=OrderPriceType.LMT,
    )


@pytest.mark.usefixtures("frozen_omni_market")
class TestParentChildQuantityConservation(unittest.TestCase):
    """O-1: 母子單總量守恒不變量"""

    def test_almgren_chriss_conserves_total_for_many_shapes(self):
        """多種刁鑽總量 × 切片數，母單總量必須嚴格等於子單總和"""
        for qty in (1, 2, 7, 979, 9252, 846, 7471, 12335, 100_000, 999_983):
            for slices in (1, 2, 3, 6, 12):
                with self.subTest(qty=qty, slices=slices):
                    children = AlgoExecutor.decompose_order_almgren_chriss(
                        parent_order=_parent(f"PRNT-{qty}-{slices}", qty),
                        num_slices=slices,
                    )
                    self.assertEqual(
                        sum(c.quantity for c in children),
                        qty,
                        f"qty={qty} slices={slices} 母單與子單總量不一致",
                    )
                    self.assertTrue(all(c.quantity > 0 for c in children))

    def test_twap_conserves_total(self):
        """TWAP 路徑同受此不變量約束（既有實作已正確，作為回歸護欄）"""
        for qty in (1, 7, 979, 9252, 999_983):
            for slices in (1, 3, 6, 12):
                with self.subTest(qty=qty, slices=slices):
                    children = AlgoExecutor.decompose_order_twap(
                        parent_order=_parent(f"TWAP-{qty}-{slices}", qty),
                        num_slices=slices,
                    )
                    self.assertEqual(sum(c.quantity for c in children), qty)

    def test_allocate_quantity_conserving_edge_cases(self):
        """分配器邊界：空權重、零總量、總量小於切片數、單一切片"""
        self.assertEqual(AlgoExecutor.allocate_quantity_conserving(100, []), [])
        self.assertEqual(AlgoExecutor.allocate_quantity_conserving(0, [1, 1, 1]), [0, 0, 0])
        self.assertEqual(AlgoExecutor.allocate_quantity_conserving(-5, [1, 1]), [0, 0])
        # 總量 < 切片數：部分切片為 0，但總和仍守恆
        alloc = AlgoExecutor.allocate_quantity_conserving(2, [1, 1, 1, 1, 1])
        self.assertEqual(sum(alloc), 2)
        self.assertEqual(len(alloc), 5)
        # 權重全為 0 → 退化為均分，總量仍守恒
        alloc0 = AlgoExecutor.allocate_quantity_conserving(7, [0, 0, 0])
        self.assertEqual(sum(alloc0), 7)
        self.assertEqual(AlgoExecutor.allocate_quantity_conserving(55, [3.3]), [55])

    def test_alpha_pipeline_plan_conserves_parent_child(self):
        """端到端：再平衡計畫生成的母單與其子單總量必須一致"""
        import random

        random.seed(7)
        syms = ["2330", "2317", "2454", "2412", "2881"]
        rets = [[random.gauss(0.0005, 0.015) for _ in range(60)] for _ in syms]
        prices = {"2330": 600.0, "2317": 110.0, "2454": 1150.0, "2412": 120.0, "2881": 75.0}
        plan = AlphaToExecutionPipeline().generate_rebalance_plan(
            symbols=syms,
            historical_returns=rets,
            current_positions={"2330": 1000},
            current_prices=prices,
            total_portfolio_capital=5_000_000.0,
            current_cash=2_000_000.0,
        )
        self.assertTrue(plan.parent_orders)
        for parent in plan.parent_orders:
            kids = [c for c in plan.child_orders if c.parent_order_id == parent.order_id]
            self.assertEqual(sum(c.quantity for c in kids), parent.quantity, parent.order_id)


class TestCryptoBrokerQuantityGuard(unittest.TestCase):
    """O-3: 分數顆委託與零口單假成功防護"""

    def setUp(self):
        UnifiedBrokerRouter._crypto_instance = None
        self.broker = UnifiedBrokerRouter.get_crypto_router(simulation=True)

    def test_fractional_coin_quantity_is_filled_not_truncated(self):
        res = self.broker.submit_order(symbol="BTCUSDT", action="BUY", price=60180.0, lots=0.4167)
        self.assertEqual(res["status"], "FILLED")
        self.assertAlmostEqual(res["filled_quantity"], 0.4167, places=6)

    def test_non_positive_quantity_is_rejected(self):
        for bad in (0, -1, 0.0, "abc", None):
            with self.subTest(qty=bad):
                res = self.broker.submit_order(symbol="BTCUSDT", action="BUY", price=60180.0, lots=bad)
                self.assertEqual(res["status"], "REJECTED")
                self.assertIn("INVALID_QUANTITY", res["error_reason"])

    def test_invalid_price_is_rejected(self):
        for bad in (0, -5, float("nan"), "x"):
            with self.subTest(price=bad):
                res = self.broker.submit_order(symbol="BTCUSDT", action="BUY", price=bad, lots=1)
                self.assertEqual(res["status"], "REJECTED")
                self.assertIn("INVALID_PRICE", res["error_reason"])


class _StubLegClient:
    """可依 action 給予不同結果的券商客戶端樁（用於驗證裸曝險/PARTIAL 分支）"""

    def __init__(self, status: str, action_map=None):
        self.status = status
        self.action_map = action_map or {}
        self.calls = []

    def submit_order(self, **kwargs):
        self.calls.append(kwargs)
        status = self.action_map.get(str(kwargs.get("action", "")).upper(), self.status)
        out = {"order_id": "STUB", "status": status, **kwargs}
        if status == "REJECTED":
            out["error_reason"] = "STUB_REJECTED"
        return out


class _StubRouter:
    def __init__(self, crypto_status="FILLED", tw_status="FILLED", crypto_action_map=None):
        self.crypto = _StubLegClient(crypto_status, action_map=crypto_action_map)
        self.tw = _StubLegClient(tw_status)

    def get_crypto_router(self, simulation: bool = True):
        return self.crypto

    def get_router(self, simulation: bool = True):
        return self.tw


def _enter_signal(engine: CrossMarketArbitrageEngine):
    """以歷史序列驅動 Kalman 濾波器，取得一筆 ENTER_ARBITRAGE 訊號"""
    for i in range(40):
        engine.evaluate_crypto_cash_and_carry(60000.0, 60120.0 + i * 0.5, 0.06)
    return engine.evaluate_crypto_cash_and_carry(60000.0, 60000.0 * 1.003, 0.06)


class TestCrossMarketRoutingAndStatus(unittest.TestCase):
    """O-3: 加密腿必須走加密券商、帶真實價格，且狀態不得假成功"""

    def test_crypto_legs_route_to_crypto_broker_with_real_prices(self):
        router = _StubRouter()
        engine = CrossMarketArbitrageEngine(router=router)
        signal = _enter_signal(engine)
        self.assertEqual(signal.action, "ENTER_ARBITRAGE")

        out = engine.execute_arbitrage_legs(signal, dry_run=False)

        self.assertEqual(out["status"], "EXECUTED")
        self.assertEqual(len(router.crypto.calls), 2, "兩腿都必須走加密券商")
        self.assertEqual(len(router.tw.calls), 0, "加密腿不得送往台股券商")
        prices = sorted(c["price"] for c in router.crypto.calls)
        self.assertAlmostEqual(prices[0], 60000.0, places=4)
        self.assertAlmostEqual(prices[1], 60179.99999999999, places=4)
        for call in router.crypto.calls:
            self.assertNotEqual(call["price"], 100.0, "不得再使用硬編碼價格 100.0")
            self.assertAlmostEqual(call["lots"], 0.4167, places=4)

    def test_status_reflects_rejections(self):
        engine = CrossMarketArbitrageEngine(router=_StubRouter(crypto_status="REJECTED"))
        out = engine.execute_arbitrage_legs(_enter_signal(engine), dry_run=False)
        self.assertEqual(out["status"], "REJECTED")
        self.assertEqual(out["leg_statuses"], ["REJECTED", "REJECTED"])

    def test_partial_when_only_one_leg_survives(self):
        """裸曝險：只有一腿成立必須標為 PARTIAL，不得宣稱 EXECUTED"""
        router = _StubRouter(crypto_action_map={"BUY": "FILLED", "SELL": "REJECTED"})
        engine = CrossMarketArbitrageEngine(router=router)
        out = engine.execute_arbitrage_legs(_enter_signal(engine), dry_run=False)
        self.assertEqual(out["leg_statuses"], ["FILLED", "REJECTED"])
        self.assertEqual(out["status"], "PARTIAL")

    def test_dry_run_is_labelled_not_executed(self):
        engine = CrossMarketArbitrageEngine(router=_StubRouter())
        out = engine.execute_arbitrage_legs(_enter_signal(engine), dry_run=True)
        self.assertEqual(out["status"], "DRY_RUN")

    def test_blocked_and_skipped_paths_are_unchanged(self):
        engine = CrossMarketArbitrageEngine(router=_StubRouter())
        held = _enter_signal(engine)
        held.action = "HOLD"
        self.assertEqual(engine.execute_arbitrage_legs(held, dry_run=False)["status"], "SKIPPED")
        held.action = "ENTER_ARBITRAGE"
        held.is_structural_breakdown = True
        self.assertEqual(engine.execute_arbitrage_legs(held, dry_run=False)["status"], "BLOCKED")


class _WorkingOnlyRouter:
    """只把子單送出掛單、永不成交的 router 替身 (回報 SUBMITTED, filled_quantity=0)。"""

    def submit_order_object(self, order):
        return {"order_id": order.order_id, "status": "SUBMITTED", "filled_quantity": 0,
                "filled_price": 0.0, "simulated": True}


@pytest.mark.usefixtures("frozen_omni_market")
class TestAlphaExecutionStatusHonesty(unittest.TestCase):
    """O-2: 狀態誠實度與成交回報寫回"""

    def _plan(self, positions=None):
        import random

        random.seed(3)
        syms = ["2330", "2317"]
        rets = [[random.gauss(0.0005, 0.012) for _ in range(60)] for _ in syms]
        prices = {"2330": 600.0, "2317": 110.0}
        return AlphaToExecutionPipeline().generate_rebalance_plan(
            symbols=syms,
            historical_returns=rets,
            current_positions=positions or {},
            current_prices=prices,
            total_portfolio_capital=1_000_000.0,
            current_cash=1_000_000.0,
        )

    def test_dry_run_status_is_not_completed(self):
        result = AlphaToExecutionPipeline().execute_rebalance_plan(self._plan(), dry_run=True)
        self.assertEqual(result["status"], "DRY_RUN")

    def test_submitted_orders_are_written_back_to_child_state(self):
        pipeline = AlphaToExecutionPipeline()
        pipeline.router = _WorkingOnlyRouter()  # router 只回報 SUBMITTED: 驗證未成交單不得被當成成交
        plan = self._plan()
        result = pipeline.execute_rebalance_plan(plan, dry_run=False)
        self.assertGreater(result["submitted_children"], 0)
        self.assertEqual(result["executed_fills"], [], "掛單不得被計為成交")
        self.assertEqual(len(result["submitted_orders"]), result["submitted_children"])
        self.assertTrue(
            all(c.status.value in ("SUBMITTED", "PARTIAL_FILLED") for c in plan.child_orders),
            "子單狀態必須由 router 回應寫回，不得停留在 PENDING",
        )
        self.assertEqual(result["status"], "WORKING")

    def test_all_children_rejected_yields_rejected_status(self):
        """賣出未持有部位 → 風控閘門全拒 → 狀態必須是 REJECTED 而非 COMPLETED"""
        pipeline = AlphaToExecutionPipeline()
        plan = self._plan(positions={"2330": 50_000, "2317": 50_000})
        plan.child_orders = [c for c in plan.child_orders if c.action == OrderAction.SELL]
        self.assertTrue(plan.child_orders, "此情境應產生賣單切片")
        for child in plan.child_orders:
            plan.current_positions[child.stock_id] = 0
        result = pipeline.execute_rebalance_plan(plan, dry_run=False)
        self.assertEqual(result["rejected_children"], len(plan.child_orders))
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["executed_fills"], [])


class _FakeKline:
    def __init__(self, opens, highs, lows, closes, volumes):
        self.opens = opens
        self.highs = highs
        self.lows = lows
        self.closes = closes
        self.volumes = volumes


def _synthetic_kline(shelf_low: float, bars: int = 60):
    """造一組含單根天量長紅的 K 線；該根低點 = 結構成本支撐"""
    opens, highs, lows, closes, volumes = [], [], [], [], []
    for i in range(bars):
        if i == bars - 20:
            opens.append(shelf_low + 1.0)
            highs.append(shelf_low + 4.0)
            lows.append(shelf_low)
            closes.append(shelf_low + 3.5)
            volumes.append(50_000.0)
        else:
            opens.append(100.5)
            highs.append(101.0)
            lows.append(99.5)
            closes.append(100.5)
            volumes.append(1_000.0)
    return _FakeKline(opens, highs, lows, closes, volumes)


class TestStructuralInitialStopWiring(unittest.TestCase):
    """O-4: 結構錨點接線，且不得放寬風控（只能收緊或持平）"""

    def setUp(self):
        import importlib

        self.mod = importlib.import_module("api.routers.terminal")

    def test_missing_or_short_data_falls_back_to_legacy_minus_5pct(self):
        with patch("core.data_provider.DataProvider.get_kline", return_value=None):
            stop, res = self.mod._resolve_structural_initial_stop("2330", 100.0)
        self.assertEqual(stop, 95.0)
        self.assertEqual(res["source"], "fallback")

        short = _FakeKline([100.0] * 5, [101.0] * 5, [99.0] * 5, [100.0] * 5, [1.0] * 5)
        with patch("core.data_provider.DataProvider.get_kline", return_value=short):
            stop, res = self.mod._resolve_structural_initial_stop("2330", 100.0)
        self.assertEqual(stop, 95.0)
        self.assertIn("K 棒不足", res["reason"])

    def test_engine_exception_falls_back_instead_of_raising(self):
        with patch(
            "core.data_provider.DataProvider.get_kline",
            side_effect=RuntimeError("boom"),
        ):
            stop, res = self.mod._resolve_structural_initial_stop("2330", 100.0)
        self.assertEqual(stop, 95.0)
        self.assertEqual(res["source"], "fallback")
        self.assertIn("計算失敗", res["reason"])

    def test_near_shelf_entry_uses_structural_anchor(self):
        """成本支撐就在進場價下方約 3% → 應採用結構錨點（收緊防守）"""
        kline = _synthetic_kline(shelf_low=97.0)
        with patch("core.data_provider.DataProvider.get_kline", return_value=kline):
            stop, res = self.mod._resolve_structural_initial_stop("2330", 100.5)
        self.assertEqual(res["source"], "volume_cost_anchor")
        self.assertLess(stop, 100.5)
        dist = (100.5 - stop) / 100.5 * 100.0
        self.assertGreaterEqual(dist, 2.0)
        self.assertLessEqual(dist, 5.0)
        self.assertIn("structural_anchor", res)

    def test_far_shelf_never_loosens_risk_control(self):
        """成本支撐遠在下方（-11%）→ 必須退回舊 -5%，不得放寬停損"""
        kline = _synthetic_kline(shelf_low=89.0)
        with patch("core.data_provider.DataProvider.get_kline", return_value=kline):
            stop, res = self.mod._resolve_structural_initial_stop("2330", 100.5)
        self.assertEqual(stop, round(100.5 * 0.95, 2))
        self.assertEqual(res["source"], "fallback")
        self.assertGreater(res.get("stop_dist_pct", 0.0), 5.0)
        self.assertIn("structural_anchor", res, "即使未採用，仍需揭露結構位置供稽核")

    def test_shelf_above_entry_falls_back(self):
        """支撐高於進場價（價格已跌破成本區）→ 語意不成立，退回固定停損"""
        kline = _synthetic_kline(shelf_low=120.0)
        with patch("core.data_provider.DataProvider.get_kline", return_value=kline):
            stop, res = self.mod._resolve_structural_initial_stop("2330", 100.0)
        self.assertEqual(stop, 95.0)
        self.assertEqual(res["source"], "fallback")

    @pytest.mark.usefixtures("observed_terminal_prices")
    def test_endpoint_returns_resolution_and_respects_explicit_stop(self):
        """使用者介面層：端點必須 200、揭露來源，且明確傳入時尊重呼叫端"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(self.mod.router)
        client = TestClient(app)

        with patch("core.data_provider.DataProvider.get_kline", return_value=_synthetic_kline(shelf_low=97.0)):
            auto = client.post(
                "/api/terminal/position/trailing_stop",
                json={"symbol": "2330", "entry_price": 100.5, "current_price": 100.5},
            )
        self.assertEqual(auto.status_code, 200)
        body = auto.json()
        self.assertIn("initial_stop_resolution", body)
        self.assertEqual(body["initial_stop_resolution"]["source"], "volume_cost_anchor")
        self.assertIn("initial_stop", body)

        explicit = client.post(
            "/api/terminal/position/trailing_stop",
            json={"symbol": "2330", "entry_price": 1000.0, "initial_stop": 940.0, "current_price": 1000.0, "atr_14": 20.0},
        )
        self.assertEqual(explicit.status_code, 200)
        self.assertEqual(explicit.json()["initial_stop_resolution"]["source"], "request")
        self.assertEqual(explicit.json()["initial_stop"], 940.0)


class TestBoundaryHardeningAfterAudit(unittest.TestCase):
    """邊界審計（verify-real）找到的缺陷之回歸護欄"""

    def test_allocator_survives_non_finite_and_junk_weights(self):
        """Inf / NaN / None / 字串 / 負權重不得崩潰，且總量仍守恆"""
        cases = {
            "inf": [float("inf"), 1.0],
            "-inf": [float("-inf"), 1.0],
            "nan": [float("nan"), 1.0],
            "None": [None, 1.0],
            "str": ["5", 1.0],
            "junk": [object(), 1.0],
            "negative": [-3.0, -1.0],
            "mixed": [float("inf"), float("nan"), 2.0],
            # 逐項有限，但總和會溢位成 inf（實測曾讓 int(NaN) 崩潰）
            "overflow": [1e308, 1e308],
            "overflow3": [1.7e308, 1.7e308, 1.7e308],
        }
        for label, weights in cases.items():
            with self.subTest(label=label):
                alloc = AlgoExecutor.allocate_quantity_conserving(7, weights)
                self.assertEqual(sum(alloc), 7)
                self.assertTrue(all(isinstance(x, int) and x >= 0 for x in alloc))

    def test_crypto_broker_rejects_ambiguous_action_and_empty_symbol(self):
        """非 BUY/SELL 的意圖不得被猜成空單；空代號不得建倉"""
        UnifiedBrokerRouter._crypto_instance = None
        broker = UnifiedBrokerRouter.get_crypto_router(simulation=True)

        hold = broker.submit_order(symbol="BTCUSDT", action="HOLD", price=60000.0, lots=1)
        self.assertEqual(hold["status"], "REJECTED")
        self.assertIn("INVALID_ACTION", hold["error_reason"])
        self.assertNotIn("BTCUSDT", broker.get_positions(), "意圖不明的委託不得建倉")

        blank = broker.submit_order(symbol="   ", action="BUY", price=60000.0, lots=1)
        self.assertEqual(blank["status"], "REJECTED")
        self.assertIn("INVALID_SYMBOL", blank["error_reason"])

        # str(None) == "None" 而非空字串 —— 必須先擋掉，否則會以代號 "NONE" 建倉
        for empty in (None, ""):
            with self.subTest(symbol=empty):
                res = broker.submit_order(symbol=empty, action="BUY", price=60000.0, lots=1)
                self.assertEqual(res["status"], "REJECTED")
                self.assertIn("INVALID_SYMBOL", res["error_reason"])
        self.assertNotIn("NONE", broker.get_positions())

    @pytest.mark.usefixtures("frozen_omni_market")
    def test_immediate_fill_is_written_back_and_tca_receives_input(self):
        """券商立即成交時，子單狀態必須真的變成 FILLED（狀態機不得越級失敗）"""
        class FillRouter:
            def submit_order_object(self, order):
                return {"order_id": order.order_id, "status": "FILLED",
                        "filled_quantity": order.quantity, "filled_price": order.price}

        import random

        random.seed(3)
        syms = ["2330", "2317"]
        rets = [[random.gauss(0.0005, 0.012) for _ in range(60)] for _ in syms]
        pipeline = AlphaToExecutionPipeline(router=FillRouter())
        plan = pipeline.generate_rebalance_plan(
            symbols=syms, historical_returns=rets, current_positions={},
            current_prices={"2330": 600.0, "2317": 110.0},
            total_portfolio_capital=1_000_000.0, current_cash=1_000_000.0,
        )
        result = pipeline.execute_rebalance_plan(plan, dry_run=False)

        self.assertEqual(result["state_transition_failures"], [])
        self.assertTrue(all(c.status.value == "FILLED" for c in plan.child_orders),
                        f"子單狀態應為 FILLED，實際 {sorted({c.status.value for c in plan.child_orders})}")
        self.assertEqual(len(result["executed_fills"]), len(plan.child_orders))
        self.assertTrue(all(f["state"] == "FILLED" for f in result["executed_fills"]))
        # TCA 死碼的修復驗證：真有成交時必須產出報告
        self.assertIn("tca_report", result, "有成交時事後 TCA 必須有輸出")

    def test_zero_quantity_leg_is_not_silently_inflated_to_one(self):
        """數量為 0 的腿必須被券商拒收，不得被 ??成 1 顆建倉"""
        from core.cross_market_arbitrage_engine import CrossMarketArbitrageSignal

        UnifiedBrokerRouter._crypto_instance = None
        engine = CrossMarketArbitrageEngine(router=UnifiedBrokerRouter())
        signal = CrossMarketArbitrageSignal(
            strategy_type="CRYPTO_CASH_AND_CARRY", pair_name="BTCUSDT_SPOT_PERP",
            timestamp=__import__("datetime").datetime.now().isoformat(),
            leader_symbol="BTCUSDT_SPOT", leader_price=60000.0,
            laggard_symbol="BTCUSDT_PERP", laggard_price=60100.0,
            dynamic_beta=1.0, spread_value=100.0, z_score=2.0, annualized_yield_pct=20.0,
            action="ENTER_ARBITRAGE",
            long_leg={"venue": "CRYPTO_SPOT", "symbol": "BTCUSDT", "quantity": 0.0,
                      "price": 60000.0, "action": "BUY"},
            short_leg=None, rationale="probe", confidence=0.8,
        )
        out = engine.execute_arbitrage_legs(signal, dry_run=False)
        self.assertEqual(len(out["legs_submitted"]), 1)
        self.assertEqual(out["legs_submitted"][0]["response"]["status"], "REJECTED")
        self.assertEqual(out["status"], "REJECTED", "零數量腿不得被當成成功")


class TestEngineHealthWiring(unittest.TestCase):
    """O-5: engine_health 觀測接線（不改變決策結果）"""

    def setUp(self):
        from core import unified_engine as ue

        self.ue = ue
        self.src = pathlib.Path(ue.__file__).read_text(encoding="utf-8")

    def test_stage_constant_matches_actual_record_calls(self):
        """常數與實際儀表化的階段必須一致 —— 否則完整度分母錯誤，閘門會無條件觸發"""
        called = set(re.findall(r'_record_stage\("([a-z_]+)"', self.src))
        self.assertEqual(set(self.ue._INSTRUMENTED_STAGES), called)
        self.assertTrue(called, "必須至少儀表化一個階段，否則接線是空的")

    def test_tracker_total_matches_stage_count(self):
        engine = self.ue.UnifiedAssetEngine("2330")
        self.assertEqual(engine._health.total_engines, len(self.ue._INSTRUMENTED_STAGES))

    def test_snapshot_reflects_recorded_stages(self):
        engine = self.ue.UnifiedAssetEngine("2330")
        self.assertFalse(engine._health_snapshot()["completeness_score"])
        engine._record_stage("fscore_engine", True)
        engine._record_stage("revenue_engine", False, TimeoutError("api"))
        snap = engine._health_snapshot()
        self.assertAlmostEqual(snap["completeness_score"], 1.0 / len(self.ue._INSTRUMENTED_STAGES))
        self.assertEqual(snap["failed_engines"], ["revenue_engine"])

    def test_decision_cards_carry_health_snapshot(self):
        """兩條決策路徑（台股/加密）的卡片都必須帶出完整度快照"""
        n = len(re.findall(r"['\"]engine_health['\"]\s*:\s*self\._health_snapshot\(\)", self.src))
        self.assertEqual(n, 2, f"預期 2 個 DecisionCard 都帶 engine_health，實際 {n}")

    def test_no_downgrade_gate_added_without_authorisation(self):
        """自動降級屬行為變更，未經授權不得夾帶進來"""
        self.assertNotIn("should_downgrade()", self.src)


class TestFacadeFailClosedPositions(unittest.TestCase):
    """O-6: 集中度風控的讀不到持倉 → fail-closed 前置"""

    def test_readable_positions_are_returned(self):
        from taiwan_strategy import facade

        with patch("core.risk_control.get_current_industry_exposure_counts",
                   return_value=({'半導體': 2}, 2, True)):
            self.assertEqual(facade._resolve_position_awareness(), (True, 2))

    def test_unreadable_positions_are_fail_closed(self):
        from taiwan_strategy import facade

        with patch("core.risk_control.get_current_industry_exposure_counts",
                   return_value=({}, 0, False)):
            self.assertEqual(facade._resolve_position_awareness(), (False, 0))

    def test_exception_is_treated_as_unreadable(self):
        from taiwan_strategy import facade

        with patch("core.risk_control.get_current_industry_exposure_counts",
                   side_effect=RuntimeError("db locked")):
            self.assertEqual(facade._resolve_position_awareness(), (False, 0))

    def test_penalty_marks_warning_and_deducts_confidence(self):
        """降額動作必須同時寫入紀錄與 signal_details，且不得低於 30 分底限"""
        from taiwan_strategy import facade

        record = {"confidence_effective": 80.0, "signal_details": {"conf_effective": 80.0}}
        conf = facade._mark_concentration_limited(record, "產業 半導體 持倉已達上限")
        self.assertEqual(conf, 65.0)
        self.assertEqual(record["confidence_effective"], 65.0)
        self.assertEqual(record["signal_details"]["conf_effective"], 65.0)
        self.assertIn("半導體", record["concentration_warning"])
        self.assertIn("半導體", record["signal_details"]["concentration_warning"])

        floor = {"confidence_effective": 31.0}
        self.assertEqual(facade._mark_concentration_limited(floor, "x"), 30.0)

    def test_penalty_survives_missing_or_broken_confidence(self):
        """缺欄位 / None / 字串 / NaN 都不得拋錯"""
        from taiwan_strategy import facade

        for broken in ({}, {"confidence_effective": None}, {"confidence_effective": "abc"},
                       {"confidence_effective": float("nan")}, {"signal_details": "not-a-dict"}):
            with self.subTest(record=broken):
                out = facade._mark_concentration_limited(dict(broken), "warn")
                self.assertEqual(out, 30.0)

    def test_penalty_does_not_trust_stale_warning_flag(self):
        """只有本輪判定命中時才降額；事先存在的 warning 旗標不得重複扣分"""
        from taiwan_strategy import facade

        record = {"confidence_effective": 80.0, "concentration_warning": "舊旗標"}
        self.assertEqual(record["confidence_effective"], 80.0)
        self.assertEqual(facade._mark_concentration_limited(record, "新旗標"), 65.0)
        self.assertEqual(record["concentration_warning"], "新旗標")


if __name__ == "__main__":
    unittest.main()

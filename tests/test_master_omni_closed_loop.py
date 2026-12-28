import pytest
# -*- coding: utf-8 -*-
"""
tests/test_master_omni_closed_loop.py
========================================================================================
Nexus QuantOS — 全模組閉環整合與金融不變量端到端驗證測試集
========================================================================================
驗證範圍：
  1. OmniFeatureBus 特徵總線採集與時態一致性
  2. OmniIntelligenceCIOBrain 六維情報穿透、Löwdin 對稱正交化與完美風暴打分
  3. AlphaToExecutionPipeline 母子單守恆、Almgren-Chriss 拆單與 PreTradeRiskGate
  4. OmniMasterOrchestrator 全自動端到端作戰閉環與決策卡產出
  5. 金融五大不可侵犯不變量 (資產守恆、無裸賣拒絕、Fail-Closed 降級)
========================================================================================
"""

import os
import unittest

from core.omni_feature_bus import OmniFeatureBus
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain, OmniIntelligenceReport
from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline, RebalancePlan, RebalanceStrategy
from core.omni_master_orchestrator import OmniMasterOrchestrator
from core.engine_health import EngineHealthTracker


pytestmark = pytest.mark.usefixtures("frozen_omni_market")
AS_OF = "2026-09-30"
OBSERVED_CLOSES = {"2330": 2480.0, "2317": 251.5, "2454": 4920.0}


class TestOmniFeatureBus(unittest.TestCase):
    """測試全維特徵採集總線"""

    def setUp(self):
        self.health = EngineHealthTracker(total_engines=18)
        self.bus = OmniFeatureBus(health_tracker=self.health)

    def test_harvest_symbol_features_completeness(self):
        """測試採集單一標的特徵字典與健全度"""
        features, px = self.bus.harvest_symbol_features("2330", as_of_date=AS_OF)
        self.assertIsInstance(features, dict)
        self.assertEqual(px, OBSERVED_CLOSES["2330"])
        
        # 驗證 6 大維度關鍵欄位皆存在
        required_keys = [
            "ofi_normalized", "vpin_toxicity", "disposition_tier",
            "whale_1000_lot_pct", "mmr_status", "foreign_tx_net_oi",
            "revenue_mom_yoy_high", "volume_anchor_hold"
        ]
        for k in required_keys:
            self.assertIn(k, features, f"特徵總線遺漏關鍵指標: {k}")

        # 驗證健康度記錄有被更新
        health_dict = self.bus.health.to_dict()
        self.assertIn("completeness_score", health_dict)
        self.assertGreater(health_dict["completeness_score"], 0.0)

    def test_harvest_batch_runs(self):
        """測試批量採集標的"""
        symbols = ["2330", "2317", "2454"]
        batch_res = self.bus.harvest_batch(symbols, as_of_date=AS_OF)
        self.assertEqual(len(batch_res), 3)
        for s in symbols:
            self.assertIn(s, batch_res)
            feat, px = batch_res[s]
            self.assertIsInstance(feat, dict)
            self.assertEqual(feat["_pit"]["latest_bar"], AS_OF)
            self.assertEqual(px, OBSERVED_CLOSES[s])

    def test_missing_bars_stay_unavailable_in_a_mixed_batch(self):
        batch = self.bus.harvest_batch(["2330", "2882"], as_of_date=AS_OF)
        self.assertEqual(batch["2330"][1], OBSERVED_CLOSES["2330"])
        missing, price = batch["2882"]
        self.assertEqual(price, 0.0)
        self.assertTrue(missing["_data_unavailable"])
        self.assertEqual(missing["_data_unavailable_reason"], "PIT_NO_MARKET_DATA")


class TestOmniBrainAndAlphaPipeline(unittest.TestCase):
    """測試情報大腦與執行拆單管線無縫串接"""

    def setUp(self):
        self.bus = OmniFeatureBus()
        self.pipeline = AlphaToExecutionPipeline()

    def test_brain_evaluates_and_orthogonalizes(self):
        """驗證情報大腦評分與 Löwdin 正交化純度"""
        feat, px = self.bus.harvest_symbol_features("2330", as_of_date=AS_OF)
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2330",
            current_price=px,
            raw_dim_data=feat
        )
        self.assertIsInstance(report, OmniIntelligenceReport)
        self.assertEqual(report.symbol, "2330")
        self.assertGreaterEqual(report.perfect_storm_score, 0.0)
        self.assertLessEqual(report.perfect_storm_score, 100.0)
        self.assertIn(report.strategic_action, [
            "ALPHA_CONVICTION_BUY", "TACTICAL_BUY", "AVOID_HOLD", "SQUEEZE_LONG"
        ])

    def test_generate_plan_from_omni_reports_conserves_quantities(self):
        """驗證從 OmniReports 生成再平衡計畫且遵守母子單總量守恆不變量"""
        reports = []
        # 測試夾具: 明確提供價格與 30 筆非退化報酬序列 (管線已 Fail-Closed，不再以 100.0 / 常數報酬代入)
        prices = {"2330": 600.0, "2317": 105.0, "2454": 1200.0}
        returns_by_symbol = {
            sym: [0.001 * (((i * (k + 3)) % 11) - 5) for i in range(30)]
            for k, sym in enumerate(prices)
        }
        for sym in ["2330", "2317", "2454"]:
            feat = {}
            px = prices[sym]
            rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
                symbol=sym,
                current_price=px,
                raw_dim_data=feat
            )
            # 設定建倉信號以檢驗拆單切片之母子單總量守恆 (O-1)
            rep.strategic_action = "TACTICAL_BUY"
            rep.perfect_storm_score = 78.0
            rep.target_position_pct = 0.10
            rep.risk_multiplier = 1.0
            rep.regime_name = "RANGE_CHOP"
            rep.is_hard_veto_triggered = False
            rep.veto_reasons = []
            reports.append(rep)


        plan = self.pipeline.generate_plan_from_omni_reports(
            reports=reports,
            total_portfolio_capital=5_000_000.0,
            current_cash=5_000_000.0,
            current_positions={},
            current_prices=prices,
            max_single_weight=0.20,
            execution_algo=RebalanceStrategy.ALMGREN_CHRISS,
            returns_by_symbol=returns_by_symbol,
        )

        self.assertIsInstance(plan, RebalancePlan)
        self.assertGreaterEqual(len(plan.parent_orders), 1)

        # 驗證每個母單切分之子單總和嚴格等於母單總量 (O-1 不變量)
        for parent in plan.parent_orders:
            children = [c for c in plan.child_orders if c.parent_order_id == parent.order_id]
            self.assertGreater(len(children), 0, f"母單 {parent.order_id} 未切分任何子單")
            child_sum = sum(c.quantity for c in children)
            self.assertEqual(
                parent.quantity,
                child_sum,
                f"母子單總量不守恆: 母單={parent.quantity}, 子單總和={child_sum}"
            )



class TestOmniMasterOrchestratorClosedLoop(unittest.TestCase):
    """測試總協調中樞端到端閉環作戰與風控閘門"""

    def setUp(self):
        self.orchestrator = OmniMasterOrchestrator(
            simulation=True,
            target_capital=10_000_000.0
        )

    def test_dry_run_cycle_end_to_end(self):
        """驗證端到端 Dry-Run 閉環週期成功執行並輸出完整摘要"""
        summary = self.orchestrator.run_cycle(
            symbols=["2330", "2317"],
            as_of_date=AS_OF,
            dry_run=True
        )
        self.assertEqual(summary["execution_status"], "DRY_RUN")
        self.assertEqual(summary["total_candidates"], 2)
        self.assertIn("plan_id", summary)
        self.assertIn("decision_cards", summary)
        self.assertEqual(len(summary["decision_cards"]), 2)

    def test_simulation_execution_cycle_and_tca(self):
        """驗證實盤模擬 (Paper) 執行通過風控閘門與事後 TCA 分析"""
        summary = self.orchestrator.run_cycle(
            symbols=["2330", "2317"],
            as_of_date=AS_OF,
            dry_run=False
        )
        # 驗證狀態非空
        self.assertIn(summary["execution_status"], ["COMPLETED", "PARTIAL", "NO_ORDERS", "REJECTED"])
        self.assertGreaterEqual(summary["submitted_children"], 0)

        # 驗證最新檔案已落盤
        cycle_file = os.path.join(self.orchestrator.reports_dir, "latest_omni_cycle.json")
        self.assertTrue(os.path.exists(cycle_file))

    def test_hard_veto_enforcement(self):
        """驗證微觀毒性過高 (VPIN > 0.38) 或二次處置股時觸發硬性一票否決"""
        toxic_features = {
            "vpin_toxicity": 0.45,  # 觸發一票否決
            "disposition_tier": 2   # 20分盤處置
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="9999",
            current_price=100.0,
            raw_dim_data=toxic_features
        )
        self.assertTrue(report.is_hard_veto_triggered)
        self.assertEqual(report.target_position_pct, 0.0)
        self.assertEqual(report.strategic_action, "AVOID_HOLD")
        self.assertGreater(len(report.veto_reasons), 0)


if __name__ == "__main__":
    unittest.main()

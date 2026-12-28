# -*- coding: utf-8 -*-
"""
tests/test_module_manifest_invariants.py
========================================================================================
全庫模組清冊架構完整性與 Tier 1 執行覆蓋率不變量測試 (CI Architecture Guard)
========================================================================================
職責：
  1. 確保 core/ 與 core/oms/ 下的所有 153 個原始代碼檔案 100% 登錄於 Module Manifest。
  2. 確保無任何重複登記、幽靈模組或分類缺失。
  3. 驗證 Tier 1 (LIVE_ORCHESTRATOR) 27 個核心引擎在全維作戰閉環中具備真實執行能力，
     杜絕死碼與孤島回歸。
"""

import os
import unittest
from unittest.mock import patch

import pytest
from core.module_manifest import (
    ModuleTier,
    MODULE_TIER_MAPPING,
    get_tier_modules,
    get_all_manifest_modules,
    verify_manifest_integrity
)


class TestModuleManifestInvariants(unittest.TestCase):
    """模組清冊與架構完整性測試"""

    def setUp(self):
        self.core_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core")

    def test_manifest_100_percent_coverage(self):
        """驗證 core 及 core/oms 下所有代碼檔案 100% 被清冊納管，無任何遺漏或幽靈模組"""
        res = verify_manifest_integrity(self.core_dir)
        self.assertTrue(
            res["is_complete"],
            f"模組清冊不完整! 缺漏: {res['missing_in_manifest']}, 多餘: {res['extra_in_manifest']}, 重複: {res['duplicates']}"
        )
        self.assertEqual(len(res["missing_in_manifest"]), 0)
        self.assertEqual(len(res["extra_in_manifest"]), 0)
        self.assertEqual(len(res["duplicates"]), 0)
        self.assertEqual(res["total_source_files"], res["total_manifest_entries"])

    def test_tier1_orchestrator_modules_exist_and_importable(self):
        """驗證 Tier 1 所有 27 個核心引擎皆可乾淨 import，無循環依賴或語法損毀"""
        tier1_mods = get_tier_modules(ModuleTier.LIVE_ORCHESTRATOR)
        self.assertGreaterEqual(len(tier1_mods), 27)

        for mod_name in tier1_mods:
            try:
                mod = __import__(f"core.{mod_name}", fromlist=["*"])
                self.assertIsNotNone(mod, f"無法導入 Tier 1 模組: core.{mod_name}")
            except Exception as e:
                self.fail(f"Tier 1 核心模組 core.{mod_name} 導入失敗: {e}")

    @pytest.mark.usefixtures("frozen_omni_market", "unavailable_realtime_feeds")
    def test_tier1_coverage_in_omni_feature_bus(self):
        """驗證 Tier 1 中宣告的 22 個底層量化引擎在 OmniFeatureBus 內部皆有註冊紀錄"""
        from core.omni_feature_bus import OmniFeatureBus
        from core.omni_intelligence_brain import OmniIntelligenceCIOBrain

        from core import data_router
        # Check both modes without opening sockets. A replay omits providers
        # that only describe today. A current request must attempt all of them.
        bars = data_router.DataRouter().get_ohlcv("2330.TW")
        historical, _ = OmniFeatureBus().harvest_symbol_features("2330", as_of_date="2026-09-15")
        self.assertIn("broker_chip_engine", historical["_pit_excluded_engines"])
        self.assertNotIn("broker_chip_engine", historical["_engine_health"]["succeeded_engines"])
        bus = OmniFeatureBus()
        with (patch.object(data_router, "_offline", return_value=False),
              patch.object(data_router.DataRouter, "get_ohlcv", return_value=bars)):
            feat, px = bus.harvest_symbol_features("2330", current_price=600.0)
        self.assertEqual(px, 600.0)
        self.assertFalse(feat["_pit_excluded_engines"])

        # 檢驗維度映射中宣告的所有底層引擎皆被健康追蹤器記錄
        recorded = set(bus.health.succeeded_engines()) | set(bus.health.failed_engines())
        for dim, (engines, _) in OmniIntelligenceCIOBrain.DIM_ENGINE_MAP.items():
            for eng in engines:
                self.assertIn(
                    eng,
                    recorded,
                    f"維度 {dim} 所依賴之底層引擎 {eng} 未在 OmniFeatureBus 中進行執行記錄！"
                )

    def test_tier_disjoint_categories(self):
        """驗證四大時態層級之模組集合互相獨立、互不重疊 (Disjoint Sets)"""
        t1 = set(MODULE_TIER_MAPPING[ModuleTier.LIVE_ORCHESTRATOR])
        t2 = set(MODULE_TIER_MAPPING[ModuleTier.LIVE_EXECUTION_AND_RISK])
        t3 = set(MODULE_TIER_MAPPING[ModuleTier.LIVE_DATA_AND_INFRA])
        t4 = set(MODULE_TIER_MAPPING[ModuleTier.SHADOW_AND_AUXILIARY])

        self.assertEqual(len(t1 & t2), 0, f"Tier 1 與 Tier 2 重疊: {t1 & t2}")
        self.assertEqual(len(t1 & t3), 0, f"Tier 1 與 Tier 3 重疊: {t1 & t3}")
        self.assertEqual(len(t1 & t4), 0, f"Tier 1 與 Tier 4 重疊: {t1 & t4}")
        self.assertEqual(len(t2 & t3), 0, f"Tier 2 與 Tier 3 重疊: {t2 & t3}")
        self.assertEqual(len(t2 & t4), 0, f"Tier 2 與 Tier 4 重疊: {t2 & t4}")
        self.assertEqual(len(t3 & t4), 0, f"Tier 3 與 Tier 4 重疊: {t3 & t4}")


if __name__ == "__main__":
    unittest.main()

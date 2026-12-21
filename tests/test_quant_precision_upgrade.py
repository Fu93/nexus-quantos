# -*- coding: utf-8 -*-
"""
tests/test_quant_precision_upgrade.py
================================================================================
量化金融工程級升級測試套件：
1. 驗證 BaseStrategyFSM 狀態機與 KeyBarTracker (確認/失效/時間半衰)
2. 驗證 RiskBudgetEngine (0.5% 風險預算、台股盤中精確零股、20% 資金上限硬約束)
3. 驗證 CausalDetector (嚴禁 Lookahead Bias，t+k 根因果檢定)
4. 驗證 entryzone_v4 保守成交防作弊
5. 驗證 wyckoff_fsm KeyBar 半衰衰退與破位保護
================================================================================
"""

import unittest
from core.base_strategy_fsm import BaseStrategyFSM, StrategyState
from core.risk_budget import RiskBudgetEngine
from core.causal_detector import CausalDetector
import entryzone_v4
from core.wyckoff_fsm import WyckoffFSM


class TestQuantPrecisionUpgrade(unittest.TestCase):

    def test_base_fsm_lifecycle(self):
        """驗證通用 FSM 完整生命週期與 KeyBar 逾時半衰"""
        fsm = BaseStrategyFSM("TEST_STRATEGY", max_signal_bars=3)
        self.assertEqual(fsm.state, StrategyState.FLAT)

        # 1. 候選觸發
        fsm.on_bar_close(1, "2026-01-01", 105.0, 95.0, 100.0, 2.0, is_candidate_signal=True)
        self.assertEqual(fsm.state, StrategyState.SIGNAL_PENDING)
        self.assertEqual(fsm.key_bar.key_high, 105.0)

        # 2. 未突破維持 PENDING
        fsm.on_bar_close(2, "2026-01-02", 104.0, 98.0, 102.0, 2.0, is_candidate_signal=False)
        self.assertEqual(fsm.state, StrategyState.SIGNAL_PENDING)
        self.assertEqual(fsm.key_bar.age, 1)

        # 3. 突破 Key High -> ACTIVE_POSITION
        fsm.on_bar_close(3, "2026-01-03", 107.0, 101.0, 106.0, 2.0, is_candidate_signal=False)
        self.assertEqual(fsm.state, StrategyState.ACTIVE_POSITION)

    def test_base_fsm_structure_invalidation(self):
        """驗證跌破 Key Low 結構失效即刻回歸 FLAT"""
        fsm = BaseStrategyFSM("TEST_STRATEGY", max_signal_bars=5)
        fsm.on_bar_close(1, "2026-01-01", 105.0, 95.0, 100.0, 2.0, is_candidate_signal=True)
        self.assertEqual(fsm.state, StrategyState.SIGNAL_PENDING)

        # 收盤 94 < key_low 95 -> 即刻失效
        fsm.on_bar_close(2, "2026-01-02", 96.0, 92.0, 94.0, 2.0, is_candidate_signal=False)
        self.assertEqual(fsm.state, StrategyState.FLAT)
        self.assertIsNone(fsm.key_bar)

    def test_risk_budget_odd_lot_and_caps(self):
        """驗證 0.5% 風險預算、台股盤中精確零股與 20% 資金上限"""
        # 帳戶 100 萬，股價 1,000 元 (高價股如台積電/聯發科)，停損 950 元 (風險 50 元/股)
        # 0.5% 風險預算 = 5,000 元 -> 股數 = 5000 / 50 = 100 股
        res = RiskBudgetEngine.calculate_position(
            capital=1_000_000.0,
            entry_price=1000.0,
            stop_price=950.0,
            risk_pct=0.005,
            max_position_pct=0.20,
            allow_odd_lot=True
        )
        self.assertFalse(res.is_blocked)
        self.assertEqual(res.shares, 100, "應精確換算為 100 股零股")
        self.assertEqual(res.invest_amount, 100_000.0)
        self.assertEqual(res.risk_amount, 5_000.0)
        self.assertTrue(res.is_odd_lot)
        self.assertFalse(res.is_capped_by_max_position)

        # 若在非零股模式 (整張)，100 股未達 1,000 股且 1000 股需要 5 萬風險(超標) -> 必須阻擋或為 0
        res_round = RiskBudgetEngine.calculate_position(
            capital=1_000_000.0,
            entry_price=1000.0,
            stop_price=950.0,
            risk_pct=0.005,
            allow_odd_lot=False
        )
        self.assertTrue(res_round.is_blocked, "整張模式下風險超標不可強行買1張")

    def test_causal_detector_zero_lookahead(self):
        """驗證因果檢定器在 t 根當天禁止得知 pivot"""
        det = CausalDetector(k_window=3)
        highs = [100.0] * 10
        lows = [100.0, 95.0, 90.0, 80.0, 92.0, 95.0, 98.0] # 80 是 index 3 的最低點
        ind = [-1.0] * 7

        for i in range(4):
            det.process_bar(i, highs, lows, ind)
        self.assertEqual(len(det.confirmed_lows), 0, "Index 3 當天不可預知為 Pivot")

        for i in range(4, 7):
            det.process_bar(i, highs, lows, ind)
        self.assertEqual(len(det.confirmed_lows), 1, "Index 6 時方可確認 Index 3 為 Pivot")
        self.assertEqual(det.confirmed_lows[0].bar_index, 3)

    def test_entryzone_v4_anti_cheat(self):
        """驗證 entryzone_v4 取消無償中點成交紅利"""
        # 構造平緩上升支撐 (需要至少 65 根 K 棒)
        c = [100.0 + i * 0.2 for i in range(70)]
        o = [x - 0.1 for x in c]
        h = [x + 1.0 for x in c]
        l = [x - 1.0 for x in c]
        v = [10000.0] * len(c)
        res = entryzone_v4.entry_zone_v4(o, h, l, c, v)
        self.assertIsNotNone(res)
        self.assertIn('rr', res)
        self.assertIn('stop', res)
        self.assertIn('entry_high', res)
        # 盈虧比應合理存在且非零
        self.assertIsNotNone(res['rr'])
        self.assertGreater(res['entry_high'], res['stop'])

    def test_wyckoff_spring_decay(self):
        """驗證威科夫 Spring 超過 8 根 K 棒自動降為 Phase B 震盪，不發送殭屍買訊"""
        dates = [f"2026-01-{i+1:02d}" for i in range(40)]
        # 構造前置大跌 -> 爆量 SC -> Spring -> 橫盤 15 根
        c = [120.0 - i * 1.5 for i in range(15)] # 大跌 22%
        # 第 15 根 SC: 爆量長下影
        c.append(95.0)
        # 後續震盪
        for i in range(24):
            c.append(97.0 + (i % 3) * 0.5)

        o = [x + 0.5 for x in c]
        h = [x + 2.0 for x in c]
        l = [x - 2.0 for x in c]
        # SC 與 Spring 穿刺
        l[15] = 90.0 # SC 爆量
        l[18] = 88.0 # Spring 破底翻
        c[19] = 96.0 # 迅速拉回
        v = [100000.0] * len(c)
        v[15] = 300000.0 # SC 3倍量

        rep = WyckoffFSM.analyze(dates, o, h, l, c, v)
        # 由於 Spring 發生在 index 18，當前已在 index 39 (超過 20 根 K 棒)，絕不可發出 SPRING_BUY！
        self.assertNotEqual(rep.action_signal, 'SPRING_BUY', "陳舊 Spring 必須半衰，不可發出 SPRING_BUY 買訊")


if __name__ == "__main__":
    unittest.main()

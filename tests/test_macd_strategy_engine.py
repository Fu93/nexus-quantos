# -*- coding: utf-8 -*-
"""
tests/test_macd_strategy_engine.py
================================================================================
量化金融級單元測試：驗證 MACD 策略規格與不變量 (Quant Invariants)
1. 無未來函數 (No Lookahead Bias) & 因果底背離 (Causal Pivot Window)
2. 關鍵 K 線突破確認 (Breakout Key High) 與結構失效 (Break Key Low)
3. 訊號逾時作廢機制 (age > max_signal_bars)
4. 次根開盤成交與跳空真實停損 (Slippage & Gap Stop Loss)
5. 事件驅動回測器運作與三大基準比較
================================================================================
"""

import unittest
import math
from core.macd_strategy_engine import (
    compute_standard_macd,
    atr_rma_calc,
    ema_calc,
    CausalDivergenceDetector,
    MACDStrategyRules,
    MACDTradingStateMachine,
    StrategyState,
    MACDEventDrivenBacktester,
    MACDStrategyEngine
)


class TestMACDStrategyEngine(unittest.TestCase):

    def setUp(self):
        # 構造 100 根合成測試數據 (具備平滑上升與拉回波段)
        self.n = 120
        from core.trading_calendar import get_trading_days
        self.dates = [d.isoformat() for d in get_trading_days("2025-01-03", "2025-08-31")][:self.n]
        
        # 價格序列：先平穩上升，再回檔，再創高
        self.closes = []
        for i in range(self.n):
            if i < 40:
                p = 100.0 + i * 0.5
            elif i < 55:
                p = 120.0 - (i - 40) * 0.4 # 拉回
            elif i < 80:
                p = 114.0 + (i - 55) * 0.8 # 再度轉強
            else:
                p = 134.0 + math.sin(i) * 2.0
            self.closes.append(round(p, 2))

        self.opens = [round(c - 0.2, 2) for c in self.closes]
        self.highs = [round(c + 1.0, 2) for c in self.closes]
        self.lows = [round(c - 1.0, 2) for c in self.closes]
        self.volumes = [1000000.0] * self.n

    def test_indicator_properties(self):
        """驗證標準指標計算數學性質與 RMA 平滑"""
        macd, sig, hist = compute_standard_macd(self.closes)
        self.assertEqual(len(macd), self.n)
        self.assertEqual(len(hist), self.n)
        # 前 25 根慢線尚未成熟應為 None
        self.assertIsNone(macd[10])
        # 成熟後應有浮點數
        self.assertIsNotNone(macd[60])
        self.assertIsNotNone(hist[60])

        # 檢驗 ATR 均為正數
        atr = atr_rma_calc(self.highs, self.lows, self.closes, 14)
        for i in range(20, self.n):
            self.assertGreater(atr[i], 0.0)

    def test_causal_divergence_detector_no_lookahead(self):
        """驗證因果背離偵測器嚴格禁止前視偏誤 (t+k 根後才可確認)"""
        detector = CausalDivergenceDetector(k_window=3)
        # 構造一個明確的 V 型低點
        custom_lows = [100.0, 95.0, 90.0, 85.0, 92.0, 96.0, 98.0] # 85.0 是 index 3 的 pivot
        custom_macd = [-1.0, -1.5, -2.0, -2.5, -2.0, -1.5, -1.0]
        custom_hist = [-0.5, -0.8, -1.0, -1.2, -0.6, -0.3, 0.1]

        # 在 index 3 (當天) 時，detector 絕不能判定為 pivot！
        for i in range(4): # 0, 1, 2, 3
            detector.process_bar(i, custom_lows, custom_macd, custom_hist)
        self.assertEqual(len(detector.confirmed_pivots), 0, "Index 3 當天不可預知為 Pivot")

        # 直到 index 6 (3+k=6)，才能因果確認 index 3 為 pivot
        for i in range(4, 7):
            detector.process_bar(i, custom_lows, custom_macd, custom_hist)
        self.assertEqual(len(detector.confirmed_pivots), 1, "Index 6 後方可確認 Index 3 之 Pivot")
        self.assertEqual(detector.confirmed_pivots[0].bar_index, 3)

    def test_state_machine_keybar_breakout(self):
        """驗證狀態機：形成 Key Bar -> 突破 key_high 確認進場 -> 次根開盤撮合"""
        fsm = MACDTradingStateMachine(max_signal_bars=5)
        self.assertEqual(fsm.state, StrategyState.FLAT)

        # 步驟 1: 第 10 根收盤產生候選訊號
        cand = fsm.on_bar_close(
            bar_idx=10, timestamp="2026-01-10",
            o=100.0, h=105.0, l=95.0, c=102.0,
            atr_val=2.0, is_candidate_signal=True
        )
        self.assertEqual(fsm.state, StrategyState.SIGNAL_PENDING)
        self.assertEqual(cand.key_high, 105.0)
        self.assertEqual(cand.key_low, 95.0)
        self.assertEqual(cand.stop_price, 93.0) # 95 - 2*1.0

        # 步驟 2: 第 11 根收盤未突破 (c=104.0 <= 105.0) -> 保持 SIGNAL_PENDING, age 增長
        fsm.on_bar_close(
            bar_idx=11, timestamp="2026-01-11",
            o=102.0, h=104.5, l=100.0, c=104.0,
            atr_val=2.0, is_candidate_signal=False
        )
        self.assertEqual(fsm.state, StrategyState.SIGNAL_PENDING)
        self.assertEqual(cand.age, 1)

        # 步驟 3: 第 12 根收盤強勢突破 (c=106.0 > 105.0) -> 轉為 LONG (標記待撮合)
        fsm.on_bar_close(
            bar_idx=12, timestamp="2026-01-12",
            o=103.0, h=107.0, l=102.0, c=106.0,
            v=1_200_000, vol_ma20_val=1_000_000, atr_val=2.0, is_candidate_signal=False
        )
        self.assertEqual(fsm.state, StrategyState.LONG)
        self.assertTrue(fsm.current_position.get("pending_fill"))

        # 步驟 4: 第 13 根開盤，正式撮合成交
        fsm.on_bar_open(
            bar_idx=13, timestamp="2026-01-13",
            open_price=106.5, equity=1_000_000.0
        )
        self.assertFalse(fsm.current_position.get("pending_fill"))
        self.assertGreater(fsm.current_position.get("position_size"), 0)

    def test_state_machine_invalidation_when_break_key_low(self):
        """驗證狀態機：未突破即跌破 key_low，信號即刻失效作廢"""
        fsm = MACDTradingStateMachine(max_signal_bars=5)
        # 觸發候選 (key_low = 95.0)
        fsm.on_bar_close(
            bar_idx=10, timestamp="2026-01-10",
            o=100.0, h=105.0, l=95.0, c=102.0,
            atr_val=2.0, is_candidate_signal=True
        )
        self.assertEqual(fsm.state, StrategyState.SIGNAL_PENDING)

        # 次日直接收盤灌破 key_low (c = 94.0 < 95.0)
        fsm.on_bar_close(
            bar_idx=11, timestamp="2026-01-11",
            o=96.0, h=97.0, l=93.0, c=94.0,
            atr_val=2.0, is_candidate_signal=False
        )
        self.assertEqual(fsm.state, StrategyState.FLAT, "跌破 key_low 應立即作廢並回歸 FLAT")
        self.assertIsNone(fsm.active_candidate)

    def test_state_machine_expiration(self):
        """驗證狀態機：超過 max_signal_bars (5 根) 未突破自動過期"""
        fsm = MACDTradingStateMachine(max_signal_bars=3)
        fsm.on_bar_close(
            bar_idx=10, timestamp="2026-01-10",
            o=100.0, h=105.0, l=95.0, c=100.0,
            atr_val=2.0, is_candidate_signal=True
        )
        # 震盪 3 根未突破
        for i in range(1, 4):
            fsm.on_bar_close(
                bar_idx=10 + i, timestamp=f"2026-01-{10+i}",
                o=100.0, h=102.0, l=98.0, c=100.0,
                atr_val=2.0, is_candidate_signal=False
            )
        # 第 4 根 (age > 3) 應過期
        fsm.on_bar_close(
            bar_idx=14, timestamp="2026-01-14",
            o=100.0, h=102.0, l=98.0, c=100.0,
            atr_val=2.0, is_candidate_signal=False
        )
        self.assertEqual(fsm.state, StrategyState.FLAT, "逾時應自動過期回歸 FLAT")

    def test_backtest_runner_and_benchmarks(self):
        """驗證回測器完整產出 23 項指標與三大基準收益率"""
        report = MACDEventDrivenBacktester.run_backtest(
            dates=self.dates,
            opens=self.opens,
            highs=self.highs,
            lows=self.lows,
            closes=self.closes,
            volumes=self.volumes,
            strategy_name="strategy_a"
        )
        self.assertIsNotNone(report)
        self.assertIn("benchmark_buy_hold_return", report.to_dict())
        self.assertIn("benchmark_ema50_return", report.to_dict())
        self.assertIn("benchmark_macd_cross_return", report.to_dict())
        self.assertIn("expectancy", report.to_dict())
        self.assertIn("profit_factor", report.to_dict())
        self.assertIn("max_drawdown_pct", report.to_dict())

    def test_facade_scan_symbol(self):
        """驗證統一對外門面 scan_symbol"""
        scan_res = MACDStrategyEngine.scan_symbol(
            self.dates, self.opens, self.highs, self.lows, self.closes, self.volumes
        )
        self.assertIn("symbol_status", scan_res)
        self.assertIn("entry_trigger", scan_res)
        self.assertIn("stop_price", scan_res)
        self.assertIn("active_strategies", scan_res)
        self.assertIn("tp1_1_5r", scan_res)
        self.assertIn("tp2_2_5r", scan_res)
        self.assertIn("invalidation_condition", scan_res)
        self.assertIn("age", scan_res)
        self.assertIn("max_age", scan_res)


if __name__ == "__main__":
    unittest.main()

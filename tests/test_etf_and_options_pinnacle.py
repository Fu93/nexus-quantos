# -*- coding: utf-8 -*-
"""
tests/test_etf_and_options_pinnacle.py
========================================================================================
單元與不變量測試：千億高股息 ETF 換股預測引擎與台指週選擇權 Max Pain 釘盤引力引擎
========================================================================================
守護金融不變量：
1. ETF 權重調整與被動買賣張數嚴格守恆 (Delta Shares 符號與規模)。
2. TAIFEX SOQ 301 點採樣平均、整數化與 .5 向上進位法規不變量。
3. Max Pain 凸性損失函數最小化驗證。
4. 造市商 Long Gamma 阻尼釘盤 (負反饋) vs Short Gamma 軋空 (正反饋)。
5. Put/Call Ratio 極值偏度信號。
"""

import math
import pytest
from core.tw_etf_rebalance_engine import TaiwanETFRebalanceEngine
from core.taifex_weekly_options_engine import (
    TXOContractOI,
    TAIFEXSOQSimulator,
    DynamicMaxPainSolver,
    PinRiskAndGammaGravity,
    PutCallRatioAnalyzer
)


class TestTaiwanETFRebalanceEngine:
    """高股息 ETF 指數編製與換股衝擊測試"""

    def test_etf_profiles_and_schedule(self):
        schedules = TaiwanETFRebalanceEngine.get_upcoming_rebalance_schedule("2026-04-01")
        assert len(schedules) >= 4
        # 驗證 5 月與 6 月即將審核
        codes = [s["etf_code"] for s in schedules]
        assert "00878" in codes
        assert "00919" in codes
        assert "0056" in codes
        assert "00940" in codes

    def test_00878_dividend_score(self):
        # 00878 公式: 0.25 * 近1年 + 0.75 * 近3年
        score = TaiwanETFRebalanceEngine.calculate_00878_dividend_score(
            yield_trailing_12m=8.0, yield_avg_3y=6.0
        )
        expected = 0.25 * 8.0 + 0.75 * 6.0  # 2.0 + 4.5 = 6.5
        assert math.isclose(score, expected, rel_tol=1e-5)

    def test_00919_december_estimated_dividend_yield(self):
        # 00919 12月公式: 基準殖利率 * (1 + 前三季累計 EPS 年增率)
        est = TaiwanETFRebalanceEngine.calculate_00919_december_estimated_yield(
            last_year_dividend=3.5,
            nov_cutoff_price=50.0,
            eps_q1_q3_current_year=3.0,
            eps_q1_q3_prior_year=2.5
        )
        # base_yield = 3.5 / 50 = 0.07 (7%)
        # growth = (3.0 - 2.5) / 2.5 = 0.20 (20%)
        # est_yield = 7% * 1.2 = 8.4%
        assert math.isclose(est["base_yield_pct"], 7.0, rel_tol=1e-4)
        assert math.isclose(est["eps_growth_pct"], 20.0, rel_tol=1e-4)
        assert math.isclose(est["estimated_yield_pct"], 8.4, rel_tol=1e-4)

    def test_passive_flow_impact_buy(self):
        # 00878 AUM 3,200 億，新增 3% 權重於 1,000 元個股，日均量 5,000 張
        impact = TaiwanETFRebalanceEngine.estimate_passive_flow_impact(
            etf_code="00878",
            symbol="2330",
            current_weight_pct=0.0,
            target_weight_pct=3.0,
            stock_price=1000.0,
            adv_20d_shares=5_000_000.0
        )
        # passive_notional = 3200億 * 0.03 = 96 億
        # delta_shares = 96億 / 1000 = 9,600,000 股 = 9,600 張
        assert math.isclose(impact["passive_notional_ntd"], 9_600_000_000.0, rel_tol=1e-3)
        assert math.isclose(impact["delta_shares"], 9_600_000.0, rel_tol=1e-3)
        assert math.isclose(impact["delta_lots"], 9600.0, rel_tol=1e-3)
        assert impact["impact_ratio_adv_days"] == 1.92
        assert impact["signal"] == "MODERATE_BUY_FLOW"

    def test_passive_flow_impact_strong_front_run(self):
        # 若需要買入 4 倍 ADV
        impact = TaiwanETFRebalanceEngine.estimate_passive_flow_impact(
            etf_code="0056",
            symbol="2603",
            current_weight_pct=0.0,
            target_weight_pct=5.0,
            stock_price=200.0,
            adv_20d_shares=10_000_000.0  # 1萬張
        )
        # AUM 3500億 * 0.05 = 175億 / 200 = 8,750萬股 = 87,500張 (佔 ADV 8.75天)
        assert impact["impact_ratio_adv_days"] >= 3.0
        assert impact["signal"] == "STRONG_FRONT_RUN_BUY"


class TestTAIFEXWeeklyOptionsEngine:
    """台指週選擇權與 SOQ 結算引擎測試"""

    def test_soq_rounding_rule_half_up(self):
        # 證交所/期交所法定四捨五入 .5 向上進位
        assert TAIFEXSOQSimulator._round_half_up(23000.4) == 23000
        assert TAIFEXSOQSimulator._round_half_up(23000.5) == 23001
        assert TAIFEXSOQSimulator._round_half_up(23000.6) == 23001

    def test_soq_simulator_points(self):
        sim = TAIFEXSOQSimulator()
        # 模擬注入 100 點
        for i in range(100):
            sim.push_tick(23000.0 + (i % 5))
        assert sim.current_count == 100
        pred = sim.predict_soq(current_spot=23002.0)
        assert pred["sampled_count"] == 100
        assert pred["remaining_count"] == 201
        assert 22995 <= pred["predicted_final_soq"] <= 23005

    def test_max_pain_solver(self):
        # 建立履約價 22800 ~ 23200
        contracts = [
            TXOContractOI(strike=22800.0, call_oi=1000, put_oi=10000),
            TXOContractOI(strike=22900.0, call_oi=2000, put_oi=7000),
            TXOContractOI(strike=23000.0, call_oi=6000, put_oi=5000),
            TXOContractOI(strike=23100.0, call_oi=9000, put_oi=2000),
            TXOContractOI(strike=23200.0, call_oi=15000, put_oi=500),
        ]
        res = DynamicMaxPainSolver.calculate_max_pain(contracts)
        # 最痛履約價應當在莊家總賠付最小處
        assert res["max_pain_strike"] == 23000.0
        assert res["minimum_loss_ntd"] < res["loss_curve"][0]["total_loss_ntd"]
        assert res["minimum_loss_ntd"] < res["loss_curve"][-1]["total_loss_ntd"]

    def test_pinning_force_long_gamma(self):
        # 造市商 Long Gamma (+1): 當指數向上震盪 (+50 點)，造市商必須賣出期貨避險 (負反饋阻尼釘盤)
        pin = PinRiskAndGammaGravity.evaluate_pinning_force(
            spot=23000.0,
            pin_strike=23000.0,
            tau_years=0.001,  # 結算當日
            dealer_gamma_sign=1,
            open_contracts=10000,
            price_shock=50.0
        )
        assert pin["atm_gamma"] > 0
        assert pin["tx_hedge_contracts"] < 0  # 產生賣單阻尼
        assert pin["mechanism"] == "PINNING_ATTRACTION"

    def test_pinning_force_short_gamma_squeeze(self):
        # 造市商 Short Gamma (-1): 當指數向上突破 (+50 點)，造市商被迫追買期貨 (正反饋軋空)
        squeeze = PinRiskAndGammaGravity.evaluate_pinning_force(
            spot=23000.0,
            pin_strike=23000.0,
            tau_years=0.001,
            dealer_gamma_sign=-1,
            open_contracts=10000,
            price_shock=50.0
        )
        assert squeeze["tx_hedge_contracts"] > 0  # 被迫追高買單
        assert squeeze["mechanism"] == "GAMMA_SQUEEZE_EXPLOSION"

    def test_pcr_regime_sentiment(self):
        # 散戶極度恐慌 (< 80%): 反向買點
        panic = PutCallRatioAnalyzer.evaluate_pcr_regime(put_oi_total=7000, call_oi_total=10000)
        assert panic["regime"] == "EXTREME_FEAR_PANIC_BUY"
        assert panic["contrarian_signal"] == 1

        # 過熱 (> 140%): 反向空點
        greed = PutCallRatioAnalyzer.evaluate_pcr_regime(put_oi_total=15000, call_oi_total=10000)
        assert greed["regime"] == "EXTREME_GREED_TOPPING_RISK"
        assert greed["contrarian_signal"] == -1

        # 中性健康
        norm = PutCallRatioAnalyzer.evaluate_pcr_regime(put_oi_total=11000, call_oi_total=10000)
        assert norm["regime"] == "NORMAL_BALANCED"
        assert norm["contrarian_signal"] == 0

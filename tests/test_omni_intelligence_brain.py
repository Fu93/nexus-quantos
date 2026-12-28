# -*- coding: utf-8 -*-
"""
tests/test_omni_intelligence_brain.py
========================================================================================
單元與金融不變量測試：六維全景情報神經網絡與動態市場體制感知總裁大腦
(OmniIntelligenceCIOBrain & Hexagonal Intelligence Network)
========================================================================================
驗證重點：
1. 5 大極端市場體制 (拉積盤, 融券大軋空, 處置股狂歡, 系統性崩盤, 牛市強擴張) 自動感知與動態權重分布。
2. 完美風暴打分 (Perfect Storm Score, PSS) 與三大共振乘數非線性激發。
3. 嚴格一票否決守護 (VPIN > 0.38 毒性斷路、二次處置流動性黑洞、DI_30 >= 0.60 巨量倒貨假突破)。
4. Löwdin 對稱正交化方差守恆與零共線性證明。
5. 智慧資產載體路由 (SSF vs 現貨整張 vs 盤中零股) 決策。
"""

import math
import pytest
import numpy as np
from core.omni_intelligence_brain import (
    LowdinSymmetricOrthogonalizer,
    OmniIntelligenceCIOBrain,
    OmniIntelligenceReport
)


class TestLowdinSymmetricOrthogonalizer:
    """Löwdin 對稱正交化數學特性測試"""

    def test_lowdin_orthogonalization_properties(self):
        # 構造高共線性矩陣 (N=50, K=6)
        np.random.seed(42)
        N, K = 50, 6
        f1 = np.random.randn(N)
        f2 = f1 * 0.95 + np.random.randn(N) * 0.1  # 極高相關
        f3 = np.random.randn(N)
        f4 = np.random.randn(N)
        f5 = np.random.randn(N)
        f6 = np.random.randn(N)
        raw_mat = np.column_stack([f1, f2, f3, f4, f5, f6])

        ortho_mat = LowdinSymmetricOrthogonalizer.orthogonalize(raw_mat)
        corr_ortho = np.dot(ortho_mat.T, ortho_mat) / float(N)

        # 1. 對角線方差守恆 (所有因子標準差 = 1.0)
        assert np.allclose(np.diag(corr_ortho), np.ones(K), atol=1e-2)
        # 2. 非對角線協方差清零 (消除共線性)
        off_diag = corr_ortho - np.diag(np.diag(corr_ortho))
        assert np.max(np.abs(off_diag)) < 0.05


class TestOmniIntelligenceCIOBrain:
    """總裁情報大腦業務與金融不變量測試"""

    def test_regime_detection_tsmc_camouflage(self):
        # 台積電大漲 1.8%，但全市場漲跌比 ADR 僅 28% -> 判定拉積盤
        reg = OmniIntelligenceCIOBrain.detect_market_regime(
            taiex_change_pct=0.3,
            adr_breadth_pct=28.0,
            tsmc_change_pct=1.8,
            market_margin_maintenance_ratio=165.0
        )
        assert reg["regime"] == "TSMC_CAMOUFLAGE"
        assert reg["weights"]["dim3_whale_forensics"] == 0.30  # 分點主力權重提升
        assert reg["risk_multiplier"] == 0.50

    def test_regime_detection_systemic_meltdown(self):
        # 全市場融資維持率跌破 135% -> 系統性崩盤，部位乘數歸零熔斷
        reg = OmniIntelligenceCIOBrain.detect_market_regime(
            taiex_change_pct=-2.8,
            adr_breadth_pct=15.0,
            tsmc_change_pct=-3.0,
            market_margin_maintenance_ratio=132.0
        )
        assert reg["regime"] == "SYSTEMIC_MELTDOWN"
        assert reg["risk_multiplier"] == 0.0  # 硬性熔斷歸零
        assert reg["weights"]["dim4_credit_margin_squeeze"] == 0.45

    def test_perfect_storm_triple_resonance(self):
        # 完美風暴情境：月營收新高 + 地緣分點吃貨 + 融券軋空 + 00878換股買盤 + OFI大單
        raw_data = {
            "ofi_normalized": 0.70,
            "vpin_toxicity": 0.15,
            "disposition_tier": 0,
            "unfreeze_dump_index": 0.10,
            "is_geo_accumulating": True,
            "is_syndicate_pumping": True,
            "tdcc_whale_change_pct": 0.85,
            "mmr_status": "MMR_HEALTHY",
            "true_squeeze_index": 85.0,
            "cb_near_130_target": True,
            "etf_passive_flow_days": 4.5,
            "revenue_mom_yoy_high": True,
            "wyckoff_spring": True,
            "macd_golden_cross": True,
            "has_ssf": True
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2330",
            current_price=1050.0,
            raw_dim_data=raw_data, market_regime_override="BULL_EXPANSION"
        )

        assert report.perfect_storm_score >= 85.0
        assert report.strategic_action == "ALPHA_CONVICTION_BUY"
        assert report.carrier_recommendation == "SSF"  # 享有 0.002% 稅率
        assert not report.is_hard_veto_triggered
        assert report.dimension_scores["dim4_credit_margin_squeeze"] == 90.0
        # 驗證共振乘數已啟動
        assert len(report.resonance_boosters) >= 2
        assert report.target_position_pct > 0.10
        for band in ("LIQUIDATION_CASCADE", "MARGIN_CALL_WARNING", "INVALID"):
            blocked = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
                "2330", 1050., {**raw_data, "mmr_status": band}, "BULL_EXPANSION",
            )
            assert blocked.strategic_action == "AVOID_HOLD"
            assert blocked.is_hard_veto_triggered and blocked.target_position_pct == 0
            assert blocked.tactical_operations["direct_attack"]["target_position_pct"] == 0
            assert "GEO_SQUEEZE_RESONANCE_BOOST" not in blocked.resonance_boosters
            assert "pairs_arbitrage" not in blocked.tactical_operations

    def test_hard_veto_vpin_toxic_flow(self):
        # 就算其他指標良好，但若 VPIN 毒性高達 0.45 -> 一票否決禁止做多！
        raw_data = {
            "ofi_normalized": 0.20,
            "vpin_toxicity": 0.45,  # 致命毒性
            "is_geo_accumulating": True,
            "revenue_mom_yoy_high": True
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2330",
            current_price=1000.0,
            raw_dim_data=raw_data
        )

        assert report.is_hard_veto_triggered is True
        assert report.strategic_action == "AVOID_HOLD"
        assert report.target_position_pct == 0.0
        assert any("VPIN 風險門檻" in r and "0.45" in r for r in report.veto_reasons)

    def test_hard_veto_disposal_tier_2_liquidity_freeze(self):
        # 二次處置 20 分盤撮合 -> 一票否決
        raw_data = {
            "disposition_tier": 2,
            "revenue_mom_yoy_high": True
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="3035",
            current_price=250.0,
            raw_dim_data=raw_data
        )
        assert report.is_hard_veto_triggered is True
        assert report.strategic_action == "AVOID_HOLD"
        assert any("二次處置" in r for r in report.veto_reasons)

    def test_dim6_pattern_recognition_integration(self):
        # 測試大一統形態學（如 Minervini VCP 突破）納入 Dim 6 打分與判詞
        raw_data = {
            "pattern_name": "Minervini VCP",
            "pattern_quality": 88.0,
            "pattern_confirmed": True,
            "ttm_squeeze_fired": True,
            "wyckoff_spring": False
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2382",
            current_price=310.0,
            raw_dim_data=raw_data
        )
        assert report.dimension_scores["dim6_fundamental_auction"] >= 70.0
        assert any("Minervini VCP·形態質量 88分 突破確立" in v for v in report.key_verdicts)
        assert any("TTM Squeeze" in v for v in report.key_verdicts)

    def test_technical_trifecta_resonance_booster(self):
        # 測試技術分析三大體系三位一體共振乘數 (形態 + 威科夫 + MACD)
        raw_data = {
            "pattern_name": "Cup with Handle 杯柄突破",
            "pattern_quality": 82.0,
            "pattern_confirmed": True,
            "wyckoff_spring": True,
            "macd_golden_cross": True,
            "has_ssf": True
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2603",
            current_price=215.0,
            raw_dim_data=raw_data
        )
        assert "TECHNICAL_TRIFECTA_BOOST" in report.resonance_boosters
        assert report.resonance_boosters["TECHNICAL_TRIFECTA_BOOST"] == 1.20
        assert any("形態、Spring 與 MACD" in v for v in report.key_verdicts)

    def test_institutional_alpha_convexity_booster(self):
        # 測試法人全景共振 (AVWAP主力成本突破 + 預期差 BIG_BEAT + 營收新高)
        # 2026-10-19: 共振乘數只放大「高於中性 50 的信念邊際」，不再放大 5 個
        # 缺席維度的中性基準。此案例補上真實的多維輸入（主力、融資、CB），
        # 讓「法人全景共振」出現在一個本來就該是買進的多維情境，而非單靠
        # 一個維度乘上乘數就翻成 TACTICAL_BUY。
        raw_data = {
            "avwap_breakout": True,
            "analyst_surprise": "BIG_BEAT",
            "analyst_upside_pct": 28.5,
            "revenue_mom_yoy_high": True,
            "theme_name": "CoWoS 先進封裝",
            "peer_code": "2330",
            "has_ssf": True,
            "is_geo_accumulating": True,
            "mmr_status": "MMR_HEALTHY",
            "cb_near_130_target": True,
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="3661",
            current_price=2850.0,
            raw_dim_data=raw_data, market_regime_override="BULL_EXPANSION"
        )
        assert "INSTITUTIONAL_ALPHA_CONVEXITY_BOOST" in report.resonance_boosters
        assert report.resonance_boosters["INSTITUTIONAL_ALPHA_CONVEXITY_BOOST"] == 1.25
        assert any("AVWAP" in v for v in report.key_verdicts)
        assert any("BIG_BEAT" in v for v in report.key_verdicts)
        assert any("CoWoS 先進封裝" in v for v in report.key_verdicts)
        # The original incomplete inputs score below the entry threshold.
        assert report.target_position_pct == 0
        assert "pairs_arbitrage" not in report.tactical_operations
        observed = dict(raw_data, ofi_normalized=.62, vpin_toxicity=.18, disposition_tier=0,
                        regulatory_status="NORMAL")
        eligible = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "3661", 2850., observed, "BULL_EXPANSION",
        )
        assert eligible.target_position_pct > 0
        assert eligible.tactical_operations["pairs_arbitrage"]["short_hedge_leg"] == "2330"

    def test_tactical_operations_macro_hedging_overlay(self):
        # 測試在系統性崩盤體制下，大腦自動輸出宏觀期貨對沖規劃
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2330",
            current_price=1050.0,
            raw_dim_data={},
            market_regime_override="SYSTEMIC_MELTDOWN"
        )
        assert "macro_hedging" in report.tactical_operations
        hedge_info = report.tactical_operations["macro_hedging"]
        assert hedge_info["status"] == "HEDGE_REQUIRED"
        assert hedge_info["hedge_ratio_h"] == 1.0
        assert "TAIFEX_TXF_MTX_SHORT" in hedge_info["recommended_instrument"]

    def test_darkhorse_volume_breakout_boost(self):
        # 測試黑馬出量起漲乘數 (黑馬評級 S + 形態確認 + OFI 買盤)
        raw_data = {
            "darkhorse_tier": "S",
            "pattern_name": "Minervini VCP",
            "pattern_quality": 85.0,
            "pattern_confirmed": True,
            "ofi_normalized": 0.45,
            "vpin_toxicity": 0.23,
            "volume_anchor_hold": True
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="3035",
            current_price=280.0,
            raw_dim_data=raw_data
        )
        assert "DARKHORSE_VOLUME_BREAKOUT_BOOST" in report.resonance_boosters
        assert report.resonance_boosters["DARKHORSE_VOLUME_BREAKOUT_BOOST"] == 1.20
        assert any("動能篩選評級為 S" in v for v in report.key_verdicts)
        assert any("成交量密集區參考價" in v for v in report.key_verdicts)

    def test_event_calendar_and_pe_band_valuation(self):
        # 測試法說會主力提前卡位 (PRE_EVENT_DRIFT) 與 PE 河流圖低估帶
        raw_data = {
            "event_status": "PRE_EVENT_DRIFT",
            "pe_band_position": 18.0,
            "dividend_yield": 6.8,
            "revenue_mom_yoy_high": True
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2454",
            current_price=1200.0,
            raw_dim_data=raw_data
        )
        assert report.dimension_scores["dim6_fundamental_auction"] >= 75.0
        assert any("法說會前觀察期" in v for v in report.key_verdicts)
        assert any("本益比落在歷史第 18 百分位" in v for v in report.key_verdicts)
        assert any("現金殖利率為 6.8%" in v for v in report.key_verdicts)

    def test_taifex_macro_oi_suppression(self):
        # 測試外資期交所大額淨空單超過 35,000 口時的 Dim 5 壓制
        raw_data = {
            "foreign_tx_net_oi": -42000,
            "macro_bias": "DEFENSIVE_HEDGE"
        }
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol="2330",
            current_price=1050.0,
            raw_dim_data=raw_data
        )
        assert report.dimension_scores["dim5_derivatives_etf_flow"] < 50.0
        assert any("外資期貨淨空單" in v for v in report.key_verdicts)



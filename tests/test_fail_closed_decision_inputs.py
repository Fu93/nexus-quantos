# -*- coding: utf-8 -*-
"""決策面 fail-closed 負向測試（2026-10-19 audit pass）。

每一個測試都釘住一項「不得以常數/中性值冒充真實輸入」的契約：
  1. ETF 被動流量不可用時 Dim5 不得 +20
  2. ADR 歷史樣本不足時不得輸出 11.5 / 3.2 或 EQUILIBRIUM_FAIR
  3. 除息點數不得有 35.0 隱含預設
  4. 跨市場 ADR 宣稱必須有真實 parity context
  5. ML 能力必須以可載入為準，不能只看模型檔存在
  6. 無資料維度不得以 50 分參與加權
  7. 缺期貨報價不得以現貨指數冒充 futures_price
"""
from __future__ import annotations

import pytest

from core.omni_intelligence_brain import OmniIntelligenceCIOBrain
from core.macro_arbitrage import MacroArbitrageEngine


def _brain_data(**overrides):
    base = {
        "ofi_normalized": 0.0,
        "vpin_toxicity": 0.20,
        "vpin_flow_direction": "",
        "disposition_tier": 0,
        "mmr_status": "MMR_SAFE",
        "cb_near_130": False,
        "etf_passive_flow_days": None,
        "foreign_tx_net_oi": None,
    }
    base.update(overrides)
    return base


class TestETFPassiveFlowNotFabricated:
    def test_unavailable_etf_flow_adds_no_points_and_no_buy_verdict(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, _brain_data(), market_regime_override="RANGE_CHOP"
        )
        assert rep.dimension_scores["dim5_derivatives_etf_flow"] == 50.0
        assert not any("被動買盤佔 ADV" in v for v in rep.key_verdicts)
        assert any("ETF 被動資金" in v for v in rep.key_verdicts)

    def test_verified_flow_still_scores(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, _brain_data(etf_passive_flow_days=4.0),
            market_regime_override="RANGE_CHOP",
        )
        assert rep.dimension_scores["dim5_derivatives_etf_flow"] == 70.0


class TestADRHistoricalBaseline:
    def test_small_sample_is_baseline_unavailable(self):
        res = MacroArbitrageEngine.calculate_adr_parity(
            2420.0, 420.22, 32.48, historical_premiums=[12.0, 13.0]
        )
        assert res.baseline_available is False
        assert res.sample_size == 2
        assert res.historical_mean_premium_pct is None
        assert res.historical_std_pct is None
        assert res.z_score is None
        assert res.signal == "BASELINE_UNAVAILABLE"

    def test_missing_sample_is_baseline_unavailable(self):
        res = MacroArbitrageEngine.calculate_adr_parity(2420.0, 420.22, 32.48)
        assert res.baseline_available is False
        assert res.signal == "BASELINE_UNAVAILABLE"
        assert res.historical_mean_premium_pct != 11.5

    def test_real_sample_is_computed(self):
        sample = [10.0, 12.0, 14.0, 16.0, 18.0, 10.0, 12.0, 14.0, 16.0, 18.0]
        res = MacroArbitrageEngine.calculate_adr_parity(
            2420.0, 420.22, 32.48, historical_premiums=sample
        )
        assert res.baseline_available is True
        assert res.sample_size == 10
        assert res.historical_mean_premium_pct == pytest.approx(14.0)
        assert res.z_score is not None


class TestDividendPoints:
    def test_no_dividend_estimate_means_no_adjusted_basis(self):
        res = MacroArbitrageEngine.calculate_txf_basis(46822.08, 46691.0)
        assert res.dividend_points is None
        assert res.dividend_points_source == "UNAVAILABLE"
        assert res.adjusted_basis is None
        assert res.net_basis is None
        # 不得把逆價差直接裁決成可套利
        assert res.arbitrage_action not in ("REVERSE_CASH_AND_CARRY", "CASH_AND_CARRY_ARBITRAGE")

    def test_explicit_dividend_estimate_is_labelled_caller(self):
        res = MacroArbitrageEngine.calculate_txf_basis(
            46822.08, 46691.0, expected_div_points=35.0
        )
        assert res.dividend_points == 35.0
        assert res.dividend_points_source == "CALLER"
        assert res.adjusted_basis == pytest.approx(-96.08, abs=0.01)


class TestCrossMarketADRClaim:
    def test_no_context_never_claims_active(self):
        for code in ("2330", "2303", "3711", "2454"):
            rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
                code, 100.0, _brain_data(), market_regime_override="RANGE_CHOP"
            )
            ctx = rep.tactical_operations.get("cross_market_adr") or {}
            assert ctx.get("status") != "ADR_ARBITRAGE_ACTIVE"

    def test_available_context_with_small_z_is_reference_only(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 100.0,
            _brain_data(adr_parity={
                "available": True, "adr_symbol": "TSM", "premium_pct": 12.7,
                "z_score": 0.4, "signal": "EQUILIBRIUM_FAIR",
                "baseline_available": True,
            }),
            market_regime_override="RANGE_CHOP",
        )
        assert rep.tactical_operations["cross_market_adr"]["status"] == "ADR_PARITY_REFERENCE"

    def test_available_context_with_extreme_z_is_active(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 100.0,
            _brain_data(adr_parity={
                "available": True, "adr_symbol": "TSM", "premium_pct": 22.0,
                "z_score": 2.4, "signal": "ADR_EXTREME_OVERVALUED",
                "baseline_available": True,
            }),
            market_regime_override="RANGE_CHOP",
        )
        assert rep.tactical_operations["cross_market_adr"]["status"] == "ADR_ARBITRAGE_ACTIVE"


class TestMLCapability:
    def test_missing_xgboost_is_reported_unavailable(self, monkeypatch):
        import taiwan_strategy.ml.alpha_model as am

        monkeypatch.setattr(am, "xgb", None)
        am._CAPABILITY_CACHE.update(key=None, result=None)
        cap = am.model_capability()
        assert cap["available"] is False
        assert "xgboost" in cap["status"].lower()

    def test_file_present_but_load_fails_is_not_loaded(self, monkeypatch, tmp_path):
        import taiwan_strategy.ml.alpha_model as am

        model = tmp_path / "alpha_xgboost_v1.json"
        model.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(am, "xgb", object())
        monkeypatch.setattr(am, "MODEL_PATH", model)
        monkeypatch.setattr(am.XGBoostAlphaModel, "load", lambda self: False)
        am._CAPABILITY_CACHE.update(key=None, result=None)
        cap = am.model_capability()
        assert cap["available"] is False
        assert cap["reason"] == "MODEL_LOAD_FAILED"
        assert cap["model_file_present"] is True


class TestInstitutionalFlowUnavailable:
    def test_missing_db_returns_none_not_zero(self, tmp_path):
        eng = MacroArbitrageEngine(db_path=str(tmp_path / "missing.db"))
        flow = eng.get_institutional_futures_flow()
        assert flow["source"] == "UNAVAILABLE"
        assert flow["macro_bias"] == "DATA_UNAVAILABLE"
        for key in (
            "foreign_tx_net_oi", "foreign_tx_daily_diff",
            "itrust_tx_net_oi", "dealer_tx_net_oi", "pc_ratio",
        ):
            assert flow[key] is None, key

    def test_composite_all_missing_is_unknown(self):
        flow = {
            "foreign_tx_net_oi": None, "pc_ratio": None,
            "macro_bias": "DATA_UNAVAILABLE", "source": "UNAVAILABLE",
        }
        comp = MacroArbitrageEngine.compute_composite_sentiment(flow, None)
        assert comp["score"] is None
        assert comp["label"] == "DATA_UNAVAILABLE"
        assert comp["coverage"] == 0.0
        assert set(comp["missing"]) == {
            "foreign_tx_net_oi", "pc_ratio", "adr_historical_baseline",
        }

    def test_composite_renormalizes_over_present_components_only(self):
        flow = {"foreign_tx_net_oi": -80000, "pc_ratio": None}
        comp = MacroArbitrageEngine.compute_composite_sentiment(flow, None)
        assert comp["missing"] == ["pc_ratio", "adr_historical_baseline"]
        assert comp["coverage"] == pytest.approx(0.4)
        assert comp["score"] == pytest.approx(20.0)
        assert comp["label"] == "BEARISH_HEDGE"

    def test_composite_full_coverage_uses_all_three(self):
        comp = MacroArbitrageEngine.compute_composite_sentiment(
            {"foreign_tx_net_oi": 0, "pc_ratio": 100.0}, 0.0
        )
        assert comp["missing"] == []
        assert comp["coverage"] == pytest.approx(1.0)
        assert comp["score"] == pytest.approx(53.0, abs=0.01)


class TestPredictUnavailable:
    def test_unloadable_model_predicts_none_not_50(self, monkeypatch):
        import taiwan_strategy.ml.alpha_model as am

        monkeypatch.setattr(am.XGBoostAlphaModel, "load", lambda self: False)
        assert am.XGBoostAlphaModel().predict({"ret_5d": 0.01}) is None


class TestReverseCashAndCarryFriction:
    def test_dividend_supplied_but_friction_kills_edge(self):
        res = MacroArbitrageEngine.calculate_txf_basis(
            46822.08, 46691.0, expected_div_points=35.0
        )
        assert res.adjusted_basis == pytest.approx(-96.08, abs=0.01)
        assert res.friction_points == pytest.approx(177.92, abs=0.01)
        assert res.net_reverse_basis is not None and res.net_reverse_basis < 0
        assert res.arbitrage_action == "NO_NET_EDGE"

    def test_real_reverse_edge_still_fires(self):
        res = MacroArbitrageEngine.calculate_txf_basis(
            20000.0, 19000.0, expected_div_points=0.0,
            risk_free_rate=0.0, spot_tax_rate=0.0, broker_fee_rate=0.0,
        )
        assert res.net_reverse_basis == pytest.approx(1000.0, abs=0.01)
        assert res.arbitrage_action == "REVERSE_CASH_AND_CARRY"


class TestAbsentDimContractIsExplicit:
    def test_absent_keys_exclude_all_six_dimensions(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, {}, market_regime_override="RANGE_CHOP"
        )
        assert all(v is None for v in rep.dimension_scores.values())
        assert all(w == 0 for w in rep.dynamic_weights.values())
        assert rep.imputed_dims == []
        assert set(rep.unavailable_dims) == set(OmniIntelligenceCIOBrain.DIMENSION_KEYS)
        assert rep.score_coverage["available"] == 0 and not rep.score_coverage["has_score"]
        assert rep.target_position_pct == 0 and rep.is_hard_veto_triggered
        assert any("DATA_PROVENANCE: Dim2" in v for v in rep.key_verdicts)
        assert any("DATA_PROVENANCE: Dim4" in v for v in rep.key_verdicts)

    def test_present_but_none_is_unavailable_not_imputed(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0,
            {"disposition_tier": None, "mmr_status": None},
            market_regime_override="RANGE_CHOP",
        )
        assert rep.dimension_scores["dim2_regulatory_boundary"] is None
        assert rep.dimension_scores["dim4_credit_margin_squeeze"] is None
        assert "dim2_regulatory_boundary" in rep.unavailable_dims
        assert "dim4_credit_margin_squeeze" in rep.unavailable_dims
        assert rep.imputed_dims == []


class TestFuturesNeverSubstitutedBySpot:
    @staticmethod
    def _patch_macro_sources(monkeypatch, night):
        import core.taifex_fetcher as taifex
        from core import macro_data_fetcher

        monkeypatch.setattr(
            macro_data_fetcher.MacroDataFetcher,
            "get_live_adr_and_fx",
            staticmethod(lambda: {}),
        )
        monkeypatch.setattr(
            MacroArbitrageEngine, "get_adr_history", lambda self, days=60: []
        )
        monkeypatch.setattr(taifex, "get_tx_night_session", lambda **kw: night)

    def test_missing_futures_quote_fails_closed(self, monkeypatch):
        self._patch_macro_sources(monkeypatch, {"status": "ERROR", "error": "offline"})
        prof = MacroArbitrageEngine().get_full_macro_profile(
            spot_price=46822.08, tsmc_tw_price=2420.0,
            tsm_adr_usd=420.22, usdtwd_rate=32.48,
        )
        basis = prof["txf_basis"]
        assert basis["status"] == "DATA_UNAVAILABLE"
        assert basis["futures_price"] is None
        assert basis["raw_basis"] is None
        assert basis["regime"] == "DATA_UNAVAILABLE"
        assert basis["arbitrage_action"] == "NO_TRADE"

    def test_real_night_quote_is_used_not_spot(self, monkeypatch):
        self._patch_macro_sources(
            monkeypatch, {"status": "OK", "close": 46691.0, "source": "TAIFEX_MIS_API"}
        )
        prof = MacroArbitrageEngine().get_full_macro_profile(
            spot_price=46822.08, tsmc_tw_price=2420.0,
            tsm_adr_usd=420.22, usdtwd_rate=32.48,
        )
        basis = prof["txf_basis"]
        assert basis["futures_price_source"] == "TAIFEX_NIGHT"
        assert basis["futures_price"] == 46691.0
        assert basis["futures_price"] != basis["spot_price"]
        assert basis["raw_basis"] == pytest.approx(-131.08, abs=0.01)

    def test_caller_quote_has_priority(self, monkeypatch):
        self._patch_macro_sources(
            monkeypatch, {"status": "OK", "close": 46691.0, "source": "TAIFEX_MIS_API"}
        )
        prof = MacroArbitrageEngine().get_full_macro_profile(
            spot_price=46822.08, futures_price=46800.0, tsmc_tw_price=2420.0,
            tsm_adr_usd=420.22, usdtwd_rate=32.48,
        )
        basis = prof["txf_basis"]
        assert basis["futures_price_source"] == "CALLER"
        assert basis["futures_price"] == 46800.0


class TestUnavailableDimsReduceConfidence:
    def test_none_inputs_are_listed_and_not_scored(self):
        data = _brain_data(
            disposition_tier=None,
            mmr_status="DATA_UNAVAILABLE",
            ofi_normalized=0.6,
            vpin_toxicity=0.30,
            vpin_flow_direction="BUY_DOMINANT",
            syndicate_score=80.0,
        )
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, data, market_regime_override="RANGE_CHOP"
        )
        assert "dim2_regulatory_boundary" in rep.unavailable_dims
        assert "dim4_credit_margin_squeeze" in rep.unavailable_dims
        assert rep.dimension_scores["dim2_regulatory_boundary"] is None
        assert rep.dimension_scores["dim4_credit_margin_squeeze"] is None
        assert rep.dynamic_weights["dim2_regulatory_boundary"] == 0.0
        assert rep.dynamic_weights["dim4_credit_margin_squeeze"] == 0.0
        assert rep.strategic_action == "AVOID_HOLD"

    def test_all_neutral_dims_do_not_saturate_to_buy(self):
        rep = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, _brain_data(), market_regime_override="RANGE_CHOP"
        )
        assert rep.perfect_storm_score == pytest.approx(50.0, abs=0.01)
        assert rep.strategic_action == "AVOID_HOLD"

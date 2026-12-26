# -*- coding: utf-8 -*-
"""
tests/test_omni_pit_health_gating.py
驗證 AUDIT B-02 (as_of PIT 真正切片) 與 B-05 (引擎健康度真正閘門)。
"""
import logging

import pytest

from core.omni_feature_bus import OmniFeatureBus
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain


@pytest.fixture
def pit_pair(frozen_omni_market):
    early, px_early = OmniFeatureBus().harvest_symbol_features("2330", as_of_date="2026-09-15")
    late, px_late = OmniFeatureBus().harvest_symbol_features("2330", as_of_date="2026-10-05")
    return (early, px_early), (late, px_late)


class TestPointInTimeAsOf:
    def test_as_of_really_slices_bars(self, pit_pair):
        (early, px_early), (late, px_late) = pit_pair
        assert early["_pit"]["applied"] is True
        assert late["_pit"]["applied"] is True
        assert early["_pit"]["latest_bar"] <= "2026-09-15"
        assert late["_pit"]["latest_bar"] <= "2026-10-05"
        assert early["_pit"]["latest_bar"] != late["_pit"]["latest_bar"]
        assert early["_pit"]["bars_used"] < late["_pit"]["bars_used"]
        assert early["_closes"][-1] != late["_closes"][-1]
        assert (px_early, px_late) == (2385.0, 2575.0)

    def test_latest_only_engines_are_excluded_with_reason(self, pit_pair):
        early, _ = pit_pair[0]
        excluded = early["_pit"]["excluded_engines"]
        for engine in (
            "revenue_engine", "analyst_consensus_engine", "tdcc_shareholder_engine",
            "cb_arbitrage_engine", "valuation_engine",
        ):
            assert engine in excluded
            assert "PIT_HISTORICAL_AS_OF" in excluded[engine]
        # 被排除的 latest-only 特徵必須是 None，不能以最新資料假裝歷史。
        assert early["revenue_mom_yoy_high"] is None
        assert early["analyst_surprise"] is None
        assert early["tdcc_whale_change_pct"] is None
        assert "margin_chip_engine" not in excluded
        assert early["margin_date"] is None and early["mmr_status"] is None
        assert early["pe_band_position"] is None

    def test_two_as_of_values_produce_different_scores(self, pit_pair):
        (early, px_early), (late, px_late) = pit_pair
        r_early = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", px_early, early, "RANGE_CHOP")
        r_late = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", px_late, late, "RANGE_CHOP")
        assert r_early.perfect_storm_score != r_late.perfect_storm_score
        assert r_early.pit_context["latest_bar"] != r_late.pit_context["latest_bar"]
        # PIT 排除的維度（latest-only 籌碼/槓桿）必須被標為不可用。
        assert "dim4_credit_margin_squeeze" in r_early.unavailable_dims
        assert "dim3_whale_forensics" in r_early.unavailable_dims


class TestEngineHealthGate:
    @staticmethod
    def _raw():
        return {
            "ofi_normalized": 0.82,
            "vpin_toxicity": 0.44,
            "vpin_flow_direction": "BUY_DOMINANT",
            "is_toxic_buy_momentum": True,
            "disposition_tier": 0,
            "is_geo_accumulating": True,
            "syndicate_score": 80.0,
            "tdcc_whale_change_pct": 0.9,
            "top_broker_win_rate": 70.0,
            "mmr_status": "HEALTHY",
            "short_borrow_spike": True,
            "cb_near_130": True,
            "etf_passive_flow_days": 3.5,
            "revenue_mom_yoy_high": True,
            "avwap_breakout": True,
            "analyst_surprise": "BIG_BEAT",
            "analyst_upside_pct": 28.5,
            "pattern_quality": 88.0,
            "pattern_confirmed": True,
            "wyckoff_spring": True,
            "macd_golden_cross": True,
            "theme_name": "CoWoS",
            "peer_code": "2330",
            "has_ssf": True,
            "pe_band_position": 20.0,
            "dividend_yield": 2.0,
            "darkhorse_tier": "S",
        }

    @pytest.mark.live_data
    def test_unhealthy_engine_set_blocks_and_reports_reason(self):
        healthy = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, {
                **self._raw(),
                "_engine_health": {
                    "completeness_score": 1.0,
                    "failed_engines": [],
                    "details": {},
                },
            }
        )
        unhealthy = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            "2330", 600.0, {
                **self._raw(),
                "_engine_health": {
                    "completeness_score": 0.4,
                    "failed_engines": ["revenue_engine", "pattern_facade"],
                    "details": {
                        "revenue_engine": {"error": "revenue feed down"},
                        "pattern_facade": {"error": "pattern engine crash"},
                    },
                },
            }
        )
        assert healthy.strategic_action == "ALPHA_CONVICTION_BUY"
        assert healthy.target_position_pct > 0.0
        assert unhealthy.perfect_storm_score < healthy.perfect_storm_score
        assert unhealthy.target_position_pct == 0.0
        gate = unhealthy.engine_health_gate
        assert gate["blocked"] is True
        assert gate["factor"] == pytest.approx(0.4 / 0.7, abs=1e-4)
        assert any("revenue_engine" in r and "revenue feed down" in r for r in gate["reasons"])
        assert any("ENGINE_HEALTH" in v for v in unhealthy.veto_reasons)
        assert unhealthy.strategic_action == "AVOID_HOLD"
        assert unhealthy.target_position_pct == 0.0

    @pytest.mark.usefixtures("frozen_omni_market", "unavailable_realtime_feeds")
    def test_real_margin_engine_failure_excludes_dim4_and_is_visible(self, monkeypatch):
        import core.margin_chip_engine as mce

        def _boom(*a, **k):
            raise RuntimeError("margin DB unavailable")

        monkeypatch.setattr(mce, "get_stock_margin_profile", _boom)
        bad_feats, bad_px = OmniFeatureBus().harvest_symbol_features("2330")
        bad = OmniIntelligenceCIOBrain.evaluate_omni_intelligence("2330", bad_px, bad_feats)

        assert "margin_chip_engine" in bad_feats["_engine_health"]["failed_engines"]
        assert "dim4_credit_margin_squeeze" in bad.unavailable_dims
        assert bad.dynamic_weights["dim4_credit_margin_squeeze"] == 0.0
        assert any("margin_chip_engine" in r for r in bad.engine_health_gate["reasons"])

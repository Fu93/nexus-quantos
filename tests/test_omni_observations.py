"""Verify evidence, scoring and exposure agree even with stale input fields."""
from copy import deepcopy
import math

import pytest

from core.omni_feature_bus import OmniFeatureBus
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain as Brain


MICRO, RULES, FLOWS, MARGIN, DERIV, FACTORS = Brain.DIMENSION_KEYS
STRONG = {
    "ofi_normalized": .7, "vpin_toxicity": .17,
    "disposition_tier": 0, "mmr_status": "HEALTHY", "true_squeeze_index": 85,
    "tdcc_whale_change_pct": 1, "is_geo_accumulating": True,
    "cb_near_130": True, "etf_passive_flow_days": 5, "foreign_tx_net_oi": 10200,
    "avwap_breakout": True, "analyst_surprise": "BEAT", "revenue_mom_yoy_high": True,
    "wyckoff_spring": True, "macd_golden_cross": True, "darkhorse_tier": "S",
    "pattern_confirmed": True, "pattern_quality": 90,
}


def assess(features, price=2200):
    before = deepcopy(features)
    result = Brain.evaluate_omni_intelligence("2330", price, features, "RANGE_CHOP")
    assert before == features
    assert result.imputed_dims == []
    assert sum(result.dynamic_weights.values()) == pytest.approx(1 if result.score_coverage["has_score"] else 0)
    return result


def check_blocked(report):
    assert report.is_hard_veto_triggered
    assert report.strategic_action == "AVOID_HOLD" and report.target_position_pct == 0
    assert report.carrier_recommendation == "NONE"
    assert report.tactical_operations["direct_attack"]["carrier"] == "NONE"
    assert report.tactical_operations["direct_attack"]["target_position_pct"] == 0
    assert "pairs_arbitrage" not in report.tactical_operations


def test_true_zero_and_false_are_observed_not_imputed():
    r = assess(dict(disposition_tier=0, mmr_status="HEALTHY", ofi_normalized=0, vpin_toxicity=0,
                    is_geo_accumulating=False, foreign_tx_net_oi=0, avwap_breakout=False))
    assert set(r.dimension_scores.values()) == {50.0}
    assert r.unavailable_dims == [] and r.score_coverage["original_weight"] == 1
    assert r.score_coverage["available"] == 6 and not r.is_hard_veto_triggered
    assert r.target_position_pct == 0 and r.carrier_recommendation == "NONE"


@pytest.mark.parametrize("raw", [
    {}, dict(is_geo_accumulating="false", macd_golden_cross="0", cb_near_130="NO"),
    dict(pattern_quality=-1, dividend_yield=150, top_broker_win_rate=101, disposition_tier=-1),
    dict(disposition_tier=0.05, is_syndicate_pumping="TRUE", foreign_tx_net_oi=True),
    dict(vpin_toxicity=0.2, ofi_normalized=-1.2, syndicate_score=110),
    dict(ofi_normalized=0.2, vpin_toxicity=1.1), dict(ofi_normalized=True, vpin_toxicity=.3),
    dict(ofi_normalized=.7, vpin_toxicity=.6, is_toxic_buy_momentum=True, is_toxic_sell_hazard=True),
    dict(macd_golden_cross="False", pattern_confirmed="False", wyckoff_spring="False"),
    {**STRONG, "_data_unavailable": True},
])
def test_invalid_or_absent_observations_leave_no_scored_dimensions(raw):
    r = assess(raw)
    assert r.score_coverage["available"] == 0 and r.score_coverage["original_weight"] == 0
    assert not r.score_coverage["has_score"]
    assert all(score is None for score in r.dimension_scores.values())
    assert not r.resonance_boosters
    assert r.perfect_storm_score == 0
    check_blocked(r)


@pytest.mark.parametrize("field", ["_failed_engines", "_pit_excluded_engines"])
@pytest.mark.parametrize("name,affected,omitted", [
    ("micro_liquidity_engine", MICRO, ["DARKHORSE_VOLUME_BREAKOUT_BOOST"]),
    ("margin_chip_engine", MARGIN, ["GEO_SQUEEZE_RESONANCE_BOOST"]),
    ("geo_branch_engine", None, ["GEO_SQUEEZE_RESONANCE_BOOST"]),
    ("revenue_engine", None, ["INSTITUTIONAL_ALPHA_CONVEXITY_BOOST"]),
    ("wyckoff_fsm", None, ["TECHNICAL_TRIFECTA_BOOST"]),
    ("cb_arbitrage_engine", None, ["ETF_CBAS_CONVEXITY_BOOST"]),
    ("disposal_stock_engine", RULES, []),
])
def test_failed_or_future_sources_cannot_contribute_even_by_a_multiplier(field, name, affected, omitted):
    healthy = assess(STRONG)
    assert healthy.target_position_pct > 0
    assert all(key in healthy.resonance_boosters for key in omitted)
    r = assess({**STRONG, field: [name]})
    assert all(key not in r.resonance_boosters for key in omitted)
    if affected:
        assert r.unavailable_dims == [affected]
        assert r.dynamic_weights[affected] == 0 and r.dimension_scores[affected] is None
        assert r.score_coverage["available"] == 5
        expected = 1 - healthy.dynamic_weights[affected]
        assert r.score_coverage["original_weight"] == pytest.approx(expected)
        for dim in r.score_coverage["dimensions"]:
            assert r.dynamic_weights[dim] == pytest.approx(healthy.dynamic_weights[dim]/expected)
        check_blocked(r)


@pytest.mark.parametrize("price", [True, False, None, 0, -100, math.inf, math.nan, "bad"])
def test_high_partial_or_complete_score_never_overrides_unusable_price(price):
    r = assess(STRONG, price)
    assert r.perfect_storm_score > 85 and r.score_coverage["available"] == 6
    check_blocked(r)


@pytest.mark.parametrize("raw", [
    {"ofi_normalized": .8}, {"vpin_toxicity": .15}, {"vpin_toxicity": None, "ofi_normalized": .45},
])
def test_partial_microstructure_cannot_activate_a_model_bonus(raw):
    r = assess({k: v for k, v in STRONG.items() if k not in ("ofi_normalized", "vpin_toxicity")} | raw)
    assert r.unavailable_dims == [MICRO] and r.tactical_operations["vpin_toxicity"] is None
    assert "DARKHORSE_VOLUME_BREAKOUT_BOOST" not in r.resonance_boosters
    check_blocked(r)


def test_flow_threshold_and_tactical_instructions_use_one_policy():
    for extra in (dict(vpin_toxicity=.4, ofi_normalized=-.35), dict(is_toxic_sell_hazard=True),
                  dict(vpin_toxicity=.45, vpin_flow_direction="SELL_DOMINANT"),
                  dict(vpin_toxicity=.55, vpin_flow_direction="BUY_DOMINANT")):
        blocked = assess({**STRONG, **extra})
        check_blocked(blocked)
        assert blocked.tactical_operations["is_flow_veto_triggered"] is True
        assert blocked.tactical_operations["flow_veto_reason"] in blocked.veto_reasons
    permitted = assess({**STRONG, "vpin_toxicity": .44, "vpin_flow_direction": "BUY_DOMINANT"})
    assert permitted.target_position_pct > 0 and not permitted.tactical_operations["is_flow_veto_triggered"]


@pytest.mark.parametrize("day", ["2026-09-15", "2026-10-05"])
def test_historical_card_uses_only_supported_daily_evidence(day, frozen_omni_market):
    data, price = OmniFeatureBus().harvest_symbol_features("2330", as_of_date=day)
    assert data["ofi_normalized"] is data["vpin_toxicity"] is None
    assert data["microstructure_status"] == "NO_INTRADAY_OBSERVATIONS"
    report = assess(data, price)
    assert report.score_coverage["dimensions"] == [FACTORS]
    assert report.score_coverage["available"] == 1
    assert report.perfect_storm_score == report.dimension_scores[FACTORS]
    assert report.dynamic_weights[FACTORS] == 1
    check_blocked(report)

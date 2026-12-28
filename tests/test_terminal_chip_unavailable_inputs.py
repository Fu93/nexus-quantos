# -*- coding: utf-8 -*-
"""
Negative tests for terminal chip panels (2026-10-20 truth pass).

Rule under test: an absent input must surface as ``None`` / DATA_UNAVAILABLE
plus a missing-input list — never as 0, 50 or a neutral-sounding verdict.
"""
from types import SimpleNamespace

import pytest

from api.services.terminal_chip_service import TerminalChipService


def _chip_stub(*, coverage, missing, has_branch=False, inst_backed=False, score=42.0):
    return SimpleNamespace(
        is_scalper_dominant=False,
        chip_score=score,
        safety_grade="[B級] (題材籌碼 - 需注意短線震盪)",
        concentration_top15_pct=12.3,
        broker_breadth_diff=-4,
        dominant_faction="【多空均衡換手整理】",
        tactics_playbook="等待放量突破。",
        scalper_warning="",
        scalper_dump_lots=7,
        has_branch_data=has_branch,
        is_inst_backed=inst_backed,
        score_coverage_pct=coverage,
        score_components_missing=missing,
    )


def _patch_engines(monkeypatch, *, chip, tdcc=None, ladder=None, margin_prof=None,
                   cost=None, geo=None, syn=None):
    """Replace the module-level engine names the service imports at call time.

    Patching the module attributes (not the class objects) keeps this immune to
    import-order/class-identity drift across the full suite.
    """
    import core.data_router as dr_mod
    import core.broker_chip as chip_mod
    import core.geo_branch_engine as geo_mod
    import core.cb_arbitrage_engine as cb_mod
    import core.whale_syndicate_engine as syn_mod
    import core.broker_win_rate_engine as win_mod
    import core.tdcc_shareholder_engine as tdcc_mod
    import core.margin_chip_engine as margin_mod
    import core.institutional_cost_engine as cost_mod

    class _FakeRouter:
        def get_ohlcv(self, symbol, range_="1y", force_source=None):
            return ([], [], [], [], [], [])

    class _FakeChipEngine:
        def analyze_chips(self, *args, **kwargs):
            return chip

    class _FakeGeoEngine:
        def detect_geo_anomalies(self, code):
            return geo or {}

    class _FakeGeoFactory:
        @staticmethod
        def get():
            return _FakeGeoEngine()

    monkeypatch.setattr(dr_mod, "DataRouter", _FakeRouter)
    monkeypatch.setattr(chip_mod, "BrokerChipEngine", _FakeChipEngine)
    monkeypatch.setattr(geo_mod, "GeoBranchEngine", _FakeGeoFactory)
    monkeypatch.setattr(
        tdcc_mod, "get_stock_tdcc_profile_with_intraweek_estimate",
        lambda code, db_path=None: tdcc,
    )
    monkeypatch.setattr(
        margin_mod, "calculate_margin_liquidation_ladder",
        lambda *a, **k: ladder if ladder is not None else {
            "mmr_pct": None,
            "stress_status": "DATA_UNAVAILABLE",
            "status_label": "【無歷史K棒資料】",
            "trigger_price_130": None,
            "price_120_dump": None,
            "distance_to_call_pct": None,
        },
    )
    monkeypatch.setattr(margin_mod, "get_stock_margin_profile", lambda *a, **k: margin_prof)
    monkeypatch.setattr(
        cost_mod, "analyze_institutional_cost_profile",
        lambda *a, **k: cost if cost is not None else {
            "decay_cost": None, "winner_trapped": None,
            "segmented_costs": None, "resonance_band": None,
        },
    )
    monkeypatch.setattr(
        cb_mod, "cb_arbitrage_engine",
        SimpleNamespace(get_cb_analysis_for_stock=lambda code: {}),
    )
    monkeypatch.setattr(
        syn_mod, "whale_syndicate_engine",
        SimpleNamespace(analyze_syndicate=lambda code: syn or {}),
    )
    monkeypatch.setattr(
        win_mod, "broker_win_rate_engine",
        SimpleNamespace(analyze_stock_brokers=lambda code: {}),
    )


def test_absent_inputs_render_as_none_and_verdict_is_unavailable(monkeypatch):
    _patch_engines(
        monkeypatch,
        chip=_chip_stub(
            coverage=50.0,
            missing=["concentration_institutional", "institutional_flow"],
        ),
    )

    data = TerminalChipService.get_whales_penetration("9999")

    chip = data["chip_summary"]
    assert chip["available"] is False
    assert chip["chip_score"] is None, "缺法人輸入時不得回報 42 分"
    assert chip["safety_grade"] is None
    assert chip["concentration_top15_pct"] is None
    assert chip["broker_breadth_diff"] is None
    assert chip["dominant_faction"] is None
    assert chip["score_coverage_pct"] == 50.0
    assert "institutional_flow" in chip["score_components_missing"]

    tdcc = data["tdcc_summary"]
    assert tdcc["available"] is False
    for key in ("regime", "regime_label", "whale_1000_ratio", "retail_ratio",
                "diff_1w_whale", "gini"):
        assert tdcc[key] is None, f"{key} must be null when TDCC has no profile"

    margin = data["margin_summary"]
    assert margin["available"] is False
    for key in ("mmr_pct", "stress_status", "trigger_price_130",
                "distance_to_call_pct", "short_ratio_pct", "squeeze_level"):
        assert margin[key] is None, f"{key} must be null when margin data is absent"
    # status_label 允許是明確的「無資料」說明，但不得是健康/安全的結論
    assert "無" in (margin["status_label"] or "無")

    cost = data["cost_summary"]
    assert cost["available"] is False
    assert cost["winner_ratio_pct"] is None, "無量能時不得回報 50% 中性勝率"
    assert cost["decayed_vwap"] is None
    assert cost["resonance_range"] is None

    geo = data["geo_summary"]
    assert geo["available"] is False
    assert geo["top_gba_score"] is None, "無異常分點時不得回報 0 分"
    assert geo["nearest_dist_km"] is None, "999km 哨兵值不得外洩"

    assert data["primary_verdict"] is None
    assert data["smart_money_verdict"] == []
    assert data["verdict_status"] == "DATA_UNAVAILABLE"
    assert "【主力結構常態" not in str(data["smart_money_verdict"])
    assert set(data["missing_inputs"]) >= {
        "chip_score", "tdcc_distribution", "margin_short", "cost_basis", "geo_branches",
    }


def test_full_inputs_report_measured_values_without_safety_grade_or_intent(monkeypatch):
    _patch_engines(
        monkeypatch,
        chip=_chip_stub(coverage=100.0, missing=[], has_branch=True, inst_backed=True),
        tdcc={
            "regime": "NEUTRAL",
            "regime_label": "常態",
            "large_1000_ratio": 84.7,
            "large_400_ratio": 90.1,
            "retail_10_ratio": 5.8,
            "diff_1w_l1000": 0.03,
            "whale_streak": 2,
            "gini": 0.42,
            "intraweek_estimate": {},
        },
        ladder={
            "mmr_pct": 198.5,
            "stress_status": "MMR_SAFE",
            "status_label": "[安全] 無斷頭風險",
            "trigger_price_130": 1200.0,
            "price_120_dump": 1100.0,
            "distance_to_call_pct": 34.5,
        },
        margin_prof={"short_ratio_pct": 10.0, "squeeze_level": "NORMAL"},
        cost={
            "decay_cost": {"decayed_vwap": 2045.3},
            "winner_trapped": {
                "winner_ratio_pct": 70.5,
                "status": "BULL_DOMINANT",
                "status_label": "[多方]",
            },
            "segmented_costs": {"trust_cost": 1900.0, "trust_radar": "投信進場"},
            "resonance_band": {"label": "共振", "cluster_range": (1900.0, 2050.0)},
        },
        geo={"has_data": True, "is_geo_insider_active": False, "anomaly_count": 0,
             "top_gba_score": None, "nearest_dist_km": 60.37, "headquarters": "台北"},
    )

    data = TerminalChipService.get_whales_penetration("2330")

    assert data["chip_summary"]["chip_score"] == 42.0
    assert data["chip_summary"]["safety_grade"] is None
    assert data["chip_summary"]["tactics_playbook"] is None
    assert data["chip_summary"]["dominant_faction"] is None
    assert data["tdcc_summary"]["whale_1000_ratio"] == 84.7
    assert data["margin_summary"]["mmr_pct"] == 198.5
    assert data["cost_summary"]["winner_ratio_pct"] == 70.5
    assert data["geo_summary"]["nearest_dist_km"] == 60.37
    assert data["missing_inputs"] == []
    assert data["verdict_status"] == "SUCCESS"
    assert data["primary_verdict"] == "籌碼指標 42.0 分，輸入覆蓋率 100%。"
    assert len(data["smart_money_verdict"]) == 5
    assert "常態整理" not in str(data)
    assert data["cb_summary"]["has_cb"] is None
    assert data["current_price"] is None


def test_chip_details_drops_unbacked_concentration(monkeypatch):
    import core.broker_chip as chip_mod

    stub = _chip_stub(
        coverage=50.0,
        missing=["concentration_institutional", "institutional_flow"],
        score=55.0,
    )
    stub.code = "9999"
    stub.concentration_1d = 0.0
    stub.concentration_5d = 0.0
    stub.concentration_20d = None
    stub.net_top15_diff = 0
    stub.price = 100.0
    stub.inst_date = ""
    stub.foreign_net_lots = 0.0
    stub.trust_net_lots = 0.0
    stub.dealer_prop_lots = 0.0
    stub.dealer_hedge_lots = 0.0
    stub.foreign_5d_lots = 0.0
    stub.trust_5d_lots = 0.0
    stub.inst_streak_foreign = 0
    stub.inst_streak_trust = 0
    stub.inst_conviction_tag = ""
    stub.scalper_penetration_pct = 0.0
    stub.early_morning_tactics = ""
    stub.anchor_cost = 100.0
    stub.anchor_cost_60d = 100.0
    stub.deviation_pct = 0.0
    stub.defense_zone = "--"
    stub.top_buyers = []
    stub.top_sellers = []
    stub.scalper_actions = []
    stub.swing_whales = []
    stub.quant_foreign_actions = []
    stub.inst_hq_actions = []
    stub.summary = ""
    stub.has_branch_data = False

    class _FakeChipEngine:
        def analyze_chips(self, *a, **k):
            return stub

    monkeypatch.setattr(chip_mod, "BrokerChipEngine", _FakeChipEngine)

    data = TerminalChipService.get_chip_details("9999")

    assert data["chip_score"] is None
    assert data["safety_grade"] is None
    assert data["concentration"]["available"] is False
    assert data["concentration"]["day1_pct"] is None
    assert data["concentration"]["top15_conc_pct"] is None
    assert data["broker_breadth_diff"] is None


def test_winner_ratio_is_null_without_volume():
    from core.institutional_cost_engine import calc_winner_trapped_ratio

    res = calc_winner_trapped_ratio(
        highs=[], lows=[], closes=[100.0], volumes=[0.0], current_price=100.0
    )

    assert res["winner_ratio_pct"] is None
    assert res["trapped_ratio_pct"] is None
    assert res["status"] == "DATA_UNAVAILABLE"


def test_security_description_does_not_synthesize_revenue_sources(monkeypatch):
    import core.data_provider as dp_mod
    import core.securities_master as sm_mod
    import core.sector_engine as sector_mod
    import core.tdcc_shareholder_engine as tdcc_mod
    from api.services.terminal_security_service import TerminalSecurityService

    class _FakeDataProvider:
        @staticmethod
        def get_cached_close_series(code, days=260):
            return ([], [])

        @staticmethod
        def get_financials(code):
            return None

    class _FakeSecuritiesMaster:
        @staticmethod
        def get():
            return SimpleNamespace(lookup=lambda code: None)

    class _FakeSectorEngine:
        def get_stock_profile(self, code):
            return {}

    monkeypatch.setattr(dp_mod, "DataProvider", _FakeDataProvider)
    monkeypatch.setattr(sm_mod, "SecuritiesMaster", _FakeSecuritiesMaster)
    monkeypatch.setattr(sector_mod, "SectorEngine", _FakeSectorEngine)
    monkeypatch.setattr(tdcc_mod, "get_stock_tdcc_profile", lambda code, db_path=None: None)

    data = TerminalSecurityService.get_security_description("9999")

    assert data["sector"] is None
    assert data["primary_revenue_sources"] == []
    assert data["primary_revenue_sources_status"] == "UNAVAILABLE"
    assert "相關業務" not in "".join(data["primary_revenue_sources"])
    assert "未收錄" in data["business_summary"]

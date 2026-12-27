"""Reranking, observations and allocation must respect the original entry veto."""

from types import SimpleNamespace

import pytest

from core import concentration_guard, regulatory_guardrail, institutional_cost_engine
from core import funnel_screener as fs
from core.decision_policy import scan_rejection
from core.portfolio_optimizer import BlackLittermanOptimizer
from core.sanity_arbitration import SanityArbitrationGateway
from core.tail_risk_allocator import TailRiskAllocator
from test_scan_handoff import DAY, sample
from test_funnel_inputs import candidate


def pick(code="2330", **kwargs):
    item = candidate(code, close=101, alpha_score=64., measured_points=110, **kwargs)
    days = fs._dates_ending(DAY, 40)
    item.returns = dict(zip(days, [0.01, -0.01, 0., -.02, .001] * 8, strict=True))
    return item


@pytest.fixture
def screen(monkeypatch, tmp_path):
    monkeypatch.setattr(fs, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(fs, "FROZEN_DEMO", False)
    monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", lambda *a, **kw: {"status": "NORMAL"})
    monkeypatch.setattr(concentration_guard, "get_stock_sector", lambda code: "晶片")
    monkeypatch.setattr(institutional_cost_engine, "get_total_shares_from_tdcc", lambda code, as_of: 1200)
    obj = fs.InstitutionalFunnelScreener(str(tmp_path))
    monkeypatch.setattr(obj, "_analyze", lambda item: sample(item.code))
    return obj


def assert_observation(item):
    card = item.decision_card
    assert card.raw_data["execution_masked"] and card.raw_data["plan"]["max_allocation_pct"] == 0
    assert item.track_type != "ACTIVE" and not card.raw_data["plan"]["entry_allowed"]
    assert card.entry_range is None and card.rr_limit is None and item.portfolio_weight_pct is None
    assert card.raw_data.get("portfolio_weight_pct") is None and card.cvar_scale is None
    assert "0%" in card.position_advice and card.direction.value == "NEUTRAL"


def test_one_limit_including_reversals_and_deterministic_sector_selection(screen):
    pool = [pick("2603"), pick("1101"), pick("2454"), pick("2330", track_type="LOWBASE")]
    chosen = screen.tier4_deep_unified_drilling(pool, top_k=4)
    assert [i.code for i in chosen] == ["1101", "2454", "2330", "2603"]
    assert chosen[2].track_type == "LOWBASE"
    for item in chosen[:2]:
        assert item.track_type == "ACTIVE"
        assert item.decision_card.raw_data["portfolio_tail_risk"]["observations"] == 40
        assert not scan_rejection(item.decision_card, DAY)
        assert 0 < item.portfolio_weight_pct <= 5
    for item in chosen[2:]:
        assert_observation(item)
    capped = screen.tier4_deep_unified_drilling([pick(), pick("1101", track_type="LOWBASE")], top_k=1)
    assert len(capped) == 1 and capped[0].code == "2330"


@pytest.mark.parametrize("revision", ["price", "venue", "symbol", "date", "score", "no_card", "error"])
def test_mixed_or_unknown_input_is_an_error_instead_of_an_empty_success(screen, revision, monkeypatch):
    def engine(item):
        card = sample()
        if revision == "price":
            card.price = 102
        elif revision == "venue":
            card.raw_data["board"] = ".TWO"
        elif revision == "symbol":
            card.symbol = "2454 Wrong"
        elif revision == "date":
            card.raw_data["data_date"] = "2026-12-18"
        elif revision == "no_card":
            return None
        elif revision == "error":
            raise OSError("disk")
        else:
            card.confidence = None
        return card
    monkeypatch.setattr(screen, "_analyze", engine)
    item = pick()
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        screen.tier4_deep_unified_drilling([item])
    assert item.close == 101 and item.decision_card is None and item.rejection_reason


@pytest.mark.parametrize("mode", ["risk", "sector", "regulatory", "late", "hold", "demo", "cost", "toxicity"])
def test_funnel_cannot_resurrect_blocked_signals(screen, monkeypatch, mode):
    def reject(*args, **kwargs):
        raise RuntimeError("unavailable")
    card = sample()
    card.raw_data.update(portfolio_weight_pct=99, bl_weight_raw_pct=99, cvar_scale=1)
    if mode == "risk":
        monkeypatch.setattr(SanityArbitrationGateway, "arbitrate", reject)
    elif mode == "sector":
        monkeypatch.setattr(concentration_guard, "enforce_twse_sector_limit", reject)
    elif mode == "regulatory":
        monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", reject)
    elif mode == "late":
        monkeypatch.setattr(fs, "last_closed_session", lambda: "2026-12-22")
    elif mode == "hold":
        card.raw_data["plan"]["entry_allowed"] = False
    elif mode == "demo":
        monkeypatch.setattr(fs, "FROZEN_DEMO", True)
    elif mode == "toxicity":
        card.order_flow_toxicity = {"is_flow_veto_triggered": True}
    else:
        card.raw_data["plan"]["exit_slippage_ticks"] = 30
    monkeypatch.setattr(screen, "_analyze", lambda item: card)
    item, = screen.tier4_deep_unified_drilling([pick()])
    assert_observation(item)


@pytest.mark.parametrize("bad", ["missing", "nan", "wrong_day", "zero_scale", "oversized_scale", "no_cvar"])
def test_tail_risk_failure_cannot_restore_full_allocation(screen, bad, monkeypatch):
    item = pick()
    if bad == "missing":
        item.returns.pop(DAY)
    elif bad == "nan":
        item.returns[DAY] = float("nan")
    elif bad == "wrong_day":
        item.returns["2026-12-22"] = item.returns.pop(DAY)
    else:
        audit = {"scale_factor": 2 if bad == "oversized_scale" else 0,
                 "portfolio_cvar_95_pct": None if bad == "no_cvar" else 3}
        monkeypatch.setattr(TailRiskAllocator, "audit_portfolio_tail_risk", lambda *a, **kw: audit)
    checked, = screen.tier4_deep_unified_drilling([item])
    assert_observation(checked)


def test_caps_based_on_real_share_counts_and_risk_limits_not_confidence_floor(screen, monkeypatch):
    seen, calls = [], []

    def position(code, as_of):
        calls.append((code, as_of))
        return 1000

    def optimize(self, **kwargs):
        seen.append((self.market_caps, self.asset_bounds, self.confidence_scores))
        return SimpleNamespace(symbols=self.symbols, weights=[.8, .0251])

    monkeypatch.setattr(institutional_cost_engine, "get_total_shares_from_tdcc", position)
    monkeypatch.setattr(BlackLittermanOptimizer, "optimize", optimize)
    monkeypatch.setattr(TailRiskAllocator, "audit_portfolio_tail_risk", lambda *a, **kw: {
        "scale_factor": .5, "portfolio_cvar_95_pct": 5})
    first, second = screen.tier4_deep_unified_drilling([pick(), pick("2454")])
    assert calls == [("2330", DAY), ("2454", DAY)]
    assert seen == [([101_000_000] * 2, [(0., .05)] * 2, [83.5] * 2)]
    for item, pct in ((first, 2.5), (second, 1.25)):
        card = item.decision_card
        assert item.portfolio_weight_pct == card.raw_data["plan"]["max_allocation_pct"] == pct
        assert card.raw_data["plan"]["account_risk_pct"] == pytest.approx(.4 * pct / 5)
        assert not scan_rejection(card, DAY)
        assert card.cvar_scale == .5


@pytest.mark.parametrize("bad", ["unknown_shares", "negative", "excess", "reordered", "solver"])
def test_bad_optimizer_result_cannot_supply_weights_or_override_individual_limits(screen, bad, monkeypatch):
    def optimize(self, **kwargs):
        if bad == "solver":
            raise ValueError("invalid inputs")
        return SimpleNamespace(symbols=self.symbols[::-1] if bad == "reordered" else self.symbols,
                               weights=[.8, -.1] if bad == "negative" else [.8, .9])
    if bad == "unknown_shares":
        monkeypatch.setattr(institutional_cost_engine, "get_total_shares_from_tdcc", lambda code, as_of: None)
    else:
        monkeypatch.setattr(BlackLittermanOptimizer, "optimize", optimize)
    chosen = screen.tier4_deep_unified_drilling([pick(), pick("2454")])
    assert all(x.portfolio_weight_pct is None and not scan_rejection(x.decision_card, DAY) for x in chosen)
    assert all(x.decision_card.raw_data["plan"]["max_allocation_pct"] == 5 for x in chosen)


def test_scope_applies_before_earnings_or_history_lookups(screen, monkeypatch):
    calls = []
    monkeypatch.setattr(screen, "tier1_full_market_universe", lambda: {
        code: pick(code) for code in ("2330", "2454", "2603")})
    screen.eps_data = {"2603": [["2026Q3", 1]]}

    def trigger(items, **kwargs):
        calls.extend(x.code for x in items)
        return items

    monkeypatch.setattr(screen, "tier3_alpha_momentum_trigger", trigger)
    result = screen.run_funnel(codes=" 2603,2603, 2330 ")
    assert result["requested"] == ["2603", "2330"] and calls == ["2603"]
    assert result["tier1_total"] == 2 and result["tier2_total"] == result["active_total"] == 1
    assert "2330" in result["exclusions"] and "2454" not in result["exclusions"]
    assert result["top_picks"][0].decision_card.raw_data["funnel"]["eps_period"] == "2026Q3"
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        screen.run_funnel(codes="3008")


@pytest.mark.parametrize("kw", [{"codes": []}, {"codes": "2330,"}, {"codes": "0050"}, {"codes": "abc"},
                                 {"codes": ["2330.TWO"]}, {"top_k": 0}, {"drill_limit": -2}, {"target_tier3": True}])
def test_bad_arguments_never_default_to_a_market_scan(screen, monkeypatch, kw):
    monkeypatch.setattr(screen, "_online", lambda: pytest.fail("scanner was called"))
    with pytest.raises(ValueError):
        screen.run_funnel(**kw)

"""Legacy card scenarios cannot invent missing exits or promote a blocked result."""
from types import SimpleNamespace

import pytest

from core.signals import DecisionCard, MarketRegime, MarketType, SignalDirection
from core.staged_entry import apply_staged_entry, _break_even
from core.tick_mesh import get_tick_size, is_valid_tick_price, tick_step, tw_tick_flags
from core.trading_friction import TradingFrictionEngine as Costs

DAY = "2026-09-15"


def sample(**overrides):
    values = dict(symbol="0050 元大台灣50", market=MarketType.TW_STOCK, regime=MarketRegime.RANGE,
                  direction=SignalDirection.LONG, action="回踩進場", confidence=75, price=89.9,
                  entry_range=(89.15, 90.3), stop_loss=80, take_profit=120,
                  raw_data={"atr": 1.0, "data_date": DAY})
    return DecisionCard(**{**values, **overrides})


@pytest.mark.parametrize("wrong", [
    {"stop_loss": None}, {"take_profit": None}, {"price": None}, {"price": float("nan")},
    {"confidence": False}, {"confidence": -1}, {"confidence": 101}, {"stop_loss": 89.16},
    {"take_profit": 89.9}, {"take_profit": float("inf")}, {"entry_range": (92, 90)},
    {"entry_range": (0, 90)}, {"entry_range": (89.2, 89.21)}, {"entry_range": [12]},
    {"entry_range": (80, 90)}, {"entry_range": (True, 90)}, {"symbol": "TWII"},
    {"direction": SignalDirection.SHORT}, {"action": ""}, {"action": "HOLD"}, {"action": "觀望"},
    {"action": "AVOID_HOLD"}, {"action": "作廢，過去曾經買進"}, {"action": "不買進"},
    {"raw_data": {"plan_status": "DEFENSIVE"}}, {"raw_data": {"data_date": "2026-09-13"}},
    {"raw_data": {"data_date": "2099-01-01"}}, {"raw_data": {"order_flow_toxicity": {"is_flow_veto_triggered": True}}},
    {"order_flow_toxicity": {"is_flow_veto_triggered": True}}, {"market": MarketType.CRYPTO_FUTURES},
])
def test_unsupported_or_unapproved_card_never_supplies_an_executable_ladder(wrong):
    card = sample(**wrong)
    assert apply_staged_entry(card) is card
    assert card.staged_entry is card.staged_ladder is None


@pytest.mark.parametrize("atr", [None, "1.0", False, float("inf"), float("nan"), 0, -1])
def test_missing_atr_does_not_create_a_breakout_or_price_offset(atr):
    card = sample(raw_data={"atr": atr}, price=91)
    result = apply_staged_entry(card, engine=SimpleNamespace(
        _tw_fetch_market_data=lambda: pytest.fail("a card must not load a second data vintage")))
    assert result.staged_entry["atr"] is None and result.staged_entry["atr_source"] == "UNAVAILABLE"
    assert result.staged_entry["tier1"]["target_price"] == 90.3
    assert not result.staged_entry["is_breakout_scout"]


def test_denials_are_not_overwritten_and_prior_scenarios_expire():
    veto = {"enabled": False, "rejected_tier1": {"target_price": 89.9}}
    card = sample(staged_entry=veto)
    assert apply_staged_entry(card).staged_entry is veto and card.staged_ladder is None
    native = sample(raw_data={"plan": {"entry_allowed": True, "status": "ACTIVE",
                                        "max_allocation_pct": 5, "account_risk_pct": 1}})
    assert apply_staged_entry(native).staged_entry is None
    card = sample()
    first = apply_staged_entry(card).staged_entry
    assert first["enabled"] and first == apply_staged_entry(card).staged_entry and not card.staged_ladder
    card.action = "觀望"
    apply_staged_entry(card)
    assert not card.staged_entry and not card.entry_range and card.raw_data["execution_masked"]


def cash(code, price, shares, sell):
    gross = price * shares
    tick = get_tick_size(price, **tw_tick_flags(code))
    tax = (0.001 if code.startswith("00") else .003) if sell else 0
    return (gross if sell else -gross) - gross * tax - max(20, gross * .001425 * .6) - .5 * tick * shares


@pytest.mark.parametrize("short", [False, True])
@pytest.mark.parametrize("code", ["2330", "0050"])
@pytest.mark.parametrize("boundary", [10, 50, 100, 500, 1000])
def test_break_even_includes_both_sides_and_checks_adjacent_tick(short, code, boundary):
    for spread in (-0.01, -0.005, -0.001, 0, 0.001, 0.005, 0.01):
        entries = [(boundary * (1 + spread + step), qty) for step, qty in [(-.002, 200), (0, 500), (.002, 300)]]
        flags = tw_tick_flags(code)
        pivot = _break_even(code, short, entries, flags)
        assert pivot and is_valid_tick_price(pivot, **flags)
        before = tick_step(pivot, 1 if short else -1, **flags)
        opening = sum(cash(code, p, q, short) for p, q in entries)
        assert opening + sum(cash(code, pivot, q, not short) for _, q in entries) >= -1e-7
        assert opening + sum(cash(code, before, q, not short) for _, q in entries) < 0


@pytest.mark.parametrize("short", [False, True])
def test_ladder_is_costed_per_order_and_separates_payoff_from_probability(short):
    card = sample(action="做空", direction=SignalDirection.SHORT, stop_loss=100, take_profit=55) if short else sample()
    trial = apply_staged_entry(card).staged_entry
    assert trial["scenario_only"] and trial["enabled"]
    tiers = [trial[f"tier{i}"] for i in range(1, 4)]
    assert [t["sample_shares"] for t in tiers] == [200, 500, 300]
    prices = [t["target_price"] for t in tiers]
    assert prices[0] == (89.2 if short else 90.25)
    assert prices == sorted(set(prices), reverse=not short)
    assert all(is_valid_tick_price(px, is_etf=True) for px in prices)
    pnl = []
    for level in tiers:
        q, p = level["sample_shares"], level["target_price"]
        initial = cash("0050", p, q, short)
        gain = initial + cash("0050", card.take_profit, q, not short)
        risk = -initial - cash("0050", card.stop_loss, q, not short)
        assert level["rr"] == round(gain / risk, 2)
        pnl.append((gain, risk))
    gain, risk = map(sum, zip(*pnl))
    detail = trial["pyramiding"]
    assert detail["ev_r"] is detail["risk_of_ruin_pct"] is None
    assert detail["net_reward_twd"] == round(gain, 2)
    assert detail["net_risk_twd"] == round(risk, 2)
    assert detail["combined_rr"] == round(gain / risk, 2)


def breakout():
    evidence = dict(symbol="0050", as_of=DAY, bids_curr=[(92, 103)], asks_curr=[(92.05, 101)],
                    bids_prev=[(92, 100)], asks_prev=[(92.05, 101)], historical_ofi_series=[1, -1, 0, 2, -2])
    return sample(price=92, raw_data={"atr": 4, "data_date": DAY, "order_flow_inputs": evidence},
                  ttm_squeeze={"symbol": "0050", "as_of": DAY, "squeeze_status": "FIRED_BULL"})


def test_breakout_requires_matching_time_and_measured_inputs():
    trial = apply_staged_entry(breakout()).staged_entry
    assert trial["enabled"] and trial["is_breakout_scout"]
    assert trial["tier1"]["stop_loss"] == 87.2 and trial["tier1"]["take_profit"] == 102
    assert trial["tier1"]["rr"] >= 1.8 and trial["tier2"]["rr"] >= 1.8
    for key, value in (("as_of", "2026-09-14"), ("symbol", "2317"), ("squeeze_status", "SQUEEZE_ON")):
        card = breakout()
        card.ttm_squeeze[key] = value
        assert not apply_staged_entry(card).staged_entry["is_breakout_scout"]
    for key, value in (("as_of", "2026-09-16"), ("symbol", "2330"), ("historical_ofi_series", None)):
        card = breakout()
        card.raw_data["order_flow_inputs"][key] = value
        assert not apply_staged_entry(card).staged_entry["is_breakout_scout"]


@pytest.mark.parametrize("args", [
    dict(price=0), dict(shares=0), dict(shares=1.5), dict(is_sell=1), dict(slippage_ticks=-1),
    dict(broker_discount=1.1), dict(broker_discount=float("nan")), dict(is_day_trade=1),
])
def test_cost_inputs_are_not_implicitly_reinterpreted(args):
    with pytest.raises(ValueError):
        Costs.leg_cost_per_share(**{**dict(price=90, shares=50, is_sell=True, code="0050"), **args})


def test_extreme_measured_pressure_cannot_fall_back_to_a_buy_ladder():
    card = breakout()
    card.raw_data["order_flow_inputs"]["asks_curr"] = [(92.05, 9000)]
    apply_staged_entry(card)
    assert card.staged_entry is None and card.staged_ladder is None and card.raw_data["execution_masked"]


def test_pipeline_copies_only_post_arbitration_levels(monkeypatch):
    from core import unified_engine
    from pipelines import pipeline

    candidate = sample(order_flow_toxicity={"is_flow_veto_triggered": True})
    candidate.raw_data = {}
    monkeypatch.setattr(unified_engine, "UnifiedAssetEngine", lambda code: SimpleNamespace(analyze=lambda: candidate))
    monkeypatch.setattr("core.regulatory_guardrail.check_regulatory_risk", lambda *a, **k: {"status": "NORMAL"})
    item, _ = pipeline._analyze_candidate(("0050", "ETF"))
    assert item["card"] is candidate and item["card"].raw_data["execution_masked"]
    assert not any(item["zone"].get(field) for field in ("entry_low", "entry_high", "stop", "target", "rr"))
    assert item["action"] == candidate.action and "觀望" in item["action"]


def test_report_never_reconstructs_a_missing_assessment_from_old_levels(monkeypatch):
    from core import unified_engine
    from pipelines import pipeline

    missing = {"code": "0050", "sym": "ETF", "zone": {"entry_low": 10, "entry_high": 30, "price": 20}}
    monkeypatch.setattr(unified_engine, "UnifiedAssetEngine", lambda *a, **k: pytest.fail("fresh assessment"))
    result = pipeline.stage5([missing])
    assert "[跳過]" in result and "進場區" not in result and "60/100" not in result

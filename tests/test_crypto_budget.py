"""No configuration override, rebate or rounding may increase the simulated stop budget."""
from decimal import Decimal
import json

import pytest

from core.crypto import risk_sizer as sizing
from core.crypto.smc_structure import net_rr


@pytest.fixture(autouse=True)
def budget(monkeypatch, tmp_path):
    for name, value in {
        "ACCOUNT_EQUITY": "5000", "RISK_PCT": ".006", "SYMBOL_MAX_EXPOSURE_PCT": "25",
        "ENABLE_DD_DERISK": "1", "ENABLE_SHORT_GUARD": "1", "ENABLE_CIRCUIT_BREAKER": "0",
        "SIZING_MODE": "fixed",
    }.items():
        monkeypatch.setenv(name, value)
    path = tmp_path / "simulated-state.json"
    monkeypatch.setattr(sizing, "_STREAK_STATE_PATH", str(path))
    return path


@pytest.mark.parametrize("side,stop,limit", [("short", 104, 25), ("long", 96, 30)])
def test_round_trip_stop_cost_and_quantity_floor(side, stop, limit):
    result = sizing.fixed_risk_size(100, stop, side, funding=0)
    assert result["risk_budget_usdt"] == limit
    assert result["funding_reserve_usdt"] == 0 and not result["funding_assumed"]
    # Both taker fees use their own notionals. Slippage is the full trip.
    cost = Decimal("0.0005") * (100 + stop) + Decimal("0.0008") * 100
    qty = Decimal(str(result["qty"]))
    assert qty * (4 + cost) <= limit < (qty + Decimal("0.000001")) * (4 + cost)
    assert result["stop_cost_usdt"] == pytest.approx(float(qty * cost))
    assert result["risk_usdt"] == pytest.approx(float(qty * (cost + 4)))
    assert result["pos_value"] <= 1250
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("side,stop", [
    ("short", 92), ("long", 104), ("flat", 102), (None, 101), ("long", 100),
    ("long", float("nan")), ("short", float("inf")), ("long", True), ("long", -1),
])
def test_invalid_direction_is_never_a_trade(side, stop):
    assert sizing.fixed_risk_size(100, stop, side) is None
    assert net_rr(100, stop, 106, side, 0) == (None, None)


@pytest.mark.parametrize("side,stop,target", [("long", 96, 90), ("short", 104, 110), ("long", 96, 100)])
def test_target_must_be_on_reward_side(side, stop, target):
    assert net_rr(100, stop, target, side, 0) == (None, None)


@pytest.mark.parametrize("name", ["ACCOUNT_EQUITY", "RISK_PCT", "SYMBOL_MAX_EXPOSURE_PCT"])
@pytest.mark.parametrize("value", ["0", "-1", "nan", "bad", "inf"])
def test_overrides_cannot_restore_a_default_or_raise_zero_risk(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    for mode in ("kelly", "fixed"):
        monkeypatch.setenv("SIZING_MODE", mode)
        assert sizing.fixed_risk_size(100, 96, rr=3, conf=90, regime="BULL") is None


@pytest.mark.parametrize("mode", ["kelly", "fixed"])
def test_drawdown_brake_cannot_be_reset_with_a_zero_argument(monkeypatch, budget, mode):
    monkeypatch.setenv("SIZING_MODE", mode)
    for state in ({"dd_pct": .2, "loss_streak": 0}, {"dd_pct": 0, "loss_streak": 9},
                  {"dd_pct": "x", "loss_streak": 0}, {"loss_streak": -1}, {}, None):
        budget.write_text(json.dumps(state))
        assert sizing.fixed_risk_size(100, 96, dd_pct=0, rr=3, conf=95, regime="BULL") is None
    budget.write_text("{")
    assert sizing.drawdown_de_risk()[0] == 0
    budget.write_text('{"loss_streak":0,"dd_pct":0.075}')
    r = sizing.fixed_risk_size(100, 96, dd_pct=0, rr=3, conf=95, regime="BULL")
    assert 0 < r["risk_usdt"] <= 15
    assert sizing.fixed_risk_size(100, 96, dd_pct=float("nan")) is None


def test_small_kelly_allocation_cannot_be_rounded_up(monkeypatch):
    monkeypatch.setenv("RISK_PCT", ".0001")
    monkeypatch.setenv("SIZING_MODE", "kelly")
    r = sizing.fixed_risk_size(100, 96, rr=4, conf=90, regime="BULL")
    assert 0 < r["risk_usdt"] <= r["risk_budget_usdt"] <= .5
    monkeypatch.setenv("SYMBOL_MAX_EXPOSURE_PCT", ".0000001")
    assert sizing.fixed_risk_size(100, 96) is None


def test_exposure_cap_applies_to_the_actual_quantity(monkeypatch):
    monkeypatch.setenv("SYMBOL_MAX_EXPOSURE_PCT", "12")
    r = sizing.fixed_risk_size(12345.67, 12345)
    assert r["qty"] * 12345.67 <= r["equity"] * .12
    assert r["exposure_capped"] and r["risk_usdt"] < r["risk_budget_usdt"]


@pytest.mark.parametrize("side,stop,target,adverse", [("long", 96, 109, .02), ("short", 104, 91, -.02)])
def test_funding_is_in_percentage_points_and_never_creates_extra_capacity(side, stop, target, adverse):
    def size(funding):
        return sizing.fixed_risk_size(100, stop, side, funding=funding, hold_days=2.5)
    assert size(-adverse)["qty"] == size(0)["qty"] > size(adverse)["qty"]
    assert size(adverse)["funding_reserve_usdt"] == pytest.approx(size(adverse)["qty"] * .16)
    assert size(None)["funding_assumed"]
    assert size(float("nan")) is None
    ratio, cost_pct = net_rr(100, stop, target, side, adverse, hold_days=2.5)
    assert cost_pct == pytest.approx(.02 + .08 + .16 + target * .0005)
    assert ratio == pytest.approx((9 - cost_pct) / (4 + .02 + .08 + .16 + stop * .0005))


def test_paper_card_displays_current_rejection_and_costs(monkeypatch, capsys):
    from pipelines import crypto_futures as cards

    monkeypatch.setenv("RISK_PCT", "0")
    cards._show_paper_size(100, 96, 109, "long", 71, None)
    assert "為零" in capsys.readouterr().out
    monkeypatch.setenv("RISK_PCT", ".006")
    cards._show_paper_size(100, 96, 109, "long", 71, None)
    text = capsys.readouterr().out
    assert "停損 96" in text and "假設費率" in text and "預算 30.0000" in text
    cards._show_paper_size(100, 96, 99, "long", 71, None)
    assert "暫停" in capsys.readouterr().out


def test_size_uses_the_stop_that_the_reader_sees(capsys):
    from pipelines import crypto_futures as cards

    r = dict(
        symbol="TEST", price=100, h60=105, l60=95, funding=.08, struct=0, short_score=72,
        broke_short=dict(entry=100, stop=104, target1=91, atr=3, rr=2.25),
        short_zone=dict(entry_low=98, entry_high=102, stop=104, target1=91, rr=2.25),
    )
    cards._print_coin_card(r, "short", 1)
    text = capsys.readouterr().out
    assert "SL 108" in text and "停損 108" in text
    assert "預算 25.0000" in text and "數量 3.054740" in text
    assert "0.75%" not in text and "None" not in text and "強平≈" not in text


def test_unavailable_policy_cannot_turn_into_a_full_size_position(monkeypatch):
    monkeypatch.setenv("SIZING_MODE", "spelling-error")
    assert sizing.fixed_risk_size(100, 96) is None
    monkeypatch.setenv("SIZING_MODE", "kelly")
    for mult in (float("nan"), 0, -1, None):
        monkeypatch.setattr(sizing, "kelly_risk_mult", lambda *args: {"kelly_mult": mult})
        assert sizing.fixed_risk_size(100, 96) is None

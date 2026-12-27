"""Read-only AC execution estimates, from cash constraints to HTTP."""
import json
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine as AC
from core.trading_constants import DEFAULT_BROKER_DISCOUNT, STATUTORY_COMMISSION_RATE

URL = "/api/terminal/execution/almgren_chriss"
SCENARIO = dict(symbol="2330", total_shares=5_000, price_override=2195, adv_override=20_000_000, vol_override=0.02)


def solve(**args):
    return AC.solve_trajectory(**{**SCENARIO, **args})


@pytest.mark.parametrize("bad", [
    {"side": "SLLE"}, {"side": ""}, {"side": None}, {"side": 1}, {"execution_mode": "DAYTRADE"},
    {"execution_mode": None}, {"symbol": ""}, {"symbol": None}, {"total_shares": 0}, {"total_shares": -1},
    {"total_shares": 2.5}, {"total_shares": True}, {"total_shares": 2**53}, {"total_shares": 10**1000},
    {"total_shares": float("nan")}, {"total_shares": float("inf")}, {"num_slices": 0}, {"num_slices": True},
    {"num_slices": 2.5}, {"num_slices": 1441}, {"num_slices": 10**10}, {"duration_minutes": -1},
    {"duration_minutes": 271}, {"duration_minutes": 1e-12}, {"risk_aversion": -1},
    {"risk_aversion": float("inf")}, {"risk_aversion": 1e308}, {"broker_discount": 1.1},
    {"broker_discount": False}, {"broker_discount": 0}, {"broker_discount": "0.6"}, {"broker_discount": -0.5},
    {"price_override": 0}, {"price_override": float("inf")}, {"price_override": True}, {"price_override": 1e308},
    {"adv_override": 1e-307}, {"adv_override": float("nan")}, {"adv_override": -1},
    {"vol_override": 0}, {"vol_override": 1e308}, {"vol_override": True},
    {"side": "SELL", "vol_override": 1, "adv_override": 1},
])
def test_no_silent_changes_to_direction_units_or_model_inputs(monkeypatch, bad):
    monkeypatch.setattr(AC, "get_stock_market_profile", lambda *_: pytest.fail("unnecessary lookup"))
    with pytest.raises(ValueError):
        solve(**bad)


@pytest.mark.parametrize("shares,slices", [(1, 1), (5, 12), (1024, 6), (59001, 60)])
@pytest.mark.parametrize("side,symbol,mode,tax", [
    ("BUY", "2330", "SWING", 0), ("SELL", "2330", "SWING", 0.003),
    ("short_sell", "2317", "DAY_TRADE", 0.0015), ("SELL", "0050", "DAY_TRADE", 0.001),
    ("BUY_TO_COVER", "0050", "SWING", 0),
])
def test_each_subtotal_conserves_whole_shares_and_matches_cash(shares, slices, side, symbol, mode, tax):
    price = 90.0 if symbol == "0050" else 2195.0
    result = solve(symbol=symbol, side=side, total_shares=shares, price_override=price,
                   num_slices=slices, execution_mode=mode)
    assert result.input_source == "SCENARIO" and result.as_of is None
    assert result.overrides == ["price", "adv_20", "vol_daily"]
    assert result.commission_rate == pytest.approx(STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT)
    assert result.sell_tax_rate == tax
    assert result.side == ("SELL" if tax else "BUY")
    assert len(result.slices) == slices
    assert 0 < result.half_life_minutes <= result.total_duration_minutes / 2
    remaining, nominal, charges = shares, 0, 0
    sign = -1 if tax else 1
    for s in result.slices:
        assert 0 <= s.trade_shares <= remaining and int(s.trade_shares) == s.trade_shares
        remaining -= s.trade_shares
        assert s.remaining_shares == remaining
        assert sign * (s.discrete_tick_price - price) >= 0
        amount = round(s.trade_shares * s.discrete_tick_price, 2)
        nominal += amount
        fee = round(max(20, amount * 0.001425 * 0.6), 2) if amount else 0
        assert s.broker_commission == fee
        assert s.transaction_tax == round(amount * tax, 2)
        assert s.total_friction == round(fee + round(amount * tax, 2), 2)
        charges += s.total_friction
    assert remaining == 0
    assert result.gross_notional_twd == round(nominal, 2)
    assert result.total_friction_twd == round(charges, 2)
    assert result.tick_impact_twd == round(sign * (nominal - shares * price), 2)
    assert result.estimated_cash_flow_twd == round(-sign * nominal - charges, 2)
    assert result.estimated_total_cost_twd == round(sign * (nominal - shares * price) + charges, 2)
    assert result.estimated_total_cost_twd >= result.total_friction_twd
    assert result.cost_savings_vs_twap_twd <= 0
    json.dumps(result.to_dict(), allow_nan=False)


@pytest.mark.parametrize("shares", [1, 5, 12, 1000, 999999])
def test_zero_risk_aversion_is_whole_share_twap_with_exact_finite_half_time(shares):
    result = solve(total_shares=shares, risk_aversion=0)
    amounts = [s.trade_shares for s in result.slices]
    assert sum(amounts) == shares and max(amounts) - min(amounts) <= 1
    assert result.kappa == 0 and result.half_life_minutes == 120
    assert result.twap_benchmark_cost_twd == result.expected_cost_twd
    assert result.cost_savings_vs_twap_twd == 0
    for risk in (1e-11, 1e-9, 1e-7):
        est = solve(total_shares=shares, risk_aversion=risk)
        k = est.kappa
        assert k > 0
        assert math.sinh(k * (240 - est.half_life_minutes)) / math.sinh(k * 240) == pytest.approx(.5)


@pytest.fixture(scope="module")
def client():
    from api.routers.terminal import router

    test_app = FastAPI()
    test_app.include_router(router)
    with TestClient(test_app) as http:
        yield http


@pytest.mark.parametrize("bad", [
    {"side": "SLLE"}, {"execution_mode": ""}, {"num_slices": 0}, {"risk_aversion": -5},
    {"total_shares": 0}, {"total_shares": 0.5}, {"broker_discount": 2},
    {"num_slices": 6, "num_intervals": 12}, {"duration_minutes": 100, "time_horizon_mins": 90},
    {"sied": "SELL"}, {"price_override": -1}, {"vol_override": 0},
])
def test_refused_queries_and_bodies_are_client_errors(client, bad):
    values = {**SCENARIO, **bad}
    for response in (client.post(URL, json=values), client.get(URL, params=values)):
        assert response.status_code == 422 and "data" not in response.json()


def test_neither_ambiguous_query_keys_nor_boolean_body_numbers_enter_a_trajectory(client):
    for key in ("total_shares", "adv_override", "num_slices", "broker_discount", "risk_aversion"):
        assert client.post(URL, json={**SCENARIO, key: True}).status_code == 422
    for query in ("side=BUY&side=SELL", "total_shares=NaN", "duration_minutes=inf"):
        assert client.get(URL + "?symbol=2330&" + query).status_code == 422


def test_service_and_both_transports_preserve_model_discount_and_no_cache_across_updates(client, monkeypatch):
    profiles = iter([
        dict(symbol="2330", price=2195.0, adv_20=20_000_000, vol_daily=0.02, as_of="2026-12-18"),
        dict(symbol="2330", price=2200.0, adv_20=20_000_000, vol_daily=0.021, as_of="2026-12-21"),
        None,
    ])
    monkeypatch.setattr(AC, "get_stock_market_profile", lambda *_: next(profiles))
    request = dict(symbol="2330", total_shares=5000)
    first = client.post(URL, json=request).json()["data"]
    assert first["input_source"] == "OBSERVED" and first["as_of"] == "2026-12-18"
    assert first["total_commission_twd"] == solve().total_commission_twd
    assert first["broker_discount"] == DEFAULT_BROKER_DISCOUNT
    next_day = client.get(URL, params=request).json()["data"]
    assert next_day["as_of"] == "2026-12-21" and next_day["initial_price"] == 2200
    missing = client.post(URL, json=request).json()
    assert missing["status"] == "DATA_UNAVAILABLE" and "data" not in missing


def test_explicit_scenarios_never_fetch_profile_and_allow_legacy_fields(client, monkeypatch):
    monkeypatch.setattr(AC, "get_stock_market_profile", lambda *_: pytest.fail("unexpected lookup"))
    args = {**SCENARIO, "num_intervals": 5, "time_horizon_mins": 100, "broker_discount": .8}
    post = client.post(URL, json=args).json()["data"]
    get = client.get(URL, params=args).json()["data"]
    assert post == get == solve(num_slices=5, duration_minutes=100, broker_discount=.8).to_dict()


def test_override_reports_which_inputs_were_supplied(client, observed_terminal_prices):
    data = client.post(URL, json={"symbol": "2330", "price_override": 2200}).json()["data"]
    assert data["input_source"] == "MIXED" and data["overrides"] == ["price"]
    assert data["initial_price"] == 2200 and data["as_of"] == "2026-12-21"

"""The option ladder, smile, measured quotes and Greeks must describe the same expiry."""
from dataclasses import replace
from datetime import date
import json
import math

import pytest

from api.routers import terminal
from core import derivatives_engine as engine, option_chain, paths
from core.options_greeks_engine import OptionsGreeksEngine as Greeks
from core.risk_inputs import DEMO
from core.svi_volatility_surface import SVIVolatilitySurface as SVI


@pytest.fixture
def archive(monkeypatch):
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(option_chain, "settled_session", lambda: date(2026, 12, 24))
    monkeypatch.setattr(engine, "DB_PATH", DEMO / "institutional_demo.db")


def get(route, **kwargs):
    reply = route(**kwargs)
    assert reply.headers["cache-control"] == "no-store"
    return json.loads(reply.body)


def test_ladder_surface_and_greeks_share_one_expiry_and_no_future_prices(archive):
    full = get(terminal.get_terminal_svi_surface_route)
    curve = get(terminal.get_terminal_options_surface_route)
    ladder = get(terminal.get_terminal_derivatives_surface_route)["data"]
    greeks = get(terminal.get_terminal_options_greeks_route)
    for item in (full, ladder, curve, greeks):
        assert item["trade_date"] == "2026-12-22" and item["days_to_expiry"] == 1
        assert item["expiry_date"] == "2026-12-23"
        assert item["tau_years"] == 1/365 and item["forward_source"] == "PUT_CALL_PARITY"
    assert greeks["delta_basis"] == "DISCOUNTED_FORWARD"
    assert greeks["greeks_ladder"] == full["greeks_matrix"]
    assert curve["smile_points"] == full["smile_curve"]["smile_points"]
    assert full["spot_index"] == 38667.49 and full["forward_price"] == ladder["forward_price"]
    assert full["svi_parameters"]["observations"] == 31
    assert curve["is_arbitrage_free"] is full["svi_parameters"]["is_arbitrage_free"] is None
    assert curve["check_scope"] == "SINGLE_EXPIRY_GRID_AND_WINGS"
    assert curve["butterfly_grid_passed"] and curve["roger_lee_satisfied"]
    assert full["svi_parameters"]["iv_rmse_pp"] < 1.
    source = {row["strike"]: row for row in ladder["strikes"]}
    for obs, g in zip(full["observed_ivs"], full["greeks_matrix"], strict=True):
        row = source[obs["strike"]]
        side = "call" if obs["strike"] >= full["forward_price"] else "put"
        assert obs["side"].lower() == side == g["side"].lower()
        assert obs["settlement"] == row[f"{side}_settlement"] and row[f"{side}_vol"] > 0
        assert row[f"{side}_iv_pct"] == pytest.approx(obs["iv"] * 100, abs=.00005)
        assert g["tau"] == 1/365 and g["strike"] == obs["strike"]
    assert curve["smile_points"][0]["strike"] == full["observed_ivs"][0]["strike"]
    assert curve["smile_points"][-1]["strike"] == full["observed_ivs"][-1]["strike"]


@pytest.mark.parametrize("route,params,reason", [
    (terminal.get_terminal_svi_surface_route, {"days_to_expiry": 14}, "NO_MATCHING_EXPIRY"),
    (terminal.get_terminal_options_surface_route, {"tau": .05}, "NO_MATCHING_EXPIRY"),
    (terminal.get_terminal_options_greeks_route, {"rate": float("nan")}, "INVALID_OPTION_RATE"),
    (terminal.get_terminal_options_greeks_route, {"forward": 0}, "INVALID_OPTION_REFERENCE"),
    (terminal.get_terminal_derivatives_surface_route, {"spot_price": 0}, "INVALID_OPTION_REFERENCE"),
    (terminal.get_terminal_derivatives_surface_route, {"expiry": "bad"}, "NO_MATCHING_EXPIRY"),
    (terminal.get_terminal_svi_surface_route, {"expiry": "202706"}, "NO_VERIFIED_FORWARD"),
    (terminal.get_terminal_svi_surface_route, {"num_strikes": 4}, "INVALID_STRIKE_COUNT"),
    (terminal.get_terminal_svi_surface_route, {"as_of_date": "2026-12-21"}, "NO_OPTIONS_FOR_SESSION"),
])
def test_missing_contracts_inputs_or_calibration_evidence_have_no_numbers(archive, route, params, reason):
    assert get(route, **params) == {"status": "DATA_UNAVAILABLE", "available": False, "reason": reason}


def test_invalid_fit_never_returns_the_previous_expiry(archive, monkeypatch):
    full = get(terminal.get_terminal_svi_surface_route, expiry="202701")
    assert full["expiry_date"] == "2027-01-20"
    assert full["smile_curve"]["skew_25d_pct"] is None

    def no_fit(*args):
        raise ValueError("no valid model")

    monkeypatch.setattr(SVI, "calibrate_slice", no_fit)
    assert get(terminal.get_terminal_options_surface_route, expiry="202701")["reason"] == "SVI_FIT_UNAVAILABLE"


def test_a_supplied_scenario_cannot_override_expiry_or_impersonate_observations(archive):
    plan = get(terminal.get_terminal_options_greeks_route, forward=38900., rate=.02, expiry="202612W5")
    assert plan["forward"] == 38900. and plan["forward_source"] == "USER_FORWARD"
    assert plan["tau_years"] == 8/365
    assert plan["greeks_ladder"][0]["tau"] == 8/365
    plan = get(terminal.get_terminal_svi_surface_route, spot_price=38500.)
    assert plan["forward_source"] == "USER_SPOT_ZERO_DIVIDEND" and plan["spot_source"] == "USER_SCENARIO"


@pytest.mark.parametrize("duration", [1/365, .1, 1])
def test_svi_recovers_an_observed_flat_slice_and_calculates_actual_delta_strikes(duration):
    model = SVI()
    p = model.calibrate_slice("flat", 100., duration, [60., 80., 100., 120., 150.], [.12]*5)
    curve = model.get_smile_curve("flat")
    assert p.b == 0 and p.a == pytest.approx(.12**2 * duration)
    assert p.iv_rmse_pp == pytest.approx(0)
    assert curve["atm_vol_pct"] == pytest.approx(12.) and curve["skew_25d_pct"] == pytest.approx(0)
    for side, sign in (("call", 1), ("put", -1)):
        strike = curve[f"{side}_25d_strike"]
        g = Greeks.calculate_greeks(p.forward, strike, duration, .12)
        assert getattr(g, side + "_delta") == sign * .25
    for bad in (replace(p, b=-.2), replace(p, b=2.1), replace(p, rho=1.), replace(p, sigma=0),
                replace(p, m=float("nan"))):
        assert not model.verify_roger_lee_boundary(bad)
        assert not model.verify_butterfly_arbitrage(bad)
    assert not model.verify_butterfly_arbitrage(replace(p, a=-.1))
    assert not model.verify_butterfly_arbitrage(p, [])


def test_narrow_slice_has_no_invented_skew_or_volatility_floor():
    model = SVI()
    p = model.calibrate_slice("narrow", 100., 1/365., [99.98, 99.99, 100., 100.01, 100.02], [.03]*5)
    curve = model.get_smile_curve("narrow")
    assert curve["skew_25d_pct"] is None and curve["put_25d_strike"] is None
    assert curve["atm_vol_pct"] == pytest.approx(3.)
    for strike, tau in ((0., 1/365.), (100., 0.), (100., .05)):
        with pytest.raises(ValueError):
            model.implied_volatility(strike, 100., tau, p)
    with pytest.raises(ValueError):
        model.implied_volatility(100., 100., p.tau, replace(p, a=-.01))


@pytest.mark.parametrize("strikes,ivs", [
    ([], []), ([1, 2, 3], [.2]*3), ([80, 90, 100, 110, 120], [.2]*4),
    ([80, 90, 90, 110, 120], [.2]*5), ([80, 90, 100, 110, 120], [.2]*4+[0]),
    ([80, 90, 100, 110, 120], [.2]*4+[float("nan")]), ([100, 110, 120, 130, 140], [.2]*5),
])
def test_svi_rejects_a_bad_sample_and_removes_any_prior_fit(strikes, ivs):
    model = SVI()
    model.calibrate_slice("x", 100., .05, [80, 90, 100, 110, 120], [.23]*5)
    with pytest.raises(ValueError):
        model.calibrate_slice("x", 100., .05, strikes, ivs)
    assert model.get_smile_curve("x")["status"] == "DATA_UNAVAILABLE"


def test_greeks_reconcile_with_finite_differences_and_discounted_parity():
    f, k, t, v, r = 38000., 38100., .03, .2, .016
    result = Greeks.calculate_greeks(f, k, t, v, rate=r)
    discount = math.exp(-r*t)

    def price(x, vol=v, time=t):
        return engine._bs_price(x*math.exp(-r*time), k, time, vol, r, True)

    assert result.call_price - result.put_price == pytest.approx(discount*(f-k), abs=.01)
    assert result.call_delta - result.put_delta == pytest.approx(discount, abs=.0001)
    assert result.call_delta == pytest.approx((price(f+1)-price(f-1))/2, abs=5e-5)
    assert result.gamma == pytest.approx(price(f+1)-2*price(f)+price(f-1), abs=5e-7)
    assert result.vega == pytest.approx((price(f, v+.0001)-price(f, v-.0001))/.02, abs=.005)
    assert result.call_theta == pytest.approx((price(f, time=t-.00001)-price(f, time=t+.00001))/.00002/365, abs=.005)


def test_greeks_do_not_clip_bad_inputs_or_shorten_a_misaligned_chain():
    for val in (0., -.001, float("nan"), True):
        with pytest.raises(ValueError):
            Greeks.calculate_greeks(38000., 37000., val, .2)
        with pytest.raises(ValueError):
            Greeks.calculate_greeks(38000., 37000., .02, val)
    with pytest.raises(ValueError):
        Greeks.calculate_chain_greeks(38000., .02, [37000., 37500.], [.23])
    with pytest.raises(ValueError):
        Greeks.calculate_chain_greeks(38000., .02, [37000.], [.23], dwdk_list=[])
    with pytest.raises(ValueError):
        Greeks.extract_forward_from_parity(38000., 0., 100., .02)
    with pytest.raises(ValueError):
        Greeks.construct_forward(38000., .02, discrete_dividends_pv=38000.)

"""Convertible research never promotes a theoretical price into an observation."""
from datetime import date
import json
import math

import pytest
from fastapi.testclient import TestClient

from core import convertible_bond_engine as bonds
from core.cb_arbitrage_advanced import AdvancedCBArbitrageEngine
from core.cb_arbitrage_engine import CBArbitrageEngine
from core.db_helper import db_session
from core.trading_constants import SWING_TAX_RATE


DAY = "2026-12-21"
NEXT = "2026-12-22"
ISSUE = dict(underlying_code="2330", cb_code="23301", cb_name="A",
             conversion_price=80, cb_market_price=120, quote_date=DAY, maturity_date="2027-12-21")
API = "/api/terminal/cb_greeks/2330"


@pytest.fixture
def files(tmp_path, monkeypatch):
    db = tmp_path / "institutional.db"
    path = tmp_path / "taiwan_convertible_bonds.json"
    monkeypatch.setattr(bonds, "reporting_day", lambda: NEXT)
    monkeypatch.setattr(bonds, "CB_FILE", path)
    monkeypatch.setattr(bonds, "INST_DB_PATH", db)
    with db_session(db) as conn:
        conn.execute("CREATE TABLE daily_quotes(code TEXT,date TEXT,close REAL)")
        conn.executemany("INSERT INTO daily_quotes VALUES (?,?,?)", [
            ("2330", DAY, 100), ("2330", NEXT, 108), ("2330", "2026-12-23", 117),
            ("2454", NEXT, 90),
        ])
    return path, db


@pytest.fixture
def client(files):
    from app import app
    return TestClient(app)


def test_same_session_terms_and_unknown_issuer(files):
    path, db = files
    adapter = CBArbitrageEngine(path, db)
    assert adapter.get_cb_analysis_for_stock("2330")["has_cb"] is None
    assert adapter.get_latest_spot_price("2330.TWO") == {"date": NEXT, "close": 108}
    path.write_text(json.dumps([dict(ISSUE, next_put_date=NEXT, put_price=120)]))
    row, = adapter.scan_market_wide_cb_radar()
    assert row["spot_price"] == 100 and row["quote_date"] == DAY
    assert row["parity_price"] == 125 and row["cpr_pct"] == -4
    assert row["state"] == "DISCOUNT" and row["arbitrage_flag"] is False
    assert row["days_to_maturity"] == 365 and row["days_to_put"] == 1 and row["put_ytm_pct"] == 0
    assert row["is_secured"] is row["credit_rating"] is row["bond_floor"] is None
    assert row["synergy_score"] is row["call_trigger_price"] is None
    rep = adapter.get_cb_analysis_for_stock("2330.TW")
    assert rep["top_cb"] == row and rep["sbl_info"]["sbl_balance"] is None
    assert rep["sbl_info"]["arbitrage_loop_status"] == "UNVERIFIED"
    assert adapter.get_cb_analysis_for_stock("2454")["cb_count"] is None
    path.write_text("[]")
    assert adapter.get_cb_analysis_for_stock("2330")["has_cb"] is None


@pytest.mark.parametrize("bad", [
    None, {}, dict(ISSUE, cb_code=""), dict(ISSUE, cb_market_price=None),
    dict(ISSUE, conversion_price=True), dict(ISSUE, cb_market_price=-5),
    dict(ISSUE, cb_market_price=math.nan), dict(ISSUE, conversion_price=math.inf),
    dict(ISSUE, maturity_date=DAY), dict(ISSUE, maturity_date="2026-12-20"),
    dict(ISSUE, quote_date="2026-12-23"), dict(ISSUE, quote_date="2026-12-19"),
    dict(ISSUE, quote_date="2026-02-30"), dict(ISSUE, quote_date=None),
    dict(ISSUE, underlying_code="2454"),
])
def test_unpaired_reports_are_never_priced(files, bad):
    path, _ = files
    path.write_text(json.dumps([bad]))
    summary = bonds.ConvertibleBondEngine().get_market_cb_dashboard()
    assert summary["status"] == "DATA_UNAVAILABLE" and summary["rejected"] == 1
    assert summary["discount_count"] is summary["as_of_date"] is None
    assert summary["bonds"] == [] and summary["arbitrage_count"] is None


@pytest.mark.parametrize("invalid", ["malformed", "{}", json.dumps([ISSUE, ISSUE])])
def test_bad_registry_does_not_invent_an_empty_market(files, invalid):
    files[0].write_text(invalid)
    assert bonds.ConvertibleBondEngine().get_market_cb_dashboard()["reason"] == "INVALID_REPORT"


def test_ambiguous_daily_records_do_not_cross_join(files):
    path, db = files
    path.write_text(json.dumps([ISSUE]))
    with db_session(db) as conn:
        conn.executemany("INSERT INTO daily_quotes VALUES ('2330',?,110)", [(DAY,), (NEXT,)])
    engine = bonds.ConvertibleBondEngine()
    assert engine.latest_spot("2330") is None
    assert engine.get_market_cb_dashboard()["reason"] == "NO_MATCHING_CLOSE"


def test_issue_identity_and_date_are_binding(files, client):
    files[0].write_text(json.dumps([ISSUE, dict(ISSUE, cb_code="23302", conversion_price=100)]))
    assert client.get(API).status_code == 409
    assert client.get(API + "?cb_code=24541").status_code == 404
    assert client.get(API + "?cb_code=23301&conversion_price=100&maturity_date=2027-12-21").status_code == 422
    assert client.get(API + "?cb_code=23302&quote_date=" + NEXT).status_code == 409
    plans = [client.get(API + "?cb_code=" + code).json()["data"] for code in ("23301", "23302")]
    assert [p["greeks_summary"]["conversion_parity"] for p in plans] == [125, 100]
    assert [p["greeks_summary"]["parity_premium_pct"] for p in plans] == [-4, 20]
    for p in plans:
        assert p["quote_date"] == DAY and p["basis"] == "PAIRED_CLOSE"
        assert p["greeks_summary"]["stock_price"] == 100 and p["days_to_maturity"] == 365
        assert p["scenario_premium_pct"] is None
    assert client.get("/api/terminal/convertible_bonds_market").json()["discount_count"] == 1


def test_scenario_is_separate_from_observations(client):
    assert client.get(API).status_code == 404
    row = client.get("/api/terminal/convertible_bonds/2330").json()
    assert row["reason"] == "NO_REGISTRY" and row["reference_close"]["date"] == NEXT
    params = dict(conversion_price=90, maturity_date="2026-12-23", quote_date=NEXT)
    plan = client.get(API, params=params).json()["data"]
    assert plan["cb_code"] is None and plan["basis"] == "SCENARIO"
    assert plan["days_to_maturity"] == plan["cost_model"]["borrow_days"] == 1
    assert plan["scenario_premium_pct"] is None
    priced = client.get(API, params={**params, "reference_price": 114}).json()["data"]
    assert priced["scenario_premium_pct"] == -5
    assert priced["greeks_summary"] == plan["greeks_summary"]
    assert priced["greeks_summary"]["cb_market_price"] is priced["greeks_summary"]["parity_premium_pct"] is None
    assert priced["greeks_summary"]["time_to_maturity_years"] == 1 / 365


@pytest.mark.parametrize("bad", [
    {"holding_cb_bonds": 0}, {"holding_cb_bonds": -1}, {"holding_cb_bonds": 2.5},
    {"conversion_price": "NaN"}, {"conversion_price": 0}, {"dividend_yield": -1},
    {"credit_spread": "inf"}, {"volatility": -1}, {"volatility": 0}, {"volatility": "NaN"},
    {"reference_price": 0}, {"reference_price": "nan"}, {"maturity_date": NEXT},
    {"cb_code": "BAD", "volatility": -1, "holding_cb_bonds": 0},
])
def test_invalid_input_never_clamps_to_a_position(client, bad):
    params = dict(conversion_price=100, maturity_date="2027-12-22")
    response = client.get(API, params={**params, **bad})
    assert response.status_code == 422 and "data" not in response.json()


def test_greeks_against_finite_differences_and_missing_market_price():
    model = AdvancedCBArbitrageEngine()
    def mark(spot=132, sigma=0.32, days=410):
        return model.calculate_cb_greeks(spot, 144, days / 365, sigma)["theoretical_price"]
    base = model.calculate_cb_greeks(132, 144, 410 / 365, 0.32)
    assert base["cb_market_price"] is base["parity_premium_pct"] is base["floor_premium_pct"] is None
    assert base["theoretical_price"] > base["bond_floor"] > 0
    g = base["greeks"]
    assert g["bond_delta"] == pytest.approx((mark(132.2) - mark(131.8)) / 0.4, abs=1e-5)
    assert g["bond_gamma"] == pytest.approx((mark(132.2) + mark(131.8) - 2 * mark()) / .04, abs=5e-5)
    assert g["bond_vega"] == pytest.approx((mark(sigma=.321) - mark(sigma=.319)) / .2, abs=1e-5)
    assert g["bond_theta_daily"] == pytest.approx((mark(days=409) - mark(days=411)) / 2, abs=1e-6)


def test_full_revaluation_and_actual_coverage():
    model = AdvancedCBArbitrageEngine()
    one = model.compute_delta_neutral_hedge_plan("2330", None, 1, 262, 250, 1)
    assert one["hedge_ratio_pct"] == 0 and one["executable_short_shares"] == 0
    assert one["delta"] > 0 and one["delta_shares"] == one["residual_unhedged_shares"]
    plan = model.compute_delta_neutral_hedge_plan("2330", None, 10, 262, 250, 1)
    assert plan["executable_short_shares"] == 2000
    assert plan["residual_unhedged_shares"] == pytest.approx(4000 * plan["delta"] - 2000)
    assert plan["hedge_ratio_pct"] == pytest.approx(200000 / plan["delta_shares"], abs=1e-4)
    for row in plan["convexity_scenarios"]:
        new = model.calculate_cb_greeks(row["simulated_stock_price"], 250, 1)["theoretical_price"]
        assert row["cb_leg_pnl_twd"] == pytest.approx(
            10000 * (new - plan["greeks_summary"]["theoretical_price"]), abs=.02)
        assert row["charges_twd"]["stock_sell_tax"] == round(262 * 2000 * SWING_TAX_RATE, 2)
        assert row["friction_cost_twd"] == round(sum(row["charges_twd"].values()), 2)
        assert row["net_portfolio_pnl_twd"] == round(row["cb_leg_pnl_twd"] + row["stock_short_leg_pnl_twd"]
                                                     - row["friction_cost_twd"], 2)


@pytest.mark.parametrize("value", [None, False, 0, -1, math.nan, math.inf, 10**500])
def test_no_automatic_one_year_or_par_prices(value):
    model = AdvancedCBArbitrageEngine()
    for idx in range(4):
        args = [100, 100, 1, .2]
        args[idx] = value
        with pytest.raises(ValueError):
            model.calculate_cb_greeks(*args)
    with pytest.raises(ValueError):
        model.compute_delta_neutral_hedge_plan("2330", None, 1)

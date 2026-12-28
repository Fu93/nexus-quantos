"""One actual expiry, one reference date, and OI statistics for all strike pairs."""
from contextlib import closing
from datetime import date
import json
import math
import sqlite3

import pytest

from core import option_chain as chain, paths
from core.derivatives_engine import DerivativesEngine, bs_implied_vol, _bs_price, observed_iv_rows
from core.option_chain import OptionDataError, load_chain
from core.risk_inputs import DEMO

ARCHIVE = DEMO / "institutional_demo.db"


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(chain, "settled_session", lambda: date(2026, 12, 24))


def test_entire_expiry_reconciles_to_the_original_exchange_rows():
    data = DerivativesEngine(ARCHIVE).build_options_surface().to_dict()
    assert data["trade_date"] == "2026-12-22"
    assert data["expiry_date"] == "2026-12-23" and data["days_to_expiry"] == 1
    assert data["contract_month"] == "202612W4" and data["tau_years"] == 1/365
    assert data["spot_index"] == 38667.49 and data["spot_source"] == "TWSE_CLOSE"
    assert data["forward_source"] == "PUT_CALL_PARITY" and data["parity_pairs"] == 5
    assert data["forward_price"] == pytest.approx(38694.99759)
    assert len(data["available_series"]) == 9 and len(data["strikes"]) == data["strike_count"] == 169
    assert data["total_call_oi"] == 77220 and data["total_put_oi"] == 42904
    assert data["total_call_volume"] == 154404 and data["total_put_volume"] == 127586
    assert data["pc_ratio_oi"] == 55.56 and data["pc_ratio_volume"] == 82.63
    assert data["call_wall_oi"] == 12786 and data["call_wall_strike"] == 42900
    assert data["put_wall_oi"] == 2802 and data["put_wall_strike"] == 38000
    assert data["max_pain_strike"] == 38000 and data["min_pain_value_twd"] == 1449707500.
    for row in data["strikes"]:
        payout = sum(
            50 * (r["call_oi"] * max(0, row["strike"] - r["strike"]) +
                  r["put_oi"] * max(0, r["strike"] - row["strike"]))
            for r in data["strikes"]
        )
        assert row["total_loss_pain"] == payout
    json.dumps(data, allow_nan=False)


def test_each_observed_maturity_is_distinct_and_can_be_requested_explicitly():
    engine = DerivativesEngine(ARCHIVE)
    data = load_chain(ARCHIVE)
    for series in data.series:
        result = engine.build_options_surface(days_to_expiry=series["days"]).to_dict()
        assert result["contract_month"] == series["code"] and result["expiry_date"] == series["expiry"]
        assert result["total_call_volume"] + result["total_put_volume"] == series["volume"]
        assert result["days_to_expiry"] == (date.fromisoformat(series["expiry"]) - date.fromisoformat(data.day)).days
    assert load_chain(ARCHIVE, expiry="2026-12-30").code == "202612W5"
    assert load_chain(ARCHIVE, tau=29 / 365).code == "202701"
    assert load_chain(ARCHIVE, spot=38700).forward_source == "USER_SPOT_ZERO_DIVIDEND"
    assert load_chain(ARCHIVE, forward=38800).forward == 38800


def test_lack_of_pairs_preserves_open_interest_but_cannot_create_an_iv():
    data = DerivativesEngine(ARCHIVE).build_options_surface(expiry="202706").to_dict()
    assert data["forward_price"] is None and data["max_pain_strike"] is not None
    assert all(row["call_delta"] is None and row["put_iv_pct"] is None for row in data["strikes"])
    with pytest.raises(OptionDataError, match="NO_VERIFIED_FORWARD"):
        observed_iv_rows(load_chain(ARCHIVE, expiry="202706"), 15)


def test_tampered_missing_or_other_day_index_does_not_change_the_reference(tmp_path, monkeypatch):
    assert chain.reference_close("2026-12-18") is None
    data = json.loads(chain.REFERENCE.read_text(encoding="utf-8"))
    data["row"][-1] = "30,000.00"
    path = tmp_path / "ref.json"
    monkeypatch.setattr(chain, "REFERENCE", path)
    assert load_chain(ARCHIVE).spot is None
    path.write_text(json.dumps(data))
    result = load_chain(ARCHIVE)
    assert result.spot is None and result.forward_source == "PUT_CALL_PARITY"
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr("core.risk_inputs.dated_index_close", lambda **kw: ("2026-12-18", 38437.38))
    assert load_chain(ARCHIVE).spot is None


@pytest.mark.parametrize("args,reason", [
    ({"as_of": "2026-12-22T12:00"}, "INVALID_OPTION_DATE"),
    ({"as_of": "2026-12-21"}, "NO_OPTIONS_FOR_SESSION"),
    ({"as_of": "2026-12-26"}, "INVALID_OPTION_DATE"),
    ({"expiry": "202612W6"}, "NO_MATCHING_EXPIRY"),
    ({"days": 14}, "NO_MATCHING_EXPIRY"),
    ({"days": -1}, "INVALID_OPTION_MATURITY"),
    ({"days": True}, "INVALID_OPTION_MATURITY"),
    ({"tau": 0.05}, "NO_MATCHING_EXPIRY"),
    ({"tau": float("inf")}, "INVALID_OPTION_MATURITY"),
    ({"rate": float("nan")}, "INVALID_OPTION_RATE"),
    ({"spot": 0.}, "INVALID_OPTION_REFERENCE"),
    ({"forward": True}, "INVALID_OPTION_REFERENCE"),
    ({"forward": 38000., "spot": 38500.}, "AMBIGUOUS_OPTION_REFERENCE"),
])
def test_selection_refuses_unobserved_or_invalid_inputs(args, reason):
    with pytest.raises(OptionDataError, match=reason):
        load_chain(ARCHIVE, **args)


def _custom(path, mutate=None):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE taifex_options_daily (trade_date,contract_month,expiry_date,strike,option_type,"
                    "volume, open_interest, settlement_price)")
        con.executemany("INSERT INTO taifex_options_daily VALUES (?,?,?,?,?,?,?,?)", [
            ("2026-12-22", "202612W4", "20261223", k, side, 1, 10, 100)
            for k in [38600, 38700, 38800] for side in ["Call", "Put"]
        ])
        if mutate:
            con.execute(mutate)
    return DerivativesEngine(path)


@pytest.mark.parametrize("stmt,reason", [
    ("DELETE FROM taifex_options_daily WHERE rowid=1", "INCOMPLETE_OPTION_PAIRS"),
    ("INSERT INTO taifex_options_daily SELECT * FROM taifex_options_daily WHERE rowid=1", "DUPLICATE_OPTION"),
    ("UPDATE taifex_options_daily SET expiry_date='20261230' WHERE rowid=2", "INCONSISTENT_EXPIRY"),
    ("UPDATE taifex_options_daily SET expiry_date='20261222'", "NO_MATCHING_EXPIRY"),
    ("UPDATE taifex_options_daily SET expiry_date='2026-13-23'", "INVALID_OPTION_EXPIRY"),
    ("UPDATE taifex_options_daily SET contract_month='?'", "INVALID_OPTION_CONTRACT"),
    ("UPDATE taifex_options_daily SET option_type='Buy'", "INVALID_OPTION_STRIKE"),
    ("UPDATE taifex_options_daily SET volume=-1", "INVALID_OPTION_COUNTS"),
    ("UPDATE taifex_options_daily SET open_interest=1.5", "INVALID_OPTION_COUNTS"),
    ("UPDATE taifex_options_daily SET settlement_price=-1", "INVALID_OPTION_PREMIUM"),
])
def test_never_fill_gaps_in_the_option_book(stmt, reason, tmp_path):
    with pytest.raises(OptionDataError, match=reason):
        _custom(tmp_path / "opt.db", stmt).build_options_surface()


@pytest.mark.parametrize("oi", ["NULL", "0"])
def test_unknown_oi_no_call_volume_or_missing_premium_stays_distinct_from_real_zero(tmp_path, oi):
    engine = _custom(tmp_path / "opt.db", f"UPDATE taifex_options_daily SET open_interest={oi}, "
                     "volume=0, settlement_price=0 WHERE option_type='Call'")
    data = engine.build_options_surface().to_dict()
    assert data["total_call_oi"] == (None if oi == "NULL" else 0)
    assert data["pc_ratio_volume"] is None and data["total_call_volume"] == 0
    assert data["total_put_oi"] == 30 and not data["oi_complete"]
    assert data["min_payout_strikes"] == []
    for name in ("pc_ratio_oi", "call_wall_strike", "max_pain_strike", "min_pain_value_twd"):
        assert data[name] is None
    for row in data["strikes"]:
        assert row["total_loss_pain"] is row["call_iv_pct"] is row["put_delta"] is None
        assert not row["is_max_pain"] and not row["is_call_wall"]


@pytest.mark.parametrize("call", [False, True])
@pytest.mark.parametrize("tau,iv", [(1/365., .09), (.5, .23), (1., 1.7), (1/365., 4.)])
def test_implied_volatility_reprices_each_valid_premium(call, tau, iv):
    spot, strike, r = 38000., 38100., .016
    premium = _bs_price(spot, strike, tau, iv, r, call)
    assert bs_implied_vol(spot, strike, tau, premium, r, call) == pytest.approx(iv, rel=1e-7)
    c = _bs_price(spot, strike, tau, iv, r, True)
    p = _bs_price(spot, strike, tau, iv, r, False)
    assert c - p == pytest.approx(spot - strike * math.exp(-r * tau))


@pytest.mark.parametrize("premium", [0., -1., 50., 40000., float("nan"), float("inf"), True])
def test_no_implied_volatility_outside_arbitrage_bounds(premium):
    with pytest.raises(OptionDataError):
        bs_implied_vol(40000., 38000., 1/365., premium)


def test_missing_db_unusable_quotes_and_mismatched_payout_counts(tmp_path):
    with pytest.raises(OptionDataError, match="NO_OPTION_DATABASE"):
        load_chain(tmp_path / "absent.db")
    path = tmp_path / "empty.db"
    path.touch()
    with pytest.raises(OptionDataError, match="OPTION_HISTORY_UNAVAILABLE"):
        load_chain(path)
    with pytest.raises(OptionDataError, match="INCOMPLETE_OPEN_INTEREST"):
        DerivativesEngine.calculate_max_pain([1], [1, 2], [1])
    with pytest.raises(OptionDataError, match="INSUFFICIENT_OTM_QUOTES"):
        _custom(tmp_path / "test.db").get_empirical_options_iv_slice()
    with pytest.raises(OptionDataError, match="INVALID_STRIKE_COUNT"):
        observed_iv_rows(load_chain(ARCHIVE), 1)

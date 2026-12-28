"""Cash instruments, futures, and the two sides of a dated quote must stay distinct."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import app
from api.services import terminal_arbitrage_service as arb
from api.services.terminal_arbitrage_service import TerminalArbitrageService as service
from core import data_provider, taifex_fetcher
from core.data_provider import DataProvider
from core.db_helper import db_session
from core.etf_basket_arbitrage import ETFBasketArbitrageEngine
from core.trading_constants import INDEX_FUTURES_TAX_RATE

PATH = "/api/terminal/statarb/etf_arbitrage_bands"


@pytest.fixture
def client():
    with TestClient(app) as session:
        yield session


@pytest.mark.parametrize("key,bad", [
    ("basket_spot", 0), ("futures_price", False), ("futures_price", "NaN"),
    ("days_to_expiry", 0), ("days_to_expiry", 3.9), ("days_to_expiry", -1),
    ("tracking_error_bps", -5), ("expected_dividend_points", -1), ("expected_dividend_points", 20000),
])
def test_invalid_scenario_has_no_quote_or_trading_action(client, key, bad):
    payload = {"basket_spot": 20000, "futures_price": 20050, key: bad}
    response = client.post(PATH, json=payload)
    assert response.status_code == 422 and "arbitrage" not in response.json()


@pytest.mark.parametrize("price,side", [(18000, "REVERSE_CASH_AND_CARRY_ARBITRAGE"),
                                         (20000, "NEUTRAL"), (22000, "CASH_AND_CARRY_ARBITRAGE")])
def test_scenario_futures_costs_both_sides_and_tracking_error(client, price, side):
    result = client.post(PATH, json={
        "basket_spot": 20000, "futures_price": price, "days_to_expiry": 12, "tracking_error_bps": 8,
    }).json()
    assert result["scenario_only"] is True
    assert result["assumptions"]["tracking_error_bps"]["source"] == "caller"
    bands = result["arbitrage"]
    assert bands["signal"] == side and bands["actual_basis"] == price - 20000
    tax = INDEX_FUTURES_TAX_RATE * (price + bands["reference_exit_points"])
    assert bands["futures_tax_points"] == pytest.approx(tax, abs=0.0001)
    assert bands["futures_fee_points"] == 2 * 50 / 200
    assert bands["futures_round_trip_points"] == pytest.approx(tax + 0.5 + 1.0, abs=0.0001)
    assert bands["tracking_error_points"] == 16
    assert bands["lower_band_cost_points"] > bands["upper_band_cost_points"]


@pytest.mark.parametrize("key,bad", [
    ("basket_spot", float("nan")), ("futures_price", float("inf")), ("tracking_error_bps", float("nan")),
    ("adv_basket", 0), ("order_size_basket", -1), ("daily_vol", -0.2), ("days_to_expiry", True),
])
def test_cost_engine_rejects_bad_inputs_even_outside_http(key, bad):
    with pytest.raises(ValueError):
        ETFBasketArbitrageEngine().compute_arbitrage_bands(**{
            "basket_spot": 20000, "futures_price": 20010, "days_to_expiry": 15, key: bad,
        })


@pytest.mark.parametrize("prices,dates", [
    ([100], ["2026-01-02", "2026-01-05"]), ([100, 200], ["2026-01-02"]),
    ([100, 200], ["2026-01-05", "2026-01-05"]),
    ([100, 200], ["2026-01-05", "2026-01-02"]),
    ([100, 200], ["2026-01-05", "bad"]),
    ([float("inf")], ["2026-01-05"]), ([float("nan")], ["2026-01-05"]),
    ([True], ["2026-01-05"]), ([None], ["2026-01-05"]),
])
def test_corrupted_price_cache_must_not_be_aligned_from_the_tail(monkeypatch, prices, dates):
    monkeypatch.setattr(DataProvider, "get_name_map", lambda: {})
    monkeypatch.setattr(DataProvider, "_load_cached_kline",
                        lambda code, boards: ({"dates": dates, "c": prices}, ".TW"))
    assert DataProvider.get_cached_close_series("0050") is None


def test_two_dated_closes_and_no_future_quote_do_not_imply_basis(client, monkeypatch, tmp_path):
    monkeypatch.setattr(data_provider, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(DataProvider, "get_name_map", lambda: {})
    monkeypatch.setattr(DataProvider, "_load_cached_kline", lambda code, boards: (None, None))
    with db_session(tmp_path / "institutional.db") as conn:
        conn.execute("CREATE TABLE daily_quotes (code, date, close)")
        conn.executemany("INSERT INTO daily_quotes VALUES (?, ?, ?)", [
            ("0050", "2026-01-05", 105), ("0050", "2026-01-02", 100), ("0051", "2026-01-02", 54),
        ])
    report = client.get("/api/terminal/statarb/etf_monitor").json()
    assert report["basis_available"] is False and not report["etf_monitors"]
    assert report["txf_reference_price"] is report["days_to_expiry"] is None
    a, b, c, *_ = report["etf_quotes"]
    assert a["change_pct"] == 5 and a["as_of"] == "2026-01-05" and a["prior_date"] == "2026-01-02"
    assert b["change_pct"] is None and b["etf_market_price"] == 54
    assert c["as_of"] is c["etf_market_price"] is c["change_pct"] is None


def test_cross_market_does_not_overwrite_zero_or_substitute_taiex(monkeypatch):
    monkeypatch.setattr(arb, "FROZEN_DEMO", False)
    monkeypatch.setattr(taifex_fetcher, "get_tx_night_session", lambda: {"status": "OK", "close": 18700})
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("Unexpected Yahoo call"))
    report = service.get_cross_market_arbitrage(leader_change_pct=0.0)
    assert report["status"] == "DATA_UNAVAILABLE" and report["missing"] == ["laggard_ref_price"]
    assert report["input_provenance"]["leader_change_pct"] == "caller"
    monkeypatch.setattr(taifex_fetcher, "get_tx_night_session",
                        lambda: {"status": "OK", "close": 18700, "reference_price": 18500})
    report = service.get_cross_market_arbitrage(leader_change_pct=0.0)
    assert report["status"] == "success"
    assert report["input_provenance"]["laggard_ref_price"] == "TAIFEX_NIGHT"
    missing = service.get_cross_market_arbitrage(leader_change_pct=1, laggard_name="OTHER")
    assert missing["missing"] == ["laggard_price", "laggard_ref_price"]


def test_night_scenario_cannot_use_the_market_price_as_its_own_baseline(monkeypatch):
    monkeypatch.setattr(arb, "FROZEN_DEMO", False)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("Unexpected market read"))
    args = dict(tsm_adr=150, night_tx=20150, fx=32)
    result = service.compute_night_tx_arbitrage(**args)
    assert result["missing"] == ["reference_tx"] and "arbitrage" not in result
    with pytest.raises(HTTPException):
        service.compute_night_tx_arbitrage(**args, reference_tx=float("inf"))
    monkeypatch.setattr(DataProvider, "get_kline", lambda *a, **kw: SimpleNamespace(closes=[950]))
    custom = service.compute_night_tx_arbitrage(**args, reference_tx=20000, nasdaq_pct=0)
    assert custom["reference_tx"] == 20000 and custom["reference_tx_source"] == "caller"
    assert custom["assumptions"]["nasdaq_pct"] == {"source": "caller", "value": 0}
    monkeypatch.setattr(arb, "FROZEN_DEMO", True)
    assert service.compute_night_tx_arbitrage()["status"] == "DATA_UNAVAILABLE"


@pytest.mark.parametrize("diff,reference", [(None, None), ("-", None), ("0", 20500), ("-100", 20600)])
def test_future_reference_requires_change_from_the_quoted_contract(monkeypatch, diff, reference):
    import json
    import io

    rows = [
        {"SymbolID": "TXO", "CTotalVolume": "90000", "CLastPrice": "230"},
        {"SymbolID": "TXF-P", "CTotalVolume": "70000", "CLastPrice": "10"},
        {"SymbolID": "TXF202603", "CTotalVolume": "0", "CLastPrice": "20300"},
        {"SymbolID": "TXF202604", "CTotalVolume": "4,123", "CLastPrice": "20,500", "CDiff": diff},
    ]
    body = json.dumps({"RtData": {"QuoteList": rows}}).encode("utf-8")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: io.BytesIO(body))
    quote = taifex_fetcher.fetch_tx_night_mis()
    assert quote["reference_price"] == reference
    assert quote["symbol"] == "TXF202604" and quote["volume"] == 4123
    assert quote["open"] is quote["high"] is quote["low"] is None

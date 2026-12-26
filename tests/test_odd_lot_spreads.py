"""An absent quote cannot be interpreted as a flat, executable spread."""
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from app import app
from core import market_streamer
from core.data_provider import DataProvider
from core.odd_lot_arbitrage import OddLotArbitrageEngine
from core.trading_constants import INDEX_FUTURES_TAX_RATE


@pytest.fixture
def sparse_books(monkeypatch):
    def book(code):
        return SimpleNamespace(get_snapshot=lambda: {
            "data_quality": "EOD_SNAPSHOT", "current_price": 104 if code == "2330" else float("nan"),
        })

    monkeypatch.setattr(market_streamer, "get_order_book", book)
    monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: (
        SimpleNamespace(closes=[550]) if code == "2454" else None
    ))


def test_one_missing_instrument_does_not_break_the_entire_watchlist(sparse_books):
    client = TestClient(app)
    response = client.get("/api/terminal/oddlot_market_radar")
    assert response.status_code == 200
    data = response.json()
    by_code = {row["symbol"]: row for row in data["radar"]}
    assert data["priced_count"] == 0 and data["count"] == len(by_code)
    assert by_code["2330"]["lot_price"] == 104
    assert by_code["2454"]["lot_price_source"] == "EOD_CLOSE"
    assert by_code["3035"]["missing"] == ["lot_price", "odd_price"]
    for row in by_code.values():
        assert row["available"] is False and row["is_profitable"] is None
        for field in ("spread_bps", "total_friction_bps", "net_profit_twd", "net_spread_bps"):
            assert row[field] is None

    data = client.get("/api/terminal/oddlot_arbitrage/3035?odd_price=100").json()["data"]
    assert data["odd_price"] == 100
    assert data["lot_price"] is None and data["lot_price_source"] == "DATA_UNAVAILABLE"
    assert data["missing"] == ["lot_price"] and data["signal"] == "LOT_PRICE_UNAVAILABLE"
    assert data["friction_breakdown"]["securities_tax_sell_twd"] is None


def test_missing_price_is_distinct_from_an_identical_pair_of_quotes(sparse_books):
    engine = OddLotArbitrageEngine()
    result = engine.calculate_arbitrage_spread("2330")
    assert result["spread_bps"] is None and result["price_diff_twd"] is None
    assert result["friction_breakdown"]["total_friction_twd"] is None
    priced = engine.calculate_arbitrage_spread("2330", odd_price=104)
    assert priced["available"] and priced["spread_bps"] == 0
    assert priced["net_profit_twd"] < 0 and not priced["is_arbitrage_profitable"]
    assert engine.evaluate_market_odd_lot_radar([]) == []


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0", "-10", "1e308"])
@pytest.mark.parametrize("field", ["lot_price", "odd_price"])
def test_bad_manual_prices_are_rejected_not_replaced(field, value, sparse_books):
    args = {"lot_price": "100", "odd_price": "101", field: value}
    reply = TestClient(app).get("/api/terminal/oddlot_arbitrage/2330", params=args)
    assert reply.status_code == 422


@pytest.mark.parametrize("board,odd,direction", [(100, 101, "ODD_PREMIUM"), (101, 100, "ODD_DISCOUNT")])
def test_manual_scenario_considers_both_commissions_and_tax(board, odd, direction):
    response = TestClient(app).get(
        "/api/terminal/oddlot_arbitrage/2330", params={"lot_price": board, "odd_price": odd},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["available"] and data["signal"].startswith(direction)
    assert data["lot_price_source"] == data["odd_price_source"] == "caller"
    assert data["net_profit_twd"] == 616.80
    assert data["net_spread_bps"] == round(616.80 / (board * 1000) * 10000, 2)
    assert data["inventory_required"] and data["day_trading_eligible"] is False
    assert "無風險" not in data["action_guidance"]


@pytest.mark.parametrize("premium", [False, True])
def test_both_futures_directions_include_unwind_and_check_inventory(premium):
    engine = OddLotArbitrageEngine()
    odd = 105 if premium else 95
    future = 100
    for inventory in (0, 2000):
        res = engine.evaluate_ssf_hedged_arbitrage("2330", odd, future, inventory)
        costs = res["friction_breakdown"]
        assert costs["futures_tax_twd"] == 2 * 2000 * future * INDEX_FUTURES_TAX_RATE
        assert costs["spot_unwind_fee_twd"] > 0 and costs["futures_fee_twd"] == 30
        assert costs["spot_tax_twd"] == max(odd, future) * 2000 * .003
        assert costs["total_friction_twd"] == pytest.approx(sum(
            v for k, v in costs.items() if k != "total_friction_twd"
        ))
        assert res["net_profit_twd"] == pytest.approx(10000 - costs["total_friction_twd"])
        assert res["is_profitable"] == (not premium or inventory == 2000)


@pytest.mark.parametrize("quantity", [0, -1, 1.5, True])
def test_no_fractional_or_nonpositive_contracts_or_shares(quantity):
    engine = OddLotArbitrageEngine()
    with pytest.raises(ValueError):
        engine.evaluate_ssf_hedged_arbitrage("2330", 100, 101, contracts=quantity)
    with pytest.raises(ValueError):
        engine.calculate_arbitrage_spread("2330", 100, 101, shares=quantity)

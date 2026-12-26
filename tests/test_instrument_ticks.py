"""Cash, TWD funds and index futures must not inherit one another's tick tables."""
import json

import pytest
from fastapi import HTTPException

from api.routers import terminal
from core.institutional_friction_engine import InstrumentType, TaiwanFrictionEngine
from core.market_spec import evaluate_cross_market_cost
from core.oms.router import PaperBrokerClient
from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine
from core.tick_mesh import (
    ceil_to_tick, floor_to_tick, get_tick_size, is_valid_tick_price, round_to_tick, tick_step, tw_tick_flags,
)
from core.trading_constants import ETF_TAX_RATE, INDEX_FUTURES_TAX_RATE, commission_rate
from core.trading_friction import TradingFrictionEngine


@pytest.mark.parametrize("symbol,prev,at,next_price", [
    ("2330", 9.99, 10, 10.05), ("2330", 49.95, 50, 50.1), ("2330", 99.9, 100, 100.5),
    ("2330", 499.5, 500, 501), ("2330", 999, 1000, 1005),
    ("0050.TW", 49.99, 50, 50.05), ("006208", 99.95, 100, 100.05),
    ("00631L", 999.95, 1000, 1000.05), ("TXF", 21999, 22000, 22001),
])
def test_rounding_crosses_each_grid_in_both_directions(symbol, prev, at, next_price):
    flags = tw_tick_flags(symbol)
    assert tick_step(at, -1, **flags) == prev
    assert tick_step(at, 1, **flags) == next_price
    assert tick_step(prev, 2, **flags) == next_price
    assert tick_step(next_price, -2, **flags) == prev
    assert all(is_valid_tick_price(x, **flags) for x in (prev, at, next_price))
    for a, b in [(prev, at), (at, next_price)]:
        mid = (a + b) / 2
        assert not is_valid_tick_price(mid, **flags)
        assert (floor_to_tick(mid, **flags), round_to_tick(mid, **flags), ceil_to_tick(mid, **flags)) == (a, b, b)


@pytest.mark.parametrize("value", [True, float("nan"), float("inf")])
def test_missing_tick_reference_never_becomes_five_dollars(value):
    assert not is_valid_tick_price(value)
    with pytest.raises(ValueError):
        get_tick_size(value)


@pytest.mark.parametrize("price,step", [(49.99, 0.01), (50.05, 0.05), (90.05, 0.05), (1000.05, 0.05)])
def test_fund_costs_paper_and_plan_use_same_units(price, step):
    fe = TaiwanFrictionEngine()
    units = 1000
    quote = fe.evaluate_market_order_cost("TWSE", price, units, True, daily_vol=0, is_etf=True)
    assert quote["tick_size"] == step and quote["snapped_price"] == price
    assert quote["slippage"] == step / 2 * units
    assert quote["tax"] == pytest.approx(price * units * ETF_TAX_RATE)
    direct = fe.evaluate_order_cost(InstrumentType.ETF, True, price, units, units * 1000, 0)
    assert direct["slippage"] == quote["slippage"]
    paper = PaperBrokerClient()
    cash = paper.cash
    for action in ("BUY", "SELL"):
        receipt = paper.submit_order(code="0050", price=price, lots=1, action=action)
        assert receipt["status"] == "FILLED" and receipt["price"] == price
        assert receipt["commission_twd"] == pytest.approx(quote["commission"], abs=0.005)
        assert receipt["tax_twd"] == pytest.approx(quote["tax"] if action == "SELL" else 0, abs=0.005)
    assert cash - paper.cash == pytest.approx(2 * quote["commission"] + quote["tax"], abs=0.02)
    expected = fe.calculate_market_impact_slippage(price, units, 1e6, .01, instrument=InstrumentType.ETF)
    impact = TradingFrictionEngine.calculate_market_impact(price, units, 1e6, daily_volatility=.01, is_etf=True)
    assert impact["impact_per_share"] == round(expected, 4)
    rr = TradingFrictionEngine.calculate_net_rr(price, price - 1, price + 4, shares=units, code="0050")
    assert rr.total_friction_entry == round(price * commission_rate() + step / 2, 2)
    assert "未估計勝率" in rr.tactical_verdict


@pytest.mark.parametrize("side,expected", [("BUY", 90.05), ("SELL", 89.95)])
def test_cash_schedule_is_offline_and_adverse_tick_aligned(monkeypatch, side, expected):
    engine = OptimalExecutionTrajectoryEngine
    monkeypatch.setattr(engine, "get_stock_market_profile", lambda *_: pytest.fail("Unexpected lookup"))
    args = dict(price_override=90, adv_override=1e6, vol_override=.01, num_slices=2)
    path = engine.solve_trajectory("0050", 1000, side=side, **args)
    assert [s.discrete_tick_price for s in path.slices] == [expected, expected]
    with pytest.raises(ValueError, match="share volume"):
        engine.solve_trajectory("TXF", 1000, side=side, **args)


@pytest.mark.parametrize("symbol,point_value", [("TXF", 200), ("MTX", 50), ("MXF", 50)])
def test_index_roundtrip_realizes_one_point_before_costs(symbol, point_value):
    paper = PaperBrokerClient()
    before = paper.cash
    total = 0
    for action, price in [("SHORT_SELL", 22001), ("BUY_TO_COVER", 22000)]:
        receipt = paper.submit_order(code=symbol, action=action, price=price, lots=1)
        assert receipt["status"] == "FILLED" and receipt["price"] == price
        estimate = TaiwanFrictionEngine().evaluate_market_order_cost(
            "TWSE", price, 1000, action == "SHORT_SELL", daily_vol=0, is_futures=True,
            futures_point_value=point_value,
        )
        assert estimate["snapped_price"] == price and estimate["tick_size"] == 1
        assert estimate["notional"] == point_value * price
        assert estimate["slippage"] == point_value / 2
        assert estimate["tax"] == pytest.approx(point_value * price * INDEX_FUTURES_TAX_RATE)
        assert receipt["tax_twd"] == pytest.approx(estimate["tax"], abs=0.005)
        assert receipt["commission_twd"] == estimate["commission"]
        total += receipt["commission_twd"] + receipt["tax_twd"]
    assert not paper.positions
    assert paper.cash - before == pytest.approx(point_value - total, abs=0.01)


@pytest.mark.parametrize("extra", [dict(is_etf=True), dict(futures_point_value=0),
                                  dict(futures_point_value=float("nan"))])
def test_inconsistent_index_contract_is_rejected(extra):
    with pytest.raises(ValueError):
        evaluate_cross_market_cost("TWSE", 22001, 1000, False, is_futures=True, **extra)


def test_off_grid_cache_blocks_executable_quote_and_direct_paper_fill(monkeypatch):
    from core.data_provider import DataProvider

    paper = PaperBrokerClient()
    before = paper.cash
    monkeypatch.setattr(terminal, "FROZEN_DEMO", True)
    monkeypatch.setattr(terminal, "get_terminal_broker", lambda: paper)
    monkeypatch.setattr(DataProvider, "get_cached_close_series",
                        lambda *a, **kw: (["2026-12-17", "2026-12-18"], [89.95, 90.03]))
    with pytest.raises(HTTPException) as err:
        terminal.terminal_paper_quote("0050")
    assert err.value.status_code == 409
    assert paper.submit_order(code="0050", price=91, snapshot_close=90.03)["status"] == "REJECTED"
    assert paper.submit_order(code="0050", price=.001)["status"] == "REJECTED"
    assert paper.cash == before and not paper.positions
    monkeypatch.setattr(DataProvider, "get_cached_close_series",
                        lambda *a, **kw: (["2026-12-17", "2026-12-18"], [89.95, 90.05]))
    quote = json.loads(terminal.terminal_paper_quote("0050").body)
    assert quote["tick_size"] == .05 and quote["band"] is None
    assert paper.submit_order(code="0050", price=91, snapshot_close=90.05)["price"] == 90.05


def test_fund_plan_and_stop_side_preserve_one_cent_below_fifty():
    from core.tick_mesh import align_trade_plan_ticks, snap_order_matrix
    assert align_trade_plan_ticks(49.991, 50.02, 50, 50.025, is_etf=True) == ((50, 50), 49.99, 50.05)
    assert snap_order_matrix(50.025, 49.991, 50.075, 50.08, is_etf=True) == {
        "entry_price": 50.05, "entry": 50.05, "stop_loss": 49.99, "take_profit": 50.10, "break_even": 50.10,
    }

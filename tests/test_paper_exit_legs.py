"""Entry-day exits, exact trading sessions, partial fills and queue-safe settlement."""
import pandas as pd
import pytest

from taiwan_strategy.db import store
from taiwan_strategy.live import paper_trading as account
from taiwan_strategy.live.paper_exits import ExitLeg, realized, simulate


D1, D2, D3 = "2026-12-21", "2026-12-22", "2026-12-23"


def bars(*values):
    return pd.DataFrame(values, columns=["date", "open", "low", "high", "close"])


def trade(history, **params):
    fields = dict(stock_id="2330", direction=1, entry_price=100., stop=96., target=108.,
                  first_target=104., quantity=5, entry_date=D1, max_hold=3, as_of_date=D3)
    return simulate(history, **{**fields, **params})


def test_odd_share_partial_exit_has_actual_quantities_costs_and_break_even_stop():
    prices = bars((D1, 100, 99, 105, 102), (D2, 98, 95, 112, 104))
    one = ExitLeg(D1, 2, 104, "第一段停利")
    assert trade(prices, as_of_date=D1) == [one]
    legs = trade(prices)
    assert legs == [one, ExitLeg(D2, 3, 98, "停損觸發")]
    mean, pct = realized("2330", 100., 1, 5, legs)
    assert mean == (208 + 3 * 98) / 5
    assert pct == pytest.approx((502 - 500 - 3 * 20 - 502 * .003) / 500 * 100)
    with pytest.raises(ValueError, match="INCOMPLETE"):
        realized("2330", 100., 1, 5, [one])


def test_short_exit_never_covers_an_odd_lot_and_taxes_the_sale():
    levels = dict(direction=-1, stop=104., target=92., first_target=96.)
    prices = bars((D1, 100, 95, 102, 97), (D2, 96, 90, 99, 93))
    assert trade(prices, quantity=1000, **levels) == [ExitLeg(D2, 1000, 92., "目標停利")]
    legs = trade(prices, quantity=3000, **levels)
    assert [leg.quantity for leg in legs] == [1000, 2000]
    avg, pct = realized("2330", 100, -1, 3000, legs)
    from core.trading_constants import commission_rate
    costs = (100*3000 + 96*1000 + 92*2000) * commission_rate() + .003*300000
    assert avg == pytest.approx(280 / 3) and pct == pytest.approx((20000-costs)/3000)
    with pytest.raises(ValueError, match="LOT"):
        trade(prices, quantity=1500, **levels)


@pytest.mark.parametrize("partial", [True, False])
@pytest.mark.parametrize("first_bar", [True, False])
@pytest.mark.parametrize("side", [-1, 1])
def test_adverse_daily_collision_never_uses_close_to_guess_order(partial, first_bar, side):
    start = [] if first_bar else [(D1, 100, 99, 101, 100)]
    event = D1 if first_bar else D2
    price = 100 if first_bar else 100 - side * 8
    history = bars(*start, (event, price, 90, 110, 100 + side * 7))
    legs = trade(history, direction=side, stop=100-side*4, target=100+side*8,
                 first_target=(100+side*4) if partial else None, quantity=2000)
    assert legs == [ExitLeg(event, 2000, 100 - side * (4 if first_bar else 8), "停損觸發")]


def test_hold_clock_uses_only_observed_sessions_and_is_stable_under_window_growth():
    first = (D1, 100, 99, 101, 100)
    second = (D2, 100, 99, 103, 102)
    future = (D3, 95, 95, 101, 96)
    assert trade(bars(first), max_hold=2) == []
    assert trade(bars(first, future), max_hold=2) == []
    assert trade(bars(first, second, second, future)) == []
    assert trade(bars(first, second), max_hold=2) == trade(bars(first, second, future), max_hold=2)
    assert trade(bars(first, second, future), max_hold=2) == [ExitLeg(D2, 5, 102, "時間出場")]
    assert trade(bars(first, second), as_of_date=D1, max_hold=1)[0].day == D1
    assert trade(bars((D1, 100, 99, 104, 102)), max_hold=1) == [
        ExitLeg(D1, 2, 104, "第一段停利"), ExitLeg(D1, 3, 102, "時間出場"),
    ]


@pytest.mark.parametrize("column,value", [
    ("open", 101), ("open", 0), ("open", None), ("high", 98), ("close", float("nan")),
    ("low", 95.03), ("stock_id", "2603"), ("volume", 0), ("volume", "bad"),
])
def test_no_exit_from_wrong_basis_or_invalid_candle(column, value):
    frame = bars((D1, 100, 95, 110, 99))
    frame[column] = value
    assert trade(frame) == []


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_FILE", tmp_path / "private.db")
    store.init_database()
    monkeypatch.setattr("core.decision_policy.last_closed_session", lambda: D3)
    monkeypatch.setitem(account.FEATURE_FLAGS, "partial_take_profit", True)
    store.insert_trade_record({
        "date": D1, "stock_id": "2330", "short": 1, "entry_price": 100, "atr_at_entry": 2.,
        "stop_multiplier": 2., "regime_at_entry": "sideway", "quantity": 5, "max_hold_days": 3,
    })

    def current():
        with store.get_connection() as conn:
            return conn.execute("SELECT exit_date,exit_price,pnl_pct FROM trade_records").fetchone(), conn.execute(
                "SELECT date,quantity,price FROM paper_exit_legs ORDER BY sequence"
            ).fetchall()
    return current


def test_daily_retries_store_each_leg_once_and_reject_rewritten_history(ledger, monkeypatch):
    frame = bars((D1, 100, 99, 105, 102), (D2, 98, 95, 112, 104))
    monkeypatch.setattr(account, "get_price_cached", lambda *a, **kw: frame)
    assert account.update_paper_trade_exits(D1) == 0
    assert account.update_paper_trade_exits(D1) == 0
    assert ledger() == ((None, None, None), [(D1, 2, 104.)])
    frame.loc[0, "low"] = 95
    assert account.update_paper_trade_exits(D2) == 0
    assert ledger() == ((None, None, None), [(D1, 2, 104.)])
    frame.loc[0, "low"] = 99
    assert account.update_paper_trade_exits(D2) == 1
    assert account.update_paper_trade_exits(D2) == 0
    row, legs = ledger()
    assert row[:2] == (D2, 100.4) and legs == [(D1, 2, 104.), (D2, 3, 98.)]
    assert row[2] == pytest.approx((2 - 60 - 502 * .003) / 5)


def test_entry_day_protection_is_effective_during_actual_settlement(ledger, monkeypatch):
    monkeypatch.setattr(account, "get_price_cached", lambda *a, **kw: bars((D1, 100, 92, 110, 109)))
    with pytest.raises(ValueError, match="UNSETTLED"):
        account.update_paper_trade_exits("2026-12-24")
    assert account.update_paper_trade_exits(D1) == 1
    row, legs = ledger()
    assert row[:2] == (D1, 96.) and legs == [(D1, 5, 96.)]

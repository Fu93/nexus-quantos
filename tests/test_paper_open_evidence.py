"""Simulated reservations cannot spend absent capital or fill at a substitute price."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pandas as pd
import pytest

from taiwan_strategy.db import store
from taiwan_strategy.live import paper_trading as paper
from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost


DAY = "2026-12-21"
TRADE = "2026-12-22"


@pytest.fixture
def balance(monkeypatch, tmp_path):
    path = tmp_path / "strategy.db"
    monkeypatch.setattr(store, "DB_FILE", path)
    store.init_database()
    with store.get_connection() as conn:
        conn.execute("INSERT INTO portfolio_equity(date,cash,total_equity) VALUES(?,?,?)", (DAY, 100000., 100000.))
    return path


def intent(code="2330", **changes):
    return {"stock_id": code, "signal_details": {"long": 1, "close": 100., "atr_at_entry": 1., **changes}}


def orders():
    with store.get_connection() as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM trade_records ORDER BY id")]


def fill(monkeypatch, prices, as_of=TRADE):
    def fetch(code, offline):
        assert offline
        return pd.DataFrame(prices)

    monkeypatch.setattr(paper, "get_price_cached", fetch)
    with store.get_connection() as conn:
        conn.row_factory = sqlite3.Row
        return paper._fill_t1_entry_prices(conn, as_of)


def test_duplicate_open_positions_require_reconciliation_without_deletion(balance):
    with store.get_connection() as conn:
        conn.execute("DROP INDEX idx_trade_records_open_unique")
        conn.executemany("INSERT INTO trade_records(stock_id, quantity) VALUES('2330',?)", [(12,), (23,)])
    with pytest.raises(sqlite3.IntegrityError, match="DUPLICATE_OPEN_POSITIONS"):
        store.init_database()
    assert [r["quantity"] for r in orders()] == [12, 23]


def test_plan_failure_rolls_back_entire_reservation_set(monkeypatch, balance):
    append = store.append_trade

    def fail(conn, record):
        if record["stock_id"] == "2603":
            raise sqlite3.IntegrityError()
        append(conn, record)

    monkeypatch.setattr(paper, "append_trade", fail)
    with pytest.raises(sqlite3.IntegrityError):
        paper.sync_signals_to_paper_trades([intent(), intent("2603")], DAY)
    assert orders() == []


def test_second_scanner_observes_reservations_under_the_same_lock(balance):
    with store.get_connection() as conn:
        conn.execute("UPDATE portfolio_equity SET cash=1000")
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda i: paper.sync_signals_to_paper_trades([intent(str(i))], DAY), range(2300, 2310)))
    assert sum(results) == 1  # first order reserves 9 x 100 plus the TWD 20 minimum
    row, = orders()
    assert row["date"] == TRADE and row["quantity"] == 9 and row["entry_price"] is None
    assert all(row[key] is None for key in ["fund_score", "confidence", "lgbm_conf", "xgb_conf", "lz_pred"])


def test_no_future_or_last_known_equity_for_a_past_signal(monkeypatch, balance):
    for day in ("2026-12-18", TRADE):
        with store.get_connection() as conn:
            conn.execute("UPDATE portfolio_equity SET date=?", (day,))
        assert paper.sync_signals_to_paper_trades([intent()], DAY) == 0
    with pytest.raises(ValueError, match="INVALID_SIGNAL_SESSION"):
        paper.sync_signals_to_paper_trades([intent()], "2026-12-20")
    monkeypatch.setattr(paper, "next_trading_day", lambda day: day)
    with pytest.raises(ValueError, match="INVALID_ENTRY_SESSION"):
        paper.sync_signals_to_paper_trades([intent()], DAY)
    assert orders() == []


@pytest.mark.parametrize("bad", [
    {"long": float("nan")}, {"long": "0"}, {"long": True}, {"long": 0},
    {"long": 1, "mid": -1}, {"short": -1, "mid": 1, "long": 0},
    {"atr_percentile": -1}, {"atr_percentile": 101}, {"atr_percentile": "bad"},
])
def test_invalid_direction_or_volatility_is_ineligible(balance, bad):
    assert paper.sync_signals_to_paper_trades([intent(**bad)], DAY) == 0
    assert orders() == []


@pytest.mark.parametrize("rows", [
    [], [{"date": TRADE, "close": 102}], [{"date": TRADE, "close": 102, "open": float("nan")}],
    [{"date": TRADE, "open": 0}], [{"date": TRADE, "open": 102.1}],
    [{"date": TRADE, "open": 102, "volume": 0}], [{"date": TRADE, "open": 102, "stock_id": "2603"}],
    [{"date": TRADE, "open": 102}, {"date": TRADE, "open": 101}],
    [{"date": "2026-12-23", "open": 102}],
])
def test_missing_off_tick_or_ambiguous_open_remains_pending(rows, monkeypatch, balance):
    assert paper.sync_signals_to_paper_trades([intent()], DAY) == 1
    assert fill(monkeypatch, rows, "2026-12-23") == 0
    assert orders()[0]["entry_price"] is None


def test_late_print_fills_on_original_day_and_never_increases_the_reservation(monkeypatch, balance):
    assert paper.sync_signals_to_paper_trades([intent()], DAY) == 1
    before, = orders()
    assert fill(monkeypatch, [{"date": TRADE, "open": 109}], DAY) == 0
    rows = [{"date": TRADE, "open": 109}, {"date": "2026-12-23", "open": 101}]
    assert fill(monkeypatch, rows, "2026-12-23") == 1
    assert fill(monkeypatch, rows, "2026-12-23") == 0
    after, = orders()
    assert after["date"] == TRADE and after["entry_price"] == 109
    assert 0 < after["quantity"] <= before["quantity"]
    assert after["position_value"] == after["quantity"] * 109 <= 20000
    assert after["risk_budget"] <= 500


@pytest.mark.parametrize("short", [True, False])
def test_lot_cash_and_stop_constraints_are_all_enforced(short):
    stock = "2330"
    stop = 51. if short else 49.
    quantity, at_stop, _ = paper._size_paper_position(
        account_equity=1_000_000., current_invested_capital=0., cash_limit=75000.,
        entry_price=50., stop_price=stop, is_short=short, stock_id=stock,
        max_position_pct=.08, risk_pct=.003, quantity_limit=1489, slippage_per_share=.1,
    )
    assert quantity == (1000 if short else 1489)
    entry = _calculate_trade_cost(stock, 50., quantity, is_sell=short)
    exit_cost = _calculate_trade_cost(stock, stop, quantity, is_sell=not short)
    assert at_stop == pytest.approx(quantity * 1.1 + entry + exit_cost)
    assert at_stop <= 3000 and 50 * quantity + entry <= 75000

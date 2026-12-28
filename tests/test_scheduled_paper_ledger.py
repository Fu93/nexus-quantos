"""Reconcile the actual fills of a scheduled paper account to cash, holdings and fees."""
import pandas as pd
import pytest

from core.trading_constants import commission_rate
from taiwan_strategy.db import store
from taiwan_strategy.risk import portfolio_accounting as ledger

OPEN, D1, D2, D3 = "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_FILE", tmp_path / "wallet.db")
    monkeypatch.setattr("core.decision_policy.last_closed_session", lambda: D3)
    monkeypatch.chdir(tmp_path)
    store.init_database()
    prices = tmp_path / "price_cache"
    prices.mkdir()
    pd.DataFrame({"date": [D1, D2, D3], "close": [102, 98, 110]}).to_csv(prices/"2330.csv", index=False)
    return prices


def replay(day=D3):
    return ledger.reconstruct_portfolio_ledger(as_of_date=day)


def balances():
    with store.get_connection() as conn:
        return conn.execute("SELECT date,cash,market_value,total_equity FROM portfolio_equity ORDER BY date").fetchall()


def enter(**updates):
    row = {"date": D1, "stock_id": "2330", "entry_price": 100., "quantity": 5, "long": 1}
    return store.insert_trade_record({**row, **updates})


def test_explicit_opening_once_no_implicit_capital_or_future_marks(book):
    assert replay()["status"] == "unfunded" and balances() == []
    for value in (float("nan"), False, .001, 0, -1):
        with pytest.raises(ValueError, match="INVALID_OPENING"):
            ledger.open_paper_account(value)
    ledger.open_paper_account(1000, day=OPEN)
    with pytest.raises(ValueError, match="EXISTING"):
        ledger.open_paper_account(500)
    assert not ledger.reconstruct_portfolio_ledger(initial_capital=200)["account_ready"]
    assert not replay("2026-12-24")["account_ready"]
    assert balances() == [(OPEN, 1000, 0, 1000)]
    assert replay(D2)["final_equity"] == 1000
    assert [r[0] for r in balances()] == [OPEN, D1, D2]


def test_pending_order_never_becomes_a_fill_on_replay_even_with_a_close(book):
    ledger.open_paper_account(5000, day=OPEN)
    enter(entry_price=None)
    output = replay(D2)
    assert output["pending"] == 1 and output["total_records"] == 0
    assert output["final_cash"] == output["final_equity"] == 5000
    with store.get_connection() as conn:
        assert conn.execute("SELECT entry_price,quantity,position_value FROM trade_records").fetchone() == (None, 5, None)


def test_rebuild_respects_realized_quantity_and_every_leg_minimum(book):
    ledger.open_paper_account(5000, day=OPEN)
    tid = enter(exit_price=100.4, exit_date=D2)
    with store.get_connection() as conn:
        conn.executemany("INSERT INTO paper_exit_legs VALUES (?,?,?,?,?,?)", [
            (tid, 1, D1, 2, 104., "tp1"), (tid, 2, D2, 3, 98., "sl"),
        ])
    assert replay(D1)["final_cash"] == pytest.approx(round(5000-520+208-20-208*.003, 2))
    assert balances()[1][2] == 3 * 102
    assert replay()["final_equity"] == pytest.approx(4940.49)
    assert balances()[-1] == (D3, 4940.49, 0., 4940.49)
    previous = balances()
    assert replay(D1)["final_equity"] == previous[1][-1]
    assert balances() == previous
    with store.get_connection() as conn:
        conn.execute("UPDATE paper_exit_legs SET quantity=2 WHERE sequence=2")
    result = replay()
    assert result["status"] == "error" and "INCONSISTENT_EXIT" in result["message"]
    assert balances() == previous


@pytest.mark.parametrize("side", [-1, 1])
def test_entry_day_exit_is_flat_and_charged_on_correct_side(book, side):
    ledger.open_paper_account(1_000_000., day=OPEN)
    exit_price = 100 - side * 4
    enter(long=side, quantity=1000, exit_date=D1, exit_price=exit_price)
    cost = 1000 * ((100 + exit_price) * commission_rate() + .003 * (exit_price if side == 1 else 100))
    result = replay()
    assert result["final_cash"] == result["final_equity"] == pytest.approx(round(1e6 - 4000 - cost, 2))
    assert all(row[2] == 0 and row[1] == row[3] for row in balances())


def test_short_mark_does_not_reverse_sign_and_cash_is_not_unlocked_before_cover(book):
    ledger.open_paper_account(1e6, day=OPEN)
    enter(long=-1, quantity=1000, exit_date=D3, exit_price=110.)
    assert replay(D2)["account_ready"]
    day1, day2 = balances()[1:]
    assert day1[1] == day2[1] == 1e6 - 1e5 * (1 + commission_rate() + .003)
    assert day1[2] == 98000 and day2[2] == 102000
    assert day2[3]-day1[3] == 4000


@pytest.mark.parametrize("issue", ["missing", "zero", "duplicate", "different"])
def test_unreliable_close_cannot_overwrite_a_previous_balance(book, issue):
    ledger.open_paper_account(5000, day=OPEN)
    enter()
    assert replay()["account_ready"]
    before = balances()
    pd.DataFrame({
        "date": [D1, D2, D2 if issue == "duplicate" else D3],
        "close": [101., 0 if issue == "zero" else 102., 103.],
        "stock_id": ["2330", "2317" if issue == "different" else "2330", "2330"],
    }).iloc[:2 if issue == "missing" else 3].to_csv(book/"2330.csv", index=False)
    assert "MISSING_CLOSE" in replay()["message"]
    assert balances() == before


@pytest.mark.parametrize("changes", [
    {"quantity": None}, {"quantity": 1.5}, {"quantity": 999999},
    {"exit_price": None, "exit_date": D2}, {"entry_price": 0}, {"exit_price": -1, "exit_date": D2},
])
def test_corrupt_fills_do_not_generate_or_reset_account_history(book, changes):
    ledger.open_paper_account(5000, day=OPEN)
    enter(**changes)
    assert not replay()["account_ready"]
    assert balances() == [(OPEN, 5000, 0., 5000)]

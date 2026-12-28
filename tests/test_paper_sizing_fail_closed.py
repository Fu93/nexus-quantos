# -*- coding: utf-8 -*-
"""Fail-closed regression tests for legacy strategy.db Paper entry sizing."""
import math

import pytest

from taiwan_strategy.db import store
from taiwan_strategy.live import paper_trading as paper


def _setup_db(tmp_path, monkeypatch, equity=1_000_000.0):
    db_path = tmp_path / "paper.db"
    store.init_database(str(db_path))
    monkeypatch.setattr(store, "DB_FILE", db_path)
    if equity is not None:
        with store.get_connection() as conn:
            conn.execute(
                "INSERT INTO portfolio_equity (date, cash, market_value, total_equity, drawdown_pct) "
                "VALUES (?, ?, ?, ?, ?)",
                ("2026-10-20", equity, 0.0, equity, 0.0),
            )
    return db_path


def _signal(**overrides):
    details = {"short": 0, "mid": 0, "long": 1, "close": 100.0, "atr_at_entry": 2.0}
    details.update(overrides.pop("signal_details", {}))
    return {
        "stock_id": "TEST1",
        "stock_name": "Test",
        "fund_score": 80.0,
        "confidence": 80.0,
        "confidence_effective": 80.0,
        "signal_details": details,
        **overrides,
    }


def _trade_count(db_path):
    with store.get_connection(db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM trade_records").fetchone()[0]


@pytest.mark.parametrize("equity", [None, 0.0, -1.0, float("inf"), float("nan"), "corrupt"])
def test_missing_or_invalid_account_equity_skips_all_new_entries(tmp_path, monkeypatch, equity):
    db_path = _setup_db(tmp_path, monkeypatch, equity=equity)
    inserted = paper.sync_signals_to_paper_trades(
        [_signal()], as_of_date="2026-10-20", regime="sideway"
    )
    assert inserted == 0
    assert _trade_count(db_path) == 0


@pytest.mark.parametrize(
    "bad_inputs",
    [
        {"close": None},
        {"close": 0.0},
        {"close": float("nan")},
        {"close": float("inf")},
        {"close": "corrupt"},
        {"atr_at_entry": None},
        {"atr_at_entry": 0.0},
        {"atr_at_entry": float("nan")},
        {"atr_at_entry": float("inf")},
        {"atr_at_entry": -1.0},
    ],
)
def test_missing_or_nonfinite_price_or_atr_is_not_replaced(tmp_path, monkeypatch, bad_inputs):
    db_path = _setup_db(tmp_path, monkeypatch)
    inserted = paper.sync_signals_to_paper_trades(
        [_signal(signal_details=bad_inputs)], as_of_date="2026-10-20", regime="sideway"
    )
    assert inserted == 0
    assert _trade_count(db_path) == 0


@pytest.mark.parametrize("exposure", [-1.0, float("inf"), float("nan"), "corrupt"])
def test_corrupt_open_position_exposure_blocks_new_entries(tmp_path, monkeypatch, exposure):
    db_path = _setup_db(tmp_path, monkeypatch)
    with store.get_connection() as conn:
        conn.execute(
            "INSERT INTO trade_records (date, stock_id, short, mid, long, exit_price, position_value) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("2026-10-19", "EXISTING", 0, 0, 1, None, exposure),
        )
    inserted = paper.sync_signals_to_paper_trades(
        [_signal(stock_id="TEST2")], as_of_date="2026-10-20", regime="sideway"
    )
    assert inserted == 0
    assert _trade_count(db_path) == 1


def test_missing_ledger_table_blocks_without_creating_fake_trade(tmp_path, monkeypatch):
    db_path = tmp_path / "missing-ledger.db"
    with store.get_connection(db_path) as conn:
        conn.execute(
            "CREATE TABLE trade_records (id INTEGER PRIMARY KEY, stock_id TEXT, "
            "date TEXT, exit_price REAL, position_value REAL)"
        )
    monkeypatch.setattr(store, "DB_FILE", db_path)
    assert paper.sync_signals_to_paper_trades(
        [_signal()], as_of_date="2026-10-20", regime="sideway"
    ) == 0
    assert _trade_count(db_path) == 0


def test_valid_account_price_and_atr_still_create_sized_trade(tmp_path, monkeypatch):
    db_path = _setup_db(tmp_path, monkeypatch)
    inserted = paper.sync_signals_to_paper_trades(
        [_signal()], as_of_date="2026-10-20", regime="sideway"
    )
    assert inserted == 1
    with store.get_connection(db_path) as conn:
        quantity, position_value, risk_budget, atr = conn.execute(
            "SELECT quantity, position_value, risk_budget, atr_at_entry FROM trade_records"
        ).fetchone()
    assert quantity > 0
    assert position_value == pytest.approx(quantity * 100.0)
    assert 0.0 < risk_budget <= 1_000_000.0 * 0.005 + 1e-6
    assert atr == pytest.approx(2.0)


def test_same_confidence_ranks_by_model_without_logging_it_as_fundamentals(tmp_path, monkeypatch):
    db_path = _setup_db(tmp_path, monkeypatch)
    measured = _signal(stock_id="1104", score=75, fund_score=90)
    model_only = _signal(stock_id="2603", score=80, fund_score=None)
    assert paper.sync_signals_to_paper_trades(
        [measured, model_only], as_of_date="2026-10-20", regime="sideway"
    ) == 2
    with store.get_connection(db_path) as conn:
        records = conn.execute("SELECT stock_id, fund_score FROM trade_records ORDER BY id")
        assert [tuple(row) for row in records] == [("2603", None), ("1104", 90)]

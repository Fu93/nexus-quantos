# -*- coding: utf-8 -*-
"""迴歸測試：紙上單方向/週期判定的髒輸入 robustness（2026-10-10 修復對應）。

taiwan_strategy/live/paper_trading.py：
- _resolve_signal_direction 對 sqlite3.Row（無 .get）曾拋 AttributeError，
  中斷整輪 nightly 出場更新；NULL 方向欄現視為 0。
- _get_period_of / 出場端 period 判定：NULL `!= 0` 恆真，曾全誤判為 long。
- sync_signals_to_paper_trades：NULL 方向訊號曾被誤寫成交易。
"""
from core.db_helper import db_session
from taiwan_strategy.db import store
from taiwan_strategy.live import paper_trading as pt


def _row(short, mid, long):
    with db_session(":memory:", row_factory=True) as conn:
        conn.execute("CREATE TABLE t (short, mid, long)")
        conn.execute("INSERT INTO t VALUES (?, ?, ?)", (short, mid, long))
        return conn.execute("SELECT * FROM t").fetchone()


def test_direction_accepts_sqlite_row():
    assert pt._resolve_signal_direction(_row(None, None, None)) == 1
    assert pt._resolve_signal_direction(_row(0, 0, 1)) == 1
    assert pt._resolve_signal_direction(_row(0, 0, -2)) == -1
    assert pt._resolve_signal_direction({"short": 0, "mid": 0, "long": 0}) == 1
    assert pt._resolve_signal_direction({}) == 1


def test_period_null_is_short():
    assert pt._get_period_of({"short": None, "mid": None, "long": None}) == "short"
    assert pt._get_period_of({"short": 0, "mid": 1, "long": 0}) == "mid"
    assert pt._get_period_of({"short": 0, "mid": 0, "long": 5}) == "long"


def test_sync_skips_null_direction_signal(tmp_path, monkeypatch):
    # A real, isolated schema and funded test ledger let the signal reach the
    # direction gate even in a clean checkout or a parallel CI worker.
    db = tmp_path / "t.db"
    store.init_database(db)
    monkeypatch.setattr(store, "DB_FILE", db)
    with store.get_connection() as conn:
        conn.execute(
            "INSERT INTO portfolio_equity (date, cash, market_value, total_equity, drawdown_pct) "
            "VALUES (?, ?, ?, ?, ?)", ("2026-10-06", 1_000_000, 0, 1_000_000, 0),
        )
    details = {"short": None, "mid": None, "long": None, "close": 100, "atr_at_entry": 2}
    signal = {"stock_id": "8888", "signal_details": details}
    assert pt.sync_signals_to_paper_trades([signal], as_of_date="2026-10-06") == 0
    with store.get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM trade_records").fetchone()[0] == 0

    # Changing just the direction must admit this otherwise identical signal.
    details["long"] = 1
    assert pt.sync_signals_to_paper_trades([signal], as_of_date="2026-10-06") == 1


def test_update_exits_survives_null_direction_row(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    with store.get_connection(db) as con:
        con.execute("CREATE TABLE trade_records (id INTEGER PRIMARY KEY, date TEXT, stock_id TEXT, "
                    "short REAL, mid REAL, long REAL, entry_price REAL, atr_at_entry REAL, "
                    "stop_multiplier REAL, max_hold_days INTEGER, regime_at_entry TEXT, "
                    "exit_date TEXT, exit_price REAL, pnl_pct REAL, exit_reason TEXT)")
        con.execute("INSERT INTO trade_records (date, stock_id, short, mid, long, entry_price, "
                    "atr_at_entry, stop_multiplier, max_hold_days, regime_at_entry) "
                    "VALUES ('2026-09-25', '9999', NULL, NULL, NULL, 95.0, 2.0, 2.0, 30, 'sideway')")
    monkeypatch.setattr(store, "DB_FILE", db)
    # 修前：首列即 AttributeError，中斷整輪
    assert pt.update_paper_trade_exits(as_of_date="2026-10-06") == 0

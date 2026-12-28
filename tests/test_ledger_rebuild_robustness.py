# -*- coding: utf-8 -*-
"""迴歸測試：投資組合帳本重建的髒輸入 robustness。

taiwan_strategy/risk/portfolio_accounting.py reconstruct_portfolio_ledger：
- NULL 方向欄曾讓 `t["short"] < 0` 拋 TypeError，中斷整輪重建。
- 無真實進場價（entry NULL＋無快取）曾以 100.0 幻想價格建倉，
  並把幻想數量寫回 trade_records。
"""
import pandas as pd

from core.db_helper import db_session
from taiwan_strategy.risk.portfolio_accounting import reconstruct_portfolio_ledger


def _setup(tmp_path, trades):
    (tmp_path / "price_cache").mkdir()
    dates = ["2024-01-01", "2024-01-02", "2024-01-03"]
    pd.DataFrame({"date": dates, "close": [20000.0, 20100.0, 20200.0]}).to_csv(
        tmp_path / "price_cache" / "TAIEX.csv", index=False)
    pd.DataFrame({"date": dates, "close": [100.0, 101.0, 102.0]}).to_csv(
        tmp_path / "price_cache" / "AAA.csv", index=False)
    db = str(tmp_path / "t.db")
    with db_session(db) as con:
        con.execute("CREATE TABLE trade_records (id INTEGER PRIMARY KEY, date TEXT, stock_id TEXT,"
                    " short REAL, mid REAL, long REAL, entry_price REAL, atr_at_entry REAL,"
                    " stop_multiplier REAL, max_hold_days INTEGER, confidence_effective REAL,"
                    " confidence REAL, quantity REAL, position_value REAL, risk_budget REAL,"
                    " exit_date TEXT, exit_price REAL)")
        con.execute("CREATE TABLE portfolio_equity (date TEXT PRIMARY KEY, cash REAL,"
                    " market_value REAL, total_equity REAL, drawdown_pct REAL)")
        for i, t in enumerate(trades):
            con.execute(
                "INSERT INTO trade_records (date, stock_id, short, mid, long, entry_price,"
                " atr_at_entry, stop_multiplier, max_hold_days, confidence_effective)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)", (t + (70.0,))[:10])
    return db


def test_null_direction_does_not_crash(tmp_path, monkeypatch):
    db = _setup(tmp_path, [
        ("2024-01-01", "AAA", None, None, None, 100.0, 2.0, 2.0, 30),
    ])
    monkeypatch.chdir(tmp_path)
    out = reconstruct_portfolio_ledger(initial_capital=1_000_000, db_file=db)
    assert out["status"] == "success"


def test_no_price_means_no_fantasy_position(tmp_path, monkeypatch):
    db = _setup(tmp_path, [
        ("2024-01-01", "NODATA", 0, 0, 1, None, 2.0, 2.0, 30),
    ])
    monkeypatch.chdir(tmp_path)
    out = reconstruct_portfolio_ledger(initial_capital=1_000_000, db_file=db)
    assert out["status"] == "success"
    with db_session(db, readonly=True) as con:
        row = con.execute(
            "SELECT quantity, position_value FROM trade_records WHERE stock_id='NODATA'").fetchone()
    assert row == (None, None)

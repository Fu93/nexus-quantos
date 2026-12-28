"""Offline replay must not move old losses into today's risk window."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import sqlite3

import pytest

from core import circuit_breaker as cb


def utc(iso):
    return int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp() * 1000)


@pytest.fixture()
def paper(tmp_path, monkeypatch):
    # Local migration fixture. The first schema did not have a dedup column.
    monkeypatch.setattr(cb, "__file__", str(tmp_path / "core" / "circuit_breaker.py"))
    base = tmp_path / "data"
    base.mkdir()
    con = sqlite3.connect(base / "circuit_breaker.db")
    con.execute(
        "CREATE TABLE trade_pnl(id INTEGER PRIMARY KEY, timestamp TEXT, symbol TEXT,"
        "pnl_usdt REAL,pnl_pct REAL,equity REAL,trade_type TEXT)"
    )
    con.commit()
    con.close()
    ledger = cb.CircuitBreaker()
    monkeypatch.setattr(ledger, "_market_now", lambda: datetime(2026, 5, 5, 10, 15))
    monkeypatch.setattr(ledger, "_alert", lambda *a: None)
    monkeypatch.setattr(ledger, "_alert_pnl_query_failopen", lambda *a: None)
    return ledger


def test_settle_at_market_close_instead_of_machine_or_retry_time(paper, monkeypatch):
    assert paper.record_trade("X", -150, 1000, "paper", "sunday", settled_at_ms=utc("2026-05-03 15:59"))
    assert paper.record_trade("Y", -44, 1000, "paper", "monday", settled_at_ms=utc("2026-05-03 16:00"))
    assert paper.record_trade("Z", -20, 1000, "paper", "tuesday", settled_at_ms=utc("2026-05-04 16:00"))
    assert paper.record_trade("W", 10, 1000, "crypto", "today")
    assert paper.record_trade("A", 500, 1000, "tw_stock")
    assert paper.status("crypto")["daily_pnl"] == -10
    assert paper.status("paper")["weekly_pnl"] == -54
    assert paper.status("tw_stock")["daily_pnl"] == 500
    assert paper.check_pre_trade(1000, "crypto")[0]
    assert not paper.check_pre_trade(1000, "crypto", -70)[0]
    # Rewind into Monday. The later profit cannot rescue a historical loss.
    monkeypatch.setattr(paper, "_market_now", lambda: datetime(2026, 5, 4, 0, 0))
    assert paper.status("crypto")["daily_pnl"] == -44
    assert paper.status("crypto")["weekly_pnl"] == -44
    monkeypatch.setattr(paper, "_market_now", lambda: datetime(2026, 5, 3, 23, 59))
    assert not paper.check_pre_trade(1000, "crypto")[0]
    assert paper.status("paper")["weekly_pnl"] == -150


def test_parallel_retries_require_matching_facts(paper):
    stamp = utc("2026-05-05 00:00")

    def write(_):
        return paper.record_trade("X", -60, 1000, "paper", "fill", settled_at_ms=stamp)

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert all(pool.map(write, range(30)))
    assert not paper.record_trade("X", 50, 1000, "paper", "fill", settled_at_ms=stamp)
    assert not paper.record_trade("X", -60, 1000, "paper", "fill", settled_at_ms=stamp - 1)
    assert not paper.record_trade("X", -60, 1000, "tw_stock", "fill", settled_at_ms=stamp)
    assert paper.status("crypto")["daily_pnl"] == -60


@pytest.mark.parametrize(
    "fields",
    [
        {"settled_at_ms": True},
        {"settled_at_ms": -1},
        {"settled_at_ms": utc("2026-05-05 02:16")},
        {"settled_at_ms": 10**54},
        {"pnl_usdt": float("nan")},
        {"pnl_usdt": True},
        {"equity": 0},
        {"equity": float("inf")},
        {"dedup_key": " "},
        {"trade_type": None},
        {"symbol": ""},
    ],
)
def test_invalid_or_future_receipts_never_enter_pnl(paper, fields):
    assert not paper.record_trade(**{**dict(symbol="Y", equity=1000, pnl_usdt=8), **fields})
    assert paper.status()["daily_pnl"] == 0


def test_unreadable_receipt_never_displays_zero_risk(paper):
    con = sqlite3.connect(paper.db_path)
    con.execute(
        "INSERT INTO trade_pnl(timestamp,symbol,pnl_usdt,trade_type)"
        " VALUES('2026-05-05T09:00:00','X','unavailable','paper')"
    )
    con.commit()
    con.close()
    with pytest.raises(cb.CircuitBreakerQueryError):
        paper.status("crypto")
    assert not paper.check_pre_trade(1000, "paper")[0]
    assert paper.check_pre_trade(1000, "tw_stock")[0]
    assert not paper.check_pre_trade(1000, "crypto", "mistake")[0]
    assert not paper.check_pre_trade(True)[0]

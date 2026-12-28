"""A touched limit, a settled outcome and a posted loss have distinct times."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock
import csv
import sqlite3
import sys

import pytest

from pipelines import paper_trade_daily as daily


pl = daily.pl
STAMP = "2026-04-02 10:17"
DAY = STAMP[:10]
SIGNAL = pl.mt.epoch_ms(STAMP)
H = 3_600_000
FIRST = (SIGNAL // H + 1) * H
LAST4 = SIGNAL // (4 * H) * 4 * H


def bar(ts, o=103, h=104, l=102, c=103):
    return dict(ts_ms=ts, o=o, h=h, l=l, c=c)


HISTORY = [bar(LAST4 - n * 4 * H) for n in range(10, 0, -1)]
TOUCH = (101, 105, 99, 100)
UP = (101, 105, 100, 103)
DROP = (90, 93, 85, 91)
CRASH = (102, 109, 95, 98)
QUIET = (101, 102, 100.5, 101)


def replay(*ticks, **options):
    rows = [bar(FIRST + i * H, *tick) for i, tick in enumerate(ticks)]
    args = dict(
        symbol="TESTUSDT",
        direction="long",
        entry_area_low=99,
        entry_area_high=100,
        ts_signal=STAMP,
        k1=rows,
        k4=HISTORY,
        as_of_ms=FIRST + len(ticks) * H,
        sl_mult=1.5,
    )
    return pl.replay_bars(**{**args, **options})


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(pl.hdf, "fetch_klines_hist", lambda *a: pytest.fail("unexpected network"))
    monkeypatch.setattr(pl, "LOG_DIR", str(tmp_path))
    monkeypatch.setenv("ENABLE_CIRCUIT_BREAKER", "1")
    monkeypatch.setenv("ACCOUNT_EQUITY", "5000")
    monkeypatch.setenv("RISK_PCT", ".006")
    risk = Mock()
    risk.record_trade.return_value = True
    monkeypatch.setattr(pl, "_BREAKER", risk)
    return risk


def test_signal_quote_and_partial_candles_cannot_fill_or_resolve():
    seen = bar(FIRST - H, *CRASH)
    partial = bar(FIRST, *TOUCH)
    waiting = replay(signal_price=99.5, k1=[seen, partial], as_of_ms=FIRST + H - 1)
    assert waiting["exit_reason"] == "等待進場" and waiting["entry_price"] is None
    holding = replay(TOUCH, UP, as_of_ms=FIRST + 2 * H - 1)
    assert holding == replay(TOUCH)
    assert holding["exit_reason"] == "持有中" and not holding["exit_time"]
    assert holding["entry_price"] == pytest.approx(100.075)
    closed = replay(TOUCH, UP)
    assert closed["exit_reason"] == "TP"
    assert closed["exit_price"] == pytest.approx(103 * 0.99925)
    assert closed["exit_time"] == pl.mt.epoch_to_str(FIRST + 2 * H)
    assert closed["fill_bar_time"] == pl.mt.epoch_to_str(FIRST)
    assert closed["holding_hours"] == 2
    assert closed["cost_ratio_pct"] == pytest.approx(0.075 * (1 + 1.03))
    assert closed == replay(TOUCH, UP, DROP, k4=HISTORY + [bar(LAST4, *CRASH)])


def test_limit_expires_then_holding_clock_starts_only_at_a_fill():
    assert replay(*[()] * 3)["exit_reason"] == "等待進場"
    no_fill = replay(*[()] * 16, TOUCH, UP)
    assert no_fill["exit_reason"] == "未觸及進場區" and no_fill["entry_price"] is None
    assert replay(*[()] * 15, TOUCH, UP)["exit_reason"] == "TP"
    end = replay(TOUCH, *[QUIET] * 15, UP)
    assert end["exit_reason"] == "時間止損" and end["holding_hours"] == 16
    assert end["exit_price"] == pytest.approx(101 * 0.99925)
    assert end == replay(TOUCH, *[QUIET] * 15)
    assert replay(TOUCH, *[QUIET] * 14, DROP)["exit_reason"] == "SL"


@pytest.mark.parametrize(
    "side,first,gap,sign",
    [
        ("long", TOUCH, DROP, 1),
        ("short", (98, 100, 93, 99), (110, 115, 105, 109), -1),
    ],
)
def test_stop_has_priority_and_opening_gaps_are_charged(offline, side, first, gap, sign):
    early = replay(CRASH, direction=side)
    assert early["exit_reason"] == "SL" and early["holding_hours"] == 1
    assert pl._paper_returns(early)[1] == pytest.approx(-0.006)
    tied = replay(first, CRASH, direction=side)
    assert tied["exit_reason"] == "SL" and tied["holding_hours"] == 2
    loss = replay(first, gap, direction=side)
    assert loss["exit_price"] == pytest.approx(gap[0] * (1 - sign * 0.00075))
    pl.log_trade(loss)
    (trade,) = pl.collect_closed_trades()
    assert trade["pnl_pct"] < -0.018
    assert offline.record_trade.call_args.args[1] == pytest.approx(5000 * trade["pnl_pct"])
    assert loss["peak_drawdown_pct"] == pytest.approx(-trade["trade_ret"] * 100, abs=0.00006)


@pytest.mark.parametrize(
    "options",
    [
        {"entry_area_high": 98},
        {"entry_area_low": float("nan")},
        {"direction": "unknown"},
        {"sl_mult": True},
        {"rr": float("inf")},
        {"time_bars": 2.7},
        {"signal_price": 0},
        {"symbol": "TESTUSDT&bad"},
        {"ts_signal": "invalid"},
        {"as_of_ms": SIGNAL - 1},
        {"k4": HISTORY[:-2]},
        {"k4": HISTORY[:7]},
        {"k4": HISTORY[:5] + HISTORY[6:]},
        {"k1": []},
        {"k1": [bar(FIRST, *TOUCH), bar(FIRST + 2 * H, *UP)]},
        {"k1": [bar(FIRST, *TOUCH), bar(FIRST, *UP)]},
        {"k1": [bar(FIRST + H, *TOUCH)]},
        {"k1": [bar(FIRST, *TOUCH)]},
        {"k1": [dict(bar(FIRST), confirm=0)]},
        {"k1": [dict(bar(FIRST), c=True)]},
        {"k1": [dict(bar(FIRST), l=105)]},
        {"k1": [dict(bar(FIRST), h=float("nan"))]},
    ],
)
def test_invalid_or_incomplete_path_is_unavailable(options):
    assert replay(TOUCH, UP, **options) is None


def test_concurrent_retries_and_stale_updates_cannot_erase_fills(offline):
    waiting, open_trade, closed = replay(()), replay(TOUCH), replay(TOUCH, UP)
    path = Path(pl.log_trade(waiting))
    pl.log_trade(open_trade)
    pl.log_trade(waiting)
    assert pl.read_records(path)[0]["exit_reason"] == "持有中"
    assert not daily._load_settled() and not offline.record_trade.called
    plans = [closed, waiting, open_trade] * 3 + [dict(closed, symbol=f"TEST{i}USDT") for i in range(6)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len(set(pool.map(pl.log_trade, plans))) == 1
    snapshot = path.read_bytes()
    pl.log_trade(replay(CRASH))
    assert snapshot == path.read_bytes()
    assert len(daily._load_settled()) == len(pl.collect_closed_trades()) == 7
    assert offline.record_trade.call_count == 7


def test_old_header_is_migrated_without_double_charging_old_stops(offline):
    path = Path(pl._log_path(DAY))
    legacy = dict(replay(CRASH), symbol="OLDUSDT", entry_price=100, exit_price=97, sl=97)
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([pl.CSV_FIELDS[:14], [legacy.get(f) for f in pl.CSV_FIELDS[:14]]])
    pl.log_trade(replay(*[()] * 16))
    assert len(daily._load_settled()) == 2 and not offline.record_trade.called
    old, expired = pl.read_records(path)
    assert old["assumption_version"] == ""
    assert expired["assumption_version"] == pl.ASSUMPTION_VERSION
    (trade,) = pl.collect_closed_trades()
    assert trade["pnl_pct"] == pytest.approx(-0.006)


def test_wrong_header_and_bad_dates_cannot_destroy_logs(offline):
    path = Path(pl._log_path(DAY))
    path.write_bytes(b"other,fields\n")
    with pytest.raises(ValueError):
        pl.log_trade(replay(CRASH))
    assert path.read_bytes() == b"other,fields\n"
    with pytest.raises(ValueError):
        pl.log_trade(dict(replay(CRASH), ts="../../x"))
    assert not offline.record_trade.called


@pytest.mark.parametrize(
    "field,value",
    [
        ("direction", ""),
        ("entry_price", True),
        ("entry_price", "nan"),
        ("exit_price", "inf"),
        ("sl", 110),
        ("symbol", ""),
        ("RISK_PCT", ".NaN"),
        ("RISK_PCT", "-1"),
        ("ACCOUNT_EQUITY", "inf"),
    ],
)
def test_invalid_loss_is_never_booked(offline, monkeypatch, field, value):
    row = replay(CRASH)
    if field.isupper():
        monkeypatch.setenv(field, value)
    else:
        row[field] = value
    assert not pl.record_breaker_pnl(row)
    assert not offline.record_trade.called


def test_scheduler_reads_legacy_db_and_retries_after_breaker_failure(offline, tmp_path, monkeypatch):
    db = tmp_path / "signals.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE crypto_sig(ts,symbol,direction,entry_low,entry_high)")
    con.execute("INSERT INTO crypto_sig VALUES(?,'TESTUSDT','long',99,100)", (STAMP,))
    con.commit()
    con.close()
    original = db.read_bytes()
    monkeypatch.setattr(sys, "argv", ["paper_trade_daily", "--date", DAY])
    monkeypatch.setattr(daily, "SIG_DB", str(db))
    prices = Mock(side_effect=[replay(()), replay(TOUCH), replay(TOUCH, DROP), replay(TOUCH, DROP)])
    monkeypatch.setattr(pl, "simulate_trade", prices)
    daily.main()
    daily.main()
    path = Path(pl._log_path(DAY))
    snapshot = path.read_bytes()
    offline.record_trade.return_value = False
    with pytest.raises(SystemExit) as error:
        daily.main()
    assert error.value.code == 1
    assert snapshot == path.read_bytes() and not daily._load_settled()
    offline.record_trade.return_value = True
    daily.main()
    daily.main()
    assert prices.call_count == 4
    assert len(pl.collect_closed_trades()) == 1
    assert offline.record_trade.call_args_list[0] == offline.record_trade.call_args_list[1]
    assert db.read_bytes() == original


@pytest.mark.parametrize("stamp", ["2026-03-29 01:30", "2026-10-25 01:30", "2026-12-77 05:00"])
def test_ambiguous_or_invalid_signal_cannot_start_a_fetch(stamp):
    assert pl.simulate_trade("TESTUSDT", "long", stamp, 99, 100) is None


def test_changed_candles_cannot_silently_rewrite_the_open_position(offline):
    path = Path(pl.log_trade(replay(TOUCH)))
    snapshot = path.read_bytes()
    with pytest.raises(ValueError, match="Inconsistent outcome"):
        pl.log_trade(replay(CRASH))
    with pytest.raises(ValueError, match="Changed fill"):
        pl.log_trade(replay((), TOUCH, UP))
    assert snapshot == path.read_bytes()
    assert not offline.record_trade.called


def test_replay_persists_the_time_and_budget_used_at_settlement(monkeypatch, offline):
    loss = replay(TOUCH, DROP)
    pl.log_trade(loss)
    args = offline.record_trade.call_args
    assert loss["settled_at_ms"] == FIRST + 2 * H == args.kwargs["settled_at_ms"]
    monkeypatch.setenv("RISK_PCT", ".01")
    (trade,) = pl.collect_closed_trades()
    assert trade["pnl_pct"] == pytest.approx(args.args[1] / 5000)
    state = pl.refresh_streak_state(Path(pl.LOG_DIR) / "paper.json")
    assert state["loss_streak"] == 1


def test_lost_csv_after_risk_insert_can_be_retried_once(monkeypatch, tmp_path):
    from datetime import datetime
    from core import circuit_breaker as cb

    monkeypatch.setattr(cb, "__file__", str(tmp_path / "core" / "circuit_breaker.py"))
    ledger = cb.CircuitBreaker()
    monkeypatch.setattr(ledger, "_market_now", lambda: datetime(2026, 4, 2, 23, 0))
    monkeypatch.setattr(ledger, "_alert_pnl_query_failopen", lambda *a: None)
    monkeypatch.setattr(pl, "_BREAKER", ledger)
    path = Path(pl.log_trade(replay(TOUCH)))
    snapshot = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(pl, "atomic_write", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError):
            pl.log_trade(replay(TOUCH, DROP))
    assert path.read_bytes() == snapshot
    before = ledger.status("crypto")
    assert before["daily_pnl"] < 0
    with pytest.raises(RuntimeError, match="retry"):
        pl.log_trade(replay(TOUCH, UP))
    pl.log_trade(replay(TOUCH, DROP))
    assert pl.read_records(path)[0]["exit_reason"] == "SL"
    assert ledger.status("crypto") == before

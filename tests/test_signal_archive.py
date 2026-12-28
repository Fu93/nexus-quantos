"""The research archive is read only and cannot act as a live recommendation."""
from datetime import datetime
import json
import sqlite3

import pytest

from api import data_bridge as bridge
from api.routers.signals import get_crypto_signals_route
from core import paths


@pytest.fixture
def archive(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr("core.market_time.now_naive", lambda: datetime(2026, 12, 21, 9))
    return tmp_path / "crypto_signals.db"


def save(path, **kwargs):
    row = {
        "ts": "2026-12-18 16:00", "symbol": "BTCUSDT", "price": 100, "side_score": 77.5,
        "direction": "short", "stop": 103, "target": 91, "funding": .01, "degraded": "",
    }
    row.update(kwargs)
    conn = sqlite3.connect(path)
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS crypto_sig (
            ts, symbol, price, side_score, direction, stop, target, funding, degraded
        )""")
        conn.execute("INSERT INTO crypto_sig VALUES (?,?,?,?,?,?,?,?,?)", tuple(row.values()))
        conn.commit()
    finally:
        conn.close()


def test_demo_never_discloses_local_signals_or_streaks(archive, monkeypatch):
    save(archive)
    (archive.parent / "crypto_streak_state.json").write_text('{"count":12}')
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(bridge, "db_session", lambda *a, **kw: pytest.fail("opened local archive"))
    r = get_crypto_signals_route()
    assert r["status"] == "DATA_UNAVAILABLE" and r["reason"] == "NO_DEMO_CRYPTO_HISTORY"
    assert r["signals"] == [] and r["streak_state"] is None and r["total_recorded"] is None


def test_recorded_order_is_by_taipei_minute_not_insertion_or_last_fetch_time(archive):
    save(archive)
    save(archive, ts="2026-12-17 13:10", symbol="ETHUSDT", side_score=67, funding=None, degraded="spot")
    before = archive.read_bytes()
    r = get_crypto_signals_route(1)
    assert r["status"] == "success" and r["basis"] == "RECORDED_HISTORY"
    assert r["timezone"] == "Asia/Taipei" and r["total_recorded"] == 2
    assert r["signals"] == [{
        "symbol": "BTCUSDT", "side": "SHORT", "price": 100, "sl": 103, "tp": 91,
        "timestamp": "2026-12-18 16:00", "funding_pct": .01, "funding": .01,
        "score": 77.5, "degraded": False,
    }]
    row = get_crypto_signals_route()["signals"][1]
    assert row["degraded"] and row["funding_pct"] is None
    assert archive.read_bytes() == before


def test_unrelated_table_cannot_be_promoted_to_a_signal(archive):
    assert get_crypto_signals_route()["reason"] == "NO_CRYPTO_ARCHIVE"
    assert not archive.exists()
    save(archive)
    conn = sqlite3.connect(archive)
    conn.execute("ALTER TABLE crypto_sig RENAME TO another_table")
    conn.close()
    data = get_crypto_signals_route()
    assert data["reason"] == "INVALID_CRYPTO_ARCHIVE" and not data["signals"]


@pytest.mark.parametrize("patch", [
    {"ts": "2026-12-21 09:01"}, {"ts": "2026-12-18"}, {"ts": None}, {"price": 0}, {"price": None},
    {"direction": None}, {"direction": "N/A"}, {"symbol": None}, {"symbol": "BTC"},
    {"stop": 90}, {"target": 0}, {"side_score": float("inf")}, {"funding": "fail"},
])
def test_invalid_rows_never_default_to_long(archive, patch):
    save(archive, **patch)
    data = get_crypto_signals_route()
    assert data["status"] == "DATA_UNAVAILABLE"
    assert data["reason"] == "INVALID_CRYPTO_ARCHIVE" and data["signals"] == []
    json.dumps(data, allow_nan=False)


@pytest.mark.parametrize("bad", [0, -1, 201, None, True])
def test_cannot_request_an_unbounded_history(archive, bad):
    save(archive)
    assert get_crypto_signals_route(bad)["reason"] == "INVALID_SIGNAL_LIMIT"

"""Provenance checks at the ledger, research and terminal boundaries."""
import asyncio
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import HTTPException

from api.routers import health, signals, terminal
from taiwan_strategy.analysis.ic_ir import compute_factor_ic_ir
from taiwan_strategy.risk.decay_monitor import DecayMonitor


@pytest.mark.parametrize("day,price", [
    ("2020-01-03", 200), ("2027-01-03", 200), ("2026-10-02", 0),
    ("2026-10-02", -5), ("2026-10-02", float("inf")),
])
@pytest.mark.parametrize("source", ["router", "csv"])
def test_invalid_marks_do_not_create_returns(tmp_path, monkeypatch, day, price, source):
    row = dict(stock_id="2330", date="2026-10-01", entry_price=100, long=1)
    monkeypatch.setattr(signals, "db_query", lambda *a, **kw: [row])
    monkeypatch.setattr(signals, "market_today", lambda: date(2026, 10, 4))
    monkeypatch.setattr(signals, "PRICE_CACHE_DIR", tmp_path)
    if source == "csv":
        (tmp_path / "2330.csv").write_text(f"date,close\n{day},{price}\n")
    monkeypatch.setattr("core.data_router.DataRouter.get_ohlcv",
                        lambda *a: ([day], [], [], [], [price], []))
    trade = signals.get_execution()["data"][0]
    assert trade["pnl_status"] == "UNAVAILABLE"
    assert trade["pnl_pct"] is trade["mark_date"] is None


def test_pending_closed_and_unrealized_are_distinct(tmp_path, monkeypatch):
    row = dict(stock_id="2330", date="2026-10-01", entry_price=100, long=1)
    monkeypatch.setattr(signals, "db_query", lambda *a, **kw: [
        dict(row, entry_price=None), dict(row, exit_date="2026-10-02"), row, dict(row, long=None),
    ])
    monkeypatch.setattr(signals, "market_today", lambda: date(2026, 10, 4))
    monkeypatch.setattr(signals, "PRICE_CACHE_DIR", tmp_path)
    (tmp_path / "2330.csv").write_text("date,close\n2026-10-02,105\n2026-10-01,100\n")
    pending, closed, marked, unknown = signals.get_execution()["data"]
    assert pending["status"] == "PENDING" and pending["slip_pct"] is None
    assert closed["status"] == "CLOSED" and closed["pnl_status"] == "UNAVAILABLE"
    assert marked["pnl_status"] == "MARK_TO_MARKET" and marked["pnl_pct"] == 5
    assert marked["mark_date"] == "2026-10-02"
    assert unknown["direction"] is unknown["pnl_pct"] is None


def test_missing_db_is_not_an_empty_account(monkeypatch, tmp_path):
    monkeypatch.setattr("api.database.STRATEGY_DB_PATH", tmp_path / "missing.db")
    for result in (signals.get_execution(), signals.get_exec_stats(), asyncio.run(health.get_strategy_health())):
        assert result["status"] == "DATA_UNAVAILABLE" and result["data"] is None


def test_unidentified_csv_cannot_enable_strategy(monkeypatch, tmp_path):
    csv = tmp_path / "trade_records.csv"
    csv.write_text("pnl_pct\n1\n2\n3\n4\n5\n")
    monkeypatch.setattr("core.paths.TRADE_RECORDS", csv)
    monkeypatch.setattr(health, "db_query", lambda *a, **kw: [])
    result = asyncio.run(health.get_strategy_health())["data"]
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["health_score"] is result["can_open_new"] is None


def test_factor_returns_require_same_date_and_unique_stocks():
    days = pd.bdate_range("2026-12-01", periods=9)
    px = {str(i): pd.Series([100 + i*j for j in range(9)], index=days) for i in range(10)}
    def ic(dates):
        frame = pd.DataFrame([dict(date=d, stock_id=i, rsi=int(i)) for d in dates for i in px])
        return compute_factor_ic_ir(frame, px, {"rsi": "RSI"})
    assert ic(days[:5])["status"] == "sufficient"
    assert ic(pd.bdate_range("2020-01-02", periods=5))["status"] == "insufficient"
    assert ic(days[:5].repeat(2))["status"] == "insufficient"
    for series in px.values():
        series.index = days[:5].append(pd.bdate_range("2027-12-01", periods=4))
    assert ic(days[:5])["status"] == "insufficient"


@pytest.mark.parametrize("value", [0, 1, -1])
def test_flat_returns_have_no_sharpe(value):
    monitor = DecayMonitor()
    result = monitor.evaluate_circuit_breaker([{"pnl_pct": value}] * monitor.rolling_window)
    assert result["sharpe"] is None and result["status"] != "HEALTHY"
    assert bool(result["is_triggered"]) == (value <= 0)
    assert monitor.evaluate_circuit_breaker([{}] * 20)["sample_size"] == 0


@pytest.mark.parametrize("n", [0, 14, 15])
def test_trail_uses_fourteen_true_ranges_or_refuses(monkeypatch, n):
    monkeypatch.setattr(terminal, "require_supplied_symbol", lambda *a, **kw: SimpleNamespace(code="2454"))
    bars = SimpleNamespace(highs=[1110]*n, lows=[1090]*n, closes=[1100]*n)
    monkeypatch.setattr("core.data_provider.DataProvider.get_kline", lambda *a, **kw: bars)
    req = dict(symbol="2454", entry_price=1100, current_price=1100, initial_stop=1020)
    if n < 15:
        with pytest.raises(HTTPException) as error:
            terminal.post_terminal_position_trailing_stop_route(req)
        assert error.value.status_code == 422 and error.value.detail == "ATR_14_UNAVAILABLE"
    else:
        import json
        result = json.loads(terminal.post_terminal_position_trailing_stop_route(req).body)
        assert result["atr_source"] == "daily_bars"
        assert result["details"]["atr_14"] == 20 and result["details"]["tick_unit"] == 5
        assert result["breakeven_stop"] == 1115


def test_defense_requires_position_and_atr_and_scales_levels_to_entry():
    from core.oms.defense_listener import RealtimeDefenseListener
    listener = RealtimeDefenseListener(broker_client=SimpleNamespace())
    with pytest.raises(ValueError):
        listener.register_position("2330")
    with pytest.raises(ValueError):
        listener.register_position("2330", shares=250, entry_price=1100)
    position = listener.register_position("2330", shares=250, entry_price=1100, atr_14=30)
    assert (position.initial_stop, position.tp1_price, position.tick_unit) == (1045, 1155, 5)

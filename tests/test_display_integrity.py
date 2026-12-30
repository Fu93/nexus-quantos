"""Provenance checks at the ledger, research and terminal boundaries."""
import asyncio
import json
from datetime import date, datetime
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
    monkeypatch.setattr(signals, "settled_session", lambda: date(2026, 10, 2))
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
    monkeypatch.setattr(signals, "settled_session", lambda: date(2026, 10, 2))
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


@pytest.mark.parametrize("symbol,entry,raw,source,expected", [
    ("2454", 1055, 1002.25, "fallback", 1005),
    ("2454", 1055, 1004, "volume_cost_anchor", 1005),
    ("2454", 1055, 1024, "volume_cost_anchor", 1020),
    ("2330", 101, 95.95, "fallback", 96),
    ("0050", 101, 95.95, "fallback", 95.95),
    ("2330", 12, 11.4, "fallback", 11.4),
])
def test_automatic_stop_respects_risk_cap_after_alignment(monkeypatch, symbol, entry, raw, source, expected):
    from core.tick_mesh import is_valid_tick_price, tw_tick_flags

    monkeypatch.setattr(terminal, "require_supplied_symbol", lambda *a, **kw: SimpleNamespace(code=symbol))
    monkeypatch.setattr(terminal, "_resolve_structural_initial_stop",
                        lambda *a: (raw, {"source": source, "stop_dist_pct": 5}))
    req = dict(symbol=symbol, entry_price=entry, current_price=entry, atr_14=1)
    result = json.loads(terminal.post_terminal_position_trailing_stop_route(req).body)
    assert result["initial_stop"] == result["effective_stop"] == expected
    assert is_valid_tick_price(expected, **tw_tick_flags(symbol))
    resolution = result["initial_stop_resolution"]
    assert resolution["source"] == source
    assert resolution["stop_dist_pct"] == round(100 * (entry - expected) / entry, 2) <= 5


@pytest.mark.parametrize("direction,entry,stop,target", [
    ("LONG", 12, 11.40, 12.60), ("SHORT", 12, 12.60, 11.40),
    ("LONG", 1055, 1005, 1110), ("SHORT", 1055, 1105, 1000),
])
def test_default_defense_levels_on_and_between_ticks(direction, entry, stop, target):
    from core.oms.defense_listener import RealtimeDefenseListener

    listener = RealtimeDefenseListener(broker_client=SimpleNamespace())
    position = listener.register_position("2330", direction=direction, shares=100, entry_price=entry, atr_14=1)
    assert (position.initial_stop, position.tp1_price) == (stop, target)


def test_factor_duplicate_normalized_date_excludes_only_that_observation():
    days = pd.bdate_range("2026-12-01", periods=9)
    px = {str(i): pd.Series([100 + i*j for j in range(9)], index=days) for i in range(11)}
    px["0"].loc[days[0] + pd.Timedelta(hours=9)] = 999
    frame = pd.DataFrame([dict(date=d, stock_id=i, rsi=int(i)) for d in days[:5] for i in px])

    def ic():
        return compute_factor_ic_ir(frame, px, {"rsi": "RSI"})

    assert ic()["status"] == "sufficient"
    del px["10"]
    assert ic()["status"] == "insufficient"
    assert ic()["factor_ic"][0]["detail"] == "有效快照日 4/5"


@pytest.mark.parametrize("source", ["router", "csv"])
@pytest.mark.parametrize("hour,expected_date,expected_pnl", [
    (13, "2026-09-11", 1), (14, "2026-09-14", 5),
])
def test_open_mark_requires_settlement_and_trading_day(monkeypatch, tmp_path, source, hour, expected_date, expected_pnl):
    monkeypatch.setattr("core.forming_bar_fix.market_now", lambda: datetime(2026, 9, 14, hour, 0))
    monkeypatch.setattr(signals, "PRICE_CACHE_DIR", tmp_path)
    row = dict(stock_id="2330", date="2026-09-11", entry_price=100, long=1)
    monkeypatch.setattr(signals, "db_query", lambda *a, **kw: [row])
    days = ["2026-09-11", "2026-09-13", "2026-09-14"]
    prices = [101, 200, 105]
    if source == "csv":
        pd.DataFrame({"date": days, "close": prices}).to_csv(tmp_path / "2330.csv", index=False)
    monkeypatch.setattr("core.data_router.DataRouter.get_ohlcv", lambda *a: (days, [], [], [], prices, []))
    trade = signals.get_execution()["data"][0]
    assert (trade["mark_date"], trade["pnl_pct"]) == (expected_date, expected_pnl)


def test_no_legal_automatic_stop_within_risk_limit(monkeypatch):
    from core.oms.defense_listener import RealtimeDefenseListener

    listener = RealtimeDefenseListener(broker_client=SimpleNamespace())
    with pytest.raises(ValueError, match="No valid stop tick"):
        listener.register_position("2330", shares=1, entry_price=0.10, atr_14=0.01)
    monkeypatch.setattr(terminal, "require_supplied_symbol", lambda *a, **kw: SimpleNamespace(code="2330"))
    monkeypatch.setattr(terminal, "_resolve_structural_initial_stop", lambda *a: (0.09, {"source": "fallback"}))
    with pytest.raises(HTTPException) as exc:
        terminal.post_terminal_position_trailing_stop_route(
            dict(symbol="2330", entry_price=0.10, current_price=0.10, atr_14=0.01))
    assert exc.value.status_code == 422 and exc.value.detail == "NO_VALID_STOP_TICK"

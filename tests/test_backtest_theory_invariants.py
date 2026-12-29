# -*- coding: utf-8 -*-
"""Focused invariants for backtest execution theory & degenerate metric handling."""

import pandas as pd

from taiwan_strategy.backtest.engine import (
    BacktestConfig,
    Position,
    Portfolio,
    _check_exit,
    compute_backtest_metrics,
)


def _make_long_pos(entry: float = 100.0, stop: float = 95.0, tp1: float = 105.0, tp2: float = 115.0) -> Position:
    return Position(
        stock_id="2330",
        entry_date="2026-01-02",
        entry_price=entry,
        shares=1000,
        entry_value=entry * 1000,
        stop_price=stop,
        trailing_stop=0.0,
        position_sizing_mult=1.0,
        industry="semi",
        current_value=entry * 1000,
        direction=1,
        max_hold_days=20,
        peak_close=entry,
        tp1_price=tp1,
        tp1_executed=False,
        tp2_price=tp2,
        tp2_executed=False,
        period="mid",
        atr=2.5,
        _orig_shares=1000,
    )


def test_default_intrabar_policy_is_sl_first():
    cfg = BacktestConfig(start_date="2026-01-01", end_date="2026-02-01")
    assert cfg.intrabar_policy == "sl_first"


def test_same_bar_sl_and_tp1_collision_defaults_to_sl_first():
    # Bullish bar opening closer to TP1 (104 vs TP1=105, SL=95) yet touching both SL and TP1.
    cfg = BacktestConfig(start_date="2026-01-01", end_date="2026-02-01", intrabar_policy="sl_first")
    pos = _make_long_pos(entry=100.0, stop=95.0, tp1=105.0, tp2=115.0)
    future_prices = pd.DataFrame(
        [{"date": "2026-01-05", "open": 104.0, "high": 106.0, "low": 94.0, "close": 105.5, "volume": 1_000_000}]
    )
    exit_price, exit_date, reason = _check_exit(pos, future_prices, cfg)
    assert exit_price == 95.0
    assert exit_date == "2026-01-05"
    assert "停損" in reason


def test_same_bar_collision_respects_nearest_open_when_explicit():
    cfg = BacktestConfig(start_date="2026-01-01", end_date="2026-02-01", intrabar_policy="nearest_open")
    pos = _make_long_pos(entry=100.0, stop=95.0, tp1=105.0, tp2=115.0)
    future_prices = pd.DataFrame(
        [{"date": "2026-01-05", "open": 104.0, "high": 106.0, "low": 94.0, "close": 105.5, "volume": 1_000_000}]
    )
    pos.shares = pos._orig_shares = 2000
    pos.current_value = pos.entry_value = 200000.
    portfolio, fills = Portfolio(cfg), []
    portfolio.add_position(pos)
    exit_price, _, _ = _check_exit(pos, future_prices, cfg, portfolio, fills)
    assert exit_price is None or exit_price != 95.0
    assert pos.tp1_executed is True and fills[0].shares == 1000


def test_calmar_is_none_on_zero_drawdown():
    dates = pd.date_range("2026-01-01", periods=10, freq="B")
    equities = [1_000_000.0 * (1.01 ** i) for i in range(10)]
    eq_df = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "total_equity": equities})
    eq_df["daily_return"] = eq_df["total_equity"].pct_change().fillna(0.0)
    metrics = compute_backtest_metrics(eq_df)
    assert metrics["max_drawdown"] == 0.0
    assert metrics["calmar"] is None


def test_institutional_margin_balance_branches_are_both_active():
    from taiwan_strategy.factors.institutional import build_institutional_factors

    margin_drop = pd.DataFrame({"margin_balance": [1000, 990, 970, 950, 930, 900]})
    res_drop = build_institutional_factors({}, margin_data=margin_drop)
    assert res_drop["margin_change_pct"] == -10.0
    assert res_drop["institutional_score"] == 58.0

    margin_surge = pd.DataFrame({"margin_balance": [1000, 1020, 1050, 1080, 1120, 1150]})
    res_surge = build_institutional_factors({}, margin_data=margin_surge)
    assert res_surge["margin_change_pct"] == 15.0
    assert res_surge["institutional_score"] == 42.0


def test_trading_calendar_helpers_and_crawler_imports():
    from datetime import date, datetime, timezone, timedelta
    from core.trading_calendar import has_calendar_coverage, current_session_day
    import taiwan_strategy.crawler.institutional_crawler  # noqa: F401
    import taiwan_strategy.crawler.adr_crawler  # noqa: F401

    assert has_calendar_coverage(date(2026, 10, 15)) is True
    assert has_calendar_coverage(date(1999, 1, 1)) is False
    # Sunday 2026-10-18 in Taipei should roll back to Friday 2026-10-16
    sunday_tpe = datetime(2026, 10, 18, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    assert current_session_day(sunday_tpe) == date(2026, 10, 16)


def test_module_source_state_repr_is_reachable():
    from core.source_health import ModuleSourceState

    st = ModuleSourceState("core.demo", "/tmp/demo.py", 123, False, "/tmp/demo.py")
    assert repr(st).startswith("<ModuleSourceState core.demo ")

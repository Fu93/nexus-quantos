# -*- coding: utf-8 -*-
"""
Adversarial & invariant regression suite for Flagship Phase 1 fixes (D1-01 .. D1-07).
Verifies fail-closed cold-start behavior, R-multiple cost dimensionality,
entry-bar stop-loss enforcement, live alternative-data reason wiring,
arbitrage friction realism, and statutory Point-in-Time (PIT) fundamental filtering.
"""

from __future__ import annotations

import pandas as pd
import pytest
from fastapi.testclient import TestClient


def test_d1_01_market_breadth_missing_table_fails_closed_without_500(tmp_path, monkeypatch):
    """D1-01: Missing market_breadth_daily table must return 200 DATA_UNAVAILABLE, never HTTP 500."""
    import sqlite3
    import core.market_breadth_engine as mb
    import app as app_mod

    empty_db = tmp_path / "empty_inst.db"
    conn = sqlite3.connect(str(empty_db))
    conn.execute("CREATE TABLE dummy (id INTEGER)")
    conn.commit()
    conn.close()

    assert mb.get_latest_market_breadth(str(empty_db)) is None

    monkeypatch.setattr(mb, "DB_PATH", str(empty_db))
    monkeypatch.setattr(
        mb,
        "get_latest_market_breadth",
        lambda db_path=str(empty_db), target_date=None: None,
    )
    client = TestClient(app_mod.app)
    resp = client.get("/api/terminal/market_breadth")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "DATA_UNAVAILABLE"
    assert payload["data"]["breadth_regime"] == "DATA_UNAVAILABLE"


def test_d1_02_strategy_health_zero_trades_returns_insufficient_data(tmp_path, monkeypatch):
    """D1-02: Zero closed trades must return INSUFFICIENT_DATA with null score, never 100/HEALTHY."""
    import api.routers.health as health_router
    import core.paths as paths_mod
    import app as app_mod

    monkeypatch.setattr(health_router, "db_query", lambda *a, **kw: [])
    monkeypatch.setattr(paths_mod, "TRADE_RECORDS", tmp_path / "nonexistent_trades.csv")

    client = TestClient(app_mod.app)
    resp = client.get("/api/strategy_health")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["has_closed_data"] is False
    assert data["closed_trades_count"] == 0
    assert data["status"] == "INSUFFICIENT_DATA"
    assert data["level"] == "INSUFFICIENT_DATA"
    assert data["health_score"] is None
    assert data["score"] is None
    assert data["sizing_multiplier"] is None


def test_d1_03_wfo_exit_pnl_converts_cost_to_r_units_and_enforces_sl_first():
    """D1-03: Cost fraction (e.g. 0.002 = 20 bps) must scale by entry/risk into R units, and same-bar SL+TP must resolve SL-first."""
    import wfo_validate as wfo

    # Entry = 100, Stop = 99 (1R = 1.0 = 1% of notional), Target = 102 (2R).
    # Round-trip notional cost = 0.002 (0.2% of entry = 0.20 price units = 0.20 R, NOT 0.002 R!).
    sig = {"idx": 0, "entry_idx": 1, "entry": 100.0, "stop": 99.0, "target": 102.0, "side": "long", "rr": 2.0}
    o = [100.0, 100.0]
    h = [100.5, 102.5]  # Bar 1 hits target (102.5 >= 102.0)
    l = [99.5, 99.5]    # Bar 1 does NOT hit stop (99.5 > 99.0)
    c = [100.0, 102.2]

    pnl_tp = wfo.exit_pnl(sig, o, h, l, c, cost=0.002)
    assert pnl_tp == pytest.approx(2.0 - 0.2, abs=1e-6)

    # Same-bar collision (bullish bar c > o and o closer to target in distance if asymmetric, yet l <= stop AND h >= target):
    # Must STILL enforce conservative sl_first (-1.0R - 0.2R = -1.2R).
    l_collision = [99.5, 98.8]
    pnl_collision = wfo.exit_pnl(sig, o, h, l_collision, c, cost=0.002)
    assert pnl_collision == pytest.approx(-1.0 - 0.2, abs=1e-6)


def test_d1_04_paper_logger_enforces_entry_bar_stop_loss(monkeypatch):
    """D1-04: Limit order filled on bar hit_i that crashes through SL on the same bar must NOT receive intrabar immunity."""
    import paper_logger as pl

    t0_ms = 1_700_000_000_000
    bar_4h = 4 * 3600 * 1000
    bar_1h = 3600 * 1000
    # 10 closed 4h bars prior to t0_ms with range 2.0 -> ATR = 2.0
    k4 = [
        {"ts_ms": t0_ms - (12 - i) * bar_4h, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0}
        for i in range(11)
    ]
    # Signal after t0_ms: bar 0 starts at 103 (above zone [99.5, 100.0]);
    # bar 1 dips into zone (touches 100.0) AND flash-crashes to 94.0 (well below SL = 100 - 1.5*2 = 97.0),
    # then bar 2 bounces back to 105 (above TP = 103). Old code skipped bar 1 and recorded a false TP!
    k1 = [
        {"ts_ms": t0_ms + 1 * bar_1h, "o": 103.0, "h": 103.5, "l": 102.0, "c": 102.5},
        {"ts_ms": t0_ms + 2 * bar_1h, "o": 102.5, "h": 102.5, "l": 94.0, "c": 98.5},
        {"ts_ms": t0_ms + 3 * bar_1h, "o": 98.5, "h": 105.0, "l": 98.5, "c": 104.5},
    ]
    monkeypatch.setattr(pl.hdf, "fetch_klines_hist", lambda sym, tf, days: k4 if tf == "4h" else k1)
    monkeypatch.setattr(pl.mt, "epoch_ms", lambda ts: t0_ms)
    monkeypatch.setattr(pl.mt, "epoch_to_str", lambda ms: str(ms))

    rec = pl.simulate_trade(
        symbol="BTCUSDT",
        direction="long",
        entry_area_low=99.5,
        entry_area_high=100.0,
        ts_signal="2026-10-01T00:00:00Z",
        sl_mult=1.5,
        rr=1.0,
        signal_price=103.0,
    )
    assert rec is not None
    assert rec["exit_reason"] == "SL"


def test_d1_05_live_signal_alt_data_appends_fund_reasons_without_keyerror(monkeypatch):
    """D1-05: Live mode TDCC & branch bonuses must append to fund_reasons without raising KeyError('reasons')."""
    import taiwan_strategy.scoring.signal as sig_mod
    from core.indicators import calc_indicators

    class DummyScraper:
        def run_tdcc_scraping(self, stock_id, date_str=None):
            return {"major_holder_pct": 68.5}

        def run_branch_scraping(self, stock_id, date_str=None):
            return {"branch_net_buy_ratio": 0.18}

    monkeypatch.setattr(sig_mod, "_GLOBAL_SCRAPER_MGR", DummyScraper())

    dates = pd.date_range("2026-06-01", periods=80, freq="B")
    df = pd.DataFrame({
        "date": dates,
        "open": [100.0 + i * 0.3 for i in range(80)],
        "high": [101.0 + i * 0.3 for i in range(80)],
        "low": [99.0 + i * 0.3 for i in range(80)],
        "close": [100.5 + i * 0.3 for i in range(80)],
        "volume": [2_000_000] * 80,
    })
    df = calc_indicators(df)
    caller_reasons = ["營收成長"]
    res = sig_mod.generate_signal(
        stock_id="2330",
        score=82.0,
        reasons=caller_reasons,
        df=df,
        regime="bull",
        as_of_date="2026-10-15",
        mode="live",
    )
    assert res["major_holder_pct"] == pytest.approx(68.5)
    assert res["branch_net_buy_ratio"] == pytest.approx(0.18)
    assert any("千張大戶持股集中" in r for r in res["fund_reasons"])
    assert any("主力分點淨買超" in r for r in res["fund_reasons"])
    assert caller_reasons == ["營收成長"], "Caller list must not be mutated in place"


def test_d1_06_arbitrage_engines_deduct_statutory_frictions():
    """D1-06: CB delta-neutral hedge & Crypto cash-and-carry must deduct statutory taxes/commissions/fees."""
    from core.cb_arbitrage_advanced import AdvancedCBArbitrageEngine
    from core.cb_arbitrage_engine import CBArbitrageEngine
    from core.cross_market_arbitrage_engine import CrossMarketArbitrageEngine

    adv = AdvancedCBArbitrageEngine()
    plan = adv.compute_delta_neutral_hedge_plan(
        symbol="2382",
        cb_code="23821",
        holding_cb_bonds=10,
        stock_price=300.0,
        conversion_price=280.0,
    )
    zero_shock = next(s for s in plan["convexity_scenarios"] if s["price_shock_pct"] == "+0%")
    assert zero_shock["friction_cost_twd"] > 0
    assert zero_shock["net_portfolio_pnl_twd"] == -zero_shock["friction_cost_twd"]

    # -1.2% gross CB discount after ~0.51% TWSE short tax + commissions + SBL borrow -> net ~0.69% (< 1.0% threshold)
    cb_eng = CBArbitrageEngine()
    shallow_discount = cb_eng.analyze_cb(
        {"cb_code": "99991", "cb_name": "測試一", "underlying_code": "9999", "conversion_price": 100.0, "cb_market_price": 98.8},
        spot_price=100.0,
    )
    assert shallow_discount["net_arbitrage_spread_pct"] < 1.0
    assert shallow_discount["state"] != "DISCOUNT_ARBITRAGE"

    # Crypto cash-and-carry: tiny +0.011% 8h funding (~12.04% gross p.a.) after 4-leg 30bps fee drag must NOT trigger entry
    cm_eng = CrossMarketArbitrageEngine(min_annual_yield_pct=12.0)
    for k_idx, spread in enumerate([90.0, 110.0, 85.0, 115.0, 95.0, 105.0, 92.0, 108.0]):
        cm_eng.evaluate_crypto_cash_and_carry(60000.0, 60000.0 + spread, 0.011)
    sig = cm_eng.evaluate_crypto_cash_and_carry(60000.0, 60125.0, 0.011)
    assert sig.annualized_yield_pct < 12.0
    assert sig.action == "HOLD"


def test_d1_07_pit_fundamentals_strip_unfiled_future_revenue_and_quarters(tmp_path, monkeypatch):
    """D1-07: Point-in-Time gate must strip revenue before 10th of next month and Q2 EPS before Aug 14."""
    import core.pit_engine as pit_mod

    monkeypatch.setattr(pit_mod, "DB_PATH", str(tmp_path / "no_inst.db"))
    monkeypatch.setattr(pit_mod, "BASE_DIR", str(tmp_path))

    leaked_snapshot = {
        "stock_id": "2330",
        "rev_ym": "2026-07",
        "rev_yoy": 45.0,       # Statutory deadline: 2026-08-10
        "eps_quarter": "2026Q2",
        "eps_q": 11.5,         # Statutory deadline: 2026-08-14
    }

    # On 2026-08-05: neither July revenue (due Aug 10) nor Q2 EPS (due Aug 14) is legally public!
    early = pit_mod.PITFinancialService.resolve_pit_fundamentals("2330", "2026-08-05", leaked_snapshot)
    assert early["rev_yoy"] is None
    assert early["eps_q"] is None
    assert early["pit_compliant"] is True

    # On 2026-08-12: July revenue IS public (>= Aug 10), Q2 EPS is STILL unfiled (< Aug 14)!
    mid = pit_mod.PITFinancialService.resolve_pit_fundamentals("2330", "2026-08-12", leaked_snapshot)
    assert mid["rev_yoy"] == pytest.approx(45.0)
    assert mid["eps_q"] is None

    # On 2026-08-15: Both are legally filed and available.
    after = pit_mod.PITFinancialService.resolve_pit_fundamentals("2330", "2026-08-15", leaked_snapshot)
    assert after["rev_yoy"] == pytest.approx(45.0)
    assert after["eps_q"] == pytest.approx(11.5)

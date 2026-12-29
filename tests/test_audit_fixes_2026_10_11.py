# -*- coding: utf-8 -*-
"""
tests/test_audit_fixes_2026_10_11.py
================================================================================
深度審計 (2026-10-11) 修復回歸測試 — 對抗性 (Adversarial) 測試套件。

覆蓋 Phase 1 (安全/稅務/資料) + Phase 2 (金融不變量) 全部修復點。
每一項測試都針對「舊碼會靜默產生錯誤結果」的具體場景，斷言修復後的正確行為。

運行:
    python -m pytest tests/test_audit_fixes_2026_10_11.py -q
"""

import sys
import os
import math
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.execution_cost_engine import ExecutionCostEngine
from core.regime_sizing_engine import RegimeSizingEngine, MarketRegimeState
from core.partitioned_lakehouse import _SAFE_SYMBOL_RE
from core.regulatory_guardrail import parse_regulatory_end_date
from core.broker_shioaji import ShioajiBrokerClient
from core.data_router import DataRouter, _running_under_test
from core.oms.crypto_broker import CryptoBrokerClient
from core.oms.router import PaperBrokerClient
from core.oms.order import Order, OrderAction, OrderPriceType, OrderStatus
from core.oms.defense_listener import RealtimeDefenseListener
from core.backtest_score_validator import validate_strategy_dsr
from core.trading_constants import sell_tax_rate


# ───────────────────────── Phase 1 ─────────────────────────

def test_p1_adv_cap_respected():
    """P1-1: ADV 流動性上限不得再被 max(0.005) 地板無條件拉滿 (2.5x 超額)。"""
    w, _ = ExecutionCostEngine.apply_portfolio_liquidity_constraints(
        weights=[0.5, 0.5], symbols=["2330", "2454"],
        prices=[1000.0, 1000.0], adv_20_shares=[1000, 1000],
        portfolio_capital=10_000_000, max_adv_pct=0.02)
    cap = 1000 * 0.02 * 1000 / 10_000_000
    assert all(x <= cap + 1e-9 for x in w), f"ADV cap breached: {w} > {cap}"
    assert sum(w) <= 1.0 + 1e-9


def test_p1_20pct_position_cap():
    """P1-2: 高價權值股不得因資金限制被無條件補滿 1 張 (20% 上限鉗制)。"""
    eng = RegimeSizingEngine()
    eng.detect_regime = lambda *a, **k: MarketRegimeState(
        "2026-10-09", 22000, 21800, 21500, 200, 0.3, "多頭", 1.0, False, "t")
    r = eng.calculate_position_size(
        symbol="2330", account_equity=1_000_000, entry_price=100.0,
        stop_loss_price=99.0, base_risk_pct=1.0)
    assert r.capital_allocation_pct <= 20.0 + 1e-9, \
        f"20% cap breached: {r.capital_allocation_pct}%"


def test_p1_sql_injection_blocked():
    """P1-3: partition 查詢符號白名單阻擋 SQL 注入載荷。"""
    payloads = ["2330' OR '1'='1", "x' UNION SELECT sql FROM sqlite_master--",
                "'; DROP TABLE broker_trades--", "../../etc/passwd"]
    for p in payloads:
        assert not _SAFE_SYMBOL_RE.match(p), f"injection payload accepted: {p!r}"
    assert _SAFE_SYMBOL_RE.match("2330")
    assert _SAFE_SYMBOL_RE.match("0050.TW") or _SAFE_SYMBOL_RE.match("0050")


def test_p1_cjk_regulatory_date():
    """P1-4: 民國年月日 (115年10月05日) 必須解析，否則處置期滿永不解除(終身封鎖)。"""
    assert parse_regulatory_end_date("115年10月05日") is not None
    assert parse_regulatory_end_date("115年10月05日至115年10月20日") is not None
    # 仍相容舊 ASCII 格式
    assert parse_regulatory_end_date("115/10/05") is not None


def test_p1_etf_tax_matrix():
    """P1-5: ETF 賣出稅率 0.1%，個股 0.3%，舊碼無 ETF 分支會超收 3 倍。"""
    assert ShioajiBrokerClient._calc_sell_tax("0050", 100_000) == 100
    assert ShioajiBrokerClient._calc_sell_tax("2330", 100_000) == 300


def test_p1_cache_symbol_gate_blocks_mock():
    """P1-7: 代號閘門拒絕非合法格式 (防 9999_TWO.json 事故)。"""
    assert not DataRouter._is_writable_cache_code("';DROP--")
    assert not DataRouter._is_writable_cache_code("")
    assert DataRouter._is_writable_cache_code("2330")
    assert DataRouter._is_writable_cache_code("0050")
    assert DataRouter._is_writable_cache_code("TWII")


# ───────────────────────── Phase 2 ─────────────────────────

def test_p2_crypto_margin_blocks_overleverage():
    """P0-1: 1000 USDT @ 5x 不得開出 100,000 USDT 名目 (舊碼只扣手續費，無限印鈔)。"""
    b = CryptoBrokerClient(initial_usdt=1000.0, default_leverage=5.0)
    r = b.submit_order("BTCUSDT", "BUY", 100.0, 1000.0)  # notional 100k, need 20k margin
    assert r["status"] == "REJECTED", f"over-leverage not blocked: {r}"
    assert "INSUFFICIENT_MARGIN" in r.get("error_reason", "")


def test_p2_crypto_reversal_full_settle():
    """P0-2: 反向單超量部分必須建立反向倉，不得靜默截斷生成虛假 PnL。"""
    b = CryptoBrokerClient(initial_usdt=5000.0, default_leverage=5.0)
    b.submit_order("BTCUSDT", "BUY", 100.0, 40.0)
    r = b.submit_order("BTCUSDT", "SELL", 110.0, 80.0)  # close 40 + open short 40
    assert r["status"] == "FILLED"
    assert r["filled_quantity"] == 80.0
    pos = b.positions["BTCUSDT"]
    assert pos["direction"] == "SHORT"
    assert abs(pos["size"] - 40.0) < 1e-6


def test_p2_crypto_margin_conservation():
    """P0-1/2: 資產守恆 — collateral + locked == initial + realized − fees。"""
    b = CryptoBrokerClient(initial_usdt=2000.0, default_leverage=5.0)
    b.submit_order("BTCUSDT", "BUY", 100.0, 40.0)
    b.submit_order("BTCUSDT", "SELL", 110.0, 80.0)
    locked = sum(p.get("margin_locked", 0.0) for p in b.positions.values())
    left = b.collateral_usdt + locked
    right = 2000.0 + b.realized_pnl_usdt - b.total_fees_usdt
    assert abs(left - right) < 1e-6, f"margin not conserved: {left} vs {right}"


def test_p2_router_idempotent_replay():
    """P0-3: 同一 Order 物件重放不得二次結算 (雙重成交/雙重扣款)。"""
    # 資本 10M：10,000 股 × 100 元 = 1M 需 ≤ 20% 淨值 (風控單一標的曝險上限)
    b = PaperBrokerClient(initial_cash=10_000_000.0)
    o = Order(order_id="TW-REPLAY-1", stock_id="2330", action=OrderAction.BUY,
              quantity=10000, price=100.0, order_type=OrderPriceType.LMT,
              status=OrderStatus.PENDING)
    r1 = b.submit_order(order=o)
    cash1 = b.get_account_summary()["cash_balance_twd"]
    r2 = b.submit_order(order=o)
    cash2 = b.get_account_summary()["cash_balance_twd"]
    assert r1["status"] == "FILLED" and r2["status"] == "FILLED"
    assert cash1 == cash2, f"double-settle: {cash1} -> {cash2}"


def test_p2_router_naked_short_blocked():
    """現貨嚴禁裸賣 (不變量 #1)。"""
    b = PaperBrokerClient(initial_cash=2_000_000.0)
    r = b.submit_order(symbol="3008", action="SELL", price=50.0, lots=1, order_type="LMT")
    assert r["status"] == "REJECTED"
    assert "NAKED_SHORT" in r.get("error_reason", "")


def test_p2_defense_oddlot_exact_exit():
    """P0-4: 零股部位平倉必須精確股數，不得湊整張造成超賣/裸空。"""
    b = PaperBrokerClient(initial_cash=10_000_000.0)
    buy = Order(order_id="BUY-ODD", stock_id="2330", action=OrderAction.BUY,
                quantity=500, price=500.0, order_type=OrderPriceType.LMT,
                status=OrderStatus.PENDING)
    b.submit_order(order=buy)
    dl = RealtimeDefenseListener(broker_client=b)
    pos = dl.register_position(symbol="2330", direction="LONG", shares=500,
                               entry_price=500.0, initial_stop=490.0, atr_14=10.0)
    rec = dl.process_tick({"symbol": "2330", "price": 485.0, "bid1": 485.0, "ask1": 486.0})
    assert rec is not None and pos.is_triggered
    assert b.get_positions().get("2330") is None, "odd-lot position not fully exited"


def test_p2_defense_rejected_exit_not_locked():
    """P0-4: 平倉被拒(無持股)時不得標記 is_triggered，部位保持可重觸發(不永久裸露)。"""
    b = PaperBrokerClient(initial_cash=1_000_000.0)
    dl = RealtimeDefenseListener(broker_client=b)
    pos = dl.register_position(symbol="2330", direction="LONG", shares=500,
                               entry_price=500.0, initial_stop=490.0, atr_14=10.0)
    rec = dl.process_tick({"symbol": "2330", "price": 485.0, "bid1": 485.0, "ask1": 486.0})
    assert rec is None
    assert pos.is_triggered is False
    assert getattr(pos, "_exit_in_flight", None) is False


def test_p2_dsr_scale_alignment():
    """P0-5: DSR 頻率對齊 — 多次試驗的 DSR 必須因選擇偏差而低於單次, 弱策略必須被拒。"""
    import random
    random.seed(7)
    rets = [0.0008 + 0.01 * random.gauss(0, 1) for _ in range(500)]
    single = validate_strategy_dsr(returns=rets, num_trials=1, benchmark_sharpe=0.0)
    multi = validate_strategy_dsr(returns=rets, num_trials=50, benchmark_sharpe=0.0)
    assert multi["dsr"] <= single["dsr"] + 1e-9, "selection penalty missing"
    random.seed(3)
    weak = [0.0000 + 0.01 * random.gauss(0, 1) for _ in range(500)]
    rw = validate_strategy_dsr(returns=weak, num_trials=100, benchmark_sharpe=0.0)
    assert not rw["pass_dsr"], "weak strategy must be rejected"


def test_p2_ssot_tax_consistency():
    """P3 SSOT: 單一事實來源稅率與各路徑一致。"""
    assert sell_tax_rate("2330") == 0.0030
    assert sell_tax_rate("0050") == 0.0010
    assert sell_tax_rate("2330", is_day_trade=True) == 0.0015


# ───────────── 2026-10-11 第二輪：P1-3 / P1-8 / P2-1~7 / P3-2 回歸 ─────────────


def test_p1_8_entry_bar_target_detected():
    """P1-8: 進場當根即觸及 target 必須計為達標（舊碼自 hit_i+1 結算而漏判）。"""
    from forward_validate import _validate_legacy_core
    bars = [
        {"o": 100.0, "h": 112.0, "l": 99.5, "c": 101.0, "ts_ms": 0},
        {"o": 101.0, "h": 103.0, "l": 99.0, "c": 100.0, "ts_ms": 3_600_000},
    ]
    res = {}
    _validate_legacy_core(bars, 0, 101.0, "long", 98.0, 110.0, res)
    assert res["result"] == "達標", res


def test_p1_8_entry_bar_stop_beats_target():
    """P1-8: 進場當根同時觸損與觸盈 → 一律先觸損（adverse selection）。"""
    from forward_validate import _validate_legacy_core
    bars = [{"o": 101.0, "h": 112.0, "l": 97.0, "c": 105.0, "ts_ms": 0}]
    res = {}
    _validate_legacy_core(bars, 0, 101.0, "long", 98.0, 110.0, res)
    assert res["result"] == "止損", res


def test_p1_3_liquidity_heatmap_marked_synthetic(monkeypatch):
    """P1-3: 日線推導熱圖必須標記 synthetic，且不得捏造掛單量。"""
    import types
    from core import data_provider as dp_mod
    from core.liquidity_heatmap_engine import LiquidityHeatmapEngine
    n = 80
    kd = types.SimpleNamespace(
        dates=["2026-01-%02d" % ((i % 28) + 1) for i in range(n)],
        closes=[100.0 + i * 0.1 for i in range(n)],
        highs=[101.0 + i * 0.1 for i in range(n)],
        lows=[99.0 + i * 0.1 for i in range(n)],
        volumes=[1000.0] * n,
    )
    monkeypatch.setattr(dp_mod.DataProvider, "get_kline", classmethod(lambda cls, code, days=250: kd))
    out = LiquidityHeatmapEngine().generate_liquidity_heatmap("2330")
    assert out["synthetic"] is True
    assert out["data_quality"] == "DERIVED_FROM_DAILY_BARS"
    assert out["order_book_available"] is False
    for wall in out["liquidity_walls"]:
        assert "非實證掛單" in wall["comment"]
        assert "estimated_lots" in wall


def test_p1_3_footprint_marked_synthetic():
    """P1-3: 日線 OHLC 推導的足跡圖必須明示 synthetic，禁止冒充真實訂單流。"""
    from core.footprint_engine import FootprintClusterEngine
    candles = [
        {"time": f"t{i}", "open": 100.0, "high": 102.0, "low": 99.0,
         "close": 101.0, "volume": 5000}
        for i in range(5)
    ]
    out = FootprintClusterEngine().generate_footprint_series("2330", candles, num_bars=5)
    assert out["synthetic"] is True
    assert out["data_quality"] == "SYNTHETIC_FROM_DAILY_OHLC"
    assert out["order_flow_available"] is False
    assert "非真實逐筆" in out["warning"]


def test_p2_disposal_pit_predicate(tmp_path, monkeypatch):
    """P2-1: 歷史基準日不得讀到未來的處置紀錄（PIT 前視）。"""
    import sqlite3
    from core.disposal_stock_engine import DisposalStockEngine
    try:
        from core.lakehouse_manager import LakehouseManager
        monkeypatch.setattr(LakehouseManager, "is_regulatory_ready", lambda self: False, raising=False)
    except Exception:
        pass
    db = tmp_path / "inst.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE regulatory_status (date TEXT NOT NULL, stock_id TEXT NOT NULL,"
        " stock_name TEXT, status TEXT, disposition_type TEXT, period TEXT, reason TEXT,"
        " market TEXT, updated_at TEXT, PRIMARY KEY (date, stock_id))"
    )
    conn.execute(
        "INSERT INTO regulatory_status VALUES"
        " ('2026-10-01','2330','台積電','DISPOSITION','5_MIN','115/10/01~115/10/20','r','TW','x')"
    )
    conn.commit()
    conn.close()
    eng = DisposalStockEngine(db_path=str(db))
    assert eng._get_db_disposal("2330", as_of_date="2024-01-01") is None
    assert eng._get_db_disposal("2330") is not None


def test_p2_calendar_failure_does_not_guess(monkeypatch, tmp_path):
    """P2-2: 曆法層不可用時不得以「週末推測」把新鮮快取誤判為過期（2026-10-09 事故）。"""
    import json as _json
    from core import data_router as dr
    cache = tmp_path / "tw_cache"
    cache.mkdir()
    stale = {
        "dates": ["2020-01-02", "2020-01-03"],
        "o": [10.0, 10.5], "h": [11.0, 11.5], "l": [9.0, 9.5],
        "c": [10.2, 10.7], "v": [100.0, 110.0],
    }
    (cache / "2330_TW.json").write_text(_json.dumps(stale), encoding="utf-8")
    monkeypatch.setattr(dr, "TW_CACHE_DIR", str(cache))

    def _boom():
        raise RuntimeError("calendar unavailable")

    monkeypatch.setattr(dr, "_expected_latest_tw_bar_day", _boom)
    res = dr.DataRouter()._fetch_primary("2330", False)
    assert res is not None, "日曆不可用時不得猜測日期而把快取誤判為過期"
    assert res[0] == stale["dates"]


def test_p2_dual_marks_adj_unavailable(monkeypatch):
    """P2-3: 復權失敗必須誠實標記，不得以 1.0 讓未還原價靜默等於還原價。"""
    from core.data_router import DataRouter
    r = DataRouter()
    monkeypatch.setattr(
        r, "get_ohlcv",
        lambda *a, **k: (["2026-01-02"], [10.0], [11.0], [9.0], [10.5], [100.0]),
    )

    def _boom(*a, **k):
        raise RuntimeError("DATA_UNAVAILABLE")

    monkeypatch.setattr(r, "get_ohlcv_adj", _boom)
    d = r.get_ohlcv_dual("2330", range_="1y")
    assert d["adj_available"] is False
    assert d["data_quality"] == "DATA_UNAVAILABLE_ADJ_FACTORS"


def test_p2_dual_marks_adj_available(monkeypatch):
    """P2-3: 成功取得復權時標記 OK 且係數正確。"""
    from core.data_router import DataRouter
    r = DataRouter()
    monkeypatch.setattr(
        r, "get_ohlcv",
        lambda *a, **k: (["2026-01-02"], [10.0], [11.0], [9.0], [10.0], [100.0]),
    )
    monkeypatch.setattr(r, "get_ohlcv_adj", lambda *a, **k: (["2026-01-02"], [9.0]))
    d = r.get_ohlcv_dual("2330", range_="1y")
    assert d["adj_available"] is True
    assert d["data_quality"] == "OK"
    assert abs(d["adj_factors"][0] - 0.9) < 1e-9


def test_p2_sanitizer_drops_missing_close():
    """P2-4: 缺漏收盤不得以前值 Forward Fill 製造價點，應剔除該列。"""
    from core.data_router import DataSanitizer
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    out_d, o, h, l, c, v = DataSanitizer.sanitize_ohlcv(
        dates, [10.0, 10.0, 10.0], [11.0, 11.0, 12.0], [9.0, 9.0, 9.0],
        [10.0, None, 12.0], [1.0, 1.0, 1.0],
    )
    assert out_d == ["2026-01-01", "2026-01-03"]
    assert c == [10.0, 12.0]
    assert len(c) == len(out_d) == len(o) == len(h) == len(l) == len(v)


def test_p2_cache_nulls_not_filled_with_today(monkeypatch, tmp_path):
    """P2-5: 歷史空洞不得用任何其他交易日的價格填充。"""
    import json as _json
    from core import market_data_sync as mds
    cache = tmp_path / "tw_cache"
    cache.mkdir()
    payload = {
        "dates": ["2026-01-05", "2026-01-06", "2026-01-07"],
        "o": [10.0, 10.0, 10.0], "h": [11.0, 11.0, 11.0],
        "l": [9.0, 9.0, 9.0], "c": [None, 10.0, 10.5], "v": [100.0, 100.0, 100.0],
    }
    (cache / "2330_TW.json").write_text(_json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(mds, "TW_CACHE_DIR", str(cache))
    sync = mds.MarketDataSync(db_path=str(tmp_path / "institutional.db"))
    today_q = {"o": 98.0, "h": 100.0, "l": 97.0, "c": 99.0, "v": 500.0, "board": ".TW"}
    issues = {}
    assert sync._apply_quotes_to_tw_cache({"2330": today_q}, "2026-01-07", issues=issues) == 0
    assert issues == {"2330_TW.json": "INVALID_HISTORICAL_BAR"}
    assert _json.loads((cache / "2330_TW.json").read_text(encoding="utf-8")) == payload


def test_p2_db_query_strict_and_no_leak(monkeypatch, tmp_path):
    """P2-6: 連線必定釋放；預設相容回空，strict 則 fail-honest 上拋。"""
    import pytest
    import api.database as db
    monkeypatch.setattr(db, "STRATEGY_DB_PATH", tmp_path / "missing.db")
    assert db.db_query("SELECT 1") == []
    with pytest.raises(Exception):
        db.db_query("SELECT 1", strict=True)


def test_p2_signals_scan_date_not_hardcoded(monkeypatch, tmp_path):
    """P2-7: legacy cards 分支的掃描日與 is_stale 必須由檔案 mtime 推導，不得硬編碼。"""
    from datetime import datetime, timedelta, timezone
    import api.routers.signals as sig

    monkeypatch.setattr(sig, "DAILY_SCAN_DIR", tmp_path / "missing")
    monkeypatch.setattr(sig, "RUNTIME_ROOT", tmp_path)
    now = datetime(2026, 10, 12, 8, 30, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(sig, "market_now", lambda: now)
    cards = tmp_path / "reports/latest_cards.json"
    cards.parent.mkdir()
    cards.write_text('[{"code":"2330","decision_card":{"action":"觀望防守"}}]', encoding="utf-8")
    # 16:15 UTC is already the next calendar day in Taipei.
    stamp = datetime(2026, 10, 4, 16, 15, tzinfo=timezone.utc).timestamp()
    os.utime(cards, (stamp, stamp))
    signals, scan_date, is_stale = sig._load_latest_short_signals()
    assert scan_date == "2026-10-05"
    assert signals[0]["direction"] == "NEUTRAL"
    assert is_stale is True
    assert isinstance(is_stale, bool)


# ───────────── 2026-10-11 第三輪：摩擦 SSOT 收斂（Phase 3）回歸 ─────────────


def test_p3_risk_gate_min_commission_blocks_negative_cash():
    """摩擦 SSOT: 事前閘門估費須含單筆低消 20 元，否則小額買單會通過閘門把現金打成負數。"""
    from core.oms.risk_gate import PreTradeRiskGate
    from core.oms.order import OrderAction
    gate = PreTradeRiskGate()
    # 25 元買 1 股：手續費低消 20 元 → 需 45 元 > 現金 25 元 → 必須拒單
    res = gate.evaluate_order(symbol="2330", action=OrderAction.BUY, price=25.0,
                              quantity=1, cash_balance=25.0)
    assert res.passed is False
    assert "INSUFFICIENT_CASH" in res.reason
    # 資金充足的一般單仍須放行（不得誤擋）
    ok = gate.evaluate_order(symbol="2330", action=OrderAction.BUY, price=1000.0,
                             quantity=1000, cash_balance=1_100_000.0)
    assert ok.passed is True


def test_p3_gate_estimate_matches_matcher_commission():
    """摩擦 SSOT: 閘門估費與撮合段實收手續費必須同口徑（法定費率×折讓 + 低消）。"""
    import pytest
    from core.oms.router import PaperBrokerClient
    from core.trading_constants import commission_rate, BROKER_MIN_COMMISSION_TWD
    notional = 1_000_000.0
    expected = max(BROKER_MIN_COMMISSION_TWD, notional * commission_rate())
    b = PaperBrokerClient(initial_cash=10_000_000.0)
    res = b.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
    assert res["status"] == "FILLED"
    assert res["commission_twd"] == pytest.approx(expected, abs=1e-6)


def test_p3_oddlot_tax_is_instrument_aware():
    """摩擦 SSOT: 零股套利引擎的賣出證交稅須逐標的別（ETF 0.1% vs 個股 0.3%）。"""
    from core.odd_lot_arbitrage import OddLotArbitrageEngine
    eng = OddLotArbitrageEngine()
    etf = eng.calculate_arbitrage_spread("0050", lot_price=100.0, odd_price=100.5, shares=1000)
    stock = eng.calculate_arbitrage_spread("2330", lot_price=100.0, odd_price=100.5, shares=1000)
    etf_tax = etf["friction_breakdown"]["securities_tax_sell_twd"]
    stock_tax = stock["friction_breakdown"]["securities_tax_sell_twd"]
    assert abs(etf_tax - 100.5) < 0.51, etf_tax      # 100.5 * 0.1%
    assert abs(stock_tax - 301.5) < 0.51, stock_tax  # 100.5 * 0.3%
    assert etf_tax < stock_tax


def test_p3_execution_trajectory_tax_is_instrument_aware():
    """摩擦 SSOT: 執行軌跡稅費須逐標的別（舊碼硬編 0.003 使 ETF 超收 3 倍）。"""
    from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine as E
    etf = E.solve_trajectory(symbol="0050", side="SELL", total_shares=10_000, price_override=100.0,
                             adv_override=1_000_000.0, vol_override=0.02)
    stock = E.solve_trajectory(symbol="2330", side="SELL", total_shares=10_000, price_override=100.0,
                               adv_override=1_000_000.0, vol_override=0.02)
    assert 0 < etf.total_tax_twd < stock.total_tax_twd
    assert abs(stock.total_tax_twd / etf.total_tax_twd - 3.0) < 0.15


def test_p3_trading_friction_constants_single_source():
    """摩擦 SSOT: trading_friction 不得再持有第二份稅費真相。"""
    from core.trading_friction import TradingFrictionEngine as T
    from core.institutional_friction_engine import TaiwanFrictionEngine
    from core.trading_constants import (
        sell_tax_rate, BROKER_MIN_COMMISSION_TWD, DEFAULT_BROKER_DISCOUNT,
    )
    # 一律對「權威來源」而非另一個便利模組斷言，才能真正鎖住漂移。
    assert T.DEFAULT_COMMISSION_RATE == TaiwanFrictionEngine.STATUTORY_COMMISSION_RATE
    assert T.DEFAULT_SWING_TAX_RATE == sell_tax_rate("2330")
    assert T.DEFAULT_SWING_TAX_RATE == sell_tax_rate("0050") * 3.0   # 個股 0.3% = ETF 0.1% × 3
    assert T.DEFAULT_DAY_TRADE_TAX_RATE == sell_tax_rate("2330", is_day_trade=True)
    assert T.DEFAULT_MIN_COMMISSION == BROKER_MIN_COMMISSION_TWD
    assert T.DEFAULT_DISCOUNT == DEFAULT_BROKER_DISCOUNT


def test_p3_black_litterman_excludes_synthetic_inputs(monkeypatch):
    """不變量 5: 缺真實日報酬/市值的標的必須自 BL 剔除，不得灌入人造中性序列與偽造市值。"""
    from types import SimpleNamespace
    from core import funnel_screener as fs
    from core import institutional_cost_engine as ice

    class Card:
        def __init__(self, conf):
            self.confidence = conf
            self.cvar_scale = 1.0
            self.raw_data = None

    def _pick(code, conf=80.0):
        return SimpleNamespace(code=code, close=100.0, board=".TW",
                               decision_card=Card(conf), track_type="ACTIVE",
                               portfolio_weight_pct=None)

    eng = fs.InstitutionalFunnelScreener.__new__(fs.InstitutionalFunnelScreener)
    monkeypatch.setattr(eng, "_get_real_daily_rets", lambda code: None)
    monkeypatch.setattr(ice, "get_total_shares_from_tdcc", lambda code: 50_000_000)

    rets_ok = [0.010, -0.005, 0.012, 0.0, 0.003] * 5
    picks = [_pick("AAA"), _pick("BBB"), _pick("CCC")]
    eng._phase9_black_litterman(picks, {"AAA": rets_ok, "BBB": rets_ok}, cvar_scale_factor=1.0)
    assert picks[2].portfolio_weight_pct is None, "缺真實資料者不得被寫入權重"
    assert picks[0].portfolio_weight_pct is not None
    assert picks[1].portfolio_weight_pct is not None

    # 有效標的不足 2 檔 → 不得偽造權重，一律維持原值(None)
    solo = [_pick("AAA"), _pick("CCC")]
    eng._phase9_black_litterman(solo, {"AAA": rets_ok}, cvar_scale_factor=1.0)
    assert all(p.portfolio_weight_pct is None for p in solo)


def test_p3_ml_pipeline_rejects_random_labels(tmp_path):
    """P3-2: 未接入真實標籤前，ML pipeline 必須拒絕以 np.random 合成標籤。"""
    import importlib.util
    from pathlib import Path
    import pandas as pd
    from core.db_helper import db_session
    from tools.train_alpha_model import build_training_panel

    root = Path(__file__).resolve().parents[1]
    # The public trainer must use an actual future quote and must not label
    # the unfinished tail. Altering the future cannot change today's inputs.
    prices = pd.read_csv(root / "examples/demo_snapshot/price_cache/2330.csv")
    prices = prices[prices.volume > 0].iloc[:36].reset_index(drop=True)
    assert build_training_panel({"2330": prices.iloc[:-1]}).empty
    original = build_training_panel({"2330": prices})
    assert len(original) == 1
    row = original.iloc[0]
    assert row.date == prices.date[25] and row.label_end_date == prices.date[35]
    assert row.target == pytest.approx(prices.close[35] / prices.close[25] - 1)
    prices.loc[35, "close"] = prices.close[34]
    changed = build_training_panel({"2330": prices})
    pd.testing.assert_frame_equal(original.drop(columns="target"), changed.drop(columns="target"))
    assert changed.target[0] == pytest.approx(prices.close[34] / prices.close[25] - 1)

    mod_path = root / "research/ml/ml_pipeline.py"
    if not mod_path.exists():
        return
    db = tmp_path / "crypto.db"
    with db_session(db) as conn:
        pd.DataFrame({"struct": [1.0, 2.0], "rsi": [30.0, 40.0]}).to_sql("crypto_sig", conn, index=False)
    spec = importlib.util.spec_from_file_location("ml_pipeline_under_test", mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(NotImplementedError):
        mod.extract_features_and_labels(str(db))


# ─────────────── 第四輪 (2026-10-11): 摩擦 SSOT 收斂 — 第二份券商費率 / 第三份稅費真相 ───────────────

def test_p4_shioaji_buy_fee_matches_paper_broker_ssot():
    """P4-1: 兩套券商引擎(PaperBrokerClient / ShioajiBrokerClient)買進手續費必須同源。

    舊碼 broker_shioaji 以 `round(notional * 0.001425)` 收費 —— 未套券商折讓、未計低消 20 元。
    實證: 100 萬買單舊碼收 1,425 元，PaperBrokerClient 僅 855 元 (超收 67%)；
    小額單則反向漏收 (round 為 0)。此測試釘住兩引擎一致性。
    """
    from core.trading_constants import commission_rate
    for lots, price in [(1, 25.0), (10, 100.0), (49, 100.0), (1, 2000.0)]:
        notional = lots * 1000 * price
        sh = ShioajiBrokerClient(simulation=True, initial_cash_twd=1e12)
        rec = sh.submit_order(code="2330", action="BUY", price=price, lots=lots, order_type="LMT")
        expected = max(20.0, notional * commission_rate())
        assert rec["status"] == "FILLED"
        assert rec["commission_twd"] == pytest.approx(expected, abs=0.01)


def test_p4_shioaji_min_commission_floor_blocks_underfunded_buy():
    """P4-1: 低消 20 元必須在事前估費生效，否則小單會在事後把現金打成負數。

    舊碼: notional 20 元時 fee = round(0.0285) = 0 → 現金 25 元足以成交，帳面現金剩 5 元；
    但真實券商必收 20 元低消 (總需 40 元) → 應拒單。
    """
    sh = ShioajiBrokerClient(simulation=True, initial_cash_twd=25.0)
    rec = sh.submit_order(code="2330", action="BUY", price=0.02, lots=1, order_type="LMT")
    assert rec["status"] == "REJECTED"
    assert "INSUFFICIENT_FUNDS" in rec["error_reason"]
    assert sh.cash_balance_twd == pytest.approx(25.0)


def test_p4_empirical_round_trip_cost_is_instrument_aware():
    """P4-2: 實證帳本來回成本必須標的別感知 (單一事實來源)。

    舊碼硬編 0.585% (= 0.1425%×2 佣金 + 個股 0.3% 稅)，把 ETF 當個股多課 3 倍稅，
    使 t5_net_return_pct / t5_alpha_pct 系統性失真 —— 而該統計是漏斗校準依據。
    一般個股須維持歷史值 0.585%，ETF 應為 0.385%，可轉債免稅 → 0.285%。
    """
    from core.empirical_tracker import tw_round_trip_cost_pct
    assert tw_round_trip_cost_pct("2330") == pytest.approx(0.585, abs=1e-6)
    assert tw_round_trip_cost_pct("2330.TW") == pytest.approx(0.585, abs=1e-6)
    assert tw_round_trip_cost_pct("0050") == pytest.approx(0.385, abs=1e-6)
    assert tw_round_trip_cost_pct("006208") == pytest.approx(0.385, abs=1e-6)
    # ETF 成本必須嚴格低於個股 (舊硬編兩者相同 → 此斷言即為回歸鎖)
    assert tw_round_trip_cost_pct("0050") < tw_round_trip_cost_pct("2330")



def test_p4_execution_trajectory_refuses_synthetic_adv_vol(monkeypatch):
    """P4-3: 無真實量價時，執行軌跡不得再以合成 adv=1e6 / vol=2% 估算成本。

    本模組 docstring 自稱 "Strictly zero synthetic mock values"，舊碼卻在冷快取時
    靜默回傳 adv=1_000_000 / vol_daily=2% → 市場衝擊被系統性低估。
    修復後: 無快取概況且 DataProvider 無真實量價 → 明確拒絕 (ValueError)。
    """
    from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine as E
    from core import data_provider as dp

    monkeypatch.setattr(dp.DataProvider, "get_kline", staticmethod(lambda *a, **k: None))

    # 無快取且無真實資料 → 概況必須回 None，不得偽造
    assert E.get_stock_market_profile("ZZZZZZ") is None
    with pytest.raises(ValueError):
        E.solve_trajectory(symbol="ZZZZZZ", side="BUY", total_shares=10_000)

    # 顯式 override 仍必須照常運作 (不得因防護而誤擋)
    res = E.solve_trajectory(
        symbol="ZZZZZZ", side="BUY", total_shares=10_000,
        price_override=100.0, adv_override=1_000_000.0, vol_override=0.02,
    )
    assert res.adv_20_shares == pytest.approx(1_000_000.0)
    assert res.daily_volatility_pct == pytest.approx(2.0)


# ─────────────── 第五輪 (2026-10-11): 合成大盤指數 / 網路呼叫無逾時 ───────────────

def test_p5_portfolio_hedge_refuses_synthetic_twii(monkeypatch):
    """P5-1: 大盤指數不可得時，期指避險口數不得以合成 23000 點捏造。

    舊碼 `twii_curr = ... else 23000.0`。實測可再現缺陷路徑：
    高Beta組合 (weighted beta 2.0 > 1.35 → hedge_ratio 0.20) 且無 TWII 時，
    舊碼以 23000 點換算輸出「放空 2 口小台 / 10 口微台」—— 憑合成指數下真實交易指令。
    修復後: 口數一律 0、旗標 hedge_size_available=False、level 為 None。
    """
    from core.regime_sizing_engine import RegimeSizingEngine as E
    from core import data_provider as dp

    monkeypatch.setattr(dp.UnifiedDataProvider, "get_kline", staticmethod(lambda *a, **k: None))
    res = E.calculate_portfolio_macro_hedge(
        positions=[{"symbol": "2330.TW", "capital": 6_000_000.0, "beta": 2.0}],
        total_equity=10_000_000.0,
        twii_path="data/does_not_exist_TWII.json",
    )
    assert res["hedge_ratio_pct"] == pytest.approx(20.0)      # 確實走到需避險的分支
    assert res["hedge_exposure_twd"] == pytest.approx(2_400_000.0)
    assert res["hedge_size_available"] is False
    assert res["twii_level"] is None
    assert (res["txf_contracts"], res["mtx_contracts"], res["micro_contracts"]) == (0, 0, 0)
    assert "不可得" in res["hedge_guide"]
    assert "不可得" in res["summary"]


def test_p5_portfolio_hedge_sizes_from_real_twii(tmp_path):
    """P5-1 對照組: 有真實 TWII 序列時，口數須以該指數換算（不得等同 23000 合成值）。"""
    import json as _json
    from core.regime_sizing_engine import RegimeSizingEngine as E

    from datetime import date, timedelta
    n = 70
    fixture = {
        "dates": [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)],
        "c": [27000.0 + i for i in range(n)],
        "h": [27010.0 + i for i in range(n)],
        "l": [26990.0 + i for i in range(n)],
    }
    p = tmp_path / "TWII_index.json"
    p.write_text(_json.dumps(fixture), encoding="utf-8")

    res = E.calculate_portfolio_macro_hedge(
        positions=[{"symbol": "2330.TW", "capital": 6_000_000.0, "beta": 2.0}],
        total_equity=10_000_000.0,
        twii_path=str(p),
    )
    assert res["hedge_size_available"] is True
    assert res["twii_level"] == pytest.approx(27069.0)
    hi = res["hedge_exposure_twd"]
    assert res["micro_contracts"] == int(round(hi / (27069.0 * 10.0)))
    # 必與舊碼的 23000 合成值不同 (即證明口數真的來自真實指數)
    assert res["micro_contracts"] != int(round(hi / (23000.0 * 10.0)))


def test_p5_premarket_telegram_post_has_timeout():
    """P5-2: premarket_brief 的 requests.post 必須帶 timeout（否則網路抖動可無限阻塞排程）。

    專案其他推播點 (alert_dispatcher / crypto_futures) 均已帶 timeout，此處原為漏網之魚。
    """
    import ast
    import pathlib

    src_path = pathlib.Path(__file__).resolve().parent.parent / "pipelines" / "premarket_brief.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and getattr(node.func.value, "id", "") == "requests"
    ]
    assert calls, "premarket_brief 應至少有一處 requests 呼叫"
    for call in calls:
        kw = {k.arg for k in call.keywords}
        assert "timeout" in kw, f"requests.{call.func.attr} 缺少 timeout (line {call.lineno})"


def test_p5_valuation_ledger_corruption_is_isolated_not_wiped(tmp_path):
    """P5-3: 損毀的估值帳本不得無聲歸零。

    舊碼 `_load(): except Exception: return []` → 整本帳本被當成空；接著任何 `_save()`
    會把「空清單」覆寫回正式檔，歷史紀錄永久滅失（實測帳本已達 127 筆）。
    修復後: 隔離為 .corrupt 留證，絕不以空清單冒充。
    """
    import json as _json
    from core.valuation_tracker import ValuationTracker

    led = tmp_path / "valuation_ledger.json"
    led.write_text('{"broken": ', encoding="utf-8")      # 截斷的 JSON

    t = ValuationTracker(ledger_path=str(led))
    assert t.records == []
    assert (tmp_path / "valuation_ledger.json.corrupt").exists()   # 證據保留

    # 損毀後續寫仍須落地為合法 JSON，且不得殘留 .tmp
    t.record(code="2330", stock_type="STOCK", fair=1000.0, current_price=900.0)
    disk = _json.loads(led.read_text(encoding="utf-8"))
    assert disk[0]["code"] == "2330"
    assert not list(tmp_path.glob("*.tmp"))


def test_p5_valuation_ledger_save_is_atomic(tmp_path):
    """P5-3: 估值帳本寫入須走 tmp + os.replace 原子替換（舊碼裸 open('w') 中斷即半截檔）。"""
    from core.valuation_tracker import ValuationTracker

    led = tmp_path / "valuation_ledger.json"
    t = ValuationTracker(ledger_path=str(led))
    t.record(code="0050", stock_type="ETF", fair=100.0, current_price=95.0)
    t.record(code="2330", stock_type="STOCK", fair=1000.0, current_price=900.0)

    reloaded = ValuationTracker(ledger_path=str(led))
    assert {r["code"] for r in reloaded.records} == {"0050", "2330"}
    assert not list(tmp_path.glob("*.tmp"))

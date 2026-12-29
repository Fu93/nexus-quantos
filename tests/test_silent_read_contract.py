# -*- coding: utf-8 -*-
"""靜默失敗回歸測試（2026-10-21 BUILD）：

固定「讀取失敗」與「真的沒有資料」必須在回應上可區分的契約，涵蓋：

core/unified_engine.py
  - 大盤體制讀取失敗 → 風險倍率必為 0.33x（舊碼停在 1.0x 並標籤「大盤常態多頭」）
  - 處置/注意股票查詢失敗 → DATA_UNAVAILABLE + 禁止新開倉（舊碼與「查無限制」同形）
  - 決策卡必帶 data_status（entry_zone / tick_alignment / regulatory）

api/routers/signals.py
  - /api/exec_stats：無交易 vs 有交易但價格全壞 vs 正常
  - /api/execution：未平倉但取不到現價 → pnl_status=UNAVAILABLE（舊碼只顯示「未平倉」）
  - /api/signals/macd_candidates：全數失敗 / 宇宙為空 不得回 success + []
  - /api/crypto/signals：例外 → status=error（舊碼只回 signals=[]）
  - /api/signals：掃描快取讀不到 → meta.cache_state 揭露；無法判定新鮮度 → is_stale=True
  - 因子快照：DuckDB 失敗退回 SQLite 時揭露 fallback_reason；現價覆蓋率可辨識
"""
import sys

import pandas as pd
import pytest

import api.routers.signals as signals
from core import unified_engine as ue


# ─────────────────────────────────────────────
# core/unified_engine.py — 風控閘門
# ─────────────────────────────────────────────
class _BadRegime:
    def detect_regime(self):  # pragma: no cover - 一定拋錯
        raise RuntimeError("regime feed down")


def test_regime_sizing_failure_fails_closed_to_unknown_multiplier(monkeypatch):
    """讀不到體制時不得以 1.0x 全額定倉，也不得自稱「大盤常態多頭」。"""
    import core.regime_sizing_engine as rse

    monkeypatch.setattr(rse.RegimeSizingEngine, "detect_regime", lambda self: (_ for _ in ()).throw(RuntimeError("regime feed down")))
    out = ue.evaluate_regime_sizing(75.0)

    assert out["ok"] is False
    assert out["risk_multiplier"] == ue.UNKNOWN_RISK_MULTIPLIER == 0.33
    assert out["risk_multiplier"] != 1.0
    assert "regime feed down" in out["label"]
    assert "大盤常態多頭" not in out["label"]
    assert out["is_circuit_breaker"] is False


def test_regime_sizing_success_is_unchanged(monkeypatch):
    """正常路徑仍套用體制倍率 × 半凱利（不得因 fail-closed 改動而變形）。"""
    import core.regime_sizing_engine as rse

    class _State:
        risk_multiplier = 0.66
        regime_name = "RANGE_CHOP"
        is_circuit_breaker = False

    monkeypatch.setattr(rse.RegimeSizingEngine, "detect_regime", lambda self: _State())
    # p=.501333..., b=2 yields full Kelly .252 and a normalized half-Kelly of .84.
    out = ue.evaluate_regime_sizing(70.0, empirical_win_rate=.501333333, empirical_rr=2.0)
    assert out["kelly"]["kelly_risk_multiplier"] == 0.84

    assert out["ok"] is True
    assert out["risk_multiplier"] == 0.55
    assert "RANGE_CHOP" in out["label"]


@pytest.mark.parametrize(
    "result,error,expected_status,expected_block,expected_cap",
    [
        (None, RuntimeError("db locked"), "DATA_UNAVAILABLE", True, 0.0),
        (None, None, "DATA_UNAVAILABLE", True, 0.0),
        ({"status": "DATA_UNAVAILABLE"}, None, "DATA_UNAVAILABLE", True, 0.0),
        ({"status": "NORMAL", "is_disqualified": True}, None, "DATA_UNAVAILABLE", True, 0.0),
        ({"status": "unexpected"}, None, "DATA_UNAVAILABLE", True, 0.0),
        ({"status": "NORMAL"}, None, "UNRESTRICTED", False, None),
        ({}, None, "DATA_UNAVAILABLE", True, 0.0),
        ({"status": "DISPOSITION", "disposition_type": "20_MIN"}, None, "DISPOSITION", True, 0.0),
        ({"status": "WARNING"}, None, "WARNING", False, 0.5),
        ({"status": "OK"}, None, "UNRESTRICTED", False, None),
    ],
)
def test_regulatory_gate_never_treats_failed_read_as_unrestricted(
    result, error, expected_status, expected_block, expected_cap
):
    out = ue.classify_regulatory_risk(result, error)
    assert out["status"] == expected_status
    assert out["block_new_entries"] is expected_block
    assert out["cap"] == expected_cap


def test_regulatory_unavailable_carries_reason():
    out = ue.classify_regulatory_risk(error=RuntimeError("twse timeout"))
    assert "twse timeout" in out["reason"]


def test_decision_cards_expose_data_status_and_no_1x_default():
    """卡片層契約：失敗狀態必須随卡片輸出；不再有 regime_mult=1.0 的預設。"""
    src = open(ue.__file__, encoding="utf-8").read()
    assert '"data_status": {' in src
    assert "regime_mult = 1.0" not in src
    assert "regime_label = '大盤常態多頭'" not in src
    assert "btc_note = 'BTC 盤態正常'" not in src
    assert "mtf_desc = '多週期共振: 運算正常'" not in src
    assert "struct_desc_lines.append('4h 結構確認就位')" not in src
    assert '"fscore": curr_fs_measured' in src


# ─────────────────────────────────────────────
# api/routers/signals.py — 執行/統計
# ─────────────────────────────────────────────
def _patch_db(monkeypatch, rows, count=None):
    def fake_db_query(sql, *a, **k):
        if "COUNT(*)" in sql:
            return [{"cnt": len(rows) if count is None else count}]
        return rows

    monkeypatch.setattr(signals, "db_query", fake_db_query)


def test_exec_stats_distinguishes_no_trades_from_all_invalid(monkeypatch):
    _patch_db(monkeypatch, [])
    empty = signals.get_exec_stats()["data"]
    assert empty["avg_slip_status"] == "NO_TRADES"
    assert empty["invalid_trade_count"] == 0

    _patch_db(
        monkeypatch,
        [
            {"entry_price": 0, "exit_price": 100, "short": 1, "mid": 0, "long": 0},
            {"entry_price": None, "exit_price": None, "short": 0, "mid": 0, "long": 0},
        ],
    )
    broken = signals.get_exec_stats()["data"]
    assert broken["avg_slip_status"] == "NO_VALID_ROWS"
    assert broken["invalid_trade_count"] == 2
    assert broken["valid_trade_count"] == 0


def test_exec_stats_reports_cost_constant_unavailable(monkeypatch):
    _patch_db(monkeypatch, [{"entry_price": 100, "exit_price": 110, "short": 0, "mid": 0, "long": 1}])
    monkeypatch.setitem(sys.modules, "taiwan_strategy.backtest.engine", None)

    out = signals.get_exec_stats()["data"]
    assert out["slippage_status"] == "UNAVAILABLE"
    assert "ImportError" in (out["slippage_error"] or "") or out["slippage_error"]
    assert out["avg_slip_status"] == "NO_REFERENCE_PRICE"
    assert out["avg_gross_return_pct"] == 10


def test_execution_open_trade_without_price_is_unavailable_not_pending(monkeypatch, tmp_path):
    _patch_db(
        monkeypatch,
        [
            {
                "stock_id": "2330",
                "date": "2026-10-01",
                "entry_price": 1000.0,
                "exit_date": None,
                "exit_price": None,
                "pnl_pct": None,
                "regime_at_entry": "BULL",
                "short": 0,
                "mid": 0,
                "long": 1,
                "confidence": 80,
                "confidence_effective": 80,
            }
        ],
    )
    monkeypatch.setattr(signals, "PRICE_CACHE_DIR", tmp_path)

    class _Router:
        def get_ohlcv(self, sid):
            raise RuntimeError("router down")

    monkeypatch.setattr("core.data_router.DataRouter", _Router)

    trade = signals.get_execution()["data"][0]
    assert trade["pnl_pct"] is None
    assert trade["pnl_status"] == "UNAVAILABLE"
    assert "DATA_ROUTER_ERROR" in trade["pnl_reason"]


def test_execution_closed_trade_reports_ok(monkeypatch, tmp_path):
    _patch_db(
        monkeypatch,
        [
            {
                "stock_id": "2330",
                "date": "2026-10-01",
                "entry_price": 100.0,
                "exit_date": "2026-10-05",
                "exit_price": 110.0,
                "pnl_pct": 10.0,
                "regime_at_entry": "BULL",
                "short": 0,
                "mid": 0,
                "long": 1,
                "confidence": 80,
                "confidence_effective": 80,
            }
        ],
    )
    monkeypatch.setattr(signals, "PRICE_CACHE_DIR", tmp_path)
    trade = signals.get_execution()["data"][0]
    assert trade["pnl_status"] == "OK"
    assert trade["pnl_pct"] == 10.0


# ─────────────────────────────────────────────
# api/routers/signals.py — MACD / 加密 / 快取
# ─────────────────────────────────────────────
def _macd_meta(**over):
    meta = {
        "source": "live_lakehouse",
        "scan_time": "2026-10-21 10:00:00",
        "total_pending": 0,
        "scanned_universe": 10,
        "failed_symbols": 0,
        "failed_symbol_details": [],
        "is_stale": False,
        "persist_error": None,
    }
    meta.update(over)
    return meta


@pytest.mark.parametrize(
    "meta,expected_status",
    [
        (_macd_meta(failed_symbols=10, failed_symbol_details=[{"code": "2330", "error": "boom"}]), "error"),
        (_macd_meta(scanned_universe=0), "unavailable"),
        (_macd_meta(failed_symbols=2), "success"),
    ],
)
def test_macd_all_failed_or_empty_universe_is_not_success_empty(monkeypatch, meta, expected_status):
    monkeypatch.setattr(signals, "_MACD_CANDIDATES_CACHE", {"ts": 0.0, "data": None, "meta": None})
    monkeypatch.setattr(signals, "_load_persisted_macd_candidates", lambda *a, **k: None)
    monkeypatch.setattr(signals, "refresh_macd_candidates_cache", lambda *a, **k: ([], dict(meta)))

    import asyncio

    out = asyncio.run(signals.get_macd_candidates(status="SIGNAL_PENDING"))
    assert out["status"] == expected_status
    if expected_status != "success":
        assert out["data"] is None
        assert out["meta"]["reason"]
    else:
        assert out["meta"]["partial"] is True


def test_crypto_signals_exception_is_status_error(monkeypatch):
    import api.data_bridge as bridge

    def _boom(limit=50):
        raise RuntimeError("exchange offline")

    monkeypatch.setattr(bridge, "get_crypto_signals", _boom)
    out = signals.get_crypto_signals_route()
    assert out["status"] == "error"
    assert out["signals"] == []
    assert out["reason"]
    assert "ref:" in out["reason"]
    assert "exchange offline" not in out["reason"]


def test_scan_cache_read_failure_is_reported(monkeypatch, tmp_path):
    """快取 CSV 讀不到 → 退回即時掃描，但失敗必須出現在 meta.cache_state。"""
    # 用同名目錄讓兩種編碼的 read_csv 都失敗（IsADirectoryError）。
    (tmp_path / "daily_short_signals_20261020.csv").mkdir()
    monkeypatch.setattr(signals, "DAILY_SCAN_DIR", tmp_path)

    cached, scan_date, is_stale = signals._load_latest_short_signals()

    assert cached is None
    assert scan_date == "2026-10-20"
    assert is_stale is False
    assert signals._SIGNAL_CACHE_STATE["status"] == "SCAN_CSV_READ_ERROR"
    assert signals._SIGNAL_CACHE_STATE["reason"]


def test_unparseable_scan_date_is_stale_not_fresh(monkeypatch, tmp_path):
    """無法判定新鮮度時 fail closed（is_stale=True），不得宣稱最新。"""
    (tmp_path / "daily_short_signals_zzzz.csv").write_text(
        "stock_id,fund_score\n2330,80\n", encoding="utf-8"
    )
    monkeypatch.setattr(signals, "DAILY_SCAN_DIR", tmp_path)

    cached, scan_date, is_stale = signals._load_latest_short_signals()
    assert len(cached) == 1
    assert scan_date == "zzzz--"
    assert is_stale is True


def test_factor_snapshot_fallback_reason_is_disclosed(monkeypatch):
    import types

    fake = types.ModuleType("taiwan_strategy.db.duckdb_store")

    def _ready():
        return True

    def _boom():
        raise RuntimeError("duckdb corrupt")

    fake.is_factor_duckdb_ready = _ready
    fake.query_factor_snapshots = _boom
    monkeypatch.setitem(sys.modules, "taiwan_strategy.db.duckdb_store", fake)
    monkeypatch.setattr(
        signals, "db_query", lambda *a, **k: [{"stock_id": "2330", "date": "2026-10-01"}]
    )

    df = signals._load_factor_snapshots_frame()

    assert df is not None and not df.empty
    assert signals._FACTOR_SNAPSHOT_STATE["source"] == "sqlite"
    assert signals._FACTOR_SNAPSHOT_STATE["fallback_reason"] == "DUCKDB_QUERY_ERROR:RuntimeError"


def test_snapshot_price_coverage_reports_skipped_symbols(monkeypatch, tmp_path):
    (tmp_path / "2330.csv").write_text("date,close\n2026-10-01,1000\n", encoding="utf-8")
    monkeypatch.setattr(signals, "PRICE_CACHE_DIR", tmp_path)

    px = signals._load_snapshot_prices(["2330", "9999"])

    assert list(px.keys()) == ["2330"]
    assert "2330" in px
    assert isinstance(px["2330"], pd.Series)
    assert signals._PRICE_COVERAGE_STATE == {
        "requested": 2,
        "loaded": 1,
        "skipped": ["9999"],
    }

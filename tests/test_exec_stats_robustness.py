# -*- coding: utf-8 -*-
"""迴歸測試：髒資料不得讓績效端點 500 / 污染基準報酬。

2026-10-10 修復對應：
- api/routers/signals.py get_exec_stats：entry_price=0 除零、short/mid/long
  為 NULL 時 TypeError、非數字價格 TypeError —— 無效列跳過。
- api/routers/signals.py get_performance：基準首日收盤 0/NaN 時整條
  benchmark_return 爆成 inf/nan —— 無效時填 0.0。
"""
import api.routers.signals as signals


def _patch_db(monkeypatch, rows):
    def fake_db_query(sql, *a, **k):
        if "COUNT(*)" in sql:
            return [{"cnt": len(rows)}]
        return rows
    monkeypatch.setattr(signals, "db_query", fake_db_query)


def test_exec_stats_skips_dirty_rows(monkeypatch):
    rows = [
        {"entry_price": 0, "exit_price": 100, "short": 1, "mid": 0, "long": 0},
        {"entry_price": 100, "exit_price": 110, "short": None, "mid": None, "long": None},
        {"entry_price": None, "exit_price": 110, "short": 0, "mid": 0, "long": 0},
        {"entry_price": "N/A", "exit_price": 110, "short": 0, "mid": 0, "long": 0},
        {"entry_price": 100, "exit_price": 110, "short": 0, "mid": 0, "long": 1},
    ]
    _patch_db(monkeypatch, rows)
    out = signals.get_exec_stats()  # 修前：ZeroDivisionError
    assert out["status"] == "success"
    assert out["data"]["valid_trade_count"] == 1
    assert out["data"]["avg_gross_return_pct"] == 10.0
    assert out["data"]["avg_slip"] is None
    assert out["data"]["avg_slip_status"] == "NO_REFERENCE_PRICE"


def test_exec_stats_all_invalid_rows(monkeypatch):
    rows = [
        {"entry_price": 0, "exit_price": 100, "short": 1, "mid": 0, "long": 0},
        {"entry_price": None, "exit_price": None, "short": 0, "mid": 0, "long": 0},
    ]
    _patch_db(monkeypatch, rows)
    out = signals.get_exec_stats()  # 修前：ZeroDivisionError（空 returns 除零）
    assert out["status"] == "success"
    assert out["data"]["avg_slip"] is None
    assert out["data"]["avg_gross_return_pct"] is None


def test_exec_stats_empty_table(monkeypatch):
    _patch_db(monkeypatch, [])
    out = signals.get_exec_stats()
    assert out["status"] == "success"
    assert out["data"]["avg_slip"] is None
    assert out["data"]["avg_gross_return_pct"] is None


def test_performance_zero_first_close(tmp_path, monkeypatch):
    """基準首日收盤為 0：benchmark_return 應為 0.0 而非 inf/nan。"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "price_cache").mkdir()
    (tmp_path / "price_cache" / "TAIEX.csv").write_text(
        "date,close\n2024-01-01,0\n2024-01-02,100\n", encoding="utf-8"
    )
    _patch_db(monkeypatch, [])
    monkeypatch.setattr(signals, "_performance_cache", None)
    monkeypatch.setattr(signals, "_performance_cache_mtime", None)
    out = signals.get_performance()  # 修前：benchmark_return = inf
    assert out["status"] == "success"
    curve = out["data"]["equity_curve"]
    assert len(curve) == 2
    for pt in curve:
        assert pt["benchmark_return"] == 0.0

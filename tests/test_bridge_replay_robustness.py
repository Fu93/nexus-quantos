# -*- coding: utf-8 -*-
"""迴歸測試：trade_records → signals replay 轉換的髒輸入 robustness。

taiwan_strategy/backtest/bridge.py trade_records_to_signals
（2026-10-10 修復對應）：
- 未進場單（entry_price NULL）曾在 astype(float) 直接炸。
- NULL 方向欄曾讓 int(None/NaN) 拋錯，中斷整批 replay。
- 小數方向分數（如 -0.5）曾被 int() 截斷成 0 靜默丟棄；
  現按符號判定，與本檔 generate_backtest_signals 同口徑。
"""
import pandas as pd

from taiwan_strategy.backtest.bridge import trade_records_to_signals


def _row(sid, short, mid, long, entry):
    return {
        "stock_id": sid, "date": "2026-10-06", "short": short, "mid": mid,
        "long": long, "entry_price": entry, "stop_multiplier": 2.0,
        "atr_at_entry": 2.0, "confidence_effective": 70.0, "industry": "X",
    }


def test_pending_and_null_rows_skipped_not_crash():
    df = pd.DataFrame([
        _row("A", 0, 0, 1, None),       # 未進場 → 跳過（修前 astype 炸）
        _row("B", None, None, None, 100.0),  # 無方向 → direction 0 過濾（修前 int(nan) 炸）
        _row("C", 0, 0, 1, 100.0),
    ])
    out = trade_records_to_signals(df)
    assert out["stock_id"].tolist() == ["C"]
    assert out.iloc[0]["direction"] == 1


def test_fractional_scores_use_sign():
    df = pd.DataFrame([
        _row("E", 0, -0.5, 0, 100.0),   # 修前 int(-0.5)=0 被靜默丟棄
        _row("F", 0, 0.3, 0, 100.0),
    ])
    out = trade_records_to_signals(df)
    got = {r["stock_id"]: (r["period"], r["direction"]) for _, r in out.iterrows()}
    assert got == {"E": ("mid", -1), "F": ("mid", 1)}


def test_all_pending_returns_empty_frame():
    df = pd.DataFrame([_row("A", 0, 0, 1, None)])
    out = trade_records_to_signals(df)
    assert out.empty

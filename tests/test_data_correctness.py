# -*- coding: utf-8 -*-
"""
tests/test_data_correctness.py
================================================================================
數據正確性不變量：ML 訓練標籤 (forward target) 的取數必須用「位置」而非 index「標籤」。

背景（deep research 產出）
--------------------------------------------------------------------------------
`taiwan_strategy/ml/dataset_builder.py::calculate_forward_target` 舊碼：

    current_idx = past_df.index[-1]          # 這是 index 標籤
    if current_idx + horizon_days < len(df): # 拿標籤和長度比（量綱錯置）
        df.loc[current_idx + horizon_days]   # 標籤 + horizon，取到錯的一列

呼叫端 `generate_training_dataset` 的 price_cache 常是 `df[df['date'] <= as_of]`
切片後**未 reset_index** 的結果。只要 index 不是 0..n-1 連續，標籤運算就會：
  (a) 取到錯誤的一根 K 棒（標籤 Y 被算錯），或
  (b) 讓 `current_idx + horizon < len(df)` 誤判為 False → 全部回傳 NaN
      → 訓練集**整批為空**，而流程不報錯（`records` 為空、模型無從訓練）。

這是一個「沉默地毀掉訓練資料」的缺陷，非常適合用不變量測試釘死。
本檔為該修復的 regression test（零 mock，打真實函式）。
"""

import numpy as np
import pandas as pd
import pytest

from taiwan_strategy.ml.dataset_builder import calculate_forward_target


def _frame(closes):
    dates = pd.bdate_range("2026-01-01", periods=len(closes))
    return pd.DataFrame({"date": dates, "close": [float(c) for c in closes]})


def test_target_correct_when_index_is_noncontiguous():
    """核心 regression：index 標籤偏移（切片後未 reset_index）時仍取到正確的未來報酬。"""
    closes = list(range(100, 112))  # 100..111, 12 根
    df = _frame(closes)
    df.index = df.index + 5  # 標籤 5..16，非 0..n-1

    as_of = df["date"].iloc[0].strftime("%Y-%m-%d")
    target = calculate_forward_target(df, as_of, horizon_days=10)

    assert target == pytest.approx(closes[10] / closes[0] - 1), (
        "標籤當位置使用時，舊碼會回 NaN（訓練集整批為空）或取到錯誤的一列")


def test_target_correct_when_rows_are_shuffled():
    """列順序被打亂時，仍以日期排序後的位置計算。"""
    closes = list(range(100, 112))
    df = _frame(closes)
    df = df.iloc[::-1].copy()  # 反序（index 亦非單調）
    as_of = df["date"].min().strftime("%Y-%m-%d")
    target = calculate_forward_target(df, as_of, horizon_days=10)
    assert target == pytest.approx(closes[10] / closes[0] - 1)


def test_target_falls_back_to_previous_trading_day():
    """as_of 非交易日 → 取 <= as_of 的最後一根。"""
    closes = [10, 11, 12, 13, 14, 15, 16, 17]  # 8 根
    df = _frame(closes)
    # bdate_range 由 2026-01-01(四) 起：01,02,05,06,07,08,09,12
    as_of = "2026-01-10"  # 週六，非 bdate
    target = calculate_forward_target(df, as_of, horizon_days=1)
    # 最後 <= as_of 者為 2026-01-09（位置 6, close 16）；+1 → 位置 7, close 17
    assert target == pytest.approx(closes[7] / closes[6] - 1)


def test_target_nan_when_horizon_beyond_available_data():
    df = _frame([100, 101, 102])
    as_of = df["date"].iloc[-1].strftime("%Y-%m-%d")
    assert np.isnan(calculate_forward_target(df, as_of, horizon_days=10))


def test_target_nan_when_as_of_before_all_data():
    df = _frame([100, 101, 102])
    assert np.isnan(calculate_forward_target(df, "2020-01-01"))


def test_target_nan_on_zero_close_no_division_by_zero():
    df = _frame([100, 0, 102, 103])
    as_of = df["date"].iloc[1].strftime("%Y-%m-%d")  # close == 0
    assert np.isnan(calculate_forward_target(df, as_of, horizon_days=1))


def test_target_nan_on_empty_frame():
    empty = pd.DataFrame({"date": [], "close": []})
    assert np.isnan(calculate_forward_target(empty, "2026-01-01"))


def test_target_nan_when_required_columns_missing():
    df = pd.DataFrame({"date": pd.bdate_range("2026-01-01", periods=5)})
    assert np.isnan(calculate_forward_target(df, "2026-01-01"))


def test_labels_survive_large_index_offset_with_future_data_present():
    """index 標籤偏移且 horizon 視窗完整時，標籤必須正確而非被誤判為 NaN。

    舊碼：label 37 + 10 = 47，`47 < 40` 為 False → 回 NaN → 訓練集整批為空。
    """
    closes = list(range(100, 145))  # 45 根，位置 30 之後仍有 10 根未來資料
    df = _frame(closes)
    df.index = df.index + 7  # 標籤 7..51
    as_of = df["date"].iloc[30].strftime("%Y-%m-%d")
    target = calculate_forward_target(df, as_of, horizon_days=10)
    assert not np.isnan(target), "標籤偏移導致訓練標籤全失"
    assert target == pytest.approx(closes[40] / closes[30] - 1)


@pytest.mark.parametrize("value", [0, -1, None, float("inf"), "unavailable"])
def test_invalid_future_quote_has_no_label(value):
    frame = _frame([101.0, 102.0, 103.0])
    frame["close"] = frame.close.astype(object)
    frame.loc[2, "close"] = value
    assert np.isnan(calculate_forward_target(frame, str(frame.date.iloc[0]), horizon_days=2))


@pytest.mark.parametrize("horizon", [0, -1, False, 1.5])
def test_invalid_horizon_cannot_reach_back_from_the_end(horizon):
    with pytest.raises(ValueError, match="positive integer"):
        calculate_forward_target(_frame([1.0, 2.0, 3.0]), "2026-01-01", horizon_days=horizon)


def test_missing_volume_and_prediction_are_distinct_from_real_neutral_values():
    from taiwan_strategy.ml.dataset_builder import build_features_for_date

    frame = _frame([100.0 + i for i in range(24)])
    as_of = str(frame.date.iloc[-1])
    no_volume = frame[["date", "close"]]
    missing = build_features_for_date("2330", as_of, no_volume, {})
    assert np.isnan(missing["vol_ratio_5d"]) and np.isnan(missing["lorentzian_pred"])
    measured = build_features_for_date(
        "2330", as_of, frame.assign(volume=100, lorentzian_pred=0.0), {})
    assert measured["vol_ratio_5d"] == 1.0 and measured["lorentzian_pred"] == 0.0
    alternate = frame.assign(volume=np.nan, Trading_Volume=[10] * 19 + [20] * 5)
    assert build_features_for_date("2330", as_of, alternate, {})["vol_ratio_5d"] == pytest.approx(1.6)


def test_training_file_requires_traded_sessions_without_duplicate_dates(tmp_path):
    from tools.train_alpha_model import load_price_panel, build_training_panel

    path = tmp_path / "2330.csv"
    bars = _frame([100 + i for i in range(42)]).assign(volume=100)
    bars.loc[26, "volume"] = 0
    bars.to_csv(path, index=False)
    panel = load_price_panel(tmp_path)
    assert len(panel["2330"]) == 41
    result = build_training_panel(panel)
    assert result.label_end_date.iloc[0] == bars.date.iloc[36].date().isoformat()
    assert result.target.iloc[0] == pytest.approx(136/125 - 1)
    with pytest.raises(ValueError, match="ordered unique"):
        build_training_panel({"2330": bars.iloc[::-1]})
    with pytest.raises(ValueError, match="positive"):
        build_training_panel(panel, stride_days=0)
    pd.concat([bars, bars.iloc[:1]]).to_csv(path, index=False)
    with pytest.raises(ValueError, match="Duplicate"):
        load_price_panel(tmp_path)
    bars.loc[28, "close"] = -1
    bars.to_csv(path, index=False)
    with pytest.raises(ValueError, match="Invalid traded close"):
        load_price_panel(tmp_path)

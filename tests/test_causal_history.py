"""Appending later gaps must not rescale past bars, ATR or trade sizes."""
from pathlib import Path

import pandas as pd
import pytest

from core import data_loader
from core.dividend import adjust_price_for_dividends
from core.indicators import calc_indicators

FIXTURE = Path(__file__).resolve().parents[1] / "examples/demo_snapshot/price_cache"


def test_later_gap_cannot_change_earlier_atr_or_price():
    df = pd.read_csv(FIXTURE / "2308.csv", parse_dates=["date"])
    df = df[df.volume > 0].reset_index(drop=True)
    cutoff = df[df.date <= "2026-04-07"]
    short = data_loader._apply_dividend_adjust(cutoff.copy())
    full = data_loader._apply_dividend_adjust(df.copy())
    assert full.attrs["dividend_adjustment_source"] == "raw_no_event_table"
    assert full.attrs["dividend_adjustment_degraded"]
    cols = ["open", "high", "low", "close", "volume"]
    pd.testing.assert_frame_equal(full[cols].head(len(short)), cutoff[cols])
    assert short["close"].iloc[-1] == 1515.0
    indicators = ["atr", "rsi", "ema21", "vwap20", "lorentzian_pred"]
    pd.testing.assert_frame_equal(calc_indicators(full)[indicators].head(len(short)),
                                  calc_indicators(short)[indicators])


@pytest.mark.parametrize("events", [None, pd.DataFrame()])
def test_missing_event_history_is_not_a_dividend_signal(events):
    frame = pd.DataFrame({
        "date": pd.date_range("2026-01-02", periods=3),
        "open": [100, 102, 90], "close": [102, 104, 91], "volume": [10000, 12000, 15000],
    })
    result = adjust_price_for_dividends(frame, events)
    pd.testing.assert_frame_equal(frame, result[frame.columns])
    assert (result[["adj_factor", "vol_factor"]] == 1).all().all()


def test_declared_but_not_yet_effective_dividend_does_not_adjust_earlier_window():
    data = pd.DataFrame({"date": pd.date_range("2026-02-02", periods=5), "close": [100.0] * 5,
                         "volume": [1000.0] * 5})
    events = pd.DataFrame({"date": ["2026-02-04", "2026-02-09"],
                           "cash_dividend": [1.0, 10.0], "stock_dividend": [0.0, 200.0]})
    result = adjust_price_for_dividends(data, events)
    assert result["close"].tolist() == [99, 99, 100, 100, 100]
    assert result["volume"].tolist() == [1000] * 5

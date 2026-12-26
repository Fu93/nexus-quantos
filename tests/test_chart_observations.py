"""The same bar, time window and research context across chart surfaces."""
from types import SimpleNamespace

import pandas as pd
import pytest

from core.chart_observations import benchmark_comparison, research_levels, weekly_bars


def test_compare_only_shared_closes_with_no_backfill():
    idx = pd.date_range("2026-06-15", periods=5)
    stock = pd.Series([50, 100, 101, 125, 128], idx)
    bench = pd.Series([200, 220], idx[[1, 3]])
    levels, pair = benchmark_comparison(stock, bench)
    assert pair["excess_pp"] == pytest.approx(15)
    assert pair["observations"] == 2
    assert levels[1::2] == [100, 110]
    assert all(pd.isna(x) for x in levels[::2])
    assert benchmark_comparison(stock, bench.tail(1)) is None
    with pytest.raises(ValueError):
        benchmark_comparison(stock, pd.concat([bench, bench]))
    with pytest.raises(ValueError):
        benchmark_comparison(stock, bench * 0)


def test_holiday_and_partial_week_use_their_real_close():
    daily = pd.DataFrame(
        [[100, 105, 99, 102, 20], [103, 106, 100, 101, 21], [101, 104, 96, 97, 23]],
        columns=["Open", "High", "Low", "Close", "Volume"],
        index=pd.to_datetime(["2026-06-17", "2026-06-18", "2026-06-22"]),
    )
    weekly = weekly_bars(daily)
    assert weekly.index.tolist() == daily.index[1:].tolist()
    assert weekly.values.tolist() == [[100, 106, 99, 101, 41], [101, 104, 96, 97, 23]]


def test_stale_or_mismatched_card_cannot_propose_a_trade():
    date = "2026-12-21"
    card = SimpleNamespace(
        price=262, action="watch", entry_range=[255, 262], stop_loss=250, take_profit=300,
        raw_data={"data_date": date, "take_profit_1": 280, "take_profit_2": 310},
    )
    assert research_levels(None, date, 262) is None
    assert research_levels(card, "2026-12-18", 262) is None
    assert research_levels(card, date, 251.5) is None
    levels = research_levels(card, date, 262)
    assert levels["tp1"] == 280 and levels["status"] == "research_only"
    card.raw_data["chart_pattern"] = {"direction": "bearish", "target": 242}
    levels = research_levels(card, date, 262)
    assert levels["down_target"] == 242
    assert all(levels[k] is None for k in ("tp1", "tp2", "risk_per_share", "entry_range"))


@pytest.mark.parametrize("days", [90, 180])
def test_chart_data_honors_window_and_uses_only_traded_sessions(monkeypatch, days):
    from core.chart_data_service import ChartDataService, DataProvider
    from scripts.seed_demo_snapshot import SRC_SNAP_DIR

    df = pd.read_csv(SRC_SNAP_DIR / "price_cache/2603.csv")
    kline = SimpleNamespace(name="Evergreen", **{col + "s": df[col].tolist() for col in df.columns})
    monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: kline)
    response = ChartDataService.get_symbol_chart_data("2603", days, include_plan=False)
    expected = df[df.volume > 0].tail(days)
    assert response["trade_plan"] is None
    assert response["trade_plan_status"] == "not_requested"
    assert [r["time"] for r in response["daily"]["candles"]] == expected.date.tolist()
    assert response["weekly"]["candles"][-1]["time"] == expected.date.iloc[-1]
    assert sum(r["volume"] for r in response["weekly"]["candles"]) == expected.volume.sum()

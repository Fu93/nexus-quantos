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
    from core.chart_observations import daily_indicators
    traded = df[df.volume > 0]
    indicators = daily_indicators(traded.close.tolist(), traded.volume.tolist())
    daily = response["daily"]
    for field in ("ma20", "ma60", "ma120"):
        window = int(field[2:])
        values = traded.close.rolling(window).mean().tail(days).dropna()
        assert [r["value"] for r in daily[field]] == pytest.approx(values.tolist(), abs=.005001)
    for name, key in (("hist", "MACD_HIST"), ("dif", "DIF"), ("dea", "DEA")):
        assert [r["value"] for r in daily["macd"][name]] == [
            round(value, 2) for value in indicators[key][-days:]]
    assert response["trade_plan"] is None
    assert response["trade_plan_status"] == "not_requested"
    assert [r["time"] for r in response["daily"]["candles"]] == expected.date.tolist()
    assert response["weekly"]["candles"][-1]["time"] == expected.date.iloc[-1]
    assert sum(r["volume"] for r in response["weekly"]["candles"]) == expected.volume.sum()


def test_investor_net_lots_have_no_zero_filled_tail_or_missing_middle(monkeypatch):
    from core import institutional_flows
    from core.chart_observations import investor_totals
    dates = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]
    rows = [SimpleNamespace(day=dates[i], foreign=f, trust=t)
            for i, f, t in ((2, -1001, 25), (1, 1000, -25))]
    calls = []

    def fetch(db, code, **options):
        calls.append(options)
        return rows

    monkeypatch.setattr(institutional_flows, "history", fetch)
    assert investor_totals("demo", "2330", dates) == {
        "start": dates[1], "end": dates[2], "unit": "lots", "measure": "cumulative_net",
        "observations": 2, "foreign": [None, 1.0, -0.001, None], "trust": [None, -0.025, 0, None],
    }
    assert calls == [{"as_of_date": dates[-1], "limit": 4}]
    rows[0].day = dates[3]
    assert investor_totals("demo", "2330", dates) is None
    rows.pop()
    assert investor_totals("demo", "2330", dates) is None
    assert investor_totals("demo", "2330", []) is None


def test_positive_volume_only_zero_range_and_fractional_lots():
    from core.chart_observations import close_location_volume, traded_bars
    dates = ["2026-12-18", "2026-12-19", "2026-12-21", "2026-12-22"]
    bars = traded_bars(dates, [10, None, 9, 10], [11, None, 9, 11], [8, None, 9, 8],
                       [11, None, 9, 8], [11, 0, 923, 113])
    assert bars[0] == [dates[0], dates[2], dates[3]]
    assert close_location_volume(*bars[2:]) == [11, 11, -102]
    with pytest.raises(ValueError):
        close_location_volume([10], [], [10], [500])


@pytest.mark.parametrize("key,bad", [
    (0, ["2026-12-22"] * 2), (0, ["20261222", "20261223"]), (0, []), (1, [None, 1]),
    (2, [1, 1]), (3, [0, 1]), (4, [float("nan"), 1]), (4, [True, 1]),
    (5, [None, 1]), (5, [3.1, 1]), (5, [-1, 1]), (5, [False, 1]), (5, [float("inf"), 1]),
])
def test_no_chart_repair_from_adjacent_observations(key, bad):
    from core.chart_observations import traded_bars
    columns = [["2026-12-21", "2026-12-22"], [2, 1], [3, 2], [1, 1], [2, 2], [100, 222]]
    columns[key] = bad
    with pytest.raises(ValueError):
        traded_bars(*columns)


def _card():
    return SimpleNamespace(
        price=262, entry_range=None, stop_loss=None, take_profit=None, action="hold",
        raw_data={"data_date": "2026-12-21", "fair_price": 786.4, "inst_cost": 100,
                  "volume_weighted_typical_20": 253.51,
                  "valuation_inputs": {
                      "quarter": "2026Q3", "earnings_deadline": "2026-11-14", "annualized_eps": 43.69,
                      "revenue_month": "2026-11", "revenue_deadline": "2026-12-10", "revenue_yoy_pct": 83.57,
                      "assumed_pe": 18, "pe_range": [14, 18],
                  }},
    )


def test_chart_labels_show_the_assumptions_without_claiming_investor_holdings():
    from core.chart_observations import scenario_label
    plan = research_levels(_card(), "2026-12-21", 262)
    assert plan["institutional_cost"] is None and plan["volume_weighted_typical_20"] == 253.51
    assert plan["valuation_scenario"]["input_timing"] == "statutory_deadlines"
    assert plan["fair_price"] == 786.40
    assert "2026Q3 ann. EPS 43.69" in scenario_label(plan, True)
    assert "假設本益比 18.0 (14–18)" in scenario_label(plan, False)


@pytest.mark.parametrize("bad", [None, {}, {"quarter": "2026Q4"}, {"quarter": "2025Q3"}, {"quarter": "?"},
                                 {"assumed_pe": 22}, {"assumed_pe": float("nan")}, {"revenue_yoy_pct": True},
                                 {"annualized_eps": 10}, {"annualized_eps": True}, {"pe_range": [5]},
                                 {"earnings_deadline": "2026-12-22"}, {"revenue_month": "2026-12"}])
def test_missing_or_inconsistent_inputs_cannot_publish_a_pe_line(bad):
    from core.chart_observations import scenario_label
    card = _card()
    raw = card.raw_data
    raw["valuation_inputs"] = {**raw["valuation_inputs"], **bad} if bad else bad
    plan = research_levels(card, "2026-12-21", 262)
    assert plan["fair_price"] is plan["valuation_scenario"] is None
    assert "unavailable" in scenario_label(plan, True)
    assert "資料不足" in scenario_label(plan, False)

def test_daily_closes_preserve_precision_and_patterns_use_real_dates(monkeypatch):
    from core.chart_data_service import ChartDataService, DataProvider

    dates = pd.bdate_range("2026-07-01", periods=100).strftime("%Y-%m-%d").tolist()
    values = [10.005] * 90 + [12.485] * 10
    bars = SimpleNamespace(code="2603", board=".TWO", name="Example", dates=dates, opens=values,
                           highs=values, lows=values, closes=values, volumes=[100] * len(values))
    requested = []
    monkeypatch.setattr(DataProvider, "get_kline", lambda symbol, days: requested.append(symbol) or bars)
    read = ChartDataService.get_symbol_chart_data
    assert read("2603.TW", include_plan=False) is None
    payload = read("2603.TWO", include_plan=False)
    assert requested == ["2603.TW", "2603.TWO"]
    assert payload["daily"]["candles"][-1]["close"] == payload["weekly"]["candles"][-1]["close"] == 12.485
    assert {x["startDate"] for x in payload["smc"]["fvgs"]} == {dates[90], dates[91]}
    assert not read("2603", days=8, include_plan=False)["smc"]["fvgs"]
    assert not read("2603.TW.other") and not read("2604")
    bars.latest_date = dates[-2]
    assert not read("2603")
    bars.latest_date, bars.latest_close = dates[-1], 12.48
    assert not read("2603")


@pytest.mark.parametrize("length,window", [(20, 20), (58, 58), (60, 20), (180, 90)])
def test_overlays_use_only_completed_lookbacks_and_keep_pre_window_warmup(length, window):
    from core.chart_data_service import ChartDataService
    from scripts.seed_demo_snapshot import SRC_SNAP_DIR

    frame = pd.read_csv(SRC_SNAP_DIR / "price_cache/2603.csv")
    frame = frame[frame.volume > 0].tail(length)
    kline = SimpleNamespace(name="Evergreen", board=".TW", **{col + "s": frame[col].tolist() for col in frame})
    daily = ChartDataService.from_kline("2603", kline, days=window)["daily"]
    assert len(daily["candles"]) == window
    for days in (5, 20, 60, 120):
        expected = frame.close.rolling(days).mean().tail(window).dropna()
        series = daily[f"ma{days}"]
        assert [v["time"] for v in series] == list(frame.loc[expected.index, "date"])
        assert [v["value"] for v in series] == pytest.approx(expected.tolist(), abs=0.005001)
    expected_mean = frame.close.rolling(20).mean()
    std = frame.close.rolling(20).std(ddof=0)
    bands = daily["bollinger"]
    assert len(bands) == min(window, length - 19)
    for k, scale in [("upper", 2), ("lower", -2)]:
        expected = (expected_mean + scale * std).tail(window).dropna()
        assert [v["time"] for v in bands] == list(frame.loc[expected.index, "date"])
        assert [v[k] for v in bands] == pytest.approx(expected.tolist(), abs=0.005001)

def test_indicator_warmup_and_history_alignment():
    from core.chart_observations import daily_indicators

    closes = list(range(1, 122))
    data = daily_indicators(closes, [100] * len(closes))
    assert data["MA120"] == [None] * 119 + [60.5, 61.5]
    assert data["VMA20"][:20] == [None] * 19 + [100]
    assert data["RSI14"][:14] == [None] * 14
    with pytest.raises(ValueError, match="align"):
        daily_indicators(closes, [100])


def test_harmonic_is_retrospective_and_requires_five_later_sessions():
    from core.chart_observations import visible_harmonic
    from scripts.seed_demo_snapshot import SRC_SNAP_DIR

    raw = pd.read_csv(SRC_SNAP_DIR / "price_cache/2603.csv", index_col="date", parse_dates=True)
    frame = raw[raw.volume > 0].rename(columns=str.title)
    pattern = visible_harmonic(frame)
    assert pattern["pattern"] == "Butterfly" and pattern["direction"] == "bearish"
    assert pattern["points"][-1] == {"time": "2026-10-16", "value": 270.5}
    assert pattern["confirmed"] == "2026-10-27"
    assert visible_harmonic(frame.loc[:"2026-10-26"]) != pattern
    assert visible_harmonic(frame.loc[:"2026-10-27"]) == pattern
    assert visible_harmonic(frame.tail(20)) is None

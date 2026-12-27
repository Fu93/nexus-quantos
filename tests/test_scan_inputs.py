"""No exit from the scan can shed a required financial input."""
from datetime import date
from types import SimpleNamespace
import math

import pytest

from core.trading_calendar import previous_trading_day
from pipelines import pipeline


DAY = "2026-12-21"


def daily(size=340, *, flat=False):
    days = [date.fromisoformat(DAY)]
    while len(days) < size:
        days.append(previous_trading_day(days[-1]))
    dates = [d.isoformat() for d in reversed(days)]
    c = [100.] * size if flat else [round(60 + i / 10, 1) for i in range(size)]
    if not flat:
        c[-1] = 101.
    return dates, c[:], [v+1 for v in c], [v-1 for v in c], c, [30000] * size


@pytest.fixture
def market(monkeypatch):
    import tw_technical, fetch_piotroski

    stock = daily()
    index = daily(flat=True)
    calls = []

    def history(sym, range_="1y"):
        calls.append((sym, range_))
        return index if sym == "^TWII" else stock

    monkeypatch.setattr(tw_technical, "fetch_ohlcv", history)
    monkeypatch.setattr(pipeline.sc, "board_of", lambda code: ".TW")
    monkeypatch.setattr(pipeline.sf, "hard_exclude", lambda *a: (False, None))
    monkeypatch.setattr(fetch_piotroski, "get_fscore", lambda code: [("2026-11", 6), ("2027-03", 0)])
    return index, stock, calls


def test_one_index_and_stock_history_support_all_three_stages(market, monkeypatch):
    import multiframe

    regime, reference = pipeline._benchmark(DAY)
    assert regime["as_of_date"] == DAY
    stage1 = pipeline.stage1(["2330"], reference)
    item = stage1[0][-1]
    assert item["fscore"] == 6 and item["bars"] is market[1]
    assert item["weekly"][-1] == 101 and len(item["weekly"]) >= 60
    assert item["rs5"] == pytest.approx(100 * (101 / market[1][4][-6] - 1))
    seen = []

    def vote(closes, label):
        seen.append((label, closes))
        return {"方向分": 1}

    monkeypatch.setattr(multiframe, "layer_trend", vote)
    monkeypatch.setattr(pipeline.sf, "structure_score", lambda *args: (0, "observed zero"))
    result = pipeline.stage3(pipeline.stage2(stage1))
    assert seen == [("週線", item["weekly"]), ("日線", item["bars"][4])]
    assert result[0][3] == 0 and market[2] == [("^TWII", "1y"), ("2330.TW", "2y")]


@pytest.mark.parametrize("when", [-1, -4, -6])
def test_excess_return_requires_identical_consecutive_closes(market, when):
    index, stock, _ = market
    _, reference = pipeline._benchmark(DAY)
    for series in stock:
        series.pop(when)
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        pipeline.stage1(["2330"], reference)
    for series in index:
        series.pop(when)
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        pipeline._benchmark(DAY)


@pytest.mark.parametrize("column,value", [(4, math.nan), (4, 130), (5, -1), (5, True), (1, None)])
def test_broken_bars_are_not_filled_from_other_days(market, column, value):
    market[1][column][-1] = value
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        pipeline.stage1(["2330"], pipeline._benchmark(DAY)[1])


@pytest.mark.parametrize("scores", [[], [("2026-08", 8)], [("2026-11", 5.2)], [("2027-03", 8)]])
def test_missing_quality_filter_cannot_grant_a_neutral_pass(market, monkeypatch, scores):
    monkeypatch.setattr("fetch_piotroski.get_fscore", lambda code: scores)
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        pipeline.stage1(["2330"], pipeline._benchmark(DAY)[1])
    monkeypatch.setattr("fetch_piotroski.get_fscore", lambda code: [("2026-11", 0)])
    assert pipeline.stage1(["2330"], pipeline._benchmark(DAY)[1]) == []


def test_insufficient_weekly_history_and_failed_structure_are_unavailable(market, monkeypatch):
    candidates = pipeline.stage1(["2330"], pipeline._benchmark(DAY)[1])
    monkeypatch.setattr(pipeline.sf, "structure_score", lambda *args: 1/0)
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        pipeline.stage3(candidates)
    candidates[0][2]["weekly"] = [100] * 59
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        pipeline.stage2(candidates)


@pytest.mark.parametrize("day,price,board", [(DAY, 100, ".TW"), (DAY, 101, ".TWO"), ("2026-12-18", 101, ".TW")])
def test_replaced_bar_cannot_be_mixed_into_existing_screen(market, day, price, board, monkeypatch):
    row = pipeline.stage1(["2330"], pipeline._benchmark(DAY)[1])[0]
    card = SimpleNamespace(price=price, raw_data={"data_date": day, "board": board})
    monkeypatch.setattr("core.unified_engine.UnifiedAssetEngine", lambda code: SimpleNamespace(analyze=lambda: card))
    result, logs = pipeline._analyze_candidate(row)
    assert not result["engine_ok"] and result["score"] is None
    assert "不一致" in logs[-1]

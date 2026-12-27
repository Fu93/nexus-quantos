"""A dated index series and empirical outcomes are independent of a research score."""
from datetime import date, timedelta
import json

import pytest

from core import regime_sizing_engine as sizing
from core.unified_engine import evaluate_regime_sizing
from pipelines import market_regime as trend


def index_data(n=140):
    values = [100 + i for i in range(n)]
    return dict(dates=[(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)],
                c=values, h=[x+1 for x in values], l=[x-1 for x in values])


def inspect_data(data, cutoff=None):
    engine = sizing.RegimeSizingEngine(allow_network_heal=False)
    engine._twii_data = data
    return engine.detect_regime(cutoff)


def test_future_bars_never_satisfy_minimum_or_move_past_state():
    data = index_data()
    early = data["dates"][63]
    for block in (data, index_data(64)):
        state = inspect_data(block, early)
        assert state.regime_name == "UNKNOWN_REGIME"
        assert state.twii_ma60 is state.twii_close is state.atr_percentile is None
    past = data["dates"][64]
    observed = inspect_data(data, past)
    assert observed == inspect_data(index_data(65), past)
    assert (observed.twii_close, observed.twii_ma20, observed.twii_ma60) == (164, 154.5, 134.5)
    data["l"][65] = None
    assert inspect_data(data, past) == observed
    assert inspect_data(data).regime_name == "UNKNOWN_REGIME"


@pytest.mark.parametrize(("key", "bad"), [
    ("dates", "2025-01-01"), ("dates", "yesterday"), ("c", None), ("c", False), ("h", 200),
    ("l", -1), ("l", 250), ("h", float("nan")), ("c", float("inf")), ("c", "abc"),
])
def test_bad_index_cannot_be_classified(key, bad):
    data = index_data()
    data[key][-1] = bad
    assert inspect_data(data).regime_name == "UNKNOWN_REGIME"


def test_misaligned_series_invalid_or_stale_day(monkeypatch, tmp_path):
    data = index_data()
    target = tmp_path / "TWII.json"
    target.write_text(json.dumps(data))
    monkeypatch.setattr(sizing, "DEFAULT_TWII_PATH", str(target))
    assert not evaluate_regime_sizing(100, as_of_date="2029-01-01")["ok"]
    assert not evaluate_regime_sizing(100, as_of_date="junk")["ok"]
    data["h"].pop()
    assert inspect_data(data).regime_name == "UNKNOWN_REGIME"


def test_win_rate_requires_measured_inputs_even_at_high_scores(monkeypatch, tmp_path):
    data = index_data()
    target = tmp_path / "TWII.json"
    target.write_text(json.dumps(data))
    monkeypatch.setattr(sizing, "DEFAULT_TWII_PATH", str(target))
    for score in (0, 45, 50, 60, 75, 90, 100):
        state = evaluate_regime_sizing(score, as_of_date=data["dates"][-1])
        assert state["ok"] and state["risk_multiplier"] == 1
        assert state["kelly"]["status"] == "DATA_UNAVAILABLE"
        assert state["kelly"]["win_rate_prior"] is state["kelly"]["kelly_risk_multiplier"] is None
        assert "Kelly" not in state["label"]
    lossy = evaluate_regime_sizing(93, as_of_date=data["dates"][-1],
                                   empirical_win_rate=.1, empirical_rr=1)
    assert lossy["kelly"]["edge"] < 0
    assert lossy["risk_multiplier"] == 0


@pytest.mark.parametrize(("p", "b", "f"), [
    (-1, 1, .5), (101, 1, .5), (True, 1, .5), (float("nan"), 1, .5),
    (.6, 0, .5), (.6, -2, .5), (.6, float("inf"), .5), (.6, 1, 2), (.6, 1, -.5),
])
def test_invalid_kelly_scenario(p, b, f):
    with pytest.raises(ValueError):
        sizing.RegimeSizingEngine.calculate_fractional_kelly_multiplier(80, p, b, f)


def test_measured_kelly_fraction_or_pct():
    k = sizing.RegimeSizingEngine.calculate_fractional_kelly_multiplier
    assert k(20, 52, 2) == k(90, .52, 2)
    assert k(100, 0, 1)["win_rate_prior"] == 0
    assert k(0, 1, 1)["win_rate_prior"] == 1
    assert k(100, .6, None)["edge"] is None
    assert k(70, .6, 2, 0)["kelly_risk_multiplier"] == 0


def test_size_requires_usable_prices_account_and_market_history(tmp_path):
    engine = sizing.RegimeSizingEngine(str(tmp_path / "missing"), allow_network_heal=False)
    assert engine.calculate_position_size("2330", 100000, 20, 18).recommended_shares == 0
    engine._twii_data = index_data()
    assert engine.calculate_position_size("2330", 100000, 20, 18).recommended_shares == 500
    assert engine.calculate_position_size("2330", 100000, 20, 20).recommended_shares == 0
    size = engine.calculate_position_size("2330", 100000, 20, 18,
                                          asset_returns=[-.09]*10, is_event_imminent=True)
    assert size.recommended_shares == 100
    for bad in (0, -1, float("inf"), float("nan"), None, False):
        with pytest.raises(sizing.SizingInputUnavailable):
            engine.calculate_position_size("2330", bad, 20, 18)
        with pytest.raises(sizing.SizingInputUnavailable):
            engine.calculate_position_size("2330", 500, 20, bad)
    with pytest.raises(sizing.SizingInputUnavailable):
        engine.calculate_position_size("2330", 500, 20, 19, asset_returns=[float("inf")]*10)


def test_daily_weekly_trend_respects_cutoff_and_requires_both_samples(monkeypatch):
    data = index_data(170)
    monkeypatch.setattr(trend.ta, "fetch_ohlcv", lambda _: (data["dates"], [], [], [], data["c"], []))
    assert trend.market_regime(data["dates"][40])["regime"] == "unknown"
    earlier = data["dates"][154]
    assert trend.market_regime(earlier)["regime"] == "多頭"
    data["c"][-1] = 1
    assert trend.market_regime()["regime"] == "空頭"
    assert trend.market_regime(earlier)["index_close"] == 254
    assert trend.market_regime("2026-05-01")["regime"] == "unknown"
    data["c"][-1] = None
    assert trend.market_regime()["regime"] == "unknown"
    data["dates"].pop()
    assert trend.market_regime()["regime"] == "unknown"


def test_demo_never_borrows_a_working_index_or_estimates_atr_from_closes(monkeypatch, tmp_path):
    host = tmp_path / "working_index.json"
    host.write_text(json.dumps(index_data()))
    isolated = tmp_path / "session"
    folder = isolated / "data/tw_cache"
    folder.mkdir(parents=True)
    monkeypatch.setattr(sizing, "DEFAULT_TWII_PATH", str(host))
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    monkeypatch.setenv("QUANT_HOME", str(isolated))
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    engine = sizing.RegimeSizingEngine()
    state = engine.detect_regime()
    assert state.regime_name == "UNKNOWN_REGIME" and "每日高低價" in state.rationale
    assert state.twii_atr20 is None and state.twii_close is None
    assert not engine.allow_network_heal
    assert engine.calculate_position_size("2603", 100000., 100., 95.).recommended_shares == 0
    assert not evaluate_regime_sizing(100)["ok"]
    with pytest.raises(sizing.SizingInputUnavailable, match="Missing index"):
        engine.calculate_stock_beta_and_hedge(index_data()["c"])
    hedge = engine.calculate_portfolio_macro_hedge(
        [{"symbol": "2603", "capital": 600000., "beta": 1.6}], 1_000_000.,
    )
    assert not hedge["hedge_size_available"] and hedge["twii_level"] is None
    (folder / "TWII_index.json").write_text(json.dumps(index_data(115)))
    assert sizing.RegimeSizingEngine().detect_regime().twii_close == 214
    monkeypatch.delenv("QUANT_HOME")
    with pytest.raises(sizing.SizingInputUnavailable, match="INVALID_DEMO_WORKSPACE"):
        sizing.RegimeSizingEngine()


@pytest.mark.parametrize("close,ma20,ma60,rank,expected", [
    (95., 100., 100., 60., (True, False)),
    (101., 102., 100., 93., (False, True)),
    (95., 100., 100., 93., (True, True)),
    (96., 100., 100., 92., None), (95., 95., 100., 100., None),
    (95., 90., 100., 100., None), (95.99999, 100., 100., 92., (True, False)),
])
def test_only_the_measured_trigger_is_described_and_strict_thresholds_use_full_precision(
        close, ma20, ma60, rank, expected):
    pause = sizing._pause("2026-12-24", close, ma20, ma60, rank)
    description = sizing.pause_explanation(pause)
    if expected is None:
        assert pause is None and description == ""
    else:
        assert (pause["deep"], pause["volatile"]) == expected
        assert ("60 日均線" in description, "ATR" in description) == expected
        assert "20 日均線" in description
        assert pause["distance_pct"] == pytest.approx((close / ma60 - 1) * 100)


@pytest.mark.parametrize("close,early_range,expected", [(89., 16., (True, False)),
                                                        (101., 1., (False, True)), (89., 1., (True, True))])
def test_full_index_to_card_records_the_actual_reason_without_future_bars(
        tmp_path, monkeypatch, close, early_range, expected):
    data = index_data(120)
    values = [98.] * 99 + [102.] * 19 + [close, 250.]
    widths = [early_range] * 99 + [3.] * 21
    data.update(c=values, h=[c + w for c, w in zip(values, widths)], l=[c - w for c, w in zip(values, widths)])
    day = data["dates"][-2]
    target = tmp_path / "index.json"
    target.write_text(json.dumps(data))
    monkeypatch.setattr(sizing, "DEFAULT_TWII_PATH", str(target))
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    state = inspect_data(data, day)
    result = evaluate_regime_sizing(99., as_of_date=day)
    assert result["ok"] and result["risk_multiplier"] == 0. and result["is_circuit_breaker"]
    pause = result["market_pause"]
    assert state.pause == pause and pause["close"] == close and pause["as_of"] == day
    assert (pause["deep"], pause["volatile"]) == expected
    assert ("60 日均線" in state.rationale, "ATR" in state.rationale) == expected
    assert "策略暫停新增模擬部位" in state.rationale
    assert evaluate_regime_sizing(99., as_of_date=data["dates"][-1])["market_pause"] is None


def test_just_above_threshold_never_prints_as_equal():
    pause = sizing._pause("2026-12-24", 95.99999, 100., 100., 92.00001)
    text = sizing.pause_explanation(pause)
    assert "超過 4%" in text and "高於 92" in text
    assert "4.00%" not in text and "92.00" not in text

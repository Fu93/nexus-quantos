"""A date or volume claim must survive a fresh calculation from the original bars."""
from datetime import date
import math
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from core import anchored_vwap_engine as av
from core.db_helper import db_session
from core.chart_data_service import ChartDataService, DataProvider
from scripts.seed_demo_snapshot import SRC_SNAP_DIR

DAYS = ["2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18"]


def flat_observations(prices):
    return list(prices), list(prices), list(prices), [100] * len(prices)


@pytest.mark.parametrize("start", [-1, 2, 4, 1.0, False])
def test_invalid_start_never_becomes_a_recent_average(start):
    bars = flat_observations([7, 9])
    with pytest.raises(ValueError):
        av.calc_anchored_vwap_series(start, DAYS[:2], *bars)
    with pytest.raises(ValueError):
        av.calc_anchored_vwap_with_bands(start, *bars)
    with pytest.raises(ValueError):
        av.calc_anchored_volume_profile(start, *bars)


@pytest.mark.parametrize("column,value", [
    (0, 0), (0, 5), (1, -1), (1, 12), (2, float("nan")), (3, 0), (3, -1),
    (3, 0.5), (3, True), (3, float("inf")), (2, "10"), (3, None),
])
def test_invalid_prices_or_weights_have_no_profile_or_bands(column, value):
    bars = flat_observations([10] * 5)
    bars[column][0] = value
    with pytest.raises(ValueError):
        av.calc_anchored_volume_profile(0, *bars)
    with pytest.raises(ValueError):
        av.calc_anchored_vwap_with_bands(0, *bars)
    assert av.calc_anchored_vwap_profile("2603", DAYS, *bars)["status"] == "DATA_UNAVAILABLE"


def test_alignment_and_unordered_dates():
    bars = flat_observations([10, 12])
    for bad in [DAYS[:1], DAYS[1::-1], ["Nov 12", DAYS[1]], ["20261112", DAYS[1]], DAYS[:1] * 2]:
        with pytest.raises(ValueError):
            av.calc_anchored_vwap_series(0, bad, *bars)
    bars[1].pop()
    with pytest.raises(ValueError):
        av.calc_anchored_vwap_with_bands(0, *bars)


def test_weighted_bands_are_the_population_moments_of_traded_typical_prices():
    bars = [12, 11, 21], [8, 9, 15], [10, 10, 18], [1000, 100, 300]
    mean, sd, bands = av.calc_anchored_vwap_with_bands(1, *bars)
    assert mean == av.calc_anchored_vwap_for_index(1, *bars) == 16
    assert sd == pytest.approx(math.sqrt(12))
    assert bands == {"upper_1s": 19.46, "lower_1s": 12.54, "upper_2s": 22.93, "lower_2s": 9.07, "sigma": 3.46}
    series = av.calc_anchored_vwap_series(1, DAYS[:3], *bars)
    assert [pt["time"] for pt in series] == DAYS[1:3]
    assert series[-1] == {"time": DAYS[2], "vwap": 16, **bands}
    assert series[0]["sigma"] == 0


def test_constant_price_cannot_create_a_two_percent_band_or_a_higher_peak(tmp_path):
    prices = [10] * 5
    profile = av.calc_anchored_vwap_profile("2603", DAYS, *flat_observations(prices), db_path=tmp_path / "none")
    assert profile["primary_z_score"] is None
    assert profile["primary_bands"]["sigma"] == 0
    assert profile["primary_bands"]["upper_2s"] == profile["primary_bands"]["lower_2s"] == 10
    assert profile["primary_anchor"]["anchor_date"] == DAYS[-1]
    vp = profile["primary_vp"]
    assert vp["poc"] == vp["vah"] == vp["val"] == 10
    assert vp["estimated_shares"] == [100] and vp["value_fraction"] == 1
    assert profile["primary_anchor"]["status"] == "AT_AVWAP"
    assert av.calc_anchored_vwap_profile("2603", DAYS[:2], *flat_observations([1, 2]))["status"] == "INSUFFICIENT_DATA"


def test_price_grid_conserves_shares_at_bin_edges_and_does_not_invent_a_unique_peak():
    bars = [14, 13, 14, 12], [10, 11, 14, 12], [10, 12, 14, 12], [400, 80, 1, 650]
    edges, grid = av.daily_volume_grid(*bars, num_bins=4)
    assert edges == [10, 11, 12, 13, 14]
    assert grid == [[100] * 4, [0, 40, 40, 0], [0, 0, 0, 1], [0, 0, 650, 0]]
    assert [math.fsum(row) for row in grid] == bars[-1]
    vp = av.calc_anchored_volume_profile(0, *bars, num_bins=4)
    assert vp["poc"] == 12.5
    assert vp["value_bins"] == [1, 2]
    assert vp["value_fraction"] == pytest.approx(930 / 1131)
    assert (vp["val"], vp["vah"]) == (11, 13)
    assert sum(vp["estimated_shares"]) == sum(bars[-1])
    tied = av.calc_anchored_volume_profile(0, [14], [10], [13], [100], num_bins=4)
    assert tied["poc"] is tied["vah"] is tied["val"] is None
    assert tied["node_type"] == "NO_UNIQUE_PEAK"
    for n in (True, 0, 513):
        with pytest.raises(ValueError):
            av.calc_anchored_volume_profile(0, *bars, num_bins=n)


def test_repeated_low_outside_the_trailing_window_cannot_become_an_anchor(tmp_path):
    days = pd.bdate_range("2026-01-02", periods=70).date.tolist()
    closes = [9] + [10] * 62 + [9] + [10] * 6
    d = av.calc_anchored_vwap_profile("2330", days, *flat_observations(closes), db_path=tmp_path/"none")
    assert d["primary_anchor"]["type"] == "CYCLE_LOW"
    assert d["primary_anchor"]["anchor_date"] == days[-7].isoformat()
    assert d["primary_anchor"]["observations"] == 7


def test_first_valid_twenty_day_breakout_and_zero_weight_history():
    dates = pd.bdate_range("2026-01-02", periods=21).strftime("%Y-%m-%d").tolist()
    values = [10] * 20 + [11]
    assert av.detect_breakout_anchor(dates, values, values, [100] * 20 + [120]) == (dates[-1], 20)
    assert av.detect_breakout_anchor(dates, values, values, [100] * 20 + [119]) is None
    assert av.detect_breakout_anchor(dates, values, values, [0] * 20 + [120]) is None
    with pytest.raises(ValueError):
        av.detect_breakout_anchor(dates, values[:-1], values, [100] * 21)


def test_event_anchors_are_read_only_observations_inside_the_window(tmp_path, monkeypatch):
    from core import institutional_flows as flows

    monkeypatch.setattr(flows, "reporting_day", lambda: date(2026, 11, 20).isoformat())
    path = tmp_path / "institutional.db"
    with db_session(path) as db:
        db.execute("""CREATE TABLE institutional_daily(code TEXT, trade_date TEXT, foreign_net INTEGER,
                      trust_net INTEGER, dealer_net INTEGER, total_net INTEGER)""")
        db.execute("CREATE TABLE corporate_event_calendar(symbol TEXT, event_date TEXT)")
        for day, net in zip(DAYS + ["2026-11-19"], [-2, -3, 5, 6, -4, 7], strict=True):
            db.execute("INSERT INTO institutional_daily VALUES ('2330', ?, ?, 1, 0, ?)", (day, net, net + 1))
        for day in ("2026-11-16", "2026-11-19"):
            db.execute("INSERT INTO corporate_event_calendar VALUES ('2330', ?)", (day,))
    original = path.read_bytes()
    assert av.detect_institutional_inflow_epoch("2330.TW", DAYS, path) == (DAYS[2], 2)
    assert av.detect_corporate_event_anchor("2330.TW", DAYS, path) == (DAYS[2], 2)
    d = av.calc_anchored_vwap_profile("2330", DAYS, *flat_observations([10, 9, 11, 12, 13]), db_path=path)
    assert [a["type"] for a in d["anchors"]] == ["INST_INFLOW", "CORP_EVENT"]
    assert d["primary_anchor"]["anchor_date"] == DAYS[2]
    assert path.read_bytes() == original
    with db_session(path) as db:
        db.execute("UPDATE institutional_daily SET trust_net=NULL WHERE trade_date=?", (DAYS[1],))
    assert av.detect_institutional_inflow_epoch("2330", DAYS, path) is None
    with db_session(path) as db:
        db.execute("DELETE FROM institutional_daily WHERE trade_date=?", (DAYS[1],))
    assert av.detect_institutional_inflow_epoch("2330", DAYS, path) is None


@pytest.fixture
def endpoint(monkeypatch):
    from app import app

    frame = pd.read_csv(SRC_SNAP_DIR / "price_cache" / "2603.csv")
    kline = SimpleNamespace(**{col + "s": frame[col].tolist() for col in frame.columns})
    monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: kline)
    return TestClient(app), frame[frame.volume > 0], kline


ROUTE = "/api/terminal/calc_avwap"


@pytest.mark.parametrize("opts,requested,applied", [
    ({}, "2026-01-01", "2026-01-02"),
    ({"anchor_type": "YTD"}, "2026-01-01", "2026-01-02"),
    ({"anchor_type": "MTD"}, "2026-12-01", "2026-12-01"),
    ({"anchor_type": "FILING"}, "2026-11-14", "2026-11-16"),
    ({"anchor_date": "2026-11-14"}, "2026-11-14", "2026-11-16"),
    ({"anchor_date": "2026-12-21"}, "2026-12-21", "2026-12-21"),
])
def test_api_anchor_recomputed_independently_from_frozen_closes(endpoint, opts, requested, applied):
    client, observed, kline = endpoint
    response = client.post(ROUTE, json={"code": "2603", **opts})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["requested_date"] == requested and data["anchor_date"] == applied
    assert data["rolled_forward"] == (applied != requested)
    assert data["data_date"] == "2026-12-21"
    actual = observed[observed.date >= requested]
    assert [pt["time"] for pt in data["series"]] == actual.date.tolist()
    typical = (actual.high + actual.low + actual.close) / 3
    weights = actual.volume / actual.volume.sum()
    average = (typical * weights).sum()
    sd = math.sqrt((weights * (typical - average) ** 2).sum())
    assert data["volume_shares"] == actual.volume.sum()
    assert data["avwap"] == round(average, 2)
    assert data["sigma"] == round(sd, 2)
    assert data["series"][-1] == {"time": data["data_date"], "vwap": data["avwap"], **data["bands"]}
    if len(actual) == 1:
        assert data["z_score"] is None
        assert data["avwap"] == 260 and data["sigma"] == 0


@pytest.mark.parametrize("options,status,reason", [
    ({"anchor_date": "2027-01-01"}, 200, "ANCHOR_AFTER_HISTORY"),
    ({"anchor_date": "1999-01-01"}, 200, "ANCHOR_BEFORE_HISTORY"),
    ({"anchor_date": "2026-02-29"}, 422, "INVALID_ANCHOR_DATE"),
    ({"anchor_date": "2026-12-01-extra"}, 422, "INVALID_ANCHOR_DATE"),
    ({"anchor_date": "20261201"}, 422, "INVALID_ANCHOR_DATE"),
    ({"anchor_date": ""}, 422, "INVALID_ANCHOR_DATE"),
    ({"anchor_date": "oops"}, 422, "INVALID_ANCHOR_DATE"),
    ({"anchor_type": "DATE"}, 422, "INVALID_ANCHOR_DATE"),
    ({"anchor_type": "YTD", "anchor_date": "2026-11-01"}, 422, "CONFLICTING_ANCHOR"),
    ({"anchor_type": "unsupported"}, 422, "INVALID_ANCHOR_TYPE"),
])
def test_bad_presets_never_fall_back_to_twenty_sessions(endpoint, options, status, reason):
    response = endpoint[0].post(ROUTE, json={"code": "2603", **options})
    assert response.status_code == status
    payload = response.json()
    assert payload["status"] == "DATA_UNAVAILABLE" and payload["reason"] == reason
    assert "data" not in payload and "avwap" not in payload


def test_partial_window_before_a_holiday_and_missing_histories(monkeypatch):
    bars = flat_observations([62, 60])
    assert av.calc_custom_anchor_vwap(DAYS[2:4], *bars, "2026-11-14")["anchor_date"] == "2026-11-16"
    assert av.calc_custom_anchor_vwap(DAYS[2:4], *bars, "2026-11-13")["reason"] == "ANCHOR_BEFORE_HISTORY"
    assert av.calc_custom_anchor_vwap(DAYS[2:4], *bars, "lol")["reason"] == "INVALID_ANCHOR_DATE"
    assert av.calc_custom_anchor_vwap([], [], [], [], [], DAYS[0])["reason"] == "NO_TRADED_BARS"
    kl = SimpleNamespace(dates=DAYS[:2], opens=[10, 12], highs=[10, 12], lows=[10, 12],
                         closes=[10, 12], volumes=[0, 0])
    for data in (kl, None):
        monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: data)
        assert ChartDataService.calculate_dynamic_avwap("2330")["reason"] == "NO_TRADED_BARS"
    kl.volumes = [1, 2]
    kl.opens[1] = 11
    monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: kl)
    assert ChartDataService.calculate_dynamic_avwap("2603")["reason"] == "INVALID_TRADED_BARS"


def test_malformed_calendar_or_undated_event_gives_no_anchor(tmp_path):
    path = tmp_path / "events.db"
    assert av.detect_institutional_inflow_epoch("2330", [], path) is None
    assert av.detect_corporate_event_anchor("2330", DAYS, path) is None
    assert not path.exists()
    with db_session(path) as db:
        db.execute("CREATE TABLE other (day TEXT)")
    assert av.detect_corporate_event_anchor("2330", DAYS, path) is None
    with db_session(path) as db:
        db.execute("CREATE TABLE corporate_event_calendar (day TEXT)")
    assert av.detect_corporate_event_anchor("2330", DAYS, path) is None
    with db_session(path) as db:
        db.execute("ALTER TABLE corporate_event_calendar RENAME COLUMN day TO event_date")
        db.execute("ALTER TABLE corporate_event_calendar ADD COLUMN symbol TEXT")
        db.execute("INSERT INTO corporate_event_calendar VALUES ('2026-11-14','2330')")
    assert av.detect_corporate_event_anchor("2330", DAYS, path) is None


def test_indistinguishable_edges_and_nonfinite_moments_are_not_values():
    with pytest.raises(ValueError, match="resolved"):
        av.daily_volume_grid([math.nextafter(10, 11)], [10], [10], [3])
    with pytest.raises(ValueError, match="moments"):
        av.calc_anchored_vwap_for_index(0, *flat_observations([1, 1e200]))


@pytest.mark.parametrize("last,kind", [(10, "VA_BREAKDOWN_BEAR"), (12, "LOW_VOLUME_BIN")])
def test_value_area_does_not_imply_control_or_available_liquidity(last, kind):
    highs = [14, 11, 13, last]
    lows = [10, 11, 13, last]
    profile = av.calc_anchored_volume_profile(0, highs, lows, highs, [8, 700, 650 if last == 12 else 25, 1], num_bins=4)
    assert profile["node_type"] == kind
    assert "機構" not in profile["node_desc"]

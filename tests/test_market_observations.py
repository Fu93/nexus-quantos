"""Preserve quote provenance and refuse missing inputs on the market overview."""
from types import SimpleNamespace

import pandas as pd
import pytest

from core import realtime_twse as feed


@pytest.fixture
def mis(monkeypatch):
    monkeypatch.setattr(feed, "_taipei_now", lambda: feed.datetime(2026, 12, 24, 13, 34))
    monkeypatch.delenv('QUANTOS_OFFLINE', raising=False)
    # Public fields from TWSE MIS on 2026-12-24. The quote has a timestamp and no v.
    info = {"c": "t00", "d": "20261224", "t": "13:33:00", "y": "37271.13",
            "z": "38040.02", "tlong": "1798090380000"}
    amount = {"key": "tse_20261224", "tz": "573227730910"}
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if url.endswith("mis_ohlc_TSE.txt"):
            data = {"staticObj": amount}
        else:
            assert url.endswith(("tse_t00.tw", "otc_o00.tw"))
            data = {"msgArray": [info]}
        return SimpleNamespace(json=lambda: data, status_code=200, raise_for_status=lambda: None)

    monkeypatch.setattr(feed.requests, "get", get)
    for name in ("_cache", "_tpex_cache"):
        monkeypatch.setattr(feed, name, {"timestamp": 0, "data": None})
    return info, amount, calls


def test_timestamp_cannot_turn_into_turnover_or_poison_the_detailed_cache(mis):
    _, _, calls = mis
    light = feed.get_realtime_index(include_ohlc=False)
    assert light["index"] == 38040.02
    assert light["volume_100m"] is None
    assert light["change_pct"] == 2.06
    assert light["quote_date"] == "2026-12-24"
    assert len(calls) == 1
    detailed = feed.get_realtime_index()
    assert detailed["volume_100m"] == 5732.28
    assert light["volume_100m"] is None
    assert feed.get_realtime_index()["volume_100m"] == detailed["volume_100m"]
    assert len(calls) == 2


@pytest.mark.parametrize("field,bad", [("key", "tse_20261223"), ("key", "otc_20261224"),
                                        ("tz", "nan"), ("tz", "-"), ("tz", "inf")])
def test_only_verified_same_session_turnover(mis, field, bad):
    info, amount, _ = mis
    info["v"] = "123400000"
    amount[field] = bad
    observed = feed.get_realtime_index()
    assert observed["volume_100m"] is None
    assert observed["index"] == 38040.02


@pytest.mark.parametrize("exchange", ["t00", "o00"])
@pytest.mark.parametrize("bad", ["-", 0, "NaN", None, "inf"])
def test_yesterday_is_not_a_current_quote(mis, exchange, bad):
    info, _, _ = mis
    info.update(c=exchange, z=bad)
    read = feed.get_realtime_index if exchange == "t00" else feed.get_realtime_tpex
    assert read() is None


@pytest.mark.parametrize("exchange", ["t00", "o00"])
def test_no_denominator_means_no_percentage(mis, exchange):
    info, _, _ = mis
    info.update(c=exchange, y="-")
    read = feed.get_realtime_index if exchange == "t00" else feed.get_realtime_tpex
    result = read()
    assert result["index"] == 38040.02
    assert result["change_pct"] is None
    if exchange == "t00":
        from api.routers.market import get_live_taiex

        observed = get_live_taiex()
        assert observed["price"] == result["index"]
        assert observed["change"] is None


def test_real_flat_session_preserves_zero(mis):
    info, _, _ = mis
    info["y"] = info["z"]
    assert feed.get_realtime_index()["change_pct"] == 0


def test_expired_cache_cannot_hide_an_unavailable_index(mis, monkeypatch):
    info, _, calls = mis
    now = 100.0
    monkeypatch.setattr(feed, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    assert feed.get_realtime_index(False)["index"] == 38040.02
    info["z"] = "-"
    now += 59
    assert feed.get_realtime_index(False)["index"] == 38040.02
    now += 1
    assert feed.get_realtime_index(False) is None
    assert len(calls) == 2


def test_optional_turnover_timeout_does_not_erase_observed_price(mis, monkeypatch):
    observed = feed.get_realtime_index(False)

    def timeout(*args, **kwargs):
        raise feed.requests.Timeout("MIS unavailable")

    monkeypatch.setattr(feed.requests, "get", timeout)
    result = feed.get_realtime_index()
    assert result["volume_100m"] is None and result["index"] == observed["index"]
    assert result["quote_date"] == observed["quote_date"]


def test_wrong_instrument_or_invalid_day_is_unavailable(mis):
    info, _, _ = mis
    info["c"] = "o00"
    assert feed.get_realtime_index() is None
    info.update(c="t00", d="20260231")
    assert feed.get_realtime_index() is None


@pytest.fixture
def overview(monkeypatch):
    from api.routers import market
    from api.services import report_health_service

    monkeypatch.setattr(report_health_service, "build_report_health", dict)
    monkeypatch.setattr(market, "get_live_taiex", lambda: {
        "status": "DATA_UNAVAILABLE", "reason": "NO_LIVE_QUOTE", "price": 0,
    })
    return market._compute_overview


def test_etf_regime_proxy_must_not_supply_an_index_level(monkeypatch, overview):
    quotes = pd.DataFrame({"date": pd.bdate_range(end="2026-09-30", periods=80),
                           "close": range(100, 180), "volume": [100000000] * 80})
    monkeypatch.setattr("core.data_loader.get_price_cached",
                        lambda code, offline: quotes if code == "0050" else pd.DataFrame())
    result = overview()["data"]
    assert result["regime_symbol"] == "0050"
    assert result["exposure"] == 100.0
    assert result["twse_close"] is None and result["twse_change"] is None
    assert result["sma200"] is None
    assert result["volume_billion"] == "N/A"


def test_missing_regime_is_not_full_exposure(monkeypatch, overview):
    monkeypatch.setattr("core.data_loader.get_price_cached", lambda code, offline: pd.DataFrame())
    result = overview()["data"]
    assert result["exposure"] is None and result["sma200"] is None
    assert result["twse_close"] is None
    assert result["twse_date"] is None


def test_historical_index_must_keep_its_date_and_units(monkeypatch, overview):
    quotes = pd.DataFrame({"date": pd.bdate_range(end="2026-12-24", periods=80),
                           "close": range(34000, 34080), "volume": [100000000] * 80})
    monkeypatch.setattr("core.data_loader.get_price_cached", lambda code, offline: quotes)
    result = overview()["data"]
    assert result["twse_date"] == "2026-12-24"
    assert result["twse_source"] == "TAIEX_CLOSE"
    assert result["twse_close"] == 34079.0 and result["twse_change"] is None
    assert result["volume_billion"] == "N/A"  # Shares are not currency.
    assert result["sma200"] is None  # Only 80 closes.


@pytest.mark.parametrize("day,clock", [
    ("20200103", "11:30:00"), ("20261224", "10:00:00"), ("20261224", "12:00:00"),
])
def test_receipt_does_not_refresh_old_or_future_mis(mis, monkeypatch, day, clock):
    monkeypatch.setattr(feed, "_taipei_now", lambda: feed.datetime(2026, 12, 24, 11, 30))
    mis[0].update(d=day, t=clock)
    assert feed.get_realtime_index(False) is None


def test_cached_mis_expires_by_exchange_time(mis, monkeypatch):
    now = feed.datetime(2026, 12, 24, 11, 30)
    monkeypatch.setattr(feed, "_taipei_now", lambda: now)
    mis[0].update(t="11:28:05")
    quote = feed.get_realtime_index(False)
    assert quote["timestamp"] == feed.datetime(2026, 12, 24, 3, 28, 5, tzinfo=feed.timezone.utc).timestamp()
    now += feed.timedelta(seconds=10)
    assert feed.get_realtime_index(False) is None

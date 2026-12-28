"""A missing market observation cannot turn into a neutral or low-volatility signal."""
from argparse import Namespace
from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo

import pytest

from core import macro_cross_asset as macro, macro_data_fetcher as feed
from core.data_provider import DataProvider
from main import cmd_macro


@pytest.fixture
def cross(tmp_path, monkeypatch):
    current = [datetime(2026, 12, 27, 12)]
    raw, calls = {}, []
    for key, (kind, currency, name) in feed._MARKETS.items():
        times = [datetime(2026, 12, d, 10, tzinfo=ZoneInfo(name)).timestamp() for d in (22, 23, 24)]
        values = {"TSM": [155, 155, 165], "TWD=X": [33, 33, 32], "^VIX": [20, 19, 19]}
        raw[key] = {
            "meta": {"symbol": key, "instrumentType": kind, "currency": currency, "exchangeTimezoneName": name},
            "timestamp": times, "indicators": {"quote": [{"close": values.get(key, [100, 100, 101])}]},
        }

    def fetch(self, symbol):
        calls.append(symbol)
        return raw.get(symbol)

    monkeypatch.setattr(macro, "FROZEN_DEMO", False)
    monkeypatch.setattr(macro, "_offline", lambda: False)
    monkeypatch.setattr(macro, "market_now", lambda: current[0])
    monkeypatch.setattr(macro, "CACHE_FILE", tmp_path / "reports" / "sample.json")
    monkeypatch.setattr(macro.taiex_gap, "INDEX", tmp_path / "unavailable")
    monkeypatch.setattr(macro.MacroCrossAssetEngine, "_fetch", fetch)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: (["2026-12-24"], [1000.]))
    return macro.MacroCrossAssetEngine(), raw, calls, current


def test_regression_offline_blank_has_no_network_no_premium_no_signal_and_no_interval(cross, monkeypatch, capsys):
    engine, raw, calls, _ = cross
    monkeypatch.setattr(macro, "_offline", lambda: True)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **k: None)
    result = engine.analyze()
    assert not calls and result.status == result.risk_regime == "DATA_UNAVAILABLE"
    assert len(result.missing) == len(raw)
    for attr in ("adr_premium_pct", "usdtwd_rate", "tsm_adr_price", "tw_2330_price", "risk_multiplier",
                 "twse_gap_range", "twse_gap_point_est"):
        assert getattr(result, attr) is None
    with pytest.raises(SystemExit) as exc:
        cmd_macro(Namespace())
    assert exc.value.code == 1
    text = capsys.readouterr().out
    assert "DATA_UNAVAILABLE" in text
    assert all(x not in text for x in ("NEUTRAL", "35.0", "0.00%", "波動平穩"))
    assert not macro.CACHE_FILE.exists() and not calls


def test_verified_cache_recomputes_parity_and_never_persists_manual_prices(cross, monkeypatch, capsys):
    engine, _, calls, _ = cross
    first = engine.analyze(force_refresh=True)
    assert sorted(calls) == sorted(macro.SYMBOLS)
    assert first.status == "OK" and first.source == "YAHOO_FINANCE"
    assert first.adr_date == first.tw_date == first.risk_date == "2026-12-24"
    assert first.adr_equivalent_twd == 1056 and first.adr_premium_pct == pytest.approx(5.6)
    assert first.risk_regime == "RISK_ON" and first.risk_multiplier == 1.
    assert first.twse_gap_range is None and first.gap_audit["status"] == "MISSING_EXCHANGE_INDEX"
    snapshot = macro.CACHE_FILE.read_bytes()
    assert b"risk_regime" not in snapshot and b"adr_premium_pct" not in snapshot
    alt = engine.analyze(tw_2330_price=1200.)
    assert alt.source == "CACHE" and alt.adr_premium_pct == pytest.approx(-12)
    assert alt.adr_basis == "SCENARIO" and alt.tw_date is None
    assert macro.CACHE_FILE.read_bytes() == snapshot and len(calls) == 8
    cmd_macro(Namespace(offline=True, json=True))
    doc = json.loads(capsys.readouterr().out)
    assert doc["source"] == "OFFLINE_CACHE" and doc["tw_2330_price"] == 1000.
    assert doc["adr_premium_pct"] == pytest.approx(5.6)
    monkeypatch.setattr(macro, "FROZEN_DEMO", True)
    assert engine.analyze().quotes == {}
    assert not engine.analyze(force_refresh=True).quotes and len(calls) == 8


@pytest.mark.parametrize("symbol", ["TWD=X", "TSM", "QQQ", "SOXX", "^VIX", "^TNX"])
def test_partial_or_older_report_preserves_the_complete_file_and_names_missing(cross, symbol):
    engine, raw, _, _ = cross
    engine.analyze()
    prior = macro.CACHE_FILE.read_bytes()
    raw[symbol]["indicators"]["quote"][0]["close"][-1] = None
    report = engine.analyze(force_refresh=True)
    assert report.status == "PARTIAL" and report.missing == [symbol]
    if symbol in ("TWD=X", "TSM"):
        assert report.adr_premium_pct is None
    if symbol in ("SOXX", "QQQ", "^VIX"):
        assert report.risk_regime == "DATA_UNAVAILABLE"
    assert macro.CACHE_FILE.read_bytes() == prior


@pytest.mark.parametrize("issue", ["legacy", "price", "future", "corrupt", "digest", "type", "source"])
def test_unverified_cache_cannot_report_observations(cross, issue):
    engine, *_ = cross
    engine.analyze()
    data = json.loads(macro.CACHE_FILE.read_text())
    if issue == "legacy":
        data = {"risk_regime": "NEUTRAL", "twse_gap_range": [-35, 35], "quotes": {"TSM": {}}}
    elif issue == "digest":
        data["digest"] = "0" * 64
    elif issue == "future":
        data["fetched_at"] += 24*3600
    elif issue == "source":
        data["observations"]["TWD=X"]["meta"]["currency"] = "USD"
    elif issue == "type":
        data["observations"]["TSM"]["meta"]["instrumentType"] = "ETF"
    elif issue == "price":
        data["observations"]["TSM"]["indicators"]["quote"][0]["close"][-1] = 200
    if issue in ("future", "source", "type"):
        data.pop("digest")
        data["digest"] = macro._digest(data)
    macro.CACHE_FILE.write_text("{" if issue == "corrupt" else json.dumps(data))
    assert engine.analyze(local_only=True).status == "DATA_UNAVAILABLE"


def test_unmatched_dates_cannot_signal_or_reprice(cross, monkeypatch):
    engine, raw, *_ = cross
    raw["QQQ"]["indicators"]["quote"][0]["close"][1] = None
    raw["TWD=X"]["indicators"]["quote"][0]["close"][-1] = None
    out = engine.analyze()
    assert out.risk_regime == "DATA_UNAVAILABLE"
    assert out.adr_date is None and out.adr_premium_pct is None and out.adr_equivalent_twd is None
    raw["TWD=X"]["indicators"]["quote"][0]["close"][-1] = 32
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: (["2026-12-23"], [1100.]))
    report = engine.analyze(force_refresh=True)
    assert report.adr_equivalent_twd == 1056 and report.adr_premium_pct is None


def test_cache_after_failed_refresh_has_explicit_status_and_no_risk_scaling(cross, capsys):
    engine, raw, _, current = cross
    engine.analyze()
    raw.clear()
    current[0] += timedelta(hours=2)
    assert engine.analyze().source == "CACHE_AFTER_ERROR"
    assert engine.analyze().risk_multiplier is None
    assert engine.analyze(force_refresh=True).source == "PARTIAL_REFRESH"
    with pytest.raises(SystemExit):
        cmd_macro(Namespace(json=True))
    assert json.loads(capsys.readouterr().out)["gap_audit"]["status"] == "REFRESH_FAILED"


def test_a_larger_vix_shock_uses_the_stricter_branch(cross):
    engine, raw, *_ = cross
    raw["^VIX"]["indicators"]["quote"][0]["close"][-1] = 24
    assert engine.analyze().risk_regime == "NEUTRAL"
    raw["^VIX"]["indicators"]["quote"][0]["close"][-1] = 32
    shock = engine.analyze(force_refresh=True)
    assert shock.risk_regime == "RISK_OFF" and shock.risk_multiplier == .7


@pytest.mark.parametrize("value", [0, -1., float("inf"), True, "1000"])
def test_invalid_manual_spot_never_falls_back_to_saved_data(cross, value):
    engine, _, calls, _ = cross
    with pytest.raises(ValueError, match="INVALID_TSMC_PRICE"):
        engine.analyze(value)
    assert not calls


def test_refusing_an_unsaved_refresh_and_rejecting_stale_writers(cross, monkeypatch):
    engine, raw, _, current = cross
    observed = engine.analyze(force_refresh=True)
    stamp = macro._stamp(current[0])
    assert observed.source == "YAHOO_FINANCE"
    path = macro.CACHE_FILE
    accepted = path.read_bytes()
    prices, _ = macro._cached(path, stamp)
    assert not macro._persist(path, raw, prices, stamp-3600)
    monkeypatch.setattr(feed, "_publish", lambda *a, **k: False)
    assert engine.analyze(force_refresh=True).source == "UNSAVED"
    assert path.read_bytes() == accepted


def test_ny_close_not_used_before_the_buffer_and_future_rows_block_that_symbol(cross):
    engine, raw, _, current = cross
    current[0] = datetime(2026, 12, 25, 6, 59)
    early = engine.analyze()
    assert early.quotes["TSM"]["date"] == "2026-12-23"
    current[0] = datetime(2026, 12, 25, 7, 1)
    after = engine.analyze(force_refresh=True)
    assert after.quotes["TSM"]["date"] == "2026-12-24"
    raw["TSM"]["timestamp"][-1] += 86400
    assert "TSM" in engine.analyze(force_refresh=True).missing

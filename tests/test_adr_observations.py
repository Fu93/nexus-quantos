"""ADR comparisons must use three dated closes and a strictly earlier baseline."""
from datetime import datetime, date, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest

from core import macro_data_fetcher as provider, taifex_fetcher
from core.data_provider import DataProvider
from core.macro_arbitrage import MacroArbitrageEngine as Engine
from core.night_session_arbitrage import NightSessionArbitrageEngine
from api.services import terminal_arbitrage_service as arb


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(provider, "CACHE_FILE", tmp_path / "quotes.json")
    monkeypatch.setattr(provider, "SESSION_FILE", tmp_path / "pairs.json")
    monkeypatch.setattr(provider, "FROZEN_DEMO", False)
    monkeypatch.setattr(provider, "_offline", lambda: False)
    monkeypatch.setattr(arb, "FROZEN_DEMO", False)
    now = datetime(2026, 7, 30, 15, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(provider, "time", SimpleNamespace(time=lambda: now))
    days = [date(2026, 7, day) for day in (1, 2, 3, 30)]

    def chart(symbol, instrument, currency, tz, hour, closes):
        stamps = [datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo(tz)).timestamp() for day in days]
        return {"meta": {"symbol": symbol, "instrumentType": instrument, "currency": currency,
                         "exchangeTimezoneName": tz, "regularMarketPrice": closes[-1], "regularMarketTime": now - 60},
                "timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}

    values = {"TSM": chart("TSM", "EQUITY", "USD", "America/New_York", 10, [100, 110, 105, 106]),
              "TWD=X": chart("TWD=X", "CURRENCY", "TWD", "Europe/London", 0, [30, None, 33, 34])}
    calls = []

    def fetch(symbol, **kwargs):
        calls.append(symbol)
        return values[symbol]

    monkeypatch.setattr(provider.MacroDataFetcher, "_fetch_yahoo_chart_data", staticmethod(fetch))
    return values, calls


def test_match_london_summer_midnight_not_the_previous_utc_day_and_skip_forming_bar(data, monkeypatch):
    values, calls = data
    stamp = values["TWD=X"]["timestamp"][0]
    assert datetime.fromtimestamp(stamp, timezone.utc).date().isoformat() == "2026-06-30"
    rows = provider.MacroDataFetcher.get_adr_history()
    assert rows == [{"date": "2026-07-01", "adr_usd": 100, "usdtwd_rate": 30},
                    {"date": "2026-07-03", "adr_usd": 105, "usdtwd_rate": 33}]
    assert provider.MacroDataFetcher.get_adr_history(days=1) == rows[-1:]
    monkeypatch.setattr(provider, "_offline", lambda: True)
    assert provider.MacroDataFetcher.get_adr_history() == rows
    assert not provider.MacroDataFetcher.get_live_adr_and_fx()
    monkeypatch.setattr(provider, "FROZEN_DEMO", True)
    assert provider.MacroDataFetcher.get_adr_history() == []
    assert calls == ["TSM", "TWD=X"]


@pytest.mark.parametrize("key,value", [
    ("currency", "EUR"), ("symbol", "USDJPY=X"), ("exchangeTimezoneName", "UTC"), ("instrumentType", "EQUITY"),
])
def test_not_a_dollar_to_twd_quote(data, key, value):
    data[0]["TWD=X"]["meta"][key] = value
    assert provider.MacroDataFetcher.get_adr_history() == []
    assert provider.MacroDataFetcher.get_live_adr_and_fx() == {}
    assert not provider.SESSION_FILE.exists() and not provider.CACHE_FILE.exists()


@pytest.mark.parametrize("case", ["duplicate", "negative", "nan", "mismatch", "clipped", "future"])
def test_partial_refresh_does_not_replace_session_cache(data, case):
    assert provider.MacroDataFetcher.get_adr_history()
    baseline = provider.SESSION_FILE.read_bytes()
    values = data[0]["TSM"]
    closes = values["indicators"]["quote"][0]["close"]
    if case == "duplicate":
        values["timestamp"][1] = values["timestamp"][0]
    elif case == "negative":
        closes[0] = -1
    elif case == "nan":
        closes[0] = float("nan")
    elif case == "clipped":
        closes[2] = None
    elif case == "future":
        values["timestamp"][-1] += 86400
    else:
        closes.pop()
    assert not provider.MacroDataFetcher.get_adr_history(force_refresh=True)
    assert provider.SESSION_FILE.read_bytes() == baseline


@pytest.mark.parametrize("case", ["absent", "nonfinite", "stale", "asynchronous", "future"])
def test_recent_pair_requires_two_valid_timestamps_from_one_pull(data, case):
    values, calls = data
    get = provider.MacroDataFetcher.get_live_adr_and_fx
    pair = get()
    assert pair["tsm_adr_usd"] == 106 and pair["usdtwd_rate"] == 34
    assert get() == pair and len(calls) == 2
    before = provider.CACHE_FILE.read_bytes()
    values["TSM"]["meta"]["regularMarketPrice"] = 107
    meta = values["TWD=X"]["meta"]
    if case == "absent":
        meta.pop("regularMarketPrice")
    elif case == "nonfinite":
        meta["regularMarketPrice"] = float("inf")
    else:
        meta["regularMarketTime"] += {"stale": -90000, "asynchronous": -7 * 3600, "future": 120}[case]
    assert get(force_refresh=True) == {}
    assert provider.CACHE_FILE.read_bytes() == before


@pytest.fixture
def history(monkeypatch, tmp_path):
    start = date(2025, 8, 1)
    dates = [start + timedelta(days=i) for i in range(120)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    tw = (days, [1000.0] * len(days))
    bars = [{"date": d, "adr_usd": 160, "usdtwd_rate": 30 + (i % 4)} for i, d in enumerate(days)]
    monkeypatch.setattr(provider, "DATA_DIR", tmp_path)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", staticmethod(
        lambda code, days: tw if code == "2330" else None))
    monkeypatch.setattr(provider.MacroDataFetcher, "get_adr_history", staticmethod(lambda days: bars))
    monkeypatch.setattr(provider.MacroDataFetcher, "get_live_adr_and_fx", staticmethod(
        lambda: pytest.fail("A spot FX rate cannot replace the historical FX series")))
    return Engine(str(tmp_path / "absent.db")), tw, bars


def test_a_future_jump_cannot_change_history_or_enter_its_own_baseline(history):
    engine, tw, bars = history
    initial = engine.get_adr_history(250)
    assert len(initial) == len(bars)
    assert initial[0]["premium_pct"] == -4 and initial[1]["premium_pct"] == -0.8
    assert initial[9]["z_score"] is None and initial[9]["sample_size"] == 9
    assert initial[10]["z_score"] is not None
    assert initial[-1]["sample_size"] == 60
    bars[-1]["adr_usd"] = 200
    revised = engine.get_adr_history(250)
    assert revised[:-1] == initial[:-1]
    assert engine.get_adr_history(10) == revised[-10:]
    assert engine.get_adr_history(1)[0]["mean"] == initial[-1]["mean"]
    assert revised[-1]["z_score"] > initial[-1]["z_score"]
    report = engine.get_full_macro_profile()
    assert report["adr_parity"]["z_score"] == revised[-1]["z_score"]
    assert report["adr_parity"]["baseline_end"] == revised[-2]["date"]
    assert report["adr_parity"]["status"] == "DAILY_CLOSES"
    assert report["composite_sentiment_score"] is None
    assert report["txf_basis"]["raw_basis"] is None


def test_misaligned_duplicate_or_constant_sample_withholds_statistics(history):
    engine, tw, bars = history
    tw[1].pop()
    assert engine.get_adr_history() == []
    tw[1].append(1000)
    bars[-1]["date"] = bars[-2]["date"]
    assert engine.get_adr_history() == []
    bars.pop()
    for row in bars:
        row["usdtwd_rate"] = 30
    latest = engine.get_adr_history()[-1]
    assert latest["std"] is latest["z_score"] is latest["mean"] is None
    assert not Engine.calculate_adr_parity(1000, 200, 30, historical_premiums=[-4.0]*60).baseline_available
    assert Engine.calculate_adr_parity(1000, 200, 30, historical_premiums=[1.0, float("inf")]*6).z_score is None


@pytest.mark.parametrize("value", [0, True, -2, float("nan"), float("inf")])
def test_overspecified_invalid_user_prices_are_not_substituted(value, monkeypatch):
    monkeypatch.setattr(provider.MacroDataFetcher, "get_live_adr_and_fx",
                        lambda: pytest.fail("no substitutions for bad input"))
    for name in ("tsmc_tw_price", "tsm_adr_usd", "usdtwd_rate", "adr_ratio"):
        prices = dict(tsmc_tw_price=1000, tsm_adr_usd=155, usdtwd_rate=32)
        prices[name] = value
        with pytest.raises(ValueError):
            Engine.calculate_adr_parity(**prices)
    with pytest.raises(ValueError):
        Engine.calculate_txf_basis(12000, value)
    with pytest.raises(ValueError):
        Engine().get_full_macro_profile(futures_price=value)


@pytest.mark.parametrize("day,at,expected", [
    ("20261221", "19:30:00", True), ("20261222", "04:59:00", True), ("20261222", "11:00:00", False),
    ("20261221", "01:00:00", False), ("20261215", "18:00:01", False), ("", "", False),
])
def test_night_is_matched_to_its_preceding_spot_session(day, at, expected):
    assert taifex_fetcher.matching_night_session("2026-12-21", {"close_time": at, "close_date": day}) is expected


def test_night_without_same_contract_reference_cannot_produce_a_spread(monkeypatch):
    engine = NightSessionArbitrageEngine()
    with pytest.raises(ValueError):
        engine.compute_arbitrage(1000, 165, 20000, 32)
    with pytest.raises(ValueError):
        engine.compute_arbitrage(1000, 165, 20000, 32, base_tx_ref_price=20000, structural_premium=-1)
    monkeypatch.setattr(DataProvider, "get_kline", staticmethod(
        lambda *a, **k: SimpleNamespace(dates=["2026-12-21"], closes=[1000])))
    service = arb.TerminalArbitrageService.compute_night_tx_arbitrage
    monkeypatch.setattr(taifex_fetcher, "get_tx_night_session", lambda: {
        "status": "OK", "close": 20010, "reference_price": 20000,
        "close_time": "19:00:00", "close_date": "20261217",
    })
    assert service(tsm_adr=165, fx=32)["reason"] == "UNMATCHED_NIGHT_SESSION"
    scenario = service(tsm_adr=165, fx=32, night_tx=20010, reference_tx=20000, nasdaq_pct=0)
    assert scenario["basis"] == "SCENARIO" and scenario["stock_date"] == "2026-12-21"
    assert scenario["assumptions"]["structural_premium_pct"] == {"source": "scenario_default", "value": 8.0}


def test_blank_workstation_never_phones_home_or_creates_its_own_quotes(tmp_path, monkeypatch):
    import core.macro_arbitrage as macro
    from app import app
    monkeypatch.setattr(macro, "DATA_DIR", tmp_path)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", staticmethod(lambda *a, **kw: None))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: pytest.fail("network in offline mode"))
    monkeypatch.setattr("requests.get", lambda *a, **kw: pytest.fail("network in offline mode"))
    client = TestClient(app)
    pre = "/api/terminal/"
    for path in ["macro_arbitrage", "adr_parity_history", "arbitrage/night_tx"]:
        r = client.get(pre + path)
        assert r.status_code == 200, r.text
        reply = r.json()
        assert reply["status"] == "DATA_UNAVAILABLE"
        assert not reply.get("history") and not reply.get("arbitrage")
    assert client.get(pre + "adr_parity_history?days=-1").status_code == 422
    assert client.get(pre + "macro_arbitrage?tsm_adr_usd=1").status_code == 422
    assert client.get(pre + "macro_arbitrage?usdtwd_rate=nan").status_code == 422
    assert client.get(pre + "arbitrage/night_tx?structural_premium_pct=-100").status_code == 422
    assert not list(tmp_path.iterdir())
    request = dict(tsmc_tw_price=1000, tsm_adr_usd=175, usdtwd_rate=32, spot_price=20000, futures_price=20111)
    response = client.get(pre + "macro_arbitrage", params=request).json()
    assert response["status"] == "success" and response["adr_parity"]["status"] == "SCENARIO"
    assert response["adr_parity"]["premium_pct"] == 12
    assert response["adr_parity"]["z_score"] is None
    assert response["txf_basis"]["raw_basis"] == 111
    assert response["txf_basis"]["annualized_yield_pct"] is None


def test_manual_night_model_requires_explicit_assumptions_and_no_data_reads(monkeypatch):
    from app import app
    monkeypatch.setattr(arb, "FROZEN_DEMO", True)
    monkeypatch.setattr(provider.MacroDataFetcher, "get_live_adr_and_fx", lambda: pytest.fail("network"))
    monkeypatch.setattr(DataProvider, "get_kline", lambda *a, **kw: pytest.fail("unrequested price"))
    client = TestClient(app)
    url = "/api/terminal/arbitrage/night_tx"
    params = dict(tsmc_close_twd=1000, tsm_adr=165, fx=32, night_tx=20010, reference_tx=20000, nasdaq_pct=0)
    assert client.get(url, params=params).json()["status"] == "DATA_UNAVAILABLE"
    data = client.get(url, params={**params, "structural_premium_pct": 5.6}).json()
    assert data["stock_source"] == data["adr_source"] == data["reference_tx_source"] == "caller"
    assert data["assumptions"]["structural_premium_pct"] == {"value": 5.6, "source": "caller"}
    assert data["arbitrage"]["implied_tsmc_twd"] == 1000
    assert data["arbitrage"]["synthetic_tx_fair"] == 20000
    assert data["arbitrage"]["basis_spread_pts"] == 10


def test_sync_reports_only_persisted_pairs_and_never_calls_stale_days_a_refresh(data, monkeypatch, capsys):
    from main import cmd_sync
    monkeypatch.setattr(DataProvider, "get_cached_close_series", staticmethod(
        lambda code, days: (["2026-07-03"], [700])))
    args = SimpleNamespace(type="adr", date=None, codes=None, limit=None)
    cmd_sync(args)
    msg = capsys.readouterr().out
    assert "2026-07-03" in msg and "-1.00%" in msg
    original = provider.SESSION_FILE.read_bytes()

    def blocked(*a, **kw):
        raise PermissionError("read-only cache")

    monkeypatch.setattr(provider, "atomic_write", blocked)
    with pytest.raises(SystemExit) as error:
        cmd_sync(args)
    assert error.value.code == 1 and provider.SESSION_FILE.read_bytes() == original
    monkeypatch.setattr(provider, "_offline", lambda: True)
    with pytest.raises(SystemExit) as error:
        cmd_sync(args)
    assert error.value.code == 1
    args.date = "2026-07-03"
    with pytest.raises(SystemExit) as error:
        cmd_sync(args)
    assert error.value.code == 2

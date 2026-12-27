"""A local import must supply one dated series to the chart, overview and benchmark."""
import json

import pandas as pd
import pytest

from api.routers import market, signals
from core import data_loader as prices, data_provider, realtime_twse
from core.trading_calendar import get_trading_days


@pytest.fixture
def cache(tmp_path, monkeypatch):
    from api.services import report_health_service
    from core import paths

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected external data request")

    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "daily"
    directory.mkdir()
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(data_provider, "TW_CACHE_DIR", str(directory))
    monkeypatch.setattr(prices, "PRICE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(prices, "_in_memory_cache", {})
    monkeypatch.setattr(prices.get_twse_stock_list, "_cache", None, raising=False)
    monkeypatch.setattr(prices, "_fetch_stock_list_twse", forbidden)
    monkeypatch.setattr(prices, "_fetch_price_range", forbidden)
    monkeypatch.setattr(realtime_twse.requests, "get", forbidden)
    monkeypatch.setattr("tools.fetch_taiex_cache.fetch_taiex_history", forbidden)
    monkeypatch.setattr(signals, "PRICE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(signals, "_performance_cache", None)
    monkeypatch.setattr(signals, "_performance_cache_mtime", None)
    monkeypatch.setattr(paths, "STRATEGY_DB_PATH", tmp_path / "empty.db")
    monkeypatch.setattr(signals, "db_query", lambda *a, **kw: [])
    monkeypatch.setattr(report_health_service, "build_report_health", dict)
    return directory


def daily(n, symbol="TAIEX"):
    dates = [d.isoformat() for d in get_trading_days("2025-09-01", "2026-05-22")][-n:]
    closes = list(range(20000, 20000 + n))
    data = {
        "n": n, "dates": dates, "o": closes[:], "c": closes[:],
        "l": [x - 1 for x in closes], "h": [x + 1 for x in closes],
        "v": [7000000100 + i for i in range(n)],
    }
    if symbol == "TAIEX":
        data.update(sym="^TWII", twse_volume_basis="FMTQIK_MARKET_SHARES", twse_sessions=dates[:])
    else:
        data.update(sym=symbol, board="." + symbol.split(".")[1], price_basis="raw",
                    volume_unit="shares", volume_basis="exchange")
    return data


def publish(cache, data, filename="TWII_index.json"):
    incoming = cache / "next.json"
    incoming.write_text(json.dumps(data))
    target = cache / filename
    incoming.replace(target)
    return target


def test_blank_workspace_never_makes_implicit_network_requests(cache):
    assert realtime_twse.get_realtime_index() is None
    assert realtime_twse.get_realtime_tpex() is None
    assert prices.get_twse_stock_list() == ({}, {})
    assert prices.get_price_cached("2330") is None
    response = signals.get_performance()
    assert response["status"] == "unavailable"
    assert "quantos sync --type index" in response["remedy"]
    assert str(cache.parent) not in json.dumps(response)
    overview = market._compute_overview()["data"]
    assert overview["regime"]["regime"] == "未知 (UNKNOWN)"
    assert overview["regime_sessions"] == 0
    assert overview["exposure"] is overview["twse_close"] is None
    assert overview["twse_reason"] == "OFFLINE"


@pytest.mark.parametrize("n", [1, 18, 59, 60, 121])
def test_same_closes_with_no_simulated_account_returns(cache, n):
    data = daily(n)
    publish(cache, data)
    overview = market._compute_overview()["data"]
    assert overview["twse_date"] == overview["regime_date"] == data["dates"][-1]
    assert overview["twse_close"] == data["c"][-1]
    assert overview["twse_source"] == "TAIEX_CLOSE"
    assert overview["regime_sessions"] == n
    assert overview["regime"]["regime"] == ("bull" if n >= 60 else "未知 (UNKNOWN)")
    assert overview["exposure"] == (100 if n >= 60 else None)
    assert overview["volume_billion"] == "N/A"
    assert overview["twse_change"] is None
    out = signals.get_performance()["data"]
    assert out["basis"] == "benchmark_only" and out["metrics"]["total_return"] is None
    assert [p["benchmark_close"] for p in out["equity_curve"]] == data["c"][-120:]
    assert all(p["strategy"] is None for p in out["equity_curve"])
    assert not (cache.parent / "TAIEX.csv").exists()


def test_same_process_rereads_atomic_replacement_and_removal(cache):
    data = daily(60)
    publish(cache, data)
    assert prices.get_price_cached("TAIEX").close.iloc[-1] == 20059
    assert signals.get_performance()["data"]["equity_curve"][-1]["benchmark_close"] == 20059
    data["c"][-1] = 20058
    path = publish(cache, data)
    assert prices.get_price_cached("TAIEX").close.iloc[-1] == 20058
    assert signals.get_performance()["data"]["equity_curve"][-1]["benchmark_close"] == 20058
    path.unlink()
    assert prices.get_price_cached("TAIEX") is None
    assert signals.get_performance()["status"] == "unavailable"


def test_legacy_rows_cannot_borrow_exchange_provenance(cache):
    data = daily(60)
    data["twse_sessions"] = data["dates"][1:]
    publish(cache, data)
    assert len(prices.get_price_cached("TAIEX")) == 59
    assert market._compute_overview()["data"]["exposure"] is None
    result = signals.get_performance()["data"]
    assert result["equity_curve"][0]["date"] == data["dates"][1]


@pytest.mark.parametrize("update", [
    {"sym": "^TWOII"}, {"board": ".TWO"}, {"twse_sessions": None},
    {"twse_sessions": ["2024-02-29"]}, {"twse_volume_basis": "TWD"},
    {"v": [1, 1]}, {"v": [1, 0, 1]}, {"o": [20000, 100, 20002]}, {"n": 2},
    {"dates": ["2026-05-21"] * 3}, {"raw_c": [1, 2, 3]}, {"adjusted": True},
    {"twse_sessions": ["2026-05-20", "2026-05-22"]},
])
def test_misaligned_or_unverified_index_is_unavailable(cache, update):
    publish(cache, {**daily(3), **update})
    assert prices.get_price_cached("TAIEX") is None
    assert signals.get_performance()["status"] == "unavailable"


def test_exchange_etf_is_identified_as_proxy_only(cache):
    publish(cache, daily(62, "0050.TW"), "0050_TW.json")
    ov = market._compute_overview()["data"]
    assert ov["regime_symbol"] == "0050" and ov["exposure"] == 100
    assert ov["twse_close"] is ov["twse_date"] is None
    assert signals.get_performance()["status"] == "unavailable"


def test_offline_otc_uses_the_registered_board_and_share_units(cache):
    payload = daily(4, "6488.TWO")
    publish(cache, payload, "6488_TWO.json")
    names, _ = prices.get_twse_stock_list()
    assert "6488" in names and names["6488"] != "6488"
    frame = prices.get_price_cached("6488")
    assert frame["volume"].tolist() == payload["v"]
    assert frame["Trading_Volume"].tolist() == payload["v"]
    assert frame["max"].tolist() == payload["h"] and frame["min"].tolist() == payload["l"]
    for update in ({"volume_unit": "lots"}, {"sym": "6488.TW"}, {"adjusted": True},
                   {"board": ".TW"}, {"volume_basis": None}, {"price_basis": "post_split_units"}):
        publish(cache, {**payload, **update}, "6488_TWO.json")
        assert prices.get_price_cached("6488") is None


def test_demo_does_not_resolve_external_working_data(cache, monkeypatch):
    publish(cache, daily(60))
    monkeypatch.setattr("core.paths.FROZEN_DEMO", True)
    monkeypatch.setattr(signals, "FROZEN_DEMO", True)
    assert prices.read_exchange_history("TAIEX") is None
    assert signals.get_performance()["status"] == "unavailable"


def test_choose_one_whole_series_and_observe_csv_updates(cache):
    data = daily(60)
    publish(cache, data)
    csv = cache.parent / "TAIEX.csv"
    csv.write_text("date,close\n2026-05-22,1\n")
    assert prices.get_price_cached("TAIEX")["close"].tolist() == data["c"]
    assert signals.get_performance()["data"]["equity_curve"][-1]["benchmark_close"] == data["c"][-1]
    csv.write_text("date,close\n2026-05-25,2\n")
    assert prices.get_price_cached("TAIEX")["close"].tolist() == [2]
    assert signals.get_performance()["data"]["equity_curve"][-1]["benchmark_close"] == 2


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, 0, None])
def test_invalid_legacy_close_cannot_produce_a_regime(cache, bad, monkeypatch):
    payload = daily(80)
    frame = pd.DataFrame({"date": payload["dates"], "close": pd.Series(payload["c"], dtype="float64")})
    frame.loc[15, "close"] = bad
    monkeypatch.setattr(prices, "get_price_cached", lambda *a, **kw: frame)
    result = market._compute_overview()["data"]
    assert result["exposure"] is None and result["twse_close"] is None


def test_overview_does_not_pin_a_missing_or_superseded_close_for_fifteen_seconds(cache, monkeypatch):
    monkeypatch.setattr(market, "_OVERVIEW_CACHE", {"data": None, "ts": 0})
    assert market._read_or_compute_overview()["data"]["twse_close"] is None
    target = publish(cache, daily(60))
    assert market._read_or_compute_overview()["data"]["twse_close"] == 20059
    publish(cache, daily(61))
    assert market._read_or_compute_overview()["data"]["twse_close"] == 20060
    target.unlink()
    assert market._read_or_compute_overview()["data"]["twse_close"] is None


def test_partial_market_database_has_no_quotes_or_futures(cache, monkeypatch, caplog):
    from core.db_helper import db_session
    from core.macro_arbitrage import MacroArbitrageEngine

    monkeypatch.setattr(data_provider, "DATA_DIR", str(cache))
    monkeypatch.setattr(data_provider.DataProvider, "_load_cached_kline", lambda *a: (None, ""))
    db = cache / "institutional.db"
    with db_session(str(db)) as con:
        con.execute("CREATE TABLE institutional_daily(symbol text)")
    report = MacroArbitrageEngine(str(db)).get_institutional_futures_flow()
    assert report["source"] == "UNAVAILABLE" and report["foreign_tx_net_oi"] is None
    assert data_provider.DataProvider.get_cached_close_series("2330") is None
    assert "DB_QUERY_FAILED" not in caplog.text
    with db_session(str(db)) as con:
        con.execute("CREATE TABLE daily_quotes(bad_schema int)")
    assert data_provider.DataProvider.get_cached_close_series("2330") is None
    assert "DB_QUERY_FAILED" in caplog.text


def test_health_samples_real_sessions_and_skips_unrecognized_or_mislabelled_files(cache):
    from api.services.local_history import imported_securities

    assert imported_securities() == {"items": [], "partial": False, "checked": 0, "rejected": 0}
    publish(cache, daily(59, "2330.TW"), "2330_TW.json")
    publish(cache, daily(2, "6488.TWO"), "6488_TWO.json")
    publish(cache, daily(20, "0050.TWO"), "0050_TW.json")
    publish(cache, daily(60))
    publish(cache, daily(2, "00687C.TW"), "00687C_TW.json")
    listing = imported_securities()
    assert listing["checked"] == 4 and listing["rejected"] == 2 and not listing["partial"]
    a, b = listing["items"]
    assert (a["code"], a["sessions"], a["market"]) == ("2330", 59, "TWSE")
    assert a["closes"] == list(range(20035, 20059))
    assert (b["code"], b["sessions"], b["market"]) == ("6488", 2, "TPEx")
    assert str(cache) not in json.dumps(listing)


def test_health_sample_is_bounded_and_keeps_quickstart_pair_first(cache):
    from api.services.local_history import imported_securities

    for symbol in ("2330", "0050", "2303", "2603", "2317", "2454"):
        publish(cache, daily(30, symbol + ".TW"), symbol + "_TW.json")
    sample = imported_securities()
    assert sample["partial"] and sample["checked"] == 4
    assert [r["code"] for r in sample["items"][:2]] == ["2330", "0050"]


def test_scan_uses_imported_quotes_without_csv_and_ignores_an_online_symbol_cache(cache, monkeypatch):
    from taiwan_strategy.universe.filters import get_liquid_universe

    # The explicit offline option must work independently of environment flags.
    monkeypatch.delenv("QUANTOS_OFFLINE")
    monkeypatch.setattr(prices.get_twse_stock_list, "_cache", ({"9999": "Online"}, {}))
    payload = daily(61, "6488.TWO")
    payload.update(o=[501] * 61, l=[499] * 61, h=[502] * 61, c=[500] * 61, v=[510_000] * 61)
    file = publish(cache, payload, "6488_TWO.json")
    names, _ = prices.get_twse_stock_list(offline=True)
    assert set(names) == {"6488"}
    symbols = ["6488", "6488", "../6488", "9999"]

    def universe(day, folder=None):
        return get_liquid_universe(symbols, price_cache_dir=folder, as_of_date=day)

    assert not list(cache.parent.glob("*.csv"))
    assert universe(payload["dates"][-3]) == []  # Only 59 bars available on that date.
    assert universe(payload["dates"][-2]) == ["6488"]
    assert universe(payload["dates"][-1], cache / "other") == []
    payload["v"][-1] = 100_000  # Last 20-day average falls below 500k.
    publish(cache, payload, file.name)
    assert universe(payload["dates"][-1]) == []
    assert universe(payload["dates"][-2]) == ["6488"]
    file.rename(cache / "old")
    assert universe(payload["dates"][-2]) == []
    assert prices.get_twse_stock_list(offline=True) == ({}, {})


def test_isolated_csv_uses_complete_window_and_current_close(cache):
    from taiwan_strategy.universe.filters import get_liquid_universe

    folder = cache / "study"
    folder.mkdir()
    dates = daily(61)["dates"]
    frame = pd.DataFrame({"date": dates, "volume": [800_000.] * 61, "close": [51.] * 61})

    def universe(data, day=dates[-1]):
        data.to_csv(folder / "2603.csv", index=False)
        return get_liquid_universe(["2603"], price_cache_dir=folder, as_of_date=day)

    assert universe(frame.iloc[::-1]) == ["2603"]
    assert universe(frame.iloc[:-1]) == []
    assert universe(frame.drop(columns="date")) == []
    assert universe(pd.concat([frame, frame.iloc[-1:]])) == []
    assert universe(frame.assign(close=frame.close.mask(frame.index == 60))) == []
    assert universe(frame.assign(volume=frame.volume.mask(frame.index == 48))) == []
    assert universe(frame.assign(volume=frame.volume.mask(frame.index == 60, float("inf")))) == []
    assert universe(frame.assign(volume=frame.volume.mask(frame.index == 60, -1))) == []
    assert universe(frame.assign(close=frame.close.mask(frame.index == 60)), dates[-2]) == ["2603"]

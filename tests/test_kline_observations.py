"""Regression checks for the public provider and its optional columnar cache."""
from __future__ import annotations

import json
from datetime import date

import pytest

from core import data_provider as dp, data_router as dr, lakehouse_manager as lh
from core.data_provider import DataProvider as P

DAYS = [f"2026-09-{d:02d}" for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15, 16)]


def bars(price=100, n=12, **meta):
    return {"dates": DAYS[:n], "o": [price] * n, "h": [price + 1] * n,
            "l": [price - 1] * n, "c": [price] * n, "v": [101] * n, **meta}


def cache(data, stem="2330_TW"):
    path = lh.TW_CACHE_DIR / (stem + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "O'Brien"
    for name in ("BARS", "INST", "REGULATORY", "OPTIONS"):
        monkeypatch.setattr(lh, name + "_PARQUET_PATH", root / (name + ".parquet"))
    monkeypatch.setattr(dp, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(lh, "TW_CACHE_DIR", tmp_path / "data/tw_cache")
    monkeypatch.setattr(dp, "TW_CACHE_DIR", str(lh.TW_CACHE_DIR))
    monkeypatch.setattr(dp, "FROZEN_DEMO", False)
    monkeypatch.setattr(dr, "FROZEN_DEMO", False)
    monkeypatch.setattr(P, "_memory_cache", {})
    monkeypatch.setattr(P, "_refresh_attempted", {})
    monkeypatch.setattr(P, "_name_map_cache", {})
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(dr, "_expected_latest_tw_bar_day", lambda: date.fromisoformat(DAYS[-1]))
    monkeypatch.setattr(lh.LakehouseManager, "_instance", None)
    monkeypatch.setattr(dr.DataRouter, "get_ohlcv", lambda *a, **k: pytest.fail("offline network fallback"))
    yield
    if lh.LakehouseManager._instance is not None:
        lh.LakehouseManager._instance.close()


@pytest.fixture
def lake():
    pytest.importorskip("polars")
    pytest.importorskip("duckdb")
    return lh.LakehouseManager.get_instance()


def test_explicit_venue_survives_indexing_and_cache_miss(lake):
    a = cache(bars())
    b = cache(bars(281, 11, volume_basis="exchange"), "2330_TWO")
    assert lake.sync_bars_from_cache() == 23
    a.unlink()
    b.unlink()
    assert lake.get_kline("2330")["c"] == [100] * 12
    assert lake.get_kline("2330.TWO", 1)["c"] == [281]
    assert P.get_cached_close_series("2330.two", 1) == ([DAYS[-2]], [281])
    assert P.get_kline("2330.TW", 1).latest_close == 100
    P._name_map_cache["2330"] = {"board": ".TWO"}
    assert P.get_kline("2330.TW", 1) is None
    assert P.get_cached_close_series("2330.TW", 1) is None
    assert P.get_cached_close_series("2330", 1) == ([DAYS[-2]], [281])
    k = P.get_kline("2330", 12)
    assert (k.board, k.latest_close, k.is_stale, k.volume_basis) == (".TWO", 281, True, "exchange")
    assert P.get_latest_market_date() == DAYS[-1]
    assert len(lake.get_cross_sectional_bars(DAYS[-2])) == 2
    assert lake.get_cross_sectional_bars()[0]["close"] == 100
    assert lake.get_cross_sectional_bars("") == []


@pytest.mark.parametrize("n", [1, 5, 10, 12])
def test_no_filled_close_and_no_mutable_cache_alias(n):
    sample = bars()
    sample["c"][4] = None
    cache(sample)
    first = P.get_kline("2330", days=n)
    assert first.latest_close == first.closes[-1] == 100
    assert first.excluded_rows == 1 and DAYS[4] not in first.dates
    assert len(first.closes) == min(n, 11)
    first.closes[-1] = 11111
    first.to_dict()["dates"].clear()
    first.raw_closes.clear()
    again = P.get_kline("2330", days=n)
    assert again.closes[-1] == again.raw_closes[-1] == 100
    assert again.dates[-1] == DAYS[-1]
    assert P.get_raw_kline_dict("2330", n)["c"][-1] == 100


@pytest.mark.parametrize("bad", [
    {"o": [0] * 12}, {"h": [None] * 12}, {"v": [None] * 12}, {"l": [150] * 12},
    {"c": [100] * 11}, {"board": ".TWO"}, {"code": "2603"}, {"volume_unit": "lots"},
    {"price_basis": "adjusted"}, {"adjusted": True}, {"raw_c": [105] * 12},
    {"dates": [DAYS[0]] * 12}, {"dates": DAYS[::-1]}, {"v": [True] * 12}, {"excluded_rows": -1},
])
def test_ambiguous_or_untraded_records_do_not_supply_a_price(bad):
    cache(bars(**bad))
    assert P.get_kline("2330", 1) is None
    assert P.get_cached_close_series("2330.TW", 1) is None


@pytest.mark.parametrize("symbol,days", [
    ("../2330", 1), ("2330.TW.", 1), ("2330", 0), ("2330", True), ("2330", 3.5), (None, 1),
])
def test_invalid_request_rejected_before_io(symbol, days, monkeypatch):
    monkeypatch.setattr(P, "_load_cached_kline", lambda *a: pytest.fail("bad request"))
    assert P.get_kline(symbol, days) is None
    assert P.get_cached_close_series(symbol, days) is None


def test_incomplete_rows_are_excluded_before_dates_and_limits(lake):
    sample = bars()
    sample["v"][-1] = 0
    sample["c"][-2] = None
    path = cache(sample)
    assert lake.sync_bars_from_cache() == 10
    assert P.get_latest_market_date() == DAYS[-3]
    assert P.get_kline("2330", 10).excluded_rows == 2
    assert P.get_cached_close_series("2330", 1)[0] == [DAYS[-3]]
    path.unlink()
    assert lake.get_kline("2330", 1)["dates"] == [DAYS[-3]]
    assert lake.get_status()["bars_count"] == 10
    assert lake.get_cross_sectional_bars()[0]["date"] == DAYS[-3]


def test_ignore_bad_or_future_files_and_stale_benchmark_when_computing_latest():
    cache(bars(n=10))
    cache(bars(dates=DAYS[:-1] + ["2099-11-24"]), "0050_TW")
    cache(bars(dates=DAYS[:-1] + ["garbage"]), "2454_TW")
    cache(bars(n=11), "6488_TWO")
    assert P.get_latest_market_date() == DAYS[-2]
    cache(bars(), "2603_TW")
    P._memory_cache.clear()
    assert P.get_latest_market_date() == DAYS[-1]


def test_choose_latest_traded_session_before_history_length(lake):
    cache(bars(n=11, price=201), "2330_TWO")
    old = bars()
    old["v"][-2:] = [0, 0]
    cache(old)
    assert lake.sync_bars_from_cache() == 21
    assert lake.get_kline("2330")["board"] == ".TWO"
    assert P.get_kline("2330").latest_close == 201
    cache(bars(price=119))
    assert P.get_kline("2330", 1).latest_close == 119
    assert P.get_kline("2330.TWO", 1).latest_close == 201


def test_index_zero_volume_does_not_turn_into_equity_liquidity(lake):
    cache(bars(v=[0] * 12), "TWII_index")
    cache(bars(v=[0] * 12))
    assert lake.sync_bars_from_cache() == 12
    assert P.get_kline("^TWII").volumes == [0] * 12
    assert P.get_kline("2330", 1) is None
    assert P.get_cached_close_series("TWII", 1)[1] == [100]


def test_frozen_split_basis_does_not_leak_into_an_unadjusted_index(lake, tmp_path, monkeypatch):
    from scripts.seed_demo_snapshot import stage_inputs
    stage_inputs(tmp_path, bars_only=True)
    assert P.get_kline("0052") is None
    monkeypatch.setattr(dp, "FROZEN_DEMO", True)
    sample = json.loads((lh.TW_CACHE_DIR / "0052_TW.json").read_text())
    k = P.get_kline("0052", 999)
    assert k.price_basis == "post_split_units" and k.volume_basis == "archived_provider"
    assert k.closes == sample["c"] and k.raw_closes == k.closes
    assert lake.sync_bars_from_cache() > 0
    assert lake.get_kline("0052") is None
    assert lake.get_kline("2330")["volume_basis"] == "archived_provider"
    monkeypatch.setattr(dp, "FROZEN_DEMO", False)
    assert P.get_kline("0052", 999) is None


def test_legacy_parquet_cannot_bypass_validation(lake):
    def row(day, **kwargs):
        return {"date": day, "code": "2330", "board": ".TW", "open": 100, "high": 101,
                "low": 99, "close": 100.0, "volume": 1000.0, **kwargs}

    records = [
        row(DAYS[0]), row(DAYS[1], close=None), row(DAYS[2], close=105.0),
        row(DAYS[3], volume=-20), row(DAYS[4], volume=3.5), row(DAYS[5], close=float("inf")),
        row(DAYS[6], close=float("nan")), row("9999-22-55"), row("20260915"),
        row(DAYS[7], code="2454"), row(DAYS[7], code="2454"), row(DAYS[8], code="2454"),
    ]
    lh.BARS_PARQUET_PATH.parent.mkdir()
    lh.pl.DataFrame(records).write_parquet(lh.BARS_PARQUET_PATH)
    lh.OPTIONS_PARQUET_PATH.write_bytes(b"partial")
    lake.refresh_views()
    assert lake.is_healthy() and not lake.is_options_ready()
    assert lake.get_kline("2330", days=1)["dates"] == [DAYS[0]]
    assert lake.get_kline("2454") is None
    assert not lake.get_cross_sectional_bars(DAYS[8])
    assert lake.get_cross_sectional_bars() == [records[0]]
    assert lake.get_status()["bars_count"] == 1
    assert lake.get_kline("2330", days=True) is None
    assert lake.get_kline("2330.TWO.invalid") is None
    lake.close()
    lake.close()
    assert not lake.is_healthy() and lake.get_kline("2330") is None
    lake.refresh_views()
    assert lake.is_healthy()


def test_rebuild_failure_never_replaces_the_last_good_generation(lake, monkeypatch):
    assert lake.sync_bars_from_cache() == 0
    cache(bars())
    assert lake.sync_bars_from_cache() == 12
    old = lh.BARS_PARQUET_PATH.read_bytes()
    dup = cache(bars(), "2330")
    with pytest.raises(ValueError, match="DUPLICATE_DAILY_BARS"):
        lake.sync_bars_from_cache()
    assert lh.BARS_PARQUET_PATH.read_bytes() == old
    dup.unlink()

    def out_of_space(*args):
        raise OSError("disk full")

    monkeypatch.setattr(lh.os, "replace", out_of_space)
    with pytest.raises(OSError, match="disk full"):
        lake.sync_bars_from_cache()
    assert lh.BARS_PARQUET_PATH.read_bytes() == old
    assert not list(lh.BARS_PARQUET_PATH.parent.glob("*.tmp.parquet"))


def test_bad_schema_or_unavailable_catalog_does_not_interrupt_json(tmp_path, monkeypatch, lake):
    cache(bars())
    lh.BARS_PARQUET_PATH.parent.mkdir()
    lh.pl.DataFrame({"other": ["a"]}).write_parquet(lh.BARS_PARQUET_PATH)
    lake.refresh_views()
    assert not lake.is_healthy()
    assert P.get_cached_close_series("2330", 1)[1] == [100]

    def no_catalog(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(lh.duckdb, "connect", no_catalog)
    lake.refresh_views()
    assert P.get_kline("2330", 1).latest_close == 100


def test_settlement_applies_to_provider_and_legacy_lake(lake, monkeypatch):
    from datetime import datetime
    from core import forming_bar_fix as forming

    cache(bars())
    assert lake.sync_bars_from_cache() == 12
    monkeypatch.setattr(forming, "market_now", lambda: datetime(2026, 9, 15, 13, 59))
    monkeypatch.setattr(dr, "_expected_latest_tw_bar_day", forming.settled_session)
    assert lake.get_kline("2330", 1)["dates"] == [DAYS[-3]]
    assert lake.get_cross_sectional_bars(DAYS[-2]) == []
    assert lake.get_cross_sectional_bars()[0]["date"] == DAYS[-3]
    assert P.get_cached_close_series("2330", 1)[0] == [DAYS[-3]]
    assert P.get_kline("2330", 1).latest_date == DAYS[-3]
    monkeypatch.setattr(forming, "market_now", lambda: datetime(2026, 9, 15, 14))
    assert P.get_kline("2330", 1).latest_date == DAYS[-2]
    assert lake.get_kline("2330", 1)["dates"] == [DAYS[-2]]


def test_refresh_after_import_does_not_wait_for_provider_ttl():
    path = cache(bars(115))
    assert P.get_kline("2330").latest_close == 115
    incoming = cache(bars(123), "next")
    incoming.replace(path)
    assert P.get_kline("2330").latest_close == 123
    path.unlink()
    assert P.get_kline("2330") is None

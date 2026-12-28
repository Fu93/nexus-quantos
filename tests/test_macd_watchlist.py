"""The MACD watchlist must never imply a fill or reuse an unrelated observation."""
import asyncio
import json

import pytest

from api.routers import signals
from api.services import macd_radar as radar
from core import data_provider, macd_strategy_engine as strategy
from core.trading_calendar import get_trading_days


DATES = [day.isoformat() for day in get_trading_days("2026-01-05", "2026-06-18")][-70:]


def prices(count=70):
    return {key: [value] * count for key, value in [
        ("o", 100.), ("h", 102.), ("l", 99.), ("c", 101.), ("v", 1000000)
    ]}


def run(data, n=70):
    return strategy.MACDStrategyEngine.scan_symbol(DATES[:n], *(data[k][:n] for k in "ohlcv"))


@pytest.fixture()
def trigger(monkeypatch):
    """Isolate the lifecycle from which of the five strategies finds the key bar."""
    key = {64}
    for attr in vars(strategy.MACDStrategyRules):
        if attr.startswith("evaluate_strategy_"):
            monkeypatch.setattr(strategy.MACDStrategyRules, attr, staticmethod(lambda *a, **kw: False))
    monkeypatch.setattr(strategy.MACDStrategyRules, "evaluate_strategy_a_pullback",
                        staticmethod(lambda i, *a, **kw: i in key))
    return key


def test_high_is_a_strict_close_threshold_and_another_match_cannot_extend_the_window(trigger):
    data = prices()
    trigger.update([65, 67, 69])
    data["h"][65] = 110.
    data["c"][65] = 102.
    data["v"][65] = 2_000_000
    assert run(data, 65)["age"] == 0
    at_high = run(data, 66)
    assert at_high["symbol_status"] == "SIGNAL_PENDING"
    assert at_high["key_high"] == 102 and at_high["key_date"] == DATES[64]
    assert at_high["age"] == 1
    assert at_high["key_atr"] == 3 and at_high["atr"] > 3
    assert at_high["stop_price"] == 96 == at_high["key_low"] - at_high["key_atr"]
    assert run(data, 69)["age"] == 4
    assert run(data)["symbol_status"] == "FLAT"
    data["h"][-1], data["c"][-1], data["v"][-1] = 104., 103., 2_000_000
    confirmed = run(data)
    assert confirmed["symbol_status"] == "LONG" and confirmed["volume_ratio"] >= 1.2
    assert confirmed["key_date"] == DATES[64] and confirmed["as_of_date"] == DATES[-1]
    data["v"][-1] = 1_000_000
    assert run(data)["symbol_status"] == "FLAT"


def test_breaking_low_and_a_confirmed_breakout_are_not_a_position(trigger):
    data = prices()
    data["l"][65], data["c"][65] = 97., 98.
    assert run(data, 66)["symbol_status"] == "FLAT"
    data = prices()
    data["h"][65], data["c"][65], data["v"][65] = 104., 103., 3_000_000
    assert run(data, 66)["symbol_status"] == "LONG"
    assert run(data, 67)["symbol_status"] == "FLAT"


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), None, 0, True])
def test_invalid_bar_and_an_unmeasurable_atr_never_create_an_entry(bad):
    data = prices()
    data["v"][-2] = bad
    assert run(data)["status"] == "INVALID_BAR"
    data = prices()
    data["l"] = data["h"] = data["c"] = data["o"]
    result = run(data)
    assert result["status"] == "NO_MEASURED_ATR" and "stop_price" not in result
    data["v"].pop()
    assert run(data)["status"] == "INVALID_HISTORY"
    assert run(prices(), 49)["status"] == "INSUFFICIENT_DATA"


@pytest.fixture()
def local(tmp_path, monkeypatch, trigger):
    trigger.add(69)
    trigger.discard(64)
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(signals, "FROZEN_DEMO", False)
    monkeypatch.setattr(signals, "_MACD_CACHE_FILE", tmp_path / "scan.json")
    monkeypatch.setattr(signals, "_MACD_PERSIST_STATE", {"status": "MISSING"})
    monkeypatch.setattr(signals, "_MACD_CANDIDATES_CACHE", {})
    monkeypatch.setattr(data_provider, "TW_CACHE_DIR", str(tmp_path))
    provider = radar.UnifiedDataProvider
    monkeypatch.setattr(provider, "_name_map_cache", {})
    monkeypatch.setattr(provider, "_memory_cache", {})
    monkeypatch.setattr(provider, "_expected_latest_bar_date", staticmethod(lambda: DATES[-1]))

    def publish(code="2330", *, days=None, close=101.):
        days = days or DATES
        board = "TWO" if code == "6488" else "TW"
        data = dict(prices(len(days)), dates=days, sym=f"{code}.{board}", n=len(days),
                    board="." + board, price_basis="raw", volume_unit="shares", volume_basis="exchange")
        data["c"][-1] = close
        tmp = tmp_path / "staging.json"
        tmp.write_text(json.dumps(data))
        path = tmp_path / f"{code}_{board}.json"
        tmp.replace(path)
        return path
    return publish


def get(status="SIGNAL_PENDING", limit=50):
    output = asyncio.run(signals.get_macd_candidates(status, limit))
    json.dumps(output, allow_nan=False)
    return output


def test_empty_scan_never_becomes_success_on_reload(local):
    for _ in range(2):
        result = get()
        assert result["status"] == "unavailable" and result["data"] is None
    assert not signals._MACD_CACHE_FILE.exists()


def test_import_replacement_and_removal_invalidate_memory_and_disk(local):
    first = local()
    initial = get()
    assert initial["status"] == "success" and initial["meta"]["completed_symbols"] == 1
    assert initial["data"][0]["symbol_status"] == "SIGNAL_PENDING"
    assert initial["data"][0]["current_close"] == 101 and initial["meta"]["total_pending"] == 1
    assert get("LONG")["data"] == []
    assert get() == initial
    signals._MACD_CANDIDATES_CACHE.clear()
    assert get() == initial
    local(close=102.)
    assert get()["data"][0]["current_close"] == 102
    first.rename(first.with_suffix(".removed"))
    assert get()["status"] == "unavailable"
    assert get()["data"] is None


def test_skip_old_missing_and_too_short_series_without_masking_coverage(local):
    local(days=DATES[:-1])
    local("2317", days=DATES[-49:])
    local("2454", days=DATES[:25] + DATES[26:])
    assert get()["status"] == "unavailable"
    local("6488")
    a = get("all")
    assert a["status"] == "success" and [r["code"] for r in a["data"]] == ["6488"]
    assert a["meta"]["partial"] and a["meta"]["completed_symbols"] == 1
    assert a["meta"]["failure_counts"] == {
        "INCOMPLETE_HISTORY": 1, "INSUFFICIENT_HISTORY": 1, "SESSION_MISMATCH": 1,
    }
    assert get() == a
    signals._MACD_CANDIDATES_CACHE.clear()
    assert get() == a


def test_bad_snapshot_cannot_supply_a_trigger_or_a_fake_success(local):
    local()
    result = get()
    file = signals._MACD_CACHE_FILE
    payload = json.loads(file.read_text())
    payload["data"][0]["entry_trigger"] = 1
    file.write_text(json.dumps(payload))
    signals._MACD_CANDIDATES_CACHE.clear()
    assert get()["data"] == result["data"]


def test_no_capture_across_two_revisions(local, monkeypatch):
    local()
    original = radar.scan

    def changed(*args):
        result = original(*args)
        local(close=102.)
        return result

    monkeypatch.setattr(radar, "scan", changed)
    result = get()
    assert result["status"] == "unavailable"
    assert result["meta"]["reason"] == "INPUTS_CHANGED" and result["data"] is None
    assert not signals._MACD_CACHE_FILE.exists()


def test_scheduler_requires_an_actual_write_and_logs_measured_counts(local, capsys, monkeypatch):
    from core import atomic_storage

    with pytest.raises(RuntimeError, match="NO_COMPLETE_HISTORIES"):
        signals.publish_macd_watchlist()
    local()
    signals.publish_macd_watchlist()
    output = capsys.readouterr().out
    assert DATES[-1] in output and "1/1" in output and "待突破 1" in output

    def unavailable(*args):
        raise OSError("disk full")

    monkeypatch.setattr(atomic_storage, "atomic_write", unavailable)
    with pytest.raises(RuntimeError, match="OSError"):
        signals.publish_macd_watchlist()
    assert get()["meta"]["persist_error"] == "OSError"
    monkeypatch.setattr(signals, "FROZEN_DEMO", True)
    with pytest.raises(RuntimeError, match="READ_ONLY_DEMO"):
        signals.publish_macd_watchlist()


def test_calculation_failure_and_an_invalid_filter_are_not_empty_scans(local, monkeypatch):
    from fastapi import HTTPException

    def broken(*args):
        raise ValueError("failure")

    local()
    monkeypatch.setattr(strategy.MACDStrategyEngine, "scan_symbol", staticmethod(broken))
    for _ in range(2):
        result = get()
        assert result["status"] == "error" and result["data"] is None
        assert result["meta"]["failure_counts"] == {"CALCULATION_FAILED": 1}
    with pytest.raises(HTTPException) as invalid:
        get("TYPO")
    assert invalid.value.status_code == 422
    with pytest.raises(HTTPException):
        get(limit=-1)

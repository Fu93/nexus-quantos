"""Prediction writes and empirical estimates must agree with the read-only audit."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from threading import Barrier

import pytest

from core import atomic_storage, decision_policy, market_time
from core.empirical_tracker import EmpiricalTracker


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(market_time, "market_now", lambda: datetime(2026, 12, 22, 6, 55))
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: "2026-12-21")


def add(account, code, **patch):
    return account.record_prediction(**{
        "symbol": code, "price": 101, "confidence": 65, "base_score": 67, "action": "BUY",
        "penalties": [], "plan_status": "ACTIVE", "observation_date": "2026-12-21", **patch,
    })


def test_simultaneous_predictions_merge_and_revisions_keep_identity(tmp_path):
    path = tmp_path / "帳本.json"
    barrier = Barrier(8)

    def insert(i):
        ledger = EmpiricalTracker(path)
        barrier.wait(timeout=20)
        return add(ledger, f"{2300 + i}.TW")

    with ThreadPoolExecutor(max_workers=8) as pool:
        created = list(pool.map(insert, range(8)))
    assert sorted(item["id"] for item in created) == list(range(1, 9))
    store = EmpiricalTracker(path)
    assert len(store.records) == 8
    updated = add(store, "2300 測試", confidence=84)
    assert updated["id"] == created[0]["id"] and updated["timestamp"] == created[0]["timestamp"]
    assert updated["board"] == ".TW" and updated["confidence"] == 84
    assert len(json.loads(path.read_bytes())) == 8
    with pytest.raises(ValueError, match="BOARD_CONFLICT"):
        add(store, "2300.TWO")
    assert store.records == json.loads(path.read_bytes())


def test_alias_dedup_never_changes_closed_observations_or_reuses_a_higher_id(tmp_path):
    path = tmp_path / "history.json"
    tracker = EmpiricalTracker(path)
    row = add(tracker, "2330.TW")
    known = dict(row, symbol="2303", settled=True, id=19)
    path.write_text(json.dumps([row, dict(row, symbol="2330 名稱", confidence=58, id=11), known]))
    with pytest.raises(ValueError, match="DUPLICATE_PREDICTION_KEY"):
        add(tracker, "2330")
    assert tracker.deduplicate_pending() == {"removed": 1, "remaining": 2}
    assert tracker.records[0]["confidence"] == 58
    with pytest.raises(ValueError, match="ALREADY_CLOSED"):
        add(tracker, "2303.TW")
    assert add(tracker, "2345")["id"] == 20
    assert tracker.records[1] == known
    small = add(tracker, "CRYPTO:TESTUSDT", price=.0000123, stop_loss=.0000111)
    assert add(tracker, "TESTUSDT")["id"] == small["id"]
    assert (small["price"], small["stop_loss"]) == (.0000123, .0000111)


def test_interrupted_prediction_preserves_both_views(tmp_path, monkeypatch):
    path = tmp_path / "predictions.json"
    tracker = EmpiricalTracker(path)
    add(tracker, "2300")
    raw = path.read_bytes()

    def failed(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(atomic_storage.os, "replace", failed)
    with pytest.raises(OSError, match="disk full"):
        add(tracker, "2300", action="SELL")
    assert raw == path.read_bytes() and tracker.records == json.loads(raw)


@pytest.mark.parametrize("corrupt", ["{", '[{"symbol":"2330","date":"2026-01-05","x":1,"x":2}]',
                                     '[{"symbol":"2330","date":"2026-01-05","x":NaN}]'])
def test_malformed_ledger_appearing_after_load_is_preserved(tmp_path, corrupt):
    path = tmp_path / "out.json"
    tracker = EmpiricalTracker(path)
    path.write_text(corrupt)
    with pytest.raises(ValueError):
        add(tracker, "2330")
    with pytest.raises(ValueError):
        tracker.get_empirical_priors(ledger_path=path, confidence=60)
    assert path.read_text() == corrupt


@pytest.mark.parametrize("patch", [
    {"confidence": False}, {"price": float("nan")}, {"base_score": None}, {"price": -1},
    {"entry_range": (103, 95)}, {"entry_range": [92]}, {"stop_loss": 0}, {"action": ""},
    {"observation_date": "2026-12-23"}, {"observation_date": "invalid"}, {"board": ".TWO"},
])
def test_invalid_prediction_never_creates_ledger(tmp_path, patch):
    p = tmp_path / "data.json"
    with pytest.raises(ValueError):
        add(EmpiricalTracker(p), "2330.TW", **patch)
    assert not p.exists()


def test_observed_payoffs_without_fallback_or_floor(tmp_path):
    path = tmp_path / "estimates.json"

    def report():
        return EmpiricalTracker.get_empirical_priors(confidence=75, min_samples=3, ledger_path=path)

    missing = report()
    assert missing["reason"] == "INSUFFICIENT_SETTLED_SAMPLES"
    assert missing["effective_win_rate"] is missing["prior_win_rate"] is None
    assert missing["effective_payoff_ratio"] is missing["prior_payoff_ratio"] is None
    assert not path.exists()

    def sample(code, ret, **fields):
        return {
            "symbol": code, "date": "2026-01-05", "timestamp": "2026-01-05 18:10:00",
            "fill_date": "2026-01-06", "exit_date": "2026-01-13", "plan_status": "ACTIVE",
            "entry_mode": "next_bar_open", "confidence": 75, "settled": True,
            "cost_pct": .585, "t5_net_return_pct": ret, "t5_return_pct": ret + .585, **fields,
        }
    rows = [sample("2300", 1), sample("2301", 2), sample("2302", 0)]
    path.write_text(json.dumps(rows))
    assert report()["reason"] == "BOTH_GAINS_AND_LOSSES_REQUIRED"
    assert report()["realized_win_rate"] == 2 / 3 and report()["realized_payoff_ratio"] is None
    rows.extend([
        sample("2303", -10), sample("2304", 20, confidence=74.9),
        sample("2305", 48, outcome="ZONE_NOT_TOUCHED"), sample("2306", 33, settled=False),
        sample("2307", 20), sample("2307.TW", 20), sample("2308", 23, t5_net_return_pct=None),
        sample("2309", 18, exit_date="2026-12-23"),
    ])
    path.write_text(json.dumps(rows))
    data = report()
    assert data["is_empirical"] and data["sample_size"] == 4
    assert (data["wins"], data["losses"], data["flat"]) == (2, 1, 1)
    assert data["effective_payoff_ratio"] == .15 and data["effective_win_rate"] == .5
    assert data["realized_payoff_ratio"] == data["effective_payoff_ratio"]


@pytest.mark.parametrize("kw", [{"confidence": None}, {"confidence": 101}, {"market": "typo"}, {"min_samples": 0}])
def test_bad_bin_request_is_refused(tmp_path, kw):
    with pytest.raises(ValueError):
        EmpiricalTracker.get_empirical_priors(**{"confidence": 74, "ledger_path": tmp_path / "empty", **kw})

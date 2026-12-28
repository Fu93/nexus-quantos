"""A ranking score must never produce a trade or validate itself in-sample."""
from datetime import date
import json
from types import SimpleNamespace

import pytest

from core import decision_policy, empirical_tracker as tracker, position_advice as advice
from core.trading_calendar import next_trading_day

DAY = "2026-12-21"


@pytest.fixture(autouse=True)
def closed(monkeypatch):
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: DAY)


def days(start=date(2026, 1, 5), count=70):
    result = [start]
    while len(result) < count:
        result.append(next_trading_day(result[-1]))
    return [d.isoformat() for d in result]


def trades(n=40, symbols=4):
    dates = days(count=n + 6)
    return [
        dict(symbol=f"{2300 + j}.TW", date=dates[i], timestamp=dates[i] + " 14:15:00",
             plan_status="ACTIVE", confidence=60 + j, settled=True, entry_mode="next_bar_open",
             fill_date=dates[i + 1], exit_date=dates[i + 6], outcome="T5_SETTLED", cost_pct=.585,
             t5_return_pct=1.585 if j >= 2 else -.415, t5_net_return_pct=1 if j >= 2 else -1)
        for i in range(n) for j in range(symbols)
    ]


def ledger(tmp_path, rows):
    path = tmp_path / "預測 紀錄.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    return tracker.EmpiricalTracker(str(path))


def test_tied_estimates_independent_of_order_and_pooling():
    for labels in ([0, 1], [1, 0]):
        assert advice._LocalMonotoneCalibrator().fit([80, 80], labels).predict(80) == .5
    model = advice._LocalMonotoneCalibrator().fit([0, 10, 20, 30, 30], [0, 1, 0, 1, 1])
    assert [model.predict(c) for c in (0, 10, 15, 20, 29, 30, 100)] == [0, .5, .5, .5, .5, 1, 1]
    with pytest.raises(ValueError):
        model.predict(float("nan"))
    for scores, labels in (([], []), ([10, 12], [1]), ([False], [1]), ([1000], [1]), ([0], [2])):
        with pytest.raises(ValueError):
            model.fit(scores, labels)


def test_constant_or_tiny_sample_has_no_rank_or_significance():
    ic = tracker.calc_spearman_rank_ic
    assert ic([1, 2, 2, 4, 5], [1, 2, 3, 4, 5]) == pytest.approx(.974679)
    assert ic([70] * 6, list(range(6))) is None
    assert ic(list(range(6)), [70] * 6) is None
    assert ic(list(range(4)), list(range(4))) is None
    assert ic([1, 2, 3, 4, float("nan")], list(range(5))) is None


def test_last_fifth_by_date_purges_open_positions_on_and_after_boundary():
    rows = trades()
    report = advice.calibration_audit(rows, DAY)
    assert report["holdout_start"] == days()[32]
    assert report["train"] == 26 * 4 and report["test"] == 8 * 4
    assert report["purged"] == 6 * 4
    assert report["improvement"] == report["base_brier"] == .25
    assert report["brier"] == 0
    assert report == advice.calibration_audit(rows[::-1], DAY)
    for row in rows[-32:]:
        row.update(t5_return_pct=.585 - row["t5_net_return_pct"], t5_net_return_pct=-row["t5_net_return_pct"])
    adverse = advice.calibration_audit(rows, DAY)
    assert adverse["brier"] == 1 and adverse["improvement"] == -.75
    assert "改善 -0.7500" in advice.describe_calibration(adverse)


@pytest.mark.parametrize("patch", [
    {"plan_status": "ON-HOLD"}, {"settled": "true"}, {"exit_date": "2032-01-01"},
    {"timestamp": "2026-01-05 09:15:00"}, {"timestamp": None}, {"updated_at": "2026-01-06 17:30:01"},
    {"confidence": None}, {"confidence": float("nan")}, {"confidence": True}, {"confidence": 101},
    {"entry_mode": "signal_day"}, {"outcome": "ZONE_NOT_TOUCHED"},
    {"fill_date": "2026-01-05"}, {"exit_date": "2026-01-08"}, {"symbol": "BTCUSDT"},
    {"t5_net_return_pct": None}, {"t5_return_pct": 1}, {"cost_pct": None}, {"cost_pct": -1},
])
def test_rejects_ineligible_labels(patch):
    row = trades(1)[0]
    assert advice.calibration_audit([row], DAY)["eligible"] == 1
    report = advice.calibration_audit([{**row, **patch}], DAY)
    assert report["eligible"] == 0 and report["brier"] is None


def test_does_not_manufacture_scores_or_probabilities(tmp_path):
    rows = trades()
    report = advice.calibration_audit([{**r, "confidence": 80} for r in rows], DAY)
    assert report["status"] == "NO_VARIATION" and report["improvement"] is None
    assert "沒有變異" in advice.describe_calibration(report)
    full = ledger(tmp_path, rows)
    assert advice.PositionAdvisor(full.ledger_path).is_calibrated
    message = advice.advise("INVALID", tmp_path / "absent.json")
    assert "樣本不足" in message and "0.75%" not in message and "P(win)" not in message
    assert "0.75%" not in advice.advise(80, full.ledger_path)


def test_review_is_read_only_and_excludes_duplicates_unfilled_crypto_and_missing(tmp_path, monkeypatch, capsys):
    import main

    rows = trades(2)
    extra = [
        dict(rows[0], symbol="2300 名稱", confidence=94), dict(rows[0], symbol="2304", settled=False),
        dict(rows[0], symbol="2305", outcome="ZONE_NOT_TOUCHED"),
        dict(rows[0], symbol="2306", exit_date="2034-01-01"),
        dict(rows[0], symbol="CRYPTO:BTCUSDT", exit_date="4h+30", settled_at="2026-01-13 18:00:00"),
    ]
    account = ledger(tmp_path, rows + extra)
    monkeypatch.setattr(account, "auto_settle_ledger", lambda *a, **kw: pytest.fail("implicit mutation"))
    report = account.audit_predictions()
    tw = report["pools"]["tw_stock"]
    assert tw["matured_count"] == tw["calibration"]["eligible"] == 7
    assert tw["pending_count"] == tw["not_touched_count"] == 1
    assert tw["excluded_count"] == 3 and tw["dsr_info"] is None
    assert report["pools"]["crypto_futures"]["matured_count"] == 1
    assert tw["bucket_stats"][0]["net_win_rate_pct"] is None
    assert tw["bucket_stats"][2]["avg_mfe_pct"] is None
    assert tw["bucket_stats"][2]["avg_net_return_pct"] == .143
    monkeypatch.setattr(tracker, "EmpiricalTracker", lambda: account)
    main.cmd_audit_performance(SimpleNamespace())
    out = capsys.readouterr().out
    assert "樣本不足" in out and "淨報酬 +0.14%" in out and "顯著" not in out and "0.75%" not in out
    assert json.loads((tmp_path / "預測 紀錄.json").read_bytes()) == rows + extra


def test_malformed_ledger_is_never_replaced_or_quarantined(tmp_path):
    path = tmp_path / "predictions"
    for bad in (b"{", b"{}", b"[{}]", b"[null]"):
        path.write_bytes(bad)
        with pytest.raises(ValueError):
            tracker.EmpiricalTracker(str(path))
        assert path.read_bytes() == bad


def test_reweighting_needs_contemporaneous_factors_and_variation(tmp_path):
    rows = trades()
    account = ledger(tmp_path, rows)
    path = tmp_path / "model.json"
    fit = account.calculate_rolling_rank_ic_and_factor_weights
    assert fit(output_path=path)["factor_weights"] == {}
    for row in rows:
        scores = dict.fromkeys(("sector", "chips", "revenue", "fundamental", "technicals"), row["confidence"])
        evidence = dict(scores=scores, observed_weight=1, chip_coverage_pct=100,
                        kind="DESCRIPTIVE_INDEX", as_of=row["date"])
        assert tracker._recorded_factors(evidence, "2032-01-01") is None
        assert tracker._recorded_factors({**evidence, "observed_weight": .8}, row["date"]) is None
        row["factor_scores"] = tracker._recorded_factors(evidence, row["date"])
    account.records = rows
    fit_result = fit(output_path=path)
    assert fit_result["status"] == "success"
    assert sum(fit_result["factor_weights"].values()) == pytest.approx(1)
    assert json.loads(path.read_bytes()) == fit_result
    for row in rows:
        row["factor_scores"]["smc_structure"] = 50
    assert fit(output_path=path)["status"] == "insufficient_data"
    assert fit(output_path=tmp_path)["weights_persisted"] is False
    with pytest.raises(ValueError):
        fit(lookback=0)

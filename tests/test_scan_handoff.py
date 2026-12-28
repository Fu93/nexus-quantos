"""A TW research verdict must survive export, tracking and handoff without a second scan."""
from copy import deepcopy
from datetime import datetime
import json
import sys

import pytest

from core import card_publication as publication
from core import decision_policy as policy
from core.signals import DecisionCard, MarketRegime, MarketType, SignalDirection
from core.trading_friction import TradingFrictionEngine
from pipelines import pipeline, signal_log


DAY = "2026-12-21"


def sample(code="2330"):
    rr = TradingFrictionEngine.calculate_net_rr(100, 95, 118, code=code).net_rr
    return DecisionCard(
        symbol=code + " Example Industries", market=MarketType.TW_STOCK, regime=MarketRegime.BULL,
        direction=SignalDirection.LONG, price=101, action="模擬做多觀察", confidence=83.5,
        entry_range=(99, 100), stop_loss=95, take_profit=118, rr_ratio=rr, rr_limit=rr,
        raw_data={
            "board": ".TW", "atr": 1.2, "data_date": DAY,
            "base_score": 80, "evidence": {"scores": {"fundamental": 0}},
            "plan_status": "ACTIVE", "plan": {
                "status": "ACTIVE", "entry_allowed": True, "account_risk_pct": .4,
                "max_allocation_pct": 5., "as_of": DAY, "last_closed_session": DAY,
                "net_rr_at_limit": rr, "exit_slippage_ticks": .5, "reasons": [],
            },
        },
    )


def candidate(code="2330"):
    return {"code": code, "card": sample(code), "zone": {"target": 999, "price": 1}, "score": 99}


@pytest.fixture
def closed(monkeypatch, tmp_path):
    from core import regulatory_guardrail, empirical_tracker, concentration_guard

    monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", lambda *a, **kw: {"status": "NORMAL"})
    monkeypatch.setattr(concentration_guard, "get_stock_sector", lambda code: "晶片")
    monkeypatch.setattr(pipeline, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(policy, "last_closed_session", lambda: DAY)
    monkeypatch.setattr("core.market_time.market_now", lambda: datetime(2026, 12, 22, 6))
    monkeypatch.setattr(signal_log, "DB", str(tmp_path / "signals.db"))
    ledger = tmp_path / "prediction.json"
    tracker = empirical_tracker.EmpiricalTracker
    monkeypatch.setattr(empirical_tracker, "EmpiricalTracker", lambda: tracker(str(ledger)))
    return ledger


def test_card_receipt_round_trip_and_invalid_after_replacement(tmp_path):
    card = sample()
    row = publication.scan_record(card, DAY)
    assert row["name"] == "Example Industries" and row["data_date"] == DAY and row["track_type"] == "ACTIVE"
    snapshot = publication.CardSnapshot.publish(tmp_path, [row])
    path = tmp_path / "receipt.json"
    snapshot.acknowledge(path, regime="多頭", session=DAY)
    current, regime = publication.CardSnapshot.for_run(tmp_path, path, session=DAY)
    restored = publication.restore_scan_card(current.cards[0], DAY)
    assert restored.market is card.market and restored.regime is card.regime
    assert restored.direction is SignalDirection.LONG and regime == "多頭"
    assert policy.scan_rejection(restored, DAY, code="2330") is None
    with pytest.raises(ValueError, match="INVALID_SCAN_RECEIPT"):
        publication.CardSnapshot.for_run(tmp_path, path, session="2026-12-22")
    with pytest.raises(ValueError, match="SCAN_CARD_MISMATCH"):
        publication.restore_scan_card({**row, "close": 5}, DAY)
    with pytest.raises(ValueError, match="SCAN_CARD_MISMATCH"):
        publication.restore_scan_card(row, "2026-12-22")
    publication.CardSnapshot.publish(tmp_path, [])
    with pytest.raises(ValueError, match="INVALID_SCAN_RECEIPT"):
        publication.CardSnapshot.for_run(tmp_path, path, session=DAY)
    with pytest.raises(ValueError, match="SUPERSEDED"):
        snapshot.acknowledge(path, regime="多頭", session=DAY)


@pytest.mark.parametrize("field,value", [
    ("direction", SignalDirection.NEUTRAL), ("direction", SignalDirection.SHORT),
    ("regime", MarketRegime.UNKNOWN), ("market", MarketType.CRYPTO_FUTURES),
    ("confidence", 74.99), ("price", 118), ("price", 95), ("price", 101.01),
    ("entry_range", None), ("entry_range", [100, 99]), ("entry_range", (98, 101)),
    ("stop_loss", 90), ("stop_loss", 99), ("take_profit", 101.5), ("take_profit", 118.1),
    ("rr_ratio", 1.49), ("rr_limit", None), ("rr_ratio", True),
    ("raw_data.board", None), ("raw_data.data_date", "2026-12-18"),
    ("raw_data.atr", None), ("raw_data.atr", False), ("raw_data.plan", None),
    ("raw_data.plan.entry_allowed", 1), ("raw_data.execution_masked", True),
    ("raw_data.plan.status", "ON-HOLD"), ("raw_data.plan_status", "VOID_CANCELLED"),
    ("raw_data.plan.net_rr_at_limit", 99), ("raw_data.plan.exit_slippage_ticks", None),
    ("raw_data.plan.max_allocation_pct", 20), ("raw_data.plan.max_allocation_pct", 21),
    ("raw_data.plan.account_risk_pct", 0), ("raw_data.plan.account_risk_pct", 1.5),
    ("raw_data.plan.last_closed_session", "2026-12-18"), ("raw_data.plan.as_of", ""),
])
def test_scan_rechecks_permissions_costs_and_sizing_before_disclosure(field, value):
    from api.routers.signals import _card_signal

    card = sample()
    path = field.split(".")
    target = vars(card)
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    card.staged_entry = {"enabled": True}
    card.raw_data["take_profit_1"] = 125
    assert policy.scan_rejection(card, DAY)
    row = publication.scan_record(card, DAY)
    assert row["track_type"] != "ACTIVE"
    assert _card_signal(row)["direction"] == "NEUTRAL"
    restored = publication.restore_scan_card(row, DAY)
    assert restored.raw_data["execution_masked"]
    assert restored.entry_range is restored.stop_loss is restored.take_profit is restored.staged_entry is None
    assert "take_profit_1" not in restored.raw_data
    assert restored.direction is SignalDirection.NEUTRAL
    assert card.staged_entry is not None  # never alter the caller's observation


@pytest.mark.parametrize("status", ["DEGRADED_BYTECODE", "ON-HOLD", "VOID_CANCELLED", "DEFENSIVE", "UNKNOWN"])
def test_outer_veto_cannot_publish_a_nested_buy(status):
    from api.routers.signals import _card_signal

    row = publication.scan_record(sample(), DAY)
    row["track_type"] = status
    result = _card_signal(row)
    assert result["direction"] == "NEUTRAL" and result["signal_details"]["plan_status"] == status
    assert result["signal_details"]["regime_multiplier"] == 0


def test_stage_five_syncs_the_zone_and_logs_observation_day_once(closed):
    candidates = [candidate(code) for code in ("2330", "2317", "2603")]
    report = pipeline.stage5(candidates, session=DAY)
    assert report.count("[可模擬]") == 2
    assert report.count("[觀察]") == 1
    assert [c["entry_allowed"] for c in candidates] == [True, True, False]
    assert candidates[2]["zone"] == {} and not candidates[2]["card"].raw_data["plan"]["entry_allowed"]
    assert candidates[0]["zone"]["price"] == 101 and candidates[0]["zone"]["target"] == 118
    assert signal_log.record_signals(candidates[:1], "多頭") == 1
    assert signal_log.record_signals(candidates, "多頭") == 1
    assert signal_log.record_signals(candidates, "多頭") == 0
    rows = signal_log.load_signals()
    assert len(rows) == 2 and all(r["record_date"] == DAY for r in rows)
    for r in rows:
        assert r["close"] == 101 and r["target1"] == 118 and r["score"] == 83.5
        assert r["sym"] == r["code"] + ".TW"
        assert json.loads(r["features_json"])["plan"]["account_risk_pct"] == .4
    ledger = json.loads(closed.read_text(encoding="utf-8"))
    assert len(ledger) == 2 and all(r["date"] == DAY and r["timestamp"].startswith("2026-12-22") for r in ledger)


def test_new_denial_or_sector_check_error_stops_recording(monkeypatch, closed):
    item = candidate()
    pipeline._refresh_candidate(item, DAY)
    assert item["entry_allowed"]
    original = deepcopy(item)
    item["card"].order_flow_toxicity = {"is_flow_veto_triggered": True}
    assert "[觀察]" in pipeline.stage5([item])
    assert not item["entry_allowed"] and not item["zone"]
    assert signal_log.record_signals([{**item, "entry_allowed": True}]) == 0
    monkeypatch.setattr("core.concentration_guard.enforce_twse_sector_limit", lambda *a, **kw: 1/0)
    assert "族群集中度檢查失敗" in pipeline.stage5([original])
    assert not original["entry_allowed"] and signal_log.record_signals([original]) == 0
    assert not closed.exists()


@pytest.fixture
def scan_run(closed, tmp_path, monkeypatch):
    import ops
    import market_regime
    import tw_technical
    from taiwan_strategy.db import store

    folder = tmp_path / "reports"
    receipt = tmp_path / "run.json"
    publication.CardSnapshot.publish(folder, [publication.scan_record(sample(), DAY)])
    records = []
    monkeypatch.setattr(pipeline, "pwd", str(tmp_path))
    monkeypatch.setattr(pipeline, "market_now", lambda: datetime(2026, 12, 22, 6))
    monkeypatch.setattr(sys, "argv", ["pipeline.py", "--codes", "2330,2317,2330", "--force", "--receipt", str(receipt)])
    monkeypatch.setattr(ops, "setup_log", lambda *a: None)
    monkeypatch.setattr(ops, "archive", lambda *a, **kw: None)
    monkeypatch.setattr(ops, "record_run", lambda *a: None)
    monkeypatch.setattr(store, "insert_pipeline_run", records.append)
    dates = ["2026-12-" + str(i) for i in (14, 15, 16, 17, 18, 21)]
    monkeypatch.setattr(tw_technical, "fetch_ohlcv", lambda sym: (dates, [], [], [], [100] * 6, []))
    monkeypatch.setattr(market_regime, "market_regime", lambda as_of_date, **kw: {
        "regime": "多頭", "index_close": 100, "as_of_date": DAY,
    })
    monkeypatch.setattr(pipeline, "stage1", lambda codes, *_: [(code, code + ".TW", {}) for code in codes])
    monkeypatch.setattr(pipeline, "stage2", lambda rows: rows)
    monkeypatch.setattr(pipeline, "stage3", lambda rows: rows)
    monkeypatch.setattr(pipeline, "stage4", lambda rows: [candidate(row[0]) for row in rows])
    return folder, receipt, records


@pytest.mark.parametrize("stage", [1, 2, 3, 4])
def test_completed_empty_session_supersedes_yesterday_even_after_early_cut(monkeypatch, scan_run, stage):
    folder, receipt, records = scan_run
    monkeypatch.setattr(pipeline, "stage" + str(stage), lambda *a, **kw: [])
    snapshot = pipeline.main()
    assert snapshot.cards == [] and publication.terminal_cards(folder) == []
    assert publication.CardSnapshot.for_run(folder, receipt, session=DAY)[0].cards == []
    assert records[0]["signal_count"] == 0 and records[0]["universe_size"] == 2


def test_render_failure_still_hands_off_new_source_and_truthful_counts(monkeypatch, scan_run):
    folder, receipt, records = scan_run
    monkeypatch.setattr("tools.build_decision_dashboard.build_snapshot", lambda *a: 1/0)
    items = [candidate("2330"), candidate("2317")]
    items[-1]["card"].raw_data["plan"]["entry_allowed"] = False
    monkeypatch.setattr(pipeline, "stage4", lambda *a: items)
    pipeline.main()
    current, regime = publication.CardSnapshot.for_run(folder, receipt, session=DAY)
    assert regime == "多頭"
    assert [row["track_type"] for row in current.cards] == ["ACTIVE", "BLOCKED"]
    assert all(row["data_date"] == DAY for row in current.cards)
    assert records[0]["signal_count"] == 1 and records[0]["blocked_count"] == 1
    assert [row["code"] for row in signal_log.load_signals()] == ["2330"]


def test_no_receipt_no_success_for_failure_of_all_deep_analyses(monkeypatch, scan_run):
    folder, receipt, records = scan_run
    monkeypatch.setattr(pipeline, "stage4", lambda rows: [{"engine_ok": False, "code": r[0]} for r in rows])
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        pipeline.main()
    assert not receipt.exists() and not records
    assert len(publication.CardSnapshot.read(folder).cards) == 1


def test_legacy_explicit_export_matches_its_own_snapshot_and_view(scan_run, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("tools.build_decision_dashboard.build_snapshot", lambda s: False)
    out = tmp_path / "研究 結果" / "export.json"
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--export", str(out), "--view", "novice", "--top", "1"])
    snapshot = pipeline.main()
    assert snapshot.source == out.read_bytes() and len(snapshot.cards) == 1
    assert "模擬停損" in capsys.readouterr().out

"""A research preview cannot affect a real paper session or read tomorrow's liquid names."""
from contextlib import closing
from datetime import date
import json
import sqlite3

import pytest

from core import omni_master_orchestrator as om
from core.oms.router import PaperBrokerClient

DAY = "2026-12-21"
NAMES = ["2330", "2317", "2603"]


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(om, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(om, "REPORTS_DIR", str(tmp_path))
    monkeypatch.setattr(om, "market_today", lambda: date(2026, 12, 22))
    monkeypatch.setattr(om, "settled_session", lambda: date(2026, 12, 21))
    tool = om.OmniMasterOrchestrator()
    monkeypatch.setattr(tool.feature_bus, "harvest_batch", observe)
    return tool


def observe(symbols, as_of_date):
    return {s: ({"_pit": {"applied": True, "latest_bar": as_of_date, "requested_as_of": as_of_date}},
                20700 if s == "TXF" else 262) for s in symbols}


def test_weekend_replay_cannot_borrow_mondays_rankings(desk, tmp_path):
    friday = "2026-12-18"
    with closing(sqlite3.connect(tmp_path / "institutional.db")) as db, db:
        db.execute("CREATE TABLE daily_quotes(date TEXT, code TEXT, close REAL, volume REAL)")
        db.executemany("INSERT INTO daily_quotes VALUES(?,?,?,?)", [
            (day, code, 100, volume)
            for day, counts in [(friday, (300, 200, 100)), (DAY, (100, 200, 300))]
            for code, volume in zip(NAMES, counts, strict=True)
        ] + [(DAY, "1101", 200, 1000), (DAY, "1101", 100, 2000), (DAY, "1216", float("inf"), 800),
             (DAY, "1103", "broken", 5000), ("2026-12-22", "2882", 1000, 10000)])
    assert desk.load_candidate_universe(as_of_date="2026-12-17") == []
    assert desk.load_candidate_universe(as_of_date="2026-12-20") == NAMES
    assert desk.load_candidate_universe(as_of_date="2026-12-22") == NAMES[::-1]
    result = desk.run_cycle(as_of_date="2026-12-20", dry_run=True)
    assert result["as_of_date"] == friday
    assert [card["symbol"] for card in result["decision_cards"]] == NAMES
    assert result["approved_signals"] == 0


@pytest.mark.parametrize("symbols", [[], ["2330", "2330"], [False], ["2330.TW"], "2330"])
def test_bad_explicit_universe_cannot_default_to_other_trades(desk, symbols, monkeypatch):
    monkeypatch.setattr(desk, "load_candidate_universe", lambda **kw: pytest.fail("implicit selection"))
    monkeypatch.setattr(desk.feature_bus, "harvest_batch", lambda *a, **kw: pytest.fail("implicit read"))
    result = desk.run_cycle(symbols=symbols, dry_run=True)
    assert result["execution_status"] == "DATA_UNAVAILABLE"
    assert result["executed_fills"] == 0 and result["decision_cards"] == []


@pytest.mark.parametrize("day", ["", "2026-12-20T00:00", "2026-12-23", "invalid", True])
def test_invalid_or_future_cutoff_blocks_before_read(desk, day, monkeypatch):
    monkeypatch.setattr(desk.feature_bus, "harvest_batch", lambda *a, **kw: pytest.fail("future market data"))
    assert desk.run_cycle(NAMES, day, True)["block_reason"] == "PIT_INVALID_SESSION"


@pytest.mark.parametrize("bad", [
    None, ({}, True), ({}, "260"), ({}, float("nan")), ({}, float("inf")), ({}, 10**500),
    ({"_pit": {"applied": True, "latest_bar": "2026-12-22"}}, 280),
    ({"_close_dates": [DAY], "_closes": [260]}, 280),
    ({"_close_dates": ["2026-12-18"], "_closes": [280]}, 280),
])
def test_wrong_price_or_unrelated_return_cannot_supply_coverage(desk, bad, monkeypatch):
    monkeypatch.setattr(desk.feature_bus, "harvest_batch", lambda *a, **kw: {
        "2603": bad, "2330": ({}, 1050), "9999": ({}, 102),
    })
    result = desk.run_cycle(NAMES, DAY, True)
    assert result["execution_status"] == "DATA_UNAVAILABLE"
    assert set(result["skipped_symbols"]) == {"2317", "2603"}


def test_preview_can_project_a_liquidation_but_never_apply_it(desk, tmp_path):
    report = tmp_path / "latest_omni_cycle.json"
    report.write_text('{"plan":"official"}')
    journal = tmp_path / "simulated.jsonl"
    ledger = tmp_path / "paper.json"
    account = PaperBrokerClient(initial_cash=310000, journal_path=journal)
    assert account.submit_order(symbol="TXF", price=22000, lots=1)["status"] == "FILLED"
    account.save_state(ledger)
    desk.pipeline.router = account
    desk.ledger_path = ledger
    before = account.get_account_summary(), account.get_orders(), account.get_audit_journal()
    files = {p: p.read_bytes() for p in (report, journal, ledger)}
    result = desk.run_cycle(["2603"], DAY, dry_run=True)
    assert result["execution_status"] == "DRY_RUN"
    assert result["dry_run"] and not result["report_saved"] and not result["ledger_saved"]
    assert any(n.startswith("PROJECTED_LIQUIDATION: TXF") for n in result["account_notes"])
    assert (account.get_account_summary(), account.get_orders(), account.get_audit_journal()) == before
    assert all(path.read_bytes() == data for path, data in files.items())
    assert account.get_held_shares("TXF") == 1000


def test_missing_held_symbol_never_uses_its_old_mark(desk, monkeypatch):
    account = desk.pipeline.router
    account.submit_order(symbol="1101", price=32, lots=1)
    monkeypatch.setattr(desk.feature_bus, "harvest_batch", lambda symbols, as_of_date: {
        k: v for k, v in observe(symbols, as_of_date).items() if k != "1101"
    })
    before = account.get_account_summary()
    result = desk.run_cycle(NAMES, DAY)
    assert result["execution_status"] == "DATA_UNAVAILABLE"
    assert any(n.startswith("MISSING_HOLDING_MARK: 1101") for n in result["account_notes"])
    assert before == account.get_account_summary()


@pytest.mark.parametrize("step", ["update_mark_to_market", "get_positions", "enforce_margin", "get_account_summary"])
def test_failed_account_query_stops_even_with_an_explicit_budget(desk, monkeypatch, step):
    desk.target_capital = desk.current_cash = 100000

    def broken(*args):
        raise RuntimeError("account not ready")

    monkeypatch.setattr(desk.pipeline.router, step, broken)
    monkeypatch.setattr(desk.pipeline, "execute_rebalance_plan", lambda **kw: pytest.fail("unexpected trade"))
    result = desk.run_cycle(NAMES, DAY)
    assert result["execution_status"] == "DATA_UNAVAILABLE"
    assert result["executed_fills"] == 0 and "account not ready" in result["account_notes"][-1]


def test_failed_ledger_write_cannot_claim_a_committed_cycle_or_publish_the_plan(desk, tmp_path, monkeypatch):
    desk.ledger_path = tmp_path / "paper.json"
    desk.pipeline.router.save_state(desk.ledger_path)
    report = tmp_path / "latest_omni_cycle.json"
    report.write_text('{"plan":"original"}')

    def concurrent_write(**kw):
        newer = PaperBrokerClient()
        newer.load_state(desk.ledger_path)
        newer.submit_order(symbol="2603", price=262, shares=123)
        newer.save_state(desk.ledger_path)
        return {"status": "COMPLETED", "executed_fills": [{"code": "2330"}]}

    monkeypatch.setattr(desk.pipeline, "execute_rebalance_plan", concurrent_write)
    result = desk.run_cycle(NAMES, DAY)
    assert result["execution_status"] == "LEDGER_SAVE_FAILED"
    assert not result["ledger_saved"] and not result["report_saved"]
    assert result["executed_fills"] == 1 and "CONFLICT" in result["account_notes"][-1]
    assert json.loads(report.read_text()) == {"plan": "original"}
    check = PaperBrokerClient()
    assert check.load_state(desk.ledger_path) and check.get_held_shares("2603") == 123


def test_failed_report_is_visible_and_previous_report_remains(desk, tmp_path, monkeypatch):
    original = tmp_path / "latest_omni_cycle.json"
    original.write_text("{}")

    def full(*a):
        raise OSError("volume full")

    monkeypatch.setattr(om, "atomic_write", full)
    result = desk.run_cycle(NAMES, DAY)
    assert result["report_error"] == "REPORT_WRITE_FAILED" and not result["report_saved"]
    assert original.read_text() == "{}"

@pytest.mark.parametrize("outcome", [
    {"execution_status": "LEDGER_SAVE_FAILED", "ledger_saved": False},
    {"execution_status": "DATA_UNAVAILABLE"},
    {"execution_status": "COMPLETED", "report_saved": False},
])
def test_failed_paper_cycle_cannot_produce_a_healthy_heartbeat(outcome, monkeypatch):
    from types import SimpleNamespace
    from core import daily_data_chain, empirical_tracker
    import cron_runner as cron
    from taiwan_strategy.live import paper_ledger

    events = []
    monkeypatch.setattr(cron, "log", lambda *a: None)
    monkeypatch.setattr(cron, "run_target", lambda *a, **kw: 0)
    monkeypatch.setattr(cron, "_write_heartbeat", lambda name, code: events.append((name, code)))
    monkeypatch.setattr(daily_data_chain, "run_daily_chain", lambda **kw: {"summary": {"error": 0}})
    monkeypatch.setattr(daily_data_chain, "format_report", lambda chain: "")
    monkeypatch.setattr(paper_ledger, "settle", lambda: dict(status="current", pending=0, open_positions=0))
    monkeypatch.setattr(empirical_tracker, "EmpiricalTracker", lambda: SimpleNamespace(
        auto_settle_ledger=lambda **kw: {"newly_settled": 0, "total_settled": 0, "total_records": 0}))
    monkeypatch.setattr(om, "OmniMasterOrchestrator", lambda **kw: SimpleNamespace(run_cycle=lambda: outcome))
    assert cron.run_twse(force=True) == 1
    assert events == [("twse", 1)]

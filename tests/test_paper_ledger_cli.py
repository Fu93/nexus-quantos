"""Public CLI and the scheduler use the same isolated simulated ledger."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from taiwan_strategy.db import store
from taiwan_strategy.live import paper_ledger

ROOT = Path(__file__).resolve().parents[1]


def test_offline_cli_read_only_open_settle_and_refusal_to_overwrite(tmp_path):
    db = tmp_path / "research.sqlite"
    env = dict(os.environ, QUANTOS_STRATEGY_DB_PATH=str(db), QUANTOS_OFFLINE="1", PYTHONUTF8="1")

    def invoke(*args, status=0):
        result = subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "paper-ledger", *args], cwd=tmp_path,
            env=env, capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == status, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    assert invoke("status")["status"] == "unfunded" and not db.exists()
    assert invoke("open", "--cash", "nan", status=1)["status"] == "error" and not db.exists()
    opened = invoke("open", "--cash", "5000")
    assert opened["status"] == "current" and opened["balance"]["total_equity"] == 5000
    assert invoke("open", "--cash", "6000", status=1)["message"] == "EXISTING_PAPER_LEDGER"
    settled = invoke("settle")
    assert settled["newly_closed"] == 0 and settled["balance"] == opened["balance"]


def test_existing_pending_and_complete_orders_are_reported_separately(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_FILE", tmp_path / "ledger.db")
    store.init_database()
    store.insert_trade_record(dict(date="2026-10-21", stock_id="2330", quantity=9, position_value=900, long=1))
    store.insert_trade_record(dict(date="2026-10-21", stock_id="2603", quantity=1, entry_price=101))
    store.insert_trade_record(dict(date="2026-10-21", stock_id="2454", quantity=1, entry_price=510, exit_price=520))
    state = paper_ledger.status()
    assert state["status"] == "legacy" and state["reserved_cash"] == 920
    assert state["open_positions"] == state["closed"] == state["pending"] == 1
    assert state["unresolved_orders"][0]["code"] == "2330"
    assert paper_ledger.settle() == state


@pytest.mark.parametrize("chain,account,rc,expected", [
    ("ok", "current", 0, 0), ("ok", "unfunded", 0, 0), ("ok", "legacy", 0, 0),
    ("ok", "needs_settlement", 0, 1), ("error", "current", 0, 1),
    ("crash", "current", 0, 1), ("ok", "crash", 0, 1), ("ok", "current", 124, 124),
])
def test_daily_run_records_one_accurate_heartbeat_and_settles_first(monkeypatch, chain, account, rc, expected):
    import cron_runner as cron
    from core import daily_data_chain, empirical_tracker, omni_master_orchestrator

    events = []

    def run_chain(**kwargs):
        events.append("chain")
        if chain == "crash":
            raise OSError("cannot read")
        return {"summary": {"error": int(chain == "error")}}

    def settle():
        events.append("settle")
        if account == "crash":
            raise ValueError("account unavailable")
        return dict(status=account, pending=0, open_positions=0)

    def launch(name, command, *, heartbeat):
        assert name == "twse" and not heartbeat and "--force" in command
        assert ("--no-paper" in command) == (chain != "ok" or account != "current")
        events.append("scan")
        return rc

    monkeypatch.setattr(cron, "log", lambda *a: None)
    monkeypatch.setattr(cron, "run_target", launch)
    monkeypatch.setattr(cron, "_write_heartbeat", lambda name, rc: events.append((name, rc)))
    monkeypatch.setattr(daily_data_chain, "run_daily_chain", run_chain)
    monkeypatch.setattr(daily_data_chain, "format_report", lambda data: "")
    monkeypatch.setattr(paper_ledger, "settle", settle)
    monkeypatch.setattr(empirical_tracker, "EmpiricalTracker", lambda: SimpleNamespace(
        auto_settle_ledger=lambda **kw: {"newly_settled": 0, "total_settled": 0, "total_records": 0}))
    monkeypatch.setattr(omni_master_orchestrator, "OmniMasterOrchestrator",
                        lambda **kw: SimpleNamespace(run_cycle=lambda: {"execution_status":"SKIPPED"}))
    assert cron.run_twse(force=True) == expected
    assert events == ["chain", "settle", "scan", ("twse", expected)]


def test_scan_subprocess_return_code_reaches_the_cli(monkeypatch):
    import main

    def child(cmd, timeout):
        assert "--no-paper" in cmd and "--codes" in cmd
        return SimpleNamespace(returncode=7)

    monkeypatch.setattr(main.subprocess, "run", child)
    with pytest.raises(SystemExit) as failure:
        main.cmd_dashboard(SimpleNamespace(codes="2330", top=3, force=True, no_paper=True))
    assert failure.value.code == 7

"""A persisted paper snapshot replaces one complete settled account, or nothing."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Barrier

import pytest

from core.oms.router import PaperBrokerClient


def legacy():
    return {
        "version": 1, "initial_equity": 1_000_000, "cash": 750_000, "high_water_mark": 1_250_000,
        "realized_pnl_twd": -125.5, "positions": {"2330": {"shares": 1000, "avg_cost": 250, "last_price": 248}},
    }


def snapshot(broker):
    return broker.get_account_summary(), broker.get_orders(), broker.get_audit_journal()


@pytest.mark.parametrize("change", [
    {"version": True}, {"version": 1.2}, {"cash": True}, {"cash": "750000"},
    {"initial_equity": 0}, {"high_water_mark": 999_999}, {"deficit_liability_twd": -1},
    {"realized_pnl_twd": float("nan")}, {"positions": []}, {"positions": {"": {}}},
    {"market": "US"}, {"orders": [{}]}, {"cash": 10 ** 400},
])
def test_corrupt_account_does_not_replace_a_running_account(change, tmp_path):
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps({**legacy(), **change}))
    account = PaperBrokerClient()
    account.submit_order(symbol="2603", price=262, shares=30)
    before = snapshot(account)
    with pytest.raises(ValueError, match="paper ledger corrupt"):
        account.load_state(path)
    assert snapshot(account) == before


@pytest.mark.parametrize("change", [
    {"shares": "1000"}, {"shares": 1000.5}, {"shares": True}, {"shares": 0}, {"shares": 10 ** 400},
    {"lots": False}, {"lots": 0}, {"side": "SHORT"}, {"side": "unknown"},
    {"avg_cost": 0}, {"avg_cost": True}, {"last_price": -100}, {"last_price": None},
    {"last_price": 1e307}, {"margin_deposit": 1}, {"margin_deposit": float("inf")},
    {"asset_class": "TAIFEX_FUTURE"},
])
def test_corrupt_holding_cannot_appear_in_valuation(change, tmp_path):
    item = legacy()
    item["positions"]["2330"].update(change)
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(item))
    account = PaperBrokerClient()
    before = snapshot(account)
    with pytest.raises(ValueError, match="paper ledger corrupt"):
        account.load_state(path)
    assert snapshot(account) == before


def test_duplicate_fields_and_malformed_contracts_fail_closed(tmp_path):
    path = tmp_path / "ledger.json"
    data = legacy()
    account = PaperBrokerClient()
    for content in [
        '[]', 'null', '{"cash":123,' + json.dumps(data)[1:],
        json.dumps(data).replace('"shares":', '"shares":10, "shares":'),
        json.dumps(data).replace('2330', '2330.TW'),
        json.dumps(data).replace('"last_price": 248', '"lots": 1'),
        json.dumps(data).replace('2330', 'TXF'),
        json.dumps({**data, "positions": {"MTX": {
            "shares": 510, "last_price": 22000, "avg_cost": 22010, "margin_deposit": 75000,
        }}}),
    ]:
        path.write_text(content)
        with pytest.raises(ValueError):
            account.load_state(path)
    assert account.get_audit_journal()["total_events"] == 0


def test_old_snapshot_upgrades_on_save_and_rotates_session_on_restore(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(legacy()))
    ledger = PaperBrokerClient()
    old = ledger.paper_session
    ledger.submit_order(symbol="2603", price=262, shares=100, request_id="one-ticket",
                        quote_date="2026-12-21", observed_close=262, paper_session=old)
    assert ledger.load_state(path)
    assert ledger.get_orders() == [] and ledger.paper_session != old
    assert ledger.get_account_summary()["total_equity_twd"] == 998_000
    assert ledger.get_held_shares("2330") == 1000
    assert ledger.get_audit_journal()["total_events"] == 2
    with pytest.raises(ValueError, match="PAPER_SESSION_CHANGED"):
        ledger.submit_order(symbol="2603", price=262, shares=100, request_id="one-ticket", paper_session=old)
    assert json.loads(path.read_bytes())["version"] == 1
    ledger.save_state(path)
    saved = json.loads(path.read_bytes())
    assert saved["version"] == ledger.LEDGER_VERSION and saved["market"] == "TWSE"
    assert saved["saved_at"].endswith("+08:00")
    assert "paper_session" not in saved and len(saved["revision"]) == 32
    with pytest.raises(ValueError, match="market mismatch"):
        PaperBrokerClient(market_spec="US").load_state(path)
    current = PaperBrokerClient()
    assert current.load_state(path) and current.positions == ledger.positions


def test_open_orders_cannot_be_lost_or_transferred_on_a_checkpoint(tmp_path):
    path = tmp_path / "balances.json"
    ledger = PaperBrokerClient()
    ledger.save_state(path)
    original = path.read_bytes()
    live = ledger.submit_order(symbol="2603", price=262, lots=1, order_type="TWAP")
    before = snapshot(ledger)
    for operation in (ledger.save_state, ledger.load_state):
        with pytest.raises(ValueError, match="PAPER_ORDERS_OPEN"):
            operation(path)
        assert snapshot(ledger) == before and path.read_bytes() == original
    ledger.cancel_order(live["order_id"])
    ledger.save_state(path)
    assert ledger.load_state(path)


def test_no_lost_updates_when_independent_clients_race(tmp_path):
    path = tmp_path / "nested" / "balances.json"
    PaperBrokerClient().save_state(path)
    barrier = Barrier(8)

    def race(i):
        ledger = PaperBrokerClient()
        assert ledger.load_state(path)
        order = ledger.submit_order(symbol="2330", action="BUY", price=100, shares=i)
        assert order["status"] == "FILLED"
        barrier.wait(timeout=15)
        try:
            ledger.save_state(path)
        except ValueError as exc:
            assert "PAPER_LEDGER_CONFLICT" in str(exc)
            return None
        return (i, ledger.cash)

    with ThreadPoolExecutor(max_workers=8) as pool:
        winners = [r for r in pool.map(race, range(1, 9)) if r]
    assert len(winners) == 1
    check = PaperBrokerClient()
    with pytest.raises(ValueError, match="CONFLICT"):
        check.save_state(path)
    assert check.load_state(path)
    assert (check.get_held_shares("2330"), check.cash) == winners[0]
    path.unlink()
    with pytest.raises(ValueError, match="MISSING"):
        check.load_state(path)
    with pytest.raises(ValueError, match="CONFLICT"):
        check.save_state(path)
    assert not path.exists()


def test_invalid_in_memory_values_and_interrupted_write_leave_file_intact(tmp_path, monkeypatch):
    ledger = PaperBrokerClient()
    path = tmp_path / "balances.json"
    ledger.save_state(path)
    before = path.read_bytes()
    initial_files = set(tmp_path.iterdir())
    ledger.cash = float("nan")
    with pytest.raises(ValueError, match="finite"):
        ledger.save_state(path)
    ledger.cash = 850000
    with monkeypatch.context() as patch:
        def interrupt(*args):
            raise OSError("disk error")
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(OSError, match="disk error"):
            ledger.save_state(path)
    assert path.read_bytes() == before and set(tmp_path.iterdir()) == initial_files
    ledger.save_state(path)
    assert json.loads(path.read_bytes())["cash"] == 850000


def test_audit_write_failure_cannot_publish_restored_balances(tmp_path):
    journal = tmp_path / "journal.jsonl"
    ledger = PaperBrokerClient(journal_path=journal)
    path = tmp_path / "balances.json"
    path.write_text(json.dumps(legacy()))
    before = snapshot(ledger)
    journal.mkdir()
    with pytest.raises(OSError):
        ledger.load_state(path)
    assert snapshot(ledger) == before
    journal.rmdir()
    assert ledger.load_state(path)
    assert ledger.get_audit_journal()["total_events"] == 1

@pytest.mark.parametrize("field", ["revision", "saved_at", "market", "deficit_liability_twd", "lots", "side"])
def test_latest_format_never_silently_downgrades_partial_records(tmp_path, field):
    path = tmp_path / "account.json"
    writer = PaperBrokerClient()
    writer.submit_order(symbol="2330", price=100, shares=1234)
    writer.save_state(path)
    data = json.loads(path.read_bytes())
    if field in data:
        del data[field]
    else:
        del data["positions"]["2330"][field]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        PaperBrokerClient().load_state(path)


def test_long_short_odd_lot_and_contract_roundtrip(tmp_path):
    path = tmp_path / "account.json"
    writer = PaperBrokerClient(initial_cash=100_000_000)
    for code, price, shares, side in (
        ("2330", 901, 1234, "BUY"), ("2603", 260, 2000, "SHORT_SELL"),
        ("TXF", 22000, 1000, "BUY"), ("MTX", 22000, 3000, "SHORT_SELL"),
    ):
        assert writer.submit_order(symbol=code, price=price, shares=shares, action=side)["status"] == "FILLED"
    writer.update_mark_to_market({"2330": 925, "2603": 261, "MTX": 21900, "TXF": 22100})
    writer.save_state(path)
    reader = PaperBrokerClient()
    assert reader.load_state(path)
    before, after = writer.get_account_summary(), reader.get_account_summary()
    assert before.pop("paper_session") != after.pop("paper_session")
    assert before == after
    assert reader.positions["2330"]["lots"] == 1 and reader.get_held_shares("2330") == 1234

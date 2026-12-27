"""Only complete, reconciled paper trades drive the new-entry limits."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from core.oms import risk_gate
from core.oms.order import OrderAction
from core.oms.router import PaperBrokerClient

DAY = datetime(2026, 12, 21, 15, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture
def clock(monkeypatch):
    values = [DAY]
    monkeypatch.setattr(risk_gate, "market_now", lambda: values[0])
    return values


def trade(account, side, price=262, symbol="2603", shares=1000, reject=None, **kwargs):
    result = account.submit_order(symbol=symbol, action=side, price=price, shares=shares, **kwargs)
    if reject:
        assert result["status"] == "REJECTED" and reject in result["error_reason"], result
    else:
        assert result["status"] == "FILLED", result
    return result


def status(account):
    return account.get_account_summary()["loss_control"]


def losses(account, n=3):
    for _ in range(n):
        trade(account, "BUY")
        trade(account, "SELL")


def restore(account, dest):
    account.save_state(dest)
    reader = PaperBrokerClient()
    assert reader.load_state(dest)
    return reader


def test_same_price_costs_count_and_lock_expires_at_exact_deadline(clock, tmp_path):
    account = PaperBrokerClient()
    before = account.snapshot_buy_capacity("2603", 251.5, 262)
    losses(account)
    assert before["max_buy_lots"] == 7
    assert status(account) == {
        "consecutive_losses": 3, "consecutive_wins": 0,
        "entry_locked_until": (DAY + timedelta(days=1)).isoformat(), "entry_size_multiplier": 0.,
    }
    assert account.cash == pytest.approx(10_000_000 - 1234.02 * 3)
    loaded = restore(account, tmp_path / "broker.json")
    assert status(loaded) == status(account)
    clock[0] = DAY + timedelta(days=1, microseconds=-1)
    for side in ("BUY", "SHORT_SELL"):
        trade(loaded, side, 100, "2330", reject="CONSECUTIVE_LOSS_LOCKOUT")
    assert not loaded.positions and loaded.cash == account.cash
    assert loaded.snapshot_buy_capacity("2603", 251.5, 262) == {
        "max_buy_lots": 0, "limiting_gate": "REJECT_CONSECUTIVE_LOSS_LOCKOUT",
    }
    clock[0] += timedelta(microseconds=1)
    assert status(loaded)["entry_locked_until"] is None
    trade(loaded, "BUY", 100)
    trade(loaded, "SELL", 101)
    assert status(loaded)["entry_size_multiplier"] == 1


def test_reduced_caps_match_previews_retries_and_partial_lots(clock):
    account = PaperBrokerClient()
    losses(account, 2)
    assert status(account)["entry_size_multiplier"] == .60
    assert account.snapshot_buy_capacity("2603", 251.5, 262)["max_buy_lots"] == 4
    trade(account, "BUY", shares=5000, reject="POSITION_LIMIT")
    trade(account, "SHORT_SELL", shares=5000, reject="POSITION_LIMIT")
    trade(account, "BUY", 15, "2317", shares=30001, reject="SIZE_LIMIT")
    trade(account, "BUY", 15, "2317", shares=30000)
    assert status(account)["consecutive_losses"] == 2
    result = trade(account, "SELL", 15, "2317", shares=30000)
    assert account._execute_paper_match(account.orders[result["order_id"]])
    assert status(account)["consecutive_losses"] == 3


@pytest.mark.parametrize("side,closing,code,price,exit_price", [
    ("BUY", "SELL", "2330", 100, 100),
    ("SHORT_SELL", "BUY_TO_COVER", "2330", 100, 100),
    ("BUY", "SELL", "TXF", 22000, 22001),
    ("SHORT_SELL", "BUY_TO_COVER", "TXF", 22000, 21999),
    ("BUY", "SELL", "MTX", 22000, 22002),
    ("SHORT_SELL", "BUY_TO_COVER", "MTX", 22000, 21998),
])
def test_entry_fees_are_part_of_the_outcome_even_after_restart(tmp_path, side, closing, code, price, exit_price):
    account = PaperBrokerClient()
    trade(account, side, price, code)
    loaded = restore(account, tmp_path / "ledger.json")
    trade(loaded, closing, exit_price, code)
    assert loaded.cash < loaded.initial_equity
    assert status(loaded)["consecutive_losses"] == 1
    assert status(loaded)["consecutive_wins"] == 0


def test_partial_exits_scale_in_and_marks_do_not_count_as_trades(clock, tmp_path):
    account = PaperBrokerClient()
    trade(account, "BUY", 100, shares=3000)
    account.update_mark_to_market({"2603": 99})
    trade(account, "SELL", 99, shares=1000)
    trade(account, "SELL", 99, shares=1000)
    trade(account, "BUY", 98)
    assert status(account)["consecutive_losses"] == 0
    loaded = restore(account, tmp_path / "ledger.json")
    fork = loaded.preview_account()
    trade(fork, "SELL", 97, shares=2000)
    assert status(fork)["consecutive_losses"] == 1
    assert status(loaded)["consecutive_losses"] == 0
    trade(loaded, "SELL", 103, shares=2000)
    assert status(loaded)["consecutive_wins"] == 1 and loaded.cash > 10_000_000
    assert status(loaded)["consecutive_losses"] == 0


def test_lock_allows_selling_and_covering_but_a_profitable_exit_does_not_clear_it(clock, tmp_path):
    account = PaperBrokerClient()
    trade(account, "BUY", 100, "2317", 3000)
    trade(account, "SHORT_SELL", 100, "2330", 1000)
    losses(account)
    until = status(account)["entry_locked_until"]
    trade(account, "SELL", 102, "2317")
    trade(account, "BUY_TO_COVER", 99, "2330")
    trade(account, "SELL", 101, "2317", 2000)
    assert not account.positions and status(account)["consecutive_wins"] == 2
    loaded = restore(account, tmp_path / "book.json")
    assert status(loaded)["entry_locked_until"] == until
    trade(loaded, "BUY", 100, "2454", reject="CONSECUTIVE_LOSS_LOCKOUT")


def test_forced_liquidation_closes_once(clock):
    account = PaperBrokerClient(initial_cash=310_000.)
    trade(account, "BUY", 22000, "TXF")
    account.update_mark_to_market({"TXF": 20700})
    assert status(account)["consecutive_losses"] == 0
    assert account.enforce_margin()["liquidated_count"] == 1
    assert account.enforce_margin()["liquidated_count"] == 0
    assert status(account)["consecutive_losses"] == 1 and not account._open_trades


def test_short_freeze_survives_long_wins_and_save(clock, tmp_path):
    account = PaperBrokerClient()
    for close in (101, 101, 98, 101, 101):
        trade(account, "SHORT_SELL", 100)
        trade(account, "BUY_TO_COVER", close)
    for _ in range(12):
        trade(account, "BUY", 100)
        trade(account, "SELL", 101)
    loaded = restore(account, tmp_path / "broker.json")
    trade(loaded, "SHORT_SELL", 100, reject="STREAK_FROZEN")
    trade(loaded, "SHORT_SELL", 100, "2330")
    clock[0] = DAY + timedelta(days=7)
    trade(loaded, "SHORT_SELL", 100)


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_positions_are_not_credited_with_invented_outcomes(version, tmp_path):
    source = PaperBrokerClient()
    trade(source, "BUY")
    path = tmp_path / "legacy.json"
    source.save_state(path)
    old = json.loads(path.read_text())
    old.pop("open_trades")
    old.pop("loss_control")
    old["version"] = version
    path.write_text(json.dumps(old))
    account = PaperBrokerClient()
    assert account.load_state(path)
    account = restore(account, path)
    trade(account, "SELL", 260)
    assert account.cash < 10_000_000 and status(account)["consecutive_losses"] == 0
    losses(account, 1)
    assert status(account)["consecutive_losses"] == 1


@pytest.mark.parametrize("key,value", [
    ("losses", -1), ("wins", True), ("wins", 4), ("until", None),
    ("until", "2027-01-01"), ("short_exits", []), ("short_exits", {"2603": []}),
    ("short_exits", {"2603": [{}]}), ("short_exits", {"2603": [
        {"return_pct": float("nan"), "settled_at": DAY.isoformat(), "reason": "CLOSED"}]}),
])
def test_incomplete_lock_state_never_replaces_a_working_account(clock, tmp_path, key, value):
    path = tmp_path / "bad.json"
    initial = PaperBrokerClient()
    losses(initial)
    initial.save_state(path)
    data = json.loads(path.read_text())
    data["loss_control"][key] = value
    path.write_text(json.dumps(data))
    running = PaperBrokerClient()
    trade(running, "BUY", 100, "2454")
    before = running.get_account_summary(), running.get_audit_journal()
    with pytest.raises(ValueError, match="corrupt"):
        running.load_state(path)
    assert (running.get_account_summary(), running.get_audit_journal()) == before


@pytest.mark.parametrize("key,bad", [
    ("net", float("inf")), ("side", "SHORT"), ("entry_value", 0),
    ("shares", 1500), ("shares", True), ("typo", 1),
])
def test_open_trade_must_reconcile_with_saved_holdings(tmp_path, key, bad):
    account = PaperBrokerClient()
    trade(account, "BUY")
    dest = tmp_path / "paper.json"
    account.save_state(dest)
    data = json.loads(dest.read_text())
    data["open_trades"]["2603"][key] = bad
    dest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="corrupt"):
        PaperBrokerClient().load_state(dest)


def test_stale_working_entry_and_risk_reduction_override_cannot_bypass_lock(clock):
    broker = PaperBrokerClient()
    pending = broker.submit_order(symbol="2454", action="BUY", price=100, lots=1, order_type="TWAP")
    assert pending["status"] == "SUBMITTED"
    losses(broker)
    prior = broker.cash
    assert not broker._execute_paper_match(broker.orders[pending["order_id"]])
    assert not broker.positions and broker.cash == prior
    gate = broker.risk_gate.streak_gate
    assert gate.evaluate_streak_risk("2454", OrderAction.BUY, allow_risk_reducing=True)["blocked"]


def test_neutral_trade_invalid_pnl_and_mixed_time_zones(clock):
    gate = risk_gate.StreakRiskGate()
    for _ in range(3):
        gate.record_settled_trade("2330", "LONG", -1, settled_at=DAY.replace(tzinfo=None))
    gate.record_settled_trade("2330", "LONG", 0, settled_at=DAY.astimezone(timezone.utc))
    assert gate.status()["consecutive_wins"] == gate.status()["consecutive_losses"] == 0
    assert gate.evaluate_streak_risk("2330", OrderAction.BUY, current_time=DAY.astimezone(timezone.utc))["blocked"]
    with pytest.raises(ValueError):
        gate.record_settled_trade("2330", "LONG", float("nan"))
    with pytest.raises(ValueError):
        gate.record_settled_trade("", "SHORT", .9)
    with pytest.raises(ValueError):
        gate.record_settled_trade("2330", "LONG", -.5, settled_at="today")

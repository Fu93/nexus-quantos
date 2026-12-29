"""Exercise paper-only triggers with repeated or inadmissible observations."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
import time

from fastapi.testclient import TestClient
import pytest

from core.oms.defense_listener import RealtimeDefenseListener, RealtimeEntryTriggerListener
from core.oms.router import PaperBrokerClient
from core.streaming_ipc_gateway import StreamingIPCGateway


def event(**changes):
    return {"symbol": "2330", "price": 1010, "vol_pace": 1.4, "timestamp_ns": time.time_ns(), **changes}


@pytest.fixture
def pending():
    account = PaperBrokerClient(initial_cash=5_000_000)
    listener = RealtimeEntryTriggerListener(account)
    candidate = listener.register_candidate(
        "2330", entry_trigger=1005, stop_price=990, suggested_shares=100, min_volume_pace=1.2
    )
    return account, listener, candidate


def test_one_print_cannot_multiply_a_paper_position(pending):
    account, listener, candidate = pending
    tick = event()
    records = listener.process_batch_ticks([tick, tick, {**tick, "symbol": "2330.TW"}])
    assert len(records) == 1 and records[0]["shares"] == 100
    assert account.positions["2330"]["shares"] == 100
    assert candidate.is_triggered and not candidate._in_flight
    assert not listener.process_batch_ticks([event()])
    assert listener.get_telemetry()["total_entries_fired"] == 1


def test_parallel_batches_reserve_a_candidate_exactly_once(pending):
    account, listener, _ = pending
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: listener.process_batch_ticks([event(), event()]), range(64)))
    assert sum(len(items) for items in results) == 1 and account.positions["2330"]["shares"] == 100


def test_latest_eligible_price_beats_reordered_or_stale_crossing(pending):
    account, listener, candidate = pending
    now = time.time_ns()
    older = event(timestamp_ns=now-100_000)
    latest = event(timestamp_ns=now, price=990, ask1=1010)
    assert not listener.process_batch_ticks([latest, older])
    assert not listener.process_batch_ticks([older])
    assert not listener.process_batch_ticks([event(), event(vol_pace=0.4)])
    assert not listener.process_batch_ticks([event(price=990, ask1=1010)])
    assert not account.positions and not candidate.is_triggered
    assert listener.process_tick(event())["shares"] == 100


@pytest.mark.parametrize("bad", [
    {"is_simulated": True}, {"is_simulated": "false"}, {"source": "CLIENT_REPLAY"},
    {"data_quality": "SIMULATED"}, {"source": "EOD_SNAPSHOT"}, {"is_live": False}, {"is_stale": True},
    {"msg_type": 2}, {"msg_type": 3}, {"msg_type": 4}, {"msg_type": 5}, {"msg_type": 6},
    {"msg_type": True}, {"price": float("nan")}, {"price": float("inf")}, {"price": 0},
    {"timestamp_ns": 0}, {"timestamp_ns": True}, {"timestamp_ns": 100},
    {"vol_pace": float("nan")}, {"ask1": -1}, {"ask1": 499, "bid1": 500}, {"obi": 2},
    {"bid_vol1": -1}, {"volume": None}, {"symbol": None},
])
def test_bad_inputs_cannot_move_either_trigger_or_extrema(pending, bad):
    account, listener, candidate = pending
    assert listener.process_tick(event(**bad)) is None
    assert not candidate.is_triggered and not account.positions
    defense = RealtimeDefenseListener(account)
    pos = defense.register_position("2330", shares=1000, atr_14=10, entry_price=1005, initial_stop=995, tp1_price=1035, entry_low=995)
    payload = event(**{"price": 980, "pace_ratio": 2.5, **bad})
    assert defense.process_tick(payload) is defense.inspect_watchdog(payload) is None
    assert not pos.is_triggered and not pos.is_aborted and pos.peak_high == 1005


def test_mbo_slot_never_touches_an_open_paper_position():
    account = PaperBrokerClient(initial_cash=5_000_000)
    assert account.submit_order(symbol="2330", action="BUY", price=500, lots=1)["status"] == "FILLED"
    slots = [event(msg_type=i, price=480) for i in (2, 3, 4, 5, 6)]
    slots.extend([{"msg_type": 1, "price": 480, "symbol": "2330"}, event(price=480),
                  event(msg_type=1, price=480, is_simulated=True)])
    buffer = SimpleNamespace(read_latest_slots=lambda max_count: list(slots))
    defense = RealtimeDefenseListener(account, shm_buffer=buffer)
    pos = defense.register_position("2330", shares=1000, atr_14=10, entry_price=500, initial_stop=490, tp1_price=525)
    assert defense.poll_once() and not pos.is_triggered and account.positions["2330"]["shares"] == 1000
    slots[:] = [event(msg_type=1, price=480)]
    assert defense.poll_once() and pos.is_triggered and "2330" not in account.positions


def test_replay_has_no_shared_memory_publisher_and_is_labelled_on_readback(monkeypatch):
    from api.services.terminal_lakehouse_service import TerminalLakehouseService as lake
    from app import app

    monkeypatch.setattr(lake, "_mbo_engines", {})
    monkeypatch.setattr(lake, "get_shm_ring_buffer", lambda: pytest.fail("Attached replay to market channel"))
    client = TestClient(app)
    base = "/api/terminal/mbo/"
    added = client.post(base + "order_event", json={
        "symbol": "2330", "order_id": 1, "price": 2000, "volume": 10, "action": 1,
    }).json()
    for item in (added, client.get(base + "reconstructed_book/2330").json(),
                 client.get(base + "queue_position/2330/1").json()):
        assert item["is_simulated"] and not item["is_live"] and item["source"] == "CLIENT_REPLAY"
    assert lake.get_mbo_reconstructor("2330").ipc_buffer is None


def test_typed_local_replay_never_loses_its_simulation_flag():
    writes = []
    gateway = StreamingIPCGateway(enable_shm=False, use_zmq=False, buffer_capacity=8)
    gateway.shm_buffer = SimpleNamespace(write_slot=lambda **kwargs: writes.append(kwargs), close=lambda: None)
    consumer = gateway.create_subscriber_client()
    try:
        gateway.publish_tick("2330", 1000, 10, is_simulated=True)
        gateway.publish_tick("2330", 1010, 20, is_simulated=False)
        with pytest.raises(ValueError):
            gateway.publish_tick("2330", 1050, 100, is_simulated="false")
        assert [e["is_simulated"] for e in consumer.poll_ticks()] == [True, False]
        assert len(writes) == 1 and writes[0]["price"] == 1010 and writes[0]["msg_type"] == 1
    finally:
        gateway.close()


def test_capital_inputs_are_required_and_reservation_recovers(pending):
    account, listener, candidate = pending
    listener.broker_client = SimpleNamespace(submit_order=lambda **kwargs: pytest.fail("Missing capital"))
    assert listener.process_tick(event()) is None and not candidate._in_flight
    listener.broker_client = account
    original = account.cash
    account.cash = float("nan")
    assert listener.process_tick(event()) is None and not candidate._in_flight
    account.cash = original
    assert listener.process_tick(event())["shares"] == 100


def test_allocator_error_and_duplicate_decisions_cannot_strand_or_double_fill(pending):
    account, listener, candidate = pending
    allocate = listener.capital_allocator.allocate_batch
    listener.capital_allocator.allocate_batch = lambda **kw: 1 / 0
    with pytest.raises(ZeroDivisionError):
        listener.process_tick(event())
    assert not candidate._in_flight and not candidate.is_triggered
    listener.capital_allocator.allocate_batch = lambda **kw: [replace(allocate(**kw)[0], allocated_shares=101)]
    assert listener.process_tick(event()) is None and not account.positions
    listener.capital_allocator.allocate_batch = lambda **kw: allocate(**kw) * 2
    assert listener.process_tick(event())["shares"] == 100 and account.positions["2330"]["shares"] == 100


@pytest.mark.parametrize("patch", [
    {"symbol": " "}, {"suggested_shares": True}, {"suggested_shares": 10.5}, {"action": "SELL"},
    {"action": "SHORT_SELL"}, {"entry_trigger": 0}, {"stop_price": 1005},
    {"win_rate": float("nan")}, {"min_volume_pace": -1},
])
def test_invalid_configuration_cannot_replace_watched_symbol(pending, patch):
    _, listener, candidate = pending
    config = {"symbol": "2330", "entry_trigger": 1005, "stop_price": 990, "suggested_shares": 100}
    with pytest.raises(ValueError):
        listener.register_candidate(**{**config, **patch})
    assert listener.pending_entries == {"2330": candidate}


def test_short_breakout_uses_the_print_and_does_not_count_a_bid_only(pending):
    account, listener, _ = pending
    listener.unregister_candidate("2330.TW")
    candidate = listener.register_candidate("2330.TW", entry_trigger=500, stop_price=515,
                                            suggested_shares=1000, action="SHORT_SELL")
    assert not listener.process_tick(event(price=505, bid1=500))
    assert not listener.process_tick(event(price=500, vol_pace=0.5))
    result = listener.process_batch_ticks([event(price=500), event(price=500)])
    assert len(result) == 1 and result[0]["action"] == "SHORT_SELL" and candidate.is_triggered
    assert abs(account.positions["2330"]["shares"]) == 1000

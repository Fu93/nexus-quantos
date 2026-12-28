"""Order replay is an event-sourced price/time-priority simulation."""
from concurrent.futures import ThreadPoolExecutor
import itertools
import random
import struct
import uuid
from multiprocessing import shared_memory

from fastapi.testclient import TestClient
import pytest

from core.mbo_orderbook_engine import MBOOrderBookReconstructor
from core.shared_memory_ring_buffer import HEADER_SIZE, SLOT_SIZE, SharedMemoryRingBuffer


ADD, MODIFY, CANCEL, EXECUTE = 1, 2, 3, 4
BUY, SELL = 1, -1


@pytest.fixture
def book():
    return MBOOrderBookReconstructor("2330", enforce_tw_ticks=True)


def test_ofi_only_changes_on_order_events(book):
    assert book.get_l2_snapshot().ofi is None
    first = book.process_order_event(ADD, 1, BUY, 2000, 10)
    assert first.spread_ticks is first.mid_price is first.microprice is first.book_imbalance is None
    pair = book.process_order_event(ADD, 2, SELL, 2005, 5)
    assert pair.ofi is None and pair.spread_ticks == 1
    assert pair.mid_price == 2002.5 and pair.microprice == pytest.approx(2000 + 5 * 10/15)
    update = book.process_order_event(ADD, 3, BUY, 2000, 11)
    assert update.ofi == 11 and update.orders_in_book == 3
    reference = update.to_dict()
    update.last_event["filled"] = 900
    update.bids.clear()
    with ThreadPoolExecutor(max_workers=8) as workers:
        snapshots = workers.map(lambda n: book.get_l2_snapshot(n % 5 + 1).to_dict(), range(64))
        assert all(item == reference for item in snapshots)
    assert book.process_order_event(ADD, 4, BUY, 1995, 7).ofi == 0
    assert book.process_order_event(CANCEL, 2, SELL, 2005, 0).ofi is None
    assert book.process_order_event(ADD, 5, SELL, 2005, 10).ofi is None
    with pytest.raises(ValueError):
        book.get_l2_snapshot(0)


def test_size_reduction_holds_priority_increase_moves_to_back(book):
    book.process_order_event(ADD, 1, BUY, 2000, 10, timestamp_ns=110)
    book.process_order_event(ADD, 2, BUY, 2000, 12, timestamp_ns=110)
    book.process_order_event(MODIFY, 1, BUY, 2000, 5, timestamp_ns=120)
    assert book.get_queue_position(2)["volume_ahead"] == 5
    assert book.get_queue_position(1)["is_at_head"]
    assert book.process_order_event(MODIFY, 1, BUY, 2000, 8, timestamp_ns=130).bids[0].total_volume == 20
    assert book.get_queue_position(2)["is_at_head"]
    info = book.get_queue_position(1)
    assert info["orders_ahead"] == 1 and info["volume_ahead"] == 12 and info["queue_percentile"] == 60
    with pytest.raises(ValueError, match="PRIORITY"):
        book.process_order_event(EXECUTE, 1, BUY, 2000, 2, timestamp_ns=131)
    book.process_order_event(CANCEL, 2, BUY, 2000, 2, timestamp_ns=131)
    assert book.get_queue_position(1)["volume_ahead"] == 10
    book.process_order_event(MODIFY, 2, BUY, 0, 0, timestamp_ns=132)
    assert book.get_queue_position(1)["is_at_head"] and book.get_queue_position(2) is None
    s = book.process_order_event(EXECUTE, 1, BUY, 2000, 8, timestamp_ns=133)
    assert s.cumulative_volume == 8 and s.orders_in_book == 0 and s.last_trade_volume == 8
    assert s.last_event["resting"] == 0 and s.last_event["filled"] == 8


@pytest.mark.parametrize("side", [BUY, SELL])
def test_sweep_matches_best_prices_then_fifo_and_never_parks_market_remainder(book, side):
    book.process_order_event(ADD, 1, -side, 2000 + side*5, 10)
    book.process_order_event(ADD, 2, -side, 2000, 5)
    book.process_order_event(ADD, 3, -side, 2000, 7)
    partial = book.process_order_event(ADD, 4, side, 2000, 8)
    assert partial.last_event["filled"] == 8 and partial.cumulative_volume == 8
    assert book.get_queue_position(2) is None
    assert book.get_queue_position(3)["order_volume"] == 4
    assert book.get_queue_position(1)["order_volume"] == 10
    swept = book.process_order_event(ADD, 5, side, 0, 20, order_type=2)
    assert swept.cumulative_volume == 22 and swept.last_trade_price == 2000 + side*5
    assert swept.last_event["filled"] == 14 and swept.last_event["cancelled"] == 6
    assert swept.last_event["resting"] == 0 and not swept.bids and not swept.asks
    assert swept.microprice is swept.mid_price is swept.ofi is None


def test_crossing_limit_at_capacity_can_replace_existing_depth(book):
    book.MAX_ACTIVE_ORDERS = 1
    book.process_order_event(ADD, 1, SELL, 2000, 5)
    with pytest.raises(ValueError, match="CAPACITY"):
        book.process_order_event(ADD, 2, BUY, 1995, 10)
    snap = book.process_order_event(ADD, 2, BUY, 2005, 10)
    assert snap.cumulative_volume == 5 and snap.last_trade_price == 2000
    assert snap.bids[0].price == 2005 and snap.bids[0].total_volume == 5
    assert snap.last_event["resting"] == 5 and snap.last_event["cancelled"] == 0


@pytest.mark.parametrize("changes", [
    {"action": 0}, {"action": True}, {"side": False}, {"order_id": True}, {"order_id": 0},
    {"order_id": 2**63}, {"order_type": 3}, {"price": 0}, {"price": -5}, {"price": 2001},
    {"price": float("nan")}, {"price": float("inf")}, {"volume": True}, {"volume": 0}, {"volume": 1.1},
    {"volume": -1}, {"order_id": 1}, {"timestamp_ns": 0}, {"timestamp_ns": 9},
    {"action": CANCEL}, {"action": MODIFY}, {"action": EXECUTE}, {"timestamp_ns": 2**63},
    {"action": CANCEL, "order_id": 1, "volume": 11},
    {"action": EXECUTE, "order_id": 1, "volume": 11},
    {"action": EXECUTE, "order_id": 1, "price": 2005},
    {"action": EXECUTE, "order_id": 1, "volume": 0},
    {"action": EXECUTE, "order_id": 1, "side": SELL},
    {"action": MODIFY, "order_id": 1, "price": 2005},
])
def test_reject_before_changing_price_time_queue_or_matching_volume(book, changes):
    before = book.process_order_event(ADD, 1, BUY, 2000, 10, timestamp_ns=10).to_dict()
    payload = dict(action=ADD, order_id=2, side=BUY, price=2000, volume=3, timestamp_ns=20)
    with pytest.raises(ValueError):
        book.process_order_event(**{**payload, **changes})
    assert book.get_l2_snapshot().to_dict() == before
    assert book.get_queue_position(1)["total_level_volume"] == 10


def test_unchanged_binary_slot_size_and_cross_handle_readback():
    name = "quantos_test_" + uuid.uuid4().hex
    writer = SharedMemoryRingBuffer(name=name, capacity=4, create=True)
    try:
        reader = SharedMemoryRingBuffer(name=name)
        try:
            assert HEADER_SIZE == 64 and SLOT_SIZE == 128 and reader.total_size == 64 + 4*128
            engine = MBOOrderBookReconstructor("2330", ipc_buffer=writer)
            engine.process_order_event(ADD, 1, BUY, 2000, 10)
            engine.process_order_event(ADD, 2, SELL, 2005, 5)
            engine.process_order_event(ADD, 3, BUY, 2000, 11)
            engine.process_order_event(ADD, 4, BUY, 1995, 7)
            events = reader.read_latest_slots()
            assert [slot["ofi"] for slot in events] == [None, None, 11, 0]
            assert [slot["side"] for slot in events] == [BUY, SELL, BUY, BUY]
            assert reader.read_latest_slots() == []
        finally:
            reader.close()
    finally:
        writer.unlink()


def test_rejected_rest_event_cannot_reuse_or_change_an_order(monkeypatch):
    from api.services.terminal_lakehouse_service import TerminalLakehouseService as service
    from app import app

    monkeypatch.setattr(service, "_mbo_engines", {})
    client = TestClient(app)
    url = "/api/terminal/mbo/order_event"
    payload = {"symbol": "2330", "action": ADD, "order_id": 1, "side": BUY, "price": 2000, "volume": 12}
    assert client.post(url, json=payload).json()["last_event"]["resting"] == 12
    for patch, expected in [({}, 400), ({"volume": True}, 422), ({"order_id": 2**63}, 422),
                            ({"order_id": 2, "price": 2001}, 400), ({"action": EXECUTE, "volume": 13}, 400)]:
        assert client.post(url, json={**payload, **patch}).status_code == expected
    res = client.get("/api/terminal/mbo/reconstructed_book/2330").json()
    assert res["orders_in_book"] == 1 and res["bids"][0]["volume"] == 12
    assert res["source"] == "CLIENT_REPLAY" and res["ofi"] is res["microprice"] is None


def test_against_chronological_list_model_over_mixed_events(book):
    """Independent reference with no per-price queues or order-ID index."""
    rand = random.Random(276409)
    ids = itertools.count(1)
    resting = []
    total_filled = total_added = total_removed = 0
    for step in range(1200):
        if resting and rand.random() < 0.33:
            order = rand.choice(resting)
            oid, sign, price, qty = order
            if rand.random() < 0.5:
                decrease = rand.randint(1, qty)
                snap = book.process_order_event(CANCEL, oid, sign, price, decrease)
                order[3] -= decrease
                total_removed += decrease
            else:
                new = rand.randint(0, 30)
                snap = book.process_order_event(MODIFY, oid, sign, price, new)
                if new > qty:
                    resting.remove(order)
                    resting.append(order)
                    total_added += new - qty
                else:
                    total_removed += qty - new
                order[3] = new
            if order[3] == 0:
                resting.remove(order)
        else:
            oid, sign = next(ids), rand.choice([BUY, SELL])
            market = rand.random() < 0.15
            price = 0 if market else rand.randrange(1900, 2105, 5)
            qty = rand.randint(1, 30)
            snap = book.process_order_event(ADD, oid, sign, price, qty, 2 if market else 1)
            remaining = qty
            total_added += qty
            # Python's stable sort keeps arrival order at an equal price.
            eligible = [r for r in resting if r[1] == -sign and (market or sign * (price-r[2]) >= 0)]
            for other in sorted(eligible, key=lambda r: r[2]*sign):
                matched = min(other[3], remaining)
                other[3] -= matched
                remaining -= matched
                if not other[3]:
                    resting.remove(other)
                if not remaining:
                    break
            total_filled += qty - remaining
            if market:
                total_removed += remaining
            elif remaining:
                resting.append([oid, sign, price, remaining])
            assert snap.last_event["filled"] == qty - remaining
        assert snap.cumulative_volume == total_filled
        assert len(resting) == snap.orders_in_book
        assert sum(r[3] for r in resting) == total_added - total_removed - 2 * total_filled
        for direction, levels in [(BUY, snap.bids), (SELL, snap.asks)]:
            inventory = [r for r in resting if r[1] == direction]
            prices = sorted({r[2] for r in inventory}, reverse=direction == BUY)
            assert [row.price for row in levels] == prices[:5], step
            for row in levels:
                same = [r for r in inventory if r[2] == row.price]
                assert row.total_volume == sum(r[3] for r in same) and row.order_count == len(same)
                assert book.get_queue_position(same[0][0])["is_at_head"]
                assert book.get_queue_position(same[-1][0])["volume_ahead"] == sum(r[3] for r in same[:-1])

@pytest.mark.parametrize("mode", ["truncated", "magic", "capacity", "slots", "oversize"])
def test_reject_invalid_ring_and_keep_original_owner(mode):
    name = "quantos_test_" + uuid.uuid4().hex
    block = shared_memory.SharedMemory(name=name, create=True, size=32 if mode == "truncated" else 64+2*128)
    try:
        cap = {"capacity": 3, "oversize": 4}.get(mode, 2)
        struct.pack_into("<4sII", block.buf, 0, b"NOPE" if mode == "magic" else b"TWQ1",
                         cap, 127 if mode == "slots" else 128)
        for create in (True, False):
            with pytest.raises(ValueError):
                SharedMemoryRingBuffer(name=name, create=create)
        assert bytes(block.buf[:4]) == (b"NOPE" if mode == "magic" else b"TWQ1")
    finally:
        block.close()
        block.unlink()


def test_local_ring_reader_counts_gaps_and_skips_wrong_sequence_or_alias():
    name = "quantos_test_" + uuid.uuid4().hex
    writer = SharedMemoryRingBuffer(name=name, capacity=3, create=True)
    try:
        reader = SharedMemoryRingBuffer(name=name, capacity=2, create=True)
        try:
            assert not reader.is_owner and reader.capacity == 4
            for invalid in ("", "2330\x00", "0"*15, "23三30"):
                with pytest.raises(ValueError):
                    writer.write_slot(1, invalid, 100, 1)
            for i in range(6):
                writer.write_slot(1, "2330", 100, 10+i)
            # Seq 0 and 1 overwritten. Corrupt seq 3 and the symbol for seq 4.
            struct.pack_into("<Q", writer.shm.buf, HEADER_SIZE+3*SLOT_SIZE, 7)
            struct.pack_into("B", writer.shm.buf, HEADER_SIZE+18, 255)
            assert [t["seq"] for t in reader.read_latest_slots(2)] == [2]
            assert [t["volume"] for t in reader.read_latest_slots()] == [15]
            assert reader.get_stats()["local_dropped"] == 4
            assert reader.get_stats()["unprocessed_backlog"] == 0
            assert writer.get_stats()["local_dropped"] == 0
        finally:
            reader.close()
    finally:
        writer.unlink()

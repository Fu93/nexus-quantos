# -*- coding: utf-8 -*-
"""
core/shared_memory_ring_buffer.py
================================================================================
Ultra-Low Latency Shared Memory IPC RingBuffer for Market-by-Order (MBO) Streams.
================================================================================
Key Capabilities:
1. Fixed-width binary records via multiprocessing.shared_memory.
2. A single producer publishes to a power-of-two ring. Readers keep private offsets.
3. Fixed 128-byte slots. A reserved flag distinguishes missing OFI from zero.
"""

import time
import struct
from typing import Dict, Any, List, Optional
from multiprocessing import shared_memory

# Binary Header: 64 bytes
# 4s (magic: b"TWQ1")
# I  (capacity: uint32)
# I  (slot_size: uint32, 128)
# Q  (write_seq: uint64)
# Q  (read_seq: uint64)
# Q  (total_dropped: uint64)
# I  (writers_count: uint32)
# 24s (padding to 64 bytes)
HEADER_FORMAT = "<4sIIQQQI24s"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
MAGIC = b"TWQ1"

# Binary Slot: 128 bytes
# Q  (seq: uint64)
# q  (timestamp_ns: int64)
# B  (msg_type: uint8 -> 1=TICK, 2=MBO_ADD, 3=MBO_MODIFY, 4=MBO_CANCEL, 5=MBO_EXEC, 6=L2_DEPTH)
# b  (side: int8 -> 1=BUY, -1=SELL, 0=NONE)
# 14s (symbol: null-padded, e.g. "2330.TW\x00")
# d  (price: float64)
# q  (volume: int64)
# q  (order_id: int64)
# i  (queue_pos: int32)
# d  (bid1: float64)
# d  (ask1: float64)
# q  (bid_vol1: int64)
# q  (ask_vol1: int64)
# d  (ofi: float64)
# 28s (reserved/aux padding to 128 bytes). Legacy slots have zero padding.
_NO_OFI = b"NO_OFI".ljust(28, b"\x00")
SLOT_FORMAT = "<QqBb14sdqqiddqqd28s"
SLOT_SIZE = struct.calcsize(SLOT_FORMAT)
# 2026-10-10 修復: 這是跨程序共享記憶體的 ABI 不變量, 卻用模組層 assert 表達 ——
# `python -O` 會 strip 掉 assert, 屆時任何 struct 佈局漂移都不會報錯, 只會讓
# 生產者/消費者對同一段記憶體各讀各的、靜默損毀。改為顯式 raise。
if HEADER_SIZE != 64:
    raise RuntimeError(f"Header size must be 64 bytes, got {HEADER_SIZE}")
if SLOT_SIZE != 128:
    raise RuntimeError(
        f"Slot size must be 128 bytes, got {SLOT_SIZE}; "
        "SLOT_FORMAT 佈局漂移會讓跨程序共享記憶體讀寫靜默損毀。"
    )


class SharedMemoryRingBuffer:
    """
    Fixed-size single-writer ring for market and order events.
    """

    def __init__(
        self,
        name: str = "twquant_mbo_ringbuffer",
        capacity: int = 32768,
        create: bool = False,
        force_clean: bool = False
    ):
        # Capacity must be power of two
        if capacity <= 0 or (capacity & (capacity - 1)) != 0:
            p = 1
            while p < capacity:
                p <<= 1
            capacity = p

        self.name = name
        self.capacity = capacity
        self.mask = capacity - 1
        self.total_size = HEADER_SIZE + (self.capacity * SLOT_SIZE)
        self.is_owner = create

        if create:
            if force_clean:
                # 只有明確要求 force_clean 時才主動銷毀既有共享記憶體
                try:
                    stale = shared_memory.SharedMemory(name=self.name)
                    stale.close()
                    stale.unlink()
                except Exception:
                    pass
            try:
                self.shm = shared_memory.SharedMemory(name=self.name, create=True, size=self.total_size)
                self._init_header()
            except FileExistsError:
                # 若已存在則安全附加，絕不銷毀現有進程正在寫入的 Buffer
                self.is_owner = False

        if not self.is_owner:
            self.shm = shared_memory.SharedMemory(name=self.name, create=False)
            try:
                self._verify_header()
            except Exception:
                self.shm.close()
                raise

        self._local_read_seq = 0
        self._local_dropped = 0

    def _init_header(self):
        """Initializes binary shared memory header."""
        header_bytes = struct.pack(
            HEADER_FORMAT,
            MAGIC,
            self.capacity,
            SLOT_SIZE,
            0,  # write_seq
            0,  # read_seq
            0,  # total_dropped
            1,  # writers_count
            b"\x00" * 24
        )
        self.shm.buf[:HEADER_SIZE] = header_bytes

    def _verify_header(self):
        """Verifies binary compatibility of attached shared memory."""
        if self.shm.size < HEADER_SIZE:
            raise ValueError("Truncated ring header")
        magic, cap, slot_sz, *_ = struct.unpack_from(HEADER_FORMAT, self.shm.buf, 0)
        if magic != MAGIC:
            raise ValueError(f"SharedMemory magic mismatch: expected {MAGIC}, got {magic}")
        expected = HEADER_SIZE + cap * SLOT_SIZE
        if not cap or cap & (cap-1) or slot_sz != SLOT_SIZE or expected > self.shm.size:
            raise ValueError("Incompatible ring dimensions")
        self.total_size = expected
        self.capacity = cap
        self.mask = cap - 1

    def write_slot(
        self,
        msg_type: int,
        symbol: str,
        price: float,
        volume: int,
        side: int = 0,
        order_id: int = 0,
        queue_pos: int = 0,
        bid1: float = 0.0,
        ask1: float = 0.0,
        bid_vol1: int = 0,
        ask_vol1: int = 0,
        ofi: Optional[float] = None,
        timestamp_ns: Optional[int] = None
    ) -> int:
        """
        Publish one binary slot, then advance the visible sequence.
        """
        ts = timestamp_ns if timestamp_ns is not None else time.time_ns()
        
        # Read current write sequence from header
        _, _, _, w_seq, _, dropped, _, _ = struct.unpack_from(HEADER_FORMAT, self.shm.buf, 0)
        
        slot_idx = w_seq & self.mask
        offset = HEADER_SIZE + (slot_idx * SLOT_SIZE)
        
        if not 0 < len(symbol) <= 14 or not symbol.isascii() or "\x00" in symbol:
            raise ValueError("Invalid IPC symbol")
        sym_bytes = symbol.encode("ascii").ljust(14, b"\x00")
        
        slot_bytes = struct.pack(
            SLOT_FORMAT,
            w_seq,
            ts,
            msg_type,
            side,
            sym_bytes,
            float(price),
            int(volume),
            int(order_id),
            int(queue_pos),
            float(bid1),
            float(ask1),
            int(bid_vol1),
            int(ask_vol1),
            0.0 if ofi is None else float(ofi),
            _NO_OFI if ofi is None else bytes(28)
        )
        
        # Write slot directly into buffer
        self.shm.buf[offset : offset + SLOT_SIZE] = slot_bytes
        
        # Publish only after copying the slot. Readers check the slot sequence as well.
        new_w_seq = w_seq + 1
        struct.pack_into("<Q", self.shm.buf, 12, new_w_seq)
        return new_w_seq

    def read_latest_slots(self, max_count: int = 100) -> List[Dict[str, Any]]:
        """
        Read the oldest retained entries first. Never return newer data under a stale sequence.
        """
        _, _, _, w_seq, _, dropped, _, _ = struct.unpack_from(HEADER_FORMAT, self.shm.buf, 0)
        
        if w_seq == self._local_read_seq:
            return []
        
        # If writer restarted or sequence rolled back, reset local read position
        if w_seq < self._local_read_seq:
            self._local_read_seq = max(0, w_seq - min(self.capacity, max_count))

        # If reader fell behind capacity, fast-forward to oldest available slot
        if (w_seq - self._local_read_seq) > self.capacity:
            self._local_dropped += w_seq - self.capacity - self._local_read_seq
            self._local_read_seq = w_seq - self.capacity
            
        items_to_read = min(w_seq - self._local_read_seq, max_count)
        results = []
        
        for _ in range(items_to_read):
            curr_seq = self._local_read_seq
            slot_idx = curr_seq & self.mask
            offset = HEADER_SIZE + (slot_idx * SLOT_SIZE)
            
            slot_data = struct.unpack_from(SLOT_FORMAT, self.shm.buf, offset)
            (
                seq, ts, msg_type, side, sym_bytes, price, volume,
                order_id, queue_pos, bid1, ask1, bid_vol1, ask_vol1, ofi, flags
            ) = slot_data
            
            # A producer can lap us between reading the header and the slot.
            # Discard torn or overwritten entries, including malformed symbols.
            self._local_read_seq += 1
            if seq != curr_seq or struct.unpack_from("<Q", self.shm.buf, offset)[0] != curr_seq:
                self._local_dropped += 1
                continue
            raw_symbol = sym_bytes.rstrip(b"\x00")
            if not raw_symbol or not raw_symbol.isascii() or b"\x00" in raw_symbol:
                self._local_dropped += 1
                continue
            symbol = raw_symbol.decode("ascii")
            
            results.append({
                "seq": seq,
                "timestamp_ns": ts,
                "msg_type": msg_type,
                "side": side,
                "symbol": symbol,
                "price": price,
                "volume": volume,
                "order_id": order_id,
                "queue_pos": queue_pos,
                "bid1": bid1,
                "ask1": ask1,
                "bid_vol1": bid_vol1,
                "ask_vol1": ask_vol1,
                "ofi": None if flags == _NO_OFI else ofi
            })
        return results

    def get_stats(self) -> Dict[str, Any]:
        """Returns shared memory telemetry metrics."""
        magic, cap, slot_sz, w_seq, r_seq, dropped, writers, _ = struct.unpack_from(
            HEADER_FORMAT, self.shm.buf, 0
        )
        return {
            "name": self.name,
            "capacity": cap,
            "slot_size_bytes": slot_sz,
            "total_size_bytes": self.total_size,
            "write_sequence": w_seq,
            "local_read_sequence": self._local_read_seq,
            "unprocessed_backlog": max(0, w_seq - self._local_read_seq),
            "local_dropped": self._local_dropped,
            "total_dropped": dropped,
            "active_writers": writers
        }

    def close(self):
        """Closes local handle."""
        try:
            self.shm.close()
        except Exception:
            pass

    def unlink(self):
        """Destroys shared memory segment from OS."""
        try:
            self.shm.close()
            self.shm.unlink()
        except Exception:
            pass

# -*- coding: utf-8 -*-
"""
core/streaming_ipc_gateway.py
================================================================================
高頻串流行程間通訊閘道 (Ultra-Fast Streaming IPC Gateway)
================================================================================
設計原則：
1. 針對永豐 Shioaji Solace C-API 行情回調進行解耦，回調內僅執行微秒級 msgpack 二進位封裝並推入隊列。
2. 支援 ZeroMQ (PUB/SUB) 與記憶體級 DisruptorRingBuffer 雙重極速傳輸模式。
3. 採用非阻塞送出 (NOBLOCK) 與高水位線 (HWM=100000) 緩衝，確保市場爆量時永不阻塞行情接入核心。
4. 輸出純淨金融終端資料結構，零 Emoji 裝飾。
"""

import sys
import time
import msgpack
from typing import Dict, Any, List, Optional, Tuple, Callable

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from core.ring_buffer import DisruptorRingBuffer
from core.shared_memory_ring_buffer import SharedMemoryRingBuffer

try:
    import zmq
    HAS_ZMQ = True
except ImportError:
    HAS_ZMQ = False


class StreamingIPCGateway:
    """
    高頻行情串流解耦與 IPC 分發閘道
    """

    _INSTANCE: Optional['StreamingIPCGateway'] = None

    @classmethod
    def current_metrics(cls) -> Optional[Dict[str, Any]]:
        """Inspect an existing publisher without starting one for a status check."""
        instance = cls._INSTANCE
        return instance.get_throughput_metrics() if instance is not None else None

    @classmethod
    def get_instance(cls, enable_shm: bool = True) -> 'StreamingIPCGateway':
        if cls._INSTANCE is None:
            cls._INSTANCE = cls(use_zmq=False, buffer_capacity=65536, enable_shm=enable_shm)
        return cls._INSTANCE

    def __init__(
        self,
        endpoint: str = "tcp://127.0.0.1:5555",
        use_zmq: bool = True,
        buffer_capacity: int = 65536,
        enable_shm: bool = False,
        shm_name: str = "twquant_mbo_ringbuffer"
    ):
        self.endpoint = endpoint
        self.use_zmq = use_zmq and HAS_ZMQ
        self.ring_buffer = DisruptorRingBuffer(capacity=buffer_capacity)

        self._zmq_context = None
        self._pub_socket = None
        self._total_published = 0
        self._total_bytes = 0
        self._start_time = time.time()

        self.shm_buffer: Optional[SharedMemoryRingBuffer] = None
        if enable_shm:
            try:
                self.shm_buffer = SharedMemoryRingBuffer(name=shm_name, capacity=buffer_capacity, create=True)
            except Exception:
                try:
                    self.shm_buffer = SharedMemoryRingBuffer(name=shm_name, create=False)
                except Exception:
                    self.shm_buffer = None

        if self.use_zmq:
            self._init_zmq()

    def _init_zmq(self):
        try:
            self._zmq_context = zmq.Context.instance()
            self._pub_socket = self._zmq_context.socket(zmq.PUB)
            # 設定高水位線與非阻塞特性
            self._pub_socket.setsockopt(zmq.SNDHWM, 100000)
            self._pub_socket.bind(self.endpoint)
        except Exception as e:
            # 若通訊埠綁定受限，回退為記憶體無鎖環形隊列模式
            self.use_zmq = False
            self._pub_socket = None

    def publish_tick(
        self,
        symbol: str,
        price: float,
        volume: int,
        timestamp_ns: Optional[int] = None,
        bid1: float = 0.0,
        ask1: float = 0.0,
        bid_vol1: int = 0,
        ask_vol1: int = 0,
        is_simulated: bool = False
    ) -> bool:
        """
        微秒級極速行情分發。
        打包為二進位元組 (Tuple) 格式，減少傳輸負載與序列化耗時。
        """
        if type(is_simulated) is not bool:
            raise ValueError("Simulation flag must be boolean")
        ts = timestamp_ns if timestamp_ns is not None else int(time.time_ns())
        
        # 二進位打包格式: (symbol, ts, price, volume, bid1, ask1, bid_vol1, ask_vol1, is_simulated)
        raw_payload = msgpack.packb((
            symbol,
            ts,
            round(price, 2),
            int(volume),
            round(bid1, 2),
            round(ask1, 2),
            int(bid_vol1),
            int(ask_vol1),
            is_simulated
        ))

        # 1. 寫入本地無鎖環形隊列
        self.ring_buffer.push_overwrite(raw_payload)

        # The binary TICK slot has no simulation bit. Only the local and
        # MessagePack channels preserve explicit simulated provenance.
        if self.shm_buffer is not None and not is_simulated:
            try:
                self.shm_buffer.write_slot(
                    msg_type=1,  # TICK
                    symbol=symbol,
                    price=price,
                    volume=volume,
                    bid1=bid1,
                    ask1=ask1,
                    bid_vol1=bid_vol1,
                    ask_vol1=ask_vol1,
                    timestamp_ns=ts
                )
            except Exception:
                pass

        # 3. 若啟用 ZeroMQ，非阻塞推入 IPC / TCP 廣播
        if self.use_zmq and self._pub_socket is not None:
            try:
                # Topic 設為 symbol，支援按個股訂閱
                topic = symbol.encode("ascii")
                self._pub_socket.send_multipart([topic, raw_payload], flags=zmq.NOBLOCK)
            except Exception:
                # 緩衝區滿或非阻塞丟包，保護主進程不中斷
                pass

        self._total_published += 1
        self._total_bytes += len(raw_payload)
        return True

    def create_subscriber_client(self, symbols: Optional[List[str]] = None) -> 'IPCSubscriberClient':
        """建立獨立的消費訂閱端實例"""
        return IPCSubscriberClient(self, symbols=symbols)

    def get_throughput_metrics(self) -> Dict[str, Any]:
        """取得目前閘道之每秒吞吐量與累積指標"""
        elapsed = max(0.001, time.time() - self._start_time)
        metrics = {
            "total_published": self._total_published,
            "total_bytes": self._total_bytes,
            "elapsed_seconds": round(elapsed, 2),
            "ticks_per_second": round(self._total_published / elapsed, 1),
            "bytes_per_second": round(self._total_bytes / elapsed, 1),
            "ring_buffer_size": self.ring_buffer.size(),
            "dropped_count": self.ring_buffer.dropped_count,
            "transport_mode": "ZeroMQ+RingBuffer" if self.use_zmq else "PureRingBuffer",
            "shm_enabled": self.shm_buffer is not None
        }
        if self.shm_buffer is not None:
            metrics["shm_stats"] = self.shm_buffer.get_stats()
        return metrics

    def close(self):
        if self._pub_socket is not None:
            try:
                self._pub_socket.close(linger=0)
            except Exception:
                pass
        self._pub_socket = None
        if self.shm_buffer is not None:
            try:
                self.shm_buffer.close()
            except Exception:
                pass
            self.shm_buffer = None


class IPCSubscriberClient:
    """
    高頻行情消費者端，支援解包與批量取用
    """

    def __init__(self, gateway: StreamingIPCGateway, symbols: Optional[List[str]] = None):
        self.gateway = gateway
        self.symbols = set(symbols) if symbols else None

    def poll_ticks(self, max_items: int = 2048) -> List[Dict[str, Any]]:
        """
        從環形緩衝區批次取出並解包為結構化字典
        """
        raw_items = self.gateway.ring_buffer.pop_batch(max_items=max_items)
        if not raw_items:
            return []

        results = []
        for raw in raw_items:
            if raw is None:
                continue
            try:
                unpacked = msgpack.unpackb(raw)
                sym = unpacked[0]
                if self.symbols and sym not in self.symbols:
                    continue

                results.append({
                    "symbol": sym,
                    "timestamp_ns": unpacked[1],
                    "price": unpacked[2],
                    "volume": unpacked[3],
                    "bid1": unpacked[4],
                    "ask1": unpacked[5],
                    "bid_vol1": unpacked[6],
                    "ask_vol1": unpacked[7],
                    "is_simulated": unpacked[8]
                })
            except Exception:
                continue

        return results

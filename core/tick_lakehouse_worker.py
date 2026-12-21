# -*- coding: utf-8 -*-
"""
core/tick_lakehouse_worker.py
================================================================================
Tick-to-Lakehouse 即時追加工作引擎 (Real-Time Tick Ingestion & Lakehouse Worker)
================================================================================
設計原則：
1. 針對 StreamingIPCGateway / DisruptorRingBuffer 即時解包流進行非阻塞消費。
2. 守護執行緒 (Daemon Worker) 背景運行，絕不阻塞高頻行情主進程與 IPC 廣播。
3. 採用雙觸發批次刷新機制：達到 batch_size (預設 1,000 筆) 或逾時 flush_interval_sec (預設 1.0 秒)。
4. 透過 PyArrow 向量化寫入當日分區 Parquet 湖倉 (Hive-partitioned: data/lakehouse/ticks/date=YYYY-MM-DD/)。
5. 同步註冊寫入 DuckDB TickLakehouseEngine，支援納秒級 ASOF 時序對齊與微觀結構即時分析。
6. 嚴格遵循機構級終端規範，零裝飾 Emoji。
"""

import os
import sys
import time
import queue
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

import pyarrow as pa
import pyarrow.parquet as pq

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from core.streaming_ipc_gateway import StreamingIPCGateway, IPCSubscriberClient
from core.tick_lakehouse import TickLakehouseEngine

logger = logging.getLogger("tick_lakehouse_worker")

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LAKEHOUSE_DIR = DATA_DIR / "lakehouse"
TICKS_LAKEHOUSE_DIR = LAKEHOUSE_DIR / "ticks"


# PyArrow Schema for Real-Time Trades & Quotes
TICK_RECORD_SCHEMA = pa.schema([
    ("timestamp_ns", pa.int64()),
    ("symbol", pa.string()),
    ("price", pa.float64()),
    ("volume", pa.int64()),
    ("bid1", pa.float64()),
    ("ask1", pa.float64()),
    ("bid_vol1", pa.int64()),
    ("ask_vol1", pa.int64()),
    ("is_simulated", pa.bool_()),
    ("date", pa.string())
])


class TickToLakehouseWorker:
    """
    高頻逐筆行情與五檔盤口即時追加寫入湖倉之背景 Worker
    """

    def __init__(
        self,
        gateway: Optional[StreamingIPCGateway] = None,
        tick_engine: Optional[TickLakehouseEngine] = None,
        output_dir: Optional[Path] = None,
        batch_size: int = 1000,
        flush_interval_sec: float = 1.0,
        symbols: Optional[List[str]] = None
    ):
        self.gateway = gateway or StreamingIPCGateway.get_instance()
        self.subscriber = self.gateway.create_subscriber_client(symbols=symbols)
        self.tick_engine = tick_engine or TickLakehouseEngine(db_path=":memory:")
        self.output_dir = Path(output_dir) if output_dir else TICKS_LAKEHOUSE_DIR
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.batch_size = max(10, batch_size)
        self.flush_interval_sec = max(0.05, flush_interval_sec)

        # 暫存緩衝區
        self._buffer: List[Dict[str, Any]] = []
        self._buffer_lock = threading.Lock()
        self._flush_lock = threading.Lock()

        # 狀態控制
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._last_flush_time = time.time()

        # 統計指標
        self._total_ingested = 0
        self._total_flushed = 0
        self._batches_count = 0
        self._last_flush_duration_ms = 0.0
        self._write_errors = 0

    def start(self):
        """啟動背景 Worker 執行緒"""
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._stop_event.clear()
        self._last_flush_time = time.time()
        self._worker_thread = threading.Thread(
            target=self._run_loop,
            name="TickToLakehouseWorkerThread",
            daemon=True
        )
        self._worker_thread.start()
        logger.info(f"[TickToLakehouseWorker] 已啟動背景寫入線程, batch_size={self.batch_size}, flush_interval={self.flush_interval_sec}s")

    def stop(self, timeout: float = 3.0):
        """安全停止背景 Worker 執行緒並執行最終 Flush"""
        self._stop_event.set()
        if self._worker_thread is not None:
            self._worker_thread.join(timeout=timeout)
            self._worker_thread = None
        # 刷出剩餘殘餘數據
        self.flush()
        logger.info(f"[TickToLakehouseWorker] 背景寫入線程已停止, 累計寫入 {self._total_flushed} 筆行情")

    def _run_loop(self):
        """Worker 輪詢與批次累積主迴圈"""
        while not self._stop_event.is_set():
            try:
                # 1. 微秒級批次拉取
                ticks = self.subscriber.poll_ticks(max_items=self.batch_size)
                if ticks:
                    with self._buffer_lock:
                        self._buffer.extend(ticks)
                        self._total_ingested += len(ticks)

                # 2. 判斷是否滿足刷新條件 (容量閥值 或 時間閥值)
                now = time.time()
                time_elapsed = now - self._last_flush_time
                should_flush = False
                with self._buffer_lock:
                    buf_len = len(self._buffer)
                    if buf_len >= self.batch_size or (buf_len > 0 and time_elapsed >= self.flush_interval_sec):
                        should_flush = True

                if should_flush:
                    self.flush()

                # 適度釋出 CPU 時間片 (若無數據則微休眠 5ms)
                if not ticks:
                    time.sleep(0.005)
            except Exception as e:
                self._write_errors += 1
                logger.error(f"[TickToLakehouseWorker] 輪詢迴圈異常: {e}", exc_info=True)
                time.sleep(0.05)

    def flush(self, drain_pending: bool = True) -> int:
        """
        立即將記憶體緩衝區資料刷入 Parquet 與 DuckDB。
        drain_pending: 若為 True，主動排空 ring buffer 內未被取出的所有在途數據。
        回傳寫入成功的總筆數。
        """
        with self._flush_lock:
            if drain_pending:
                try:
                    # 排空在途數據
                    while True:
                        pending = self.subscriber.poll_ticks(max_items=4096)
                        if not pending:
                            break
                        with self._buffer_lock:
                            self._buffer.extend(pending)
                            self._total_ingested += len(pending)
                except Exception as e:
                    logger.error(f"[TickToLakehouseWorker] 排空在途數據異常: {e}", exc_info=True)

            items_to_write: List[Dict[str, Any]] = []
            with self._buffer_lock:
                if not self._buffer:
                    return 0
                items_to_write = self._buffer[:]
                self._buffer.clear()
                self._last_flush_time = time.time()

            if not items_to_write:
                return 0

            t_start = time.perf_counter()
            try:
                # 1. 拆解為 trades 與 quotes 寫入 DuckDB TickLakehouseEngine
                trades_batch: List[Tuple[int, str, float, int, int]] = []
                quotes_batch: List[Tuple[int, str, float, float, int, int]] = []

                for item in items_to_write:
                    ts_ns = item.get("timestamp_ns") or int(time.time_ns())
                    sym = item.get("symbol", "")
                    p = float(item.get("price", 0.0))
                    v = int(item.get("volume", 0))
                    b1 = float(item.get("bid1", 0.0))
                    a1 = float(item.get("ask1", 0.0))
                    bv1 = int(item.get("bid_vol1", 0))
                    av1 = int(item.get("ask_vol1", 0))
                    # side: 1 (買方發起成交), -1 (賣方發起成交), 0 (未知)
                    side = 1 if p >= a1 and a1 > 0 else (-1 if p <= b1 and b1 > 0 else 0)

                    trades_batch.append((ts_ns, sym, p, v, side))
                    quotes_batch.append((ts_ns, sym, b1, a1, bv1, av1))

                self.tick_engine.insert_trades_batch(trades_batch)
                self.tick_engine.insert_quotes_batch(quotes_batch)

                # 2. 向量化寫入 Parquet 分區湖倉 (Hive: date=YYYY-MM-DD)
                # 依日期分組寫入對應目錄
                date_buckets: Dict[str, List[Dict[str, Any]]] = {}
                for item in items_to_write:
                    ts_ns = item.get("timestamp_ns") or int(time.time_ns())
                    # 轉換為 UTC/台北日期標籤
                    ts_sec = ts_ns / 1e9
                    date_str = datetime.fromtimestamp(ts_sec, tz=timezone.utc).strftime("%Y-%m-%d")
                    item_copy = dict(item)
                    item_copy["date"] = date_str
                    if date_str not in date_buckets:
                        date_buckets[date_str] = []
                    date_buckets[date_str].append(item_copy)

                for date_str, rows in date_buckets.items():
                    partition_path = self.output_dir / f"date={date_str}"
                    partition_path.mkdir(parents=True, exist_ok=True)

                    col_data = {
                        "timestamp_ns": [r.get("timestamp_ns", 0) for r in rows],
                        "symbol": [str(r.get("symbol", "")) for r in rows],
                        "price": [float(r.get("price", 0.0)) for r in rows],
                        "volume": [int(r.get("volume", 0)) for r in rows],
                        "bid1": [float(r.get("bid1", 0.0)) for r in rows],
                        "ask1": [float(r.get("ask1", 0.0)) for r in rows],
                        "bid_vol1": [int(r.get("bid_vol1", 0)) for r in rows],
                        "ask_vol1": [int(r.get("ask_vol1", 0)) for r in rows],
                        "is_simulated": [bool(r.get("is_simulated", False)) for r in rows],
                        "date": [date_str for _ in rows]
                    }
                    table = pa.Table.from_pydict(col_data, schema=TICK_RECORD_SCHEMA)

                    # 批次檔案名以首筆 timestamp_ns 與 batch 序號命名
                    batch_ts = rows[0].get("timestamp_ns", int(time.time_ns()))
                    out_file = partition_path / f"ticks_{batch_ts}_{self._batches_count}.parquet"
                    pq.write_table(table, str(out_file), compression="SNAPPY")

                dur_ms = (time.perf_counter() - t_start) * 1000.0
                self._last_flush_duration_ms = round(dur_ms, 2)
                self._total_flushed += len(items_to_write)
                self._batches_count += 1
                return len(items_to_write)
            except Exception as e:
                self._write_errors += 1
                logger.error(f"[TickToLakehouseWorker] 寫入 Parquet / DuckDB 失敗: {e}", exc_info=True)
                return 0

    def get_worker_stats(self) -> Dict[str, Any]:
        """取得 Worker 當前性能與吞吐量指標"""
        with self._buffer_lock:
            buf_len = len(self._buffer)
        return {
            "is_running": self._worker_thread is not None and self._worker_thread.is_alive(),
            "total_ingested": self._total_ingested,
            "total_flushed": self._total_flushed,
            "batches_count": self._batches_count,
            "pending_buffer_depth": buf_len,
            "last_flush_duration_ms": self._last_flush_duration_ms,
            "write_errors": self._write_errors,
            "output_directory": str(self.output_dir)
        }

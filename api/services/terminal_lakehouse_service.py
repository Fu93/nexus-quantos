# -*- coding: utf-8 -*-
"""
api/services/terminal_lakehouse_service.py
================================================================================
T-Terminal Lakehouse, MBO 微觀結構與共享記憶體服務 (Terminal Lakehouse Service)
================================================================================
職責：
- DuckDB 向量化 OLAP 引擎查詢 (Beta、截面動能、券商盯市未實現損益)
- Parquet Hive 分區儲存狀態審核
- Market-by-Order (MBO) 逐筆委託 L3->L2 深度與微觀結構重構 (OFI, FIFO 佇列順位)
- 跨行程共享記憶體環形緩衝區 (SharedMemoryRingBuffer) 核心指標監控
"""
import time
import threading
import logging
from typing import Optional, List, Dict, Any

from core.paths import FROZEN_DEMO

logger = logging.getLogger("twquant.api.terminal.lakehouse")


class TerminalLakehouseService:
    _lock = threading.RLock()
    _mbo_engines: Dict[str, Any] = {}
    _shm_ring_buffer: Optional[Any] = None
    _lakehouse_engine: Optional[Any] = None

    @classmethod
    def get_lakehouse_engine(cls):
        """延遲加載並快取 PartitionedLakehouseEngine 單例（執行緒安全）"""
        with cls._lock:
            if cls._lakehouse_engine is None:
                from core.partitioned_lakehouse import PartitionedLakehouseEngine
                cls._lakehouse_engine = PartitionedLakehouseEngine()
            return cls._lakehouse_engine

    @classmethod
    def get_shm_ring_buffer(cls):
        """延遲加載並附加 SharedMemoryRingBuffer（執行緒安全）"""
        # Neither attach to a producer's shared memory nor allocate a buffer
        # when a historical demo has no order-level events.
        if FROZEN_DEMO:
            return None
        with cls._lock:
            if cls._shm_ring_buffer is None:
                from core.shared_memory_ring_buffer import SharedMemoryRingBuffer
                try:
                    cls._shm_ring_buffer = SharedMemoryRingBuffer(name="twquant_mbo_ringbuffer", create=False)
                except Exception:
                    try:
                        cls._shm_ring_buffer = SharedMemoryRingBuffer(name="twquant_mbo_ringbuffer", capacity=32768, create=True)
                    except Exception:
                        try:
                            cls._shm_ring_buffer = SharedMemoryRingBuffer(name="twquant_mbo_ringbuffer", create=False)
                        except Exception:
                            cls._shm_ring_buffer = None
            return cls._shm_ring_buffer

    @classmethod
    def get_mbo_reconstructor(cls, symbol: str):
        """獲取或初始化特定標的之 MBO 重構器實例 (嚴守 Zero-Mock + 執行緒安全)"""
        clean_sym = symbol.replace(".TWO", "").replace(".TW", "").strip()
        with cls._lock:
            if clean_sym not in cls._mbo_engines:
                from core.mbo_orderbook_engine import MBOOrderBookReconstructor
                # POSTed replay events may never enter the market-tick IPC channel.
                recon = MBOOrderBookReconstructor(symbol=clean_sym, enforce_tw_ticks=True)
                cls._mbo_engines[clean_sym] = recon
            return cls._mbo_engines[clean_sym]

    @classmethod
    def get_reconstructed_book(cls, symbol: str) -> Dict[str, Any]:
        """回傳由本機回放事件重建的委託簿。沒有事件時保留空簿狀態。"""
        t0 = time.perf_counter()
        recon = cls.get_mbo_reconstructor(symbol)
        snapshot = recon.get_l2_snapshot()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        res = {**snapshot.to_dict(), "source": "CLIENT_REPLAY", "is_simulated": True,
               "is_live": False, "data_quality": "SIMULATED"}
        n_orders = snapshot.orders_in_book
        res["reconstruction_latency_ms"] = elapsed_ms
        res["orders_in_book"] = n_orders
        res["available"] = n_orders > 0
        res["status"] = "OK" if n_orders > 0 else "DATA_UNAVAILABLE"
        if n_orders == 0:
            res["reason"] = "EMPTY_REPLAY_BOOK" if snapshot.last_event else "NO_LIVE_MBO_EVENTS"
        return res

    @classmethod
    def get_queue_position(cls, symbol: str, order_id: int) -> Optional[Dict[str, Any]]:
        """精確查詢特定委託單在所屬價格檔位之 FIFO 排隊順位、前置張數與排隊百分比"""
        recon = cls.get_mbo_reconstructor(symbol)
        position = recon.get_queue_position(order_id)
        if position is None:
            return None
        return {**position, "source": "CLIENT_REPLAY", "is_simulated": True, "is_live": False,
                "data_quality": "SIMULATED"}

    @classmethod
    def process_order_event(
        cls,
        symbol: str,
        action: int,
        order_id: int,
        side: int,
        price: float,
        volume: int,
        order_type: int = 1
    ) -> Dict[str, Any]:
        """處理本機委託回放，與市場行情及進出場監聽器隔離。"""
        t0 = time.perf_counter()
        recon = cls.get_mbo_reconstructor(symbol)
        snapshot = recon.process_order_event(
            action=action,
            order_id=order_id,
            side=side,
            price=price,
            volume=volume,
            order_type=order_type
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        res = {**snapshot.to_dict(), "source": "CLIENT_REPLAY", "is_simulated": True,
               "is_live": False, "data_quality": "SIMULATED"}
        res["process_latency_ms"] = elapsed_ms
        return res

    @classmethod
    def query_beta(cls, symbols: Optional[List[str]], benchmark: str = "0050", days: int = 120) -> Dict[str, Any]:
        """透過嵌入式向量化 DuckDB OLAP 引擎計算標的相對於基準之動態協方差 Beta"""
        t0 = time.perf_counter()
        lakehouse = cls.get_lakehouse_engine()
        results = lakehouse.query_market_beta(symbols=symbols, benchmark=benchmark, days=days)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "benchmark": benchmark,
            "lookback_days": days,
            "query_latency_ms": elapsed_ms,
            "count": len(results),
            "results": results
        }

    @classmethod
    def query_momentum(cls, top_n: int = 25, lookback_days: int = 20, min_volume: float = 500.0) -> Dict[str, Any]:
        """向量化全市場截面動能 (Cross-Sectional Momentum) 與流動性穿透排序"""
        t0 = time.perf_counter()
        lakehouse = cls.get_lakehouse_engine()
        results = lakehouse.query_cross_sectional_momentum(
            top_n=top_n,
            lookback_days=lookback_days,
            min_volume=min_volume
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "top_n": top_n,
            "lookback_days": lookback_days,
            "min_volume": min_volume,
            "query_latency_ms": elapsed_ms,
            "count": len(results),
            "results": results
        }

    @classmethod
    def query_broker_mtm_pnl(cls, symbol: str, lookback_days: int = 30, top_n: int = 15) -> Dict[str, Any]:
        """穿透個股核心券商分點累積買賣進出，並依現價計算盯市未實現損益 (Marked-to-Market PnL)"""
        t0 = time.perf_counter()
        lakehouse = cls.get_lakehouse_engine()
        res = lakehouse.query_broker_accumulated_pnl(symbol=symbol, lookback_days=lookback_days, top_n=top_n)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        res["query_latency_ms"] = elapsed_ms
        return res

    @classmethod
    def get_shm_metrics(cls) -> Dict[str, Any]:
        """取得跨行程共享記憶體環形緩衝區 (SharedMemoryRingBuffer) 核心效能與序列指標"""
        # A diagnostics request must not create or attach to shared memory.
        shm = None if FROZEN_DEMO else cls._shm_ring_buffer
        if shm is None:
            return {
                "status": "UNAVAILABLE",
                "message": "SharedMemoryRingBuffer not initialized"
            }
        stats = shm.get_stats()
        return {
            "status": "OPERATIONAL",
            "shm_stats": stats
        }

    @classmethod
    def get_partitions_status(cls) -> Dict[str, Any]:
        """檢視 Parquet Lakehouse 之 Hive 向量分區儲存狀態"""
        from core.partitioned_lakehouse import PARTITIONED_DIR
        part_info = []
        total_files = 0
        total_bytes = 0

        if PARTITIONED_DIR.exists():
            for p in PARTITIONED_DIR.glob("**/*.parquet"):
                total_files += 1
                sz = p.stat().st_size
                total_bytes += sz
                rel_path = p.relative_to(PARTITIONED_DIR)
                part_info.append({
                    "partition": str(rel_path.parent).replace("\\", "/"),
                    "file_name": p.name,
                    "size_bytes": sz,
                    "size_mb": round(sz / (1024 * 1024), 2)
                })

        repo_root = PARTITIONED_DIR.resolve().parents[2]
        try:
            rel_dir = PARTITIONED_DIR.resolve().relative_to(repo_root).as_posix()
        except ValueError:
            rel_dir = "data/lakehouse/partitioned"

        return {
            "status": "OPERATIONAL" if total_files > 0 else "NOT_PARTITIONED",
            "partitioned_directory": rel_dir,
            "total_files": total_files,
            "total_size_mb": round(total_bytes / (1024 * 1024), 2),
            "partitions": part_info[:50]
        }

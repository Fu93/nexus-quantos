# -*- coding: utf-8 -*-
"""
core/tick_lakehouse.py
================================================================================
時序時空列式湖倉引擎 (Time-Series Columnar Lakehouse Engine)
================================================================================
量化原理與架構：
1. 整合 DuckDB 進程內極速分析引擎與 Polars (Apache Arrow 記憶體協議) 零拷貝特性。
2. 支援納秒級時序對齊 (ASOF JOIN)，將逐筆成交 (Trades) 精確對齊最新委託簿快照 (Quotes)。
3. 提供微觀結構實質價差 (Effective Spread)、價格衝擊 (Price Impact) 與訂單流指標計算。
4. 支援 Parquet 格式列式歸檔與零拷貝載入。
5. 輸出符合機構級終端規範，零 Emoji 裝飾。
"""

import os
import sys
import time
import duckdb
import polars as pl
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
LAKEHOUSE_DIR = os.path.join(DATA_DIR, "lakehouse")


class TickLakehouseEngine:
    """
    基於 DuckDB 與 Polars 的高頻逐筆時序湖倉引擎
    """

    def __init__(self, db_path: str = ":memory:"):
        self.db_path = db_path
        self._conn = duckdb.connect(database=self.db_path)
        self._init_schema()

    def _init_schema(self):
        """建立極速列式儲存表"""
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                timestamp_ns BIGINT,
                symbol VARCHAR,
                price DOUBLE,
                volume BIGINT,
                side INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_trades_sym_time ON trades(symbol, timestamp_ns);

            CREATE TABLE IF NOT EXISTS quotes (
                timestamp_ns BIGINT,
                symbol VARCHAR,
                bid_price_1 DOUBLE,
                ask_price_1 DOUBLE,
                bid_volume_1 BIGINT,
                ask_volume_1 BIGINT
            );
            CREATE INDEX IF NOT EXISTS idx_quotes_sym_time ON quotes(symbol, timestamp_ns);
        """)

    def insert_trades_batch(self, trades: List[Tuple[int, str, float, int, int]]):
        """
        批次寫入逐筆成交數據
        tuples: [(timestamp_ns, symbol, price, volume, side), ...]
        """
        if not trades:
            return
        self._conn.executemany(
            "INSERT INTO trades VALUES (?, ?, ?, ?, ?)",
            trades
        )

    def insert_quotes_batch(self, quotes: List[Tuple[int, str, float, float, int, int]]):
        """
        批次寫入五檔委託簿快照
        tuples: [(timestamp_ns, symbol, bid_p, ask_p, bid_v, ask_v), ...]
        """
        if not quotes:
            return
        self._conn.executemany(
            "INSERT INTO quotes VALUES (?, ?, ?, ?, ?, ?)",
            quotes
        )

    def compute_asof_aligned_microstructure(self, symbol: str) -> pl.DataFrame:
        """
        利用 DuckDB 原生 ASOF JOIN，將每一筆真實成交對齊「發生時刻前最新的一筆委託簿快照」
        並計算中間價 (MidPrice)、有效價差 (Effective Spread) 與買賣方向性。
        回傳零拷貝封裝之 Polars DataFrame。
        """
        query = """
            SELECT 
                t.timestamp_ns,
                t.symbol,
                t.price AS trade_price,
                t.volume AS trade_volume,
                t.side AS trade_side,
                q.timestamp_ns AS quote_timestamp_ns,
                q.bid_price_1,
                q.ask_price_1,
                q.bid_volume_1,
                q.ask_volume_1,
                (q.bid_price_1 + q.ask_price_1) * 0.5 AS mid_price,
                2.0 * ABS(t.price - (q.bid_price_1 + q.ask_price_1) * 0.5) AS effective_spread,
                CASE 
                    WHEN (q.ask_price_1 - q.bid_price_1) > 0 
                    THEN (2.0 * ABS(t.price - (q.bid_price_1 + q.ask_price_1) * 0.5)) / ((q.bid_price_1 + q.ask_price_1) * 0.5) * 10000.0
                    ELSE 0.0 
                END AS effective_spread_bps
            FROM trades t
            ASOF JOIN quotes q
                ON t.symbol = q.symbol
                AND t.timestamp_ns >= q.timestamp_ns
            WHERE t.symbol = ?
            ORDER BY t.timestamp_ns ASC
        """
        arrow_table = self._conn.execute(query, (symbol,)).arrow()
        return pl.from_arrow(arrow_table)

    def get_microstructure_summary(self, symbol: str) -> Dict[str, Any]:
        """
        計算該標的之微觀結構核心指標
        """
        df = self.compute_asof_aligned_microstructure(symbol)
        if df.is_empty():
            return {
                "symbol": symbol,
                "total_trades": 0,
                "avg_effective_spread_bps": 0.0,
                "total_volume": 0,
                "vwap": 0.0
            }

        total_trades = len(df)
        total_vol = int(df["trade_volume"].sum())
        pv = (df["trade_price"] * df["trade_volume"]).sum()
        vwap = round(float(pv / total_vol), 2) if total_vol > 0 else 0.0
        avg_spread_bps = round(float(df["effective_spread_bps"].mean()), 2)

        return {
            "symbol": symbol,
            "total_trades": total_trades,
            "total_volume": total_vol,
            "vwap": vwap,
            "avg_effective_spread_bps": avg_spread_bps,
            "latest_trade_price": float(df["trade_price"][-1]),
            "latest_mid_price": float(df["mid_price"][-1])
        }

    def export_to_parquet(self, symbol: str, output_path: str):
        """將時序對齊數據導出為高度壓縮之 Parquet 檔案"""
        df = self.compute_asof_aligned_microstructure(symbol)
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        df.write_parquet(output_path, compression="snappy")

    def close(self):
        self._conn.close()

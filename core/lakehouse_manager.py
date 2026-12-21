# -*- coding: utf-8 -*-
"""
core/lakehouse_manager.py
Time-Series Columnar Lakehouse Engine (DuckDB + Parquet)
================================================================================
Institutional High-Performance Time-Series Storage & Vectorized Analytics.

Architecture:
1. Columnar Parquet Lakehouse:
   - data/lakehouse/bars/daily_bars.parquet: Full-market daily OHLCV bars (Snappy compressed).
   - data/lakehouse/institutional/institutional_daily.parquet: Institutional flow (TWSE + TPEx).
2. Embedded In-Process Analytics:
   - DuckDB vectorized execution engine with zero-copy Arrow / Polars memory interchange.
   - High-throughput cross-sectional aggregation (<10ms across 600+ symbols).
3. Dual-Track Coexistence:
   - Transparently acts as fast-path query accelerator for DataProvider.
   - Automatic fallback to JSON / SQLite cache when Lakehouse is cold or updating.
4. Institutional Compliance: Zero decorative emojis.
"""

import os
import sys
import glob
import json
import time
import threading
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Union
from core.db_helper import get_db_connection

try:
    import duckdb
except ImportError:
    duckdb = None

try:
    import polars as pl
except ImportError:
    pl = None

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LAKEHOUSE_DIR = DATA_DIR / "lakehouse"
BARS_PARQUET_PATH = LAKEHOUSE_DIR / "bars" / "daily_bars.parquet"
INST_PARQUET_PATH = LAKEHOUSE_DIR / "institutional" / "institutional_daily.parquet"
OPTIONS_PARQUET_PATH = LAKEHOUSE_DIR / "options" / "taifex_options_daily.parquet"
REGULATORY_PARQUET_PATH = LAKEHOUSE_DIR / "regulatory" / "regulatory_status.parquet"
TW_CACHE_DIR = DATA_DIR / "tw_cache"
INSTITUTIONAL_DB_PATH = DATA_DIR / "institutional.db"


class LakehouseManager:
    """
    Thread-safe DuckDB + Parquet Time-Series Lakehouse Manager.
    Provides sub-millisecond single-asset queries and ultra-fast cross-sectional OLAP.
    """
    _instance: Optional["LakehouseManager"] = None
    _lock = threading.Lock()

    def __init__(self):
        self._duckdb_conn = None
        self._conn_lock = threading.Lock()
        self._init_duckdb()

    @classmethod
    def get_instance(cls) -> "LakehouseManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _init_duckdb(self) -> None:
        if duckdb is None:
            return
        with self._conn_lock:
            try:
                self._duckdb_conn = duckdb.connect(database=":memory:", read_only=False)
                # Register views if parquet files exist
                if BARS_PARQUET_PATH.exists():
                    p_str = str(BARS_PARQUET_PATH).replace("\\", "/")
                    self._duckdb_conn.execute(f"CREATE OR REPLACE VIEW daily_bars AS SELECT * FROM '{p_str}'")
                if INST_PARQUET_PATH.exists():
                    p_str = str(INST_PARQUET_PATH).replace("\\", "/")
                    self._duckdb_conn.execute(f"CREATE OR REPLACE VIEW institutional_daily AS SELECT * FROM '{p_str}'")
                if OPTIONS_PARQUET_PATH.exists():
                    p_str = str(OPTIONS_PARQUET_PATH).replace("\\", "/")
                    self._duckdb_conn.execute(f"CREATE OR REPLACE VIEW taifex_options_daily AS SELECT * FROM '{p_str}'")
                if REGULATORY_PARQUET_PATH.exists():
                    p_str = str(REGULATORY_PARQUET_PATH).replace("\\", "/")
                    self._duckdb_conn.execute(f"CREATE OR REPLACE VIEW regulatory_status AS SELECT * FROM '{p_str}'")
            except Exception:
                self._duckdb_conn = None

    def refresh_views(self) -> None:
        """Refresh DuckDB views after parquet updates."""
        self._init_duckdb()

    def is_options_ready(self) -> bool:
        """Check if options parquet is present and DuckDB view is ready."""
        return bool(duckdb is not None and self._duckdb_conn is not None and OPTIONS_PARQUET_PATH.exists())

    def is_regulatory_ready(self) -> bool:
        """Check if regulatory parquet is present and DuckDB view is ready."""
        return bool(duckdb is not None and self._duckdb_conn is not None and REGULATORY_PARQUET_PATH.exists())

    def is_healthy(self) -> bool:
        """Check if DuckDB is available and daily_bars parquet is present and readable."""
        if duckdb is None or self._duckdb_conn is None:
            return False
        return BARS_PARQUET_PATH.exists()

    def get_status(self) -> Dict[str, Any]:
        """Return columnar lakehouse status and summary statistics."""
        is_ok = self.is_healthy()
        views = []
        bars_count = 0
        inst_count = 0
        if is_ok and self._duckdb_conn:
            with self._conn_lock:
                try:
                    tables = self._duckdb_conn.execute("SHOW TABLES").fetchall()
                    views = [t[0] for t in tables]
                    if "daily_bars" in views:
                        cnt = self._duckdb_conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()
                        bars_count = cnt[0] if cnt else 0
                    if "institutional_daily" in views:
                        cnt = self._duckdb_conn.execute("SELECT COUNT(*) FROM institutional_daily").fetchone()
                        inst_count = cnt[0] if cnt else 0
                except Exception:
                    pass
        return {
            "ready": is_ok,
            "views": views,
            "bars_count": bars_count,
            "institutional_count": inst_count,
            "options_ready": self.is_options_ready(),
            "regulatory_ready": self.is_regulatory_ready()
        }

    def get_kline(self, code: str, days: int = 250) -> Optional[Dict[str, Any]]:
        """
        Query historical OHLCV bars for a stock code from Parquet.
        Returns dictionary formatted for DataProvider consumption:
        {'dates': [...], 'o': [...], 'h': [...], 'l': [...], 'c': [...], 'v': [...], 'board': '...'}
        """
        if not self.is_healthy():
            return None

        clean_code = code.split(".")[0].strip()
        with self._conn_lock:
            try:
                # 2026-10-09 修復(deep-audit C2): 同一 code 可橫跨 .TW/.TWO/.index 多個 board
                #   (已實測 11 支同時存在兩板塊), 舊碼 WHERE code=? 不帶 board 會把不同公司的
                #   K 線依日期交錯回傳 → ATR/RSI/風控喝到一條地球上不存在的序列。
                #   先擇一 board(歷史最完整 COUNT DESC, 同量則取資料較新 MAX(date) DESC), 再單獨取該證券。
                row_meta = None
                try:
                    row_meta = self._duckdb_conn.execute(
                        "SELECT board FROM daily_bars WHERE code = ? "
                        "GROUP BY board ORDER BY COUNT(*) DESC, MAX(date) DESC LIMIT 1",
                        (clean_code,),
                    ).fetchone()
                except Exception:
                    row_meta = None

                if not row_meta:
                    # 無法判定 board(缺少 board 欄位的舊 parquet)→ fail-honest, 不猜
                    return None
                chosen_board = row_meta[0]
                rows = self._duckdb_conn.execute(
                    """
                    SELECT date, open, high, low, close, volume, board
                    FROM daily_bars
                    WHERE code = ? AND board = ?
                    ORDER BY date DESC
                    LIMIT ?
                    """,
                    (clean_code, chosen_board, days),
                ).fetchall()
                if not rows:
                    return None

                # Reverse to chronological order (ascending by date)
                rows.reverse()
                dates = [r[0] for r in rows]
                o = [float(r[1]) for r in rows]
                h = [float(r[2]) for r in rows]
                l = [float(r[3]) for r in rows]
                c = [float(r[4]) for r in rows]
                v = [float(r[5]) for r in rows]
                board = chosen_board

                return {
                    "dates": dates,
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                    "v": v,
                    "board": board,
                }
            except Exception:
                return None

    def get_cross_sectional_bars(self, trade_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Fetch full-market cross-sectional snapshot for a given trade date.
        If trade_date is None, fetches the latest available date.
        """
        if not self.is_healthy():
            return []

        with self._conn_lock:
            try:
                if not trade_date:
                    date_row = self._duckdb_conn.execute("SELECT MAX(date) FROM daily_bars").fetchone()
                    trade_date = date_row[0] if date_row and date_row[0] else ""

                if not trade_date:
                    return []

                sql = """
                    SELECT code, board, date, open, high, low, close, volume
                    FROM daily_bars
                    WHERE date = ?
                    ORDER BY volume DESC
                """
                rows = self._duckdb_conn.execute(sql, (trade_date,)).fetchall()
                return [
                    {
                        "code": r[0],
                        "board": r[1],
                        "date": r[2],
                        "open": float(r[3]),
                        "high": float(r[4]),
                        "low": float(r[5]),
                        "close": float(r[6]),
                        "volume": float(r[7]),
                    }
                    for r in rows
                ]
            except Exception:
                return []

    def get_institutional_flow(self, code: str, days: int = 30) -> List[Dict[str, Any]]:
        """
        Fetch institutional buying/selling history for a stock code.
        """
        if not INST_PARQUET_PATH.exists() or self._duckdb_conn is None:
            return []

        clean_code = code.split(".")[0].strip()
        sql = """
            SELECT trade_date, foreign_net, trust_net, dealer_net, total_net
            FROM institutional_daily
            WHERE code = ?
            ORDER BY trade_date DESC
            LIMIT ?
        """
        with self._conn_lock:
            try:
                rows = self._duckdb_conn.execute(sql, (clean_code, days)).fetchall()
                rows.reverse()
                return [
                    {
                        "trade_date": r[0],
                        "foreign_net": int(r[1]),
                        "trust_net": int(r[2]),
                        "dealer_net": int(r[3]),
                        "total_net": int(r[4]),
                    }
                    for r in rows
                ]
            except Exception:
                return []

    def query_sql(self, sql: str, params=()) -> List[Tuple]:
        """
        Execute arbitrary DuckDB analytical query over registered views or parquet files.
        """
        if self._duckdb_conn is None:
            return []
        with self._conn_lock:
            try:
                return self._duckdb_conn.execute(sql, params).fetchall()
            except Exception:
                return []

    def sync_bars_from_cache(self) -> int:
        """
        Reconstruct daily_bars.parquet from data/tw_cache/*.json.
        Returns the total number of rows indexed.
        """
        if pl is None:
            return -1

        cache_files = glob.glob(str(TW_CACHE_DIR / "*.json"))
        if not cache_files:
            return 0

        records = []
        for cf in cache_files:
            base = os.path.basename(cf)
            parts = base[:-5].split("_")
            code = parts[0]
            board = "." + parts[1] if len(parts) > 1 else ".TW"
            try:
                with open(cf, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                dates = data.get("dates", [])
                o = data.get("o", [])
                h = data.get("h", [])
                l = data.get("l", [])
                c = data.get("c", [])
                v = data.get("v", [])
                n = min(len(dates), len(o), len(h), len(l), len(c), len(v))
                for i in range(n):
                    records.append({
                        "code": code,
                        "board": board,
                        "date": str(dates[i]),
                        "open": float(o[i]),
                        "high": float(h[i]),
                        "low": float(l[i]),
                        "close": float(c[i]),
                        "volume": float(v[i]) if v[i] is not None else 0.0,
                    })
            except Exception:
                continue

        if not records:
            return 0

        df = pl.DataFrame(records)
        BARS_PARQUET_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Atomic write to prevent reading half-written parquet
        tmp_parquet = BARS_PARQUET_PATH.parent / f"daily_bars.{os.getpid()}.tmp.parquet"
        df.write_parquet(tmp_parquet, compression="snappy")
        os.replace(tmp_parquet, BARS_PARQUET_PATH)

        self.refresh_views()
        return len(df)

    def sync_institutional_from_db(self) -> int:
        """
        Reconstruct institutional_daily.parquet from data/institutional.db.
        Returns the total number of rows indexed.
        """
        if pl is None or not INSTITUTIONAL_DB_PATH.exists():
            return -1

        try:
            conn = get_db_connection(str(INSTITUTIONAL_DB_PATH), timeout=15.0)
            df = pl.read_database(
                "SELECT trade_date, code, foreign_net, trust_net, dealer_net, total_net, fetched_at FROM institutional_daily",
                conn,
            )
            conn.close()
        except Exception:
            return -1

        INST_PARQUET_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_parquet = INST_PARQUET_PATH.parent / f"institutional_daily.{os.getpid()}.tmp.parquet"
        df.write_parquet(tmp_parquet, compression="snappy")
        os.replace(tmp_parquet, INST_PARQUET_PATH)

        self.refresh_views()
        return len(df)

    def sync_options_from_db(self, db_path: Optional[Path] = None) -> int:
        """
        Reconstruct taifex_options_daily.parquet from data/institutional.db.
        Returns the total number of options rows indexed.
        """
        src_db = db_path or INSTITUTIONAL_DB_PATH
        if pl is None or not src_db.exists():
            return -1

        try:
            conn = get_db_connection(str(src_db), timeout=15.0)
            df = pl.read_database(
                """
                SELECT trade_date, contract_month, expiry_date, strike, option_type,
                       close_price, settlement_price, volume, open_interest, fetched_at
                FROM taifex_options_daily
                """,
                conn,
            )
            conn.close()
        except Exception:
            return -1

        if df.is_empty():
            return 0

        OPTIONS_PARQUET_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_parquet = OPTIONS_PARQUET_PATH.parent / f"taifex_options_daily.{os.getpid()}.tmp.parquet"
        df.write_parquet(tmp_parquet, compression="snappy")
        os.replace(tmp_parquet, OPTIONS_PARQUET_PATH)

        self.refresh_views()
        return len(df)

    def sync_regulatory_from_db(self, db_path: Optional[Path] = None) -> int:
        """
        Reconstruct regulatory_status.parquet from data/institutional.db.
        Returns the total number of regulatory records indexed.
        """
        src_db = db_path or INSTITUTIONAL_DB_PATH
        if pl is None or not src_db.exists():
            return -1

        try:
            conn = get_db_connection(str(src_db), timeout=15.0)
            df = pl.read_database(
                """
                SELECT date, stock_id, stock_name, status, disposition_type,
                       period, reason, market, updated_at
                FROM regulatory_status
                """,
                conn,
            )
            conn.close()
        except Exception:
            return -1

        if df.is_empty():
            return 0

        REGULATORY_PARQUET_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_parquet = REGULATORY_PARQUET_PATH.parent / f"regulatory_status.{os.getpid()}.tmp.parquet"
        df.write_parquet(tmp_parquet, compression="snappy")
        os.replace(tmp_parquet, REGULATORY_PARQUET_PATH)

        self.refresh_views()
        return len(df)

    def get_regulatory_record(self, stock_id: str, as_of_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Query latest regulatory status for a stock via DuckDB vectorized scan.
        Falls back to None if not present or lakehouse not ready.
        """
        if not self.is_regulatory_ready():
            return None

        clean_code = str(stock_id).replace(".TWO", "").replace(".TW", "").strip()
        with self._conn_lock:
            try:
                if as_of_date:
                    sql = """
                        SELECT date, stock_id, stock_name, status, disposition_type, period, reason, market
                        FROM regulatory_status
                        WHERE stock_id = ? AND date <= ?
                        ORDER BY date DESC
                        LIMIT 1
                    """
                    row = self._duckdb_conn.execute(sql, (clean_code, str(as_of_date)[:10])).fetchone()
                else:
                    sql = """
                        SELECT date, stock_id, stock_name, status, disposition_type, period, reason, market
                        FROM regulatory_status
                        WHERE stock_id = ?
                        ORDER BY date DESC
                        LIMIT 1
                    """
                    row = self._duckdb_conn.execute(sql, (clean_code,)).fetchone()

                if row:
                    return {
                        "date": row[0],
                        "stock_id": row[1],
                        "stock_name": row[2],
                        "status": row[3],
                        "disposition_type": row[4],
                        "period": row[5],
                        "reason": row[6],
                        "market": row[7],
                    }
                return None
            except Exception:
                return None

    def get_options_surface_data(
        self,
        spot: float,
        days_to_expiry: int = 14,
        as_of_date: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Vectorized high-speed option strike aggregation via DuckDB.
        Sub-10ms execution, returning sorted strikes and OI/volume/prices.
        """
        if not self.is_options_ready():
            return None

        with self._conn_lock:
            try:
                # 1. 取得目標日期
                if as_of_date:
                    target_date = str(as_of_date)[:10]
                else:
                    d_row = self._duckdb_conn.execute("SELECT MAX(trade_date) FROM taifex_options_daily").fetchone()
                    if not d_row or not d_row[0]:
                        return None
                    target_date = d_row[0]

                # 2. 尋找符合或最接近 days_to_expiry 之合約月份 (接線 days_to_expiry 參數)
                m_row = None
                try:
                    m_row = self._duckdb_conn.execute(
                        """
                        SELECT contract_month,
                               ABS(DATEDIFF('day', CAST(trade_date AS DATE), CAST(expiry_date AS DATE)) - ?) as diff_days
                        FROM taifex_options_daily
                        WHERE trade_date = ? AND expiry_date IS NOT NULL AND expiry_date != ''
                        GROUP BY contract_month, trade_date, expiry_date
                        ORDER BY diff_days ASC, SUM(volume) DESC
                        LIMIT 1
                        """,
                        (days_to_expiry, target_date)
                    ).fetchone()
                except Exception:
                    m_row = None

                if not m_row or not m_row[0]:
                    # 若無法計算到期天數差，回退至全市場最大成交量月份
                    m_row = self._duckdb_conn.execute(
                        """
                        SELECT contract_month
                        FROM taifex_options_daily
                        WHERE trade_date = ?
                        GROUP BY contract_month
                        ORDER BY SUM(volume) DESC
                        LIMIT 1
                        """,
                        (target_date,)
                    ).fetchone()
                if not m_row or not m_row[0]:
                    return None
                active_month = m_row[0]

                # 3. 取得最接近 spot 的 21 檔履約價
                st_rows = self._duckdb_conn.execute(
                    """
                    SELECT strike
                    FROM taifex_options_daily
                    WHERE trade_date = ? AND contract_month = ?
                    GROUP BY strike
                    ORDER BY ABS(strike - ?) ASC
                    LIMIT 21
                    """,
                    (target_date, active_month, spot)
                ).fetchall()
                if not st_rows:
                    return None

                strikes = sorted([float(r[0]) for r in st_rows])

                # 4. 向量化聚合計算買賣權未平倉量、成交量與結算價格
                agg_rows = self._duckdb_conn.execute(
                    """
                    SELECT strike,
                           SUM(CASE WHEN option_type='Call' THEN open_interest ELSE 0 END)::BIGINT as c_oi,
                           SUM(CASE WHEN option_type='Put' THEN open_interest ELSE 0 END)::BIGINT as p_oi,
                           SUM(CASE WHEN option_type='Call' THEN volume ELSE 0 END)::BIGINT as c_vol,
                           SUM(CASE WHEN option_type='Put' THEN volume ELSE 0 END)::BIGINT as p_vol,
                           MAX(CASE WHEN option_type='Call' THEN close_price ELSE 0.0 END)::DOUBLE as c_px,
                           MAX(CASE WHEN option_type='Put' THEN close_price ELSE 0.0 END)::DOUBLE as p_px
                    FROM taifex_options_daily
                    WHERE trade_date = ? AND contract_month = ? AND strike >= ? AND strike <= ?
                    GROUP BY strike
                    ORDER BY strike ASC
                    """,
                    (target_date, active_month, strikes[0], strikes[-1])
                ).fetchall()

                return {
                    "target_date": target_date,
                    "active_month": active_month,
                    "strikes": strikes,
                    "data_rows": agg_rows
                }
            except Exception:
                return None


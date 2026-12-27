"""
資料庫存儲層 (Store)
====================
提供 v5.0 所有資料表的 CRUD 操作抽象。
向後相容 scripts/database.py 的 interface。
"""

import os
import sqlite3
import pandas as pd
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, List, Dict, Any

from .schema import TABLE_SCHEMAS
from core.db_helper import get_db_connection


def _normalize_date(val) -> str:
    """將任意日期值正規化為 YYYY-MM-DD，避免 str(Timestamp) 帶出時間戳。"""
    if val is None or (isinstance(val, float) and pd.isna(val)) or val == "":
        return ""
    try:
        return pd.Timestamp(val).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return str(val)[:10]

_strategy_db_env = os.getenv("QUANTOS_STRATEGY_DB_PATH")
DB_FILE = (
    Path(_strategy_db_env).resolve()
    if _strategy_db_env
    else (Path(__file__).resolve().parents[2] / "strategy.db")
)


@contextmanager
def get_connection(db_file=None):
    """取得資料庫連線，自動提交/回滾"""
    conn = get_db_connection(db_file or DB_FILE)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_database(db_file=None):
    """建立所有需要的表"""
    with get_connection(db_file) as conn:
        for table_name, schema in TABLE_SCHEMAS.items():
            conn.execute(schema)
        # PRAGMA 須在任何開啟交易的 DML/DDL 之前執行
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        _migrate_factor_snapshot_columns(conn)
        _migrate_trade_records_open_unique(conn)
        _migrate_trade_records_columns(conn)


def _ensure_table(conn, table_name):
    """確保表存在"""
    if table_name in TABLE_SCHEMAS:
        conn.execute(TABLE_SCHEMAS[table_name])
    if table_name == "factor_snapshots":
        _migrate_factor_snapshot_columns(conn)
    elif table_name == "trade_records":
        _migrate_trade_records_open_unique(conn)
        _migrate_trade_records_columns(conn)


# factor_snapshots 新增欄位（v5.0 基本面深化：杜邦 / ROA / CCC / 盈餘品質）
_FACTOR_SNAPSHOT_NEW_COLUMNS = [
    "roa REAL",
    "roe REAL",
    "dupont_npm REAL",
    "dupont_ato REAL",
    "dupont_em REAL",
    "dso REAL",
    "dio REAL",
    "dpo REAL",
    "ccc REAL",
    "ocf_to_ni REAL",
    "ocf_to_assets REAL",
    "lorentzian_pred REAL",
]


def _migrate_factor_snapshot_columns(conn):
    """為已存在的 factor_snapshots 表補上新欄位（ALTER TABLE ADD COLUMN）。"""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(factor_snapshots)")}
    for col_def in _FACTOR_SNAPSHOT_NEW_COLUMNS:
        col_name = col_def.split()[0]
        if col_name not in existing:
            try:
                conn.execute(f"ALTER TABLE factor_snapshots ADD COLUMN {col_def}")
            except Exception:
                pass


# trade_records 新增部位欄位（Phase 1: 資金與持倉管理）
_TRADE_RECORDS_NEW_COLUMNS = [
    "quantity INTEGER",
    "position_value REAL",
    "risk_budget REAL",
    "lgbm_conf REAL",
    "xgb_conf REAL",
    "lz_pred REAL",
]


def _migrate_trade_records_columns(conn):
    """為已存在的 trade_records 表補上新欄位（ALTER TABLE ADD COLUMN）。"""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(trade_records)")}
    for col_def in _TRADE_RECORDS_NEW_COLUMNS:
        col_name = col_def.split()[0]
        if col_name not in existing:
            try:
                conn.execute(f"ALTER TABLE trade_records ADD COLUMN {col_def}")
            except Exception:
                pass


# 未平倉部位的「同股唯一」最後防線（partial unique index，SQLite 3.8+ 支援）
_TRADE_OPEN_UNIQUE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_trade_records_open_unique "
    "ON trade_records(stock_id) WHERE exit_price IS NULL"
)


def _migrate_trade_records_open_unique(conn):
    """Require unique open positions without rewriting historical evidence.

    Two rows can represent separate fills. Picking the earliest and deleting
    the remainder loses exposure and fees. Stop for reconciliation instead.
    """
    try:
        conn.execute(_TRADE_OPEN_UNIQUE_INDEX)
    except sqlite3.IntegrityError as exc:
        raise sqlite3.IntegrityError("DUPLICATE_OPEN_POSITIONS • 請先核對重複未平倉紀錄，原始資料已保留") from exc


def upsert_dataframe(df: pd.DataFrame, table_name: str, key_columns: List[str],
                     db_file=None):
    """Insert or replace DataFrame into table (UPSERT)"""
    if df.empty:
        return
    with get_connection(db_file) as conn:
        _ensure_table(conn, table_name)
        # DELETE + INSERT for simplicity in SQLite
        existing = pd.read_sql_query(f"SELECT {', '.join(key_columns)} FROM {table_name} LIMIT 0", conn)
        key_cols = key_columns or list(df.columns)
        # Build conditional delete (參數化查詢，防止 SQL 注入)
        for _, row in df[key_cols].iterrows():
            where_clauses = []
            params = []
            for c in key_cols:
                if pd.isna(row[c]):
                    where_clauses.append(f"{c} IS NULL")
                else:
                    where_clauses.append(f"{c} = ?")
                    params.append(row[c])
            conn.execute(f"DELETE FROM {table_name} WHERE {' AND '.join(where_clauses)}", params)
        df.to_sql(table_name, conn, if_exists="append", index=False)


def save_dataframe(df: pd.DataFrame, table_name: str, db_file=None):
    """Full replace table"""
    if df.empty:
        return
    with get_connection(db_file) as conn:
        _ensure_table(conn, table_name)
        conn.execute(f"DELETE FROM {table_name}")
        df.to_sql(table_name, conn, if_exists="append", index=False)


def save_cache(df: pd.DataFrame, table_name: str, db_file=None):
    """save_cache helper (向後相容 scripts/database.py 界面)"""
    save_dataframe(df, table_name, db_file)


def load_cache(table_name: str, columns: List[str], db_file=None) -> pd.DataFrame:
    """load from SQLite"""
    if not os.path.exists(db_file or DB_FILE):
        return pd.DataFrame(columns=columns)
    with get_connection(db_file) as conn:
        tables = pd.read_sql_query(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            conn, params=(table_name,)
        )
        if tables.empty:
            return pd.DataFrame(columns=columns)
        return pd.read_sql_query(f"SELECT * FROM {table_name}", conn)


# === v5.0 因子快照專用 ===
def insert_factor_snapshot(stock_id: str, date: str, factors: Dict[str, Any],
                           db_file=None):
    """寫入單筆因子快照"""
    with get_connection(db_file) as conn:
        _ensure_table(conn, "factor_snapshots")
        row = {**factors, "stock_id": stock_id, "date": date}
        cols = ", ".join(row.keys())
        placeholders = ", ".join("?" for _ in row)
        values = tuple(row.values())
        conn.execute(
            f"INSERT OR REPLACE INTO factor_snapshots ({cols}) VALUES ({placeholders})",
            values
        )
    # best-effort 同步至 DuckDB 鏡像（失敗不阻斷 SQLite 主路徑）
    try:
        from .duckdb_store import upsert_factor_snapshots_duckdb
        upsert_factor_snapshots_duckdb([row])
    except Exception:
        pass


def get_factor_snapshot(stock_id: str, date: str, db_file=None) -> Optional[Dict]:
    """查詢單筆因子快照"""
    with get_connection(db_file) as conn:
        df = pd.read_sql_query(
            "SELECT * FROM factor_snapshots WHERE stock_id=? AND date=?",
            conn, params=(stock_id, date)
        )
        if df.empty:
            return None
        return df.iloc[0].to_dict()


def insert_signal(signal_data: Dict[str, Any], db_file=None):
    """插入訊號記錄"""
    with get_connection(db_file) as conn:
        _ensure_table(conn, "signals")
        cols = ", ".join(signal_data.keys())
        placeholders = ", ".join("?" for _ in signal_data)
        values = tuple(signal_data.values())
        conn.execute(
            f"INSERT INTO signals ({cols}) VALUES ({placeholders})",
            values
        )


def insert_pipeline_run(run_data: Dict[str, Any], db_file=None):
    """插入 pipeline 執行記錄"""
    with get_connection(db_file) as conn:
        _ensure_table(conn, "pipeline_runs")
        cols = ", ".join(run_data.keys())
        placeholders = ", ".join("?" for _ in run_data)
        values = tuple(run_data.values())
        conn.execute(
            f"INSERT OR REPLACE INTO pipeline_runs ({cols}) VALUES ({placeholders})",
            values
        )

def append_trade(conn, record_data: Dict[str, Any]) -> int:
    """Insert within the transaction that checked buying power."""
    fields = {r[1] for r in conn.execute("PRAGMA table_info(trade_records)")}
    if not record_data or not set(record_data) <= fields:
        raise ValueError("Unknown or missing paper trade fields")
    cols = ", ".join(record_data)
    placeholders = ", ".join("?" for _ in record_data)
    cursor = conn.execute(
        f"INSERT INTO trade_records ({cols}) VALUES ({placeholders})", tuple(record_data.values()),
    )
    return cursor.lastrowid


def insert_trade_record(record_data: Dict[str, Any], db_file=None):
    with get_connection(db_file) as conn:
        _ensure_table(conn, "trade_records")
        return append_trade(conn, record_data)


def update_trade_exit(trade_id: int, exit_price: float, exit_date: str, pnl_pct: float, reason: str, db_file=None):
    """更新單筆訂單的出場紀錄"""
    with get_connection(db_file) as conn:
        conn.execute(
            """UPDATE trade_records 
               SET exit_price = ?, exit_date = ?, pnl_pct = ?, exit_reason = ? 
               WHERE id = ?""",
            (exit_price, exit_date, pnl_pct, reason, trade_id)
        )



def check_database_status(db_file=None) -> Dict:
    """查詢資料庫狀態"""
    db_path = db_file or DB_FILE
    if not os.path.exists(db_path):
        return {"exists": False, "tables": {}, "file_size_mb": 0}
    with get_connection(db_path) as conn:
        tables = {}
        for table_name in TABLE_SCHEMAS:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table_name,)
            )
            if cursor.fetchone():
                cursor = conn.execute(f"SELECT COUNT(*) FROM {table_name}")
                count = cursor.fetchone()[0]
                tables[table_name] = count
            else:
                tables[table_name] = 0
        file_size_mb = os.path.getsize(db_path) / (1024 * 1024)
        return {"exists": True, "tables": tables, "file_size_mb": file_size_mb}


# === v5.0 批量操作 ===
def batch_insert_factor_snapshots(snapshots: List[Dict[str, Any]], db_file=None):
    """
    批量寫入因子快照。

    Args:
        snapshots: 因子快照字典清單，每筆需有 stock_id 和 date
    """
    if not snapshots:
        return 0
    inserted = 0
    with get_connection(db_file) as conn:
        _ensure_table(conn, "factor_snapshots")
        for row in snapshots:
            if "stock_id" not in row or "date" not in row:
                continue
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            values = tuple(row.values())
            conn.execute(
                f"INSERT OR REPLACE INTO factor_snapshots ({cols}) VALUES ({placeholders})",
                values
            )
            inserted += 1
    # best-effort 同步至 DuckDB 鏡像（失敗不阻斷 SQLite 主路徑）
    try:
        from .duckdb_store import upsert_factor_snapshots_duckdb
        upsert_factor_snapshots_duckdb(snapshots)
    except Exception:
        pass
    return inserted


def upsert_daily_prices(
    stock_id: str,
    price_df: pd.DataFrame,
    db_file=None,
) -> int:
    """
    將單檔股票的價格 DataFrame 寫入 daily_prices 表（UPSERT）。

    Args:
        stock_id: 股票代碼
        price_df: 需有 date, open, high, low, close, volume 欄位

    Returns:
        寫入筆數
    """
    if price_df.empty:
        return 0

    required = ["date", "open", "high", "low", "close", "volume"]
    missing = [c for c in required if c not in price_df.columns]
    if missing:
        col_map = {"Trading_Volume": "volume", "max": "high", "min": "low"}
        for src, dst in col_map.items():
            if src in price_df.columns and dst in missing:
                price_df = price_df.rename(columns={src: dst})
                missing.remove(dst)
    if any(c in missing for c in ["date", "close"]):
        return 0

    for c in ["open", "high", "low", "volume"]:
        if c not in price_df.columns:
            price_df[c] = 0.0

    df = price_df[required].copy()
    df["stock_id"] = str(stock_id)
    df["turnover_value"] = 0.0

    with get_connection(db_file) as conn:
        _ensure_table(conn, "daily_prices")
        for _, row in df.iterrows():
            conn.execute(
                """INSERT OR REPLACE INTO daily_prices
                   (stock_id, date, open, high, low, close, volume, turnover_value)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["stock_id"], _normalize_date(row["date"]),
                    float(row["open"]), float(row["high"]),
                    float(row["low"]), float(row["close"]),
                    float(row["volume"]), float(row["turnover_value"]),
                )
            )
    return len(df)


def migrate_csv_prices_to_db(
    price_cache_dir: str = "price_cache",
    batch_size: int = 50,
    db_file=None,
    progress_callback=None,
) -> Dict:
    """
    將 price_cache 目錄下的 CSV 價格資料遷移至 daily_prices 表。

    Args:
        price_cache_dir: 價格快取目錄
        batch_size: 每批處理檔案數
        db_file: 資料庫路徑
        progress_callback: fn(completed, total, current_stock) -> None

    Returns:
        {"migrated": N, "skipped": N, "errors": N}
    """
    cache_dir = Path(price_cache_dir)
    if not cache_dir.exists():
        return {"migrated": 0, "skipped": 0, "errors": 0}

    csv_files = sorted(cache_dir.glob("*.csv"))
    total = len(csv_files)
    migrated = 0
    skipped = 0
    errors = 0

    for i, csv_path in enumerate(csv_files):
        stock_id = csv_path.stem
        if progress_callback and i % batch_size == 0:
            progress_callback(i, total, stock_id)

        try:
            df = pd.read_csv(csv_path)
            if df.empty or "close" not in df.columns:
                skipped += 1
                continue
            count = upsert_daily_prices(stock_id, df, db_file)
            if count > 0:
                migrated += 1
            else:
                skipped += 1
        except Exception:
            errors += 1

    if progress_callback:
        progress_callback(total, total, "")

    return {"migrated": migrated, "skipped": skipped, "errors": errors}


def insert_backtest_run(run_data: Dict[str, Any], db_file=None):
    """插入回測記錄"""
    with get_connection(db_file) as conn:
        _ensure_table(conn, "backtest_runs")
        cols = ", ".join(run_data.keys())
        placeholders = ", ".join("?" for _ in run_data)
        values = tuple(run_data.values())
        conn.execute(
            f"INSERT OR REPLACE INTO backtest_runs ({cols}) VALUES ({placeholders})",
            values
        )


def get_daily_prices(
    stock_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db_file=None,
) -> pd.DataFrame:
    """從 daily_prices 表查詢價格"""
    with get_connection(db_file) as conn:
        query = "SELECT * FROM daily_prices WHERE stock_id=?"
        params: list = [str(stock_id)]
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date"
        return pd.read_sql_query(query, conn, params=params)


def get_latest_factor_snapshots(date: Optional[str] = None, db_file=None, limit: Optional[int] = None) -> pd.DataFrame:
    """查詢因子快照。

    Args:
        date: 若指定，只回傳該日期的快照
        db_file: 資料庫路徑（預設使用 DB_FILE）
        limit: 回傳筆數上限（None = 全部，按 stock_id, date 排序取前 N 筆）
    """
    with get_connection(db_file) as conn:
        if date:
            return pd.read_sql_query(
                "SELECT * FROM factor_snapshots WHERE date=?",
                conn, params=(date,)
            )
        query = "SELECT * FROM factor_snapshots"
        if limit:
            query += f" ORDER BY stock_id, date LIMIT {int(limit)}"
        return pd.read_sql_query(query, conn)
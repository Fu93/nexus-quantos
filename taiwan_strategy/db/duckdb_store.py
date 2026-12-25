"""
DuckDB 因子快照儲存層 (DuckDB Factor Snapshot Store)
==================================================
v5.0 系統架構擴展：將 factor_snapshots 以 DuckDB 鏡像加速查詢。

設計原則：
- SQLite (strategy.db) 仍是因子快照的「唯一事實來源」(source of truth)，
  所有寫入都先落 SQLite；DuckDB 是**唯讀加速鏡像**，供分析型查詢
  （IC/IR 橫斷面分析、factor_exposure 聚合）欄位化快速讀取。
- 全程 best-effort：DuckDB 未安裝、檔案不存在、被其他行程寫鎖佔用時，
  所有讀取函式拋例外，由呼叫端回退 SQLite，絕不阻斷既有主路徑。
- 連線採「每操作獨立連線」：避免 uvicorn 多執行緒共用單一 duckdb 連線
  造成的執行緒不安全；本表資料量小（數千列），連線開銷可忽略。

檔案位置：strategy_factor.duckdb（與 strategy.db 同目錄）
"""

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, List, Dict, Any

import pandas as pd

from .schema import TABLE_SCHEMAS

# ─────────────────────────────────────────
# DuckDB 可用性偵測（未安裝時所有操作 graceful degrade）
# ─────────────────────────────────────────
try:
    import duckdb  # type: ignore

    HAS_DUCKDB = True
except ImportError:  # pragma: no cover - 環境未安裝 duckdb 時走 SQLite 回退
    duckdb = None
    HAS_DUCKDB = False

# DuckDB 鏡像檔案：與 strategy.db 同目錄（支援 QUANTOS_STRATEGY_DB_PATH）
_strategy_db_env = os.getenv("QUANTOS_STRATEGY_DB_PATH")
DUCKDB_FACTOR_DB = (
    Path(_strategy_db_env).resolve().parent / "strategy_factor.duckdb"
    if _strategy_db_env
    else (Path(__file__).resolve().parents[2] / "strategy_factor.duckdb")
)


def _factor_table_sql() -> str:
    """回傳 DuckDB 版的 factor_snapshots 建表語句。

    沿用 SQLite schema 的欄位型別（TEXT/REAL/INTEGER 皆為 DuckDB 接受別名），
    並以複合主鍵 (stock_id, date) 支援 INSERT OR REPLACE 增量更新。
    """
    return TABLE_SCHEMAS["factor_snapshots"]


def is_factor_duckdb_ready() -> bool:
    """DuckDB 是否已安裝且鏡像檔案存在。"""
    return HAS_DUCKDB and DUCKDB_FACTOR_DB.exists()


@contextmanager
def get_factor_duckdb_conn(read_only: bool = False):
    """取得 DuckDB 連線（每操作獨立連線）。

    Args:
        read_only: True 時以唯讀模式開啟（分析讀取路徑）；檔案不存在會拋例外。

    Raises:
        ImportError: duckdb 未安裝
        FileNotFoundError: read_only=True 但鏡像檔案不存在
    """
    if not HAS_DUCKDB:
        raise ImportError("duckdb 未安裝，請先執行: pip install duckdb")
    path = str(DUCKDB_FACTOR_DB)
    if read_only:
        if not DUCKDB_FACTOR_DB.exists():
            raise FileNotFoundError(f"DuckDB 鏡像不存在: {DUCKDB_FACTOR_DB}")
        conn = duckdb.connect(path, read_only=True)
    else:
        conn = duckdb.connect(path)
    try:
        yield conn
    finally:
        conn.close()


def ensure_factor_table(conn) -> None:
    """確保 DuckDB 內 factor_snapshots 表存在。"""
    conn.execute(_factor_table_sql())


def _table_columns(conn) -> List[str]:
    """取得 DuckDB 表目前欄位順序。"""
    return [r[0] for r in conn.execute("DESCRIBE factor_snapshots").fetchall()]


# ─────────────────────────────────────────
# 寫入 / 同步
# ─────────────────────────────────────────
def sync_factor_snapshots_from_sqlite(db_file=None) -> int:
    """將 SQLite strategy.db 的 factor_snapshots 全量複製至 DuckDB 鏡像。

    Args:
        db_file: SQLite 路徑（預設使用 store.DB_FILE）

    Returns:
        同步筆數；duckdb 未安裝時回傳 0。
    """
    if not HAS_DUCKDB:
        return 0

    from .store import get_connection

    with get_connection(db_file) as sconn:
        df = pd.read_sql_query("SELECT * FROM factor_snapshots", sconn)

    with get_factor_duckdb_conn() as conn:
        ensure_factor_table(conn)
        conn.execute("DELETE FROM factor_snapshots")
        if df.empty:
            return 0
        conn.register("_snap", df)
        conn.execute("INSERT INTO factor_snapshots SELECT * FROM _snap")
    return len(df)


def upsert_factor_snapshots_duckdb(snapshots: List[Dict[str, Any]]) -> int:
    """增量寫入：以 (stock_id, date) 主鍵 INSERT OR REPLACE。

    由 store.py 在 SQLite 寫入後 best-effort 呼叫；任何失敗都不應阻斷主路徑，
    故內部捕獲例外回傳 0。

    Args:
        snapshots: 因子快照字典清單

    Returns:
        成功寫入 DuckDB 的筆數；失敗回傳 0。
    """
    if not HAS_DUCKDB or not snapshots:
        return 0
    try:
        df = pd.DataFrame(snapshots)
        if df.empty:
            return 0
        if "stock_id" not in df.columns or "date" not in df.columns:
            return 0
        df = df[df["stock_id"].notna() & df["date"].notna()]
        if df.empty:
            return 0
        with get_factor_duckdb_conn() as conn:
            ensure_factor_table(conn)
            cols = [c for c in _table_columns(conn) if c in df.columns]
            if not cols:
                return 0
            cols_sql = ", ".join(cols)
            conn.register("_upsert", df)
            conn.execute(
                f"INSERT OR REPLACE INTO factor_snapshots ({cols_sql}) "
                f"SELECT {cols_sql} FROM _upsert"
            )
        return len(df)
    except Exception as _exc:
        import logging as _logging
        _logging.getLogger(__name__).warning("DuckDB factor_snapshots 寫入失敗: %s", _exc)
        return 0


# ─────────────────────────────────────────
# 讀取（分析加速路徑）
# ─────────────────────────────────────────
def query_factor_snapshots(
    date: Optional[str] = None,
    stock_ids: Optional[List[str]] = None,
    columns: Optional[List[str]] = None,
) -> pd.DataFrame:
    """從 DuckDB 鏡像查詢因子快照（欄位化讀取）。

    Args:
        date: 只回傳該日期的快照
        stock_ids: 只回傳這些股票的快照
        columns: 只回傳這些欄位（None = 全部）

    Raises:
        ImportError / FileNotFoundError / 鎖定錯誤：呼叫端據此回退 SQLite
    """
    cols_sql = ", ".join(columns) if columns else "*"
    where: List[str] = []
    params: list = []
    if date:
        where.append("date = ?")
        params.append(date)
    if stock_ids:
        stock_ids = [str(s) for s in stock_ids]
        where.append(f"stock_id IN ({', '.join('?' for _ in stock_ids)})")
        params.extend(stock_ids)
    sql = f"SELECT {cols_sql} FROM factor_snapshots"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY stock_id, date"

    with get_factor_duckdb_conn(read_only=True) as conn:
        return conn.execute(sql, params).fetchdf()


def factor_snapshot_dates() -> List[str]:
    """回傳鏡像內所有快照日期（升冪）。"""
    with get_factor_duckdb_conn(read_only=True) as conn:
        df = conn.execute("SELECT DISTINCT date FROM factor_snapshots ORDER BY date").fetchdf()
        return df["date"].tolist()


def query_factor_exposure() -> List[Dict[str, Any]]:
    """計算每日因子橫斷面平均（factor_exposure 聚合）。

    Returns:
        [{"date": ..., "fundamental_score": ..., ...}]，與 SQLite 版 _db_query 同形狀。
    """
    sql = """
        SELECT date,
               AVG(fundamental_score) as fundamental_score,
               AVG(pe_percentile) as pe_percentile,
               AVG(pb_percentile) as pb_percentile,
               AVG(rev_yoy) as rev_yoy,
               AVG(rsi) as rsi,
               AVG(adx) as adx,
               AVG(atr_percentile) as atr_percentile,
               AVG(rs_20d) as rs_20d,
               AVG(rs_60d) as rs_60d
        FROM factor_snapshots
        GROUP BY date
        ORDER BY date ASC
    """
    with get_factor_duckdb_conn(read_only=True) as conn:
        df = conn.execute(sql).fetchdf()
    # AVG 對「該日該欄全為 NULL」回傳 NULL → pandas 讀為 NaN，
    # FastAPI JSONResponse 預設 allow_nan=False 會拋
    # `ValueError: Out of range float values are not JSON compliant: nan`，
    # 故統一將 NaN 轉為 None（與 SQLite 路徑回傳 None 的行為一致）。
    # 注意：df.where 在 float 欄位指定 None 仍可能保留 NaN，改用 replace。
    import numpy as np
    df = df.replace({np.nan: None})
    return df.to_dict("records")

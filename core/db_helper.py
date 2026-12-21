# -*- coding: utf-8 -*-
"""
core/db_helper.py - 全系統統一 SQLite 數據庫連線與併發管理核心
================================================================================
本模組提供高可靠性、線程安全、具備自動重試與 WAL 模式之 SQLite 連線閘道。
解決 Windows 多進程（Cron / Watchdog / Paper 交易 / 漏斗掃描）環境下的 database is locked 問題。

核心特性：
1. 自動啟用 WAL 模式 (Write-Ahead Logging) 與 NORMAL 同步，大幅降低讀寫互斥。
2. 內建 busy_timeout (預設 10 秒)，在鎖競爭時自動重試，拒絕立即崩潰。
3. 嚴格採用 Context Manager (with 語句) 確保連線資源與交易邊界確定性釋放。
4. 提供唯讀與讀寫連線工廠，相容原生 sqlite3 介面。
5. 2026-10-10 (N2): readonly=True 以 URI mode=ro 開啟唯讀連線（不建目錄、
   不設 WAL）；全庫生產路徑的 raw sqlite3.connect 已收斂至此（棘輪:
   tools/audit_raw_sqlite.py 只擋新增）。
"""

import os
import time
import sqlite3
from contextlib import contextmanager
from typing import Generator, Optional, Any, Tuple, List, Union

DEFAULT_BUSY_TIMEOUT_MS = 10000  # 10 秒
DEFAULT_TIMEOUT_SEC = 10.0


def _normalize_db_uri(db_path: Union[str, os.PathLike], readonly: bool = False) -> str:
    """把檔案路徑正規化為 SQLite URI；已是 URI 或 :memory: 者原樣回傳。

    Windows 反斜線一律轉為正斜線 —— SQLite URI 規格要求。支援 str 與 Path 物件。
    """
    path_str = str(db_path)
    if path_str == ":memory:" or path_str.startswith("file:"):
        return path_str
    posix = os.path.abspath(path_str).replace("\\", "/")
    return f"file:{posix}?mode=ro" if readonly else posix

def get_db_connection(
    db_path: str,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    wal_mode: bool = True,
    row_factory: bool = False,
    readonly: bool = False,
) -> sqlite3.Connection:
    """
    建立並回傳經強化之 SQLite 連線物件。
    
    :param db_path: 資料庫檔案路徑
    :param timeout: 連線逾時秒數 (預設 10.0 秒)
    :param wal_mode: 是否啟用 WAL 模式 (預設 True)
    :param row_factory: 是否啟用 sqlite3.Row 映射 (預設 False)
    :param readonly: 2026-10-10 新增(N2): 以 URI mode=ro 開啟唯讀連線。
        唯讀模式不建立父目錄、不下 WAL 等寫入型 PRAGMA，僅設 busy_timeout。
    :return: sqlite3.Connection 物件
    """
    if readonly:
        conn = sqlite3.connect(
            _normalize_db_uri(db_path, readonly=True), uri=True, timeout=timeout
        )
        try:
            cur = conn.cursor()
            busy_ms = int(timeout * 1000) if timeout > 0 else DEFAULT_BUSY_TIMEOUT_MS
            cur.execute(f"PRAGMA busy_timeout = {busy_ms};")
            cur.close()
        except sqlite3.Error:
            pass
        if row_factory:
            conn.row_factory = sqlite3.Row
        return conn

    parent_dir = os.path.dirname(os.path.abspath(db_path))
    if parent_dir and not os.path.exists(parent_dir):
        os.makedirs(parent_dir, exist_ok=True)

    conn = sqlite3.connect(db_path, timeout=timeout)

    busy_ms = int(timeout * 1000) if timeout > 0 else DEFAULT_BUSY_TIMEOUT_MS
    try:
        cur = conn.cursor()
        cur.execute(f"PRAGMA busy_timeout = {busy_ms};")
        if wal_mode:
            cur.execute("PRAGMA journal_mode = WAL;")
            cur.execute("PRAGMA synchronous = NORMAL;")
            cur.execute("PRAGMA temp_store = MEMORY;")
            cur.execute("PRAGMA cache_size = -64000;")
        cur.close()
    except sqlite3.Error:
        pass

    if row_factory:
        conn.row_factory = sqlite3.Row

    return conn


@contextmanager
def db_session(
    db_path: str,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    wal_mode: bool = True,
    row_factory: bool = False,
    commit_on_exit: bool = True,
    readonly: bool = False,
) -> Generator[sqlite3.Connection, None, None]:
    """
    資料庫交易與生命週期 Context Manager。
    退出時自動提交交易；發生例外時自動 Rollback 並釋放連線。
    
    用法:
        with db_session("data/market_data.db") as conn:
            conn.execute("INSERT INTO ...")
    """
    conn = get_db_connection(
        db_path, timeout=timeout, wal_mode=wal_mode, row_factory=row_factory,
        readonly=readonly,
    )
    try:
        yield conn
        if commit_on_exit:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def db_cursor(
    db_path: str,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    wal_mode: bool = True,
    row_factory: bool = False,
    commit_on_exit: bool = True,
    readonly: bool = False,
) -> Generator[sqlite3.Cursor, None, None]:
    """
    資料庫游標 Context Manager，簡化單次查詢/寫入流程。
    
    用法:
        with db_cursor("data/market_data.db", row_factory=True) as cur:
            cur.execute("SELECT * FROM market WHERE code = ?", ("2330",))
            row = cur.fetchone()
    """
    with db_session(
        db_path, timeout=timeout, wal_mode=wal_mode, row_factory=row_factory,
        commit_on_exit=commit_on_exit, readonly=readonly,
    ) as conn:
        cursor = conn.cursor()
        try:
            yield cursor
        finally:
            cursor.close()


def safe_execute_with_retry(
    db_path_or_conn: Union[str, sqlite3.Connection],
    sql: str,
    params: Union[Tuple, List] = (),
    max_retries: int = 3,
    retry_delay: float = 0.2
) -> List[Any]:
    """
    在遭遇高併發鎖衝突時具備指數退避重試的執行函式。
    適用於只讀查詢或輕量更新。
    """
    last_err = None
    for attempt in range(max_retries):
        try:
            if isinstance(db_path_or_conn, str):
                with db_session(db_path_or_conn) as conn:
                    cur = conn.cursor()
                    cur.execute(sql, params)
                    return cur.fetchall()
            else:
                cur = db_path_or_conn.cursor()
                cur.execute(sql, params)
                return cur.fetchall()
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() or "busy" in str(e).lower():
                last_err = e
                time.sleep(retry_delay * (2 ** attempt))
            else:
                raise
    raise last_err or sqlite3.OperationalError("Exceeded max retries on database operation")


def enable_wal_for_directory(dir_path: str) -> List[str]:
    """
    批次掃描指定目錄下所有 .db 檔案，強制初始化開啟 WAL 模式。
    """
    updated_dbs = []
    if not os.path.exists(dir_path):
        return updated_dbs

    for root, _, files in os.walk(dir_path):
        for f in files:
            if f.endswith(".db"):
                full_path = os.path.join(root, f)
                try:
                    conn = sqlite3.connect(full_path, timeout=5.0)
                    cur = conn.cursor()
                    cur.execute("PRAGMA journal_mode = WAL;")
                    cur.execute("PRAGMA synchronous = NORMAL;")
                    cur.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS};")
                    conn.close()
                    updated_dbs.append(full_path)
                except Exception:
                    pass
    return updated_dbs


# 進程內已確保過的索引 (db_path, index_name) — 避免每次連線重複執行 DDL
_index_ensured = set()


def ensure_index(db_path: str, index_name: str, table: str, columns: str) -> bool:
    """
    冪等確保索引存在（進程內每 (db, index) 只執行一次）。
    2026-09-29 新增：self-healing 性能索引（例：institutional_daily 145 萬列缺
    (code, trade_date) 索引時, 每檔股票查詢 0.1s 全表掃描 × 三個引擎）。
    table/columns 僅接受內部常數, 不得傳入外部輸入。失敗靜默（唯讀用途不受影響）。
    """
    key = (os.path.abspath(db_path), index_name)
    if key in _index_ensured:
        return True
    try:
        with db_session(db_path) as conn:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table} ({columns})")
        _index_ensured.add(key)
        return True
    except Exception:
        return False

# -*- coding: utf-8 -*-
"""
api/database.py
Thread-safe SQLite database helpers and WAL mode configuration.
"""
import sqlite3
import logging
from pathlib import Path
from typing import List, Dict, Any

from core.paths import STRATEGY_DB_PATH
from core.db_helper import db_session, get_db_connection

_log = logging.getLogger("twquant.api.database")

def init_sqlite_wal():
    """Enable SQLite WAL mode and busy timeout across all candidate databases."""
    base_dir = Path(__file__).resolve().parent.parent
    db_candidates = [
        STRATEGY_DB_PATH,
        base_dir / "data" / "signals.db",
        base_dir / "data" / "crypto_signals.db",
        base_dir / "data" / "circuit_breaker.db",
        base_dir / "data" / "market_data.db",
    ]
    for db_p in db_candidates:
        if db_p and Path(db_p).exists():
            try:
                with db_session(str(db_p), timeout=15.0) as conn:
                    conn.execute("PRAGMA journal_mode=WAL;")
                    conn.execute("PRAGMA synchronous=NORMAL;")
                    conn.execute("PRAGMA busy_timeout=15000;")
            except Exception:
                pass

def db_query(sql: str, params=(), strict: bool = False) -> List[Dict[str, Any]]:
    """Helper to query strategy.db safely and return list of dicts.

    2026-10-11 修復(P2-6, 深度審計):
      (a) 舊碼手動 connect/close 且無 try/finally → 例外時連線洩漏。
          改走 core.db_helper.db_session，由 finally 保證連線釋放（唯讀 URI，不建立目錄/WAL）。
      (b) 舊碼 `except: return []` 使「查詢失敗」與「查無資料」不可區分（失敗被偽裝成空結果）。
          現在失敗一律以 ERROR 記錄（不再靜默），並可用 strict=True 讓呼叫端要求 fail-honest 上拋。
          預設仍回傳 [] 以相容既有「空結果 → 降級回退」語義（如 /api/strategy_health 的 CSV 回退）。
    """
    try:
        with db_session(
            str(STRATEGY_DB_PATH), timeout=15.0,
            row_factory=True, commit_on_exit=False, readonly=True,
        ) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    except Exception as exc:
        _log.error("db_query 失敗 (查詢失敗不等於查無資料): %s: %s | sql=%s", type(exc).__name__, exc, sql)
        if strict:
            raise
        return []

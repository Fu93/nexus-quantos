#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/apply_db_indexes.py
全面優化資料庫索引 (SQLite Index Migration)
為 signals.db, crypto_signals.db, crypto_sig_hist.db, market_data.db 建立高效索引
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.db_helper import get_db_connection

DATA_DIR = os.path.join(BASE_DIR, "data")

INDEXES = {
    os.path.join(DATA_DIR, "signals.db"): [
        "CREATE INDEX IF NOT EXISTS idx_signals_date_code ON signals (record_date DESC, code)",
        "CREATE INDEX IF NOT EXISTS idx_signals_code ON signals (code, record_date DESC)",
    ],
    os.path.join(DATA_DIR, "crypto_signals.db"): [
        "CREATE INDEX IF NOT EXISTS idx_crypto_sig_ts ON crypto_sig (ts DESC)",
        "CREATE INDEX IF NOT EXISTS idx_crypto_sig_symbol ON crypto_sig (symbol, ts DESC)",
        "CREATE INDEX IF NOT EXISTS idx_crypto_sig_gen_ver ON crypto_sig (gen_ver, ts DESC)",
    ],
    os.path.join(DATA_DIR, "crypto_sig_hist.db"): [
        "CREATE INDEX IF NOT EXISTS idx_hist_scorestudy_rule_ts ON hist_scorestudy (rule_ver, ts)",
        "CREATE INDEX IF NOT EXISTS idx_hist_scorestudy_symbol ON hist_scorestudy (symbol, ts)",
        "CREATE INDEX IF NOT EXISTS idx_hist_sig_ts ON hist_sig (ts)",
    ],
    os.path.join(DATA_DIR, "market_data.db"): [
        "CREATE INDEX IF NOT EXISTS idx_market_fetched_at ON market (fetched_at DESC)",
    ],
}

def apply_indexes():
    total_created = 0
    for db_path, stmts in INDEXES.items():
        if not os.path.exists(db_path):
            print(f"[SKIP] DB not found: {db_path}")
            continue
        try:
            with get_db_connection(db_path) as conn:
                for stmt in stmts:
                    conn.execute(stmt)
                    total_created += 1
            print(f"[OK] Applied indexes for {os.path.basename(db_path)}")
        except Exception as e:
            print(f"[FAIL] Error indexing {os.path.basename(db_path)}: {e}")
    print(f"\n[DONE] Total index statements executed: {total_created}")

if __name__ == "__main__":
    apply_indexes()

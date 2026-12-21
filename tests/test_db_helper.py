# -*- coding: utf-8 -*-
"""
tests/test_db_helper.py - SQLite 連線工具與高併發壓力單元測試
================================================================================

2026-10-10 (N2) 擴充：
  全庫生產路徑的 raw sqlite3.connect 已全數收斂到 core/db_helper（統一閘道），
  並新增 readonly=True（URI mode=ro）與棘輪 tools/audit_raw_sqlite.py。
  閘道本身的正確性因此等於全系統的正確性，本檔補上對應不變量：
    - 唯讀連線不得能寫入；目標檔不存在時要大聲失敗（不得靜默建出空 DB）。
    - 唯讀與讀寫均支援 row_factory（sqlite3.Row）。
    - db_session 離開時一定關閉連線。
    - :memory: 連線不受目錄/WAL 邏輯影響。
  原檔（WAL/busy_timeout、commit/rollback、6 執行緒併發壓測、config 模組）保留。
"""

import os
import time
import shutil
import sqlite3
import tempfile
import unittest
import threading
from concurrent.futures import ThreadPoolExecutor

from core.db_helper import (
    get_db_connection,
    db_session,
    db_cursor,
    safe_execute_with_retry,
    enable_wal_for_directory
)
from core.config import load_dotenv, get_str, get_int, get_bool, mask_secret


class TestDbHelper(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_db_")
        self.db_path = os.path.join(self.test_dir, "test.db")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_wal_mode_and_timeout(self):
        """測試是否正確配置 WAL 模式與 busy_timeout"""
        conn = get_db_connection(self.db_path, timeout=5.0, wal_mode=True)
        cur = conn.cursor()
        mode = cur.execute("PRAGMA journal_mode;").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")
        
        timeout_val = cur.execute("PRAGMA busy_timeout;").fetchone()[0]
        self.assertEqual(timeout_val, 5000)
        conn.close()

    def test_session_commit_and_rollback(self):
        """測試 db_session 自動 Commit 與例外 Rollback"""
        with db_session(self.db_path) as conn:
            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);")
            conn.execute("INSERT INTO users (name) VALUES ('Alice');")

        # 驗證 Alice 存在
        with db_cursor(self.db_path) as cur:
            row = cur.execute("SELECT name FROM users WHERE id = 1;").fetchone()
            self.assertEqual(row[0], "Alice")

        # 測試例外 rollback
        try:
            with db_session(self.db_path) as conn:
                conn.execute("INSERT INTO users (name) VALUES ('Bob');")
                raise ValueError("模擬中斷")
        except ValueError:
            pass

        with db_cursor(self.db_path) as cur:
            names = [r[0] for r in cur.execute("SELECT name FROM users;").fetchall()]
            self.assertIn("Alice", names)
            self.assertNotIn("Bob", names)

    def test_high_concurrency_stress(self):
        """模擬 8 個線程高頻併發讀寫，驗證零鎖死 (Zero 'database is locked')"""
        with db_session(self.db_path) as conn:
            conn.execute("CREATE TABLE counter (id INTEGER PRIMARY KEY, val INTEGER);")
            conn.execute("INSERT INTO counter (id, val) VALUES (1, 0);")

        errors = []

        def worker(worker_id):
            try:
                for i in range(15):
                    # 讀寫混用
                    with db_session(self.db_path, timeout=10.0, wal_mode=True) as conn:
                        cur = conn.cursor()
                        cur.execute("SELECT val FROM counter WHERE id = 1;")
                        cur.fetchone()
                        cur.execute("UPDATE counter SET val = val + 1 WHERE id = 1;")
                    time.sleep(0.005)
            except Exception as e:
                errors.append((worker_id, str(e)))

        threads = []
        for wid in range(6):
            t = threading.Thread(target=worker, args=(wid,))
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

        self.assertEqual(len(errors), 0, f"併發發生鎖定錯誤: {errors}")

        with db_cursor(self.db_path) as cur:
            total = cur.execute("SELECT val FROM counter WHERE id = 1;").fetchone()[0]
            self.assertEqual(total, 6 * 15)

    def test_config_module(self):
        """測試 core.config 設定模組"""
        self.assertEqual(mask_secret("1234567890"), "123...890")
        self.assertEqual(mask_secret("abc"), "***")
        self.assertEqual(mask_secret(None), "<EMPTY>")

        os.environ["__TEST_CFG_STR"] = "hello"
        os.environ["__TEST_CFG_INT"] = "42"
        os.environ["__TEST_CFG_BOOL"] = "true"

        self.assertEqual(get_str("__TEST_CFG_STR"), "hello")
        self.assertEqual(get_int("__TEST_CFG_INT"), 42)
        self.assertTrue(get_bool("__TEST_CFG_BOOL"))

    # ------------------------------------------------------------------
    # 2026-10-10 (N2) 新增：統一閘道的唯讀 / 關閉 / 記憶體不變量
    # ------------------------------------------------------------------

    def test_readonly_connection_rejects_writes(self):
        """唯讀連線 (readonly=True) 可讀但不得能寫入"""
        with db_session(self.db_path) as conn:
            conn.execute("CREATE TABLE x (a INTEGER);")
            conn.execute("INSERT INTO x VALUES (1);")

        ro = get_db_connection(self.db_path, readonly=True, row_factory=True)
        try:
            self.assertEqual(ro.execute("SELECT a FROM x;").fetchone()["a"], 1)
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO x VALUES (2);")
        finally:
            ro.close()

    def test_readonly_missing_file_fails_loudly(self):
        """唯讀目標檔不存在時要大聲失敗，且不得靜默建出空 DB"""
        missing = os.path.join(self.test_dir, "missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            get_db_connection(missing, readonly=True)
        self.assertFalse(os.path.exists(missing))

    def test_row_factory_returns_mapping_rows(self):
        """row_factory=True 回傳可按鍵取值的 sqlite3.Row"""
        with db_session(self.db_path, row_factory=True) as conn:
            conn.execute("CREATE TABLE x (a INTEGER);")
            conn.execute("INSERT INTO x VALUES (3);")
        with db_session(self.db_path, row_factory=True) as conn:
            row = conn.execute("SELECT a FROM x;").fetchone()
            self.assertEqual(row["a"], 3)

    def test_db_session_closes_connection_on_exit(self):
        """db_session 離開時一定關閉連線（原 with sqlite3.connect 不會關）"""
        with db_session(self.db_path) as conn:
            pass
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1;")

    def test_memory_connection_works(self):
        """:memory: 連線不受目錄 / WAL 邏輯影響"""
        conn = get_db_connection(":memory:")
        try:
            conn.execute("CREATE TABLE m (a INTEGER);")
            conn.execute("INSERT INTO m VALUES (1);")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM m;").fetchone()[0], 1)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()

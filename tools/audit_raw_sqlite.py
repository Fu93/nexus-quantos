# -*- coding: utf-8 -*-
"""
tools/audit_raw_sqlite.py
Raw SQLite 連線棘輪 (Raw sqlite3.connect Ratchet)
================================================================================

為什麼需要這個工具 (2026-10-10, N2)
--------------------------------------------------------------------------------
遷移前實測：生產路徑有 **110 處 raw `sqlite3.connect`、分布 50 個檔案**
（`core/` 65 處/28 檔、`api/`、`taiwan_strategy/`、根目錄
生產腳本）。每一處都是一條獨立的連線路徑：沒有統一的 busy_timeout、沒有
WAL、沒有鎖衝突重試 —— 而 `core/db_helper.py` 檔頭自述的職責正是解決
「Windows 多進程（Cron / Watchdog / Paper 交易 / 漏斗掃描）下的 database is
locked」。也就是說：閘道存在，但四分之三的車流不走閘道。

一次性遷移不難；難的是它**不再長回來**。新增一行 `sqlite3.connect(...)` 是
最順手的寫法，而它的代價（沒有 busy_timeout → 鎖競爭時直接崩潰；沒有 WAL →
讀寫互斥）在平順環境完全看不出來，只在壓力下現形。所以本工具做的不是
「警告」，而是 CI 會紅的棘輪：

  1. 盤點生產路徑的 raw sqlite3.connect；
  2. 與 `tools/raw_sqlite_baseline.json` 比對 —— **只在新增加時失敗**。

唯一允許的例外是 `core/db_helper.py` 自身（SSOT；`enable_wal_for_directory`
等內部實作必須直接使用 sqlite3）。

掃描範圍刻意與 `audit_fail_open_excepts` 一致（生產路徑；`tools/`、`research/`、
`tests/` 等開發路徑不在此限），根目錄僅納入生產腳本，測試檔（`test_*.py`、
`conftest.py`）排除。

退出碼: 0 = 通過; 1 = 棘輪觸發或 baseline 缺失。
用法:
    python -m tools.audit_raw_sqlite
    python -m tools.audit_raw_sqlite --no-baseline       # 僅盤點
    python -m tools.audit_raw_sqlite --update-baseline    # 人工審核後收緊
"""

import argparse
import json
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_PATH = os.path.join(BASE_DIR, "tools", "raw_sqlite_baseline.json")

SCAN_DIRS = ["core", "api", "pipelines", "taiwan_strategy"]
SCAN_ROOT_FILES = True

EXCLUDE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules",
    "scratch", "_archive", "_retired_bak", "data", "price_cache", "modules",
    ".gemini", "experiments",
}

#: 唯讀的 SSOT：連線閘道本身的實作必須直接使用 sqlite3。
#: 除此之外沒有第二個例外 —— 要開例外請先證明 db_helper 做不到。
SKIP_REL = {"core/db_helper.py"}

_CALL_RE = re.compile(r"(?<![\w.])sqlite3\.connect\s*\(")


def _iter_python_files():
    for d in SCAN_DIRS:
        root_dir = os.path.join(BASE_DIR, d)
        if not os.path.isdir(root_dir):
            continue
        for root, dirs, files in os.walk(root_dir):
            dirs[:] = [sub for sub in dirs if sub not in EXCLUDE_DIRS]
            for name in files:
                if name.endswith(".py"):
                    yield os.path.join(root, name)

    if SCAN_ROOT_FILES:
        for name in sorted(os.listdir(BASE_DIR)):
            p = os.path.join(BASE_DIR, name)
            if not (os.path.isfile(p) and name.endswith(".py")):
                continue
            # 測試檔不屬生產路徑
            if name.startswith("test_") or name == "conftest.py":
                continue
            yield p


def scan_repo():
    """回傳 (per_file_count, 實際掃描檔數)。"""
    per_file = {}
    scanned = 0
    for path in _iter_python_files():
        rel = os.path.relpath(path, BASE_DIR).replace("\\", "/")
        if rel in SKIP_REL:
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                src = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        scanned += 1
        n = len(_CALL_RE.findall(src))
        if n:
            per_file[rel] = n
    return per_file, scanned


def load_baseline():
    if not os.path.exists(BASELINE_PATH):
        return None
    try:
        with open(BASELINE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    files = data.get("files")
    return files if isinstance(files, dict) else {}


def write_baseline(per_file):
    payload = {
        "note": (
            "Raw sqlite3.connect 棘輪（生產路徑）。統一閘道為 core/db_helper.py；"
            "唯一例外是 db_helper 自身。此基準只允許下降，新增連線會讓 CI 失敗。"
        ),
        "total": sum(per_file.values()),
        "files": dict(sorted(per_file.items())),
    }
    with open(BASELINE_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return payload["total"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Raw sqlite3.connect ratchet")
    parser.add_argument("--update-baseline", action="store_true",
                        help="以目前掃描結果覆寫 baseline（需人工審核後才執行）")
    parser.add_argument("--no-baseline", action="store_true",
                        help="忽略 baseline，只做盤點（永遠回傳 0）")
    args = parser.parse_args(argv)

    current, n_scanned = scan_repo()
    total = sum(current.values())

    if n_scanned == 0:
        print("[FAIL] 掃描到零個 .py 檔案 —— 工具沒有真的在掃描，"
              "而不是程式碼乾淨。")
        return 1

    print("=" * 78)
    print("  Raw SQLite Connection Audit (db_helper SSOT ratchet)")
    print("=" * 78)
    print(f"  掃描生產檔案數: {n_scanned}")
    print(f"  raw sqlite3.connect 總數: {total}")
    if current:
        for rel, n in sorted(current.items()):
            print(f"    {n:>3}  {rel}")
    else:
        print("    (無 —— 生產路徑全部走 core/db_helper)")

    if args.update_baseline:
        new_total = write_baseline(current)
        print(f"\n[BASELINE] 已寫入（total={new_total}）到 "
              f"{os.path.relpath(BASELINE_PATH, BASE_DIR).replace(chr(92), '/')}")
        return 0

    if args.no_baseline:
        print("\n[INFO] --no-baseline: 僅盤點，未執行棘輪比對。")
        return 0

    baseline = load_baseline()
    if baseline is None:
        print("\n[FAIL] 找不到或無法解析 baseline。首次使用請執行："
              "\n       python -m tools.audit_raw_sqlite --update-baseline")
        return 1

    baseline_total = sum(baseline.values())
    print(f"\n  baseline 總數: {baseline_total}")

    added = {}
    for rel, n in current.items():
        base_n = baseline.get(rel, 0)
        if n > base_n:
            added[rel] = n - base_n
    for rel, base_n in baseline.items():
        if rel not in current and base_n > 0:
            print(f"[INFO] 較 baseline 減少（可收緊 baseline）: -{base_n}  {rel}")

    if added:
        n_add = sum(added.values())
        print(f"\n[FAIL] raw sqlite3.connect 增加了 {n_add} 處 —— 棘輪已觸發：")
        for rel, k in sorted(added.items()):
            print(f"    +{k}  {rel}")
        print("\n  原則：生產路徑連線一律走 core/db_helper："
              "\n    - 讀寫: get_db_connection(path) / db_session(path)"
              "\n    - 唯讀: get_db_connection(path, readonly=True) / "
              "db_session(path, readonly=True)"
              "\n  它提供 WAL、busy_timeout、鎖衝突重試與唯讀 URI；"
              "\n  直接使用 sqlite3.connect 會繞過全部防護。")
        return 1

    print(f"\n[PASS] 無新增 raw SQLite 連線（總數 {total}，"
          f"與 baseline 持平或更少）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

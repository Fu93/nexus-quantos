# -*- coding: utf-8 -*-
"""
tools/audit_test_collection.py
測試收集數量棘輪 (Test Collection Ratchet)
================================================================================

為什麼需要這個工具
--------------------------------------------------------------------------------
本專案的 CI 與文件曾長期宣稱「827 / 972 / 998 個測試、94 個測試檔」，
但實測 `pytest tests/` 只收集到 6 項 —— 測試檔在重構中消失了，而**沒有任何
機制會發現這件事**。所有「已驗證」的宣稱因此失去基礎（見
docs/PROJECT_AUDIT_2026-10-10.md 的 P0）。

本工具把「測試不得默默變少」變成機械可判定的棘輪：

  1. 執行 `pytest tests/ --collect-only -q` 取得實際可收集的測試數；
  2. 與 `tools/test_collection_baseline.json` 比對；
  3. 數量**下降**時以非零 exit 失敗（上升永遠允許）。

設計約束
--------------------------------------------------------------------------------
- 只棘輪「收集到的數量」，不假裝能判斷測試品質（那需要人讀）。
- 收集失敗（collection error）本身即失敗 —— 因為那通常代表 import 壞掉。
- 基準值由 `--update` 明確更新，避免數字被無聲改寫。
"""

import argparse
import json
import os
import re
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_PATH = os.path.join(BASE_DIR, "tools", "test_collection_baseline.json")
COLLECT_TARGET = "tests/"
_COUNT_RE = re.compile(r"(\d+)\s+tests?\s+collected")


def collect_count() -> int:
    """執行 pytest 僅收集（不執行），回傳可收集的測試總數。"""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", COLLECT_TARGET,
         "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=BASE_DIR, capture_output=True, text=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout[-4000:])
        sys.stderr.write(proc.stderr[-4000:])
        sys.exit(f"[FAIL] pytest --collect-only 失敗 (exit {proc.returncode})"
                 f" —— 通常代表有測試檔 import 壞掉")
    match = _COUNT_RE.search(proc.stdout)
    if not match:
        sys.exit(f"[FAIL] 無法解析收集到的測試數:\n{proc.stdout[-2000:]}")
    return int(match.group(1))


def _read_baseline() -> int:
    if not os.path.exists(BASELINE_PATH):
        return 0
    with open(BASELINE_PATH, "r", encoding="utf-8") as fh:
        return int(json.load(fh).get("collected", 0))


def _write_baseline(count: int) -> None:
    with open(BASELINE_PATH, "w", encoding="utf-8") as fh:
        json.dump({"collected": count,
                   "note": "測試收集數棘輪；只允許上升。更新請用 --update。"},
                  fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="測試收集數量棘輪")
    parser.add_argument("--update", action="store_true",
                        help="以目前收集數改寫 baseline（僅在刻意變更時使用）")
    args = parser.parse_args()

    count = collect_count()

    if args.update:
        _write_baseline(count)
        print(f"[OK] baseline 已更新為 {count}")
        return 0

    baseline = _read_baseline()
    print(f"收集到的測試數: {count}  (baseline: {baseline})")

    if count < baseline:
        sys.exit(f"[FAIL] 測試數量下降 {baseline} -> {count} —— "
                 f"測試不得默默消失；若為刻意的移除，請以 --update 明確更新基準。")
    print("[OK] 測試數量未低於 baseline")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

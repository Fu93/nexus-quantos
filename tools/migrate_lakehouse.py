# -*- coding: utf-8 -*-
"""
tools/migrate_lakehouse.py
Time-Series Columnar Lakehouse Migration & Sync CLI
================================================================================
Synchronizes discrete JSON caches (data/tw_cache/*.json) and SQLite databases
into DuckDB-accelerated Snappy Parquet files under data/lakehouse/.

Usage:
    python -m tools.migrate_lakehouse --all
    python -m tools.migrate_lakehouse --bars
    python -m tools.migrate_lakehouse --institutional
"""

import sys
import time
import argparse
from pathlib import Path

# Add project root to path
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.lakehouse_manager import LakehouseManager


def run_migration(bars: bool = True, inst: bool = True) -> int:
    print("=" * 70)
    print("  Nexus QuantOS Lakehouse Migration (DuckDB + Parquet)")
    print("=" * 70)

    mgr = LakehouseManager.get_instance()
    success = True

    if bars:
        print("[1/2] Rebuilding daily_bars.parquet from data/tw_cache/*.json...")
        t0 = time.time()
        cnt = mgr.sync_bars_from_cache()
        t_cost = time.time() - t0
        if cnt >= 0:
            print(f"      [OK] Indexed {cnt:,} daily bars in {t_cost:.2f}s")
        else:
            print("      [FAIL] Failed to index daily bars")
            success = False

    if inst:
        print("[2/2] Rebuilding institutional_daily.parquet from data/institutional.db...")
        t0 = time.time()
        cnt = mgr.sync_institutional_from_db()
        t_cost = time.time() - t0
        if cnt >= 0:
            print(f"      [OK] Indexed {cnt:,} institutional records in {t_cost:.2f}s")
        else:
            print("      [FAIL] Failed to index institutional records")
            success = False

    print("-" * 70)
    if success:
        print("  [PASS] Lakehouse migration completed successfully.")
        return 0
    else:
        print("  [FAIL] Lakehouse migration encountered errors.")
        return 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Nexus QuantOS Lakehouse Migration Tool")
    parser.add_argument("--bars", action="store_true", help="Sync daily bars from JSON cache")
    parser.add_argument("--institutional", action="store_true", help="Sync institutional daily from SQLite")
    parser.add_argument("--all", action="store_true", help="Sync all data lakehouse partitions")

    args = parser.parse_args()
    if not (args.bars or args.institutional or args.all):
        # Default to all
        args.all = True

    do_bars = args.bars or args.all
    do_inst = args.institutional or args.all
    sys.exit(run_migration(bars=do_bars, inst=do_inst))


if __name__ == "__main__":
    main()

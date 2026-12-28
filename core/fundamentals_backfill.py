# -*- coding: utf-8 -*-
"""
core/fundamentals_backfill.py
=============================
Resumable full-universe ROE / Piotroski F-Score backfill.

Why this module exists
----------------------
The MOPS statement endpoints are a real, credential-free source, but they are
per-company and rate-limited.  MOPS also has a market-wide summary, but that
summary omits the ``長期借款`` line required by the existing F-Score formula.
This module therefore uses the same FinMind datasets that produced the existing
108 values, but through the public endpoint (a token is optional).  MOPS remains
the independent parity/fallback source in ``core.mops_fundamentals``.

Invariants
----------
* Only periods actually returned by the source are written.
* Existing periods are never overwritten (``merge_series`` is merge-only).
* A code with no usable statements is recorded as ``no_data``; it is not
  zero-filled or assigned a synthetic score.
* A code with ROE but missing balance-sheet inputs for an F-Score is recorded
  as ``partial`` and keeps only the ROE series.
* State is flushed atomically and a rerun resumes from the last completed code.

Usage::

    python -m core.fundamentals_backfill --all --workers 4
    python -m core.fundamentals_backfill --codes 1101,1102 --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.mops_fundamentals import merge_series as merge_series
from core.quarterly_storage import read_object as _read_json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
ROE_PATH = os.path.join(DATA_DIR, "roe_monthly.json")
FS_PATH = os.path.join(DATA_DIR, "piotroski_monthly.json")
STATE_PATH = os.path.join(DATA_DIR, "fundamentals_backfill_state.json")
API_URL = "https://api.finmindtrade.com/api/v4/data"
_SSL = ssl.create_default_context()
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def _token() -> str:
    env_path = os.path.expanduser("~/.config/finmind/env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("FINMIND_TOKEN="):
                        return line.strip().split("=", 1)[1].strip().strip("'\"")
        except OSError:
            pass
    return os.environ.get("FINMIND_TOKEN", "")


def _finmind(dataset: str, code: str, start_date: str, *, timeout: int = 30,
             retries: int = 3) -> List[Dict[str, Any]]:
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        return []
    params = {"dataset": dataset, "data_id": code, "start_date": start_date}
    token = _token()
    if token:
        params["token"] = token
    url = API_URL + "?" + urllib.parse.urlencode(params)
    last: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            if payload.get("msg") == "success":
                rows = payload.get("data")
                return rows if isinstance(rows, list) else []
            raise RuntimeError(f"FinMind {dataset} {code}: {payload.get('msg')}")
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (402, 429):
                time.sleep(5.0 * (attempt + 1))
            elif attempt < retries:
                time.sleep(1.0 + attempt)
        except Exception as exc:
            last = exc
            if attempt < retries:
                time.sleep(1.0 + attempt)
    if last is not None:
        raise last
    return []


def _latest_published_quarter() -> int:
    """Zero-based quarter index using Taiwan's end-of-day filing proxy."""
    from core.market_time import market_today
    from core.pit_engine import PointInTimeCalendar
    y, q = PointInTimeCalendar.get_available_quarter(market_today().isoformat())
    return y * 4 + q - 1


def build_series(fin: Sequence[Dict[str, Any]], bal: Sequence[Dict[str, Any]],
                 cf: Sequence[Dict[str, Any]], *, code: str | None = None
                 ) -> Tuple[List[Tuple[str, float]], List[Tuple[str, int]]]:
    """Keep the latest four eligible quarters of a recent issuer history."""
    from core.quarterly_quality import from_finmind, metrics, series
    cutoff = _latest_published_quarter()
    results = [r for r in metrics(from_finmind(fin, bal, cf, code=code))
               if r.year * 4 + r.season - 1 <= cutoff and (r.roe is not None or r.fscore is not None)]
    if not results:
        return [], []
    last = results[-1].year * 4 + results[-1].season - 1
    if last < cutoff - 1:
        return [], []
    return series([r for r in results if r.year * 4 + r.season - 1 >= last - 3])


def fetch_code(code: str, start_date: str = "2024-01-01",
               pause: float = 0.2) -> Dict[str, Any]:
    """Fetch one symbol from all three FinMind statements and derive both series."""
    fin = _finmind("TaiwanStockFinancialStatements", code, start_date)
    if pause:
        time.sleep(max(0.0, pause))
    bal = _finmind("TaiwanStockBalanceSheet", code, start_date)
    if pause:
        time.sleep(max(0.0, pause))
    cf = _finmind("TaiwanStockCashFlowsStatement", code, start_date)
    roe, fscore = build_series(fin, bal, cf, code=code)
    return {"code": code, "roe": roe, "fscore": fscore,
            "rows": {"fin": len(fin), "bal": len(bal), "cf": len(cf)},
            "source": "FINMIND_PUBLIC"}


def _fetch_safe(code: str, start_date: str, pause: float) -> Dict[str, Any]:
    try:
        return fetch_code(code, start_date, pause)
    except Exception as exc:
        return {"code": code, "roe": [], "fscore": [],
                "error": type(exc).__name__, "source": "FINMIND_PUBLIC"}


def bulk_backfill(codes: Sequence[str], *, start_date: str = "2024-01-01",
                  workers: int = 4, pause: float = 0.2,
                  resume_path: str = STATE_PATH, retry: bool = False,
                  flush_every: int = 25, dry_run: bool = False,
                  progress: bool = True) -> Dict[str, Any]:
    """Resumable full-universe backfill; only missing periods are merged."""
    from core.fundamental_coverage import required_month
    from core.quarterly_storage import backfill_batch

    return backfill_batch(
        codes, source="FINMIND_PUBLIC", fetch=lambda c: _fetch_safe(c, start_date, pause),
        roe_path=ROE_PATH, score_path=FS_PATH, month=required_month(),
        scope={"start_date": start_date}, resume_path=resume_path,
        retry=retry, workers=workers, flush_every=flush_every, dry_run=dry_run, progress=progress,
    )


def select_todo(full: bool = True, codes: Optional[Sequence[str]] = None,
                roe_path: str = ROE_PATH, fs_path: str = FS_PATH) -> List[str]:
    from core.fundamental_coverage import coverage_flags, required_month, select_codes
    from core.mops_fundamentals import is_stock_code

    selected = list(codes) if codes is not None else select_codes(full=full)
    roe_db, fs_db = _read_json(roe_path), _read_json(fs_path)
    month = required_month()
    return [c for c in selected
            if is_stock_code(c) and not all(coverage_flags(roe_db, fs_db, c, month))]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="全市場 ROE / F-Score 可續跑回填")
    parser.add_argument("--all", action="store_true", help="全市場普通股 (4 位數、非 0 開頭)")
    parser.add_argument("--codes", help="逗號分隔代碼")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--pause", type=float, default=0.2)
    parser.add_argument("--start", default="2024-01-01", help="FinMind 起始日")
    parser.add_argument("--resume", default=STATE_PATH)
    parser.add_argument("--retry", action="store_true", help="重跑 state 已完成代碼")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--status", action="store_true", help="只印覆盖率")
    args = parser.parse_args(argv)

    from core.fundamental_coverage import compute_and_write_status, compute_status, format_status

    inspect_status = compute_status if args.dry_run else compute_and_write_status
    if args.status:
        print(format_status(inspect_status(run_scope="full")))
        return 0
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        parser.error("離線模式無法下載財報。可使用 --status 查閱本機覆蓋率。")

    codes = None
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    todo = select_todo(full=args.all or not codes, codes=codes)
    if args.limit:
        todo = todo[:max(0, args.limit)]

    before = inspect_status(run_scope="full")
    print("回填前: " + format_status(before))
    print(f"待補: {len(todo)} 檔 | source=FINMIND_PUBLIC | start={args.start}")
    stats = bulk_backfill(todo, start_date=args.start, workers=args.workers,
                          pause=args.pause, resume_path=args.resume,
                          retry=args.retry, dry_run=args.dry_run)
    print("回填結果: " + " ".join(
        f"{k}={stats.get(k)}" for k in
        ("requested", "todo", "processed", "with_data", "partial", "no_data",
         "errors", "roe_added", "fscore_added", "kept_existing", "elapsed_seconds", "done_total")
    ))
    if not args.dry_run:
        print("回填後: " + format_status(compute_and_write_status(run_scope="full")))
    return int(stats["errors"] > 0)


if __name__ == "__main__":
    sys.exit(main())

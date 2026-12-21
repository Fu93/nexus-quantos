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
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
ROE_PATH = os.path.join(DATA_DIR, "roe_monthly.json")
FS_PATH = os.path.join(DATA_DIR, "piotroski_monthly.json")
STATE_PATH = os.path.join(DATA_DIR, "fundamentals_backfill_state.json")
API_URL = "https://api.finmindtrade.com/api/v4/data"
_SSL = ssl.create_default_context()
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def _read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _atomic_write(path: str, data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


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


def _available_month(report_date: str) -> str:
    """Report period -> conservative availability month (same as existing files)."""
    y = int(report_date[:4])
    m = int(report_date[5:7])
    q = (m - 1) // 3 + 1
    if q == 4:
        return f"{y + 1:04d}-03"
    return f"{y:04d}-{q * 3 + 2:02d}"


def _quarter_index(date: str) -> int:
    year = int(date[:4])
    month = int(date[5:7])
    return year * 4 + (month - 1) // 3


def _latest_published_quarter() -> int:
    """Last publication-complete quarter, mirroring the MOPS helper."""
    now = datetime.now()
    y, m = now.year, now.month
    if m >= 11:
        return y * 4 + 1  # Q3
    if m >= 8:
        return y * 4 + 1  # Q2
    if m >= 5:
        return y * 4 + 0  # Q1
    if m >= 3:
        return (y - 1) * 4 + 3  # prior Q4
    return (y - 1) * 4 + 0  # prior Q1


def _keymap(rows: Iterable[Dict[str, Any]], fields: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        name = row.get("type")
        date = row.get("date")
        if name in fields and date:
            out.setdefault(str(date), {})[fields[name]] = row.get("value")
    return out


def build_series(fin: Sequence[Dict[str, Any]], bal: Sequence[Dict[str, Any]],
                 cf: Sequence[Dict[str, Any]]) -> Tuple[List[Tuple[str, float]], List[Tuple[str, int]]]:
    """Compute ROE and F-Score exactly as the existing FinMind loaders do.

    ``fin`` carries single-quarter income values.  ``cf`` carries the provider's
    year-to-date operating cash flow, matching the existing F-Score definition;
    no new convention is introduced here.
    """
    fin_k = _keymap(fin, {"IncomeAfterTaxes": "ni", "Revenue": "rev",
                          "GrossProfit": "gp"})
    bal_k = _keymap(bal, {"TotalAssets": "ta", "CurrentAssets": "ca",
                          "CurrentLiabilities": "cl", "LongtermBorrowings": "lb",
                          "OrdinaryShare": "sh"})
    eq_k = _keymap(bal, {"EquityAttributableToOwnersOfParent": "eq", "Equity": "eq"})
    # Prefer equity attributable to the parent; fall back only when the field
    # is absent, exactly as fetch_roe_finmind.py does.
    for date, row in eq_k.items():
        explicit = _keymap([x for x in bal if x.get("date") == date and
                            x.get("type") == "EquityAttributableToOwnersOfParent"],
                           {"EquityAttributableToOwnersOfParent": "eq"})
        if explicit:
            row["eq"] = explicit[date]["eq"]
    cf_ocf: Dict[str, Any] = {}
    for row in cf:
        if row.get("type") in ("CashFlowsFromOperatingActivities",
                               "NetCashInflowFromOperatingActivities") and row.get("date"):
            cf_ocf[str(row["date"])] = row.get("value")

    def single_quarter_ocf(period: str) -> Optional[float]:
        """FinMind cash flow is YTD; convert to the single quarter MOPS uses."""
        current = cf_ocf.get(period)
        if current is None:
            return None
        month = int(period[5:7])
        quarter = (month - 1) // 3 + 1
        if quarter == 1:
            return current
        year = int(period[:4])
        # Quarter ends are 03-31, 06-30, 09-30, 12-31.
        prev_period = {2: f"{year:04d}-03-31", 3: f"{year:04d}-06-30",
                       4: f"{year:04d}-09-30"}.get(quarter)
        prev_value = cf_ocf.get(prev_period) if prev_period else None
        if prev_value is None:
            return None
        return current - prev_value

    periods = sorted(set(fin_k) & set(bal_k))
    if not periods:
        return [], []
    latest_idx = _quarter_index(periods[-1])
    # Do not label a stale history as current coverage.  A code must have
    # reported no more than one quarter behind the publication-complete
    # quarter, and we retain the latest four quarters only.
    if latest_idx < _latest_published_quarter() - 1:
        return [], []
    keep_from = latest_idx - 3

    roe: List[Tuple[str, float]] = []
    fs: List[Tuple[str, int]] = []
    for i, period in enumerate(periods):
        if _quarter_index(period) < keep_from:
            continue
        if i == 0:
            continue
        prev = periods[i - 1]
        cur_bal = bal_k.get(period, {})
        prev_bal = bal_k.get(prev, {})
        cur_fin = fin_k.get(period, {})
        prev_fin = fin_k.get(prev, {})
        ni = cur_fin.get("ni")
        eq_now = eq_k.get(period, {}).get("eq")
        eq_prev = eq_k.get(prev, {}).get("eq")
        if ni is not None and eq_now and eq_prev and eq_now > 0 and eq_prev > 0:
            roe.append((_available_month(period),
                        round((ni / ((eq_now + eq_prev) / 2)) * 100 * 4, 3)))

        rev = cur_fin.get("rev")
        gp = cur_fin.get("gp")
        rev_p = prev_fin.get("rev")
        gp_p = prev_fin.get("gp")
        ta = cur_bal.get("ta")
        ta_p = prev_bal.get("ta")
        ca = cur_bal.get("ca")
        cl = cur_bal.get("cl")
        ca_p = prev_bal.get("ca")
        cl_p = prev_bal.get("cl")
        lb = cur_bal.get("lb")
        lb_p = prev_bal.get("lb")
        sh = cur_bal.get("sh")
        sh_p = prev_bal.get("sh")
        ocf = single_quarter_ocf(period)
        ni_p = prev_fin.get("ni")
        required = (ni, ni_p, rev, rev_p, ta, ta_p, ca, cl, ca_p, cl_p,
                    lb, lb_p, sh, sh_p, gp, gp_p, ocf)
        # A nine-point F-Score is only comparable when every input exists.
        # Missing lines must leave the code partial, never produce a 7/9 that
        # looks like a complete score.
        if any(x is None for x in required) or ta <= 0 or ta_p <= 0 or cl <= 0 or cl_p <= 0:
            continue
        score = 0
        if ni > 0:
            score += 1
        if ocf > 0:
            score += 1
        if (ni / ta) > (ni_p / ta_p):
            score += 1
        if ocf > ni:
            score += 1
        if lb < lb_p:
            score += 1
        if (ca / cl) > (ca_p / cl_p):
            score += 1
        if sh <= sh_p:
            score += 1
        if (gp / rev) > (gp_p / rev_p):
            score += 1
        if (rev / ta) > (rev_p / ta_p):
            score += 1
        fs.append((_available_month(period), score))
    return roe, fs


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
    roe, fscore = build_series(fin, bal, cf)
    return {"code": code, "roe": roe, "fscore": fscore,
            "rows": {"fin": len(fin), "bal": len(bal), "cf": len(cf)},
            "source": "FINMIND_PUBLIC"}


def _fetch_safe(code: str, start_date: str, pause: float) -> Dict[str, Any]:
    try:
        return fetch_code(code, start_date, pause)
    except Exception as exc:
        return {"code": code, "roe": [], "fscore": [],
                "error": f"{type(exc).__name__}: {exc}", "source": "FINMIND_PUBLIC"}


def merge_series(existing: Any, incoming: Iterable[Sequence[Any]]) -> Tuple[List[Any], int]:
    """Add only unseen periods; never overwrite an existing period."""
    current = list(existing) if isinstance(existing, (list, tuple)) else []
    seen = {str(x[0]) for x in current if isinstance(x, (list, tuple)) and x}
    added = 0
    for item in incoming:
        key = str(item[0])
        if key in seen:
            continue
        current.append(list(item))
        seen.add(key)
        added += 1
    current.sort(key=lambda x: str(x[0]) if isinstance(x, (list, tuple)) else "")
    return current, added


def _load_state(path: str) -> Dict[str, Any]:
    data = _read_json(path)
    return data if isinstance(data, dict) else {}


def bulk_backfill(codes: Sequence[str], *, start_date: str = "2024-01-01",
                  workers: int = 4, pause: float = 0.2,
                  resume_path: str = STATE_PATH, retry: bool = False,
                  flush_every: int = 25, dry_run: bool = False,
                  progress: bool = True) -> Dict[str, Any]:
    """Resumable full-universe backfill; only missing periods are merged."""
    codes = list(dict.fromkeys(str(c).strip() for c in codes if str(c).strip()))
    state = _load_state(resume_path)
    if state.get("start_date") != start_date:
        state = {"version": 1, "start_date": start_date, "done": {}, "failed": {}}
    done = dict(state.get("done") or {})
    failed = dict(state.get("failed") or {})
    todo = codes if retry else [c for c in codes if c not in done]

    roe_db = _read_json(ROE_PATH)
    fs_db = _read_json(FS_PATH)
    stats: Dict[str, Any] = {
        "source": "FINMIND_PUBLIC", "requested": len(codes), "todo": len(todo),
        "processed": 0, "with_data": 0, "partial": 0, "no_data": 0,
        "errors": 0, "roe_added": 0, "fscore_added": 0,
    }
    started = time.time()

    def flush() -> None:
        if dry_run:
            return
        _atomic_write(ROE_PATH, roe_db)
        _atomic_write(FS_PATH, fs_db)
        state["done"] = done
        state["failed"] = failed
        state["updated_at"] = datetime.now().isoformat(timespec="seconds")
        state["elapsed_seconds"] = round(time.time() - started, 1)
        _atomic_write(resume_path, state)

    if not todo:
        stats["elapsed_seconds"] = 0.0
        stats["done_total"] = len(done)
        return stats

    workers = max(1, min(int(workers), 8))
    if workers == 1:
        results = (_fetch_safe(c, start_date, pause) for c in todo)
        executor = None
    else:
        executor = ThreadPoolExecutor(max_workers=workers)
        futures = [executor.submit(_fetch_safe, c, start_date, pause) for c in todo]
        results = (f.result() for f in as_completed(futures))

    try:
        for i, result in enumerate(results, 1):
            code = result["code"]
            if result.get("error"):
                stats["errors"] += 1
                failed[code] = result["error"]
                continue
            roe, fscore = result.get("roe") or [], result.get("fscore") or []
            old_roe, added_roe = merge_series(roe_db.get(code), roe)
            old_fs, added_fs = merge_series(fs_db.get(code), fscore)
            if roe:
                roe_db[code] = old_roe
            if fscore:
                fs_db[code] = old_fs
            stats["processed"] += 1
            stats["roe_added"] += added_roe
            stats["fscore_added"] += added_fs
            if roe and fscore:
                stats["with_data"] += 1
                done[code] = {"status": "ok", "roe_added": added_roe,
                              "fscore_added": added_fs, "rows": result.get("rows")}
                failed.pop(code, None)
            elif roe or fscore:
                stats["partial"] += 1
                done[code] = {"status": "partial",
                              "reason": ("FSCORE_INPUTS_MISSING" if roe
                                         else "ROE_INPUTS_MISSING"),
                              "roe_added": added_roe, "fscore_added": added_fs,
                              "rows": result.get("rows")}
                failed.pop(code, None)
            else:
                stats["no_data"] += 1
                done[code] = {"status": "no_data", "reason": "NO_USABLE_STATEMENTS",
                              "rows": result.get("rows")}
            if progress and (i % flush_every == 0 or i == len(todo)):
                print(f"  FinMind 進度 {i}/{len(todo)} | ok={stats['with_data']} "
                      f"partial={stats['partial']} no_data={stats['no_data']} "
                      f"roe+{stats['roe_added']} fscore+{stats['fscore_added']}",
                      flush=True)
            if i % flush_every == 0:
                flush()
    except Exception as exc:
        stats["error"] = f"{type(exc).__name__}: {exc}"
        failed["__run__"] = stats["error"]
    finally:
        if executor is not None:
            executor.shutdown(wait=True)
        flush()

    stats["elapsed_seconds"] = round(time.time() - started, 1)
    stats["done_total"] = len(done)
    stats["failed_total"] = len(failed)
    return stats


def select_todo(full: bool = True, codes: Optional[Sequence[str]] = None,
                roe_path: str = ROE_PATH, fs_path: str = FS_PATH) -> List[str]:
    from core.fundamental_coverage import select_codes
    from core.mops_fundamentals import is_stock_code

    selected = list(codes) if codes is not None else select_codes(full=full)
    roe_db, fs_db = _read_json(roe_path), _read_json(fs_path)
    return [c for c in selected
            if is_stock_code(c) and (c not in roe_db or c not in fs_db)]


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

    from core.fundamental_coverage import compute_and_write_status, format_status

    if args.status:
        print(format_status(compute_and_write_status(run_scope="full")))
        return 0

    codes = None
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    todo = select_todo(full=args.all or not codes, codes=codes)
    if args.limit:
        todo = todo[:max(0, args.limit)]

    before = compute_and_write_status(run_scope="full")
    print("回填前: " + format_status(before))
    print(f"待補: {len(todo)} 檔 | source=FINMIND_PUBLIC | start={args.start}")
    stats = bulk_backfill(todo, start_date=args.start, workers=args.workers,
                          pause=args.pause, resume_path=args.resume,
                          retry=args.retry, dry_run=args.dry_run)
    print("回填結果: " + " ".join(
        f"{k}={stats.get(k)}" for k in
        ("requested", "todo", "processed", "with_data", "partial", "no_data",
         "errors", "roe_added", "fscore_added", "elapsed_seconds", "done_total")
    ))
    if not args.dry_run:
        print("回填後: " + format_status(compute_and_write_status(run_scope="full")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

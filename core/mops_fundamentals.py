# -*- coding: utf-8 -*-
"""
core/mops_fundamentals.py
=========================
Credential-free ROE / Piotroski F-Score backfill from the official MOPS
financial-statement endpoints (公開資訊觀測站).

Sources (all official, no FinMind token):
- ``ajax_t164sb03`` balance sheet
- ``ajax_t164sb04`` income statement
- ``ajax_t164sb05`` cash-flow statement

The fetcher stores only periods it actually observed.  It never interpolates,
carries values forward, or overwrites an existing period with a different value.
A quarter with missing statement fields is skipped, not guessed.

Outputs (same shapes as the existing FinMind/yfinance loaders):
- ``data/roe_monthly.json``          {code: [(available_ym, roe_pct), ...]}
- ``data/piotroski_monthly.json``    {code: [(available_ym, fscore), ...]}

Usage:
    python -m core.mops_fundamentals --codes 2330,2454 --years 2025..2026
    python -m core.mops_fundamentals --codes 2330 --dry-run
    python -m core.mops_fundamentals --limit 5          # first 5 tracked symbols
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import ssl
import sys
import threading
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

MOPS_BASE = "https://mopsov.twse.com.tw/mops/web/"
ENDPOINTS = {
    "balance": "ajax_t164sb03",
    "income": "ajax_t164sb04",
    "cashflow": "ajax_t164sb05",
}
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Content-Type": "application/x-www-form-urlencoded",
}
_SSL = ssl.create_default_context()

# MOPS returns HTTP 307 with a "FOR SECURITY REASONS" page when a client
# requests too quickly.  Retrying immediately makes the block longer, so all
# threads share a cooldown and wait it out instead of hammering the endpoint.
_BLOCK_LOCK = threading.Lock()
_BLOCK_UNTIL = 0.0
_BLOCK_COOLDOWN = 90.0


def _wait_for_mops() -> None:
    while True:
        with _BLOCK_LOCK:
            wait = _BLOCK_UNTIL - time.time()
        if wait <= 0:
            return
        time.sleep(min(wait, 5.0))


def _mark_mops_blocked() -> None:
    global _BLOCK_UNTIL
    with _BLOCK_LOCK:
        _BLOCK_UNTIL = max(_BLOCK_UNTIL, time.time() + _BLOCK_COOLDOWN)

# Exact MOPS labels (normalized by _clean_label).
_LABELS = {
    "assets": ("資產總額", "資產總計"),
    "current_assets": ("流動資產合計",),
    "current_liabilities": ("流動負債合計",),
    "long_term_borrowings": ("長期借款",),
    "shares": ("普通股股本",),
    "equity_parent": ("歸屬於母公司業主之權益合計",),
    "equity_total": ("權益總額", "權益總計"),
    "revenue": ("營業收入合計",),
    "gross_profit": ("營業毛利（毛損）", "營業毛利（毛損）淨額"),
    "net_income": ("本期淨利（淨損）",),
    "operating_cash_flow": ("營業活動之淨現金流入（流出）",),
}


def _clean_label(value: Any) -> str:
    s = html.unescape(str(value or ""))
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("\u3000", "").replace(" ", "").strip()
    return s.replace("（", "(").replace("）", ")")


def _num(value: Any) -> Optional[float]:
    s = _clean_label(value).replace(",", "")
    if s in ("", "-", "--", "---", "N/A", "NA"):
        return None
    # MOPS occasionally renders negative values as parentheses.
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def _table_rows(body: str) -> List[List[str]]:
    match = re.search(r"<table[^>]*hasBorder[^>]*>(.*?)</table>", body, re.S)
    if not match:
        return []
    rows: List[List[str]] = []
    for raw in re.findall(r"<tr[^>]*>(.*?)</tr>", match.group(1), re.S):
        cells = [
            _clean_label(re.sub(r"<[^>]+>", "", c))
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", raw, re.S)
        ]
        if cells:
            rows.append(cells)
    return rows


def _header_and_body(rows: Sequence[Sequence[str]]) -> Tuple[Optional[List[str]], List[List[str]]]:
    for i, row in enumerate(rows):
        if row and "會計項目" in _clean_label(row[0]):
            return list(row), [list(r) for r in rows[i + 1:]]
    return None, []


def _current_column(header: Sequence[str], roc_year: int, kind: str) -> Optional[int]:
    """Pick the current-year value column.

    Balance sheet: first current date (quarter-end).
    Income/cash flow: last current-year column.  For Q2/Q3 MOPS puts the
    single-quarter column before the cumulative YTD column; the last current
    column is the YTD value used to derive single quarters.
    """
    candidates = [
        i for i, cell in enumerate(header)
        if i > 0 and f"{roc_year}年" in _clean_label(cell)
    ]
    if not candidates:
        return None
    if kind == "balance":
        return candidates[0]
    # Income/cash-flow must use the cumulative YTD amount, not the
    # single-quarter column (which has a "%" column beside it for Q1/Q2/Q3).
    ytd = [
        i for i in candidates
        if "01月01日" in _clean_label(header[i]) or "年度" in _clean_label(header[i])
    ]
    return ytd[0] if ytd else candidates[-1]


def _find_value(rows: Sequence[Sequence[str]], names: Sequence[str],
                column: int) -> Optional[float]:
    wanted = {_clean_label(n) for n in names}
    for row in rows:
        if not row:
            continue
        if _clean_label(row[0]) in wanted:
            return _num(row[column]) if column < len(row) else None
    return None


def _parse_statement(rows: Sequence[Sequence[str]], year: int, kind: str) -> Dict[str, Optional[float]]:
    header, body = _header_and_body(rows)
    if not header:
        return {}
    # MOPS headers use ROC years (民國), while the public API uses AD years.
    col = _current_column(header, year - 1911, kind)
    if col is None:
        return {}
    # MOPS has a second header row: 金額, %, 金額, % ...
    # The first header index therefore maps to data cell 2*index-1 when the
    # percentage sub-columns are present (income and balance sheets).
    subheader = body[0] if body else []
    if any("%" in str(cell) for cell in subheader):
        col = 2 * col - 1
    if kind == "balance":
        equity = _find_value(body, _LABELS["equity_parent"], col)
        if equity is None:
            equity = _find_value(body, _LABELS["equity_total"], col)
        return {
            "assets": _find_value(body, _LABELS["assets"], col),
            "current_assets": _find_value(body, _LABELS["current_assets"], col),
            "current_liabilities": _find_value(body, _LABELS["current_liabilities"], col),
            "long_term_borrowings": _find_value(body, _LABELS["long_term_borrowings"], col),
            "shares": _find_value(body, _LABELS["shares"], col),
            "equity": equity,
        }
    if kind == "income":
        return {
            "revenue": _find_value(body, _LABELS["revenue"], col),
            "gross_profit": _find_value(body, _LABELS["gross_profit"], col),
            "net_income": _find_value(body, _LABELS["net_income"], col),
        }
    return {"operating_cash_flow": _find_value(body, _LABELS["operating_cash_flow"], col)}


def _fetch_rows(code: str, board: str, year: int, season: int, kind: str,
                timeout: int = 30, retries: int = 2,
                pause: float = 0.0) -> Optional[List[List[str]]]:
    data = {
        "step": "1",
        "firstin": "ture",
        "off": "1",
        "isQuery": "Y",
        "TYPEK": board,
        "year": str(year - 1911),
        "season": f"{season:02d}",
        "co_id": str(code),
    }
    url = MOPS_BASE + ENDPOINTS[kind]
    for attempt in range(retries + 1):
        _wait_for_mops()
        try:
            req = urllib.request.Request(
                url, data=urllib.parse.urlencode(data).encode("utf-8"),
                headers=_HEADERS, method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as resp:
                if not (200 <= resp.status < 300):
                    return None
                body = resp.read().decode("utf-8", "replace")
            if "FOR SECURITY REASONS" in body or "無法顯示" in body:
                _mark_mops_blocked()
                if attempt < retries:
                    continue
                return None
            rows = _table_rows(body)
            return rows or None
        except urllib.error.HTTPError as exc:
            if exc.code == 307:
                _mark_mops_blocked()
                if attempt < retries:
                    continue
                return None
            if attempt < retries:
                time.sleep(1.0 + attempt)
        except Exception:
            if attempt < retries:
                time.sleep(1.0 + attempt)
        finally:
            if pause:
                time.sleep(max(0.0, pause))
    return None


def _available_month(year: int, season: int) -> str:
    """Publication-safe availability month, matching the existing loaders."""
    if season == 4:
        return f"{year + 1:04d}-03"
    return f"{year:04d}-{season * 3 + 2:02d}"


def is_stock_code(code: str) -> bool:
    """MOPS statements are for 4-digit common stocks, not ETFs/ETNs/warrants."""
    c = str(code).strip()
    return len(c) == 4 and c.isdigit() and not c.startswith("0")


def _board(code: str) -> str:
    try:
        from core.board_registry import guess_board
        return "otc" if str(guess_board(code)).upper() == ".TWO" else "sii"
    except Exception:
        return "otc" if str(code).startswith("6") else "sii"


def fetch_quarter(code: str, year: int, season: int, *, pause: float = 0.0) -> Optional[Dict[str, Any]]:
    """Fetch and parse one official quarter; None if any required table is absent."""
    board = _board(code)
    bal_rows = _fetch_rows(code, board, year, season, "balance", pause=pause)
    inc_rows = _fetch_rows(code, board, year, season, "income", pause=pause)
    cf_rows = _fetch_rows(code, board, year, season, "cashflow", pause=pause)
    if not (bal_rows and inc_rows and cf_rows):
        return None
    bal = _parse_statement(bal_rows, year, "balance")
    inc = _parse_statement(inc_rows, year, "income")
    cf = _parse_statement(cf_rows, year, "cashflow")
    if not bal or not inc or not cf:
        return None
    if bal.get("assets") is None or bal.get("equity") is None:
        return None
    if inc.get("net_income") is None:
        return None
    return {"year": year, "season": season, "balance": bal, "income": inc,
            "cashflow": cf, "source": "MOPS"}


def _derive_single_quarters(quarters: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """MOPS income/cash flow are YTD; convert them to single quarters.

    Balance-sheet values stay point-in-time.  Q1 is already single-quarter.
    Q2/Q3/Q4 = current YTD - prior-quarter YTD; annual Q4 = annual - Q3 YTD.
    """
    by_key = {(int(q["year"]), int(q["season"])): q for q in quarters}
    out: List[Dict[str, Any]] = []
    for (year, season), q in sorted(by_key.items()):
        inc = dict(q.get("income") or {})
        cf = dict(q.get("cashflow") or {})
        if season > 1:
            prev = by_key.get((year, season - 1))
            if not prev:
                continue
            for field in ("revenue", "gross_profit", "net_income"):
                cur_v = inc.get(field)
                prev_v = (prev.get("income") or {}).get(field)
                if cur_v is None or prev_v is None:
                    inc[field] = None
                else:
                    inc[field] = cur_v - prev_v
            ocf = cf.get("operating_cash_flow")
            prev_ocf = (prev.get("cashflow") or {}).get("operating_cash_flow")
            cf["operating_cash_flow"] = (
                None if ocf is None or prev_ocf is None else ocf - prev_ocf
            )
        out.append({**q, "income": inc, "cashflow": cf})
    return out


def build_records(quarters: Sequence[Dict[str, Any]]) -> Tuple[List[Tuple[str, float]], List[Tuple[str, int]]]:
    """Derive ROE and F-Score series from observed adjacent quarters only."""
    qs = _derive_single_quarters(quarters)
    roe: List[Tuple[str, float]] = []
    fs: List[Tuple[str, int]] = []
    for i in range(1, len(qs)):
        cur, prev = qs[i], qs[i - 1]
        # Do not bridge a missing quarter (e.g. FY2025 Q2 absent, Q3 present).
        if (int(cur["year"]), int(cur["season"])) != (
            int(prev["year"]), int(prev["season"]) + 1
        ) and not (cur["season"] == 1 and prev["season"] == 4 and cur["year"] == prev["year"] + 1):
            continue
        bi, bp = cur["balance"], prev["balance"]
        ii, ip = cur["income"], prev["income"]
        ci, cp = cur["cashflow"], prev["cashflow"]
        month = _available_month(int(cur["year"]), int(cur["season"]))

        ni, ni_p = ii.get("net_income"), ip.get("net_income")
        eq, eq_p = bi.get("equity"), bp.get("equity")
        if ni is not None and eq and eq_p and eq > 0 and eq_p > 0:
            roe.append((month, round((ni / ((eq + eq_p) / 2)) * 100 * 4, 3)))

        ta, ta_p = bi.get("assets"), bp.get("assets")
        ca, cl = bi.get("current_assets"), bi.get("current_liabilities")
        ca_p, cl_p = bp.get("current_assets"), bp.get("current_liabilities")
        lb, lb_p = bi.get("long_term_borrowings"), bp.get("long_term_borrowings")
        sh, sh_p = bi.get("shares"), bp.get("shares")
        rev, rev_p = ii.get("revenue"), ip.get("revenue")
        gp, gp_p = ii.get("gross_profit"), ip.get("gross_profit")
        ocf = ci.get("operating_cash_flow")
        required = (ni, ni_p, ta, ta_p, ca, cl, ca_p, cl_p, lb, lb_p,
                    sh, sh_p, rev, rev_p, gp, gp_p, ocf)
        if any(v is None for v in required):
            continue
        if ta <= 0 or ta_p <= 0 or cl <= 0 or cl_p <= 0:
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
        if rev > 0 and rev_p > 0 and (gp / rev) > (gp_p / rev_p):
            score += 1
        if (rev / ta) > (rev_p / ta_p):
            score += 1
        fs.append((month, score))
    return roe, fs


def _fetch_code(code: str, periods: Sequence[Tuple[int, int]], pause: float) -> Dict[str, Any]:
    quarters: List[Dict[str, Any]] = []
    for year, season in periods:
        q = fetch_quarter(code, year, season, pause=pause)
        if q:
            quarters.append(q)
    roe, fscore = build_records(quarters)
    return {"code": code, "quarters": len(quarters), "roe": roe, "fscore": fscore}


def recent_periods(today: Optional[Any] = None) -> List[Tuple[int, int]]:
    """Last two publication-complete quarters, including the prior quarter when needed."""
    d = today or datetime.now().date()
    y, m = d.year, d.month
    if m >= 11:
        return [(y, 2), (y, 3)]
    if m >= 8:
        return [(y, 1), (y, 2)]
    if m >= 5:
        return [(y - 1, 4), (y, 1)]
    if m >= 3:
        return [(y - 1, 3), (y - 1, 4)]
    return [(y - 1, 1), (y - 1, 2)]


def _load_state(path: str) -> Dict[str, Any]:
    data = _read_json(path)
    return data if isinstance(data, dict) else {}


def bulk_backfill(
    codes: Sequence[str],
    periods: Sequence[Tuple[int, int]],
    *,
    workers: int = 4,
    pause: float = 0.2,
    resume_path: Optional[str] = None,
    retry: bool = False,
    flush_every: int = 25,
    dry_run: bool = False,
    progress: bool = True,
) -> Dict[str, Any]:
    """Resumable, throttled batch backfill over many symbols.

    The resume file stores completed code/period combinations, so a killed run
    starts where it stopped.  Only observed periods are merged; existing
    periods are never overwritten.
    """
    codes = list(dict.fromkeys(str(c).strip() for c in codes if str(c).strip()))
    periods = list(periods)
    state_path = resume_path or os.path.join(DATA_DIR, "mops_backfill_state.json")
    state = _load_state(state_path) if state_path else {}
    if state.get("periods") != [[y, s] for y, s in periods]:
        state = {"version": 1, "periods": [[y, s] for y, s in periods],
                 "done": {}, "failed": {}}
    done = dict(state.get("done") or {})
    failed = dict(state.get("failed") or {})
    todo = codes if retry else [c for c in codes if c not in done]

    roe_db = _read_json(ROE_PATH)
    fs_db = _read_json(FS_PATH)
    stats: Dict[str, Any] = {
        "source": "MOPS", "requested": len(codes), "todo": len(todo),
        "processed": 0, "with_data": 0, "no_data": 0, "failed": 0,
        "roe_added": 0, "fscore_added": 0, "quarters_fetched": 0,
    }
    started = time.time()

    def flush(final: bool = False) -> None:
        if dry_run:
            return
        _atomic_write(ROE_PATH, roe_db)
        _atomic_write(FS_PATH, fs_db)
        state["done"] = done
        state["failed"] = failed
        state["updated_at"] = datetime.now().isoformat(timespec="seconds")
        state["elapsed_seconds"] = round(time.time() - started, 1)
        _atomic_write(state_path, state)

    if not todo:
        return stats
    workers = max(1, min(int(workers), 8))
    if workers == 1:
        results = (_fetch_code(c, periods, pause) for c in todo)
        executor = None
    else:
        executor = ThreadPoolExecutor(max_workers=workers)
        futures = [executor.submit(_fetch_code, c, periods, pause) for c in todo]
        results = (f.result() for f in as_completed(futures))

    try:
        for i, result in enumerate(results, 1):
            code = result["code"]
            roe, fscore = result["roe"], result["fscore"]
            old_roe, added_roe = merge_series(roe_db.get(code), roe)
            old_fs, added_fs = merge_series(fs_db.get(code), fscore)
            if roe:
                roe_db[code] = old_roe
            if fscore:
                fs_db[code] = old_fs
            stats["processed"] += 1
            stats["quarters_fetched"] += result["quarters"]
            if roe or fscore:
                stats["with_data"] += 1
                done[code] = {"status": "ok", "roe_added": added_roe,
                              "fscore_added": added_fs, "quarters": result["quarters"]}
                failed.pop(code, None)
            else:
                stats["no_data"] += 1
                done[code] = {"status": "no_data", "quarters": result["quarters"]}
            stats["roe_added"] += added_roe
            stats["fscore_added"] += added_fs
            if progress and (i % flush_every == 0 or i == len(todo)):
                print(f"  MOPS 進度 {i}/{len(todo)} | with_data={stats['with_data']} "
                      f"no_data={stats['no_data']} roe+{stats['roe_added']} "
                      f"fscore+{stats['fscore_added']}", flush=True)
            if i % flush_every == 0:
                flush()
    except Exception as e:
        stats["error"] = f"{type(e).__name__}: {e}"
    finally:
        if executor is not None:
            executor.shutdown(wait=True)
        if not dry_run:
            flush(final=True)
    stats["elapsed_seconds"] = round(time.time() - started, 1)
    stats["done_total"] = len(done)
    stats["failed_total"] = len(failed)
    return stats


def parity(
    periods: Optional[Sequence[Tuple[int, int]]] = None,
    *,
    codes: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
    workers: int = 4,
    pause: float = 0.2,
    report_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Compare MOPS-derived values with existing values for overlapping symbols.

    Read-only against the existing JSON files; no values are overwritten.
    """
    roe_db = _read_json(ROE_PATH)
    fs_db = _read_json(FS_PATH)
    if codes is not None:
        codes = [str(c).strip() for c in codes if str(c).strip()]
    else:
        codes = [c for c in roe_db if c in fs_db and is_stock_code(c)]
    if limit:
        codes = codes[:int(limit)]
    periods = list(periods or ([(datetime.now().year - 1, 4)] + recent_periods()))
    if not codes:
        return {"source": "MOPS", "compared_codes": 0, "periods": [[y, s] for y, s in periods],
                "roe_compared": 0, "fscore_compared": 0, "material_disagreement": False,
                "authority": "existing", "mops_role": "backfill_missing_only"}
    if workers == 1:
        results = (_fetch_code(c, periods, pause) for c in codes)
        executor = None
    else:
        executor = ThreadPoolExecutor(max_workers=max(1, min(int(workers), 8)))
        futures = [executor.submit(_fetch_code, c, periods, pause) for c in codes]
        results = (f.result() for f in as_completed(futures))

    roe_diffs: List[float] = []
    fs_diffs: List[int] = []
    mismatches: List[Dict[str, Any]] = []
    compared_roe = compared_fs = 0
    try:
        for result in results:
            code = result["code"]
            old_roe = {str(k): v for k, v in (roe_db.get(code) or [])}
            old_fs = {str(k): v for k, v in (fs_db.get(code) or [])}
            for ym, val in result["roe"]:
                if ym in old_roe:
                    compared_roe += 1
                    d = float(val) - float(old_roe[ym])
                    roe_diffs.append(d)
                    if abs(d) > 0.5:
                        mismatches.append({"code": code, "metric": "roe", "period": ym,
                                           "existing": old_roe[ym], "mops": val, "delta": round(d, 4)})
            for ym, val in result["fscore"]:
                if ym in old_fs:
                    compared_fs += 1
                    d = int(val) - int(old_fs[ym])
                    fs_diffs.append(d)
                    if d != 0:
                        mismatches.append({"code": code, "metric": "fscore", "period": ym,
                                           "existing": old_fs[ym], "mops": val, "delta": d})
    finally:
        if executor is not None:
            executor.shutdown(wait=True)

    abs_roe = [abs(x) for x in roe_diffs]
    abs_fs = [abs(x) for x in fs_diffs]
    stats: Dict[str, Any] = {
        "source": "MOPS", "compared_codes": len(codes), "periods": [[y, s] for y, s in periods],
        "roe_compared": compared_roe, "fscore_compared": compared_fs,
        "roe_mean_abs_delta_pp": round(sum(abs_roe) / len(abs_roe), 4) if abs_roe else None,
        "roe_max_abs_delta_pp": round(max(abs_roe), 4) if abs_roe else None,
        "roe_within_0_5pp": sum(1 for x in abs_roe if x <= 0.5),
        "roe_over_1pp": sum(1 for x in abs_roe if x > 1.0),
        "fscore_exact_match": sum(1 for x in fs_diffs if x == 0),
        "fscore_mean_abs_delta": round(sum(abs_fs) / len(abs_fs), 4) if abs_fs else None,
        "fscore_max_abs_delta": max(abs_fs) if abs_fs else None,
        "mismatch_samples": mismatches[:30],
        "material_disagreement": bool((max(abs_roe) if abs_roe else 0) > 1.0
                                       or (max(abs_fs) if abs_fs else 0) >= 2),
        "authority": "existing",
        "mops_role": "backfill_missing_only",
    }
    if report_path:
        _atomic_write(report_path, stats)
    return stats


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


def merge_series(existing: Any, incoming: Iterable[Sequence[Any]]) -> Tuple[List[Any], int]:
    """Add only unseen periods; never overwrite a period already in the file."""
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


def backfill(codes: Sequence[str], years: Sequence[int], *, sleep: float = 0.3,
             dry_run: bool = False, progress: bool = True) -> Dict[str, Any]:
    """Fetch MOPS statements for codes and merge observed periods.

    ``years`` excludes the prior-year Q4 needed for Q1 comparisons; it is added
    automatically.  No values are written for a code unless its statement
    tables actually parsed.
    """
    codes = [str(c).strip() for c in codes if str(c).strip()]
    years = sorted(set(int(y) for y in years))
    periods: List[Tuple[int, int]] = []
    if years:
        periods.append((years[0] - 1, 4))
        periods.extend((y, s) for y in years for s in (1, 2, 3, 4))

    stats: Dict[str, Any] = {
        "source": "MOPS",
        "codes": len(codes),
        "quarters_fetched": 0,
        "codes_with_data": 0,
        "roe_added": 0,
        "fscore_added": 0,
        "failed": [],
        "latest": {},
    }
    roe_db = _read_json(ROE_PATH)
    fs_db = _read_json(FS_PATH)

    for code in codes:
        quarters: List[Dict[str, Any]] = []
        for year, season in periods:
            q = fetch_quarter(code, year, season)
            if q:
                quarters.append(q)
            time.sleep(max(0.0, float(sleep)))
        if not quarters:
            stats["failed"].append(code)
            if progress:
                print(f"  {code}: MOPS 無可解析財報")
            continue
        stats["codes_with_data"] += 1
        stats["quarters_fetched"] += len(quarters)
        roe, fscore = build_records(quarters)
        old_roe, added_roe = merge_series(roe_db.get(code), roe)
        old_fs, added_fs = merge_series(fs_db.get(code), fscore)
        if roe:
            roe_db[code] = old_roe
        if fscore:
            fs_db[code] = old_fs
        stats["roe_added"] += added_roe
        stats["fscore_added"] += added_fs
        if roe or fscore:
            stats["latest"][code] = {
                "roe": roe[-1] if roe else None,
                "fscore": fscore[-1] if fscore else None,
                "quarters": len(quarters),
            }
        if progress:
            print(
                f"  {code}: quarters={len(quarters)} "
                f"roe+{added_roe} fscore+{added_fs} "
                f"latest_roe={roe[-1] if roe else None} "
                f"latest_f={fscore[-1] if fscore else None}",
                flush=True,
            )

    if not dry_run:
        if stats["roe_added"] or roe_db:
            _atomic_write(ROE_PATH, roe_db)
        if stats["fscore_added"] or fs_db:
            _atomic_write(FS_PATH, fs_db)
    return stats


def _parse_years(value: str) -> List[int]:
    if ".." in value:
        a, b = value.split("..", 1)
        return list(range(int(a), int(b) + 1))
    return [int(x) for x in value.split(",") if x.strip()]


def _parse_periods(value: str) -> List[Tuple[int, int]]:
    out = []
    for token in value.split(","):
        m = re.fullmatch(r"(\d{4})Q([1-4])", token.strip().upper())
        if not m:
            raise ValueError(f"bad period {token!r}; expected YYYYQn")
        out.append((int(m.group(1)), int(m.group(2))))
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="MOPS 官方財報 → ROE / F-Score 回填")
    parser.add_argument("--codes", help="逗號分隔代碼；省略則取 tracked universe 前 N 檔")
    parser.add_argument("--limit", type=int, default=0,
                        help="sample 模式預設 5；--all 時 0 代表全部")
    parser.add_argument("--years", default=f"{datetime.now().year - 1}..{datetime.now().year}",
                        help="年範圍，例如 2025..2026 (舊 sample 模式)")
    parser.add_argument("--periods", help="精確季度，例如 2026Q1,2026Q2 (預設最近兩季)")
    parser.add_argument("--all", action="store_true", help="全市場 4 位數普通股，可續跑")
    parser.add_argument("--parity", action="store_true", help="只比較 MOPS 與既有重疊值，不寫入")
    parser.add_argument("--workers", type=int, default=4, help="並行 worker 數 (上限 8)")
    parser.add_argument("--pause", type=float, default=0.2, help="每個 MOPS 請求後的禮貌延遲秒數")
    parser.add_argument("--retry", action="store_true", help="--all 時重跑已完成代碼")
    parser.add_argument("--resume", default=os.path.join(DATA_DIR, "mops_backfill_state.json"),
                        help="--all 的續跑狀態檔")
    parser.add_argument("--report", default=os.path.join(DATA_DIR, "mops_parity.json"),
                        help="--parity 報告輸出路徑")
    parser.add_argument("--sleep", type=float, default=None, help="--codes sample 模式延遲")
    parser.add_argument("--dry-run", action="store_true", help="只抓取/計算，不寫入 JSON")
    args = parser.parse_args(argv)

    from core.fundamental_coverage import (
        compute_and_write_status, format_status, select_codes, source_capabilities,
    )
    print("MOPS 官方財報回填 | 來源: mopsov.twse.com.tw t164sb03/04/05")

    periods = _parse_periods(args.periods) if args.periods else recent_periods()
    if args.parity:
        parity_codes = ([c.strip() for c in args.codes.split(",") if c.strip()]
                        if args.codes else None)
        stats = parity(periods=periods, codes=parity_codes,
                       limit=args.limit if args.limit else None,
                       workers=args.workers, pause=args.pause, report_path=args.report)
        print("MOPS parity:")
        for key in ("compared_codes", "roe_compared", "fscore_compared",
                    "roe_mean_abs_delta_pp", "roe_max_abs_delta_pp", "roe_within_0_5pp",
                    "roe_over_1pp", "fscore_exact_match", "fscore_mean_abs_delta",
                    "fscore_max_abs_delta", "material_disagreement", "authority", "mops_role"):
            print(f"  {key}: {stats.get(key)}")
        print(f"  report: {args.report}")
        return 0

    before = compute_and_write_status(run_scope="full", sources=source_capabilities())
    print("回填前: " + format_status(before))

    if args.all:
        roe_db = _read_json(ROE_PATH)
        fs_db = _read_json(FS_PATH)
        codes = [c for c in select_codes(full=True) if is_stock_code(c)
                 and (c not in roe_db or c not in fs_db)]
        codes.sort(key=lambda c: (c in roe_db) + (c in fs_db))
        if args.limit:
            codes = codes[:args.limit]
        stats = bulk_backfill(codes, periods, workers=args.workers, pause=args.pause,
                              resume_path=args.resume, retry=args.retry,
                              dry_run=args.dry_run)
        print("MOPS 全量結果: " + " ".join(
            f"{k}={stats.get(k)}" for k in
            ("requested", "todo", "processed", "with_data", "no_data", "failed",
             "roe_added", "fscore_added", "elapsed_seconds", "done_total")
        ))
    else:
        if args.codes:
            codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        else:
            codes = select_codes(full=True)[:max(1, args.limit or 5)]
        sleep = 0.3 if args.sleep is None else args.sleep
        years = _parse_years(args.years)
        stats = backfill(codes, years, sleep=sleep, dry_run=args.dry_run)
        print(
            f"MOPS 結果: codes={stats['codes']} with_data={stats['codes_with_data']} "
            f"quarters={stats['quarters_fetched']} roe_added={stats['roe_added']} "
            f"fscore_added={stats['fscore_added']} failed={stats['failed']}"
        )
        for code, latest in stats["latest"].items():
            print(f"  {code}: ROE={latest['roe']} F-Score={latest['fscore']} source=MOPS")

    if not args.dry_run:
        after = compute_and_write_status(run_scope="full", sources=source_capabilities())
        print("回填後: " + format_status(after))
    return 0


if __name__ == "__main__":
    sys.exit(main())

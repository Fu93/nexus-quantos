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
import math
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
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from core.quarterly_quality import finite as _finite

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
    "parent_profit": ("母公司業主（淨利/損）", "歸屬於母公司業主之淨利（損）"),
    "operating_cash_flow": ("營業活動之淨現金流入（流出）",),
}


def _clean_label(value: Any) -> str:
    s = html.unescape("" if value is None else str(value))
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("\u3000", "").replace(" ", "").strip()
    return s.replace("（", "(").replace("）", ")").replace("∕", "/").replace("／", "/")


def _num(value: Any) -> Optional[float]:
    s = _clean_label(value)
    if s in ("", "-", "--", "---", "N/A", "NA"):
        return None
    # MOPS occasionally renders negative values as parentheses.
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    if not re.fullmatch(r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", s) or neg and s.startswith("-"):
        return None
    v = float(s.replace(",", ""))
    return (-v if neg else v) if math.isfinite(v) else None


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
        if i > 0 and _clean_label(cell).startswith(f"{roc_year}年")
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
    return ytd[0] if len(ytd) == 1 else None


def _find_value(rows: Sequence[Sequence[str]], names: Sequence[str],
                column: int) -> Optional[float]:
    # Prefer the first published concept (e.g. gross profit), even when
    # another recognized concept appears later in the same statement.
    for name in names:
        label = _clean_label(name)
        found = [r for r in rows if r and _clean_label(r[0]) == label]
        if found:
            if len(found) != 1 or column >= len(found[0]):
                return None
            return _num(found[0][column])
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
    if col >= len(subheader) or _clean_label(subheader[col]) != "金額":
        return {}
    if kind == "balance":
        parent = _find_value(body, _LABELS["equity_parent"], col)
        equity = parent if parent is not None else _find_value(body, _LABELS["equity_total"], col)
        return {
            "assets": _find_value(body, _LABELS["assets"], col),
            "current_assets": _find_value(body, _LABELS["current_assets"], col),
            "current_liabilities": _find_value(body, _LABELS["current_liabilities"], col),
            "long_term_borrowings": _find_value(body, _LABELS["long_term_borrowings"], col),
            "shares": _find_value(body, _LABELS["shares"], col),
            "equity": equity, "equity_basis": "parent" if parent is not None else "total",
        }
    if kind == "income":
        result = {
            "revenue": _find_value(body, _LABELS["revenue"], col),
            "gross_profit": _find_value(body, _LABELS["gross_profit"], col),
            "net_income": _find_value(body, _LABELS["net_income"], col),
        }
        parent = _find_value(body, _LABELS["parent_profit"], col)
        if parent is not None:
            result["parent_profit"] = parent
        return result
    return {"operating_cash_flow": _find_value(body, _LABELS["operating_cash_flow"], col)}


def _verified_statement(body, code, year, season, kind):
    """Require an issuer, fiscal quarter, TWD unit and matching period column."""
    if kind not in ENDPOINTS or not 1 <= season <= 4 or not is_stock_code(code):
        return None
    refs = re.findall(r"CO_ID=([0-9]+)&SYEAR=([0-9]+)&SSEASON=([0-9]+)&REPORT_ID=([A-Z])\b",
                      html.unescape(body))
    if (len(set(refs)) != 1 or refs[0][:3] != (code, str(year), str(season))
            or refs[0][3] not in ("C", "A", "B")):
        return None
    roc = year - 1911
    if f"民國{roc}年第{season}季" not in body or not re.search(r"單位：新台幣[仟千]元", body):
        return None
    rows = _table_rows(body)
    header, _ = _header_and_body(rows)
    if not header:
        return None
    col = _current_column(header, roc, kind)
    end = f"{roc}年{season * 3:02d}月{(31, 30, 30, 31)[season-1]}日"
    allowed = {end} if kind == "balance" else {f"{roc}年01月01日至{end}"}
    if season == 4 and kind != "balance":
        allowed.add(f"{roc}年度")
    if col is None or header[col] not in allowed:
        return None
    return rows, refs[0][3]


def _fetch_rows(code: str, board: str, year: int, season: int, kind: str,
                timeout: int = 30, retries: int = 2,
                pause: float = 0.0) -> Optional[Tuple[List[List[str]], str]]:
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        return None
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
                payload = resp.read(2_000_001)
                if len(payload) > 2_000_000:
                    return None
                body = payload.decode("utf-8")
            if "FOR SECURITY REASONS" in body or "無法顯示" in body:
                _mark_mops_blocked()
                if attempt < retries:
                    continue
                return None
            return _verified_statement(body, code, year, season, kind)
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
    from core.quarterly_quality import filing_month
    return filing_month(year, season)


def is_stock_code(code: str) -> bool:
    """MOPS statements are for 4-digit common stocks, not ETFs/ETNs/warrants."""
    c = str(code).strip()
    return re.fullmatch(r"[1-9][0-9]{3}", c) is not None


def _board(code: str) -> Optional[str]:
    from core.securities_master import SecuritiesMaster
    item = SecuritiesMaster.get().lookup(code)
    if not item or item.kind != "STOCK":
        return None
    return {".TW": "sii", ".TWO": "otc"}.get(item.board)


def fetch_quarter(code: str, year: int, season: int, *, pause: float = 0.0) -> Optional[Dict[str, Any]]:
    """Fetch one calendar quarter. Never combine consolidated and standalone filings."""
    if not is_stock_code(code) or season not in (1, 2, 3, 4):
        return None
    board = _board(code)
    if not board:
        return None
    parsed, scope = {}, None
    for kind in ENDPOINTS:
        part = _fetch_rows(code, board, year, season, kind, pause=pause)
        if not part or (scope and scope != part[1]):
            return None
        rows, scope = part
        parsed[kind] = _parse_statement(rows, year, kind)
    bal, inc, cf = parsed["balance"], parsed["income"], parsed["cashflow"]
    if not bal or not inc or not cf:
        return None
    if bal.get("assets") is None or bal.get("equity") is None:
        return None
    if inc.get("net_income") is None:
        return None
    return {"code": code, "year": year, "season": season, "balance": bal, "income": inc,
            "cashflow": cf, "source": "MOPS", "scope": scope}


def _derive_single_quarters(quarters: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """MOPS income/cash flow are YTD; convert them to single quarters.

    Balance-sheet values stay point-in-time.  Q1 is already single-quarter.
    Q2/Q3/Q4 = current YTD - prior-quarter YTD; annual Q4 = annual - Q3 YTD.
    """
    by_key = {(int(q["year"]), int(q["season"])): q for q in quarters}
    if len(by_key) != len(quarters) or any(not 1 <= s <= 4 for _, s in by_key):
        raise ValueError("DUPLICATE_OR_INVALID_FISCAL_PERIOD")
    out: List[Dict[str, Any]] = []
    for (year, season), q in sorted(by_key.items()):
        inc = dict(q.get("income") or {})
        cf = dict(q.get("cashflow") or {})
        if season > 1:
            prev = by_key.get((year, season - 1))
            if not prev or q.get("scope") != prev.get("scope"):
                continue
            for field in ("revenue", "gross_profit", "net_income", "parent_profit"):
                if field == "parent_profit" and field not in inc:
                    continue
                cur_v = inc.get(field)
                prev_v = (prev.get("income") or {}).get(field)
                if not _finite(cur_v) or not _finite(prev_v):
                    inc[field] = None
                else:
                    inc[field] = cur_v - prev_v
            ocf = cf.get("operating_cash_flow")
            prev_ocf = (prev.get("cashflow") or {}).get("operating_cash_flow")
            cf["operating_cash_flow"] = (
                ocf - prev_ocf if _finite(ocf) and _finite(prev_ocf) else None
            )
        out.append({**q, "income": inc, "cashflow": cf})
    return out


def build_records(quarters: Sequence[Dict[str, Any]]) -> Tuple[List[Tuple[str, float]], List[Tuple[str, int]]]:
    """Derive ROE and F-Score series from observed adjacent quarters only."""
    from core.quarterly_quality import metrics, series
    return series(metrics(_derive_single_quarters(quarters)))


def _fetch_code(code: str, periods: Sequence[Tuple[int, int]], pause: float) -> Dict[str, Any]:
    quarters: List[Dict[str, Any]] = []
    for year, season in periods:
        q = fetch_quarter(code, year, season, pause=pause)
        if q:
            quarters.append(q)
    roe, fscore = build_records(quarters)
    return {"code": code, "quarters": len(quarters), "roe": roe, "fscore": fscore}


def recent_periods(today: Optional[Any] = None) -> List[Tuple[int, int]]:
    """Inputs for two adjacent ROEs and the latest quarterly quality score."""
    from core.market_time import market_today
    from core.pit_engine import PointInTimeCalendar

    day = today or market_today()
    y, q = PointInTimeCalendar.get_available_quarter(day.isoformat()[:10])
    periods = []
    # Three consecutive single quarters require one more YTD observation
    # when the earliest comparison quarter is not Q1.
    for lag in (2, 1, 0):
        delta, n = divmod(q - lag - 1, 4)
        periods.append((y + delta, n + 1))
    first_y, first_q = periods[0]
    if first_q > 1:
        periods.insert(0, (first_y, first_q - 1))
    return periods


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
    periods = list(periods or recent_periods())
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
    """A damaged local series must never become an empty merge target."""
    if os.path.islink(path):
        raise ValueError("MOPS_UNSAFE_CACHE")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("MOPS_INVALID_CACHE")
    return data


def _atomic_write(path: str, data: Dict[str, Any]) -> None:
    from core.atomic_storage import atomic_write
    atomic_write(Path(path), json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))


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


def _merge_quality(data, code, incoming):
    """Replaying a source may fill gaps, never revise a different provider's value."""
    old = data.get(code, [])
    if (not isinstance(old, list) or any(
            not isinstance(x, list) or len(x) != 2 or not isinstance(x[0], str) or not _finite(x[1])
            for x in old) or len(dict(old)) != len(old)):
        raise ValueError(f"{code} 原有財報格式或月份重複，保留原檔。")
    current = dict(old)
    for month, value in incoming:
        if month in current and current[month] != value:
            raise ValueError(f"{code} {month} 資料來源的數值不一致，保留原檔。")
    data[code], added = merge_series(old, incoming)
    return added


def merge_quality_file(path, updates):
    """Keep earlier per-issuer history on refresh, including other issuers."""
    from core.atomic_storage import exclusive_lock
    if not updates:
        return 0
    with exclusive_lock(Path(path).with_name(".quality.lock")):
        data = _read_json(path)
        added = sum(_merge_quality(data, code, observations)
                    for code, observations in updates.items())
        if added:
            _atomic_write(path, data)
        return added


def _report_path(folder, code, quarter):
    year, season = quarter
    if not is_stock_code(code):
        raise ValueError("INVALID_QUARTERLY_ISSUER")
    return Path(folder) / "quality_filings" / code / f"{year}Q{season}.json"


def quarterly_inputs(folder, code, day):
    """Read the period-specific extract saved by the explicit quality import."""
    try:
        periods = recent_periods(date.fromisoformat(day))
        path = _report_path(folder, code, periods[-1])
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 65536:
            return None
        bundle = _read_json(path)
        if bundle.get("source") != "MOPS" or bundle.get("unit") != "TWD_THOUSANDS":
            return None
        rows = bundle["quarters"]
        if (not isinstance(rows, list) or len(rows) != len(periods)
                or not all(isinstance(r, dict) and r.get("code") == code and r.get("source") == "MOPS"
                           and r.get("scope") in ("A", "B", "C") and (r["year"], r["season"]) == q
                           for r, q in zip(rows, periods, strict=True))):
            return None
        # Preserve only the public amounts needed to recompute the checks.
        keys = {
            "income": ("net_income", "parent_profit", "gross_profit", "revenue"),
            "balance": ("assets", "current_assets", "current_liabilities", "long_term_borrowings",
                        "shares", "equity"),
            "cashflow": ("operating_cash_flow",),
        }
        clean = []
        for row in _derive_single_quarters(rows):
            fields = {k: row[k] for k in ("code", "scope", "source", "year", "season")}
            for table, names in keys.items():
                fields[table] = {key: row[table].get(key) for key in names if _finite(row[table].get(key))}
            basis = row["balance"].get("equity_basis")
            if basis not in ("parent", "total"):
                return None
            fields["balance"]["equity_basis"] = basis
            clean.append(fields)
        return clean if len(clean) == 3 else None
    except (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError):
        return None


def local_quality(folder, codes, day, *, include_details=False):
    """Check the existing statement extracts against the exact local score series. No download."""
    from core.decision_policy import dated_quarter_series
    from core.quarterly_quality import verified_details

    try:
        roes = _read_json(Path(folder) / "roe_monthly.json")
        scores = _read_json(Path(folder) / "piotroski_monthly.json")
    except (OSError, ValueError):
        return {}
    result = {}
    for code in codes:
        roe = dated_quarter_series(roes.get(code), day)
        fscore = dated_quarter_series(scores.get(code), day, fscore=True)
        if len(roe) < 2 or not fscore:
            continue
        records = quarterly_inputs(folder, code, day)
        verified = verified_details(records, code=code, as_of=day, roe=roe[-1][1],
                                    previous=roe[-2][1], fscore=fscore[-1][1])
        if verified:
            result[code] = {"roe": roe[-1][1], "checks": fscore[-1][1]}
            if include_details:
                year, season = roe[-1][0]
                result[code].update(issuer=code, as_of=day, period=f"{year}Q{season}",
                                    previous_roe=roe[-2][1], details=verified)
    return result


def sync_quality(codes, day, *, progress=print):
    """Import a reproducible pair of quarterly ROEs and the latest nine-item score.

    Run separately from a fast screen. Each symbol needs three statements for
    each of three or four adjacent periods. An incomplete issuer is not written.
    """
    from core.atomic_storage import exclusive_lock
    from core.market_time import market_today
    from core.scan_inputs import symbols
    selected = symbols(codes)
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        raise ValueError("MOPS_OFFLINE")
    cutoff = date.fromisoformat(day)
    if cutoff > market_today() or cutoff.isoformat() != day:
        raise ValueError("MOPS_INVALID_CUTOFF")
    periods = recent_periods(cutoff)
    last_two = [_available_month(*q) for q in periods[-2:]]
    output = []
    for code in selected:
        quarters = []
        for year, season in periods:
            progress(f"  公開資訊觀測站 · {code} {year}Q{season} · 資產負債、損益與現金流量")
            data = fetch_quarter(code, year, season, pause=2.5)
            if not data or data.get("code") != code or (data["year"], data["season"]) != (year, season):
                raise ValueError(f"{code} {year}Q{season} 報表不足或期別不符。")
            quarters.append(data)
        roe, score = build_records(quarters)
        if ([k for k, _ in roe[-2:]] != last_two or not score or score[-1][0] != last_two[-1]):
            raise ValueError(f"{code} 無法核對連續兩季 ROE 與當季九項財務指標。")
        with exclusive_lock(Path(ROE_PATH).with_name(".quality.lock")):
            r, f = _read_json(ROE_PATH), _read_json(FS_PATH)
            added = _merge_quality(r, code, roe)
            added_score = _merge_quality(f, code, score)
            path = _report_path(Path(ROE_PATH).parent, code, periods[-1])
            bundle = {"source": "MOPS", "unit": "TWD_THOUSANDS", "quarters": quarters}
            if path.exists():
                if _read_json(path) != bundle:
                    raise ValueError(f"{code} 同期財報內容不一致，保留原檔。")
            else:
                _atomic_write(path, bundle)
            if added:
                _atomic_write(ROE_PATH, r)
            if added_score:
                _atomic_write(FS_PATH, f)
        year, season = periods[-1]
        result = {"code": code, "period": f"{year}Q{season}", "roe": roe[-1][1],
                  "previous_roe": roe[-2][1], "fscore": score[-1][1]}
        progress(f"  {code} {result['period']} · 單季年化 ROE {roe[-2][1]:.3f}% → {roe[-1][1]:.3f}%"
                 f" · 季度財務分數 {score[-1][1]}/9")
        output.append(result)
    return output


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

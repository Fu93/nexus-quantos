# -*- coding: utf-8 -*-
"""
core/fundamental_coverage.py
===========================
基本面（ROE / Piotroski F-Score）覆蓋率的單一事實來源。

以追蹤清單為分母。快速補抓的股票只是本次範圍。只有同一檔股票在
截至查詢日應有的申報月份，同時具備有效 ROE 與九項財務分數，才算齊備。
申報期限採用交易曆的代理日期。原始財報的實際公布與更正時間可能不同。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
from datetime import datetime
from importlib.util import find_spec
from typing import Any, Dict, Iterable, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
NAME_MAP_PATH = os.path.join(DATA_DIR, "name_map.json")
UNIVERSE_100_PATH = os.path.join(DATA_DIR, "universe_100.json")
ROE_PATH = os.path.join(DATA_DIR, "roe_monthly.json")
FS_PATH = os.path.join(DATA_DIR, "piotroski_monthly.json")
STATUS_PATH = os.path.join(DATA_DIR, "fundamentals_status.json")

SCHEMA_VERSION = 2


def _extra_codes() -> Tuple[str, ...]:
    raw = os.environ.get("QUANTOS_EXTRA_UNIVERSE_CODES", "")
    return tuple(c.strip() for c in raw.split(",") if c.strip())


def _read_json(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def required_month(as_of=None):
    """Return the filing month of the latest quarter available by this date."""
    from core.market_time import market_today, parse_as_of_date
    from core.pit_engine import PointInTimeCalendar
    from core.quarterly_quality import filing_month
    from core.revenue_history import report_date

    cutoff = parse_as_of_date(as_of) if as_of is not None else market_today()
    day = report_date(DATA_DIR, cutoff.isoformat())
    return filing_month(*PointInTimeCalendar.get_available_quarter(day))


def coverage_flags(roe, scores, code, month):
    """A missing month, a conflict or a noninteger score is never coverage."""
    from core.quarterly_quality import cache_rows
    return (month in dict(cache_rows(roe.get(code))),
            month in dict(cache_rows(scores.get(code), fscore=True)))


def full_universe(path: str = NAME_MAP_PATH) -> List[str]:
    """全市場 tracked universe：`name_map.json` 的 keys（決策卡的 universe 正本）。"""
    data = _read_json(path, {})
    if not isinstance(data, dict):
        return []
    return [str(c) for c in data.keys() if str(c).strip()]


def tracked_issuers(folder):
    """Only price files and the directory define the universe. Never infer it from successful filings."""
    from core.quarterly_storage import read_object
    root = Path(folder)
    marker, directory = root / "DEMO_SNAPSHOT.json", root / "name_map.json"
    if marker.is_file():
        snapshot = read_object(marker)
        if snapshot.get("mode") == "FROZEN_HISTORICAL_DEMO_SNAPSHOT" and "files" in snapshot:
            paths = snapshot["files"]
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                raise ValueError("INVALID_DEMO_PRICE_LIST")
            codes = {m[1] for p in paths
                     if (m := re.fullmatch(r"data/tw_cache/([1-9][0-9]{3})_(?:TW|TWO)\.json", p))}
            return "demo_equities", sorted(codes)
    if directory.exists():
        return "tracked_equities", [code for code in read_object(directory) if re.fullmatch(r"[1-9][0-9]{3}", code)]
    codes = {m[1] for path in (root / "tw_cache").glob("*.json")
             if (m := re.fullmatch(r"([1-9][0-9]{3})_(?:TW|TWO)\.json", path.name))}
    return "local_equities", sorted(codes)


def universe_100(path: str = UNIVERSE_100_PATH) -> List[str]:
    """每日快速補抓的預設 scope：universe_100 + QUANTOS_EXTRA_UNIVERSE_CODES（不是全市場）。"""
    pool = _read_json(path, [])
    codes: List[str] = []
    if isinstance(pool, list):
        for item in pool:
            if isinstance(item, dict) and item.get("code"):
                codes.append(str(item["code"]).strip())
    for code in _extra_codes():
        if code not in codes:
            codes.append(code)
    return list(dict.fromkeys(c for c in codes if c))


def select_codes(full: bool = False, codes: Optional[Iterable[str]] = None,
                 name_map_path: str = NAME_MAP_PATH,
                 universe_100_path: str = UNIVERSE_100_PATH) -> List[str]:
    """決定本輪掃描範圍。`--codes` 優先；`--full` 才是全市場。"""
    if codes is not None:
        return list(dict.fromkeys(str(c).strip() for c in codes if str(c).strip()))
    return full_universe(name_map_path) if full else universe_100(universe_100_path)


def _read_env_token() -> str:
    env_path = os.path.expanduser("~/.config/finmind/env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("FINMIND_TOKEN="):
                        return line.split("=", 1)[1].strip().strip("'\"")
        except Exception:
            pass
    return os.environ.get("FINMIND_TOKEN", "")


def source_capabilities() -> Dict[str, Any]:
    """回報本機實際可用的基本面來源，不假設任何憑證存在。"""
    if any(os.getenv(key) == "1" for key in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO")):
        return {"offline": True, "yfinance": False, "yfinance_module": False,
                "uv": False, "finmind_token": False, "mops": False}
    has_yf_module = find_spec("yfinance") is not None
    uv_path = shutil.which("uv")
    token = _read_env_token()
    return {
        "yfinance": bool(has_yf_module or uv_path),
        "yfinance_module": bool(has_yf_module),
        "uv": bool(uv_path),
        "finmind_token": bool(token),
        # Official MOPS statement endpoints need no credential; reachability is
        # tested when a backfill actually runs, not assumed from this flag.
        "mops": True,
        "mops_endpoint": "mopsov.twse.com.tw/t164sb03,04,05",
    }


def _source_reasons(sources: Dict[str, Any]) -> List[str]:
    if sources.get("offline"):
        return ["OFFLINE"]
    reasons: List[str] = []
    if not sources.get("yfinance"):
        reasons.append("YFINANCE_UNAVAILABLE(no yfinance module and no uv)")
    if not sources.get("finmind_token"):
        reasons.append("FINMIND_TOKEN_MISSING")
    if sources.get("mops"):
        reasons.append("MOPS_STATEMENTS_AVAILABLE")
    return reasons


def _last_refresh(paths: Iterable[str]) -> Optional[str]:
    stamps = []
    for p in paths:
        try:
            stamps.append(os.path.getmtime(p))
        except OSError:
            pass
    if not stamps:
        return None
    return datetime.fromtimestamp(max(stamps)).isoformat(timespec="seconds")


def compute_status(
    universe_codes: Optional[Iterable[str]] = None,
    *,
    roe_path: str = ROE_PATH,
    fs_path: str = FS_PATH,
    sources: Optional[Dict[str, Any]] = None,
    run_scope: str = "full",
    scope_codes: Optional[Iterable[str]] = None,
    scanned: Optional[int] = None,
    attempted: int = 0,
    fetched: int = 0,
    errors: int = 0,
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    """從資料檔實際計算全市場覆蓋；缺資料就是 partial/unavailable。"""
    if universe_codes is None:
        universe, codes = tracked_issuers(Path(roe_path).parent)
    else:
        universe, codes = "selected_equities", list(dict.fromkeys(universe_codes))
    from core.quarterly_storage import read_object
    issues = []

    def series(path, label):
        try:
            return read_object(path)
        except (OSError, ValueError):
            issues.append(label + "_UNREADABLE")
            return {}

    roe, fs = series(roe_path, "ROE"), series(fs_path, "FSCORE")

    month = required_month(as_of)
    matched = {c: coverage_flags(roe, fs, c, month) for c in codes}
    roe_ok = [c for c in codes if matched[c][0]]
    fs_ok = [c for c in codes if matched[c][1]]
    roe_set, fs_set = set(roe_ok), set(fs_ok)
    both_ok = [c for c in codes if c in roe_set and c in fs_set]
    size = len(codes)
    both = len(both_ok)
    pct = round(both / size * 100.0, 2) if size else 0.0

    sources = sources if sources is not None else source_capabilities()
    reasons = issues + _source_reasons(sources)
    if size == 0:
        status = "unavailable"
        reasons.append("UNIVERSE_EMPTY")
    elif both == 0 and not roe_ok and not fs_ok:
        status = "unavailable"
        reasons.append("NO_FUNDAMENTALS")
    elif both == size:
        status = "complete"
        reasons = []
    else:
        status = "partial"
        reasons.append(f"PARTIAL_COVERAGE:{both}/{size}")

    both_set = set(both_ok)
    missing_both = [c for c in codes if c not in both_set]
    missing_roe = [c for c in codes if c not in roe_set]
    missing_fs = [c for c in codes if c not in fs_set]
    scope = list(dict.fromkeys(scope_codes)) if scope_codes is not None else None
    scope_missing = [c for c in scope if c not in both_set] if scope is not None else None

    return {
        "schema_version": SCHEMA_VERSION,
        "required_filing_month": month,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "reason": "; ".join(reasons) if reasons else "COMPLETE",
        "universe": universe,
        "universe_size": size,
        "roe_covered": len(roe_ok),
        "fscore_covered": len(fs_ok),
        "both_covered": both,
        "coverage_pct": pct,
        "missing_both": len(missing_both),
        "missing_roe": len(missing_roe),
        "missing_fscore": len(missing_fs),
        "missing_codes": missing_both,
        "missing_roe_codes": missing_roe,
        "missing_fscore_codes": missing_fs,
        "run_scope": run_scope,
        "run_scope_size": (len(scope) if scope is not None else
                           (scanned if scanned is not None else size)),
        "run_scope_missing": (len(scope_missing) if scope_missing is not None
                              else len(missing_both)),
        "scanned": scanned if scanned is not None else size,
        "attempted": int(attempted),
        "fetched": int(fetched),
        "errors": int(errors),
        "sources": sources,
        "last_refresh": _last_refresh([roe_path, fs_path]),
    }


def write_status(status: Dict[str, Any], path: str = STATUS_PATH) -> str:
    from core.atomic_storage import atomic_write
    atomic_write(Path(path), json.dumps(status, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"))
    return path


def compute_and_write_status(**kwargs: Any) -> Dict[str, Any]:
    status = compute_status(**kwargs)
    write_status(status)
    return status


def read_status(path: str = STATUS_PATH) -> Optional[Dict[str, Any]]:
    data = _read_json(path, None)
    return data if isinstance(data, dict) else None


def get_status(*, refresh: bool = False, path: str = STATUS_PATH,
               **kwargs: Any) -> Dict[str, Any]:
    """讀取共用 status；檔案不存在、universe 變動或資料檔更新時重算。"""
    # A same-sized replacement of name_map, or a filing deadline reached
    # without any writes, can change the result. Refresh the input counts.
    status = compute_status(**kwargs)
    if not refresh:
        current = read_status(path)
        if current and {k: v for k, v in current.items() if k != "generated_at"} == {
                k: v for k, v in status.items() if k != "generated_at"}:
            return current
    write_status(status, path)
    return status


def format_status(status: Dict[str, Any], *, full_label: bool = True) -> str:
    names = {"demo_equities": "範例普通股", "local_equities": "本機普通股",
             "selected_equities": "指定清單", "tracked_equities": "追蹤普通股"}
    label = names.get(status.get("universe"), "全市場基本面") if full_label else "本輪基本面"
    size = status.get("universe_size", 0)
    both = status.get("both_covered", 0)
    pct = status.get("coverage_pct", 0.0)
    head = f"[{str(status.get('status', 'unknown')).upper()}] {label} {both}/{size} ({pct}%)"
    if status.get("required_filing_month"):
        head += f" | 申報月份 {status['required_filing_month']}"
    detail = (
        f"ROE {status.get('roe_covered', 0)}/{size}, "
        f"F-Score {status.get('fscore_covered', 0)}/{size}"
    )
    reason = status.get("reason")
    return f"{head} | {detail}" + (f" | 原因: {reason}" if reason else "")


def is_complete(status: Dict[str, Any]) -> bool:
    return status.get("status") == "complete"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="計算基本面覆蓋率並寫入 data/fundamentals_status.json")
    parser.add_argument("--full", action="store_true", help="以全市場 name_map 計算（預設就是全市場）")
    parser.add_argument("--json", action="store_true", help="輸出完整 JSON")
    args = parser.parse_args()
    st = compute_and_write_status(run_scope="full")
    print(format_status(st))
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))

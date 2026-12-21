# -*- coding: utf-8 -*-
"""
core/fundamental_coverage.py
===========================
基本面（ROE / Piotroski F-Score）覆蓋率的單一事實來源。

背景
----
`daily_refresh_fund.py` 預設快速模式僅掃描 `data/universe_100.json`（100 檔代表股）
加環境變數 `QUANTOS_EXTRA_UNIVERSE_CODES` 指定之觀察股，
但消費端/報告不得把「100 檔都補齊」說成「全市場資料庫完整」。全市場 `name_map.json`
有 1,997 檔，實際只有 108 檔有基本面，約 1,889 檔完全沒有。

本模組只做三件事：
1. 定義「全市場 tracked universe」＝ `data/name_map.json` 的 keys。
2. 從 `data/roe_monthly.json` / `data/piotroski_monthly.json` 實際計算覆蓋，
   不把「檔案存在」或「universe_100 補齊」當成完整。
3. 產生/讀取 `data/fundamentals_status.json`，讓所有報告共用同一個
   status / reason / counts，而不是各自用 1,800 或 100 當分母。

Status 值：
- `complete`    : 全市場每一檔都有非空 ROE 與 F-Score。
- `partial`     : 有部分資料（含只有 ROE 或只有 F-Score），但未達全市場；
                 reason 會列出原因與 missing 數。
- `unavailable` : 全市場完全沒有 ROE/F-Score，或 universe 無法載入。
"""
from __future__ import annotations

import json
import os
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

SCHEMA_VERSION = 1


def _extra_codes() -> Tuple[str, ...]:
    raw = os.environ.get("QUANTOS_EXTRA_UNIVERSE_CODES", "")
    return tuple(c.strip() for c in raw.split(",") if c.strip())


def _read_json(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _non_empty_series(mapping: Dict[str, Any], code: str) -> bool:
    value = mapping.get(code)
    return isinstance(value, (list, tuple)) and len(value) > 0


def full_universe(path: str = NAME_MAP_PATH) -> List[str]:
    """全市場 tracked universe：`name_map.json` 的 keys（決策卡的 universe 正本）。"""
    data = _read_json(path, {})
    if not isinstance(data, dict):
        return []
    return [str(c) for c in data.keys() if str(c).strip()]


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
) -> Dict[str, Any]:
    """從資料檔實際計算全市場覆蓋；缺資料就是 partial/unavailable。"""
    codes = list(dict.fromkeys(universe_codes)) if universe_codes is not None else full_universe()
    roe = _read_json(roe_path, {})
    fs = _read_json(fs_path, {})
    if not isinstance(roe, dict):
        roe = {}
    if not isinstance(fs, dict):
        fs = {}

    roe_ok = [c for c in codes if _non_empty_series(roe, c)]
    fs_ok = [c for c in codes if _non_empty_series(fs, c)]
    roe_set, fs_set = set(roe_ok), set(fs_ok)
    both_ok = [c for c in codes if c in roe_set and c in fs_set]
    size = len(codes)
    both = len(both_ok)
    pct = round(both / size * 100.0, 2) if size else 0.0

    sources = sources if sources is not None else source_capabilities()
    reasons = _source_reasons(sources)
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
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "reason": "; ".join(reasons) if reasons else "COMPLETE",
        "universe": os.path.relpath(NAME_MAP_PATH, BASE_DIR).replace("\\", "/"),
        "universe_size": size,
        "roe_covered": len(roe_ok),
        "fscore_covered": len(fs_ok),
        "both_covered": both,
        "coverage_pct": pct,
        "missing_both": len(missing_both),
        "missing_roe": len(missing_roe),
        "missing_fscore": len(missing_fs),
        "missing_codes": missing_both,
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
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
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
    current = read_status(path)
    fresh = (
        current
        and current.get("schema_version") == SCHEMA_VERSION
        and current.get("universe_size") == len(full_universe())
        and current.get("last_refresh") == _last_refresh([ROE_PATH, FS_PATH])
    )
    if current and fresh and not refresh:
        return current
    return compute_and_write_status(**kwargs)


def format_status(status: Dict[str, Any], *, full_label: bool = True) -> str:
    label = "全市場基本面" if full_label else "本輪基本面"
    size = status.get("universe_size", 0)
    both = status.get("both_covered", 0)
    pct = status.get("coverage_pct", 0.0)
    head = f"[{str(status.get('status', 'unknown')).upper()}] {label} {both}/{size} ({pct}%)"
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

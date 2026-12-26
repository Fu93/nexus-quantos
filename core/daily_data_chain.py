# -*- coding: utf-8 -*-
"""
core/daily_data_chain.py
========================
每日資料鏈（Phase 1）：交易日曆 → 官方 Bulk 同步 → 新鮮度/覆蓋率驗證。

為什麼需要這個模組
------------------
`run_twse` 過去只跑 `dashboard.py`；行情、法人、估值快照、月營收、EPS、TAIFEX
必須靠其他入口或 `auto_sync_if_needed()` 才會動，且同步結果常被 `sync_log` 的
「有寫就算成功」語義掩蓋。這裡把每日鏈固定成一個順序，並在同步後**從資料庫重新
讀取** latest / coverage，而不是相信 sync function 的回傳值。

誠實原則
--------
- 每個 domain 都回報 `latest / expected / coverage / source / last_sync / error`。
- 來源失敗、回傳 0 列、憑證缺失、或 latest 落後 expected，一律標成 `error`/`stale`，
  並保留原因；不會用昨日資料、0、或 synthetic 值冒充本輪成功。
- 月營收/EPS 的 expected 是「依法應已公告」的期間，不是日 K 的 expected。
- 日頻 domain 的 expected 來自 `core.data_router._expected_latest_tw_bar_day()`。

用法
----
    python -m core.daily_data_chain
    python -m core.daily_data_chain --date 2026-10-16 --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
INSTITUTIONAL_DB = os.path.join(DATA_DIR, "institutional.db")
MARKET_DB = os.path.join(DATA_DIR, "market_data.db")
REPORT_PATH = os.path.join(DATA_DIR, "daily_chain_report.json")

TAIPEI = timezone(timedelta(hours=8))
LogFn = Optional[Callable[[str], None]]

# Windows console/pipe 預設 cp950；資料鏈會輸出中文 domain 說明，強制 UTF-8 避免
# 日誌變成亂碼（cron_runner 本身已做，但 `python -m core.daily_data_chain` 不會經過它）。
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# 低於此覆蓋率視為「有寫但不可用」。日頻全市場 domain 需要至少一半 universe。
_MIN_COVERAGE_PCT = 50.0


# ---------------------------------------------------------------------------
# 日期預期值
# ---------------------------------------------------------------------------
def _today_taipei() -> date:
    return datetime.now(TAIPEI).date()


def expected_tw_date(today: Optional[date] = None) -> str:
    """台北時間語義下「應有的最新台股日 K」日期。"""
    try:
        from core.data_router import _expected_latest_tw_bar_day
        return _expected_latest_tw_bar_day().strftime("%Y-%m-%d")
    except Exception:
        d = today or _today_taipei()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d.strftime("%Y-%m-%d")


def expected_revenue_month(today: Optional[date] = None) -> str:
    """依法應已公告的月營收（每月 10 日前公告上月；11 日起要求上月）。"""
    d = today or _today_taipei()
    first = d.replace(day=1)
    prev_month_end = first - timedelta(days=1)
    if d.day >= 11:
        return prev_month_end.strftime("%Y-%m")
    return (prev_month_end.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def expected_eps_period(today: Optional[date] = None) -> str:
    """依法應已公告的季報（季末後 45 天內公告）。"""
    d = today or _today_taipei()
    for year in (d.year, d.year - 1):
        for month, day in ((12, 31), (9, 30), (6, 30), (3, 31)):
            end = date(year, month, day)
            if (d - end).days >= 45:
                return f"{year}Q{month // 3}"
    return f"{d.year - 1}Q4"


def _eps_label(row: Any) -> Optional[str]:
    if not row:
        return None
    year, season = row[0], row[1]
    if year is None or season is None:
        return None
    return f"{int(year)}Q{int(season)}"


# ---------------------------------------------------------------------------
# DB 讀取（只讀；不建立檔案）
# ---------------------------------------------------------------------------
def _scalar(db_path: str, sql: str, params: tuple = ()) -> Any:
    try:
        from core.db_helper import get_db_connection
        conn = get_db_connection(db_path, readonly=True)
        try:
            row = conn.execute(sql, params).fetchone()
            return row[0] if row else None
        finally:
            conn.close()
    except Exception:
        return None


def _row(db_path: str, sql: str, params: tuple = ()) -> Optional[tuple]:
    try:
        from core.db_helper import get_db_connection
        conn = get_db_connection(db_path, readonly=True)
        try:
            return conn.execute(sql, params).fetchone()
        finally:
            conn.close()
    except Exception:
        return None


def _coverage(latest_rows: Optional[int], universe: Optional[int]) -> Dict[str, Any]:
    if latest_rows is None:
        latest_rows = 0
    if not universe:
        return {"latest_rows": int(latest_rows), "universe": universe, "pct": None}
    pct = round(float(latest_rows) / float(universe) * 100.0, 2)
    return {"latest_rows": int(latest_rows), "universe": int(universe), "pct": pct}


def _universe(syncer: Any, db_path: str, table: str) -> Optional[int]:
    try:
        n = len(syncer._tracked_codes())
        if n:
            return n
    except Exception:
        pass
    return _scalar(db_path, f"SELECT COUNT(DISTINCT code) FROM {table}")


def _tracked_coverage(syncer: Any, db_path: str, table: str, date_col: str,
                      latest: Optional[str]) -> Dict[str, Any]:
    """計算「決策 universe 中，latest 當天有資料」的覆蓋率。

    daily_quotes 同時收 ETF/權證（實測 2026-10-16 有 7,538 個代號），若用全表列數
    除以 name_map 的 1,997 檔會得到 377% 這種無意義數字。這裡用 json_each 與 universe
    取交集，百分比才有決策意義。json_each 不可用時退回全表列數。
    """
    try:
        codes = list(syncer._tracked_codes().keys())
    except Exception:
        codes = []
    if latest and codes:
        n = _scalar(
            db_path,
            f"SELECT COUNT(DISTINCT q.code) FROM {table} q "
            f"JOIN json_each(?) j ON q.code = j.value WHERE q.{date_col} = ?",
            (json.dumps(codes), latest),
        )
        if n is not None:
            return _coverage(n, len(codes))
    latest_rows = _scalar(
        db_path, f"SELECT COUNT(*) FROM {table} WHERE {date_col}=?", (latest,)
    ) if latest else 0
    return _coverage(latest_rows, _universe(syncer, db_path, table))


def _report(domain: str, source: str, latest: Optional[str], expected: Optional[str],
            coverage: Dict[str, Any], last_sync: Optional[str],
            error: Optional[str] = None, details: Optional[Dict[str, Any]] = None,
            min_coverage_pct: Optional[float] = _MIN_COVERAGE_PCT) -> Dict[str, Any]:
    """組出單一 domain 的誠實狀態。latest 缺漏或來源失敗都是 error。"""
    if error:
        status = "error"
    elif not latest:
        status = "error"
        error = "NO_DATA"
    elif expected and str(latest) < str(expected):
        status = "stale"
        error = error or f"LATEST_{latest}_BEHIND_EXPECTED_{expected}"
    else:
        status = "ok"

    pct = coverage.get("pct")
    if status == "ok" and min_coverage_pct is not None and pct is not None and pct < min_coverage_pct:
        status = "error"
        error = f"COVERAGE_LOW:{pct}%<{min_coverage_pct}%"

    return {
        "domain": domain,
        "status": status,
        "latest": str(latest) if latest is not None else None,
        "expected": str(expected) if expected is not None else None,
        "coverage": coverage,
        "source": source,
        "last_sync": last_sync,
        "error": error,
        "details": details or {},
    }


def _now_iso() -> str:
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


def _last_sync(db_path: str, task: str) -> Optional[str]:
    return _scalar(db_path, "SELECT last_sync FROM sync_log WHERE task=?", (task,))


def _record_sync(db_path: str, task: str, when: Optional[str] = None) -> None:
    """只有來源成功時才寫 sync_log，避免把失敗包裝成 24h 內的新鮮。"""
    try:
        from core.db_helper import get_db_connection
        conn = get_db_connection(db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS sync_log (task TEXT NOT NULL, last_sync TEXT NOT NULL,"
                " PRIMARY KEY (task))"
            )
            conn.execute(
                "INSERT OR REPLACE INTO sync_log (task, last_sync) VALUES (?, ?)",
                (task, when or _now_iso()),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _source_error(stats: Dict[str, Any], twse_key: str = "twse_count",
                  tpex_key: str = "tpex_count") -> Optional[str]:
    """雙邊官方源必須都有資料；單邊 0 列 = 半套資料，不可視為成功。"""
    twse = int(stats.get(twse_key, 0) or 0)
    tpex = int(stats.get(tpex_key, 0) or 0)
    if twse <= 0 and tpex <= 0:
        return "BOTH_SOURCES_EMPTY"
    if twse <= 0:
        return "TWSE_EMPTY"
    if tpex <= 0:
        return "TPEX_EMPTY"
    if int(stats.get("total_updated", 0) or 0) <= 0:
        return "NO_ROWS_WRITTEN"
    return None


# ---------------------------------------------------------------------------
# 各 domain
# ---------------------------------------------------------------------------
def _sync_calendar(log_fn: LogFn = None) -> Dict[str, Any]:
    now = _now_iso()
    err = None
    details: Dict[str, Any] = {}
    updated = False
    try:
        from core.trading_calendar import update_calendar_from_twse
        updated = bool(update_calendar_from_twse())
        details["twse_holiday_sync"] = updated
    except Exception as exc:
        err = f"CALENDAR_SYNC_FAILED:{type(exc).__name__}:{exc}"
        details["twse_holiday_sync"] = False

    try:
        from core.trading_calendar import backfill_calendar_from_market_data
        rep = backfill_calendar_from_market_data(min_coverage=50)
        details["backfill_added"] = len(rep.get("added") or [])
        details["backfill_no_coverage"] = len(rep.get("no_coverage") or [])
        details["missing_sessions"] = rep.get("missing_sessions", [])
        details["unexpected_sessions"] = rep.get("unexpected_sessions", [])
    except Exception as exc:
        details["backfill_error"] = f"{type(exc).__name__}:{exc}"

    cal_file = os.path.join(BASE_DIR, "config", "trading_calendar.json")
    exists = os.path.exists(cal_file)
    if not updated and not exists:
        err = err or "CALENDAR_FILE_MISSING"
    elif not updated:
        # 已有設定檔可沿用，但官方校正失敗仍要標 stale，不能說「已校正」。
        return _report(
            "calendar", "TWSE holidaySchedule + config/trading_calendar.json",
            expected_tw_date(), expected_tw_date(),
            _coverage(None, None), now, error=err or "TWSE_CALENDAR_SYNC_FAILED",
            details=details, min_coverage_pct=None,
        )

    if log_fn:
        log_fn(f"日曆: 官方校正={'OK' if updated else '沿用既有檔'}, "
               f"本地日線缺少 {len(details.get('missing_sessions', []))} 個交易日，"
               f"非交易日紀錄 {len(details.get('unexpected_sessions', []))} 天")
    return _report(
        "calendar", "TWSE holidaySchedule + config/trading_calendar.json",
        expected_tw_date(), expected_tw_date(),
        _coverage(None, None), now, error=err, details=details, min_coverage_pct=None,
    )


def _sync_daily_quotes(syncer: Any, target: str, expected: str) -> Dict[str, Any]:
    now = _now_iso()
    try:
        stats = syncer.sync_daily_quotes(target)
    except Exception as exc:
        return _report("daily_quotes", "TWSE MI_INDEX + TPEx daily close", None, expected,
                       _coverage(0, _universe(syncer, syncer.db_path, "daily_quotes")),
                       _last_sync(syncer.db_path, "daily_quotes"),
                       error=f"SYNC_EXCEPTION:{type(exc).__name__}:{exc}")

    err = _source_error(stats)
    if not err and stats.get("cache_issues"):
        err = "QUOTE_CACHE_INCOMPLETE"
    if not err and stats.get("index_issue"):
        err = "INDEX_UPDATE_FAILED"

    # 官方回傳的成功日期若落後 expected，DB 的 latest 會讓狀態變成 stale；
    # 這裡不另外把它升級成 error，因為來源確實有回應，只是還沒更新。
    latest = _scalar(syncer.db_path, "SELECT MAX(date) FROM daily_quotes")
    if not err:
        _record_sync(syncer.db_path, "daily_quotes", now)
    return _report(
        "daily_quotes", "TWSE MI_INDEX + TPEx daily close", latest, expected,
        _tracked_coverage(syncer, syncer.db_path, "daily_quotes", "date", latest),
        _last_sync(syncer.db_path, "daily_quotes") or now,
        error=err,
        details={"twse_count": stats.get("twse_count"), "tpex_count": stats.get("tpex_count"),
                 "total_updated": stats.get("total_updated"),
                 "trade_date": stats.get("trade_date"),
                 "cache_files": stats.get("updated_cache_files"),
                 "cache_issues": stats.get("cache_issues", {}),
                 "volume_unit": stats.get("volume_unit"),
                 "index_updated": stats.get("index_updated"), "index_issue": stats.get("index_issue")},
    )


def _sync_institutional(syncer: Any, target: str, expected: str) -> Dict[str, Any]:
    now = _now_iso()
    try:
        stats = syncer.sync_institutional_chips(target)
    except Exception as exc:
        return _report("institutional_daily", "TWSE T86 + TPEx 3-Inst", None, expected,
                       _coverage(0, _universe(syncer, syncer.db_path, "institutional_daily")),
                       _last_sync(syncer.db_path, "institutional_chips"),
                       error=f"SYNC_EXCEPTION:{type(exc).__name__}:{exc}")

    err = _source_error(stats)

    latest = _scalar(syncer.db_path, "SELECT MAX(trade_date) FROM institutional_daily")
    if not err:
        _record_sync(syncer.db_path, "institutional_chips", now)
    return _report(
        "institutional_daily", "TWSE T86 + TPEx 3-Inst", latest, expected,
        _tracked_coverage(syncer, syncer.db_path, "institutional_daily", "trade_date", latest),
        _scalar(syncer.db_path, "SELECT MAX(fetched_at) FROM institutional_daily")
        or _last_sync(syncer.db_path, "institutional_chips") or now,
        error=err,
        details={"twse_count": stats.get("twse_count"), "tpex_count": stats.get("tpex_count"),
                 "total_updated": stats.get("total_updated"),
                 "trade_date": stats.get("trade_date")},
    )


def _sync_market_snapshot(syncer: Any, target: str, expected: str) -> Dict[str, Any]:
    now = _now_iso()
    try:
        stats = syncer.sync_market_snapshot(target)
    except Exception as exc:
        return _report("market_snapshot", "TWSE BWIBBU_ALL + TPEx peratio + industry",
                       None, expected, _coverage(0, _universe(syncer, syncer.market_db_path, "market")),
                       None, error=f"SYNC_EXCEPTION:{type(exc).__name__}:{exc}")

    err = _source_error(stats)
    # 估值與產業是同一個 market_snapshot domain 的兩個必要來源；單邊產業端點
    # 全滅時不能只因為 valuation 有列就回報 OK。
    if not err and int(stats.get("twse_count", 0) or 0) > 0 and int(stats.get("twse_industry", 0) or 0) <= 0:
        err = "TWSE_INDUSTRY_EMPTY"
    if not err and int(stats.get("tpex_count", 0) or 0) > 0 and int(stats.get("tpex_industry", 0) or 0) <= 0:
        err = "TPEX_INDUSTRY_EMPTY"
    # market.inst_total 必須與 snapshot_date 同一天；若 institutional_daily 尚未
    # 到這一天，不能讓舊 inst_total 掛著新 snapshot_date 冒充新鮮。
    if not err and not stats.get("inst_total_refreshed"):
        err = "INST_TOTAL_NOT_REFRESHED"

    latest = _scalar(syncer.market_db_path, "SELECT MAX(snapshot_date) FROM market")
    if not err:
        _record_sync(syncer.market_db_path, "market_snapshot", now)
    return _report(
        "market_snapshot", "TWSE BWIBBU_ALL + TPEx peratio + industry", latest, expected,
        _tracked_coverage(syncer, syncer.market_db_path, "market", "snapshot_date", latest),
        _scalar(syncer.market_db_path, "SELECT MAX(fetched_at) FROM market") or now,
        error=err,
        details={"twse_count": stats.get("twse_count"), "tpex_count": stats.get("tpex_count"),
                 "total_updated": stats.get("total_updated"),
                 "snapshot_date": stats.get("snapshot_date"),
                 "twse_industry": stats.get("twse_industry"),
                 "tpex_industry": stats.get("tpex_industry"),
                 "inst_total_refreshed": stats.get("inst_total_refreshed")},
    )


def _sync_monthly_revenue(syncer: Any, expected: str) -> Dict[str, Any]:
    now = _now_iso()
    try:
        stats = syncer.sync_monthly_revenue()
    except Exception as exc:
        return _report("monthly_revenue", "TWSE t187ap05_L + TPEx t187ap05_O", None, expected,
                       _coverage(0, _universe(syncer, syncer.db_path, "monthly_revenue")),
                       _last_sync(syncer.db_path, "monthly_revenue"),
                       error=f"SYNC_EXCEPTION:{type(exc).__name__}:{exc}")

    err = _source_error(stats)
    latest = _scalar(syncer.db_path, "SELECT MAX(year_month) FROM monthly_revenue")
    if not err:
        _record_sync(syncer.db_path, "monthly_revenue", now)
    return _report(
        "monthly_revenue", "TWSE t187ap05_L + TPEx t187ap05_O", latest, expected,
        _tracked_coverage(syncer, syncer.db_path, "monthly_revenue", "year_month", latest),
        _last_sync(syncer.db_path, "monthly_revenue") or now,
        error=err,
        details={"twse_count": stats.get("twse_count"), "tpex_count": stats.get("tpex_count"),
                 "total_updated": stats.get("total_updated"), "latest_ym": stats.get("latest_ym")},
    )


def _sync_eps(syncer: Any, expected: str) -> Dict[str, Any]:
    now = _now_iso()
    try:
        stats = syncer.sync_official_eps()
    except Exception as exc:
        return _report("eps", "TWSE t187ap06_L_ci + TPEx t187ap14_O", None, expected,
                       _coverage(0, _universe(syncer, syncer.db_path, "eps_quarterly")),
                       _last_sync(syncer.db_path, "official_eps"),
                       error=f"SYNC_EXCEPTION:{type(exc).__name__}:{exc}")

    err = _source_error(stats)
    latest_row = _row(syncer.db_path, "SELECT year, season FROM eps_quarterly ORDER BY year DESC, season DESC LIMIT 1")
    latest = _eps_label(latest_row)
    if latest_row:
        try:
            codes = list(syncer._tracked_codes().keys())
        except Exception:
            codes = []
        if codes:
            latest_rows = _scalar(
                syncer.db_path,
                "SELECT COUNT(DISTINCT q.code) FROM eps_quarterly q "
                "JOIN json_each(?) j ON q.code = j.value WHERE q.year=? AND q.season=?",
                (json.dumps(codes), latest_row[0], latest_row[1]),
            )
            coverage = _coverage(latest_rows, len(codes))
        else:
            # Cold-start without tw_cache: measure coverage against the EPS table universe directly
            latest_rows = _scalar(
                syncer.db_path,
                "SELECT COUNT(DISTINCT code) FROM eps_quarterly WHERE year=? AND season=?",
                (latest_row[0], latest_row[1]),
            )
            coverage = _coverage(latest_rows, _universe(syncer, syncer.db_path, "eps_quarterly"))
    else:
        coverage = _coverage(0, _universe(syncer, syncer.db_path, "eps_quarterly"))
    if not err:
        _record_sync(syncer.db_path, "official_eps", now)
    return _report(
        "eps", "TWSE t187ap06_L_ci + TPEx t187ap14_O", latest, expected,
        coverage, _last_sync(syncer.db_path, "official_eps") or now,
        error=err,
        details={"twse_count": stats.get("twse_count"), "tpex_count": stats.get("tpex_count"),
                 "total_updated": stats.get("total_updated"),
                 "latest_period": stats.get("latest_period")},
    )


def _sync_breadth(db_path: str, expected: str) -> Dict[str, Any]:
    """市場寬度：從 TWSE/TPEx 官方漲跌家數同步一次，補齊上次成功日之後的缺口。"""
    now = _now_iso()
    try:
        from core.market_breadth_engine import (
            sync_market_breadth_range, get_market_breadth_unavailable,
        )
        stats = sync_market_breadth_range(db_path, end_date=expected)
        unavailable_all = get_market_breadth_unavailable(db_path)
    except Exception as exc:
        return _report("market_breadth", "TWSE MI_INDEX + TPEx daily close", None, expected,
                       _coverage(0, 1), _last_sync(db_path, "market_breadth"),
                       error=f"SYNC_EXCEPTION:{type(exc).__name__}:{exc}")

    latest_row = _row(
        db_path,
        "SELECT date, twse_advance, twse_decline, tpex_advance, tpex_decline, "
        "total_advance, total_decline, adr_pct FROM market_breadth_daily "
        "ORDER BY date DESC LIMIT 1",
    )
    latest = latest_row[0] if latest_row else None
    err = None
    if expected in (stats.get("unavailable") or {}):
        err = f"BREADTH_UNAVAILABLE:{stats['unavailable'][expected]}"
    elif not latest_row:
        err = "BREADTH_NO_DATA"
    elif int(latest_row[1] or 0) <= 0 or int(latest_row[2] or 0) <= 0:
        err = "BREADTH_TWSE_EMPTY_ROW"
    elif int(latest_row[3] or 0) <= 0 or int(latest_row[4] or 0) <= 0:
        err = "BREADTH_TPEX_EMPTY_ROW"
    elif stats.get("status") != "OK" and not stats.get("synced"):
        reasons = ";".join(f"{k}={v}" for k, v in (stats.get("unavailable") or {}).items())
        err = f"BREADTH_SYNC_FAILED:{reasons[:300]}"

    complete = bool(latest_row and not err)
    if not err:
        _record_sync(db_path, "market_breadth", now)
    return _report(
        "market_breadth", "TWSE MI_INDEX + TPEx daily close", latest, expected,
        _coverage(1 if complete else 0, 1),
        _last_sync(db_path, "market_breadth") or now,
        error=err,
        details={
            "attempted": stats.get("attempted", 0),
            "synced": stats.get("synced") or [],
            "skipped_existing": stats.get("skipped_existing") or [],
            "unavailable": stats.get("unavailable") or {},
            "removed_non_trading": stats.get("removed_non_trading") or [],
            "unavailable_history_count": len(unavailable_all),
            "twse": {"advance": latest_row[1], "decline": latest_row[2]} if latest_row else None,
            "tpex": {"advance": latest_row[3], "decline": latest_row[4]} if latest_row else None,
            "totals": ({"advance": latest_row[5], "decline": latest_row[6],
                        "adr_pct": latest_row[7]} if latest_row else None),
        },
    )


def _sync_taifex(db_path: str, expected: str) -> Dict[str, Any]:
    now = _now_iso()
    try:
        from core.taifex_macro_engine import sync_taifex_macro_report
        stats = sync_taifex_macro_report(db_path)
    except Exception as exc:
        return _report("taifex", "TAIFEX PC ratio + futures OI", None, expected,
                       _coverage(0, 1), _last_sync(db_path, "taifex_macro"),
                       error=f"SYNC_EXCEPTION:{type(exc).__name__}:{exc}")

    err = stats.get("error")
    written = int(stats.get("written") or 0)
    if not err and written <= 0:
        err = "TAIFEX_NO_ROWS_WRITTEN"

    latest_row = _row(
        db_path,
        "SELECT date, foreign_tx_long_oi, foreign_tx_short_oi, pc_ratio "
        "FROM taifex_macro_daily ORDER BY date DESC LIMIT 1",
    )
    latest = latest_row[0] if latest_row else None
    # 即使日期是最新，期貨 OI 全 0 也代表來源失敗（舊碼會把 timeout 寫成 0）。
    if latest_row and (int(latest_row[1] or 0) <= 0 and int(latest_row[2] or 0) <= 0):
        err = err or "FUTURES_FIELDS_ZERO"
    if not err:
        _record_sync(db_path, "taifex_macro", now)
    return _report(
        "taifex", "TAIFEX PC ratio + futures OI", latest, expected,
        _coverage(1 if (latest and not err) else 0, 1),
        _last_sync(db_path, "taifex_macro") or now,
        error=err,
        details={"rows_touched": written,
                 "pc_dates": stats.get("pc_dates"),
                 "futures_dates": stats.get("futures_dates"),
                 "complete_dates": stats.get("complete_dates"),
                 "skipped_dates": stats.get("skipped_dates")},
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def run_daily_chain(target_date: Optional[str] = None,
                    db_path: str = INSTITUTIONAL_DB,
                    market_db_path: str = MARKET_DB,
                    report_path: Optional[str] = REPORT_PATH,
                    log_fn: LogFn = None,
                    syncer: Any = None) -> Dict[str, Any]:
    """依序執行：日曆 → 官方 Bulk 同步 → 新鮮度/覆蓋率驗證 → 寫報告。

    回傳完整 report；`overall_status` 只可能是 `ok` / `stale` / `error`。
    `stale` 代表來源成功但資料還沒到 expected；`error` 代表來源失敗/缺資料/覆蓋不足。
    """
    started = _now_iso()
    expected_daily = expected_tw_date()
    target = target_date or expected_daily
    expected_rev = expected_revenue_month()
    expected_eps = expected_eps_period()

    if syncer is None:
        from core.market_data_sync import MarketDataSync
        syncer = MarketDataSync(db_path=db_path, market_db_path=market_db_path)

    domains: list = []
    steps = [
        ("calendar", lambda: _sync_calendar(log_fn)),
        ("daily_quotes", lambda: _sync_daily_quotes(syncer, target, expected_daily)),
        ("market_breadth", lambda: _sync_breadth(db_path, expected_daily)),
        ("institutional_daily", lambda: _sync_institutional(syncer, target, expected_daily)),
        ("market_snapshot", lambda: _sync_market_snapshot(syncer, target, expected_daily)),
        ("monthly_revenue", lambda: _sync_monthly_revenue(syncer, expected_rev)),
        ("eps", lambda: _sync_eps(syncer, expected_eps)),
        ("taifex", lambda: _sync_taifex(db_path, expected_daily)),
    ]

    for name, fn in steps:
        try:
            rep = fn()
        except Exception as exc:  # 防禦：單一 domain 絕不可中斷整條鏈
            rep = _report(name, "unknown", None, None, _coverage(0, None), None,
                          error=f"UNEXPECTED:{type(exc).__name__}:{exc}")
        domains.append(rep)
        if log_fn:
            cov = rep.get("coverage") or {}
            cov_s = (f"{cov.get('latest_rows')}/{cov.get('universe')} ({cov.get('pct')}%)"
                     if cov.get("universe") else "n/a")
            log_fn(f"{name}: {rep['status'].upper()} latest={rep.get('latest') or '-'} "
                   f"expected={rep.get('expected') or '-'} coverage={cov_s}"
                   + (f" | {rep['error']}" if rep.get("error") else ""))

    hard_errors = [d for d in domains if d["status"] == "error"]
    stale = [d for d in domains if d["status"] == "stale"]
    overall = "error" if hard_errors else ("stale" if stale else "ok")
    report = {
        "generated_at": started,
        "finished_at": _now_iso(),
        "target_date": target,
        "expected_tw_date": expected_daily,
        "expected_revenue_month": expected_rev,
        "expected_eps_period": expected_eps,
        "overall_status": overall,
        "domains": domains,
        "summary": {
            "ok": len([d for d in domains if d["status"] == "ok"]),
            "stale": len(stale),
            "error": len(hard_errors),
            "hard_error_domains": [d["domain"] for d in hard_errors],
            "stale_domains": [d["domain"] for d in stale],
        },
    }
    if report_path:
        try:
            _write_json_atomic(report_path, report)
        except Exception as exc:
            report["summary"]["report_write_error"] = f"{type(exc).__name__}:{exc}"
    return report


def _write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def format_report(report: Dict[str, Any]) -> str:
    lines = [
        f"每日資料鏈: {report['overall_status'].upper()}  "
        f"(target={report['target_date']}, generated={report['generated_at']})",
    ]
    for d in report.get("domains", []):
        cov = d.get("coverage") or {}
        if cov.get("universe"):
            cov_s = f"{cov.get('latest_rows')}/{cov.get('universe')} ({cov.get('pct')}%)"
        else:
            cov_s = "n/a"
        line = (f"  [{d['status'].upper():5}] {d['domain']:20} "
                f"latest={str(d.get('latest') or '-'):12} expected={str(d.get('expected') or '-'):12} "
                f"coverage={cov_s:20} source={d.get('source')}")
        if d.get("error"):
            line += f"\n          reason: {d['error']}"
        lines.append(line)
    s = report.get("summary", {})
    lines.append(f"摘要: ok={s.get('ok', 0)} stale={s.get('stale', 0)} error={s.get('error', 0)}"
                 + (f" | stale={','.join(s.get('stale_domains', []))}" if s.get("stale_domains") else "")
                 + (f" | error={','.join(s.get('hard_error_domains', []))}" if s.get("hard_error_domains") else ""))
    return "\n".join(lines)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="每日資料鏈：日曆 → 官方 Bulk 同步 → 新鮮度/覆蓋率驗證")
    parser.add_argument("--date", default=None, help="目標交易日 YYYY-MM-DD（預設 expected_tw_date）")
    parser.add_argument("--json", action="store_true", help="輸出完整 JSON report")
    parser.add_argument("--report", default=REPORT_PATH, help="report 輸出路徑")
    args = parser.parse_args(argv)

    report = run_daily_chain(args.date, report_path=args.report,
                             log_fn=lambda msg: print(msg, flush=True))
    print(format_report(report))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["overall_status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""
core/market_breadth_engine.py
TWSE and TPEx market breadth, comparable stocks and large-cap divergence.
"""

import json
import math
import os
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

from core.db_helper import db_session
from core.exchange_quotes import quote_day, twse_breadth, tpex_breadth
from core.market_time import market_now
from core.paths import DATA_DIR

DB_PATH = str(DATA_DIR / "institutional.db")
# Prior counts omitted four-digit 7xxx TPEx stocks. They cannot be corrected
# by relabelling old rows. A fresh pair of official reports is required.
SOURCE = "MI_INDEX+dailyQuotes/v2"


def _init_breadth_db(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS market_breadth_daily (
            date TEXT PRIMARY KEY,
            twse_advance INTEGER DEFAULT 0,
            twse_decline INTEGER DEFAULT 0,
            twse_flat INTEGER DEFAULT 0,
            twse_limit_up INTEGER DEFAULT 0,
            twse_limit_down INTEGER DEFAULT 0,
            tpex_advance INTEGER DEFAULT 0,
            tpex_decline INTEGER DEFAULT 0,
            tpex_flat INTEGER DEFAULT 0,
            total_advance INTEGER DEFAULT 0,
            total_decline INTEGER DEFAULT 0,
            adr_pct REAL,
            tsmc_change_pct REAL,
            is_tsmc_camouflage INTEGER,
            breadth_regime TEXT,
            risk_multiplier REAL,
            updated_at TEXT
        )
    """)
    fields = {row[1] for row in cursor.execute("PRAGMA table_info(market_breadth_daily)")}
    for name, kind in (("source", "TEXT"), ("twse_excluded", "INTEGER"), ("tpex_excluded", "INTEGER"),
                       ("mega_cap", "TEXT")):
        if name not in fields:
            cursor.execute(f"ALTER TABLE market_breadth_daily ADD COLUMN {name} {kind}")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS market_breadth_unavailable (
            date TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            detail TEXT,
            attempted_at TEXT
        )
    """)
    conn.commit()


def _session(value):
    # Accept official compact or separated ROC / Gregorian dates only.
    if value is None:
        return quote_day()
    raw = str(value).strip()
    match = re.fullmatch(r"([0-9]{3,4})([-/])([0-9]{2})\2([0-9]{2})", raw)
    if match:
        raw = match[1] + match[3] + match[4]
    return quote_day(raw)


def _fetch(day, *, otc):
    from core.market_data_sync import _http_json, _TPEX_URLS, _TWSE_URLS
    exchange = "TPEX" if otc else "TWSE"
    try:
        requested = _session(day)
        if otc:
            url = f"{_TPEX_URLS['quotes']}?response=json&date={requested.replace('-', '/')}"
            payload = _http_json(url, tpex=True, timeout=60)
        else:
            url = f"{_TWSE_URLS['mi_index']}&date={requested.replace('-', '')}"
            payload = _http_json(url)
        if payload is None:
            return {"date": None, "error": f"{exchange}_REPORT_UNAVAILABLE"}
        return (tpex_breadth if otc else twse_breadth)(payload, requested)
    except (ValueError, KeyError, TypeError, OverflowError, OSError) as exc:
        return {"date": None, "error": f"{exchange}_REPORT_INVALID:{exc}"}


def fetch_twse_breadth(trade_date: Optional[str] = None) -> Dict[str, Any]:
    return _fetch(trade_date, otc=False)


def fetch_tpex_breadth(trade_date: Optional[str] = None) -> Dict[str, Any]:
    return _fetch(trade_date, otc=True)


def _resolve_mega_cap_symbols(conn, top_n, trade_date):
    stamp = conn.execute("SELECT MAX(date) FROM tdcc_distribution WHERE date<=?", (trade_date,)).fetchone()[0]
    if not stamp:
        return [], None, "NO_TDCC_DATA"
    if date.fromisoformat(stamp).isoformat() != stamp:
        return [], None, "INVALID_TDCC_DATE"
    rows = conn.execute("""
        SELECT t.stock_id, t.total_shares * 1000.0 * d.close AS mcap
        FROM tdcc_distribution t JOIN daily_quotes d ON d.code = t.stock_id AND d.date = ?
        WHERE t.date = ? AND t.stock_id GLOB '[1-9][0-9][0-9][0-9]'
          AND t.total_shares > 0 AND t.total_shares < 1e12 AND d.close > 0 AND d.close < 1e9
        ORDER BY mcap DESC, t.stock_id
        LIMIT ?
    """, (trade_date, stamp, top_n)).fetchall()
    symbols = [r[0] for r in rows]
    if len(set(symbols)) != top_n:
        return [], stamp, f"INSUFFICIENT_MARKET_CAP_ROWS:{len(set(symbols))}/{top_n}"
    return symbols, stamp, None


def get_mega_cap_contribution(db_path: str = DB_PATH, top_n: int = 5,
                              trade_date: Optional[str] = None) -> Dict[str, Any]:
    """Rank by TDCC lots × 1,000 × price. All members must share the same two closes."""
    from core.trading_calendar import previous_trading_day
    out = dict(tsmc_chg=None, avg_mega_chg=None, mega_cap_symbols=[], detail={}, available=False,
               reason=None, market_cap_as_of=None, insufficient_history=[], date=None)
    if not os.path.isfile(db_path):
        return dict(out, reason="DB_NOT_FOUND")
    if type(top_n) is not int or top_n <= 0:
        return dict(out, reason="INVALID_RANK_SIZE")
    try:
        with db_session(db_path, readonly=True) as conn:
            conn.execute("BEGIN")
            cutoff = _session(trade_date)
            if trade_date is None:
                latest = conn.execute("SELECT MAX(date) FROM daily_quotes WHERE date <= ?", (cutoff,)).fetchone()[0]
                if latest is None:
                    return dict(out, reason="NO_PRICE_HISTORY")
                cutoff = _session(latest)
            out["date"] = cutoff
            prev = previous_trading_day(date.fromisoformat(cutoff)).isoformat()
            symbols, stamp, reason = _resolve_mega_cap_symbols(conn, top_n, cutoff)
            out.update(mega_cap_symbols=symbols, market_cap_as_of=stamp, reason=reason)
            if reason:
                return out
            for sym in symbols:
                rows = conn.execute(
                    "SELECT close FROM daily_quotes WHERE code=? AND date IN (?,?) ORDER BY date",
                    (sym, prev, cutoff),
                ).fetchall()
                if len(rows) != 2 or any(type(r[0]) not in (float, int) or not 0 < r[0] < 1e9 for r in rows):
                    out["insufficient_history"].append(sym)
                    continue
                out["detail"][sym] = round((rows[1][0] / rows[0][0] - 1) * 100, 2)
            if out["insufficient_history"]:
                return dict(out, reason="INCOMPLETE_CONSECUTIVE_CLOSES")
            if "2330" not in out["detail"]:
                return dict(out, reason="TSMC_HISTORY_UNAVAILABLE")
            return dict(out, tsmc_chg=out["detail"]["2330"], available=True,
                        avg_mega_chg=round(sum(out["detail"].values()) / top_n, 2))
    except (sqlite3.Error, OSError, ValueError, OverflowError, TypeError) as exc:
        return dict(out, reason=f"MEGA_CAP_FAILED:{type(exc).__name__}")


def get_tsmc_latest_change(db_path: str = DB_PATH) -> Optional[float]:
    """台積電最新漲跌幅；資料不足回 None（不是 0.0）。"""
    return get_mega_cap_contribution(db_path)['tsmc_chg']

def _mark_breadth_unavailable(conn: sqlite3.Connection, trade_date: str, reason: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO market_breadth_unavailable (date, reason, detail, attempted_at)"
        " VALUES (?, ?, ?, ?)",
        (trade_date, reason.split(';')[0][:200], reason[:1000],
         market_now().isoformat(timespec="seconds")),
    )
    conn.commit()


def _check_board(board, data, day):
    if not isinstance(data, dict):
        raise ValueError(f"{board}_INVALID")
    if data.get("error"):
        raise ValueError(str(data["error"]))
    if data.get("date") != day:
        raise ValueError(f"{board}_DATE_MISMATCH:{data.get('date')}!={day}")
    for k in ("advance", "decline", "flat", "excluded"):
        value = data.get(k, 0) if k == "excluded" else data.get(k)
        if type(value) is not int or not 0 <= value < 100_000:
            raise ValueError(f"{board}_INVALID_COUNT:{k}")
    if data["advance"] + data["decline"] == 0:
        raise ValueError(f"{board}_BREADTH_EMPTY")
    if board == "TWSE":
        for key, field in (("limit_up", "advance"), ("limit_down", "decline")):
            if type(data.get(key)) is not int or not 0 <= data[key] <= data[field]:
                raise ValueError(f"TWSE_INVALID_LIMIT:{key}")


def _summary(day, twse, tpex, mega):
    _check_board("TWSE", twse, day)
    _check_board("TPEX", tpex, day)
    up = twse["advance"] + tpex["advance"]
    down = twse["decline"] + tpex["decline"]
    pct = round(up / (up + down) * 100, 2)
    if pct >= 65:
        regime, weight = "BREADTH_STRONG", 1.1
    elif pct >= 40:
        regime, weight = "BREADTH_NEUTRAL", 1.
    elif pct >= 25:
        regime, weight = "BREADTH_WEAK", .7
    else:
        regime, weight = "BREADTH_BLEEDING", .4

    if not isinstance(mega, dict) or type(mega.get("available")) is not bool:
        raise ValueError("INVALID_MEGA_CAP_SUMMARY")
    tsmc = spread = None
    symbols, stamp = mega.get("mega_cap_symbols"), mega.get("market_cap_as_of")
    if (not isinstance(symbols, list) or len(set(symbols)) != len(symbols)
            or any(not re.fullmatch(r"[1-9][0-9]{3}", sym) for sym in symbols)
            or (stamp is not None and (date.fromisoformat(stamp).isoformat() != stamp or stamp > day))):
        raise ValueError("INVALID_MEGA_CAP_RANK")
    if mega["available"]:
        detail = mega["detail"]
        if (mega["date"] != day or not stamp or len(symbols) != 5 or "2330" not in symbols
                or set(detail) != set(symbols)
                or any(type(n) not in (float, int) or not math.isfinite(n) for n in detail.values())):
            raise ValueError("INVALID_MEGA_CAP_CHANGES")
        tsmc = detail["2330"]
        avg = round(sum(detail[sym] for sym in symbols) / len(symbols), 2)
        spread = pct <= 35 and max(tsmc, avg) >= 1
        if spread:
            weight = min(weight, .5)

    return dict(
        source=SOURCE, date=day, total_advance=up, total_decline=down, adr_pct=pct,
        twse_advance=twse["advance"], twse_decline=twse["decline"], twse_flat=twse["flat"],
        tpex_advance=tpex["advance"], tpex_decline=tpex["decline"], tpex_flat=tpex["flat"],
        twse_excluded=twse.get("excluded"), tpex_excluded=tpex.get("excluded"),
        limit_up_count=twse["limit_up"], limit_down_count=twse["limit_down"],
        tsmc_change_pct=tsmc, is_tsmc_camouflage=spread,
        breadth_regime=regime, risk_multiplier=weight, mega_cap_symbols=symbols,
        mega_cap_available=mega["available"], mega_cap_reason=mega.get("reason"), market_cap_as_of=stamp,
    )


def _write_breadth_row(conn, trade_date, twse, tpex, mega_stat):
    row = _summary(trade_date, twse, tpex, mega_stat)
    conn.execute("""
        INSERT OR REPLACE INTO market_breadth_daily (
            date, twse_advance, twse_decline, twse_flat, twse_limit_up, twse_limit_down,
            tpex_advance, tpex_decline, tpex_flat, total_advance, total_decline,
            adr_pct, tsmc_change_pct, is_tsmc_camouflage, breadth_regime, risk_multiplier,
            source, twse_excluded, tpex_excluded, mega_cap, updated_at
        ) VALUES (
            :date, :twse_advance, :twse_decline, :twse_flat, :limit_up_count, :limit_down_count,
            :tpex_advance, :tpex_decline, :tpex_flat, :total_advance, :total_decline,
            :adr_pct, :tsmc_change_pct, :is_tsmc_camouflage, :breadth_regime, :risk_multiplier,
            :source, :twse_excluded, :tpex_excluded, :mega_cap, :updated_at
        )
    """, dict(row, mega_cap=json.dumps(mega_stat, allow_nan=False),
              updated_at=market_now().isoformat(timespec="seconds")))
    conn.execute("DELETE FROM market_breadth_unavailable WHERE date = ?", (trade_date,))
    return dict(row, status="OK")


def sync_market_breadth(db_path: str = DB_PATH, trade_date: Optional[str] = None) -> Dict[str, Any]:
    """Commit only paired, dated reports. Record failed attempts separately."""
    try:
        day = _session(trade_date)
    except ValueError as exc:
        return dict(status="DATA_UNAVAILABLE", date=trade_date, error=str(exc), note="no_write")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with db_session(db_path) as conn:
        _init_breadth_db(conn)
        try:
            listed, otc = fetch_twse_breadth(day), fetch_tpex_breadth(day)
            _check_board("TWSE", listed, day)
            _check_board("TPEX", otc, day)
            mega = get_mega_cap_contribution(db_path, trade_date=day)
            return _write_breadth_row(conn, day, listed, otc, mega)
        except (ValueError, KeyError, TypeError, OverflowError, OSError, sqlite3.Error) as exc:
            conn.rollback()
            reason = str(exc) or type(exc).__name__
            _mark_breadth_unavailable(conn, day, reason)
            return dict(status="DATA_UNAVAILABLE", date=day, error=reason, note="no_write",
                        total_advance=None, total_decline=None, adr_pct=None, risk_multiplier=None)


sync_market_breadth_for_date = sync_market_breadth


def sync_market_breadth_range(db_path: str = DB_PATH,
                             start_date: Optional[str] = None,
                             end_date: Optional[str] = None,
                             include_existing: bool = False,
                             max_days: int = 60) -> Dict[str, Any]:
    """按交易日逐日同步；缺輸入的日子留在 unavailable 表，不複製前一日。

    省略開始日則重試範圍內的失敗日，接續已核對的歷史。首次查詢只抓結束日。
    使用 include_existing=True 可以重新核對已儲存的日期。
    """
    from core.trading_calendar import is_trading_day

    end = _session(end_date)
    if type(max_days) is not int or max_days <= 0:
        raise ValueError("INVALID_BREADTH_WINDOW")
    start = _session(start_date) if start_date is not None else None
    if start and start > end:
        raise ValueError("REVERSED_BREADTH_WINDOW")
    earliest = (date.fromisoformat(end) - timedelta(days=max_days - 1)).isoformat()
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with db_session(db_path, row_factory=True) as conn:
        _init_breadth_db(conn)
        retry = {r[0] for r in conn.execute(
            "SELECT date FROM market_breadth_unavailable WHERE date BETWEEN ? AND ?", (earliest, end)
        )}
        if not start:
            latest = conn.execute(
                "SELECT MAX(date) FROM market_breadth_daily WHERE date <= ? AND source=?", (end, SOURCE)
            ).fetchone()[0]
            start = min(end, (date.fromisoformat(latest) + timedelta(days=1)).isoformat()) if latest else end
            start = min({start} | retry)
        stats = dict(status="OK", start=max(start, earliest), end=end, truncated=start < earliest,
                     attempted=0, synced=[], skipped_existing=[], unavailable={}, removed_non_trading=[])
        existing = set()
        for raw in conn.execute("SELECT * FROM market_breadth_daily WHERE date BETWEEN ? AND ?",
                                (stats["start"], end)):
            if _read_row(dict(raw)):
                existing.add(raw["date"])

    # Never hold a database write lock while waiting for either exchange.
    day = date.fromisoformat(stats["start"])
    while day <= date.fromisoformat(end):
        ds = day.isoformat()
        active = is_trading_day(day)
        day += timedelta(days=1)
        if not active:
            continue
        if ds in existing and not include_existing and ds not in retry:
            stats["skipped_existing"].append(ds)
            continue
        stats["attempted"] += 1
        res = sync_market_breadth(db_path, ds)
        if res.get("status") == "OK":
            stats["synced"].append(ds)
        else:
            stats["unavailable"][ds] = res.get("error") or "UNKNOWN"
            stats["status"] = "DEGRADED"
    return stats


def get_market_breadth_unavailable(db_path: str = DB_PATH) -> Dict[str, Dict[str, Any]]:
    if not os.path.isfile(db_path):
        return {}
    with db_session(db_path, readonly=True) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='market_breadth_unavailable'").fetchone():
            return {}
        return {
            r[0]: dict(reason=r[1], detail=r[2], attempted_at=r[3])
            for r in conn.execute("SELECT date, reason, detail, attempted_at FROM market_breadth_unavailable")
        }


def _read_row(record):
    """Recalculate all derived fields from the two boards and the original rank snapshot."""
    if record.get("source") != SOURCE:
        return None
    try:
        day = record["date"]
        if day != _session(day):
            return None

        def board(prefix):
            fields = ("advance", "decline", "flat", "excluded")
            if prefix == "twse":
                fields += ("limit_up", "limit_down")
            return dict(date=day, **{k: record[prefix + "_" + k] for k in fields
                                    if k != "excluded" or record[prefix + "_" + k] is not None})

        row = _summary(day, board("twse"), board("tpex"), json.loads(record["mega_cap"]))
        if any(record.get(key) != row[key] for key in
               ("total_advance", "total_decline", "adr_pct", "tsmc_change_pct", "is_tsmc_camouflage",
                "breadth_regime", "risk_multiplier")):
            return None
        return row
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return None


def get_latest_market_breadth(db_path: str = DB_PATH, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not os.path.isfile(db_path):
        return None
    from core.market_time import parse_as_of_date
    from core.revenue_history import report_date
    target = parse_as_of_date(target_date).isoformat() if target_date is not None else None
    cutoff = min(quote_day(), report_date(Path(db_path).parent, target))
    with db_session(db_path, readonly=True, row_factory=True) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='market_breadth_daily'").fetchone():
            return None
        row = conn.execute(
            "SELECT * FROM market_breadth_daily WHERE date <= ? ORDER BY date DESC LIMIT 1", (cutoff,)
        ).fetchone()
        return _read_row(dict(row)) if row else None


if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            # 2026-09-30: 裸 except 會連 KeyboardInterrupt 一起吞掉
            pass
    print("=== Testing Market Breadth Engine ===")
    breadth = sync_market_breadth()
    print("Market Breadth Snapshot:")
    for k, v in breadth.items():
        print(f"  {k}: {v}")

"""Dated TW industry membership and the 21 market sessions used by sector comparisons."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import os
import re
import time

from core.db_helper import db_session
from core.exchange_quotes import publish, quote_day
from core.pit_engine import PointInTimeCalendar
from core.trading_calendar import has_calendar_coverage, is_trading_day, previous_trading_day
from core.twse_industries import OFFICIAL_SECTOR_NAMES

_BY_NAME = {name: key for key, name in OFFICIAL_SECTOR_NAMES.items()}
_BY_NAME.update({"其他": "20", "貿易百貨": "18", "金融業": "17", "農業科技": "33"})


def window(day):
    """Newest first. A 20-session return needs 21 closes."""
    current = date.fromisoformat(day)
    days = []
    for i in range(21):
        if i:
            current = previous_trading_day(current)
        if not has_calendar_coverage(current) or not is_trading_day(current):
            raise ValueError(f"無法核對交易日曆 {current}")
        days.append(current.isoformat())
    return days


def save_industries(db, rows):
    """Publish both boards inside the caller's transaction after parsing the T21 reports."""
    db.execute("""CREATE TABLE IF NOT EXISTS monthly_industry_reports (
        period TEXT PRIMARY KEY, listed_count INTEGER NOT NULL, otc_count INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS monthly_industries (
        period TEXT NOT NULL, code TEXT NOT NULL, board TEXT NOT NULL, name TEXT NOT NULL,
        industry TEXT NOT NULL, exported TEXT NOT NULL, PRIMARY KEY(period,code))""")
    by_month = defaultdict(list)
    for r in rows:
        by_month[r["ym"]].append((r["ym"], r["code"], r["board"], r["name"], r["industry"], r["exported"]))
    for period, batch in by_month.items():
        listed = sum(row[2] == ".TW" for row in batch)
        otc = sum(row[2] == ".TWO" for row in batch)
        if not (listed and otc and listed + otc == len(batch) == len({r[1] for r in batch})):
            raise ValueError(f"無法核對 {period} 上市與上櫃的產業名單")
        db.execute("DELETE FROM monthly_industries WHERE period=?", (period,))
        db.executemany("INSERT INTO monthly_industries VALUES (?,?,?,?,?,?)", batch)
        db.execute("INSERT OR REPLACE INTO monthly_industry_reports VALUES (?,?,?)", (period, listed, otc))


def industries(db, through):
    """Use one eligible report. An export may include revisions since the filing deadline."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='monthly_industry_reports'").fetchone():
        return {}
    month = PointInTimeCalendar.get_available_revenue_month(through)
    deadline = PointInTimeCalendar.get_revenue_deadline(month)
    counts = db.execute(
        "SELECT listed_count,otc_count FROM monthly_industry_reports WHERE period=?", (month,)
    ).fetchone()
    if not counts or not all(type(n) is int and n > 0 for n in counts):
        return {}
    rows = db.execute(
        "SELECT code,board,name,industry,exported FROM monthly_industries WHERE period=?", (month,)
    ).fetchall()
    if (len(rows) != sum(counts) or len({r[0] for r in rows}) != len(rows)
            or tuple(sum(r[1] == b for r in rows) for b in (".TW", ".TWO")) != tuple(counts)):
        return {}
    records = {}
    for code, board, name, label, exported in rows:
        key = _BY_NAME.get(label)
        if not key or not re.fullmatch(r"[0-9]{4,6}", str(code)):
            continue
        try:
            stamp = date.fromisoformat(exported)
        except (TypeError, ValueError):
            return {}
        if stamp.isoformat() != exported or exported[:7] <= month:
            return {}
        records[code] = {
            "name": name, "board": board, "sector_code": key, "sector_name": OFFICIAL_SECTOR_NAMES[key],
            "classification_date": deadline, "classification_period": month,
            "classification_exported": exported, "source": "MOPS_T21",
        }
    return records


def receipts(db, days):
    """Verify both boards, the price and quantity links and each report's row counts.

    A missing or detached index observation suppresses relative returns. The
    remaining market observations can still support turnover and breadth.
    """
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not days or not {"daily_quotes", "daily_quote_details", "daily_quote_sessions"} <= tables:
        return {}
    valid = {}
    for day, listed, otc, n, ordinary, tw, tp, stamp in db.execute("""
        SELECT s.date, s.listed_count, s.otc_count, COUNT(q.code),
               SUM(q.code GLOB '[1-8][0-9][0-9][0-9]'),
               SUM(d.board='.TW'), SUM(d.board='.TWO'), s.observed_at
          FROM daily_quote_sessions s JOIN daily_quotes q ON s.date=q.date
          LEFT JOIN daily_quote_details d ON d.date=q.date AND d.code=q.code
              AND d.observed_at=s.observed_at AND d.close=q.close AND d.volume=q.volume
              AND typeof(d.amount)='integer' AND d.amount BETWEEN 1 AND 10000000000000000
              AND q.code GLOB '[1-8][0-9][0-9][0-9]'
              AND q.close>0 AND q.volume>0 AND length(trim(d.name))>0
         WHERE s.volume_unit='shares' AND s.date BETWEEN ? AND ?
         GROUP BY s.date""", (days[-1], days[0])):
        if (day in days and all(type(x) is int and x > 0 for x in (listed, otc))
                and stamp and n == listed + otc and tw and tp and tw <= listed and tp <= otc
                and tw + tp == ordinary):
            valid[day] = None
    if "daily_quote_benchmarks" in tables:
        for day, value in db.execute("""
                SELECT s.date,b.taiex FROM daily_quote_sessions s
                JOIN daily_quote_benchmarks b ON b.date=s.date AND b.observed_at=s.observed_at
                WHERE s.date BETWEEN ? AND ?""", (days[-1], days[0])):
            if day in valid and type(value) in (int, float) and 0 < value <= 10**9:
                valid[day] = value
    return valid


def read_panel(db, end):
    """Return only the uninterrupted tail of full two-board trade reports."""
    expected = window(end)
    verified = receipts(db, expected)
    days = []
    for day in expected:
        if day not in verified:
            break
        days.append(day)
    history = {}
    details = {}
    if days:
        for day, code, price, shares, amount, name, board in db.execute("""
            SELECT d.date,d.code,d.close,d.volume,d.amount,d.name,d.board FROM daily_quote_details d
            JOIN daily_quote_sessions s ON s.date=d.date AND s.observed_at=d.observed_at
            JOIN daily_quotes q ON q.date=d.date AND q.code=d.code AND q.close=d.close AND q.volume=d.volume
            WHERE d.date BETWEEN ? AND ? AND d.code GLOB '[1-8][0-9][0-9][0-9]' ORDER BY d.date DESC""", (days[-1], days[0])):
            if day not in verified:
                continue
            if day == end:
                details[code] = (amount, name, board)
            if code in details and details[code][2] == board:
                history.setdefault(code, {})[day] = price, shares
        history["^TWII"] = {d: (verified[d], None) for d in days if verified[d] is not None}
    return days, history, details


def sync(service, through=None, *, progress=print):
    """Resume on verified dates. Each complete market pair commits independently."""
    from core.revenue_archive import fetch_months

    if os.environ.get("QUANTOS_OFFLINE") == "1" or os.environ.get("QUANTOS_FROZEN_DEMO") == "1":
        raise ValueError("離線模式不更新產業資料")
    end = quote_day(through)
    days = window(end)
    with db_session(service.db_path, readonly=True) as db:
        db.execute("BEGIN")
        membership = industries(db, end)
        cached = receipts(db, days)
    if not membership:
        rows, _, _ = fetch_months(end, 1, progress=progress)
        with db_session(service.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            save_industries(db, rows)
            membership = industries(db, end)
            if not membership:
                raise ValueError("無法確認指定月份的產業分類")
    fetched = 0
    for number, day in enumerate(days, 1):
        if cached.get(day) is not None:
            continue
        if fetched:
            time.sleep(3)
        progress(f"  [{number}/21] {day} · 上市與上櫃收盤行情、成交金額及加權指數")
        try:
            listed, index = service._fetch_twse_daily_quotes(day)
            otc = service._fetch_tpex_daily_quotes(day)
            publish(service.db_path, day, listed, otc, index_close=index)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{day} 未完成，重跑可接續。{exc}") from exc
        fetched += 1
    with db_session(service.db_path, readonly=True) as db:
        db.execute("BEGIN")
        ready = receipts(db, days)
        if not all(ready.get(day) for day in days):
            raise ValueError("21 個交易日行情未通過核對，請重跑補齊")
    return {"date": end, "sessions": len(days), "downloaded": fetched, "members": len(membership),
            "period": PointInTimeCalendar.get_available_revenue_month(end)}

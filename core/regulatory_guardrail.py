"""Daily TWSE and TPEx disclosures. A missing snapshot cannot clear a security."""
from __future__ import annotations

from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import unicodedata
import urllib.request

from core.db_helper import db_session
from core.signal_lifecycle import SignalLifecycleEngine
from core.market_time import _market_zone, market_now
from core.paths import DATA_DIR

DB_PATH = str(DATA_DIR / "institutional.db")
TWSE = "https://www.twse.com.tw/rwd/zh/announcement/"
TPEX = "https://www.tpex.org.tw/openapi/v1/"
SYMBOL = re.compile(r"[0-9]{3}[0-9A-Z]{1,5}")
_DAY = re.compile(
    r"(?<!\d)(?:(\d{2,4})\s*[/.\-年]\s*(\d{1,2})\s*[/.\-月]\s*(\d{1,2})\s*日?|(\d{7,8}))(?!\d)"
)


class RegulatoryDataError(ValueError):
    """The requested session could not be verified against all official sources."""


def _dates(value):
    raw = unicodedata.normalize("NFKC", str(value or ""))
    result = []
    for year, month, day, compact in _DAY.findall(raw):
        if compact:
            year, month, day = compact[:-4], compact[-4:-2], compact[-2:]
        y = int(year)
        try:
            result.append(date(y + 1911 if y < 1000 else y, int(month), int(day)))
        except ValueError:
            return []
    return result


def parse_period(value):
    days = _dates(value)
    if not days or len(days) > 2 or days[0] > days[-1]:
        return None, None
    if len(days) == 1 and re.search(r"[至~～]", str(value)):
        return None, None
    return days[0].isoformat(), days[-1].isoformat()


def parse_regulatory_end_date(period_str):
    end = parse_period(period_str)[1]
    return date.fromisoformat(end) if end else None


def _interval(text):
    """Read the announced call frequency. Other numbers can refer to order limits."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text)))
    values = set()
    for token in re.findall(r"每(?:約)?(\d{1,3}|[一二三四五六七八九十兩]+)分鐘(?:撮合|集合競價)", text):
        if token.isdigit():
            minutes = int(token)
        else:
            digit = "零一二三四五六七八九"
            token = token.replace("兩", "二")
            if "十" in token:
                tens, _, units = token.partition("十")
                if len(tens) > 1 or len(units) > 1 or tens not in digit or units not in digit:
                    continue
                minutes = (digit.index(tens) if tens else 1) * 10 + (digit.index(units) if units else 0)
            elif len(token) == 1 and token in digit:
                minutes = digit.index(token)
            else:
                continue
        if 0 < minutes <= 270:
            values.add(minutes)
    return next(iter(values)) if len(values) == 1 else None


def session_day(as_of=None):
    if as_of is None:
        from core.revenue_history import report_date
        return report_date(DATA_DIR, SignalLifecycleEngine.last_closed_session(market_now()))
    if isinstance(as_of, datetime):
        if as_of.tzinfo is not None:
            as_of = as_of.astimezone(_market_zone())
        return as_of.date().isoformat()
    if isinstance(as_of, date):
        return as_of.isoformat()
    day = str(as_of).strip().replace("/", "-")
    if not re.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}", day):
        raise ValueError("Invalid regulatory session")
    return date.fromisoformat(day).isoformat()


def _fetch(url):
    if os.getenv("QUANTOS_FROZEN_DEMO") == "1" or os.getenv("QUANTOS_OFFLINE") == "1":
        raise RegulatoryDataError("Regulatory downloads are disabled in the offline session")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def _record(market, day, code, name, announced, details, *, period=None, stage=None):
    sid = str(code or "").strip().upper()
    announced_days = _dates(announced)
    if (not SYMBOL.fullmatch(sid) or not isinstance(name, str) or not name.strip()
            or not isinstance(details, str) or not details.strip() or len(announced_days) != 1):
        raise RegulatoryDataError(f"Invalid {market} disclosure fields")
    announced_on = announced_days[0].isoformat()
    if announced_on > day:
        raise RegulatoryDataError(f"Future {market} notice in {day} response")
    if period is not None:
        start, end = parse_period(period)
        if not start or len(_dates(period)) != 2 or announced_on > end:
            raise RegulatoryDataError(f"Unparseable {market} disposition period for {sid}")
        interval = _interval(details)
        kind = "DISPOSITION"
        disp_type = f"{interval}_MIN" if interval else None
        level_match = re.search(r"第([一二12])次處置", unicodedata.normalize("NFKC", str(stage or "")))
        level = (1 if level_match[1] in "一1" else 2) if level_match else None
    else:
        if announced_on != day:
            raise RegulatoryDataError(f"Expected {day}, received {market} warning for {announced_on}")
        kind, disp_type = "WARNING", "WARNING"
        interval = level = None
        start = end = period = day
    return {
        "date": day, "stock_id": sid, "stock_name": str(name).strip(), "market": market,
        "status": kind, "disposition_type": disp_type, "period": period, "reason": str(details).strip(),
        "announced_on": announced_on, "start_date": start, "end_date": end,
        "interval_minutes": interval, "disposal_level": level,
    }


def _twse_rows(kind, day, required):
    stamp = day.replace("-", "")
    data = _fetch(f"{TWSE}{kind}?response=json&startDate={stamp}&endDate={stamp}")
    if (not isinstance(data, dict) or data.get("stat") != "OK"
            or not isinstance(data.get("data"), list) or data.get("total") != len(data["data"])
            or not isinstance(data.get("fields"), list) or not all(isinstance(k, str) for k in data["fields"])
            or len(set(data["fields"])) != len(data["fields"]) or not required <= set(data["fields"])
            or parse_period(data.get("title")) != (day, day)):
        raise RegulatoryDataError(f"Incomplete TWSE {kind} response for {day}")
    symbols = set()
    for row in data["data"]:
        if not isinstance(row, list) or len(row) != len(data["fields"]):
            raise RegulatoryDataError(f"Invalid TWSE {kind} row")
        item = dict(zip(data["fields"], row, strict=True))
        symbols.add(str(item["證券代號"]).strip())
        yield item
    # TWSE counts distinct securities in 'count' and notice rows in 'total'.
    if data.get("count") != len(symbols):
        raise RegulatoryDataError(f"Inconsistent TWSE {kind} security count")


def fetch_twse_punish_disposition(as_of=None):
    day = session_day(as_of)
    fields = {"證券代號", "證券名稱", "公布日期", "處置起迄時間", "處置措施", "處置內容"}
    return [_record("TWSE", day, r["證券代號"], r["證券名稱"], r["公布日期"], r["處置內容"],
                    period=r["處置起迄時間"] or "", stage=r["處置措施"])
            for r in _twse_rows("punish", day, fields)]


def fetch_twse_notice_warning(as_of=None):
    day = session_day(as_of)
    fields = {"證券代號", "證券名稱", "注意交易資訊", "日期"}
    return [_record("TWSE", day, r["證券代號"], r["證券名稱"], r["日期"], r["注意交易資訊"])
            for r in _twse_rows("notice", day, fields)]


def _tpex_rows(feed):
    rows = _fetch(TPEX + feed)
    # An empty undated array cannot identify the reporting session.
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise RegulatoryDataError(f"Invalid TPEx {feed} response")
    return rows


def fetch_tpex_disposition(as_of=None):
    day = session_day(as_of)
    # tpex_trading_warning_note is a cumulative attention count, not a restriction.
    return [_record("TPEx", day, r.get("SecuritiesCompanyCode"), r.get("CompanyName"), r.get("Date"),
                    r.get("DisposalCondition"), period=r.get("DispositionPeriod") or "")
            for r in _tpex_rows("tpex_disposal_information")]


def fetch_tpex_warning(as_of=None):
    day = session_day(as_of)
    rows = _tpex_rows("tpex_trading_warning_information")
    return [_record("TPEx", day, r.get("SecuritiesCompanyCode"), r.get("CompanyName"),
                    r.get("Date"), r.get("TradingInformation")) for r in rows]


def _init_regulatory_db(conn):
    """Keep the existing one-row-per-security table for legacy readers."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS regulatory_status (
            date TEXT NOT NULL, stock_id TEXT NOT NULL, stock_name TEXT, status TEXT NOT NULL,
            disposition_type TEXT, period TEXT, reason TEXT, market TEXT, updated_at TEXT,
            PRIMARY KEY (date, stock_id))
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reg_stock ON regulatory_status(stock_id, date)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS regulatory_notices (
            date TEXT NOT NULL, stock_id TEXT NOT NULL, stock_name TEXT NOT NULL, status TEXT NOT NULL,
            disposition_type TEXT, period TEXT NOT NULL, reason TEXT NOT NULL, market TEXT NOT NULL,
            announced_on TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
            interval_minutes INTEGER, disposal_level INTEGER)
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notice_date ON regulatory_notices(date, stock_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS regulatory_coverage (
            date TEXT PRIMARY KEY, twse_warnings INTEGER NOT NULL, twse_dispositions INTEGER NOT NULL,
            tpex_warnings INTEGER NOT NULL, tpex_dispositions INTEGER NOT NULL, fetched_at TEXT NOT NULL)
    """)


def _select_active(rows, day):
    """Newer warnings cannot supersede a restriction whose term still covers the day."""
    active = {}
    for row in rows:
        if (row["date"] > day or (row["announced_on"] or row["date"]) > day
                or not row["start_date"] <= day <= row["end_date"]
                or (row["status"] == "WARNING" and row["date"] != day)):
            continue
        code = row["stock_id"]
        active.setdefault(code, []).append(row)
    return {
        code: sorted(items, key=lambda r: (
            r["status"] == "DISPOSITION", r["announced_on"] or r["date"], r["end_date"], r["interval_minutes"] or 0,
        ), reverse=True)
        for code, items in active.items()
    }


def sync_regulatory_status(db_path: str = DB_PATH) -> int:
    """Commit a complete session atomically. Preserve the last good copy on an outage."""
    day = session_day()
    groups = [
        fetch_twse_notice_warning(day), fetch_twse_punish_disposition(day),
        fetch_tpex_warning(day), fetch_tpex_disposition(day),
    ]
    rows = [row for group in groups for row in group]
    if any(item["date"] != day for item in rows):
        raise RegulatoryDataError("Regulatory session changed during refresh")
    current = _select_active(rows, day)
    stamp = market_now().isoformat(timespec="seconds")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with db_session(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        _init_regulatory_db(db)
        db.execute("DELETE FROM regulatory_notices WHERE date = ?", (day,))
        db.executemany("""
            INSERT INTO regulatory_notices (
                date, stock_id, stock_name, status, disposition_type, period, reason, market,
                announced_on, start_date, end_date, interval_minutes, disposal_level)
            VALUES (:date, :stock_id, :stock_name, :status, :disposition_type, :period, :reason, :market,
                    :announced_on, :start_date, :end_date, :interval_minutes, :disposal_level)
        """, rows)
        db.execute("DELETE FROM regulatory_status WHERE date = ?", (day,))
        db.executemany("""
            INSERT INTO regulatory_status (
                date, stock_id, stock_name, status, disposition_type, period, reason, market, updated_at)
            VALUES (:date, :stock_id, :stock_name, :status, :disposition_type, :period, :reason, :market, :updated_at)
        """, [{**group[0], "updated_at": stamp} for group in current.values()])
        db.execute("INSERT OR REPLACE INTO regulatory_coverage VALUES (?,?,?,?,?,?)",
                   (day, *(len(group) for group in groups), stamp))
    return len(current)


def _verified(db, day):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='regulatory_coverage'").fetchone()
    if not exists:
        return None, []
    receipt = db.execute("SELECT * FROM regulatory_coverage WHERE date=?", (day,)).fetchone()
    if receipt is None:
        return None, []
    rows = [dict(r) for r in db.execute("SELECT * FROM regulatory_notices WHERE date=?", (day,))]
    counts = [sum(r["market"] == market and r["status"] == kind for r in rows)
              for market in ("TWSE", "TPEx") for kind in ("WARNING", "DISPOSITION")]
    if (sum(counts) != len(rows) or counts != list(receipt)[1:5] or not all(counts[2:])
            or not _consistent_notices(rows, day)):
        return None, []
    return receipt["fetched_at"], rows


def _consistent_notices(rows, day):
    """A damaged term or date could turn a positive into apparent clearance."""
    for row in rows:
        try:
            notice = _record(row["market"], day, row["stock_id"], row["stock_name"], row["announced_on"],
                             row["reason"], period=row["period"] if row["status"] == "DISPOSITION" else None)
            if (any(row[key] != value for key, value in notice.items() if key != "disposal_level")
                    or row["disposal_level"] not in (None, 1, 2)):
                return False
        except (KeyError, ValueError):
            return False
    return True


def _legacy_positives(db, day):
    """A dated positive may constrain risk. Absence in this table never grants clearance.

    Legacy TPEx single dates came from an attention-count endpoint and carry
    no disposition period. Legacy 5/20-minute fields were hardcoded guesses.
    """
    found = []
    cursor = db.execute("""
        SELECT date, stock_id, stock_name, status, disposition_type, period, reason, market
        FROM regulatory_status WHERE date <= ? AND
        (date = ? OR status = 'DISPOSITION') ORDER BY date DESC
    """, (day, day))
    seen = set()
    for record in cursor:
        row = dict(record)
        if row["status"] == "DISPOSITION":
            start, end = parse_period(row["period"])
            if not start or len(_dates(row["period"])) != 2 or not start <= day <= end:
                continue
        elif row["status"] == "WARNING" and row["date"] == day:
            start = end = day
        else:
            continue
        key = (row["stock_id"], row["status"], start, end)
        if key in seen:
            continue
        seen.add(key)
        found.append(dict(row, start_date=start, end_date=end, announced_on=None,
                          interval_minutes=None, disposal_level=None, disposition_type=None))
    return found


def regulatory_snapshot(db_path=DB_PATH, as_of_date=None):
    """Resolve all rows within a single read transaction, never from a future session."""
    day = session_day(as_of_date)
    fetched_at, rows = None, []
    if os.path.isfile(db_path):
        with db_session(db_path, readonly=True, row_factory=True) as db:
            db.execute("BEGIN")
            fetched_at, rows = _verified(db, day)
            if not fetched_at:
                rows = _legacy_positives(db, day)
    selected = _select_active(rows, day)
    coverage = "COMPLETE" if fetched_at else "PARTIAL" if selected else "DATA_UNAVAILABLE"
    return {"as_of_date": day, "fetched_at": fetched_at, "coverage": coverage, "active": selected}


def resolve_regulatory_risk(stock_id, snapshot):
    clean = str(stock_id).upper().strip().removesuffix(".TWO").removesuffix(".TW")
    rows = snapshot["active"].get(clean, [])
    main = rows[0] if rows else {}
    verified = snapshot["coverage"] == "COMPLETE" and SYMBOL.fullmatch(clean)
    status = main.get("status", "NORMAL" if verified else "DATA_UNAVAILABLE")
    blocked = status in ("DISPOSITION", "DATA_UNAVAILABLE")
    reason = main.get("reason") or ("當日四份清單未列此代號" if verified else "缺少已核對的當日注意與處置清單")
    return {
        **main, "stock_id": clean, "status": status, "as_of_date": snapshot["as_of_date"],
        "coverage": snapshot["coverage"], "fetched_at": snapshot["fetched_at"],
        "disposition_type": main.get("disposition_type"), "period": main.get("period") or "",
        "risk_multiplier": 0. if blocked else .5 if status == "WARNING" else 1.,
        "reason": reason, "is_disqualified": blocked, "notices": rows,
    }


def check_regulatory_risk(stock_id, db_path=DB_PATH, as_of_date=None):
    try:
        snapshot = regulatory_snapshot(db_path, as_of_date)
    except (TypeError, ValueError):
        snapshot = {"as_of_date": None, "fetched_at": None, "coverage": "DATA_UNAVAILABLE", "active": {}}
    return resolve_regulatory_risk(stock_id, snapshot)


if __name__ == "__main__":
    print(f"Synced {sync_regulatory_status()} securities with current notices.")

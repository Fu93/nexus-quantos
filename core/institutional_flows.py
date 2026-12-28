"""Reconcile the three institutional investor categories, in signed shares."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
import re
import sqlite3

from core.db_helper import db_session
from core.market_time import market_now
from core.signal_lifecycle import SignalLifecycleEngine
from core.revenue_history import report_date
from core.trading_calendar import is_trading_day, previous_trading_day


class InstitutionalDataError(ValueError):
    """A published daily trading statement is incomplete or inconsistent."""


def reporting_day(value=None):
    latest = SignalLifecycleEngine.last_closed_session(market_now())
    if value is None:
        return latest
    raw = str(value).strip()
    if re.fullmatch(r"\d{7}", raw):
        raw = f"{int(raw[:3])+1911}{raw[3:]}"
    if not re.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}", raw):
        raise InstitutionalDataError("Invalid reporting date")
    try:
        day = date.fromisoformat(raw)
    except ValueError as exc:
        raise InstitutionalDataError("Invalid reporting date") from exc
    if day.isoformat() > latest or not is_trading_day(day):
        raise InstitutionalDataError(f"Not a completed trading session: {day}")
    return day.isoformat()


def _shares(value, *, signed=True):
    raw = str(value).strip().replace("−", "-")
    if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)", raw):
        raise InstitutionalDataError("Missing share count")
    number = int(raw.replace(",", ""))
    if (not signed and number < 0) or abs(number) > 10**16:
        raise InstitutionalDataError("Share count out of range")
    return number


def _net(buy, sell, net):
    acquired, sold, signed = _shares(buy, signed=False), _shares(sell, signed=False), _shares(net)
    if acquired - sold != signed:
        raise InstitutionalDataError("Buy minus sell differs from the published net")
    return signed


def _item(day, code, name, foreign, trust, prop, hedge, dealer, total, seen):
    code = str(code).strip()
    if not (re.fullmatch(r"[0-9]{2}[0-9A-Z]{2,6}", code) and code not in seen
            and isinstance(name, str) and name.strip()):
        raise InstitutionalDataError(f"Invalid or duplicate symbol {code}")
    seen.add(code)
    if prop + hedge != dealer or foreign + trust + dealer != total:
        raise InstitutionalDataError(f"Investor totals do not reconcile for {code}")
    return {
        "date": day, "stock_id": code, "stock_name": name.strip(), "foreign_net": foreign,
        "trust_net": trust, "dealer_net": dealer, "dealer_prop_net": prop,
        "dealer_hedge_net": hedge, "total_net": total,
    }


def _date_check(doc, day):
    if not (isinstance(doc, dict) and str(doc.get("stat")).upper() == "OK"
            and doc.get("date") == day.replace("-", "")):
        raise InstitutionalDataError(f"Missing or mismatched institutional statement for {day}")


def _rows(table, expected):
    fields, data = table.get("fields"), table.get("data")
    if (not isinstance(fields, list) or not fields or not all(isinstance(k, str) for k in fields)
            or not isinstance(data, list) or not data or type(expected) is not int or expected != len(data)
            or not all(isinstance(row, list) and len(row) == len(fields) for row in data)):
        raise InstitutionalDataError("Unexpected institutional statement shape")
    return fields, data


def parse_twse(doc, day):
    """Use the published labels. The foreign-dealer subset is already in dealers."""
    _date_check(doc, day)
    fields, rows = _rows(doc, doc.get("total"))
    if len(set(fields)) != len(fields):
        raise InstitutionalDataError("Duplicate T86 column label")
    result, seen = [], set()
    for row in rows:
        named = dict(zip(fields, row, strict=True))

        def net(group, suffix=""):
            return _net(*(named[group + term + suffix] for term in ("買進股數", "賣出股數", "買賣超股數")))

        try:
            net("外資自營商")  # Check this subset, never add it a second time.
            result.append(_item(
                day, named["證券代號"], named["證券名稱"], net("外陸資", "(不含外資自營商)"), net("投信"),
                net("自營商", "(自行買賣)"), net("自營商", "(避險)"),
                _shares(named["自營商買賣超股數"]), _shares(named["三大法人買賣超股數"]), seen,
            ))
        except KeyError as exc:
            raise InstitutionalDataError(f"Missing T86 column {exc}") from exc
    return result


def parse_tpex(doc, day):
    """TPEx dailyTrade has seven repeating groups. Its CSV labels give the group order."""
    _date_check(doc, day)
    tables = doc.get("tables")
    if not isinstance(tables, list) or not tables or not isinstance(tables[0], dict):
        raise InstitutionalDataError("Missing TPEx dailyTrade table")
    table = tables[0]
    fields, rows = _rows(table, table.get("totalCount"))
    roc = f"{int(day[:4])-1911:03d}/" + day[5:].replace("-", "/")
    if (table.get("date") != roc or table.get("title") != "三大法人買賣明細資訊"
            or fields != ["代號", "名稱"] + ["買進股數", "賣出股數", "買賣超股數"] * 7 + ["三大法人買賣超股數合計"]):
        raise InstitutionalDataError("Unexpected TPEx trading date or column order")
    result, seen = [], set()
    for row in rows:
        foreign, overseas_desk, combined, trust, prop, hedge, dealer = (
            _net(*row[index:index + 3]) for index in range(2, 23, 3)
        )
        if foreign + overseas_desk != combined:
            raise InstitutionalDataError("Foreign subtotals do not reconcile")
        result.append(_item(day, row[0], row[1], foreign, trust, prop, hedge, dealer, _shares(row[23]), seen))
    return result


def publish(db_path, day, *reports):
    """Commit each supplied board in the same transaction after all checks pass."""
    items = [r for report in reports for r in report]
    if len(reports) not in (1, 2) or not all(reports) or reporting_day(day) != day:
        raise InstitutionalDataError("Expected one or two dated reports")
    seen = set()
    for row in items:
        values = [row.get(k) for k in ("foreign_net", "trust_net", "dealer_prop_net",
                                       "dealer_hedge_net", "dealer_net", "total_net")]
        if row.get("date") != day or not all(type(v) is int and abs(v) <= 10**16 for v in values):
            raise InstitutionalDataError("Invalid date or signed shares")
        _item(day, row.get("stock_id"), row.get("stock_name"), *values, seen)
    now = market_now().isoformat(timespec="microseconds")
    with db_session(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS institutional_coverage (
            trade_date TEXT PRIMARY KEY, twse_count INTEGER NOT NULL,
            tpex_count INTEGER NOT NULL, fetched_at TEXT NOT NULL)""")
        fields = {r[1] for r in db.execute("PRAGMA table_info(institutional_daily)")}
        for column in ("dealer_prop_net", "dealer_hedge_net", "fetched_at"):
            if column not in fields:
                kind = "TEXT" if column == "fetched_at" else "INTEGER"
                db.execute(f"ALTER TABLE institutional_daily ADD COLUMN {column} {kind}")
        db.executemany("""
            INSERT INTO institutional_daily(
                trade_date, code, foreign_net, trust_net, dealer_net, dealer_prop_net,
                dealer_hedge_net, total_net, fetched_at)
            VALUES (:date,:stock_id,:foreign_net,:trust_net,:dealer_net,:dealer_prop_net,
                    :dealer_hedge_net,:total_net,:fetched_at)
            ON CONFLICT(trade_date,code) DO UPDATE SET
                foreign_net=excluded.foreign_net, trust_net=excluded.trust_net,
                dealer_net=excluded.dealer_net, dealer_prop_net=excluded.dealer_prop_net,
                dealer_hedge_net=excluded.dealer_hedge_net, total_net=excluded.total_net,
                fetched_at=excluded.fetched_at
        """, ({**row, "fetched_at": now} for row in items))
        db.execute("DELETE FROM institutional_coverage WHERE trade_date=?", (day,))
        if len(reports) == 2:
            db.execute("INSERT INTO institutional_coverage VALUES (?,?,?,?)",
                       (day, len(reports[0]), len(reports[1]), now))
    return len(items)


def has_both_boards(db, day):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='institutional_coverage'").fetchone():
        return False
    receipt = db.execute("""
        SELECT twse_count, tpex_count, fetched_at FROM institutional_coverage WHERE trade_date=?
    """, (day,)).fetchone()
    if not receipt or not min(receipt[:2]) > 0:
        return False
    n = db.execute("""
        SELECT COUNT(*) FROM institutional_daily WHERE trade_date=? AND fetched_at=?
        AND dealer_prop_net + dealer_hedge_net = dealer_net
        AND foreign_net + trust_net + dealer_net = total_net
    """, (day, receipt[2])).fetchone()[0]
    return n == sum(receipt[:2])


@dataclass(frozen=True)
class FlowDay:
    day: str
    foreign: int
    trust: int
    dealer: int
    total: int
    proprietary: int | None
    hedge: int | None
    source: str


def _read_rows(path, code, cutoff, limit, *, start=None):
    """Only the published receipt can authorize the current version of a replaced day."""
    if not path.is_file():
        return [], {}
    with db_session(path, readonly=True) as db:
        db.execute("BEGIN")
        columns = {row[1] for row in db.execute("PRAGMA table_info(institutional_daily)")}
        if not columns:
            return [], {}
        optional = ", ".join(name if name in columns else "NULL"
                             for name in ("dealer_prop_net", "dealer_hedge_net", "fetched_at"))
        fields = f"trade_date, foreign_net, trust_net, dealer_net, total_net, {optional}"
        if start is None:
            rows = db.execute(f"""
                SELECT {fields} FROM institutional_daily WHERE code=? AND trade_date<=?
                 ORDER BY trade_date DESC LIMIT ?
            """, (code, cutoff, limit)).fetchall()
        else:
            rows = db.execute(f"""
                SELECT code, {fields} FROM institutional_daily WHERE trade_date BETWEEN ? AND ?
            """, (start, cutoff)).fetchall()
        receipts = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='institutional_coverage'").fetchone():
            receipts = dict(db.execute("""
                SELECT trade_date, fetched_at FROM institutional_coverage
                 WHERE trade_date<=? ORDER BY trade_date DESC LIMIT ?
            """, (cutoff, limit)))
    return rows, receipts


def clean_symbol(value):
    raw = str(value).strip().upper()
    match = re.fullmatch(r"([0-9]{2}[0-9A-Z]{2,6})(?:\.TWO?)?", raw)
    if not match:
        raise InstitutionalDataError("Invalid Taiwan exchange symbol")
    return match.group(1)


def _day_record(row, source):
    day, foreign, trust, dealer, total, prop, hedge, _ = row
    def valid(value):
        return type(value) is int and abs(value) <= 10**16

    if (not all(valid(v) for v in (foreign, trust, dealer, total))
            or foreign + trust + dealer != total):
        raise InstitutionalDataError(f"Invalid investor totals on {day}")
    # Legacy archives wrote zero into both columns even when the split was absent.
    if not (valid(prop) and valid(hedge) and prop + hedge == dealer):
        if source == "PAIRED":
            raise InstitutionalDataError(f"Invalid dealer split on {day}")
        prop = hedge = None
    elif source != "PAIRED" and prop == hedge == 0:
        prop = hedge = None
    return FlowDay(day, foreign, trust, dealer, total, prop, hedge, source)


def history(db_path, symbol, *, as_of_date=None, limit=60):
    """Newest first, stopping at a missing trading session. Never sum duplicate sources."""
    code, path = clean_symbol(symbol), Path(db_path)
    if type(limit) is not int or not 1 <= limit <= 2500:
        raise InstitutionalDataError("Invalid flow history length")
    cutoff = report_date(path.parent, reporting_day())
    if as_of_date is not None:
        cutoff = min(cutoff, date.fromisoformat(str(as_of_date)).isoformat())
    rows, receipts = _read_rows(path, code, cutoff, limit)
    legacy = []
    if path.name == "institutional.db":
        try:
            legacy, _ = _read_rows(path.with_name("market_data.db"), code, cutoff, limit)
        except (sqlite3.Error, OSError):
            if not rows:
                raise
    return _reconcile(rows, legacy, receipts, limit)


def _reconcile(rows, legacy, receipts, limit):
    by_date = {}
    for row in rows:
        day = row[0]
        if day in by_date:
            raise InstitutionalDataError("Duplicate investor report")
        if day in receipts and row[-1] != receipts[day]:
            continue  # A superseded security left behind by a later full publication.
        by_date[day] = (row, "PAIRED" if day in receipts else "INSTITUTIONAL")
    seen = set()
    for row in legacy:
        day = row[0]
        if day in receipts:
            continue
        if day in seen:
            raise InstitutionalDataError("Duplicate legacy investor report")
        seen.add(day)
        if day in by_date:
            if by_date[day][0][1:5] != row[1:5]:
                raise InstitutionalDataError(f"Conflicting legacy flows on {day}")
            continue
        by_date[day] = (row, "LEGACY_MARKET")

    result = []
    for day in sorted(by_date, reverse=True)[:limit]:
        parsed = date.fromisoformat(day)
        if parsed.isoformat() != day or not is_trading_day(parsed):
            raise InstitutionalDataError(f"Invalid trading session {day}")
        if result and previous_trading_day(date.fromisoformat(result[-1].day)) != parsed:
            break
        result.append(_day_record(*by_date[day]))
    return result


def net_lots(series, category, width):
    """A full contiguous window is required. Retain single-share precision."""
    if len(series) < width or width < 1:
        return None
    counts = [getattr(item, category) for item in series[:width]]
    return None if None in counts else sum(counts) / 1000.0


def signed_streak(series, category):
    if not series:
        return None
    streak = 0
    for item in series:
        net = getattr(item, category)
        if not net or net * streak < 0:
            break
        streak += 1 if net > 0 else -1
    return streak


def five_day_totals(db_path, as_of_date):
    """Signed lots, exactly five trading sessions, using two bulk database reads.

    Missing stocks stay absent. Use the same checks, receipts and source
    precedence as individual history reads, even for a corrected publication.
    """
    from collections import defaultdict

    path = Path(db_path)
    cutoff = reporting_day(as_of_date)
    if cutoff > report_date(path.parent, cutoff):
        raise InstitutionalDataError("Report is outside the frozen snapshot")
    first = date.fromisoformat(cutoff)
    for _ in range(4):
        first = previous_trading_day(first)

    def bulk(source):
        rows, receipts = _read_rows(source, None, cutoff, 5, start=first.isoformat())
        by_code = defaultdict(list)
        for code, *row in rows:
            by_code[code].append(row)
        return by_code, receipts

    primary, receipts = bulk(path)
    try:
        legacy, _ = bulk(path.with_name("market_data.db"))
    except (sqlite3.Error, OSError):
        if not primary:
            raise
        legacy = defaultdict(list)
    result = {}
    for code in primary.keys() | legacy.keys():
        try:
            window = _reconcile(primary[code], legacy[code], receipts, 5)
        except (ValueError, TypeError):
            continue
        if len(window) == 5 and window[0].day == cutoff:
            result[code] = net_lots(window, "total", 5)
    return result

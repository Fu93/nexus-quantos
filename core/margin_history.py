"""Daily TWSE and TPEx financing and short-sale statements.

The financing tables are in board lots. The separate credit-control
statements are in shares, including odd lots. Reconcile before writing.
"""
from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import re
import time
import urllib.request

from core.db_helper import db_session
from core.market_time import market_now
from core.paths import DATA_DIR
from core.signal_lifecycle import SignalLifecycleEngine
from core.trading_calendar import is_trading_day, previous_trading_day

DB_PATH = DATA_DIR / "institutional.db"
TWSE = "https://www.twse.com.tw/rwd/zh/marginTrading/"
TPEX = "https://www.tpex.org.tw/www/zh-tw/margin/"
_COLUMNS = {
    ("TWSE", "credit"): "代號 名稱 買進 賣出 現金償還 前日餘額 今日餘額 次一營業日限額 買進 賣出 現券償還 前日餘額 今日餘額 次一營業日限額 資券互抵 註記",
    ("TPEX", "credit"): "代號 名稱 前資餘額(張) 資買 資賣 現償 資餘額 資屬證金 資使用率(%) 資限額 前券餘額(張) 券賣 券買 券償 券餘額 券屬證金 券使用率(%) 券限額 資券相抵(張) 備註",
    ("TWSE", "sbl"): "代號 名稱 前日餘額 賣出 買進 現券 今日餘額 次一營業日限額 前日餘額 當日賣出 當日還券 當日調整 當日餘額 次一營業日可限額 備註",
    ("TPEX", "sbl"): "股票代號 股票名稱 前日餘額 賣出 買進 現券 當日餘額 限額 前日餘額 當日賣出 當日還券 當日調整數額 當日餘額 次一營業日可借券賣出限額 備註",
}
_CREDIT_KEYS = (
    "date stock_id stock_name margin_buy margin_sell margin_cash_repay margin_balance margin_diff "
    "margin_limit margin_utilization short_buy short_sell short_stock_repay short_balance short_diff "
    "short_limit short_utilization short_margin_ratio sbl_balance sbl_diff sbl_sell market updated_at note sbl_limit"
).split()
_SBL_KEYS = (
    "date stock_id stock_name market previous_shares sold_shares returned_shares adjustment_shares "
    "balance_shares next_limit_shares short_shares updated_at"
).split()


class MarginDataError(ValueError):
    """An exchange statement could not be verified."""


def _closed_session(trade_date=None):
    closed = date.fromisoformat(SignalLifecycleEngine.last_closed_session(market_now()))
    day = date.fromisoformat(str(trade_date)) if trade_date is not None else closed
    if day > closed or not is_trading_day(day):
        raise MarginDataError("Only completed trading sessions can be imported")
    return day.isoformat()


def _download(url):
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        raise MarginDataError("Margin downloads are disabled in offline sessions")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def _table(market, kind, day):
    stamp = day.replace("-", "")
    if market == "TWSE":
        feed = "MI_MARGN" if kind == "credit" else "TWT93U"
        url = f"{TWSE}{feed}?response=json&selectType=ALL&date={stamp}"
    else:
        feed = "balance" if kind == "credit" else "sbl"
        url = f"{TPEX}{feed}?date={day.replace('-', '/')}&response=json"
    return _validated_table(_download(url), market, kind, day)


def _validated_table(doc, market, kind, day):
    stamp = day.replace("-", "")
    if not (isinstance(doc, dict) and str(doc.get("stat")).lower() == "ok" and doc.get("date") == stamp):
        raise MarginDataError(f"Missing or stale {market} {kind} statement for {day}")
    fields = _COLUMNS[market, kind].split()
    tables = doc.get("tables", [doc])
    matches = [t for t in tables if isinstance(t, dict) and t.get("fields") == fields] if isinstance(tables, list) else []
    if len(matches) != 1:
        raise MarginDataError(f"Unexpected {market} {kind} layout")
    table, = matches
    rows = table.get("data")
    if (not isinstance(rows, list) or not rows or any(not isinstance(r, list) or len(r) != len(fields) for r in rows)
            or table.get("total", len(rows)) != len(rows)):
        raise MarginDataError(f"Incomplete {market} {kind} statement")
    if market == "TPEX":
        roc = f"{int(day[:4])-1911:03d}/" + day[5:].replace("-", "/")
        if table.get("date") != roc or table.get("totalCount") != len(rows):
            raise MarginDataError(f"Unexpected TPEx {kind} date or row count")
    if market == "TWSE" and kind == "sbl" and table.get("hints") != "單位：股":
        raise MarginDataError("Cannot verify TWSE lending units")
    return doc, table


def _integer(value, *, signed=False):
    raw = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)", raw):
        raise MarginDataError("Missing or invalid exchange count")
    n = int(raw.replace(",", ""))
    if (not signed and n < 0) or abs(n) > 10**16:
        raise MarginDataError("Exchange count out of bounds")
    return n


def _code(row, seen):
    code = str(row[0]).strip()
    if (not re.fullmatch("[0-9]{4}[A-Z0-9]{0,4}", code) or code in seen
            or not isinstance(row[1], str) or not row[1].strip()):
        raise MarginDataError(f"Invalid or duplicate code {code}")
    return code


def _percent(balance, limit):
    return round(balance / limit * 100, 2) if limit else None


def _lending(market, day, stamp):
    _, table = _table(market, "sbl", day)
    rows = table["data"]
    if market == "TWSE":
        summary = rows[-1]
        rows = rows[:-1]
        if not rows or summary[0] or summary[1] != "合計":
            raise MarginDataError("Missing TWSE lending totals")
        for k in (2, 3, 4, 5, 6, 8, 9, 10, 11, 12):
            if sum(_integer(r[k], signed=k == 11) for r in rows) != _integer(summary[k], signed=k == 11):
                raise MarginDataError("TWSE lending totals do not reconcile")
    result = {}
    for row in rows:
        sid = _code(row, result)
        previous, sold, returned, adj, balance, limit = [_integer(row[i], signed=i == 11) for i in range(8, 14)]
        if previous + sold - returned + adj != balance:
            raise MarginDataError(f"Inconsistent SBL balance for {sid}")
        result[sid] = dict(
            date=day, stock_id=sid, stock_name=row[1].strip(), market=market,
            previous_shares=previous, sold_shares=sold, returned_shares=returned, adjustment_shares=adj,
            balance_shares=balance, next_limit_shares=limit, short_shares=_integer(row[6]), updated_at=stamp,
        )
    return result


def _credit(market, day, stamp, lending):
    doc, table = _table(market, "credit", day)
    return _parse_credit(market, day, doc, table, stamp=stamp, lending=lending)


def parse_twse_credit(doc, day):
    """Read a published credit statement without inferring separate lending fields."""
    doc, table = _validated_table(doc, "TWSE", "credit", day)
    return _parse_credit("TWSE", day, doc, table)


def _parse_credit(market, day, doc, table, *, stamp=None, lending=None):
    rows = table["data"]
    # Canonical order within each group: purchases, sales, repayments, previous balance, closing balance.
    tw = market == "TWSE"
    cols = ((2, 3, 4, 5, 6), (8, 9, 10, 11, 12)) if tw else ((3, 4, 5, 2, 6), (12, 11, 13, 10, 14))
    try:
        if tw:
            totals = doc["tables"][0]["data"][:2]
            if [r[0] for r in totals] != ["融資(交易單位)", "融券(交易單位)"]:
                raise MarginDataError("Unexpected TWSE credit units")
            expected = [[_integer(x) for x in row[1:]] for row in totals]
        else:
            total = table["summary"][0]
            if total[1] != "合計(張)":
                raise MarginDataError("Unexpected TPEx credit units")
            expected = [[_integer(total[k]) for k in ix] for ix in cols]
    except (KeyError, IndexError, TypeError) as exc:
        raise MarginDataError("Missing margin totals") from exc
    if [[sum(_integer(row[k]) for row in rows) for k in ix] for ix in cols] != expected:
        raise MarginDataError(f"{market} margin totals do not reconcile")
    result = {}
    for row in rows:
        sid = _code(row, result)
        buy, sell, repay, prev, balance = [_integer(row[i]) for i in cols[0]]
        cover, short, deliver, old, outstanding = [_integer(row[i]) for i in cols[1]]
        m_limit = _integer(row[7 if tw else 9])
        s_limit = _integer(row[13 if tw else 17])
        if prev + buy - sell - repay != balance or old + short - cover - deliver != outstanding:
            raise MarginDataError(f"Inconsistent credit balance for {sid}")
        sbl = lending.get(sid) if lending is not None else None
        if lending is not None and (not sbl or sbl["short_shares"] != outstanding * 1000):
            raise MarginDataError(f"Cannot reconcile margin short lots to reported shares for {sid}")
        result[sid] = dict(
            date=day, stock_id=sid, stock_name=row[1].strip(), market=market, updated_at=stamp,
            margin_buy=buy, margin_sell=sell, margin_cash_repay=repay, margin_balance=balance,
            margin_diff=balance - prev, margin_limit=m_limit, margin_utilization=_percent(balance, m_limit),
            short_buy=cover, short_sell=short, short_stock_repay=deliver, short_balance=outstanding,
            short_diff=outstanding - old, short_limit=s_limit, short_utilization=_percent(outstanding, s_limit),
            short_margin_ratio=_percent(outstanding, balance), note=str(row[-1] or "").strip(),
        )
        if sbl:
            result[sid].update(
                sbl_balance=sbl["balance_shares"] / 1000,
                sbl_diff=(sbl["balance_shares"] - sbl["previous_shares"]) / 1000,
                sbl_sell=sbl["sold_shares"] / 1000, sbl_limit=sbl["next_limit_shares"] / 1000,
            )
    return result


def _market(market, day, stamp):
    lending = _lending(market, day, stamp)
    return _credit(market, day, stamp, lending), lending


def credit_rows(market, trade_date):
    """Compatibility adapter for the historical backfill script."""
    day = _closed_session(trade_date)
    if market not in ("TWSE", "TPEX"):
        raise MarginDataError("Unknown board")
    credit, _ = _market(market, day, market_now().isoformat(timespec="seconds"))
    return [tuple(row[k] for k in _CREDIT_KEYS) for row in credit.values()]


def _init(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS margin_daily (
            date TEXT NOT NULL, stock_id TEXT NOT NULL, stock_name TEXT, margin_buy INTEGER, margin_sell INTEGER,
            margin_cash_repay INTEGER, margin_balance INTEGER, margin_diff INTEGER, margin_limit INTEGER,
            margin_utilization REAL, short_buy INTEGER, short_sell INTEGER, short_stock_repay INTEGER,
            short_balance INTEGER, short_diff INTEGER, short_limit INTEGER, short_utilization REAL,
            short_margin_ratio REAL, sbl_balance REAL, sbl_diff REAL, sbl_sell REAL, market TEXT,
            updated_at TEXT, note TEXT, sbl_limit REAL, PRIMARY KEY (date, stock_id))
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_margin_stock_date ON margin_daily(stock_id, date DESC)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS sbl_daily (
            date TEXT NOT NULL, stock_id TEXT NOT NULL, stock_name TEXT NOT NULL, market TEXT NOT NULL,
            previous_shares INTEGER NOT NULL, sold_shares INTEGER NOT NULL, returned_shares INTEGER NOT NULL,
            adjustment_shares INTEGER NOT NULL, balance_shares INTEGER NOT NULL, next_limit_shares INTEGER NOT NULL,
            short_shares INTEGER NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (date, stock_id))
    """)


def sync_session(db_path=DB_PATH, trade_date=None):
    """Publish both boards together. A failed fetch or write leaves the last good session intact."""
    day = _closed_session(trade_date)
    stamp = market_now().isoformat(timespec="seconds")
    listed, listed_sbl = _market("TWSE", day, stamp)
    otc, otc_sbl = _market("TPEX", day, stamp)
    if listed_sbl.keys() & otc_sbl.keys():
        raise MarginDataError("Duplicate cross-board security")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with db_session(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        _init(db)
        for table, keys, rows in (
            ("sbl_daily", _SBL_KEYS, listed_sbl | otc_sbl),
            ("margin_daily", _CREDIT_KEYS, listed | otc),
        ):
            db.execute(f"DELETE FROM {table} WHERE date=?", (day,))
            params = ", ".join(f":{key}" for key in keys)
            db.executemany(f"INSERT INTO {table} ({', '.join(keys)}) VALUES ({params})", rows.values())
    return len(listed) + len(otc)


def backfill(num_days, db_path=DB_PATH):
    """Backfill complete sessions newest first, including legacy days without a verified SBL file."""
    if type(num_days) is not int or num_days <= 0:
        raise ValueError("Expected a positive number of trading sessions")
    day = date.fromisoformat(_closed_session())
    count = 0
    for i in range(num_days):
        if i:
            day = previous_trading_day(day)
            time.sleep(.5)
        count += sync_session(db_path, day)
    return count

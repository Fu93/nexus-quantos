"""Time-stamped TWSE and TPEx short-sale announcements for the terminal.

The two feeds are current snapshots. Never back-date an observation to the
date the event starts, or infer a missing end date from the general rule.
"""
from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
import re
import sqlite3

from core.db_helper import db_session
from core.margin_history import DB_PATH, _download
from core.market_time import market_now
from core.tw_mandatory_recall_engine import effective_recall_date, scheduled_session

URLS = {
    "TWSE": "https://www.twse.com.tw/rwd/zh/marginTrading/BFI84U?response=json",
    "TPEX": "https://www.tpex.org.tw/openapi/v1/tpex_margin_trading_term",
}
TWSE_FIELDS = ["股票代號", "股票名稱", "停券起日(最後回補日)", "停券迄日", "原因"]


def roc_date(text, separator=""):
    if not isinstance(text, str):
        raise ValueError("Missing ROC date")
    sep = re.escape(separator)
    match = re.fullmatch(rf"([0-9]{{3}}){sep}([0-9]{{2}}){sep}([0-9]{{2}})", text.strip())
    if not match:
        raise ValueError("Invalid ROC date")
    year, month, day = map(int, match.groups())
    return date(year + 1911, month, day)


def parse_event(market, row):
    if (not isinstance(row, list) or len(row) != 5 or not all(isinstance(v, str) for v in row)
            or market not in URLS):
        raise ValueError("Unexpected short-sale record")
    symbol, name, start, end, reason = (v.strip() for v in row)
    if not re.fullmatch("[0-9]{4}[0-9A-Z]{0,3}", symbol) or not name:
        raise ValueError("Invalid security in short-sale record")
    dot = "." if market == "TWSE" else ""
    first = roc_date(start, dot)
    last = roc_date(end, dot) if end else None
    if last and (last < first or not scheduled_session(last)):
        raise ValueError("Invalid short-sale interval")
    effective = effective_recall_date(first)
    return {
        "basis": "EXCHANGE_NOTICE", "market": market, "symbol": symbol,
        "reason": reason or None, "scheduled_recall_date": first.isoformat(),
        "last_recall_date": effective.isoformat(), "emergency_deferral": first != effective,
        "halt_short_selling_date": first.isoformat(),
        "halt_short_selling_end_date": last.isoformat() if last else None,
    }


def _parse(market, doc, observed):
    if market == "TWSE":
        if (not isinstance(doc, dict) or doc.get("stat") != "OK"
                or doc.get("fields") != TWSE_FIELDS or not isinstance(doc.get("hints"), str)
                or not isinstance(doc.get("data"), list) or type(doc.get("total")) is not int
                or doc["total"] != len(doc["data"])):
            raise ValueError("Invalid TWSE short-sale table")
        match = re.fullmatch(r"更新日期：\s*([0-9]{3}/[0-9]{2}/[0-9]{2})", doc["hints"].strip())
        if not match:
            raise ValueError("Missing TWSE publication date")
        released = roc_date(match.group(1), "/")
        rows = doc["data"]
    elif market == "TPEX":
        if not isinstance(doc, list) or not doc or any(not isinstance(item, dict) for item in doc):
            raise ValueError("Missing TPEx short-sale table")
        dates = {roc_date(item.get("Date")) for item in doc}
        if len(dates) != 1:
            raise ValueError("Mixed TPEx publication dates")
        released = dates.pop()
        keys = ("SecuritiesCompanyCode", "CompanyName", "ShortSaleSuspensionStartDate",
                "ShortSaleSuspensionEndDate", "Reason")
        rows = [[item.get(k) for k in keys] for item in doc]
    else:
        raise ValueError("Unknown short-sale feed")
    if released > observed:
        raise ValueError("Future short-sale report")
    events = [parse_event(market, row) for row in rows]
    if len(set((e["symbol"], e["scheduled_recall_date"], e["halt_short_selling_end_date"],
                e["reason"]) for e in events)) != len(events):
        raise ValueError("Repeated short-sale event")
    return released.isoformat(), events


def sync_notices(db_path=None):
    """Import a pair of verified current snapshots, with separate publication dates."""
    docs = {name: _download(url) for name, url in URLS.items()}
    stamp = market_now()
    result = {}
    payload = {}
    for market, doc in docs.items():
        day, events = _parse(market, doc, stamp.date())
        result[market] = {"date": day, "count": len(events)}
        payload[market] = json.dumps(doc, ensure_ascii=False, allow_nan=False, sort_keys=True)
    with db_session(db_path or DB_PATH) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS credit_short_notices (
            market TEXT NOT NULL, observed_at TEXT NOT NULL, released TEXT NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(market, observed_at))""")
        for market, data in payload.items():
            previous = db.execute("""SELECT released, observed_at, payload FROM credit_short_notices
                WHERE market = ? ORDER BY observed_at DESC LIMIT 1""", (market,)).fetchone()
            if previous and (previous[0] > result[market]["date"] or previous[1] > stamp.isoformat()):
                raise ValueError(f"{market} short-sale feed moved backwards")
            if previous and previous[2] == data and previous[1][:10] == stamp.date().isoformat():
                continue
            db.execute("INSERT INTO credit_short_notices VALUES(?,?,?,?)",
                       (market, stamp.isoformat(), result[market]["date"], data))
    return result


def local_notices(market: str, symbol: str, as_of: date, db_path=None):
    """Return the most recent table actually observed on or before the cutoff."""
    path = Path(db_path or DB_PATH)
    if not path.is_file() or market not in URLS:
        return None
    now = market_now()
    try:
        with db_session(path, readonly=True) as db:
            record = db.execute("""SELECT released, observed_at, payload FROM credit_short_notices
                WHERE market = ? AND observed_at <= ? AND released <= ?
                ORDER BY observed_at DESC LIMIT 1""",
                (market, min(now.isoformat(), as_of.isoformat() + "T23:59:59.999999+08:00"),
                 as_of.isoformat())).fetchone()
        if not record:
            return None
        observed = datetime.fromisoformat(record[1])
        if (observed.tzinfo is None or observed.utcoffset() != now.utcoffset()
                or observed > now or observed.date() > as_of):
            return None
        released, events = _parse(market, json.loads(record[2]), observed.date())
        if released != record[0]:
            return None
        return {"market": market, "date": released, "observed_at": observed.isoformat(),
                "source": URLS[market], "count": len(events),
                "events": [item for item in events if item["symbol"] == symbol]}
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return None

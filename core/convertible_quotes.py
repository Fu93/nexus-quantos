"""Opt-in TPEx convertible reports. No network access during valuation.

A next conversion price is unusable before its effective date. The current
issue register is only a cross-check on identities and dates. Its original
conversion price is deliberately never used to calculate parity.
"""
from __future__ import annotations

from collections import Counter
import csv
from datetime import date
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen

from core.atomic_storage import atomic_write, exclusive_lock
from core.db_helper import db_session
from core.exchange_quotes import quote_day
from core.market_time import market_today
from core.paths import DATA_DIR

ROOT = "https://www.tpex.org.tw"
SCHEMA = "TPEX_CB_DAILY_V1"
BOARD = ("債券代碼 債券簡稱 轉換起日 轉換迄日 轉換價格 下次轉換價格生效日期 最近賣回權起日 最近賣回權迄日 "
         "最近賣回權價格 強制贖回起日 強制贖回迄日 強制贖回價格 終止櫃檯買賣日 原始發行總額 上月底發行餘額 "
         "轉債參考價格 轉換標的股票價格 停止交易起日 停止交易迄日 票面利率").split()
TRADES = "代號 名稱 交易 收市 漲跌 開市 最高 最低 筆數 單位 金額 均價 明日參價 明日漲停 明日跌停".split()
_NOTE = re.compile(r"[0-9]{5,6}")


def _fetch(url):
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        raise ValueError("Public CB downloads are disabled in offline mode")
    with urlopen(Request(url, headers={"User-Agent": "Nexus-QuantOS"}), timeout=30) as response:
        if not response.geturl().startswith(ROOT + "/"):
            raise ValueError("Unexpected TPEx report origin")
        raw = response.read(5_000_001)
    if not raw or len(raw) > 5_000_000:
        raise ValueError("Invalid TPEx report size")
    return raw


def urls(day):
    stamp = day.replace("-", "")
    folder = f"{ROOT}/storage/bond_zone/tradeinfo/cb/{stamp[:4]}/{stamp[:6]}"
    return {
        "board": f"{folder}/RSdrs001.{stamp}-C.csv",
        "trades": f"{folder}/RSta0113.{stamp}-C.csv",
        "issues": ROOT + "/openapi/v1/bond_ISSBD5_data",
    }


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}(?:/[0-9]{2}/|[0-9]{2})[0-9]{2}", value):
        raise ValueError("Invalid TPEx date")
    return date.fromisoformat(value.replace("/", "-")).isoformat()


def _value(value, *, integer=False):
    grammar = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)" + ("" if integer else r"(?:\.[0-9]+)?")
    if len(value) > 24 or not re.fullmatch(grammar, value):
        raise ValueError("Invalid numeric report field")
    raw = value.replace(",", "")
    return int(raw) if integer else Decimal(raw)


def _rows(raw, day, columns):
    when = date.fromisoformat(day)
    title = f"日期:{when.year - 1911}年{when.month:02}月{when.day:02}日"
    text = raw.decode("cp950")
    rows = [[v.strip() for v in r] for r in csv.reader(io.StringIO(text), strict=True) if r]
    if (len(rows) < 5 or rows[1] != ["DATADATE", title]
            or rows[3] != ["HEADER", *columns] or any(r[0] not in {"BODY", "GLOSS"} for r in rows[4:])):
        raise ValueError("TPEx report date or columns do not match")
    data = [r[1:] for r in rows[4:] if r[0] == "BODY"]
    if not data or any(len(r) != len(columns) for r in data):
        raise ValueError("Incomplete TPEx rows")
    return data


def _market(raw, day):
    data = _rows(raw, day, TRADES)
    total = data.pop()
    if total[0] != "合計" or len(data) < 2 or len(data) % 2:
        raise ValueError("Missing transaction totals or quote pairs")
    counts = [0, 0, 0]
    quotes = {}
    for regular, negotiated in zip(data[::2], data[1::2], strict=True):
        key = regular[0]
        if (not _NOTE.fullmatch(key) or key in quotes or not regular[1] or regular[2] != "等價"
                or negotiated[:3] != ["", "", "議價"]):
            raise ValueError("Invalid or duplicate bond market rows")
        for row in (regular, negotiated):
            amounts = [_value(v, integer=True) if v else 0 for v in row[8:11]]
            n, units, amount = amounts
            if n > units or bool(n) != bool(units) or bool(n) != bool(amount) or bool(n) != bool(row[3]):
                raise ValueError("Inconsistent bond activity")
            counts = [a + b for a, b in zip(counts, amounts)]
        close = None
        if regular[3]:
            close, op, high, low = (_value(regular[i]) for i in (3, 5, 6, 7))
            size = _value(regular[9], integer=True) * 1000
            cash = _value(regular[10], integer=True)
            if (not 0 < low <= min(op, close) <= max(op, close) <= high <= 10**7
                    or not low * size <= cash <= high * size):
                raise ValueError("Bond OHLC or notional failed reconciliation")
        quotes[key] = regular[1], close
    if counts != [_value(v, integer=True) for v in total[8:11]]:
        raise ValueError("TPEx transactions, units or cash do not reconcile")
    return quotes, dict(zip(("transactions", "units", "turnover_twd"), counts))


def _issues(raw, day):
    rows = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Missing TPEx issue register")
    dates = {_day(r.get("Date")) for r in rows}
    if len(dates) != 1 or not day <= min(dates) <= market_today().isoformat():
        raise ValueError("Incompatible TPEx registration dates")
    by_code = {}
    for row in rows:
        key = row.get("BondCode")
        if not key:
            continue
        if not isinstance(key, str) or key in by_code:
            raise ValueError("Ambiguous TPEx issue")
        by_code[key] = row
    return by_code, min(dates)


def _range(start, end):
    if not start and not end:
        return None, None
    first, last = _day(start), _day(end)
    if first > last:
        raise ValueError("Inverted convertible terms")
    return first, last


def _closes(database, day):
    if not database.is_file():
        raise ValueError(f"Run quantos sync --type quote --date {day} first")
    with db_session(database, readonly=True) as conn:
        rows = conn.execute("SELECT code, close FROM daily_quotes WHERE date = ?", (day,)).fetchall()
    if not rows:
        raise ValueError(f"Run quantos sync --type quote --date {day} first")
    closes = {}
    for key, value in rows:
        if key in closes:
            raise ValueError("Duplicate stock close")
        if type(value) in (int, float) and 0 < value <= 10**7:
            closes[key] = Decimal(str(value))
    return closes

def _match(term, quote, issue, closes, day, registered):
    key, name = term[:2]
    start, end = _range(*term[2:4])
    effective = _day(term[5])
    k = _value(term[4])
    put_start, put_end = _range(*term[6:8])
    call_start, call_end = _range(*term[9:11])
    delist = _day(term[12]) if term[12] else None
    stop, resume = _range(*term[17:19])
    if not start or not 0 < k <= 10**7 or quote[0] != name:
        raise ValueError("Unusable conversion dates, price or security name")
    close = quote[1]
    if close is None:
        return "NO_AUCTION_CLOSE"
    if effective > day:
        return "FUTURE_CONVERSION_PRICE"
    if end <= day or (delist and delist <= day) or (stop and stop <= day <= resume):
        return "INACTIVE"
    if not issue or issue.get("Currency") != "1" or issue.get("BondType") != "5":
        return "UNVERIFIED_ISSUE"
    code = issue.get("IssuerCode")
    # The issuer of an exchangeable need not be the underlying. Reject
    # E-series and ambiguous identifiers even if the two prices coincide.
    series = issue.get("SeriesNumber")
    if (not isinstance(code, str) or not re.fullmatch("[0-9]{4}", code)
            or not key.startswith(code) or not isinstance(series, str)
            or not re.fullmatch("[1-9][0-9]?", series) or key != code + series
            or re.search(r"E[0-9]|交換", name, re.I)):
        return "UNVERIFIED_UNDERLYING"
    if (issue.get("ShortName") != name or _day(issue.get("IssueDate")) > day
            or _day(issue.get("MaturityDate")) != end
            or _day(issue.get("Conversion/ExchangePeriodStartDate")) != start
            or _day(issue.get("Conversion/ExchangePeriodEndDate")) != end):
        return "TERMS_DISAGREE"
    if _value(term[15]) != close:
        return "BOND_CLOSE_MISMATCH"
    spot = _value(term[16])
    if not spot or code not in closes:
        return "NO_STOCK_CLOSE"
    if spot != closes[code]:
        return "STOCK_CLOSE_MISMATCH"
    return {
        "source": SCHEMA, "registry_date": registered, "quote_date": day,
        "cb_code": key, "cb_name": name, "underlying_code": code, "underlying_name": issue.get("IssuerName"),
        "cb_market_price": float(close), "reported_spot": float(spot),
        "conversion_price": float(k), "effective_date": effective,
        "conversion_start": start, "conversion_end": end, "maturity_date": end,
        "put_start": put_start, "put_end": put_end, "put_price": float(_value(term[8])) if put_start else None,
        "call_start": call_start, "call_end": call_end,
        "call_price": float(_value(term[11])) if call_start else None, "delist_date": delist,
        "coupon_pct": float(_value(term[19])) if term[19] else None,
    }


def build(day, board, trades, issues, closes):
    terms = _rows(board, day, BOARD)
    market, totals = _market(trades, day)
    register, registered = _issues(issues, day)
    if {r[0] for r in terms} != set(market) or len(terms) != len(market):
        raise ValueError("TPEx board and trades cover different issues")
    accepted, rejected = [], Counter()
    for row in terms:
        key = row[0]
        record = _match(row, market[key], register.get(key), closes, day, registered)
        if isinstance(record, str):
            rejected[record] += 1
        else:
            accepted.append(record)
    if not accepted:
        raise ValueError("No paired bonds and local closes. Check the dated stock import.")
    files = {"board": board, "trades": trades, "issues": issues}
    return {
        "format": SCHEMA, "quote_date": day, "registry_date": registered, "sources": urls(day),
        "sha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()},
        "totals": totals, "board_count": len(terms), "rejected": dict(sorted(rejected.items())),
        "paired_count": len(accepted), "bonds": sorted(accepted, key=lambda r: r["cb_code"]),
    }


def sync(target_date=None, data_dir=DATA_DIR):
    """Validate all three reports and a local stock close before atomic publication."""
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        raise ValueError("Public CB downloads are disabled in offline mode")
    day = quote_day(target_date)
    data_dir = Path(data_dir)
    closes = _closes(data_dir / "institutional.db", day)
    documents = {name: _fetch(url) for name, url in urls(day).items()}
    result = build(day, closes=closes, **documents)
    path = data_dir / "convertible_quotes" / f"{day}.json"
    content = (json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    with exclusive_lock(path.with_suffix(".lock")):
        if path.exists():
            old = json.loads(path.read_bytes())
            if (not isinstance(old, dict) or old.get("format") != SCHEMA or old.get("quote_date") != day
                    or not isinstance(old.get("bonds"), list)):
                raise ValueError("Refusing to overwrite an unrecognized report")
            old_keys = {r["cb_code"] for r in old["bonds"]}
            if old_keys - {r["cb_code"] for r in result["bonds"]}:
                raise ValueError("Replacement would drop previously paired issues")
        atomic_write(path, content)
    return result

"""Validate paired TWSE and TPEx daily bars against their dated market reports.

Only regular OHLC observations enter daily_quotes. Summary share and trade
counts include all rows, including those with only odd-lot trades and no
closing quote. TPEx's flagField describes bid/ask lots, not traded shares.
"""
from __future__ import annotations

from datetime import date
import math
import re

from core.db_helper import db_session
from core.market_time import market_now
from core.trading_calendar import has_calendar_coverage, is_trading_day, previous_trading_day

TWSE_FIELDS = "證券代號 證券名稱 成交股數 成交筆數 成交金額 開盤價 最高價 最低價 收盤價".split()
TPEX_FIELDS = "代號 名稱 收盤 漲跌 開盤 最高 最低 均價 成交股數 成交金額(元) 成交筆數".split()
_NUMBER = r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)"
_CODE = re.compile(r"[0-9]{2}[A-Z0-9]{2,5}")


def quote_day(value=None):
    # The daily router allows a settlement buffer after the 13:30 close.
    now = market_now()
    today = now.date()
    latest = (today if now.hour >= 14 and is_trading_day(today)
              else previous_trading_day(today)).isoformat()
    raw = latest if value is None else str(value).strip()
    if re.fullmatch(r"[0-9]{7}", raw):
        raw = f"{int(raw[:3]) + 1911}{raw[3:]}"
    if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise ValueError("INVALID_TARGET_DATE")
    day = date.fromisoformat(raw)
    if not has_calendar_coverage(day):
        raise ValueError(f"CALENDAR_UNAVAILABLE:{day}")
    if not is_trading_day(day):
        raise ValueError(f"NOT_A_TRADING_DAY:{day}")
    if day.isoformat() > latest:
        raise ValueError(f"SESSION_NOT_CLOSED:{day}")
    return day.isoformat()


def _integer(value):
    raw = str(value).strip()
    if not re.fullmatch(_NUMBER, raw):
        raise ValueError("Missing or invalid exchange quantity")
    n = int(raw.replace(",", ""))
    if n > 10**16:
        raise ValueError("Exchange quantity out of range")
    return n


def _price(value):
    raw = str(value).strip()
    if raw in ("--", "---"):
        return None
    if not re.fullmatch(_NUMBER + r"(?:\.[0-9]+)?", raw):
        raise ValueError("Invalid exchange price")
    n = float(raw.replace(",", ""))
    if not math.isfinite(n) or not 0 < n <= 10**9:
        raise ValueError("Exchange price out of range")
    return n


def _table(doc, title):
    tables = doc["tables"]
    selected = [t for t in tables if isinstance(t, dict) and title in str(t.get("title", ""))]
    if len(selected) != 1:
        raise ValueError(f"Expected one {title} table")
    table = selected[0]
    if (not isinstance(table.get("fields"), list) or not isinstance(table.get("data"), list)
            or not table["data"] or any(not isinstance(row, list) or len(row) != len(table["fields"])
                                       for row in table["data"])):
        raise ValueError(f"Incomplete {title} table")
    return table


def _header(doc, day):
    if (not isinstance(doc, dict) or str(doc.get("stat", "")).upper() != "OK"
            or doc.get("date") != day.replace("-", "") or not isinstance(doc.get("tables"), list)):
        raise ValueError(f"Missing or wrong market report for {day}")
    return date.fromisoformat(day)


def _bars(table, board, *, managed=False, seen=None, details=False):
    tw = board == ".TW"
    columns = TWSE_FIELDS if tw else TPEX_FIELDS
    if [str(f).strip() for f in table["fields"][:len(columns)]] != columns:
        raise ValueError(f"Unexpected {board} quote units or columns")
    prices = (5, 6, 7, 8) if tw else (4, 5, 6, 2)
    quantity, trades = (2, 3) if tw else (8, 10)
    quotes = {}
    seen = set() if seen is None else seen
    totals = [0, 0]
    for row in table["data"]:
        symbol = str(row[0]).strip()
        if not _CODE.fullmatch(symbol) or symbol in seen or not isinstance(row[1], str) or not row[1].strip():
            raise ValueError(f"Unknown or duplicate security in {board} quotes")
        seen.add(symbol)
        qty, count = _integer(row[quantity]), _integer(row[trades])
        if count > qty or bool(qty) != bool(count):
            raise ValueError(f"Inconsistent turnover for {symbol}")
        # On TPEx the summary covers regular and preferred stocks. Corporate
        # bonds, warrants and exchange-traded funds are outside that subtotal.
        if tw or re.fullmatch(r"[0-9]{4}[A-Z]?", symbol):
            totals[0] += qty
            totals[1] += count
        values = tuple(_price(row[i]) for i in prices)
        if values == (None, None, None, None):
            continue
        o, h, low, c = values
        if None in values or not qty or not low <= min(o, c) <= max(o, c) <= h:
            raise ValueError(f"Unusable OHLCV for {symbol}")
        quotes[symbol] = {"o": o, "h": h, "l": low, "c": c, "v": qty, "board": board}
        if details and re.fullmatch(r"[1-8][0-9]{3}", symbol):
            amount = _integer(row[4 if tw else 9])
            if amount <= 0:
                raise ValueError(f"Missing traded value for {symbol}")
            quotes[symbol].update(name=row[1].strip(), amount=amount)
    if not managed and not quotes:
        raise ValueError(f"No valid bars in {board} report")
    return quotes, totals


def parse_twse(doc, day, *, details=False):
    dt = _header(doc, day)
    table = _table(doc, "每日收盤行情")
    tag = f"{dt.year - 1911}年{dt.month:02}月{dt.day:02}日"
    if (doc.get("type") != "ALLBUT0999" or not table["title"].startswith(tag)
            or "不含權證" not in table["title"]):
        raise ValueError("Wrong TWSE report date or scope")
    quotes, turnover = _bars(table, ".TW", details=details)
    summary = _table(doc, "大盤統計資訊")
    if (not summary["title"].startswith(tag)
            or summary["fields"] != ["成交統計", "成交金額(元)", "成交股數(股)", "成交筆數"]):
        raise ValueError("Unexpected TWSE summary")
    totals = [r for r in summary["data"] if str(r[0]).startswith("總計(")]
    warrants = [r for r in summary["data"] if str(r[0]).endswith("認購(售)權證")]
    if (len(totals) != 1 or len(warrants) != 1 or
            turnover != [_integer(totals[0][i]) - _integer(warrants[0][i]) for i in (2, 3)]):
        raise ValueError("TWSE shares and trades do not reconcile")
    index = _table(doc, "價格指數(臺灣證券交易所)")
    if not index["title"].startswith(tag) or index["fields"][:2] != ["指數", "收盤指數"]:
        raise ValueError("Unexpected TAIEX report")
    close = [_price(row[1]) for row in index["data"] if str(row[0]).strip() == "發行量加權股價指數"]
    if len(close) != 1 or close[0] is None:
        raise ValueError("Missing or duplicate TAIEX close")
    return quotes, close[0]


def parse_tpex(doc, day, *, details=False):
    dt = _header(doc, day)
    table = _table(doc, "上櫃股票行情")
    if (table.get("date") != f"{dt.year - 1911}/{dt.month:02}/{dt.day:02}"
            or table.get("totalCount") != len(table["data"])):
        raise ValueError("Wrong TPEx report date or row count")
    seen = set()
    quotes, turnover = _bars(table, ".TWO", seen=seen, details=details)
    # The stock summary also includes the separate managed-stock table.
    # Account for those shares without admitting managed stocks to the
    # ordinary candidate universe. Its totalCount is a string.
    managed = [t for t in doc["tables"] if isinstance(t, dict) and t.get("title") == "管理股票"]
    if managed:
        tab = managed[0]
        rows = tab.get("data")
        if len(managed) != 1 or not isinstance(rows, list) or _integer(tab.get("totalCount")) != len(rows):
            raise ValueError("Incomplete TPEx managed-stock table")
        if rows:
            _, extra = _bars(_table(doc, "管理股票"), ".TWO", managed=True, seen=seen)
            turnover = [a + b for a, b in zip(turnover, extra)]
    if turnover != [_integer(table.get(key)) for key in ("totalTradingShares", "totalTranscations")]:
        raise ValueError("TPEx shares and trades do not reconcile")
    return quotes


def twse_breadth(doc, day):
    """Read only the 股票 column after validating this session's MI_INDEX."""
    parse_twse(doc, day)
    table = _table(doc, "漲跌證券數合計")
    if table["fields"] != ["類型", "整體市場", "股票"]:
        raise ValueError("TWSE_BREADTH_COLUMNS")
    rows = {row[0]: row[2] for row in table["data"]}
    if len(rows) != len(table["data"]) or set(rows) != {"上漲(漲停)", "下跌(跌停)", "持平", "未成交", "無比價"}:
        raise ValueError("TWSE_BREADTH_CATEGORIES")

    def counts(label):
        match = re.fullmatch(rf"({_NUMBER})\(({_NUMBER})\)", str(rows[label]).strip())
        if not match or _integer(match[2]) > _integer(match[1]):
            raise ValueError("TWSE_BREADTH_LIMIT_COUNT")
        return _integer(match[1]), _integer(match[2])

    up, ceiling = counts("上漲(漲停)")
    down, floor = counts("下跌(跌停)")
    flat = _integer(rows["持平"])
    # No trades and no comparable price are separate exchange categories.
    excluded = _integer(rows["未成交"]) + _integer(rows["無比價"])
    if up + down + flat + excluded > len(_table(doc, "每日收盤行情")["data"]):
        raise ValueError("TWSE_BREADTH_EXCEEDS_REPORT")
    return dict(advance=up, decline=down, flat=flat, limit_up=ceiling, limit_down=floor,
                excluded=excluded, date=day, error=None)


def tpex_breadth(doc, day):
    """Count comparable common shares in the validated TPEx dailyQuotes report."""
    quotes = parse_tpex(doc, day)
    counts = dict(advance=0, decline=0, flat=0, excluded=0, date=day, error=None)
    for row in _table(doc, "上櫃股票行情")["data"]:
        code, change = str(row[0]).strip(), str(row[3]).strip()
        # Four-digit 7xxx tickers are real equities. Warrants have longer codes.
        if not re.fullmatch(r"[1-9][0-9]{3}", code):
            continue
        if change in ("---", "--", "除權", "除息", "除權息", "除權除息", "無比價"):
            counts["excluded"] += 1
            continue
        if code not in quotes or not re.fullmatch(rf"[-+]?{_NUMBER}(?:\.[0-9]+)?", change):
            raise ValueError(f"TPEX_BREADTH_CHANGE:{code}")
        delta = float(change.replace(",", ""))
        if not math.isfinite(delta) or abs(delta) > 1e9:
            raise ValueError(f"TPEX_BREADTH_CHANGE:{code}")
        counts["advance" if delta > 0 else "decline" if delta < 0 else "flat"] += 1
    return counts


def publish(path, day, listed, otc, *, index_close=None):
    """Only update the two markets together, with unambiguous symbol ownership."""
    if index_close is not None and (type(index_close) not in (float, int) or not 0 < index_close <= 10**9):
        raise ValueError("Invalid TAIEX close in publication")
    if not listed or not otc or listed.keys() & otc.keys():
        raise ValueError("Incomplete or ambiguous daily market quotes")
    for data, board in ((listed, ".TW"), (otc, ".TWO")):
        for code, bar in data.items():
            if (not _CODE.fullmatch(code) or bar.get("board") != board or
                    not _valid_bar(tuple(bar.get(k) for k in "ohlcv"))):
                raise ValueError(f"Invalid {board} quote in publication")
            if "amount" in bar or "name" in bar:
                if (type(bar.get("amount")) is not int or not 0 < bar["amount"] <= 10**16
                        or not isinstance(bar.get("name"), str) or not bar["name"].strip()):
                    raise ValueError(f"Invalid turnover record for {code}")
    merged = {**listed, **otc}
    rows = [(code, day, q["o"], q["h"], q["l"], q["c"], q["v"]) for code, q in merged.items()]
    with db_session(path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE INDEX IF NOT EXISTS daily_quotes_by_day ON daily_quotes(date)")
        # An upsert alone would silently leave old rows in a corrected report.
        # Do not delete unrecognised local records or certify a mixed set.
        prior = {row[0] for row in db.execute(
            "SELECT code FROM daily_quotes WHERE date=?", (day,)
        ) if _CODE.fullmatch(row[0])}
        omitted = prior - merged.keys()
        if omitted:
            raise ValueError(f"Conflicting existing quotes for {day}: {sorted(omitted)[:5]}")
        db.executemany(
            "INSERT INTO daily_quotes (code, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(code,date) DO UPDATE SET open=excluded.open, high=excluded.high, "
            "low=excluded.low, close=excluded.close, volume=excluded.volume", rows,
        )
        db.execute("""CREATE TABLE IF NOT EXISTS daily_quote_sessions (
            date TEXT PRIMARY KEY, listed_count INTEGER, otc_count INTEGER, volume_unit TEXT,
            observed_at TEXT NOT NULL)""")
        observed = market_now().isoformat(timespec="microseconds")
        db.execute(
            "INSERT OR REPLACE INTO daily_quote_sessions VALUES (?,?,?,?,?)",
            (day, len(listed), len(otc), "shares", observed),
        )
        # The benchmark must belong to this exact MI_INDEX receipt. A
        # replacement with no benchmark invalidates the earlier comparison.
        db.execute("""CREATE TABLE IF NOT EXISTS daily_quote_benchmarks (
            date TEXT PRIMARY KEY, taiex REAL NOT NULL, observed_at TEXT NOT NULL)""")
        db.execute("DELETE FROM daily_quote_benchmarks WHERE date=?", (day,))
        if index_close is not None:
            db.execute("INSERT INTO daily_quote_benchmarks VALUES (?,?,?)", (day, index_close, observed))
        # Keep the original seven-column OHLCV schema readable by legacy
        # clients. Bind supplementary fields to the same receipt and values.
        db.execute("""CREATE TABLE IF NOT EXISTS daily_quote_details (
            date TEXT NOT NULL, code TEXT NOT NULL, board TEXT NOT NULL, name TEXT NOT NULL,
            amount INTEGER NOT NULL, close REAL NOT NULL, volume INTEGER NOT NULL,
            observed_at TEXT NOT NULL, open REAL, high REAL, low REAL, PRIMARY KEY(date,code))""")
        # Legacy receipts certify close and shares alone. Leave old range
        # fields null until that session is imported from both exchanges.
        columns = {row[1] for row in db.execute("PRAGMA table_info(daily_quote_details)")}
        if "open" not in columns:
            db.execute("ALTER TABLE daily_quote_details ADD COLUMN open REAL")
        if "high" not in columns:
            db.execute("ALTER TABLE daily_quote_details ADD COLUMN high REAL")
        if "low" not in columns:
            db.execute("ALTER TABLE daily_quote_details ADD COLUMN low REAL")
        db.execute("DELETE FROM daily_quote_details WHERE date=?", (day,))
        db.executemany(
            """INSERT INTO daily_quote_details
               (date, code, board, name, amount, close, volume, observed_at, open, high, low)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            ((day, code, q["board"], q["name"], q["amount"], q["c"], q["v"], observed, q["o"], q["h"], q["l"])
             for code, q in merged.items() if "amount" in q),
        )
    return merged


def _valid_bar(values):
    if len(values) != 5 or any(type(v) not in (int, float) or not 0 < v <= 10**16 for v in values):
        return False
    o, high, low, c, amount = values
    return low <= min(o, c) <= max(o, c) <= high <= 10**9 and int(amount) == amount


def merge_cache(cache, day, quote):
    """Apply one verified raw bar without populating any other date.

    A backfill may replace a supplied day, or fill an interior hole. It may
    extend the series by one session. Reject inconsistent arrays, ambiguous
    adjustments and gaps at the end instead of truncating or inventing bars.
    """
    from bisect import bisect_left
    from core.trading_calendar import next_trading_day

    keys = ("o", "h", "l", "c", "v")
    if (not isinstance(cache, dict) or not isinstance(cache.get("dates"), list)
            or not cache["dates"]):
        raise ValueError("INVALID_CACHE")
    dates = cache["dates"]
    for field, seq in cache.items():
        if field not in keys + ("dates",) and isinstance(seq, list):
            raise ValueError("UNSUPPORTED_SERIES")
    if (cache.get("adj_factor") not in (None, 1.0) or cache.get("adjusted", False)
            or cache.get("price_basis", "raw") != "raw"
            or cache.get("volume_basis", "exchange") != "exchange"
            or cache.get("volume_unit", "shares") != "shares"):
        raise ValueError("UNSUPPORTED_BASIS")
    if (not all(isinstance(cache.get(k), list) and len(cache[k]) == len(dates) for k in keys)
            or not all(isinstance(raw, str) for raw in dates)):
        raise ValueError("MISALIGNED_BARS")
    try:
        parsed = [date.fromisoformat(raw) for raw in dates]
    except ValueError as exc:
        raise ValueError("INVALID_DATE") from exc
    if ([d.isoformat() for d in parsed] != dates or any(a >= b for a, b in zip(dates, dates[1:]))):
        raise ValueError("UNORDERED_DATES")
    when = date.fromisoformat(day)
    if when.isoformat() != day or not is_trading_day(when):
        raise ValueError("INVALID_DATE")
    index = bisect_left(dates, day)
    insert = index == len(dates) or dates[index] != day
    if insert and ((index == len(dates) and next_trading_day(parsed[-1]) != when)
                   or (index == 0 and next_trading_day(when) != parsed[0])):
        raise ValueError("NON_ADJACENT_DATE")
    if not _valid_bar(tuple(quote.get(k) for k in keys)):
        raise ValueError("INVALID_QUOTE")
    updated = {**cache, "dates": dates.copy(), "volume_unit": "shares", "volume_basis": "exchange"}
    if insert:
        updated["dates"].insert(index, day)
    for key in keys:
        updated[key] = cache[key].copy()
        if insert:
            updated[key].insert(index, quote[key])
        else:
            updated[key][index] = quote[key]
    if not all(_valid_bar(values) for values in zip(*(updated[k] for k in keys))):
        raise ValueError("INVALID_HISTORICAL_BAR")
    if "n" in updated:
        updated["n"] = len(updated["dates"])
    return updated


def session_quotes(code, *, database=None, limit=500):
    """Read only rows certified by the joint TWSE and TPEx daily import.

    The legacy table lacks a venue field. Use this for unqualified report
    observations only. Never resolve an exchange suffix or paper ticket here.
    """
    from pathlib import Path
    import sqlite3

    from core.paths import DATA_DIR
    from core.revenue_history import report_date
    from core.trading_constants import is_foreign_currency_etf

    # Preserve the exchange totals in the database, but never let foreign
    # quotations enter an unlabelled TWD price series.
    if (is_foreign_currency_etf(code) or not isinstance(code, str) or not re.fullmatch(r"[0-9]{4,6}[A-Z]?", code)
            or type(limit) is not int or not 1 <= limit <= 500):
        return []
    path = Path(database) if database is not None else DATA_DIR / "institutional.db"
    if not path.is_file():
        return []
    try:
        cutoff = report_date(path.parent, quote_day())
        with db_session(path, readonly=True) as db:
            rows = db.execute(
                """SELECT q.date,q.open,q.high,q.low,q.close,q.volume
                   FROM daily_quotes AS q JOIN daily_quote_sessions AS s ON s.date=q.date
                   WHERE q.code=? AND q.date<=? AND s.volume_unit='shares'
                     AND s.listed_count>0 AND s.otc_count>0
                   ORDER BY q.date DESC LIMIT ?""", (code, cutoff, limit + 1)
            ).fetchall()
        seen = set()
        observations = []
        for day, *bar in rows:
            stamp = date.fromisoformat(day)
            if (day in seen or stamp.isoformat() != day or not is_trading_day(stamp)
                    or not has_calendar_coverage(stamp) or not _valid_bar(bar)):
                return []
            seen.add(day)
            if len(observations) < limit:
                observations.append((day, *bar))
        return observations[::-1]
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
        return []


def continuous_tail(rows):
    """Stop at any missing trading session, including suspensions."""
    if not rows:
        return []
    start = len(rows) - 1
    while start > 0:
        current = date.fromisoformat(rows[start][0])
        if previous_trading_day(current).isoformat() != rows[start - 1][0]:
            break
        start -= 1
    return rows[start:]

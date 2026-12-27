"""TAIFEX TX delivery months and settlement prices for dated, read-only comparison."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3

from core import paths, taifex_public as public
from core.db_helper import db_session
from core.market_time import market_now
from core.taifex_public import TaifexSourceError

REFERENCE = Path(__file__).resolve().parents[1] / "examples" / "tx_session_reference.json"
REFERENCE_DIGEST = "8515cd3c2156139273c14f0c87b0ea62f4bf668f808dd596eb5b942a3cd71ecc"
DB_PATH = paths.DATA_DIR / "institutional.db"
FIELDS = ("Date", "Contract", "ContractMonth(Week)", "TradingSession", "Open", "High", "Low",
          "Last", "Volume", "SettlementPrice", "OpenInterest", "TradingHalt")


def _months(day: str):
    """Three consecutive delivery months then the next three calendar quarters."""
    year, month = int(day[:4]), int(day[5:7])
    offset = year * 12 + month - 1
    months = {}
    for index in range(offset, offset + 16):
        y, m = divmod(index, 12)
        if len(months) >= 3 and (m + 1) % 3:
            continue
        code = f"{y:04d}{m + 1:02d}"
        expiry = public.contract_expiry(code).isoformat()
        if expiry >= day:
            months[code] = expiry
        if len(months) == 6:
            return months
    raise TaifexSourceError("TX_DELIVERY_CALENDAR_UNAVAILABLE")


def _price(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,2})?", value)
            or float(value) <= 0):
        raise TaifexSourceError("TX_INVALID_PRICE")
    return float(value)


def _session(row):
    volume = public.count(row.get("Volume"))
    if row.get("TradingHalt") != "":
        raise TaifexSourceError("TX_HALT_OR_UNKNOWN")
    prices = [row.get(k) for k in ("Open", "High", "Low", "Last")]
    if not volume:
        if prices != ["-"] * 4:
            raise TaifexSourceError("TX_TRADE_WITHOUT_VOLUME")
        return None, volume
    first, last = _price(prices[0]), _price(prices[3])
    if prices[1:3] == ["-", "-"]:
        # A spread leg can show a last price but no outright range.
        return None, volume
    high, low = _price(prices[1]), _price(prices[2])
    if not (low <= first <= high and low <= last <= high):
        raise TaifexSourceError("TX_INCONSISTENT_RANGE")
    return last, volume


def _outrights(rows):
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            raise TaifexSourceError("TX_MALFORMED_ROW")
        if row.get("Contract") != "TX":
            continue
        code = row.get("ContractMonth(Week)")
        if isinstance(code, str) and re.fullmatch(r"[0-9]{6}/[0-9]{6}", code):
            continue
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
            raise TaifexSourceError("TX_INVALID_DELIVERY_MONTH")
        selected.append({k: row.get(k) for k in FIELDS})
    return selected


def parse(rows, day: str):
    day = public.session_date(day)
    expected = _months(day)
    regular, overnight = {}, {}
    for row in _outrights(rows):
        if public.session_date(row["Date"]) != day:
            raise TaifexSourceError("TX_SESSION_MISMATCH")
        code = row["ContractMonth(Week)"]
        if code not in expected:
            raise TaifexSourceError("TX_UNEXPECTED_DELIVERY_MONTH")
        last, volume = _session(row)
        if row["TradingSession"] == "一般":
            if code in regular:
                raise TaifexSourceError("TX_DUPLICATE_REGULAR")
            regular[code] = {
                "month": code, "expiry": expected[code], "last": last, "volume": volume,
                "settlement": _price(row["SettlementPrice"]), "open_interest": public.count(row["OpenInterest"]),
            }
        elif row["TradingSession"] == "盤後":
            if (code in overnight or row["SettlementPrice"] not in ("NULL", "-")
                    or row["OpenInterest"] != "-"):
                raise TaifexSourceError("TX_INVALID_NIGHT")
            overnight[code] = (last, volume)
        else:
            raise TaifexSourceError("TX_UNKNOWN_SESSION")
    if regular.keys() != expected.keys() or not any(r["volume"] for r in regular.values()):
        raise TaifexSourceError("TX_INCOMPLETE_REPORT")
    result = []
    for code in expected:
        night_last, night_volume = overnight.get(code, (None, None))
        result.append({**regular[code], "night_last": night_last, "night_volume": night_volume})
    return result


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def sync(target=None, *, db_path=DB_PATH):
    now = market_now()
    day = public.settled_date(target, now=now)
    if day != public.settled_date(now=now):
        raise TaifexSourceError("TX_LATEST_SESSION_ONLY")
    rows = _outrights(public.read_report("futures"))
    contracts = parse(rows, day)
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with db_session(str(db_path)) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS taifex_tx_reports (
                    trade_date TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, digest TEXT NOT NULL,
                    observations TEXT NOT NULL)""")
        con.execute("INSERT OR REPLACE INTO taifex_tx_reports VALUES (?,?,?,?)",
                    (day, now.isoformat(timespec="seconds"), _digest(rows), json.dumps(rows)))
    return {"date": day, "contracts": contracts}


def _example():
    data = json.loads(REFERENCE.read_bytes())
    if _digest(data) != REFERENCE_DIGEST:
        raise TaifexSourceError("TX_INVALID_REFERENCE")
    day = date.fromisoformat(data["date"])
    labels = f"{day.year - 1911}/{day.month:02d}/{day.day:02d}"
    price, activity = data["price"]["row"], data["activity"]["row"]
    if price[0] != labels or activity[0] != labels or price[4] != activity[4]:
        raise TaifexSourceError("TX_INDEX_MISMATCH")
    rows = [dict(zip(data["fields"], row, strict=True)) for row in data["contracts"]]
    return data["date"], rows, _price(price[4].replace(",", ""))


def _read(path):
    if not Path(path).is_file():
        return None
    with db_session(str(path), readonly=True) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='taifex_tx_reports'"
        ).fetchone():
            return None
        row = con.execute(
            """SELECT trade_date, digest, observations FROM taifex_tx_reports WHERE trade_date<=?
               ORDER BY trade_date DESC LIMIT 1""", (public.settled_date(),)
        ).fetchone()
    if not row:
        return None
    day, digest, raw = row
    rows = json.loads(raw)
    if not isinstance(rows, list) or _digest(rows) != digest:
        raise TaifexSourceError("TX_INVALID_REPORT")
    return day, rows


def _local_spot(day):
    from core.data_provider import DataProvider

    series = DataProvider.get_cached_close_series("TWII", days=250)
    if series and day in series[0]:
        price = series[1][series[0].index(day)]
        if type(price) in (int, float) and math.isfinite(price) and price > 1000:
            return price
    return None


def curve(db_path=DB_PATH):
    """Do not mix scenario quotes, different sessions or later spot observations into this report."""
    try:
        if paths.FROZEN_DEMO:
            day, rows, spot = _example()
        else:
            report = _read(db_path)
            if not report:
                return {"status": "DATA_UNAVAILABLE", "reason": "TX_REPORT_MISSING"}
            day, rows = report
            spot = _local_spot(day)
        contracts = parse(rows, day)
        for row in contracts:
            row["basis"] = round(row["settlement"] - spot, 2) if spot is not None else None
        return {"status": "OK", "source": "TAIFEX_SNAPSHOT" if paths.FROZEN_DEMO else "TAIFEX_OPENAPI",
                "trade_date": day, "spot": spot, "basis_type": "SETTLEMENT_MINUS_TAIEX_CLOSE",
                "contracts": contracts}
    except (OSError, ValueError, KeyError, TypeError, IndexError, TaifexSourceError, sqlite3.Error):
        return {"status": "DATA_UNAVAILABLE", "reason": "TX_INVALID_REPORT"}

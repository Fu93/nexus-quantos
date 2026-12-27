"""TAIFEX daily reports. Volume is a flow. Open interest is a single closing balance."""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
import re
import urllib.request

from core.data_router import _offline
from core.market_time import market_now
from core.trading_calendar import has_calendar_coverage, is_trading_day, next_trading_day, previous_trading_day

REPORTS = {
    "ratio": "PutCallRatio",
    "positions": "MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate",
    "options": "DailyMarketReportOpt",
    "futures": "DailyMarketReportFut",
}


class TaifexSourceError(RuntimeError):
    """An official report is unavailable or cannot be reconciled."""


def read_report(name: str):
    if _offline():
        raise TaifexSourceError("OFFLINE_MARKET_DATA")
    url = "https://openapi.taifex.com.tw/v1/" + REPORTS[name]
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "NexusQuantOS/2.2 public market research"})
        with urllib.request.urlopen(request, timeout=15) as response:
            rows = json.load(response)
    except (OSError, ValueError, TypeError) as exc:
        raise TaifexSourceError(f"TAIFEX_{name.upper()}_UNAVAILABLE:{type(exc).__name__}") from exc
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise TaifexSourceError(f"TAIFEX_{name.upper()}_EMPTY")
    return rows


def session_date(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}|\d{4}/\d{2}/\d{2}", value):
        raise TaifexSourceError("TAIFEX_DATE_MISSING")
    try:
        day = date.fromisoformat(value.replace("/", "-"))
    except ValueError as exc:
        raise TaifexSourceError("TAIFEX_INVALID_DATE") from exc
    if not has_calendar_coverage(day) or not is_trading_day(day):
        raise TaifexSourceError(f"TAIFEX_NOT_VERIFIED_SESSION:{day}")
    return day.isoformat()


def settled_date(value=None, *, now=None) -> str:
    """Allow for the evening publication delay. Never choose a future session."""
    now = now or market_now()
    today = now.date()
    latest = session_date((today if now.hour >= 15 and is_trading_day(today)
                           else previous_trading_day(today)).isoformat())
    if value is None:
        return latest
    day = session_date(value)
    if day > latest:
        raise TaifexSourceError(f"TAIFEX_NOT_SETTLED:{day}")
    return day


def contract_expiry(code: str) -> date:
    """TAIFEX TX and TXO specifications. Weekly Wed/Fri, monthly third Wed, next open session on holidays."""
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}(?:W[1245]|F[12345])?", code):
        raise TaifexSourceError("TAIFEX_INVALID_CONTRACT")
    try:
        first = date(int(code[:4]), int(code[4:6]), 1)
        week = int(code[7]) if len(code) == 8 else 3
        weekday = 4 if code[6:7] == "F" else 2
        day = first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (week - 1))
    except (ValueError, OverflowError) as exc:
        raise TaifexSourceError("TAIFEX_INVALID_CONTRACT") from exc
    if day.month != first.month or not has_calendar_coverage(day):
        raise TaifexSourceError("TAIFEX_UNKNOWN_EXPIRY")
    if not is_trading_day(day):
        day = next_trading_day(day)
        if not has_calendar_coverage(day) or not is_trading_day(day):
            raise TaifexSourceError("TAIFEX_UNKNOWN_EXPIRY")
    return day


def count(value, *, signed=False) -> int:
    """An explicit zero is valid. A dash or a truncated decimal is not."""
    raw = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)", raw) or len(raw) > 18:
        raise TaifexSourceError("TAIFEX_INVALID_CONTRACT_COUNT")
    number = int(raw.replace(",", ""))
    if not -10**12 < number < 10**12 or number < 0 and not signed:
        raise TaifexSourceError("TAIFEX_CONTRACT_COUNT_OUT_OF_RANGE")
    return number


def ratio_matches(puts, calls, ratio):
    return (type(puts) is int and type(calls) is int and type(ratio) in (float, int)
            and 0 < puts < 10**12 and 0 < calls < 10**12 and ratio > 0
            and abs(ratio - 100 * puts / calls) <= 0.00500001)


def _percentage(value):
    raw = str(value).strip().removesuffix("%")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
        raise TaifexSourceError("TAIFEX_INVALID_RATIO")
    return float(raw)


def chain_digest(rows) -> str:
    """Seal the exact TXO inputs used by both the OI and volatility views, in contract order."""
    ordered = sorted(rows, key=lambda r: (r[1], r[3], r[4]))
    return hashlib.sha256(json.dumps(ordered, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def put_call(rows):
    """Validate each ratio against the corresponding put and call counts."""
    reports = {}
    for row in rows:
        day = session_date(row.get("Date"))
        if day in reports:
            raise TaifexSourceError("TAIFEX_DUPLICATE_RATIO_DATE")
        puts, calls = count(row.get("PutOI")), count(row.get("CallOI"))
        pvol, cvol = count(row.get("PutVolume")), count(row.get("CallVolume"))
        ratio = _percentage(row.get("PutCallOIRatio%"))
        flow = _percentage(row.get("PutCallVolumeRatio%"))
        if not ratio_matches(puts, calls, ratio) or not ratio_matches(pvol, cvol, flow):
            raise TaifexSourceError(f"TAIFEX_RATIO_MISMATCH:{day}")
        reports[day] = {
            "date": day, "put_oi": puts, "call_oi": calls, "pc_ratio": ratio,
            "put_volume": pvol, "call_volume": cvol, "volume_ratio": flow,
        }
    return reports


def positions(rows):
    """Preserve reported TX identity, net contracts traded and closing net OI."""
    reports = {}
    names = {"自營商": "dealer", "投信": "itrust", "外資": "foreign", "外資及陸資": "foreign"}
    for row in rows:
        code = str(row.get("ContractCode", "")).strip()
        person = names.get(str(row.get("Item", "")).strip())
        if code not in ("臺股期貨", "台股期貨", "小型臺指期貨") or not person:
            continue
        mini = code == "小型臺指期貨"
        if mini and person != "foreign":
            continue
        day = session_date(row.get("Date"))
        record = reports.setdefault(day, {})
        key = "foreign_mtx_net_oi" if mini else f"{person}_tx_net_oi"
        if key in record:
            raise TaifexSourceError(f"TAIFEX_DUPLICATE_POSITION:{day}:{key}")
        for series in ("TradingVolume", "OpenInterest"):
            long = count(row.get(f"{series}(Long)"))
            short = count(row.get(f"{series}(Short)"))
            net = count(row.get(f"{series}(Net)"), signed=True)
            if long - short != net:
                raise TaifexSourceError(f"TAIFEX_{series.upper()}_MISMATCH:{day}:{key}")
            if series == "OpenInterest":
                record[key] = net
                if key == "foreign_tx_net_oi":
                    record["foreign_tx_long_oi"], record["foreign_tx_short_oi"] = long, short
            elif key == "foreign_tx_net_oi":
                # Compatibility key. This is net contracts traded, never a
                # difference between two days' open-interest snapshots.
                record["foreign_tx_daily_diff"] = net
    return reports

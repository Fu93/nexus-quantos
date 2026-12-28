"""Compare every calendar date to TWSE's monthly market-activity reports.

Example: python -m scripts.verify_exchange_calendar ../twse-months --start 2014-01-01
         --through 2026-12-24 [--fetch]

Fetch is opt-in. Verification never edits the calendar, even on disagreement.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.request import Request, urlopen

from core.market_time import market_today
from core.trading_calendar import is_trading_day

URL = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
FIELDS = ["日期", "成交股數", "成交金額", "成交筆數", "發行量加權股價指數", "漲跌點數"]


def session_dates(doc, month):
    """Reject the wrong month, repeated rows, and non-trading placeholders."""
    if (not isinstance(doc, dict) or doc.get("stat") != "OK" or doc.get("fields") != FIELDS
            or doc.get("date") != month + "01" or not isinstance(doc.get("data"), list)
            or not doc["data"]):
        raise ValueError(f"Missing or unexpected FMTQIK data for {month}")
    dates = []
    for row in doc["data"]:
        if not isinstance(row, list) or len(row) != len(FIELDS):
            raise ValueError("Invalid market activity row")
        match = re.fullmatch(r"([0-9]{2,3})/([0-9]{2})/([0-9]{2})", str(row[0]))
        if not match:
            raise ValueError("Invalid TWSE session")
        y, m, d = map(int, match.groups())
        session = date(y + 1911, m, d)
        if session.strftime("%Y%m") != month or (dates and session <= dates[-1]):
            raise ValueError("Unordered or out-of-period FMTQIK record")
        for value in row[1:4]:
            if not re.fullmatch(r"[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+", str(value)):
                raise ValueError(f"Invalid market turnover on {session}")
        dates.append(session)
    return dates


def _load(cache: Path, month: str, fetch: bool):
    target = cache / f"fmtqik_{month}.json"
    if target.is_file():
        body = target.read_bytes()
    elif not fetch:
        raise FileNotFoundError(f"Missing {target}. Use --fetch to download the public report.")
    else:
        if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
            raise OSError("Offline mode forbids calendar downloads")
        url = f"{URL}?date={month}01&response=json"
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as response:
            body = response.read(512 * 1024)
        session_dates(json.loads(body), month)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(body)
        time.sleep(3)
    return session_dates(json.loads(body), month)


def audit(cache, start, through, *, fetch=False):
    if start > through or through >= market_today():
        raise ValueError("Use a completed historical period ending before today in Taiwan")
    clock, actual = set(), set()
    day = start
    months = set()
    while day <= through:
        months.add(day.strftime("%Y%m"))
        if is_trading_day(day):
            clock.add(day)
        day += timedelta(days=1)
    for month in sorted(months):
        actual.update(day for day in _load(Path(cache), month, fetch) if start <= day <= through)
    dates = [d.isoformat() for d in sorted(actual)]
    return {
        "start": start.isoformat(), "through": through.isoformat(), "months": len(months),
        "sessions": len(actual), "dates_sha256": hashlib.sha256("\n".join(dates).encode()).hexdigest(),
        "missing_sessions": sorted(d.isoformat() for d in actual - clock),
        "unconfirmed_sessions": sorted(d.isoformat() for d in clock - actual),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--fetch", action="store_true", help="Download uncached public TWSE reports")
    args = parser.parse_args(argv)
    try:
        report = audit(args.cache, args.start, args.through, fetch=args.fetch)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
    return int(bool(report["missing_sessions"] or report["unconfirmed_sessions"]))


if __name__ == "__main__":
    raise SystemExit(main())

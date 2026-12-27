"""Monthly T21 income statements from MOPS, covering both TWSE and TPEx.

The download is the CSV offered by the T21 web report (including foreign
issuers). Production dates refer to exports and do not identify the original
filing vintage. The statutory cutoff filters periods, not later revisions.
"""
from __future__ import annotations

import csv
from datetime import date
from io import StringIO
import math
import os
import re
import time
import urllib.parse
import urllib.request

from core.market_time import market_today
from core.pit_engine import PointInTimeCalendar
from core.revenue_history import prior_month

URL = "https://mopsov.twse.com.tw/server-java/FileDownLoad"
BOARDS = {"sii": "上市", "otc": "上櫃"}
FIELDS = (
    "出表日期", "資料年月", "公司代號", "公司名稱", "產業別",
    "營業收入-當月營收", "營業收入-上月營收", "營業收入-去年當月營收",
    "營業收入-上月比較增減(%)", "營業收入-去年同月增減(%)",
    "累計營業收入-當月累計營收", "累計營業收入-去年累計營收", "累計營業收入-前期比較增減(%)", "備註",
)
MAX_BYTES = 4_000_000
MAX_MONTHS = 24
# The recent complete market reports each cover more than 800 issuers.
# Refuse a page, a subtotal or a short prefix even if it ends with a newline.
MIN_ISSUERS = 500


def _growth(current, base, reported):
    if not base and not reported:
        return None
    if not base or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", reported):
        raise ValueError("MOPS_INVALID_GROWTH")
    value = float(reported)
    # MOPS uses an absolute denominator for a negative comparison period.
    if not math.isclose(value, 100 * (current - base) / abs(base), rel_tol=1e-9, abs_tol=.005):
        raise ValueError("MOPS_GROWTH_MISMATCH")
    return value


def parse_report(payload: bytes, period: str):
    """Require every row to use the requested month, scale and growth fields."""
    if not payload or len(payload) > MAX_BYTES or not payload.endswith(b"\n"):
        raise ValueError("MOPS_INCOMPLETE_FILE")
    records = csv.reader(StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(next(records, [])) != FIELDS:
        raise ValueError("MOPS_UNEXPECTED_HEADER")
    entries = {}
    for fields in records:
        if len(fields) != len(FIELDS):
            raise ValueError("MOPS_MISSING_FIELDS")
        export, label, code, name = fields[:4]
        ym = re.fullmatch(r"([0-9]{3})/(0?[1-9]|1[0-2])", label)
        if not ym or f"{1911 + int(ym[1])}-{int(ym[2]):02d}" != period:
            raise ValueError("MOPS_PERIOD_MISMATCH")
        stamp = re.fullmatch(r"([0-9]{3})/([0-9]{1,2})/([0-9]{1,2})", export)
        if not stamp or date(1911 + int(stamp[1]), int(stamp[2]), int(stamp[3])).strftime("%Y-%m") <= period:
            raise ValueError("MOPS_INVALID_EXPORT_DATE")
        if not re.fullmatch(r"[0-9]{4,6}", code) or code in entries or not name.strip():
            raise ValueError("MOPS_INVALID_ISSUER")
        if not all(re.fullmatch(r"-?[0-9]{1,15}", x) for x in fields[5:8]):
            raise ValueError("MOPS_INVALID_THOUSANDS")
        current, previous, annual = map(int, fields[5:8])
        entries[code] = {
            "code": code, "name": name.strip(), "industry": fields[4].strip(),
            "exported": date(1911 + int(stamp[1]), int(stamp[2]), int(stamp[3])).isoformat(),
            "ym": period, "revenue": current / 1000.,
            "mom": _growth(current, previous, fields[8]),
            "yoy": _growth(current, annual, fields[9]),
        }
    if len(entries) < MIN_ISSUERS:
        raise ValueError("MOPS_SHORT_REPORT")
    return entries


def _fetch(board, period):
    year, month = map(int, period.split("-"))
    form = urllib.parse.urlencode({
        "step": "9", "functionName": "show_file2", "filePath": f"/t21/{board}/",
        "fileName": f"t21sc03_{year - 1911}_{month}.csv",
    })
    request = urllib.request.Request(URL, data=form.encode("ascii"),
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(request, timeout=35) as response:
        if response.status != 200:
            raise ValueError("MOPS_DOWNLOAD_FAILED")
        return response.read(MAX_BYTES + 1)


def fetch_months(through, months, *, progress=None):
    """Validate all requested months before handing any rows to the writer."""
    if os.environ.get("QUANTOS_OFFLINE") == "1" or os.environ.get("QUANTOS_FROZEN_DEMO") == "1":
        raise ValueError("MOPS_OFFLINE")
    if type(months) is not int or not 1 <= months <= MAX_MONTHS:
        raise ValueError("MOPS_INVALID_MONTH_COUNT")
    end = date.fromisoformat(through)
    if end > market_today() or end.isoformat() != through:
        raise ValueError("MOPS_INVALID_CUTOFF")
    latest = PointInTimeCalendar.get_available_revenue_month(through)
    rows = []
    counts = dict.fromkeys(BOARDS, 0)
    for offset in range(months):
        period = prior_month(latest, offset)
        seen = set()
        for board, name in BOARDS.items():
            if rows:
                time.sleep(2.5)
            if progress:
                progress(f"  公開資訊觀測站 · {period} {name}")
            try:
                report = parse_report(_fetch(board, period), period)
            except (csv.Error, OSError, ValueError) as exc:
                raise ValueError(f"月報未通過核對 · {period} {name} · {exc}") from exc
            if seen.intersection(report):
                raise ValueError(f"重複的跨市場公司代號 · {period}")
            seen.update(report)
            rows.extend({**item, "board": ".TW" if board == "sii" else ".TWO"} for item in report.values())
            counts[board] += len(report)
    return rows, counts["sii"], counts["otc"]

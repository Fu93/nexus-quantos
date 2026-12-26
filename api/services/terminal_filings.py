"""Material announcements. Publication dates, feed dates and read times are distinct."""
from __future__ import annotations

from datetime import date, datetime
import json
import logging
import re
from threading import Lock
import time
from urllib.request import Request, urlopen

from core.market_time import market_now

logger = logging.getLogger(__name__)
FEEDS = {
    "TWSE": "https://openapi.twse.com.tw/v1/opendata/t187ap04_L",
    "TPEx": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O",
}
_CACHE: dict[str, tuple[float, str, list[dict]]] = {}
_LOCK = Lock()


def _day(raw: str) -> str:
    digits = re.sub(r"[/.-]", "", raw)
    if not digits:
        return ""
    if len(digits) not in (7, 8) or not digits.isdigit():
        raise ValueError("Invalid filing date")
    year = int(digits[:-4]) + (1911 if len(digits) == 7 else 0)
    return date(year, int(digits[-4:-2]), int(digits[-2:])).isoformat()


def _time(raw: str) -> str:
    digits = raw.replace(":", "")
    if not digits:
        return ""
    if len(digits) > 6 or not digits.isdigit():
        raise ValueError("Invalid filing time")
    return datetime.strptime(digits.zfill(6), "%H%M%S").strftime("%H:%M:%S")


def _category(subject: str) -> str:
    """Subject filters, separate from any exchange risk or urgency classification."""
    if "董事會" in subject:
        return "董事會決議"
    if "營收" in subject:
        return "營收公告"
    if "處置" in subject or "管制" in subject:
        return "處置管制"
    return "重大訊息"


def _item(raw: dict, market: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Invalid filing")
    row = {k.strip(): str(v).strip() for k, v in raw.items() if v is not None}
    code = row.get("公司代號") or row.get("SecuritiesCompanyCode") or row.get("Code")
    title = row.get("主旨") or row.get("Subject") or row.get("Title")
    if not code or not title:
        raise ValueError("Missing filing issuer or subject")
    return {
        "code": code,
        "name": row.get("公司名稱") or row.get("CompanyName") or row.get("Name") or "",
        "title": title, "category": _category(title),
        # TPEx Date refers to the export, often one day after 發言日期.
        "date": _day(row.get("發言日期") or row.get("SpeechDate") or ""),
        "time": _time(row.get("發言時間") or row.get("Time") or ""),
        "report_date": _day(row.get("出表日期") or row.get("Date") or ""),
        "content": row.get("說明") or row.get("內容") or row.get("Content") or "",
        "market": market,
    }


def _feed(market: str) -> tuple[str, list[dict]]:
    # Avoid duplicate reads for several open terminal tabs. Do not reuse expired
    # filings on outage, or label the previous response with a fresh timestamp.
    with _LOCK:
        cached = _CACHE.get(market)
        if cached and time.monotonic() - cached[0] < 180:
            return cached[1], cached[2]
        req = Request(FEEDS[market], headers={"User-Agent": "Nexus-QuantOS"})
        with urlopen(req, timeout=5) as stream:
            rows = json.loads(stream.read().decode("utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError("Unexpected MOPS payload")
        items = [_item(row, market) for row in rows]
        read_at = market_now().isoformat(timespec="seconds")
        _CACHE[market] = time.monotonic(), read_at, items
        return read_at, items


def announcements(code: str, limit: int, *, frozen: bool) -> dict:
    reports, sources, missing = [], {}, []
    if not frozen:
        for market in FEEDS:
            try:
                stamp, rows = _feed(market)
            except (OSError, ValueError, UnicodeError) as exc:
                missing.append(market)
                logger.warning("MOPS %s unavailable (%s)", market, type(exc).__name__)
            else:
                sources[market] = stamp
                reports.extend(row for row in rows if not code or row["code"] == code)
    reports.sort(key=lambda row: (row["date"], row["time"]), reverse=True)
    if frozen:
        status = "not_in_snapshot"
    elif not sources:
        status = "unavailable"
    elif missing:
        status = "partial"
    elif reports:
        status = "success"
    else:
        status = "not_found" if code else "empty"
    return {
        "status": status, "code": code or "ALL",
        "total": len(reports), "items": reports[:limit],
        "source": "TWSE_TPEX_MOPS_OPENAPI", "as_of": min(sources.values(), default=None),
        "fetched_at": sources, "missing_markets": missing,
    }

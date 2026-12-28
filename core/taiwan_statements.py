"""Read-only MOPS quarterly statements, accumulated flows and monthly revenue.

Exchange publication time is not a point-in-time backtest input. Keep retrieved
company reports separate from both the demo and trading databases.
"""

from __future__ import annotations

import gzip
import json
import re
import time
from datetime import date, datetime
from functools import lru_cache
from html.parser import HTMLParser

import requests

from core.market_time import market_now
from core.taiwan_board import BAD_REPORT, download, frozen, offline, root, save

BOARDS = {"TSE": ("sii", "上市"), "OTC": ("otc", "上櫃"), "ESB": ("rotc", "興櫃")}
FORMS = {"income": "04", "balance": "05", "cash": "20"}
MOPS = "https://mopsov.twse.com.tw/mops/web/ajax_t163sb"
REGISTER = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R"
MONTHLY = {
    "PUB": "https://openapi.twse.com.tw/v1/opendata/t187ap05_P",
    "TSE": "https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
    "OTC": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
    "ESB": "https://www.tpex.org.tw/openapi/v1/t187ap05_R",
}


def url(venue, period, form):
    return (
        MOPS + FORMS[form] + "?encodeURIComponent=1&step=1&firstin=1&off=1"
        f"&TYPEK={BOARDS[venue][0]}&year={int(period[:4]) - 1911}&season=0{period[-1]}"
    )


def periods(today, count=8):
    """Start with the last completed calendar quarter. Filing delays remain visible."""
    year = today.year
    month = today.month
    q = (month - 1) // 3
    if not q:
        year, q = year - 1, 4
    for i in range(count):
        y, index = divmod(year * 4 + q - 1 - i, 4)
        yield f"{y}Q{index + 1}"


class _Report(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.cells = None
        self.text = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.kind = dict(attrs).get("class")
            self.cells = [] if self.kind in ("tblHead", "odd", "even") else None
        elif tag in ("td", "th") and self.cells is not None:
            self.text = ""

    def handle_data(self, data):
        if self.text is not None:
            self.text += data

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.text is not None:
            self.cells.append(self.text.strip())
            self.text = None
        if tag == "tr" and self.cells is not None:
            self.rows.append((self.kind, self.cells))
            self.cells = None


def _number(raw):
    if raw in ("", "--", "-", "不適用"):
        return None
    if not re.fullmatch(r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", raw):
        raise ValueError("BAD_FINANCIAL_NUMBER")
    raw = raw.replace(",", "")
    n = float(raw) if "." in raw else int(raw)
    if not abs(n) < 1e16:
        raise ValueError("OUT_OF_RANGE")
    return n


def _check(form, fields):
    if form == "balance":
        a, debt, equity = [
            fields.get(name + "總計", fields.get(name + "總額")) for name in ("資產", "負債", "權益")
        ]
        if a is None or debt is None or equity is None or a <= 0 or a != debt + equity:
            raise ValueError("UNBALANCED")
    elif form == "income":
        if not any(k.startswith("基本每股盈餘") for k in fields):
            raise ValueError("NO_EPS_COLUMN")
    elif form == "cash":
        opening, net, closing = (
            fields[k]
            for k in (
                "期初現金及約當現金餘額",
                "本期現金及約當現金增加（減少）數",
                "期末現金及約當現金餘額",
            )
        )
        if None in (opening, net, closing) or opening + net != closing:
            raise ValueError("CASH_MISMATCH")
    else:
        raise ValueError("NO_FORM")


def parse_report(text, venue, period, form):
    title = BOARDS[venue][1] + "公司" + ("第一季", "第二季", "第三季", "第四季")[int(period[-1]) - 1]
    if "<h2>" + title not in text or "單位：新台幣仟元" not in text:
        raise ValueError("WRONG_REPORT")
    parser = _Report()
    parser.feed(text)
    parser.close()
    names = []
    rows = {}
    rejected = {}
    for kind, cells in parser.rows:
        if kind == "tblHead":
            if cells[:2] != ["公司代號", "公司名稱"] or len(set(cells)) != len(cells):
                raise ValueError("BAD_HEADER")
            names = cells[2:]
            continue
        code, name, *values = cells
        if not re.fullmatch("[0-9]{4}", code) or not name or code in rows or code in rejected:
            raise ValueError("AMBIGUOUS_ISSUER")
        try:
            numbers = {k: _number(v) for k, v in zip(names, values, strict=True)}
            _check(form, numbers)
        except (ValueError, KeyError) as exc:
            rejected[code] = str(exc)
            continue
        rows[code] = {"name": name, "fields": numbers}
    if not rows or len(rejected) > len(rows):
        raise ValueError("NO_VALID_ISSUERS")
    return rows, rejected


def registration(doc, today):
    """Keep only the listing facts needed to explain ESB reporting gaps."""
    rows = {}
    for r in doc:
        code = r["SecuritiesCompanyCode"]
        day = datetime.strptime(r["DateOfListing"], "%Y%m%d").date()
        if not re.fullmatch("[0-9]{4}", code) or code in rows or day > today:
            raise ValueError("INVALID_ESB_REGISTER")
        rows[code] = {"name": r["CompanyAbbreviation"], "listed": day.isoformat()}
    if not rows:
        raise ValueError("NO_REGISTRATION")
    return rows


def parse_monthly(doc, today):
    rows = {}
    for r in doc:
        code = r["公司代號"]
        if re.fullmatch(r"00[0-9A-Z]{4}", code):
            continue  # Non-listed public issuers outside the four-digit equity universe.
        stamp = r["出表日期"]
        month = r["資料年月"].replace("/", "")
        published = date(int(stamp[:3]) + 1911, int(stamp[3:5]), int(stamp[5:]))
        end = date(int(month[:3]) + 1911, int(month[3:]), 1)
        if not re.fullmatch("[0-9]{4}", code) or code in rows or not end < published <= today:
            raise ValueError("INVALID_MONTHLY_REPORT")
        rows[code] = {
            "name": r["公司名稱"].strip(),
            "month": end.isoformat()[:7],
            "published": published.isoformat(),
            "revenue": _number(r["營業收入-當月營收"]),
            "prior": _number(r["營業收入-去年當月營收"]),
        }
    if not rows:
        raise ValueError("NO_MONTHLY_DATA")
    return rows


@lru_cache(maxsize=80)
def _read(path, revision):
    with gzip.open(path, "rb") as stream:
        return json.load(stream)


def _get(name):
    path = root() / (name + ".json.gz")
    if frozen() or not path.is_file() or path.is_symlink():
        return {}
    try:
        return _read(path, path.stat().st_mtime_ns)
    except BAD_REPORT:
        return {}


def prospectus(code, name, periods_allowed):
    """Optional, locally reviewed interim extracts. Never merge with a filed statement."""
    doc = _get("ESB-prospectus")
    try:
        record = doc[code]
        period = record["period"]
        filename = record["filename"]
        if (
            not name
            or record["name"] != name
            or period not in periods_allowed
            or not re.fullmatch(r"[0-9]{6}_" + re.escape(code) + r"_B[0-9]{3}\.pdf", filename)
            or not re.fullmatch("[0-9a-f]{64}", record["sha256"])
        ):
            return None
        link = (
            "https://doc.twse.com.tw/server-java/t57sb01?step=9&kind=B&co_id="
            + code
            + "&filename="
            + filename
        )
        forms = {}
        for form in FORMS:
            page = record["pages"][form]
            values = record["forms"][form]
            if type(page) is not int or page <= 0 or not isinstance(values, dict):
                return None
            fields = {k: _number(str(v)) for k, v in values.items()}
            _check(form, fields)
            forms[form] = {"fields": fields, "name": name, "url": link, "page": page}
        return {
            "period": period,
            "forms": forms,
            "source": "PROSPECTUS_DRAFT",
            "filename": filename,
            "sha256": record["sha256"],
        }
    except BAD_REPORT:
        return None


def issuer(code, venue, name=None, *, as_of=None):
    """Never mix periods or attach another venue's financials after a board transfer."""
    history = []
    if frozen():
        raise ValueError("FROZEN")
    today = as_of or market_now().date()
    for period in periods(today):
        forms = {}
        for form in FORMS:
            report = _get(f"{venue}-{period}-{form}")
            if not report or not isinstance(report, dict):
                continue
            if (report.get("venue"), report.get("period"), report.get("form")) != (
                venue,
                period,
                form,
            ):
                continue
            try:
                row = report["rows"][code]
                _check(form, row["fields"])
                forms[form] = {**row, "url": url(venue, period, form)}
            except BAD_REPORT:
                continue
        if forms:
            history.append({"period": period, "forms": forms})
    if not history and venue == "ESB":
        extract = prospectus(code, name, set(periods(today)))
        if extract:
            history.append(extract)
    register = _get("ESB-listed").get(code) if venue == "ESB" else None
    listed = register["listed"] if register and register["name"] == name else None
    source = venue
    filings = _get(venue + "-monthly")
    monthly = filings.get(code)
    # A new listing may have filed last month's revenue before its board transfer.
    # Only accept a unique exact code + legal short name match, label its original source.
    if name and not monthly:
        candidates = []
        for other in MONTHLY:
            row = _get(other + "-monthly").get(code)
            if row and row.get("name") == name:
                candidates.append((other, row))
        if len(candidates) == 1:
            source, monthly = candidates[0]
    if monthly and monthly["published"] > today.isoformat():
        monthly = None
    covered = None
    if not monthly and listed:
        covered = max((r["month"] for r in filings.values() if r["published"] <= today.isoformat()), default=None)
    before = bool(covered and listed[:7] > covered)
    summary = None
    if not monthly:
        for period in history:
            fields = period["forms"].get("income", {}).get("fields", {})
            if fields.get("營業收入") is not None:
                summary = {"period": period["period"], "revenue": fields["營業收入"],
                           "source": period.get("source", "MOPS")}
                break
    return {
        "code": code,
        "board": venue,
        "reports": history,
        "listed": listed,
        "monthly": monthly,
        "monthlyStatus": "REPORTED" if monthly else "BEFORE_LISTING" if before else "PENDING",
        "lastMonthChecked": covered,
        "trackFrom": listed[:7] if before else None,
        "latestCumulative": summary,
        "monthlyUrl": MONTHLY[source],
        "monthlyBoard": source if monthly else None,
    }


def _fetch(venue, period, form):
    if offline():
        raise ValueError("OFFLINE")
    response = requests.get(url(venue, period, form), timeout=(7, 55), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("MOPS_UNAVAILABLE")
    rows, rejected = parse_report(response.content.decode("utf-8"), venue, period, form)
    name = f"{venue}-{period}-{form}"
    old = _get(name)
    if old and len(rows) < len(old["rows"]):
        raise ValueError("FEWER_ISSUERS")
    save(
        root() / (name + ".json.gz"),
        {
            "venue": venue,
            "period": period,
            "form": form,
            "rows": rows,
            "rejected": rejected,
        },
    )
    print(name, len(rows), "verified,", len(rejected), "rejected", flush=True)
    return not rejected


def sync(count, *, progress=None):
    if offline() or not 1 <= count <= 8:
        raise ValueError("Requires online mode and 1–8 periods")
    today = market_now().date()
    failed = []
    if progress:
        progress("ESB", 0)
    try:
        save(root() / "ESB-listed.json.gz", registration(download(REGISTER, timeout=55), today))
    except BAD_REPORT:
        failed.append("ESB-listed")
    for venue, endpoint in MONTHLY.items():
        if progress:
            progress(venue + " · t187ap05", len(failed))
        try:
            monthly = parse_monthly(download(endpoint, timeout=45), today)
            name = venue + "-monthly"
            old = _get(name)
            if old and max(r["month"] for r in old.values()) > min(r["month"] for r in monthly.values()):
                raise ValueError("MONTH_REGRESSION")
            save(root() / (name + ".json.gz"), monthly)
            print(venue, len(monthly), "monthly", flush=True)
        except BAD_REPORT:
            failed.append(venue + "-monthly")
    last = -100
    for i, period in enumerate(periods(today, count)):
        for venue in BOARDS:
            for form in FORMS:
                name = f"{venue}-{period}-{form}"
                if progress:
                    progress(name, len(failed))
                cached = _get(name) if i > 1 else {}
                if cached.get("rows") and not cached.get("rejected"):
                    continue
                time.sleep(max(0, 5 - (time.monotonic() - last)))
                last = time.monotonic()
                try:
                    if not _fetch(venue, period, form):
                        failed.append(name)
                except BAD_REPORT:
                    failed.append(name)
    if failed:
        print("Unavailable or incomplete", ", ".join(failed), flush=True)
        raise ValueError("INCOMPLETE_STATEMENTS")

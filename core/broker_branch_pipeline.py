"""Daily ranked branch observations, in board lots and reported turnover shares.

The two lists are truncated. They do not identify investors, positions or
trading strategies. Historical reads never request today's ranking.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from html import unescape
from pathlib import Path
from typing import Optional

import requests

from core.db_helper import db_session
from core.institutional_flows import clean_symbol, reporting_day
from core.market_time import market_now
from core.paths import DATA_DIR, FROZEN_DEMO
from core.revenue_history import report_date
from core.trading_calendar import is_trading_day

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BrokerTradeItem:
    bhid: str
    name: str
    buy_lots: int
    sell_lots: int
    net_lots: int
    ratio_pct: float
    rank: int = 0
    is_foreign: Optional[bool] = None
    scalper_tag: Optional[str] = None
    faction_desc: Optional[str] = None
    whale_type: Optional[str] = None
    lock_purity_pct: Optional[float] = None
    turnover_lots: Optional[int] = None


@dataclass
class BrokerBranchAnalysisResult:
    code: str
    update_date: str
    has_data: bool
    top_buyers: list[BrokerTradeItem] = field(default_factory=list)
    top_sellers: list[BrokerTradeItem] = field(default_factory=list)
    top_foreign_sellers: list = field(default_factory=list)
    top_foreign_buyers: list = field(default_factory=list)
    scalper_actions: list = field(default_factory=list)
    swing_whales: list = field(default_factory=list)
    quant_foreign_actions: list = field(default_factory=list)
    inst_hq_actions: list = field(default_factory=list)
    buy_top15_sum: Optional[int] = None
    sell_top15_sum: Optional[int] = None
    net_top15_diff: Optional[int] = None
    concentration_top15_pct: Optional[float] = None
    summary_text: str = ""
    full_lists: bool = False
    reason: Optional[str] = None


def _empty(code, reason="NO_RANKINGS"):
    return BrokerBranchAnalysisResult(code, "", False, reason=reason)


def _ranking(code, session, rows, *, published=False):
    """Require paired positive/negative lists and check each signed share difference."""
    day = date.fromisoformat(session)
    if day.isoformat() != session or not is_trading_day(day):
        raise ValueError("Invalid branch session")
    directions = {"BUY": {}, "SELL": {}}
    branches = set()
    for side, rank, broker, name, bought, sold, net, percent in rows:
        if (side not in directions or type(rank) is not int or not 1 <= rank <= 15
                or rank in directions[side]):
            raise ValueError("Invalid or repeated rank")
        if (not isinstance(broker, str) or not isinstance(name, str)
                or not re.fullmatch(r"[0-9a-zA-Z]{1,20}", broker.strip()) or not name.strip()
                or len(name) > 120 or (broker.strip(), name.strip()) in branches):
            raise ValueError("Invalid or repeated branch")
        if (not all(type(x) is int and abs(x) <= 10**12 for x in (bought, sold, net))
                or min(bought, sold) < 0 or net != bought - sold
                or (side == "BUY" and net < 0) or (side == "SELL" and net > 0)):
            raise ValueError("Inconsistent signed lots")
        if type(percent) not in (float, int) or not math.isfinite(percent) or not 0 <= percent <= 100:
            raise ValueError("Missing or invalid ranked percentage")
        branches.add((broker.strip(), name.strip()))
        directions[side][rank] = BrokerTradeItem(
            broker.strip(), name.strip(), bought, sold, net, float(percent), rank,
        )
    # A fully offset report can have every row on one side and an explicit
    # blank opposite column. It is neutral and never a trading signal.
    neutral = published and any(directions.values()) and all(
        item.net_lots == 0 and item.ratio_pct == 0 and item.buy_lots > 0
        for group in directions.values() for item in group.values()
    )
    if not neutral and not all(directions.values()):
        raise ValueError("Incomplete buyer and seller lists")
    buyers, sellers = ([items[i] for i in sorted(items)] for items in directions.values())
    bought, sold = sum(r.net_lots for r in buyers), -sum(r.net_lots for r in sellers)
    sides = [math.fsum(r.ratio_pct for r in group) for group in (buyers, sellers)]
    if any(weight > 100.15 for weight in sides):
        raise ValueError("Ranked volume exceeds the daily total")
    return BrokerBranchAnalysisResult(
        code, session, True, top_buyers=buyers, top_sellers=sellers,
        buy_top15_sum=bought, sell_top15_sum=sold, net_top15_diff=bought-sold,
        concentration_top15_pct=round(sides[0] - sides[1], 2),
        full_lists=len(buyers) == len(sellers) == 15,
    )


def _quantity(text):
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", text):
        raise ValueError("Invalid lot count")
    return int(text.replace(",", ""))


def _parse_html(code, page, cutoff):
    """Accept only a dated, complete top-15 pair. Never silently shift ranks."""
    stamp = re.search(r"最後更新日?\s*[：:]\s*(\d{4})/(\d{1,2})/(\d{1,2})", page)
    if not stamp:
        raise ValueError("Missing publication date")
    day = date(*map(int, stamp.groups())).isoformat()
    if day > cutoff:
        raise ValueError("Future branch ranking")
    pattern = re.compile(
        r'BHID=([0-9a-zA-Z]+)[^>]*>([^<]+)</a></TD>\s*'
        r'<TD class="t3n1(?:_rev)?">([\d,]+)</TD>\s*'
        r'<TD class="t3n1(?:_rev)?">([\d,]+)</TD>\s*'
        r'<TD class="t3n1(?:_rev)?">([\d,]+)</TD>\s*'
        r'<TD class="t3n1(?:_rev)?">([\d.]+)%</TD>', re.IGNORECASE,
    )
    matches = pattern.findall(page)
    if len(matches) != 30:
        raise ValueError("Partial branch ranking")
    rows = []
    for i, (broker, name, buy, sell, absolute, pct) in enumerate(matches):
        side = "SELL" if i % 2 else "BUY"
        net = _quantity(absolute) * (-1 if side == "SELL" else 1)
        rows.append((side, i // 2 + 1, broker, unescape(name), _quantity(buy), _quantity(sell), net, float(pct)))
    return _ranking(code, day, rows)


def _short_ranking(code, page, day):
    """A thin market may publish different depths on the two sides.

    Only an explicit blank five-cell group at the tail of one side is valid.
    A missing row, a malformed cell or a partial HTML document is not a zero.
    """
    start = page.find("買超券商")
    end = page.find("合計買超張數")
    if start < 0 or end <= start or "合計賣超張數" not in page[end:]:
        raise ValueError("Missing ranking boundary")
    block = page[start:end]
    pairs = re.findall(r"<tr\s*>(.*?)</tr\s*>", block, re.IGNORECASE | re.DOTALL)
    if not 1 <= len(pairs) <= 15 or len(pairs) != len(re.findall(r"<tr\s*>", block, re.IGNORECASE)):
        raise ValueError("Missing ranking row")
    stopped = set()
    rows = []
    for rank, pair in enumerate(pairs, 1):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td\s*>", pair, re.IGNORECASE | re.DOTALL)
        if len(cells) != 10:
            raise ValueError("Missing ranking cell")
        for i, side in enumerate(("BUY", "SELL")):
            group = [c.strip() for c in cells[i * 5:i * 5 + 5]]
            if group == ["&nbsp;"] * 5:
                stopped.add(side)
                if len(stopped) == 2:
                    raise ValueError("Empty row")
                continue
            link, buy, sell, net, percent = group
            match = re.fullmatch(
                r'<a href="[^"<>]*\?a=([A-Z0-9]+)&b=[a-zA-Z0-9]+&BHID=([a-zA-Z0-9]+)">([^<>]+)</a>',
                link, re.IGNORECASE,
            )
            if (not match or match[1] != code or side in stopped
                    or not re.fullmatch(r"\d+(?:\.\d+)?%", percent)):
                raise ValueError("Inconsistent ranking depth")
            rows.append((side, rank, match[2], unescape(match[3]), _quantity(buy), _quantity(sell),
                         _quantity(net) * (-1 if i else 1), float(percent[:-1])))
    if len(rows) != len(re.findall(r"&BHID=\w+\">", page)):
        raise ValueError("Unmatched branch")
    report = _ranking(code, day, rows, published=True)
    # Published row quantities are integer lots. The footer is independently
    # rounded. Never distribute a discrepancy back into individual branches.
    totals = re.findall(r'合計[買賣]超張數</td>\s*<td [^>]+>([\d,]+)</td>', page[end:], re.IGNORECASE)
    if len(totals) != 2:
        raise ValueError("Missing ranking totals")
    if not (report.top_buyers and report.top_sellers) and any(map(_quantity, totals)):
        raise ValueError("Missing opposing list")
    for group, total in zip((report.top_buyers, report.top_sellers), totals, strict=True):
        if abs(sum(abs(b.net_lots) for b in group) - _quantity(total)) > len(group):
            raise ValueError("Inconsistent published total")
    return report


def _depth(report):
    return (len(report.top_buyers), len(report.top_sellers), report.buy_top15_sum, report.sell_top15_sum)


def _published(db, code, cutoff):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='broker_branch_publications'").fetchone()
    if not exists:
        return {}
    return {r[0]: tuple(r[1:]) for r in db.execute(
        "SELECT trade_date, buyers, sellers, bought, sold FROM broker_branch_publications WHERE code=? AND trade_date<=?",
        (code, cutoff),
    )}


def _accepted(report, publications):
    expected = publications.get(report.update_date)
    if expected is None and not report.full_lists:
        return False
    if expected is not None and _depth(report) != expected:
        return False
    for group in (report.top_buyers, report.top_sellers):
        if [x.rank for x in group] != list(range(1, len(group) + 1)):
            return False
        amounts = [abs(x.net_lots) for x in group]
        if amounts != sorted(amounts, reverse=True):
            return False
    return True


def _dated_ranking(code, page, day):
    """Bind the entire pair to one symbol, one session and a board-lot unit."""
    stamp = day.replace("-", "/")
    for key in ("getYMD1", "getYMD2"):
        if re.findall(rf"var\s+{key}\s*=\s*['\"]([\d/]+)['\"]", page) != [stamp]:
            raise ValueError("Not a single-session ranking")
    if "單位：張" not in page:
        raise ValueError("Unknown ranking unit")
    links = re.findall(r'\?a=([A-Za-z0-9]+)&b=[A-Za-z0-9]+&BHID=', page, re.IGNORECASE)
    if not links or any(link != code for link in links):
        raise ValueError("Mismatched ranking instrument")
    if len(links) < 30:
        if re.findall(r"最後更新日?\s*[：:]\s*([\d/]+)", page) != [stamp]:
            raise ValueError("Wrong publication date")
        report = _short_ranking(code, page, day)
    else:
        pairs = [r for r in re.split(r"</tr\s*>", page, flags=re.IGNORECASE) if re.search(r'&BHID=\w+">', r)]
        if len(pairs) != 15 or any(len(re.findall(r'&BHID=\w+">', r)) != 2 for r in pairs):
            raise ValueError("Misaligned branch pairs")
        report = _parse_html(code, page, day)
    if report.update_date != day:
        raise ValueError("Wrong session")
    for group in (report.top_buyers, report.top_sellers):
        amounts = [abs(x.net_lots) for x in group]
        if amounts != sorted(amounts, reverse=True):
            raise PublicationOrder("Misordered ranking")
    return report


class PublicationOrder(ValueError):
    """A published sequence is not necessarily a descending ranking of integer lots."""


def _publication_rows(code, day, page):
    # All the normal day, symbol, structure and net checks must have passed.
    try:
        _dated_ranking(code, page, day)
    except PublicationOrder:
        report = _short_ranking(code, page, day)
        return [
            [side, b.rank, b.bhid, b.name, b.buy_lots, b.sell_lots, b.net_lots, b.ratio_pct]
            for side, group in (("BUY", report.top_buyers), ("SELL", report.top_sellers))
            for b in group
        ]
    raise ValueError("Use the regular ordered report")


def _cross_check(code, day, first, second):
    if first != second or not first:
        raise ValueError("Different branch publications")
    report = _ranking(code, day, first)
    inversion = 0
    for group in (report.top_buyers, report.top_sellers):
        floor = float("inf")
        for i, item in enumerate(group, 1):
            if item.rank != i:
                raise ValueError("Non-contiguous branch sequence")
            amount = abs(item.net_lots)
            inversion = max(inversion, amount - floor)
            floor = min(floor, amount)
    if inversion != 1:
        raise ValueError("Unverified publication order")
    return report


def _disclosures(db, cutoff, code=None):
    """Read display-only observations. Never expose them to the ranked strategy data."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='branch_disclosures'").fetchone():
        return
    clause, args = ("trade_date=?", (cutoff,)) if code is None else ("code=? AND trade_date<=?", (code,cutoff))
    for symbol, day, first, second in db.execute(
        "SELECT code,trade_date,sinopac,yuanta FROM branch_disclosures WHERE " + clause, args,
    ):
        try:
            yield _cross_check(symbol, day, json.loads(first), json.loads(second))
        except (TypeError, ValueError, OverflowError):
            continue


def _history_record(report):
    if not (report.top_buyers and report.top_sellers):
        return {
            "date": report.update_date, "buyers": [], "sellers": [],
            "offset": [[b.name, b.buy_lots] for b in report.top_buyers + report.top_sellers],
        }
    return {
        "date": report.update_date,
        "buyers": [[b.name, b.net_lots] for b in report.top_buyers],
        "sellers": [[b.name, b.net_lots] for b in report.top_sellers],
    }

def ranking_history(symbol, through, db_path=None, *, limit=5):
    """Read checked published pairs, including shorter lists with explicit report boundaries."""
    path = Path(db_path or DATA_DIR / "market_data.db")
    if (FROZEN_DEMO or os.getenv("QUANTOS_FROZEN_DEMO") == "1"
            or path.is_symlink() or not path.is_file()):
        return []
    if type(limit) is not int or not 1 <= limit <= 250:
        raise ValueError("Invalid branch history limit")
    output = []
    try:
        code = clean_symbol(symbol)
        cutoff = min(through, report_date(path.parent, reporting_day()))
        with db_session(path, readonly=True) as db:
            rows = db.execute("""
                SELECT trade_date,direction,rank,broker_id,broker_name,buy_lots,sell_lots,net_lots,ratio_pct
                FROM broker_branch_daily WHERE code=? AND trade_date<=?
                ORDER BY trade_date DESC,direction,rank LIMIT ?
            """, (code, cutoff, (limit + 5) * 30)).fetchall()
            publications = _published(db, code, cutoff)
            records = {
                r.update_date: {**_history_record(r), "publicationOrder": True}
                for r in _disclosures(db, cutoff, code)
            }
        for day in dict.fromkeys(r[0] for r in rows):
            try:
                report = _ranking(code, day, [r[1:] for r in rows if r[0] == day], published=day in publications)
            except (TypeError, ValueError, OverflowError):
                continue
            if not _accepted(report, publications):
                continue
            records[day] = _history_record(report)
        output = [records[day] for day in sorted(records, reverse=True)[:limit]]
    except (ValueError, OSError, sqlite3.Error):
        return []
    return output


class RankingNotPublished(ValueError):
    """Source responded, but it did not have a matching, verifiable ranking."""


class RankingRateLimit(ValueError):
    """The publisher has asked clients to stop requesting pages."""


class BrokerBranchPipeline:
    def __init__(self, db_path=None):
        self.db_path = os.fspath(db_path or DATA_DIR / "market_data.db")
        self._init_db()

    def _init_db(self):
        try:
            Path(self.db_path).parent.mkdir(exist_ok=True, parents=True)
            with db_session(self.db_path) as db:
                db.execute("""CREATE TABLE IF NOT EXISTS broker_branch_daily (
                    trade_date TEXT, code TEXT, direction TEXT, rank INTEGER,
                    broker_id TEXT, broker_name TEXT, buy_lots INTEGER, sell_lots INTEGER,
                    net_lots INTEGER, ratio_pct REAL, fetched_at TEXT,
                    PRIMARY KEY (trade_date, code, direction, rank))""")
                db.execute("""CREATE TABLE IF NOT EXISTS broker_branch_publications (
                    trade_date TEXT, code TEXT, buyers INTEGER, sellers INTEGER, bought INTEGER, sold INTEGER,
                    source TEXT, PRIMARY KEY (code, trade_date))""")
                db.execute("CREATE INDEX IF NOT EXISTS idx_branch_code_date "
                           "ON broker_branch_daily (code, trade_date DESC)")
        except (sqlite3.Error, OSError) as exc:
            log.warning("Cannot initialize ranked observations (%s)", type(exc).__name__)

    def _cutoff(self, as_of_date):
        limit = report_date(Path(self.db_path).parent, reporting_day())
        if as_of_date is not None:
            limit = min(limit, date.fromisoformat(str(as_of_date)).isoformat())
        return limit

    def _load_from_db(self, code, scalper_map=None, *, as_of_date=None):
        """Retain the directory argument for callers. Names never determine trading behavior."""
        try:
            code = clean_symbol(code)
            cutoff = self._cutoff(as_of_date)
            with db_session(self.db_path, readonly=True) as db:
                rows = db.execute("""
                    SELECT trade_date, direction, rank, broker_id, broker_name,
                           buy_lots, sell_lots, net_lots, ratio_pct
                    FROM broker_branch_daily WHERE code=? AND trade_date=(
                        SELECT MAX(trade_date) FROM broker_branch_daily WHERE code=? AND trade_date<=?
                    ) ORDER BY direction,rank
                """, (code, code, cutoff)).fetchall()
            if not rows:
                return _empty(code)
            return _ranking(code, rows[0][0], (row[1:] for row in rows))
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
            log.debug("Cannot reconcile branch reports for %s (%s)", code, type(exc).__name__)
            return _empty(code, "UNVERIFIED_RANKINGS")

    def _save_to_db(self, code, trade_date, buyers, sellers, *, source=None):
        code = clean_symbol(code)
        if trade_date > self._cutoff(None):
            raise ValueError("Cannot save a future ranking")
        rows = [(direction, item.rank or i, item.bhid, item.name, item.buy_lots, item.sell_lots,
                 item.net_lots, item.ratio_pct)
                for direction, group in (("BUY", buyers), ("SELL", sellers))
                for i, item in enumerate(group, start=1)]
        checked = _ranking(code, trade_date, rows, published=bool(source))
        stamp = market_now().isoformat(timespec="seconds")
        with db_session(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM broker_branch_publications WHERE code=? AND trade_date=?", (code, trade_date))
            if source:
                db.execute("INSERT INTO broker_branch_publications VALUES (?,?,?,?,?,?,?)",
                           (trade_date, code, *_depth(checked), source))
            db.execute("DELETE FROM broker_branch_daily WHERE code=? AND trade_date=?", (code, trade_date))
            db.executemany("""
                INSERT INTO broker_branch_daily (
                    trade_date,code,direction,rank,broker_id,broker_name,buy_lots,sell_lots,net_lots,ratio_pct,fetched_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, [(trade_date, code, *row, stamp) for row in rows])

    def _save_disclosure(self, code, day, first, second):
        report = _cross_check(code, day, first, second)
        if day > self._cutoff(None):
            raise ValueError("Future branch publication")
        with db_session(self.db_path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS branch_disclosures (
                trade_date TEXT, code TEXT, sinopac TEXT, yuanta TEXT, PRIMARY KEY (trade_date,code))""")
            db.execute("INSERT OR REPLACE INTO branch_disclosures VALUES (?,?,?,?)",
                       (day, code, json.dumps(first), json.dumps(second)))
        return report

    def sync_ranking(self, symbol, day):
        """Load one complete pair from the public market pages, with no broker account."""
        from core.taiwan_board import offline

        code = clean_symbol(symbol)
        when = date.fromisoformat(day)
        if (offline() or FROZEN_DEMO or not is_trading_day(when)
                or day != when.isoformat() or day > self._cutoff(None)):
            raise ValueError("Unavailable ranking session")
        prior = self._load_from_db(code, as_of_date=day)
        if prior.update_date == day:
            with db_session(self.db_path, readonly=True) as db:
                if _accepted(prior, _published(db, code, day)):
                    return prior
        with db_session(self.db_path, readonly=True) as db:
            for report in _disclosures(db, day, code):
                if report.update_date == day:
                    return report
        received = False
        pages = []
        for host in ("stockchannelnew.sinotrade.com.tw", "jdata.yuanta.com.tw"):
            if offline():
                raise ValueError("OFFLINE")
            url = f"https://{host}/z/zc/zco/zco.djhtm?a={code}&e={day}&f={day}"
            try:
                response = requests.get(url, timeout=(5, 12), allow_redirects=False)
                if response.status_code in (403, 429):
                    raise RankingRateLimit("BRANCH_RATE_LIMIT")
                if response.status_code != 200 or len(response.content) > 2_000_000:
                    continue
                received = received or b"BHID=" in response.content
                page = response.content.decode("cp950")
                try:
                    report = _dated_ranking(code, page, day)
                except PublicationOrder:
                    pages.append(_publication_rows(code, day, page))
                    if len(pages) == 2:
                        return self._save_disclosure(code, day, *pages)
                    continue
            except RankingRateLimit:
                raise
            except (requests.RequestException, ValueError, OverflowError):
                continue
            self._save_to_db(code, day, report.top_buyers, report.top_sellers, source=host)
            return report
        if received:
            raise RankingNotPublished("Unverified or unavailable ranking")
        raise ValueError("Ranking publisher unavailable")

    def fetch_branch_details(self, code, scalper_map=None, force_live=False, *, as_of_date=None):
        """Read the local dated archive. Only an explicit refresh may contact a public ranking feed."""
        cached = self._load_from_db(code, as_of_date=as_of_date)
        if (not force_live or as_of_date is not None
                or FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1"):
            return cached
        try:
            clean = clean_symbol(code)
            url = f"https://fubon-ebrokerdj.fbs.com.tw/z/zc/zco/zco_{clean}.djhtm"
            request = urllib.request.Request(url, headers={"User-Agent": "Nexus-QuantOS"})
            with urllib.request.urlopen(request, timeout=3) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("Oversized branch ranking")
            try:
                page = raw.decode("utf-8")
            except UnicodeError:
                page = raw.decode("cp950")
            report = _parse_html(clean, page, self._cutoff(None))
            if cached.has_data and report.update_date < cached.update_date:
                return cached
            self._save_to_db(clean, report.update_date, report.top_buyers, report.top_sellers)
            return report
        except (ValueError, TypeError, OverflowError, KeyError, OSError, sqlite3.Error) as exc:
            log.debug("Ranking refresh unavailable (%s)", type(exc).__name__)
            return cached

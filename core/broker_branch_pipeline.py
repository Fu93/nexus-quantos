"""Daily ranked branch observations, in board lots and reported turnover shares.

The two lists are truncated. They do not identify investors, positions or
trading strategies. Historical reads never request today's ranking.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from html import unescape
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
from typing import Optional
import urllib.request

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


def _ranking(code, session, rows):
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
    if not all(directions.values()):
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
        r'<TD class="t3n1">([\d,]+)</TD>\s*'
        r'<TD class="t3n1">([\d,]+)</TD>\s*'
        r'<TD class="t3n1">([\d,]+)</TD>\s*'
        r'<TD class="t3n1">([\d.]+)%</TD>', re.I,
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

    def _save_to_db(self, code, trade_date, buyers, sellers):
        code = clean_symbol(code)
        if trade_date > self._cutoff(None):
            raise ValueError("Cannot save a future ranking")
        rows = [(direction, item.rank or i, item.bhid, item.name, item.buy_lots, item.sell_lots,
                 item.net_lots, item.ratio_pct)
                for direction, group in (("BUY", buyers), ("SELL", sellers))
                for i, item in enumerate(group, start=1)]
        _ranking(code, trade_date, rows)
        stamp = market_now().isoformat(timespec="seconds")
        with db_session(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM broker_branch_daily WHERE code=? AND trade_date=?", (code, trade_date))
            db.executemany("""
                INSERT INTO broker_branch_daily (
                    trade_date,code,direction,rank,broker_id,broker_name,buy_lots,sell_lots,net_lots,ratio_pct,fetched_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, [(trade_date, code, *row, stamp) for row in rows])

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

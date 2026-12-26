"""Dated screens of public reports. The legacy API keys are retained for clients.

Filters describe measurements, never investor identity, forced sales, intent or
execution. Build fresh results for each request and limit each list *after*
sampling, validation and ranking.
"""
from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import islice, zip_longest
from typing import Any

from core.broker_branch_pipeline import _ranking
from core.db_helper import db_session
from core.institutional_flows import reporting_day
from core.margin_chip_engine import _change, _quantity
from core.paths import DATA_DIR
from core.revenue_history import report_date
from core.securities_master import SecuritiesMaster
from core.tdcc_shareholder_engine import _bounded, _week_end
from core.trading_calendar import is_trading_day

logger = logging.getLogger(__name__)
INST_DB_PATH = DATA_DIR / "institutional.db"
MKT_DB_PATH = DATA_DIR / "market_data.db"
RADARS = ("accumulation", "scalper", "margin_cascade", "short_squeeze",
          "geo_insider", "cb_synergy", "syndicate")
ALIASES = {
    "scalpers": "scalper", "margin": "margin_cascade", "squeeze": "short_squeeze",
    "geo": "geo_insider", "cb": "cb_synergy", "syn": "syndicate",
    "syndicates": "syndicate", "master": "all",
}
_SYMBOL = re.compile(r"[0-9]{2}[0-9A-Z]{2,6}")
_SOURCE_ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError)


def radar_name(value):
    name = str(value).strip().lower()
    canonical = ALIASES.get(name, name)
    if canonical != "all" and canonical not in RADARS:
        raise ValueError("Unsupported screener category")
    return canonical


def _valid_day(text):
    day = date.fromisoformat(text)
    if day.isoformat() != text or not is_trading_day(day):
        raise ValueError("Invalid reporting date")
    return day


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and 10**-8 <= value <= 10**10


def _threshold(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError("Screen threshold must be a finite nonnegative number")
    return value


@dataclass
class _Screen:
    """Coverage is the sample evaluated before selecting the displayed rows."""

    day: str | None = None
    evaluated: int = 0
    rejected: int = 0
    reason: str = "NO_REPORT"
    matches: list[dict[str, Any]] = field(default_factory=list)

    def summary(self, returned):
        status = ("MATCHES" if self.matches else "NO_MATCHES") if self.evaluated else "UNAVAILABLE"
        return {
            "status": status, "source_date": self.day, "evaluated": self.evaluated,
            "rejected": self.rejected, "matched": len(self.matches), "returned": returned,
            "reason": self.reason if not self.evaluated else None,
        }


def _credit(cutoff, cascade, ratio, minimum):
    with db_session(INST_DB_PATH, readonly=True, row_factory=True) as db:
        rows = db.execute("""
            SELECT date, stock_id, stock_name, margin_balance, margin_diff, short_balance, short_diff
            FROM margin_daily WHERE date=(SELECT MAX(date) FROM margin_daily WHERE date<=?)
            ORDER BY stock_id
        """, (cutoff,)).fetchall()
    if not rows:
        return
    cascade.day = ratio.day = _valid_day(rows[0]["date"]).isoformat()
    cascade.reason = ratio.reason = "INVALID_REPORT"
    for raw in rows:
        row = dict(raw)
        code = row["stock_id"]
        margin, short = _quantity(row["margin_balance"]), _quantity(row["short_balance"])
        if not isinstance(code, str) or not _SYMBOL.fullmatch(code) or margin is None:
            cascade.rejected += 1
            ratio.rejected += 1
            continue
        base = dict(code=code, name=row["stock_name"], trade_date=cascade.day, margin_balance=margin)
        diff = _change(row, "margin")
        if diff is not None:
            cascade.evaluated += 1
            if margin >= 300 and diff < -200:
                cascade.matches.append(dict(base, margin_diff=diff))
        else:
            cascade.rejected += 1
        if short is None:
            ratio.rejected += 1
        elif not margin:
            ratio.reason = "NO_DENOMINATOR"
            ratio.rejected += 1
        else:
            ratio.evaluated += 1
            # Filter the unrounded percentage. A stored legacy ratio may be stale.
            if short >= 150 and 100 * short >= minimum * margin:
                ratio.matches.append(dict(base, short_balance=short, short_diff=_change(row, "short"),
                                          short_ratio_pct=round(100 * short / margin, 2)))
    cascade.matches.sort(key=lambda r: (r["margin_diff"], r["code"]))
    ratio.matches.sort(key=lambda r: (-r["short_balance"] / r["margin_balance"], r["code"]))


def _custody(cutoff, screen, minimum):
    with db_session(INST_DB_PATH, readonly=True) as db:
        day = db.execute("SELECT MAX(date) FROM tdcc_distribution WHERE date<=?", (cutoff,)).fetchone()[0]
        if not day:
            return
        session = _valid_day(day)
        if _week_end(session) != session:
            raise ValueError("Not a weekly custody publication")
        previous = _week_end(session - timedelta(days=7)).isoformat()
        rows = db.execute("""
            SELECT c.stock_id, c.large_1000_ratio, p.large_1000_ratio, c.retail_10_ratio,
                   p.retail_10_ratio, c.total_shareholders, p.total_shareholders
            FROM tdcc_distribution c JOIN tdcc_distribution p ON p.stock_id=c.stock_id
            WHERE c.date=? AND p.date=?
        """, (day, previous)).fetchall()
    screen.day = day
    screen.reason = "INVALID_REPORT" if rows else "NEED_PRIOR_WEEK"
    for code, now, old, small, prior, people, before in rows:
        if (not isinstance(code, str) or not _SYMBOL.fullmatch(code)
                or not all(_bounded(x) for x in (now, old, small, prior))
                or now + small > 100.01 or old + prior > 100.01
                or any(type(x) is not int or x < 1 for x in (people, before))):
            screen.rejected += 1
            continue
        screen.evaluated += 1
        # Source levels are given to two decimal places. Compare differences in pp.
        change = round(now - old, 2)
        if change > 0 and change >= minimum and small <= prior:
            screen.matches.append(dict(
                code=code, trade_date=day, previous_date=previous, whale_1000_ratio=now,
                diff_whale_1000=change, retail_ratio=small, diff_retail=round(small - prior, 2),
                diff_shareholders=people - before,
            ))
    screen.matches.sort(key=lambda r: (-r["diff_whale_1000"], r["code"]))


def _leaders(cutoff, balance, district):
    from core.geo_branch_engine import TAIWAN_LOCATION_COORDINATES

    with db_session(MKT_DB_PATH, readonly=True) as db:
        rows = db.execute("""
            SELECT b.code, b.trade_date, direction, rank, broker_id, broker_name,
                   buy_lots, sell_lots, net_lots, ratio_pct
            FROM broker_branch_daily b JOIN (
                SELECT code, MAX(trade_date) AS trade_date FROM broker_branch_daily
                WHERE trade_date<=? GROUP BY code
            ) latest USING (code, trade_date) ORDER BY b.code
        """, (cutoff,)).fetchall()
    grouped = defaultdict(list)
    for code, day, *record in rows:
        grouped[code, day].append(record)
    for (code, day), entries in grouped.items():
        try:
            if not isinstance(code, str) or not _SYMBOL.fullmatch(code):
                raise ValueError("Invalid symbol")
            report = _ranking(code, day, entries)
        except (TypeError, ValueError):
            balance.rejected += 1
            district.rejected += 1
            balance.reason = district.reason = "INVALID_REPORT"
            continue
        balance.day = district.day = max(day, balance.day or day)
        balance.evaluated += 1
        district.evaluated += 1
        balance.matches.append(dict(
            code=code, trade_date=day, spread_lots=report.net_top15_diff,
            spread_pp=report.concentration_top15_pct, buyer_count=len(report.top_buyers),
            seller_count=len(report.top_sellers), full_lists=report.full_lists,
        ))
        for item in report.top_buyers:
            if item.rank > 3 or (item.net_lots < 150 and item.ratio_pct < 5):
                continue
            # This is a literal area label in a branch name, never a geolocation.
            _, separator, token = item.name.replace("－", "-").rpartition("-")
            label = token.strip().replace("臺", "台")
            if separator and label in TAIWAN_LOCATION_COORDINATES:
                district.matches.append(dict(
                    code=code, trade_date=day, geo_broker=item.name, geo_location=label,
                    net_lots=item.net_lots, ratio_pct=item.ratio_pct, rank=item.rank,
                ))
    balance.matches.sort(key=lambda r: (-abs(r["spread_lots"]), r["code"]))
    district.matches.sort(key=lambda r: (-r["net_lots"], r["code"], r["rank"]))


def _pairs(cutoff, screen):
    from core.whale_syndicate_engine import MIN_PAIRED_DAYS, whale_syndicate_engine

    with db_session(MKT_DB_PATH, readonly=True) as db:
        rows = db.execute("""
            SELECT code, COUNT(DISTINCT trade_date), MAX(trade_date)
            FROM broker_branch_daily WHERE trade_date<=? GROUP BY code
            ORDER BY SUM(buy_lots) DESC, code
        """, (cutoff,)).fetchall()
    if rows:
        screen.reason = "NEED_COMMON_DAYS"
    candidates = (code for code, n, day in rows if n >= MIN_PAIRED_DAYS and isinstance(code, str)
                  and _SYMBOL.fullmatch(code))
    # The research sample stays fixed when a client changes the display limit.
    for code in islice(candidates, 25):
        result = whale_syndicate_engine.analyze_syndicate(code, 10)
        day = result["latest_date"]
        if not result["has_data"] or not day or day > cutoff:
            screen.rejected += 1
            continue
        screen.day = max(day, screen.day or day)
        pair = result["pair_screen"]
        if not pair["comparable_pairs"]:
            continue
        screen.evaluated += 1
        if result["pair_available"]:
            screen.matches.append(dict(
                code=code, trade_date=day, price=result["spot_price"], price_date=day,
                pair_screen=pair, members=result["members"],
                syndicate_name=result["syndicate_name"], syndicate_type=result["syndicate_type"],
                syndicate_member_count=result["syndicate_member_count"],
                radar_score=round(100 * pair["correlation"], 2),
            ))
    screen.matches.sort(key=lambda r: (-r["pair_screen"]["correlation"], r["code"]))


def _closes(pairs):
    """Look up only same-session closes. A quote is optional for non-price screens."""
    prices = {}
    if not pairs or not INST_DB_PATH.is_file():
        return prices
    codes = sorted({code for code, _ in pairs})
    days = sorted({day for _, day in pairs})
    try:
        with db_session(INST_DB_PATH, readonly=True) as db:
            # Batch to fit the variable limit even on older SQLite builds.
            for start in range(0, len(codes), 250):
                batch = codes[start:start + 250]
                stmt = ("SELECT code,date,close FROM daily_quotes WHERE code IN ("
                        + ",".join("?" * len(batch)) + ") AND date BETWEEN ? AND ?")
                for code, day, close in db.execute(stmt, (*batch, days[0], days[-1])):
                    if (code, day) in pairs:
                        key = code, day
                        prices[key] = close if key not in prices and _positive(close) else None
    except _SOURCE_ERRORS:
        logger.debug("Same-day closes unavailable", exc_info=True)
        return {}
    if INST_DB_PATH == DATA_DIR / "institutional.db":
        # A frozen daily bar may cover the ranking's date even when the quote
        # table only holds a later publication. Never substitute the last close.
        for code in {key[0] for key in pairs if key not in prices}:
            if not any((DATA_DIR / "tw_cache" / f"{code}_{board}.json").is_file()
                       for board in ("TW", "TWO")):
                continue
            from core.data_provider import DataProvider
            try:
                bars = DataProvider.get_cached_close_series(code, days=512)
                if bars:
                    for day, close in zip(*bars, strict=True):
                        if (code, day) in pairs and _positive(close):
                            prices.setdefault((code, day), close)
            except _SOURCE_ERRORS:
                logger.debug("Local bar unavailable for %s", code, exc_info=True)
    return prices


def _bonds(cutoff, screen):
    path = INST_DB_PATH.with_name("taiwan_convertible_bonds.json")
    if not path.is_file():
        return
    bonds = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(bonds, list):
        raise ValueError("Invalid bond registry")
    screen.reason = "NEED_DATED_QUOTES"
    candidates = {}
    for bond in bonds:
        if not isinstance(bond, dict):
            screen.rejected += 1
            continue
        code, note = bond.get("underlying_code"), bond.get("cb_code")
        day, price, conversion = bond.get("quote_date"), bond.get("cb_market_price"), bond.get("conversion_price")
        try:
            if (not isinstance(code, str) or not _SYMBOL.fullmatch(code)
                    or not isinstance(note, str) or not _SYMBOL.fullmatch(note)
                    or not _positive(price) or not _positive(conversion) or not isinstance(day, str)
                    or day > cutoff or _valid_day(day) >= date.fromisoformat(bond["maturity_date"])):
                raise ValueError("Need dated convertible terms and price")
        except (TypeError, KeyError, ValueError):
            screen.rejected += 1
            continue
        if note in candidates:
            raise ValueError("Duplicate bond quotation")
        candidates[note] = (code, day, price, conversion)
    prices = _closes({(code, day) for code, day, *_ in candidates.values()})
    for note, (code, day, price, conversion) in candidates.items():
        close = prices.get((code, day))
        if close is None:
            screen.rejected += 1
            continue
        parity = 100 * close / conversion
        screen.day = max(day, screen.day or day)
        screen.evaluated += 1
        screen.matches.append(dict(
            code=code, trade_date=day, price=close, price_date=day, cb_code=note,
            cb_market_price=price, conversion_price=conversion, parity_price=round(parity, 2),
            cpr_pct=round(100 * (price / parity - 1), 2),
        ))
    screen.matches.sort(key=lambda r: (r["cpr_pct"], r["cb_code"]))


class WhalesScreenerEngine:
    @classmethod
    def get(cls):
        # Only the security master is shared. A refresh always rereads the archive.
        return cls()

    def scan(self, radar="all", limit=25, *, min_whale_diff=0.2, min_short_ratio=20.0):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Display limit must be an integer from 1 through 100")
        name = radar_name(radar)
        start = time.perf_counter()
        minimum = _threshold(min_whale_diff)
        ratio = _threshold(min_short_ratio)
        selected = RADARS if name == "all" else (name,)
        screens = {key: _Screen() for key in RADARS}
        sources = (
            (INST_DB_PATH, ("accumulation",), _custody, (minimum,)),
            (INST_DB_PATH, ("margin_cascade", "short_squeeze"), _credit, (ratio,)),
            (MKT_DB_PATH, ("scalper", "geo_insider"), _leaders, ()),
            (MKT_DB_PATH, ("syndicate",), _pairs, ()),
            (INST_DB_PATH, ("cb_synergy",), _bonds, ()),
        )
        boundary = reporting_day()
        for path, keys, reader, params in sources:
            if not path.is_file() or not any(key in selected for key in keys):
                continue
            try:
                cutoff = report_date(path.parent, boundary)
                reader(cutoff, *(screens[k] for k in keys), *params)
            except _SOURCE_ERRORS as exc:
                logger.debug("Unavailable screen %s: %s", keys, exc)
                for key in keys:
                    screens[key] = _Screen(reason="INVALID_REPORT")

        lists = {k: screens[k].matches[:limit] for k in selected}
        prices = _closes({(r["code"], r["trade_date"]) for rows in lists.values() for r in rows
                          if "price" not in r})
        securities = SecuritiesMaster.get()
        for key, rows in lists.items():
            for row in rows:
                code = row["code"]
                security = securities.lookup(code)
                known = row.get("name")
                row["name"] = known if isinstance(known, str) and known.strip() else (
                    security.name if security else code)
                row["sector"] = (security.sector or None) if security else None
                row["radar"] = key
                row["tag"] = key.upper()
                if "price" not in row:
                    row["price"] = prices.get((code, row["trade_date"]))
                    row["price_date"] = row["trade_date"] if row["price"] is not None else None

        coverage = {k: screens[k].summary(len(lists[k])) for k in selected}
        result = {
            "status": "SUCCESS" if any(v["evaluated"] for v in coverage.values()) else "DATA_UNAVAILABLE",
            "coverage": coverage, "limit": limit,
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
        }
        if name != "all":
            return dict(result, radar=name, count=len(lists[name]), items=lists[name])

        # A percentage, a lot count and a correlation have no common ranking scale.
        interleaved = (r for group in zip_longest(*lists.values()) for r in group if r is not None)
        lists["master"] = list(islice(interleaved, limit))
        result["counts"] = {k: len(v) for k, v in lists.items()}
        result.update({k + "_radar": rows for k, rows in lists.items()})
        return result

    def scan_all_radars(self, limit_per_radar=25):
        return self.scan(limit=limit_per_radar)

    def scan_accumulation(self, min_whale_diff=0.2, limit=30):
        return self.scan("accumulation", limit, min_whale_diff=min_whale_diff)["items"]

    def scan_scalpers(self, limit=30):
        return self.scan("scalper", limit)["items"]

    def scan_margin_liquidation(self, limit=30):
        return self.scan("margin_cascade", limit)["items"]

    def scan_short_squeeze(self, min_short_ratio=20.0, limit=30):
        return self.scan("short_squeeze", limit, min_short_ratio=min_short_ratio)["items"]

    def scan_geo_insiders(self, limit=30):
        return self.scan("geo_insider", limit)["items"]

    def scan_cb_synergy(self, limit=25):
        return self.scan("cb_synergy", limit)["items"]

    def scan_syndicates(self, limit=25):
        return self.scan("syndicate", limit)["items"]

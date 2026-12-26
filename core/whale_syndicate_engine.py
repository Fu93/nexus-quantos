"""Compare published broker-branch rankings without inferring investor identity.

The historic module and API names are retained for existing clients. Rankings
are censored observations. A branch missing from a day's ranking can still have
traded. A parent broker ID can also identify several different branches.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from itertools import combinations
import logging
import math
from pathlib import Path
import sqlite3
from statistics import correlation, StatisticsError
from typing import Any

from core.db_helper import db_session
from core.institutional_flows import reporting_day
from core.revenue_history import report_date
from core.trading_calendar import is_trading_day
from core.paths import DATA_DIR
from core.securities_master import SecuritiesMaster

logger = logging.getLogger(__name__)

MKT_DB_PATH = DATA_DIR / "market_data.db"
INST_DB_PATH = DATA_DIR / "institutional.db"
MIN_PAIRED_DAYS = 5
MIN_SHARED_BUYS = 3
MIN_CORRELATION = 0.50
MAX_CANDIDATES = 15
Branch = tuple[str, str]


def _read_rankings(db: Path, code: str, limit: int) -> dict[Branch, dict[str, int]]:
    """Validate a complete window. Never turn a missing or contradictory row into zero."""
    if not db.is_file():
        return {}
    with db_session(db, readonly=True) as con:
        rows = con.execute(
            """SELECT trade_date, broker_id, broker_name, buy_lots, sell_lots, net_lots
               FROM broker_branch_daily WHERE code = ? AND trade_date IN (
                 SELECT DISTINCT trade_date FROM broker_branch_daily
                 WHERE code = ? AND trade_date <= ? ORDER BY trade_date DESC LIMIT ?
               ) ORDER BY trade_date, broker_id, broker_name""",
            (code, code, report_date(db.parent, reporting_day()), limit),
        ).fetchall()
    observations = defaultdict(dict)
    seen = {}
    for day, broker, name, buy, sell, net in rows:
        branch = str(broker or "").strip(), str(name or "").strip()
        session = date.fromisoformat(str(day))
        if not all(branch) or session.isoformat() != day or not is_trading_day(session):
            raise ValueError("Missing branch or trading session")
        if not all(isinstance(n, int) for n in (buy, sell, net)) or min(buy, sell) < 0 or net != buy - sell:
            raise ValueError("Unreconciled branch lots")
        # A seat may occur on both ranked lists. Deduplicate exact repeats,
        # reject contradictory ones. Never pool branches sharing a broker ID.
        key = branch, day
        if seen.setdefault(key, (buy, sell)) != (buy, sell):
            raise ValueError("Conflicting branch observations")
        observations[branch][day] = net
    return dict(observations)


def _strongest_pair(flows: dict[Branch, dict[str, int]], ranked: list[Branch]) -> tuple[dict | None, int]:
    """Descriptive screen only. Select among the 15 largest observed net buyers."""
    candidates = [key for key in ranked if sum(flows[key].values()) > 0][:MAX_CANDIDATES]
    best, compared = None, 0
    for left, right in combinations(candidates, 2):
        a, b = flows[left], flows[right]
        dates = sorted(a.keys() & b.keys())
        if len(dates) < MIN_PAIRED_DAYS:
            continue
        x, y = [a[d] for d in dates], [b[d] for d in dates]
        try:
            r = correlation(x, y)
        except StatisticsError:
            # Constant series have no defined correlation.
            continue
        if not math.isfinite(r):
            continue
        compared += 1
        buys = sum(u > 0 and v > 0 for u, v in zip(x, y, strict=True))
        if buys < MIN_SHARED_BUYS or r < MIN_CORRELATION:
            continue
        if best is None or (r, len(dates), buys) > (best["r"], len(best["dates"]), best["both_buying"]):
            best = {"keys": (left, right), "r": r, "dates": dates, "both_buying": buys}
    return best, compared


class WhaleSyndicateEngine:
    """Observed branch flows and pair statistics, with explicit data coverage."""

    _instance = None

    @classmethod
    def get(cls) -> "WhaleSyndicateEngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, mkt_db_path: Path | None = None, inst_db_path: Path | None = None):
        self.mkt_db_path = Path(mkt_db_path or MKT_DB_PATH)
        self.inst_db_path = Path(inst_db_path or INST_DB_PATH)
        self.master = SecuritiesMaster.get()

    def _closes(self, code: str, days: list[str]) -> dict[str, float]:
        """Use only same-day prices. Keep isolated test databases isolated."""
        prices = {}
        if self.inst_db_path == INST_DB_PATH:
            from core.data_provider import DataProvider
            bars = DataProvider.get_cached_close_series(code, days=512)
            if bars:
                prices.update(zip(*bars, strict=True))
        if self.inst_db_path.is_file():
            try:
                with db_session(self.inst_db_path, readonly=True) as con:
                    rows = con.execute(
                        "SELECT date, close FROM daily_quotes WHERE code = ? AND date BETWEEN ? AND ?",
                        (code, days[0], days[-1]),
                    ).fetchall()
                for day, close in rows:
                    if isinstance(close, (int, float)) and math.isfinite(close) and close > 0:
                        prices[day] = float(close)
            except (OSError, sqlite3.Error) as exc:
                logger.debug("Branch closing reference unavailable for %s: %s", code, exc)
        return {day: prices[day] for day in days if day in prices}

    def analyze_syndicate(self, stock_id: str, lookback_days: int = 15) -> dict[str, Any]:
        if type(lookback_days) is not int or not 1 <= lookback_days <= 252:
            raise ValueError("lookback_days must be an integer from 1 through 252")
        code = str(stock_id).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        security = self.master.lookup(code)
        report = {
            "stock_id": code, "name": security.name if security else code,
            "sector": security.sector if security else None,
            "has_data": False, "reason": "NO_RANKINGS", "requested_sessions": lookback_days,
            "trade_dates_analyzed": 0, "trade_dates": [], "branch_count": 0, "leaders": [],
            "latest_date": None, "spot_price": None, "daily": [],
            "pair_screen": {
                "minimum_common_sessions": MIN_PAIRED_DAYS, "minimum_both_buying": MIN_SHARED_BUYS,
                "minimum_correlation": MIN_CORRELATION, "max_candidates": MAX_CANDIDATES,
                "comparable_pairs": 0, "common_sessions": None, "both_buying": None, "correlation": None,
            },
            "syndicate_name": None, "syndicate_type": None, "syndicate_member_count": 0, "members": [],
            "observed_net_lots": None, "net_buy_weighted_close": None, "close_gap_pct": None,
            "priced_sessions": 0, "pair_available": False, "summary": None,
            # Deprecated fields. Rankings cannot establish accounts, ownership,
            # trading intent, inventory, fill prices or investment returns.
            "has_pseudo_foreign": None, "pseudo_foreign_seats": [],
            "total_inventory_lots": None, "holding_pct": None, "syndicate_vwap": None,
            "unrealized_pnl_pct": None, "lifecycle_phase": None, "phase_label": None,
            "phase_desc": None, "tactics_guidance": None, "intraday_defense": {},
        }
        try:
            flows = _read_rankings(self.mkt_db_path, code, lookback_days)
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning("Branch ranking unavailable for %s: %s", code, exc)
            return {**report, "reason": "INVALID_RANKINGS"}
        if not flows:
            return report

        totals = {key: sum(rows.values()) for key, rows in flows.items()}
        ranked = sorted(flows, key=lambda key: (-totals[key], key))

        def describe(key: Branch) -> dict:
            return {"id": key[0], "name": key[1], "net_lots": totals[key], "observations": len(flows[key])}

        net, buys, sells, counts = Counter(), Counter(), Counter(), Counter()
        for observations in flows.values():
            for day, lots in observations.items():
                counts[day] += 1
                net[day] += lots
                buys[day] += max(0, lots)
                sells[day] += max(0, -lots)
        days = sorted(counts)
        prices = self._closes(code, days)
        report.update({
            "has_data": True, "reason": None, "trade_dates_analyzed": len(days), "trade_dates": days,
            "latest_date": days[-1], "spot_price": prices.get(days[-1]),
            "leaders": [describe(k) for k in ranked if totals[k] > 0][:5],
            "branch_count": len(flows), "observed_net_lots": sum(net.values()),
            "priced_sessions": len(prices),
            "daily": [{"date": d, "branches": counts[d], "net_buy_lots": buys[d],
                       "net_sell_lots": sells[d], "net_lots": net[d]} for d in days],
            "summary": f"{days[0]} 至 {days[-1]}，共 {len(days)} 個交易日、{len(flows)} 個上榜分點。",
        })
        # A descriptive closing-price reference over all ranked net buyers.
        # Neither today's price nor a later quote can fill a historical gap.
        weight = sum(buys.values())
        if weight > 0 and all(d in prices for d in days if buys[d]):
            reference = math.fsum(prices[d] * buys[d] for d in days if buys[d]) / weight
            report["net_buy_weighted_close"] = round(reference, 2)
            if days[-1] in prices:
                report["close_gap_pct"] = round((prices[days[-1]] / reference - 1) * 100, 3)
        best, compared = _strongest_pair(flows, ranked)
        screen = report["pair_screen"]
        screen["comparable_pairs"] = compared
        if best:
            report.update({
                "pair_available": True, "syndicate_member_count": 2,
                "syndicate_name": "上榜分點淨額相關", "syndicate_type": "OBSERVED_FLOW_CORRELATION",
                "members": [describe(key) for key in best["keys"]],
            })
            screen.update({
                "correlation": round(best["r"], 5), "common_sessions": len(best["dates"]),
                "both_buying": best["both_buying"], "paired_dates": best["dates"],
            })
        else:
            report["reason"] = "NO_MATCHING_PAIR" if compared else "INSUFFICIENT_PAIRED_OBSERVATIONS"
        return report


whale_syndicate_engine = WhaleSyndicateEngine.get()

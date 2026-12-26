"""Descriptive direction matches following published branch rankings.

A net buy is a match if the close rises over the next five observed bars.
A net sale is a match if it falls. These overlapping, selected events are
neither identified accounts nor independently executed trades.
"""
from __future__ import annotations

from datetime import date
import logging
import math
from pathlib import Path
import sqlite3
from typing import Any

from core.db_helper import db_session
from core.whale_syndicate_engine import INST_DB_PATH, MKT_DB_PATH, _read_rankings

logger = logging.getLogger(__name__)
HORIZON = 5
MIN_NET_LOTS = 40
MIN_EVENTS = 5


class BrokerWinRateEngine:
    """Historical name retained for the terminal and API clients."""

    _instance = None

    @classmethod
    def get(cls) -> "BrokerWinRateEngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, mkt_db_path: Path | None = None, inst_db_path: Path | None = None):
        self.mkt_db_path = Path(mkt_db_path or MKT_DB_PATH)
        self.inst_db_path = Path(inst_db_path or INST_DB_PATH)

    def _quotes(self, code: str) -> tuple[list[str], list[float | None]]:
        if self.inst_db_path == INST_DB_PATH:
            from core.data_provider import DataProvider
            # Use one continuous source. Never splice differently adjusted prices.
            bars = DataProvider.get_cached_close_series(code, days=10000)
            if bars:
                return bars
        if not self.inst_db_path.is_file():
            return [], []
        with db_session(self.inst_db_path, readonly=True) as con:
            rows = con.execute(
                "SELECT date, close FROM daily_quotes WHERE code=? ORDER BY date", (code,)
            ).fetchall()
        days, prices = [], []
        for day, price in rows:
            if date.fromisoformat(str(day)).isoformat() != day or (days and day <= days[-1]):
                raise ValueError("Invalid quote calendar")
            days.append(day)
            valid = type(price) in (int, float) and math.isfinite(price) and price > 0
            prices.append(float(price) if valid else None)
        return days, prices

    def analyze_stock_brokers(self, stock_id: str, lookback_events: int = 20) -> dict[str, Any]:
        if type(lookback_events) is not int or not 1 <= lookback_events <= 252:
            raise ValueError("lookback_events must be an integer from 1 through 252")
        code = str(stock_id).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        result = {
            "stock_id": code, "has_data": False, "reason": "NO_RANKINGS",
            "horizon_bars": HORIZON, "minimum_net_lots": MIN_NET_LOTS,
            "minimum_events": MIN_EVENTS, "lookback_events": lookback_events,
            "total_analyzed_brokers": 0, "ranked_branches": 0, "pending_events": 0,
            "missing_price_events": 0, "completed_events": 0, "last_price_date": None,
            "winner_brokers": [], "loser_brokers": [], "profiles": [], "summary": None,
        }
        try:
            flows = _read_rankings(self.mkt_db_path, code, -1)
            if not flows:
                return result
            days, closes = self._quotes(code)
        except (OSError, ValueError, sqlite3.Error) as exc:
            logger.warning("Branch event study unavailable for %s: %s", code, exc)
            return {**result, "reason": "INVALID_HISTORY"}
        result["ranked_branches"] = len(flows)
        if not days:
            return {**result, "reason": "NO_PRICES"}
        result["last_price_date"] = days[-1]
        positions = {day: i for i, day in enumerate(days)}
        profiles = []
        for (broker_id, name), samples in flows.items():
            events = []
            for day, net in samples.items():
                if abs(net) < MIN_NET_LOTS:
                    continue
                start = positions.get(day)
                if start is None or closes[start] is None:
                    result["missing_price_events"] += 1
                    continue
                end = start + HORIZON
                if end >= len(closes):
                    result["pending_events"] += 1
                    continue
                if None in closes[start:end + 1]:
                    result["missing_price_events"] += 1
                    continue
                signed = (closes[end] / closes[start] - 1) * (100 if net > 0 else -100)
                if not math.isfinite(signed):
                    result["missing_price_events"] += 1
                    continue
                events.append((day, days[end], net, signed))
            window = events[-lookback_events:]
            n = len(window)
            result["completed_events"] += n
            if n < MIN_EVENTS:
                continue
            hits = sum(row[3] > 0 for row in window)
            hit_rate = 100 * hits / n
            profiles.append({
                "broker_id": broker_id, "broker_name": name, "total_trades": n,
                "wins": hits, "win_rate_pct": round(hit_rate, 1),
                "avg_return_pct": round(math.fsum(row[3] for row in window) / n, 2),
                "total_net_lots": sum(row[2] for row in window),
                "first_event": window[0][0], "last_event": window[-1][0],
                "last_outcome": window[-1][1],
                "tag": "GE60" if hit_rate >= 60 else "LE40" if hit_rate <= 40 else "INTERMEDIATE",
            })
        if not profiles:
            return {**result, "reason": "INSUFFICIENT_COMPLETED_EVENTS"}
        profiles.sort(key=lambda x: (-x["total_trades"], x["broker_id"], x["broker_name"]))
        high = sorted((p for p in profiles if p["tag"] == "GE60"), key=lambda x: -x["win_rate_pct"])
        low = sorted((p for p in profiles if p["tag"] == "LE40"), key=lambda x: x["win_rate_pct"])
        return {
            **result, "has_data": True, "reason": None, "total_analyzed_brokers": len(profiles),
            "profiles": profiles[:10], "winner_brokers": high[:5], "loser_brokers": low[:5],
            "summary": f"{len(profiles)} 個分點具備至少 {MIN_EVENTS} 筆完整的 {HORIZON} 根收盤價變動樣本。",
        }


broker_win_rate_engine = BrokerWinRateEngine.get()

# -*- coding: utf-8 -*-
"""
core/dividend_calendar.py
Taiwan Stock Dividend Calendar & Discontinuity Offset Engine

Functions:
1. Detect ex-dividend dates and payout per share from raw vs adjusted closes.
2. Neutralize artificial ex-dividend gaps in SMC (exempt from Bearish FVG / BOS).
3. Offset historical support levels (POC, HVN, MA) to match unadjusted order-book.
"""

from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass

@dataclass
class DividendEvent:
    ex_date: str                 # YYYY-MM-DD
    dividend_per_share: float     # TWD
    prev_close: float            # Pre-ex close
    ex_open: float               # Ex-date open
    ratio_drop_pct: float        # Payout / prev_close %
    is_stock_dividend: bool = False

class DividendCalendar:
    """Dividend Event & Microstructure Offset Engine"""

    _EVENTS_CACHE: Dict[str, List[DividendEvent]] = {}

    @classmethod
    def fetch_events_for_symbol(cls, symbol: str, range_: str = "1y") -> List[DividendEvent]:
        clean_sym = symbol.upper().strip()
        if not clean_sym.endswith(('.TW', '.TWO')):
            clean_sym += '.TW'
        if clean_sym in cls._EVENTS_CACHE:
            return cls._EVENTS_CACHE[clean_sym]

        import urllib.request, json
        from datetime import datetime, timezone
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{clean_sym}?interval=1d&range={range_}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.load(r)
            res = d["chart"]["result"][0]
            ts = res.get("timestamp", [])
            dates = [datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") for t in ts]
            adj = res["indicators"].get("adjclose", [{}])[0].get("adjclose", [])
            q = res["indicators"]["quote"][0]
            raw_c = q.get("close", [])
            raw_o = q.get("open", [])
            events = cls.detect_dividend_events(dates, raw_c, adj, raw_o)
            cls._EVENTS_CACHE[clean_sym] = events
            return events
        except Exception:
            if clean_sym.endswith('.TW'):
                alt_sym = clean_sym.replace('.TW', '.TWO')
                try:
                    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{alt_sym}?interval=1d&range={range_}"
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        d = json.load(r)
                    res = d["chart"]["result"][0]
                    ts = res.get("timestamp", [])
                    dates = [datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") for t in ts]
                    adj = res["indicators"].get("adjclose", [{}])[0].get("adjclose", [])
                    q = res["indicators"]["quote"][0]
                    raw_c = q.get("close", [])
                    raw_o = q.get("open", [])
                    events = cls.detect_dividend_events(dates, raw_c, adj, raw_o)
                    cls._EVENTS_CACHE[clean_sym] = events
                    return events
                except Exception:
                    pass
        cls._EVENTS_CACHE[clean_sym] = []
        return []

    @staticmethod
    def detect_dividend_events(
        dates: List[str],
        raw_close: List[float],
        adj_close: List[float],
        raw_open: Optional[List[float]] = None
    ) -> List[DividendEvent]:
        events: List[DividendEvent] = []
        n = min(len(dates), len(raw_close), len(adj_close))
        if n < 2:
            return events

        for i in range(1, n):
            c0, a0 = raw_close[i - 1], adj_close[i - 1]
            c1, a1 = raw_close[i], adj_close[i]

            if not c0 or not a0 or not c1 or not a1 or c0 <= 0 or c1 <= 0:
                continue

            r0 = a0 / c0
            r1 = a1 / c1

            if abs(r1 - r0) > 0.0025 and r1 > r0:
                implied_div = c0 * (1.0 - r0 / r1)
                drop_pct = (implied_div / c0) * 100.0
                op = raw_open[i] if raw_open and i < len(raw_open) and raw_open[i] else c1

                events.append(DividendEvent(
                    ex_date=dates[i],
                    dividend_per_share=round(implied_div, 2),
                    prev_close=round(c0, 2),
                    ex_open=round(op, 2),
                    ratio_drop_pct=round(drop_pct, 2),
                    is_stock_dividend=(drop_pct > 15.0)
                ))

        return events

    @staticmethod
    def is_ex_dividend_gap(
        gap_date: str,
        gap_size: float,
        events: List[DividendEvent],
        tolerance_pct: float = 0.35
    ) -> Optional[DividendEvent]:
        for ev in events:
            if ev.ex_date == gap_date:
                if abs(gap_size - ev.dividend_per_share) <= max(0.5, ev.dividend_per_share * tolerance_pct):
                    return ev
                return ev
        return None

    @staticmethod
    def sanitize_fvgs_for_dividends(
        bearish_fvgs: List[Dict[str, Any]],
        events: List[DividendEvent]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        valid_fvgs = []
        neutralized_fvgs = []
        ex_dates = {ev.ex_date: ev for ev in events}

        for fvg in bearish_fvgs:
            fvg_date = fvg.get("date", "")
            if fvg_date in ex_dates:
                ev = ex_dates[fvg_date]
                fvg_copy = dict(fvg)
                fvg_copy["neutral_reason"] = f"除權息人為斷層 (每股配息 {ev.dividend_per_share} 元)，非主力結構性賣壓"
                neutralized_fvgs.append(fvg_copy)
            else:
                valid_fvgs.append(fvg)

        return valid_fvgs, neutralized_fvgs

    @staticmethod
    def offset_historical_price_to_raw(
        historical_price: float,
        historical_date: str,
        current_date: str,
        events: List[DividendEvent]
    ) -> float:
        total_div = 0.0
        for ev in events:
            if historical_date < ev.ex_date <= current_date:
                total_div += ev.dividend_per_share
        return round(max(0.01, historical_price - total_div), 2)


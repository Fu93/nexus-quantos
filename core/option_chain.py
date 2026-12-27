"""One TXO trading session and expiry with observed settlements and open interest."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from statistics import median

from core.db_helper import db_session
from core.forming_bar_fix import settled_session
from core.market_beta import finite
from core.market_time import parse_as_of_date
from core.options_greeks_engine import OptionsGreeksEngine
from core.trading_calendar import has_calendar_coverage, is_trading_day

REFERENCE = Path(__file__).resolve().parents[1] / "examples" / "txo_index_reference.json"
REFERENCE_DIGEST = "1c6f36d2c731ca21256818d07b1f270862001bf8ae20abec9b2f0a2f8250249f"
RATE = .016  # Annual continuously compounded scenario rate, disclosed with each estimate.


class OptionDataError(ValueError):
    """The requested chain or an input cannot be verified."""


@dataclass(frozen=True)
class Quote:
    strike: float
    side: str
    volume: int
    oi: int | None
    settlement: float | None


@dataclass(frozen=True)
class Chain:
    day: str
    code: str
    expiry: str
    days: int
    quotes: dict[float, dict[str, Quote]]
    series: list[dict]
    spot: float | None
    spot_source: str
    forward: float | None
    forward_source: str
    rate: float
    parity_pairs: int
    report: dict | None = None

    @property
    def tau(self):
        return self.days / 365.

    def metadata(self):
        return {
            "trade_date": self.day, "contract_month": self.code, "expiry_date": self.expiry,
            "days_to_expiry": self.days, "tau_years": self.tau, "rate": self.rate,
            "spot_index": self.spot, "spot_source": self.spot_source, "forward_price": self.forward,
            "forward_source": self.forward_source, "parity_pairs": self.parity_pairs,
            "strike_count": len(self.quotes), "available_series": self.series,
            "premium_source": "TAIFEX_SETTLEMENT", "scenario_only": True,
            "report_source": self.report["source"] if self.report else "LOCAL_SNAPSHOT",
            "session_report": self.report,
        }


def reference_close(day: str):
    """An options-only reference must never extend the scanner's index series."""
    from core.paths import FROZEN_DEMO

    if FROZEN_DEMO:
        try:
            payload = json.loads(REFERENCE.read_text(encoding="utf-8"))
            if hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest() != REFERENCE_DIGEST:
                return None
            row = payload["row"]
            year, month, dom = map(int, row[0].split("/"))
            if date(year + 1911, month, dom).isoformat() != day:
                return None
            return float(row[4].replace(",", ""))
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            return None
    from core.risk_inputs import dated_index_close

    try:
        stamp, close = dated_index_close(through=day)
    except (OSError, ValueError, TypeError, RuntimeError):
        return None
    return close if stamp == day else None


def _session_report(con, rows):
    """Older databases have rows only. Never claim independent checks for those rows."""
    if not rows or not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='taifex_options_reports'"
    ).fetchone():
        return None
    report = con.execute(
        """SELECT source, row_count, call_volume, put_volume, call_oi, put_oi, fetched_at, chain_digest
           FROM taifex_options_reports WHERE trade_date=?""", (rows[0][0],)
    ).fetchone()
    if not report:
        return None

    from core.taifex_public import chain_digest

    try:
        totals = tuple(sum(r[index] for r in rows if r[4] == side)
                       for index in (5, 6) for side in ("Call", "Put"))
        if (report[0] not in ("TAIFEX_OPENAPI", "TAIFEX_DAILY_HTML")
                or report[1] != len(rows) or report[2:6] != totals
                or report[7] != chain_digest(rows)):
            raise OptionDataError("OPTION_REPORT_MISMATCH")
    except (ValueError, TypeError) as exc:
        raise OptionDataError("OPTION_REPORT_MISMATCH") from exc
    return dict(zip(("source", "rows", "call_volume", "put_volume", "call_oi", "put_oi",
                     "fetched_at", "chain_digest"), report))


def _rows(path, as_of):
    cutoff = settled_session()
    try:
        day = parse_as_of_date(as_of) if as_of is not None else cutoff
    except ValueError as exc:
        raise OptionDataError("INVALID_OPTION_DATE") from exc
    if day > cutoff or not has_calendar_coverage(day) or not is_trading_day(day):
        raise OptionDataError("INVALID_OPTION_DATE")
    if not Path(path).is_file():
        raise OptionDataError("NO_OPTION_DATABASE")
    try:
        with db_session(str(path), readonly=True) as con:
            con.execute("BEGIN")
            rows = con.execute(
                """SELECT trade_date, contract_month, expiry_date, strike, option_type,
                          volume, open_interest, settlement_price
                   FROM taifex_options_daily
                   WHERE trade_date = (SELECT MAX(trade_date) FROM taifex_options_daily WHERE trade_date <= ?)
                   ORDER BY contract_month, strike, option_type""",
                (day.isoformat(),),
            ).fetchall()
            report = _session_report(con, rows)
    except sqlite3.Error as exc:
        raise OptionDataError("OPTION_HISTORY_UNAVAILABLE") from exc
    if not rows or (as_of is not None and rows[0][0] != day.isoformat()):
        raise OptionDataError("NO_OPTIONS_FOR_SESSION")
    try:
        stamp = parse_as_of_date(rows[0][0])
    except ValueError as exc:
        raise OptionDataError("INVALID_OPTION_DATE") from exc
    if not has_calendar_coverage(stamp) or not is_trading_day(stamp):
        raise OptionDataError("INVALID_OPTION_DATE")
    return stamp, rows, report


def _contracts(day, rows):
    names, by_code = {}, {}
    for _, code, raw_date, strike, side, volume, oi, price in rows:
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}(?:[WF][1-5])?", code):
            raise OptionDataError("INVALID_OPTION_CONTRACT")
        try:
            if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", str(raw_date)):
                raise ValueError("Not an expiration date")
            expiry = date.fromisoformat(str(raw_date))
        except ValueError as exc:
            raise OptionDataError("INVALID_OPTION_EXPIRY") from exc
        if expiry <= day:
            continue
        if names.setdefault(code, expiry) != expiry:
            raise OptionDataError("INCONSISTENT_EXPIRY")
        if side not in ("Call", "Put") or not finite(strike) or strike <= 0:
            raise OptionDataError("INVALID_OPTION_STRIKE")
        if type(volume) is not int or volume < 0 or (oi is not None and (type(oi) is not int or oi < 0)):
            raise OptionDataError("INVALID_OPTION_COUNTS")
        if price is not None and (not finite(price) or price < 0):
            raise OptionDataError("INVALID_OPTION_PREMIUM")
        pair = by_code.setdefault(code, {}).setdefault(float(strike), {})
        if side in pair:
            raise OptionDataError("DUPLICATE_OPTION")
        pair[side] = Quote(float(strike), side, volume, oi, float(price) if price else None)

    series = [{
        "code": code, "expiry": expiry.isoformat(), "days": (expiry - day).days,
        "volume": sum(q.volume for row in by_code[code].values() for q in row.values()),
    } for code, expiry in names.items()]
    series.sort(key=lambda row: (-row["volume"], row["days"], row["code"]))
    return series, by_code


def load_chain(path, *, as_of=None, expiry=None, days=None, spot=None, forward=None, tau=None, rate=RATE):
    """Select one non-expired series. A supplied maturity must match a recorded contract."""
    if days is not None and (type(days) is not int or days <= 0):
        raise OptionDataError("INVALID_OPTION_MATURITY")
    if tau is not None and (not finite(tau) or tau <= 0):
        raise OptionDataError("INVALID_OPTION_MATURITY")
    if not finite(rate) or abs(rate) > 1:
        raise OptionDataError("INVALID_OPTION_RATE")
    if any(x is not None and (not finite(x) or x <= 1000.) for x in (spot, forward)):
        raise OptionDataError("INVALID_OPTION_REFERENCE")
    if spot is not None and forward is not None:
        raise OptionDataError("AMBIGUOUS_OPTION_REFERENCE")
    day, rows, report = _rows(path, as_of)
    series, chains = _contracts(day, rows)
    chosen = next((s for s in series if
                   expiry in (None, "TXO_NEAR", s["code"], s["expiry"])
                   and days in (None, s["days"])
                   and (tau is None or math.isclose(tau, s["days"]/365., rel_tol=1e-8))), None)
    if chosen is None:
        raise OptionDataError("NO_MATCHING_EXPIRY")
    quotes = chains[chosen["code"]]
    if any(set(pair) != {"Call", "Put"} for pair in quotes.values()):
        raise OptionDataError("INCOMPLETE_OPTION_PAIRS")
    factor = math.exp(rate * chosen["days"] / 365.)
    manual = spot is not None
    if not manual:
        spot = reference_close(day.isoformat())
    spot_source = "USER_SCENARIO" if manual else "TWSE_CLOSE" if spot else "DATA_UNAVAILABLE"
    parity_pairs = 0
    if forward is not None:
        source = "USER_FORWARD"
    elif manual:
        forward = spot * factor
        source = "USER_SPOT_ZERO_DIVIDEND"
    else:
        # Select nearby puts and calls with trades on both sides. The paired
        # settlement difference is more robust than the last asynchronous trade.
        candidates = []
        for k, pair in quotes.items():
            call, put = pair["Call"], pair["Put"]
            if not (call.volume and put.volume and call.settlement and put.settlement):
                continue
            spread = call.settlement - put.settlement
            try:
                implied = OptionsGreeksEngine.extract_forward_from_parity(
                    k, call.settlement, put.settlement, chosen["days"] / 365., rate
                )
            except ValueError:
                continue
            candidates.append((abs(spread), k, implied))
        nearest = sorted(candidates)[:5]
        parity_pairs = len(nearest)
        forward = median(x[2] for x in nearest) if parity_pairs >= 3 else None
        source = "PUT_CALL_PARITY" if forward else "DATA_UNAVAILABLE"
    if forward is not None and (not finite(forward) or forward <= 0):
        raise OptionDataError("INVALID_OPTION_FORWARD")
    return Chain(day.isoformat(), chosen["code"], chosen["expiry"], chosen["days"],
                 quotes, series, spot, spot_source, forward, source, float(rate), parity_pairs, report)

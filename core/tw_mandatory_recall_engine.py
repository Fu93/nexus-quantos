"""Scenario dates for a Taiwan credit short, distinct from securities lending.

Company Act Art. 165 counts the AGM date. TWSE margin rules Art. 76 count
scheduled sessions, with exceptions for settlement around Lunar New Year.
Exchange notices take precedence over a calculation. A suspension specific
to one security and a market-wide emergency closure are different events.
"""
from __future__ import annotations

from datetime import date, timedelta
import math

from core.market_time import market_today
from core.trading_calendar import (
    has_calendar_coverage, is_extraordinary_closure, is_trading_day, next_trading_day,
    settlement_only_days,
)

_ISO = date.fromisoformat
_ONE = timedelta(days=1)


def _require_coverage(day):
    if not has_calendar_coverage(day):
        raise ValueError("CALENDAR_UNAVAILABLE")
    return day


def checked_date(raw: str) -> date:
    """Reject dates with trailing time, bad months or unverified years."""
    try:
        day = _ISO(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("INVALID_DATE") from exc
    if day.isoformat() != raw:
        raise ValueError("INVALID_DATE")
    return _require_coverage(day)


def _is_trading_day(day: date) -> bool:
    return is_trading_day(_require_coverage(day))


def add_trading_days(start_date: date, n: int) -> date:
    """Move by actual stock sessions, excluding the starting day."""
    _require_coverage(start_date)
    if type(n) is not int:
        raise ValueError("INVALID_SESSION_COUNT")
    day = start_date
    step = _ONE if n > 0 else -_ONE
    for _ in range(abs(n)):
        day += step
        while not _is_trading_day(day):
            day += step
    return day


def scheduled_session(day: date) -> bool:
    """Return the ex ante exchange schedule before extraordinary closures."""
    return _is_trading_day(day) or is_extraordinary_closure(day)


def effective_recall_date(scheduled: date) -> date:
    """TWSE disaster FAQ, Q4. Only an affected repayment date moves."""
    if _is_trading_day(scheduled):
        return scheduled
    if is_extraordinary_closure(scheduled):
        return add_trading_days(scheduled, 1)
    raise ValueError("RECALL_OUTSIDE_SESSION")


def _lunar_exception(closure: date) -> tuple[date, ...]:
    """Extra dates counted as business days under Art. 76 paragraph 2."""
    if closure.month > 3:
        return ()
    pair = settlement_only_days(closure.year)
    if not pair:
        raise ValueError("SETTLEMENT_CALENDAR_UNAVAILABLE")
    first, second = pair
    reopen = next_trading_day(second)
    if closure == second:
        return (first,)
    if second < closure <= reopen:
        return pair
    if reopen < closure <= next_trading_day(reopen):
        return (first,)
    return ()


def _last_voting_purchase(closure: date) -> date:
    # A T+2 settlement must finish BEFORE the book closes. The first two
    # settlement dates prior to closure can settle an earlier purchase.
    day = closure
    count = 0
    while True:
        day -= _ONE
        trade = _is_trading_day(day)
        pair = settlement_only_days(day.year) if day.month in (1, 2) else ()
        if day.month in (1, 2) and not pair:
            raise ValueError("SETTLEMENT_CALENDAR_UNAVAILABLE")
        if count >= 2 and trade:
            return day
        if trade or day in pair:
            count += 1


def _schedule(closure: date, event: str) -> dict:
    # Confirm which *published* trading calendar applies. The history of
    # actual trades alone cannot distinguish a planned holiday from a storm.
    if not settlement_only_days(closure.year):
        raise ValueError("SETTLEMENT_CALENDAR_UNAVAILABLE")
    special = _lunar_exception(closure)
    preceding = []
    day = closure
    while len(preceding) < 7:
        day -= _ONE
        if day.year != closure.year and not settlement_only_days(day.year):
            raise ValueError("SETTLEMENT_CALENDAR_UNAVAILABLE")
        if scheduled_session(day) or day in special:
            preceding.append(day)
    start, end = preceding[5], preceding[2]
    effective = effective_recall_date(start)
    return {
        "basis": "USER_SCENARIO", "event_type": event,
        "book_closure_start_date": closure.isoformat(),
        "scheduled_recall_date": start.isoformat(),
        "last_recall_date": effective.isoformat(),
        "emergency_deferral": start != effective,
        "halt_short_selling_date": start.isoformat(),
        "halt_short_selling_end_date": end.isoformat(),
        "counted_settlement_dates": [d.isoformat() for d in special],
        "regulatory_basis": "TWSE_MARGIN_ART_76",
    }


def remaining_sessions(as_of: date, deadline: date) -> tuple[str, int | None]:
    """At the supplied close. A due date is distinct from a past deadline."""
    _require_coverage(as_of)
    if not _is_trading_day(deadline):
        raise ValueError("RECALL_OUTSIDE_SESSION")
    if deadline < as_of:
        return "PAST", None
    if deadline == as_of:
        return "DUE_DATE", 0
    day = as_of
    count = 0
    while day < deadline:
        day += _ONE
        count += int(_is_trading_day(day))
    return "UPCOMING", count


def _shares(value, *, positive=False, whole=False):
    if value is None:
        return None
    if (type(value) not in (int, float) or not 0 <= value <= 10**16
            or not math.isfinite(value) or (positive and value < 1)
            or (whole and int(value) != value)):
        raise ValueError("INVALID_SHARE_QUANTITY")
    return value


class TaiwanMandatoryRecallEngine:
    """Applies to eligible credit shorts under the stated event assumptions."""

    @classmethod
    def derive_agm_recall_schedule(cls, agm_date_str: str) -> dict:
        """Public company AGM only. Excludes extraordinary meetings."""
        agm = checked_date(agm_date_str)
        closure = _require_coverage(agm - timedelta(days=59))
        return {
            **_schedule(closure, "ANNUAL_GENERAL_MEETING"),
            "agm_date": agm.isoformat(),
            "last_spot_buy_for_voting": _last_voting_purchase(closure).isoformat(),
            "book_closure_basis": "COMPANY_ACT_ART_165_INCLUSIVE",
        }

    @classmethod
    def derive_ex_dividend_recall_schedule(cls, ex_dividend_record_date_str: str) -> dict:
        """Input is the FIRST day of book closure, never the ex-date or record date."""
        return _schedule(checked_date(ex_dividend_record_date_str), "EX_DIVIDEND_OR_RIGHTS")

    @classmethod
    def calculate_true_squeeze_index(
        cls, symbol: str, margin_short_balance_shares: int | None,
        sbl_short_balance_shares: int | None, free_float_shares: int | None,
        adv_20d_shares: float | None, last_recall_date_str: str, as_of_date_str: str | None = None,
    ) -> dict:
        """Legacy API. Expose quantities and ratios without an uncalibrated score.

        The ratio is an illustration assuming the whole reported credit short
        were to close through purchases over the remaining sessions. SBL
        balances, lending arrangements and private repayments are separate.
        """
        as_of = checked_date(as_of_date_str if as_of_date_str is not None else market_today().isoformat())
        deadline = checked_date(last_recall_date_str)
        state, days = remaining_sessions(as_of, deadline)
        short = _shares(margin_short_balance_shares, whole=True)
        sbl = _shares(sbl_short_balance_shares, whole=True)
        free = _shares(free_float_shares, positive=True, whole=True)
        adv = _shares(adv_20d_shares, positive=True)
        coverage = short / adv if short is not None and adv is not None else None
        pace = 100 * coverage / days if coverage is not None and days else None
        return {
            "symbol": str(symbol), "as_of_date": as_of.isoformat(),
            "last_recall_date": deadline.isoformat(), "deadline_status": state,
            "days_to_cover_trading_days": days,
            "margin_short_balance_shares": short, "sbl_short_balance_shares": sbl,
            "adv_20d_shares": adv, "free_float_shares": free,
            "margin_short_float_pct": 100 * short / free if short is not None and free else None,
            "sbl_float_pct": 100 * sbl / free if sbl is not None and free else None,
            "margin_short_coverage_days": coverage, "hypothetical_daily_adv_pct": pace,
            "true_squeeze_index": None, "squeeze_regime": None, "basis": "CREDIT_ONLY_SCENARIO",
        }

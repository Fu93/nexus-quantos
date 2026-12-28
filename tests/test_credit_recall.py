"""Exchange schedules are distinct from trading sessions and market pressure."""
from datetime import date

import pytest

from core import trading_calendar as calendar
from core.tw_mandatory_recall_engine import (
    TaiwanMandatoryRecallEngine as Engine, add_trading_days, checked_date, effective_recall_date,
    remaining_sessions, scheduled_session,
)


def test_company_act_165_agm_counts_the_day_of_meeting():
    # Published 2330 AGM and BFI84U2, TWSE 2026.
    schedule = Engine.derive_agm_recall_schedule("2026-06-04")
    assert schedule["book_closure_start_date"] == "2026-04-06"
    assert schedule["last_recall_date"] == schedule["halt_short_selling_date"] == "2026-03-26"
    assert schedule["halt_short_selling_end_date"] == "2026-03-31"
    assert schedule["last_spot_buy_for_voting"] == "2026-03-31"
    # TWSE Academy example. The T+2 settlement must precede April 30.
    june = Engine.derive_agm_recall_schedule("2024-06-28")
    assert june["book_closure_start_date"] == "2024-04-30"
    assert june["last_spot_buy_for_voting"] == "2024-04-25"
    assert june["basis"] == "USER_SCENARIO"


@pytest.mark.parametrize("closure, start, through, exceptions", [
    ("2026-02-12", "2026-02-04", "2026-02-09", []),
    ("2026-02-13", "2026-02-05", "2026-02-10", [12]),
    ("2026-02-14", "2026-02-06", "2026-02-11", [12, 13]),
    ("2026-02-23", "2026-02-06", "2026-02-11", [12, 13]),
    ("2026-02-24", "2026-02-06", "2026-02-11", [12]),
    ("2026-02-25", "2026-02-06", "2026-02-11", []),
])
def test_article_76_lunar_new_year_exceptions(closure, start, through, exceptions):
    schedule = Engine.derive_ex_dividend_recall_schedule(closure)
    assert schedule["scheduled_recall_date"] == schedule["last_recall_date"] == start
    assert schedule["halt_short_selling_end_date"] == through
    assert schedule["counted_settlement_dates"] == [f"2026-02-{n}" for n in exceptions]


def test_emergency_closure_only_defers_the_affected_deadline():
    # Published 006208 halt. Never reconstruct it by skipping a typhoon
    # which happened after the original schedule was set.
    july = date(2026, 7, 10)
    assert calendar.is_extraordinary_closure(july)
    assert scheduled_session(july) and not calendar.is_trading_day(july)
    assert effective_recall_date(july) == date(2026, 7, 13)
    assert effective_recall_date(date(2026, 10, 23)) == date(2026, 10, 27)
    assert add_trading_days(date(2026, 7, 20), -6) == date(2026, 7, 9)
    scenario = Engine.derive_ex_dividend_recall_schedule("2026-07-20")
    assert scenario["scheduled_recall_date"] == "2026-07-10"
    assert scenario["last_recall_date"] == "2026-07-13"
    assert scenario["emergency_deferral"]
    prior = Engine.derive_ex_dividend_recall_schedule("2026-07-17")
    assert prior["last_recall_date"] == "2026-07-09"
    assert prior["halt_short_selling_end_date"] == "2026-07-14"
    assert not prior["emergency_deferral"]
    with pytest.raises(ValueError, match="OUTSIDE_SESSION"):
        effective_recall_date(date(2026, 7, 11))


@pytest.mark.parametrize("day", ["2026-02-30", "2026-04-03T12:00", "20260403", "2026-01-09z",
                                 "2020-06-12", "2013-01-10", "2028-04-20", "", None])
def test_bad_input_or_missing_calendar(day):
    with pytest.raises(ValueError):
        Engine.derive_agm_recall_schedule(day)
    with pytest.raises(ValueError):
        Engine.derive_ex_dividend_recall_schedule(day)


def test_never_fall_back_to_weekdays_for_missing_session_data(monkeypatch):
    with pytest.raises(ValueError):
        add_trading_days(date(2027, 12, 30), 1)
    with pytest.raises(ValueError):
        add_trading_days(date(2026, 3, 31), True)
    incomplete = {"extra_trading_days": [], "extra_holidays": ["2026-07-10"],
                  "extraordinary_closures": ["2026-07-09"]}
    with pytest.raises(ValueError):
        calendar._validate_config(incomplete)
    monkeypatch.setattr(calendar, "_cache", {"config": {}, "holidays": set(), "extra_trading": set()})
    with pytest.raises(ValueError, match="SETTLEMENT"):
        Engine.derive_agm_recall_schedule("2026-06-04")


def test_due_date_is_neither_a_future_session_nor_an_expired_deadline():
    due = checked_date("2026-07-13")
    assert remaining_sessions(date(2026, 7, 9), due) == ("UPCOMING", 1)
    assert remaining_sessions(due, due) == ("DUE_DATE", 0)
    assert remaining_sessions(date(2026, 7, 14), due) == ("PAST", None)
    with pytest.raises(ValueError, match="OUTSIDE_SESSION"):
        remaining_sessions(date(2026, 7, 9), date(2026, 7, 10))


def calculate(**kwargs):
    base = dict(symbol="2330", margin_short_balance_shares=24_000,
                sbl_short_balance_shares=12_676_514, free_float_shares=None,
                adv_20d_shares=1_200_000, as_of_date_str="2026-12-22",
                last_recall_date_str="2026-12-24")
    return Engine.calculate_true_squeeze_index(**{**base, **kwargs})


def test_days_of_volume_use_credit_shares_only():
    result = calculate()
    assert result["margin_short_coverage_days"] == 0.02
    assert result["hypothetical_daily_adv_pct"] == 1.0
    assert result["margin_short_float_pct"] is result["sbl_float_pct"] is None
    assert result["squeeze_regime"] is result["true_squeeze_index"] is None
    assert calculate(sbl_short_balance_shares=None)["hypothetical_daily_adv_pct"] == 1.0
    assert calculate(adv_20d_shares=None)["hypothetical_daily_adv_pct"] is None
    assert calculate(margin_short_balance_shares=0)["hypothetical_daily_adv_pct"] == 0
    assert calculate(margin_short_balance_shares=None)["margin_short_coverage_days"] is None
    assert calculate(as_of_date_str="2026-12-24")["hypothetical_daily_adv_pct"] is None
    assert calculate(as_of_date_str="2026-12-28")["hypothetical_daily_adv_pct"] is None


@pytest.mark.parametrize("bad", [
    {"adv_20d_shares": 0}, {"free_float_shares": 0}, {"margin_short_balance_shares": -1},
    {"sbl_short_balance_shares": float("nan")}, {"sbl_short_balance_shares": True},
    {"adv_20d_shares": float("inf")}, {"margin_short_balance_shares": 2.2},
    {"sbl_short_balance_shares": "1234"}, {"margin_short_balance_shares": 10**500},
])
def test_quantities_cannot_be_fabricated_or_silently_clipped(bad):
    with pytest.raises(ValueError):
        calculate(**bad)

"""Auction decisions must be reproducible before the next opening print."""
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from scripts import run_auction_study as study
from scripts.audit_auction_depth import concession, evaluate
from taiwan_strategy.backtest.engine import BacktestConfig, auction_risk, auction_slip, run_backtest

DAYS = list(pd.bdate_range("2024-01-02", periods=23).strftime("%Y-%m-%d"))
CFG = BacktestConfig(DAYS[20], DAYS[-1], initial_capital=10_000_000, max_positions=1,
                     commit_open=True, impact_scale=1., enable_circuit_breaker=False)


def trial(names=("1101", "2330"), opening=100., volume=2000000, tie=False, missing=False, split=False, stale=False):
    bars, proposals = {}, []
    for i, code in enumerate(names):
        prices = np.linspace(90. if i and not tie else 95., 100., 21).tolist() + [opening, opening]
        frame = pd.DataFrame([dict(date=d, open=p, low=p-1, close=p, high=p+1, volume=2000000, share_unit=1)
                              for d, p in zip(DAYS, prices)])
        if i:
            frame.loc[21, "volume"] = volume
            if missing:
                frame = frame.drop(21)
            if stale:
                frame = frame.drop(22)
            if split:
                frame.loc[21:, "share_unit"] = 2
        bars[code] = frame
        proposals.append(dict(stock_id=code, signal_date=DAYS[20], period="short", direction=1, atr=2.,
                              entry_price=100., confidence=78, stop_mult=2., industry="common"))
    signals = study.priorities(SimpleNamespace(bars=bars), pd.DataFrame(proposals))
    return run_backtest(CFG, signals.iloc[::-1], bars)


def test_permuting_symbols_cannot_change_economic_priority_or_order_size():
    initial, swapped = trial(), trial(("2330", "1101"))
    assert [r.trades[0].stock_id for r in (initial, swapped)] == ["2330", "1101"]
    assert initial.trades[0].pnl_net == swapped.trades[0].pnl_net
    assert {d["reason"] for d in trial(tie=True).decisions} == {"unresolved_tie"}


def test_reserved_orders_are_independent_of_tomorrows_open_and_final_volume():
    low, high, thin = trial(opening=96.), trial(opening=104.), trial(opening=104., volume=10000)
    assert low.decisions == high.decisions == thin.decisions
    order = high.decisions[0]
    assert order["order_shares"] == order["filled_shares"] > 0
    assert order["order_shares"] % 1000 == 0 and order["entry_date"] == DAYS[21]
    assert high.trades[0].entry_price == thin.trades[0].entry_price > low.trades[0].entry_price
    assert high.trades[0].cash_slippage_twd == 0
    assert high.trades[0].exit_price < high.trades[0].exit_reference


@pytest.mark.parametrize("args,reason", [
    (dict(missing=True), "missing_next_session_quote"), (dict(split=True), "split_transition"),
    (dict(opening=110.), "opening_queue_unknown"),
])
def test_no_recycling_of_a_failed_reservation(args, reason):
    result = trial(**args)
    assert not result.trades
    first, second = result.decisions
    assert first["order_shares"] > 0 and first["filled_shares"] == 0 and first["reason"] == reason
    assert second["reason"] == "position_cap" and second["order_shares"] == 0


def test_invalid_auction_combinations_fail_closed():
    for args in (dict(impact_scale=-1), dict(impact_scale=np.nan), dict(assume_opening_priority=True),
                 dict(skip_suspended=False), dict(entry_mode="T_close")):
        with pytest.raises(ValueError):
            replace(CFG, **args).validate()


def test_square_root_cost_split_units_tick_cap_and_unavailable_liquidity():
    bars = [dict(close=100., volume=2000, share_unit=1)] * 10 + [dict(close=50., volume=4000, share_unit=2)] * 10
    assert auction_risk(bars) == pytest.approx((200000, 0))
    assert auction_risk(bars[1:]) is None
    assert auction_slip((1e6, .02), 250000, 1, .001) == pytest.approx(.011)
    assert auction_slip((1e6, .02), 1000000, 1, .001) == pytest.approx(.021)
    assert auction_slip((1e6, .02), 1e8, 2, .001) == .05
    with pytest.raises(ValueError):
        auction_slip(None, 1000, 1, 0)


def test_visible_depth_and_issuer_holdout():
    assert concession([(100, 2), (101, 2)], 4) == pytest.approx(50.)
    assert concession([(100, 2)], 3) is None
    samples = [(str(i), 1, 2., 10. if hashlib.sha256(str(i).encode()).digest()[0] < 64 else 3.) for i in range(30)]
    result = evaluate(samples)
    assert result["fitted_scale"] == 1.5 and result["fitted"]["mae_bp"] == 7.
    with pytest.raises(ValueError):
        evaluate(samples[:1])


def test_published_experiments_match_cash_shares_controls_and_source_protocol():
    folder = study.SITE / "auction"
    report = json.loads((folder / "auction.js").read_text().split(" = ", 1)[1].removesuffix(";\n"))
    assert report["spec"] == hashlib.sha256(study.SPEC.read_bytes()).hexdigest()
    for name, digest in report["files"].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    assert report["summary"] == study.h.summarize(report["blocks"])
    controls = pd.read_csv(folder / "controls.csv")
    assert controls.shape[0] == 23 * 11
    assert controls.groupby("year").signals.nunique().eq(1).all()
    assert set(controls.arm) == set(report["comparison"])
    for key, rows in controls.groupby("arm"):
        scenario = report["comparison"][key]
        assert rows.year.tolist() == list(study.YEARS)
        assert rows.return_pct.tolist() == scenario["annual"]
        assert rows.return_pct.mean() == pytest.approx(scenario["mean"], abs=.000001)
        assert rows.first10.sum() == scenario["first10"] and rows.entries.sum() == scenario["entries"]
    for r in controls.itertuples():
        assert r.net_cents == (r.market_gross_cents - r.gap_cents - r.fixed_cents - r.impact_ticks_cents
                               - r.commission_cents - r.tax_cents)
        assert r.return_pct == pytest.approx((r.net_cents + r.open_net_cents) / r.capital, abs=1e-7)
        assert r.zero_recovery_pct == pytest.approx(r.return_pct - r.mark_cents / r.capital, abs=1e-7)
        if r.mark_cents:
            assert r.arm.startswith("seed_")
    orders = pd.read_csv(folder / "orders.csv")
    filled = orders[orders.filled > 0]
    assert (filled.submitted == filled.filled).all() and (orders.submitted % 1000 == 0).all()
    assert len(orders) == report["summary"]["primary"]["signals"]
    assert len(filled[filled.code_rank <= 10]) == report["comparison"]["primary"]["first10"]
    daily = pd.read_csv(folder / "daily.csv")
    legs = pd.read_csv(folder / "fills.csv")
    assert (daily.nav_cents == daily.cash_cents + daily.positions_cents).all()
    assert (legs.cash_slip_cents == 0).all() and (legs.shares % 1000 == 0).all()
    totals = legs.groupby(["year", "rule"]).net_cents.sum()
    ending = daily.groupby(["year", "rule"]).nav_cents.last()
    assert (ending - 1_000_000_000 == totals).all()
    assert totals.to_dict() == controls[controls.arm.isin(study.h.ARMS)].set_index(["year", "arm"]).net_cents.to_dict()
    keys = ["year", "symbol", "signal_date", "entry_date"]
    sales = legs[legs.rule == "primary"].copy()
    sales["original"] = sales.shares / sales.split_factor
    assert sales.groupby(keys).original.sum().to_dict() == filled.set_index(keys).filled.to_dict()


def test_low_code_baseline_is_counted_by_order_not_partial_sales():
    members = pd.read_csv(study.SITE / "split/holdout_inputs.csv", dtype=str).fillna("")
    entries = pd.read_csv(study.SITE / "split/holdout_fills.csv", dtype=str)
    entries = entries[entries.rule == "primary"].drop_duplicates(["year", "symbol", "signal_date"])
    first = 0
    for year, rows in entries.groupby("year"):
        codes = sorted(members[members.years.str.split("|").map(lambda years: year in years)].symbol)
        assert len(codes) == 100
        first += rows.symbol.isin(codes[:10]).sum()
    assert (first, len(entries)) == (882, 1170)


def test_competing_orders_without_priority_cannot_revert_to_code_order():
    rows = pd.DataFrame(dict(signal_date=[DAYS[20]] * 2, stock_id=["1101", "2330"], confidence=[78, 78]))
    for frame in (rows, rows.assign(auction_rank=[1, 1])):
        with pytest.raises(ValueError, match="ambiguous auction"):
            run_backtest(CFG, frame, {})


def test_terminal_marks_do_not_create_sales_or_hide_a_cent_of_drift():
    result = trial(stale=True)
    assert result.open_positions == 1 and not result.trades
    args = (result, DAYS[20:], np.zeros(3), {}, {"2330", "1101"})
    with pytest.raises(ValueError, match="Unsettled"):
        study.h.ledger(*args)
    summary, _ = study.h.ledger(*args, allow_marks=True)
    assert summary["net_cents"] == 0 and summary["open_net_cents"] < 0
    assert summary["mark_cents"] > 0 and summary["zero_recovery_pct"] < summary["return_pct"]
    result.unsettled[0]["basis"] += .01
    with pytest.raises(ValueError, match="Ending equity"):
        study.h.ledger(*args, allow_marks=True)

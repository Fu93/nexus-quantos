"""Auction decisions must be reproducible before the next opening print."""
from collections import Counter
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
    assert report["protocol"] == 4
    assert report["spec"] == hashlib.sha256(study.SPEC.read_bytes()).hexdigest()
    for name, digest in report["files"].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    assert report["summary"] == study.h.summarize(report["blocks"])
    controls = pd.read_csv(folder / "controls.csv")
    assert controls.shape[0] == 24 * 11
    assert controls.groupby("year").signals.nunique().eq(1).all()
    assert set(controls.arm) == set(report["comparison"])
    for key, rows in controls.groupby("arm"):
        scenario = report["comparison"][key]
        assert rows.year.tolist() == list(study.YEARS)
        assert rows.return_pct.tolist() == scenario["annual"]
        assert rows.return_pct.mean() == pytest.approx(scenario["mean"], abs=.000001)
        assert rows.first10.sum() == scenario["first10"] and rows.entries.sum() == scenario["entries"]
        assert rows.zero_recovery_pct.mean() == pytest.approx(scenario["zero_mean"], abs=.000001)
        assert rows.max_participation_pct.max() == scenario["max_participation_pct"] <= 100
        if key in study.h.ARMS:
            summary = report["summary"][key]
            assert rows.equity_change_cents.sum() == summary["net_cents"] + summary["open_net_cents"]
        for metric in ("sides", "over_10pct", "over_50pct", "over_100pct", "actions", "limited_entries",
                       "limited_exits", "inventory", "claims"):
            assert rows[metric].sum() == scenario[metric]
    for r in controls.itertuples():
        assert r.equity_change_cents == r.net_cents + r.open_net_cents
        assert r.net_cents == (r.market_gross_cents - r.gap_cents - r.fixed_cents - r.impact_ticks_cents
                               - r.commission_cents - r.tax_cents)
        assert r.return_pct == pytest.approx((r.net_cents + r.open_net_cents) / r.capital, abs=1e-7)
        assert r.zero_recovery_pct == pytest.approx(r.return_pct - r.mark_cents / r.capital, abs=1e-7)
        assert r.mark_cents >= r.receivable_cents + r.restricted_cents
        assert r.sides >= r.over_10pct >= r.over_50pct >= r.over_100pct == 0
    orders = pd.read_csv(folder / "orders.csv")
    filled = orders[orders.filled > 0]
    assert (filled.submitted == filled.filled).all() and (orders.submitted % 1000 == 0).all()
    assert len(orders) == report["summary"]["primary"]["signals"]
    assert len(filled[filled.code_rank <= 10]) == report["comparison"]["primary"]["first10"]
    daily = pd.read_csv(folder / "daily.csv")
    legs = pd.read_csv(folder / "fills.csv")
    assert (daily.nav_cents == daily.cash_cents + daily.positions_cents + daily.receivable_cents).all()
    assert (daily.restricted_cents <= daily.positions_cents).all()
    assert (filled.submitted <= filled.capacity).all()
    assert (filled.requested >= filled.submitted).all()
    assert np.allclose(legs.slippage_bp, 10000 * (
        legs.entry_drag_cents / legs.opening_value_cents
        + (legs.exit_drag_cents + legs.cash_slip_cents) / legs.exit_reference_cents), atol=1e-7, rtol=0)
    assert (legs.cash_slip_cents == 0).all() and (legs.shares % 1000 == 0).all()
    totals = legs.groupby(["year", "rule"]).net_cents.sum()
    ending = daily.groupby(["year", "rule"]).nav_cents.last()
    reference = controls[controls.arm.isin(study.h.ARMS)].set_index(["year", "arm"]).sort_index()
    assert np.array_equal(ending - 1_000_000_000, totals + reference.open_net_cents.to_numpy())
    assert totals.to_dict() == reference.net_cents.to_dict()

    # Rebuild original-share conservation per order, even after an exchange of shares.
    events = pd.read_csv(folder / "events.csv")
    inventory = pd.read_csv(folder / "inventory.csv")
    claims = pd.read_csv(folder / "claims.csv")
    assert len(events) == controls.actions.sum()
    assert len(inventory) == controls.inventory.sum()
    assert len(claims) == controls.claims.sum()
    for (year, arm), group in controls.groupby(["year", "arm"]):
        row = group.iloc[0]
        marked = outstanding = 0
        for frame in (inventory, claims):
            subset = frame[(frame.year == year) & (frame.arm == arm)]
            for asset in subset.to_dict("records"):
                value = study.h.money(asset["mark_value"]) + study.h.money(asset.get("receivable", 0))
                marked += value
                outstanding += value - study.h.money(asset["basis"]) - study.h.money(asset["entry_fee"])
        assert (marked, outstanding) == (row.mark_cents, row.open_net_cents)
    keys = ["year", "symbol", "signal_date", "entry_date"]
    balances = filled.set_index(keys).filled.to_dict()
    for r in legs[legs.rule == "primary"].itertuples():
        balances[r.year, r.symbol, r.signal_date, r.entry_date] -= r.shares / r.split_factor
    for frame in (events, inventory):
        for r in frame[frame.arm == "primary"].itertuples():
            code = r.stock_id
            day = getattr(r, "applied", None) or r.last_mark_date
            factor = np.prod([x for d, x in study.h.SPLITS.get(str(code), {}).items() if r.entry_date < d <= day])
            change = r.tradable - r.prior_shares if frame is events else -r.shares
            balances[r.year, code, r.signal_date, r.entry_date] += change / factor
    assert not any(balances.values())


def test_rebuild_each_daily_cash_balance_from_exit_legs_and_unsold_cost_basis():
    """A dated cash reconstruction catches early use of receivables and repeated entry fees."""
    folder = study.SITE / "auction"
    flow, buys, sells = Counter(), set(), Counter()
    for leg in pd.read_csv(folder / "fills.csv").itertuples():
        key = leg.year, leg.rule, leg.entry_date
        buys.add((*key, leg.symbol, leg.signal_date))
        flow[key] -= leg.basis_cents + leg.entry_fee_cents
        sold = leg.year, leg.rule, leg.exit_date
        sells[sold] += 1
        flow[sold] += leg.exit_value_cents - (leg.closed_cost_cents - leg.entry_fee_cents)
        assert leg.basis_cents == leg.opening_value_cents + leg.entry_drag_cents
        assert leg.exit_value_cents == leg.exit_reference_cents - leg.exit_drag_cents
        assert leg.net_cents == leg.exit_value_cents - leg.basis_cents - leg.closed_cost_cents
    for file in ("inventory.csv", "claims.csv"):
        for item in pd.read_csv(folder / file).itertuples():
            if item.arm in study.h.ARMS:
                key = item.year, item.arm, item.entry_date
                buys.add((*key, item.stock_id, item.signal_date))
                flow[key] -= study.h.money(item.basis) + study.h.money(item.entry_fee)
    counts = Counter(k[:3] for k in buys)
    cash = {}
    for row in pd.read_csv(folder / "daily.csv").itertuples():
        run = row.year, row.rule
        key = *run, row.date
        cash[run] = cash.get(run, study.h.INITIAL * 100) + flow.pop(key, 0)
        assert (cash[run], counts.pop(key, 0), sells.pop(key, 0)) == (row.cash_cents, row.entries, row.exits)
    assert not flow and not counts and not sells


def test_public_participation_and_terms_have_no_out_of_band_execution():
    folder = study.SITE / "auction"
    terms = study.events.read_terms()
    assert len(terms) == 2970
    assert sum(e.kind.endswith("reduction") for e in terms) == 74
    orders = pd.read_csv(folder / "orders.csv")
    assert orders[(orders.symbol == 2603) & (orders.signal_date == "2022-09-19")].empty
    controls = pd.read_csv(folder / "controls.csv")
    traces = pd.read_csv(folder / "constraints.csv")
    assert len(traces) == controls.limited_entries.sum() + controls.limited_exits.sum()
    assert (traces.allowed < traces.requested).all()
    assert (traces.allowed + traces.used <= traces.capacity).all()
    high = pd.read_csv(folder / "participation.csv")
    assert len(high) == controls.over_10pct.sum()
    assert (high.shares <= high.capacity).all()
    assert (high.shares <= high.observed_shares).all()
    assert (high.shares * 10 > high.observed_shares).all()
    assert (high.shares * 2 > high.observed_shares).sum() == controls.over_50pct.sum()
    assert not high.duplicated(["arm", "symbol", "date", "side"]).any()


def test_bilingual_research_tables_follow_the_published_report():
    root = study.SITE.parents[1]
    data = json.loads((study.SITE / "auction/auction.js").read_text().split(" = ", 1)[1].removesuffix(";\n"))
    primary = data["summary"]["primary"]
    rate = data["comparison"]["primary"]["first10"] * 100 / primary["entries"]
    for readme, heading, language in (("README.md", "**Opening-order study**", "en"),
                                      ("README.zh-TW.md", "**開盤委託實驗**", "zh")):
        study_text = (root / readme).read_text(encoding="utf-8").split(heading, 1)[1].split("</details>", 1)[0]
        for n in (primary["signals"], primary["entries"], sum(data["term_counts"].values())):
            assert f"{n:,}" in study_text
        for metric in (primary["return_pct"], primary["taiex_pct"], primary["scaled_taiex_pct"],
                       data["summary"]["rolling"]["return_pct"]):
            assert f"{metric['mean']:+.2f}%".replace("-", "−") in study_text
        assert f"{rate:.2f}%" in study_text
        assert f"?lang={language}#study" in study_text and str(len(data["comparison"])) in study_text
        for artifact in ("orders.csv", "action_terms.csv", "daily.csv"):
            assert f"docs/site/auction/{artifact}" in study_text


def test_review_examples_reconcile_to_the_published_orders_and_actual_exit_legs():
    folder = study.SITE / "auction"
    legs = pd.read_csv(folder / "fills.csv").query("rule == 'primary'")
    actions = pd.read_csv(folder / "events.csv").query("arm == 'primary'")
    # 9910 keeps a valid ex-date stop and 2492 cannot sell pre-reduction shares.
    dividend = actions[(actions.stock_id == 9910) & (actions.applied == "2016-07-26")].iloc[0]
    assert dividend.stop_before == 158 and dividend.stop_after == 136.5
    reduction = actions[(actions.stock_id == 2492) & (actions.applied == "2017-09-19")].iloc[0]
    assert (reduction.prior_shares, reduction.tradable, reduction.restricted,
            reduction.receivable) == (8000, 7000, 502.704, 4972.96)
    assert legs[(legs.symbol == 2492) & (legs.entry_date == "2017-08-31")].shares.sum() == 7000
    # A one-lot position never ratchets on a zero-quantity target.
    single = legs[(legs.symbol == 6452) & (legs.entry_date == "2016-02-22")]
    assert single.shares.tolist() == [1000] and single.net_cents.item() == 1589039
    # The first half trades through a resting target at the opening auction.
    gap = legs[(legs.symbol == 9958) & (legs.exit_date == "2018-04-10")]
    assert gap.shares.tolist() == [4000, 4000] and gap.exit_reason.iloc[0].startswith("TP1")
    assert gap.exit_reference_cents.tolist() == [37080000, 34040000]
    assert gap.market_gross_cents.iloc[0] + gap.opening_value_cents.iloc[0] == 9600 * 4000
    # 2314 had 293,487 shares of actual turnover on July 9. Both capital
    # levels were already constrained to 15 lots on the signal date.
    limited = pd.read_csv(folder / "constraints.csv")
    example = limited[(limited.stock_id == 2314) & (limited.date == "2025-07-01") &
                      (limited.stage == "submit")].set_index("arm")
    assert example.loc[["primary", "capital_50m"], "allowed"].tolist() == [15000, 15000]
    assert legs[(legs.symbol == 2314) & (legs.exit_date == "2025-07-09")].shares.sum() == 15000
    carried = legs[(legs.symbol == 2314) & (legs.signal_date == "2025-07-11")]
    assert carried.shares.tolist() == [14000, 5000]
    assert carried.exit_date.tolist() == ["2025-07-21", "2025-07-22"]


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

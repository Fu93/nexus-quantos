"""Small, deterministic unit probes. No dependency on the researcher's network or cache."""
from copy import deepcopy
from dataclasses import replace
import json

import numpy as np
import pandas as pd
import pytest

from core.indicators import calc_indicators
from scripts import holdout_sources as sources
from scripts.benchmark_fixture import ema_signals
from scripts.run_holdout import (
    ARMS, CLOCK, INITIAL, Panel, block, exit_legs, features, ledger, prepare, summarize, window,
)
from taiwan_strategy.backtest.engine import BacktestConfig, BacktestPrices, run_backtest


def test_ranks_only_tradeable_four_digit_equities_and_breaks_ties_by_code():
    payload = {
        "stat": "OK", "date": "20141231", "params": {"type": "ALLBUT0999"},
        "tables": [{"title": "每日收盤行情", "fields": ["成交金額", "證券代號", "收盤價"],
                    "data": [["12,000", "0050", "100"], ["23,000", "98765", "56"],
                             ["8,000", "4999", "--"], ["1,000", "2330", "60.50"],
                             ["1,000", "1101", "43"], ["0", "2454", "43"]]}],
    }
    assert list(sources.roster(payload, "2014-12-31", 2)) == ["1101", "2330"]
    with pytest.raises(ValueError, match="eligible"):
        sources.roster(payload, "2014-12-31", 3)
    with pytest.raises(ValueError, match="Wrong"):
        sources.roster(payload, "2015-01-02", 1)
    payload["tables"][0]["data"].append(["55", "1101", "12"])
    with pytest.raises(ValueError, match="Invalid"):
        sources.roster(payload, "2014-12-31", 1)


def api_rows():
    return [{"stock_id": "2330", "date": f"2014-01-{d:02}", "open": 100, "max": 102,
             "min": 99, "close": 100, "Trading_Volume": 12500} for d in range(2, 10)]


@pytest.mark.parametrize("problem", ["api", "symbol", "date", "order", "empty"])
def test_provider_rejects_failed_requests_and_unreplayable_inputs(problem):
    rows = api_rows()
    if problem == "symbol":
        rows[-1]["stock_id"] = "1101"
    if problem == "date":
        rows[-1]["date"] = "2014-02-29"
    if problem == "order":
        rows.append(rows[-1])
    if problem == "empty":
        rows = [dict(rows[-1], date="2025-12-01")]
    with pytest.raises(ValueError):
        sources.price_rows({"status": 402 if problem == "api" else 200, "data": rows}, "2330")


def test_download_is_explicit_validated_and_resumable(tmp_path, monkeypatch):
    visits = []

    class Response:
        status = 429

        @property
        def content(self):
            return json.dumps({"status": self.status, "data": api_rows()}).encode("utf-8")

        def json(self):
            return json.loads(self.content)

        def raise_for_status(self):
            pass

    def fake_get(url, **options):
        visits.append((url, options))
        return Response()

    monkeypatch.setattr(sources.requests, "get", fake_get)
    cache = sources.PublicCache(tmp_path)
    with pytest.raises(FileNotFoundError):
        cache.quotes("2330")
    with pytest.raises(ValueError, match="Unsupported"):
        cache.quotes("../secret")
    assert not visits
    with pytest.raises(ValueError, match="Missing FinMind"):
        sources.PublicCache(tmp_path, fetch=True).quotes("2330")
    assert not list(tmp_path.iterdir())
    (tmp_path / "2330.part").write_text("interrupted")
    Response.status = 200
    assert sources.PublicCache(tmp_path, fetch=True).quotes("2330") == api_rows()
    assert cache.quotes("2330") == api_rows() and len(visits) == 2
    assert visits[0][0] == sources.FINMIND and visits[0][1]["allow_redirects"] is False


def test_dropped_observations_are_dated_and_fingerprinted_without_interpolation():
    rows = api_rows()
    sessions = {r["date"] for r in rows[:-1]}
    rows[1]["Trading_Volume"] = 0
    rows[2]["open"] = 0
    rows[3]["close"] = 102.5
    rows[4]["open"] = None
    rows[5].update(open=111, max=111)
    rows[6].update(open=111.01, max=112)
    bars, dropped, fingerprint = prepare(rows, sessions)
    assert list(dropped.values()) == [
        "no_volume", "nonpositive_price", "invalid_range", "nonfinite", "off_clock",
    ]
    assert bars.date.tolist() == ["2014-01-02", "2014-01-07", "2014-01-08"]
    assert bars.large_gap.tolist() == [False, False, True]
    rows[3]["close"] = 104
    assert prepare(rows, sessions)[2] != fingerprint
    with pytest.raises(ValueError, match="Duplicate"):
        prepare(rows + [rows[-1]], sessions)


def synthetic_panel(up=True, extra=False):
    # Synthetic data are deliberately confined to these small invariant tests.
    sessions = pd.bdate_range("2014-03-01", "2016-01-22" if extra else "2015-12-31")
    days = sessions.strftime("%Y-%m-%d")
    n = np.arange(len(days))
    prices = np.round(45.0 + (n * .14 if up else -n * .05), 2)
    if extra:
        prices[days >= "2016-01-01"] = 400
    df = pd.DataFrame({
        "date": days, "open": prices, "high": prices + .50, "low": prices - .50,
        "close": prices, "volume": 2_000_000,
    })
    cutoff = days[days < "2015-01-01"][-1]
    selected = df.loc[df.date == cutoff].iloc[0]
    close = float(selected.close)
    bars = features(df)
    # A second member ceases trading at the cutoff. It stays in the universe.
    return Panel({CLOCK: bars, "1101": bars, "2330": bars[bars.date <= cutoff]},
                 {2015: {"1101": close, "2330": close + 1}}, {2015: cutoff}, [], [])


def test_rule_requires_65_observations_same_session_and_agrees_with_engine():
    frame = synthetic_panel().bars["1101"]
    calc = calc_indicators(frame[["date", "open", "high", "low", "close", "volume"]].copy())
    pd.testing.assert_series_equal(frame.ema21, calc.ema21)
    pd.testing.assert_series_equal(frame.atr, calc.atr)
    candidates = ema_signals({"1101": frame}, {"1101": "unclassified"},
                             [frame.date.iloc[63], frame.date.iloc[64], "2014-05-31"])
    assert candidates.signal_date.tolist() == [frame.date.iloc[64]]
    assert candidates.iloc[0].stop_mult == 2 and candidates.iloc[0].confidence == 78
    assert candidates.iloc[0].industry == "unclassified"


def test_training_decisions_cannot_read_the_next_year_and_test_is_append_invariant():
    panel = synthetic_panel()
    fit, fit_signals, fit_prices, days, signals, prices = window(panel, 2015)
    assert len(fit) == 120 and fit[-1] == panel.cutoffs[2015] < days[0]
    assert all(df.date.max() <= fit[-1] for df in fit_prices.values())
    assert max(fit_signals.signal_date) <= fit[-1]
    assert set(signals.signal_date) <= set(days[::4])
    assert all(df.date.max() <= days[-1] for df in prices.values())
    stats, daily = block(panel, 2015)
    assert stats["coverage"]["mismatch"] == ["2330"]
    assert stats["coverage"]["no_traded_bars"] == ["2330"]
    assert stats["fit"]["stop"] in (1.5, 2.0, 2.5, 3.0)
    for arm in ARMS:
        assert stats[arm]["entries"] > 1
        assert stats[arm]["closed_cost_cents"] > 0
        rows = [r for r in daily if r["rule"] == arm]
        assert rows[0]["entries"] == 0 and rows[1]["entries"] == 1
        assert rows[-1]["positions_cents"] == 0
        assert rows[-1]["cash_cents"] - INITIAL * 100 == sum(r["closed_net_cents"] for r in rows)
    assert (stats, daily) == block(synthetic_panel(extra=True), 2015)


def test_all_cash_year_keeps_every_session_and_no_invented_winning_fit():
    panel = synthetic_panel(up=False)
    summary, daily = block(panel, 2015)
    assert summary["fit"] is summary["rolling"] is None
    assert summary["primary"]["flat_closes"] == summary["sessions"]
    assert summary["primary"]["return_pct"] == 0
    assert summary["primary"]["scaled_taiex_pct"] == 0
    assert len(daily) == 2 * summary["sessions"]
    aggregate = summarize([summary])
    assert aggregate["rolling"] == {"unscored": [2015]}
    assert aggregate["primary"]["return_pct"] == {"mean": 0.0, "low": 0.0, "high": 0.0}


def test_ledger_detects_same_session_fills_and_one_cent_drift():
    panel = synthetic_panel()
    _, _, _, days, signals, frames = window(panel, 2015)
    prices = {key: df[df.date <= days[50]] for key, df in frames.items()}
    cfg = BacktestConfig(days[0], days[50], initial_capital=INITIAL, enable_circuit_breaker=False)
    result = run_backtest(cfg, signals[signals.signal_date <= days[50]], prices)
    checks = (days[:51], np.zeros(51), {}, {"1101", "2330"})
    ledger(result, *checks)
    altered = deepcopy(result)
    trade = altered.trades[0]
    altered.trades[0] = replace(trade, costs=trade.costs + .01)
    with pytest.raises(ValueError, match="cash mismatch"):
        ledger(altered, *checks)
    filled = next(d for d in result.decisions if d["reason"] == "entered")
    filled["entry_date"] = filled["signal_date"]
    with pytest.raises(ValueError, match="precede"):
        ledger(result, *checks)


def test_exit_attribution_uses_observed_open_and_never_charges_impact_twice():
    panel = synthetic_panel()
    _, _, _, days, signals, frames = window(panel, 2015)
    prices = BacktestPrices(frames)
    config = BacktestConfig(days[0], days[-1], initial_capital=INITIAL, enable_circuit_breaker=False)
    result = run_backtest(config, signals, prices)
    legs = exit_legs(2015, "primary", result, prices)
    assert legs and sum(r["net_cents"] for r in legs) == round((result.equity_curve.total_equity.iloc[-1] - INITIAL) * 100)
    assert all(r["entry_drag_cents"] > 0 for r in legs)
    assert any(r["exit_drag_cents"] > 0 for r in legs)
    assert all(r["reference_cents"] - r["entry_drag_cents"] - r["exit_drag_cents"] - r["closed_cost_cents"]
               == r["net_cents"] for r in legs)
    first = result.trades[0]
    for ref in (None, first.entry_reference + 1):
        result.trades[0] = replace(first, entry_reference=ref)
        with pytest.raises(ValueError, match="reference"):
            exit_legs(2015, "primary", result, prices)
    result.trades[0] = replace(first, costs=first.costs + 0.01)
    with pytest.raises(ValueError, match="attribution"):
        exit_legs(2015, "primary", result, prices)


def test_opening_sensitivity_is_a_refunded_primary_replay_without_refitting(monkeypatch):
    from scripts import run_holdout

    monkeypatch.setattr(run_holdout, "fit_parameters", lambda *a: pytest.fail("unexpected selection"))
    report = run_holdout.opening_sensitivity(synthetic_panel(), 2015)
    assert report["year"] == 2015 and report["original_entries"] > 0
    assert report["delta_cents"] == report["queue_rejections"] == 0


def test_expired_and_delayed_orders_use_separate_accounts_with_the_same_eligible_names():
    from scripts.run_holdout import opening_sensitivity

    panel = synthetic_panel()
    stock = panel.bars["1101"]
    removed = stock.index[stock.date.str.startswith("2015")][1]
    panel.bars["1101"] = stock.drop(removed)
    report = opening_sensitivity(panel, 2015)
    assert report["original_delayed_entries"] == report["no_priority_delayed_entries"] == 1
    assert report["expiry_only_delayed_entries"] == report["day_order_delayed_entries"] == 0
    assert report["expiry_only_expired"] == report["day_order_expired"] == 1
    assert report["expiry_delta_cents"] == report["day_order_delta_cents"] != 0
    assert report["day_order_net_cents"] == report["expiry_only_net_cents"]
    assert report["no_priority_net_cents"] == report["original_net_cents"]
    assert report["day_order_net_cents"] - report["original_net_cents"] == report["day_order_delta_cents"]

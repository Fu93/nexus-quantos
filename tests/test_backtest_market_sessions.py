"""A verified session without a trade is cash. An absent session stays unknown."""
import pandas as pd
import pytest

from taiwan_strategy import facade
from taiwan_strategy.backtest import bridge, engine

DAYS = ("2026-05-06", "2026-05-07", "2026-05-08")


def observation(day, regime="bull", **overrides):
    return regime, dict({"source_symbol": "TAIEX", "source_date": day,
                         "source_rows": 80, "current_close": 20000.}, **overrides)


def market(monkeypatch, observations, signals=None):
    monkeypatch.setattr(facade, "get_market_regime_info",
                        lambda as_of_date, offline: observations[as_of_date])
    seen = []

    def scan(**kwargs):
        seen.append(kwargs)
        return signals.get(kwargs["as_of_date"], []) if signals else []

    monkeypatch.setattr(facade, "generate_signals", scan)
    bars = pd.DataFrame([dict(date=day, open=100., high=101., low=99., close=100., volume=2000000)
                         for day in DAYS])
    monkeypatch.setattr(bridge, "fetch_price_data",
                        lambda codes, offline: {c: bars.copy() for c in codes if c == "2603"})
    return seen


def replay(**kwargs):
    return bridge.generate_backtest_signals(DAYS[0], DAYS[-1], pit_filter=True, **kwargs)


def proposal(day):
    return dict(stock_id="2603", entry_price=100., as_of_date=day, mid=1,
                confidence_effective=80., industry="航運業", signal_details={"atr_at_entry": 2.})


def test_real_closes_survive_without_any_candidates_including_cash_only_bear_days(monkeypatch):
    obs = {d: observation(d, "bear") for d in DAYS}
    obs[DAYS[1]] = observation(DAYS[1], "caution", source_symbol="0050", current_close=79.)
    scans = market(monkeypatch, obs)
    proposals, prices = replay(universe=["2603"])
    assert proposals.empty and "signal_date" in proposals
    assert [s["as_of_date"] for s in scans] == [DAYS[1]]
    assert set(prices) == {"TAIEX", "0050"}
    assert prices["0050"].close.tolist() == [79.] and prices["0050"].open.isna().all()
    result = engine.run_backtest(engine.BacktestConfig(DAYS[0], DAYS[-1]), proposals, prices)
    curve = result.equity_curve
    assert tuple(curve.date) == DAYS and not result.trades
    assert curve.total_equity.eq(1_000_000.).all() and curve.open_positions.eq(0).all()
    assert curve.market_regime.tolist() == ["bear", "caution", "bear"]
    assert curve.market_symbol.tolist() == ["TAIEX", "0050", "TAIEX"]
    assert result.metrics["session_coverage"]["status"] == "COMPLETE"
    assert result.metrics["sharpe"] is None and result.metrics["cum_return"] == 0


@pytest.mark.parametrize("missing", [
    None, {}, (), ("not_a_regime", {}), ("caution", {"reason": "missing"}),
    observation(DAYS[0]), observation(DAYS[-1]),
    observation(DAYS[1], current_close=0.), observation(DAYS[1], source_symbol="2330"),
])
def test_absent_market_state_never_becomes_a_bull_signal_or_an_invented_zero_return(monkeypatch, missing):
    obs = {d: observation(d, "bear") for d in DAYS}
    obs[DAYS[1]] = missing
    scans = market(monkeypatch, obs, {DAYS[1]: [proposal(DAYS[1])]})
    cfg = engine.BacktestConfig(DAYS[0], DAYS[-1], universe=["2603"])
    result = facade.run_portfolio_backtest(cfg)
    assert not scans and not result.trades and not result.decisions
    assert result.equity_curve.date.tolist() == [DAYS[0], DAYS[2]]
    coverage = result.metrics["session_coverage"]
    assert coverage["status"] == "INCOMPLETE" and coverage["missing_dates"] == [DAYS[1]]
    assert coverage["unknown_regime_dates"] == [DAYS[1]]
    assert pd.isna(result.equity_curve.daily_return.iloc[-1])
    assert not result.metrics["statistical_gate"]["gate_passed"]
    assert result.metrics.get("annualized_return") is None


def test_missing_history_has_no_equity_observations_or_performance(monkeypatch):
    scans = market(monkeypatch, dict.fromkeys(DAYS, ("caution", {"reason": "unavailable"})))
    cfg = engine.BacktestConfig(DAYS[0], DAYS[-1], universe=["2603"])
    result = facade.run_portfolio_backtest(cfg)
    assert not scans and result.equity_curve.empty
    assert result.metrics["session_coverage"]["status"] == "DATA_UNAVAILABLE"
    assert result.metrics.get("cum_return") is None
    assert not result.metrics["statistical_gate"]["gate_passed"]


def test_insufficient_warmup_is_an_observed_close_but_not_a_known_regime(monkeypatch):
    obs = {d: observation(d, "caution", source_rows=10, reason="not enough") for d in DAYS}
    scans = market(monkeypatch, obs)
    result = facade.run_portfolio_backtest(engine.BacktestConfig(DAYS[0], DAYS[-1], universe=["2603"]))
    assert not scans and tuple(result.equity_curve.date) == DAYS
    assert result.equity_curve.market_regime.isna().all()
    assert result.metrics["session_coverage"]["unknown_regime_dates"] == list(DAYS)
    assert result.metrics["statistical_gate"]["verdict"] == "GATE_INCOMPLETE_SESSIONS"


def test_one_symbol_is_not_expanded_to_the_full_stock_pool_and_caution_sizes_the_entry(monkeypatch):
    def run(regime):
        obs = {d: observation(d, regime) for d in DAYS}
        scans = market(monkeypatch, obs, {DAYS[0]: [proposal(DAYS[0])]})
        cfg = engine.BacktestConfig(DAYS[0], DAYS[-1], universe="2603", initial_capital=10_000_000)
        result = facade.run_portfolio_backtest(cfg)
        assert all(s["stock_ids"] == ["2603"] and s["pit_filter"] and s["offline"] for s in scans)
        assert result.decisions[0]["regime"] == regime
        return result.trades[0].shares
    # Reserve against the stressed upper bound before rounding to board lots.
    assert run("caution") == 3000
    assert run("bull") == 6000


def test_missing_partial_facade_inputs_are_never_silently_replaced(monkeypatch):
    monkeypatch.setattr(bridge, "generate_backtest_signals", lambda **kwargs: pytest.fail("Unexpected scan"))
    with pytest.raises(ValueError, match="signals_df"):
        facade.run_portfolio_backtest(price_data={"2603": pd.DataFrame()})
    with pytest.raises(ValueError, match="price_data"):
        facade.run_portfolio_backtest(signals_df=pd.DataFrame())


def test_unknown_preset_never_substitutes_a_full_market_scan(monkeypatch):
    market(monkeypatch, {})
    with pytest.raises(ValueError, match="universe"):
        replay(universe="unknown-basket")


def test_caution_checks_aggregate_gross_value_after_impact_across_industries():
    names = [str(i) for i in range(2300, 2316)]
    frame = pd.DataFrame([dict(date=d, open=100., high=101., low=99., close=100., volume=2_000_000)
                          for d in DAYS])
    orders = pd.DataFrame([
        dict(stock_id=code, entry_price=100., period="mid", direction=1, confidence=85.,
             atr=2., signal_date=DAYS[0], industry=str(i % 4), regime="caution", auction_rank=i+1)
        for i, code in enumerate(names)
    ])
    cfg = engine.BacktestConfig(DAYS[0], DAYS[-1], initial_capital=10_000_000, max_positions=len(names))
    result = engine.run_backtest(cfg, orders, {k: frame for k in names})
    actual = sum(t.shares * t.entry_price for t in result.trades)
    assert actual <= cfg.initial_capital * .5
    assert sum(d["reason"] == "entered" for d in result.decisions) == 15
    assert sum(d["order_shares"] * d.get("reserve_price", 0) for d in result.decisions) <= cfg.initial_capital * .5
    assert result.decisions[-2]["order_shares"] == 1000
    assert result.decisions[-1]["reason"] == "regime_exposure_cap"
    assert result.equity_curve.iloc[1].gross_market_value <= cfg.initial_capital * .5


def _dated_replay():
    signals = pd.DataFrame([dict(stock_id="2603", signal_date=DAYS[0], direction=1,
                                 entry_price=100., period="mid", confidence=90, atr=2., industry="航運業")])
    signals.attrs["market_sessions"] = {d: dict(regime="bull", symbol="TAIEX", close=20000.) for d in DAYS}
    bars = pd.DataFrame([dict(date=d, open=100., high=101., low=99., close=100., volume=2000000)
                         for d in DAYS])
    return engine.BacktestConfig(DAYS[0], DAYS[-1], initial_capital=10_000_000), signals, bars


def test_missing_end_of_the_market_calendar_cannot_move_liquidation_back_in_time():
    cfg, signals, bars = _dated_replay()
    result = engine.run_backtest(cfg, signals, {"2603": bars.iloc[:2]})
    assert result.metrics["session_coverage"]["missing_dates"] == [DAYS[2]]
    assert result.decisions[0]["entry_date"] == DAYS[1]
    assert result.open_positions == 1 and not result.metrics["settled"] and not result.trades
    assert result.unsettled[0]["last_mark_date"] == DAYS[1]
    assert result.unsettled[0]["reason"] == "NO_CURRENT_SETTLEMENT_BAR"
    assert result.equity_curve.iloc[-1].open_positions == 1
    assert not result.metrics["statistical_gate"]["gate_passed"]


@pytest.mark.parametrize("clock", ["suspended", "missing_session", "unannotated"])
@pytest.mark.parametrize("mode", ["T1_open", "T1_open_slippage", "T1_pullback_limit"])
def test_day_order_expires_on_the_next_market_session_even_if_later_prices_are_available(clock, mode):
    cfg, signals, bars = _dated_replay()
    cfg.entry_mode = mode
    quotes = {"2603": bars.drop(1)}
    if clock != "missing_session":
        quotes["clock"] = bars[["date", "close"]]
    if clock == "unannotated":
        signals.attrs.clear()
    result = engine.run_backtest(cfg, signals, quotes)
    assert not result.trades and not result.open_positions
    assert result.decisions[0]["reason"] == "missing_next_session_quote"
    assert result.decisions[0]["entry_date"] is None
    assert result.equity_curve.total_equity.eq(cfg.initial_capital).all()


def test_wait_for_next_stock_bar_requires_the_explicit_historical_protocol():
    from scripts.run_holdout import _primary

    _, signals, bars = _dated_replay()
    signals.attrs.clear()
    cfg = _primary(DAYS[0], DAYS[-1])
    prices = {"2603": bars.drop(1), "clock": bars}
    result = engine.run_backtest(cfg, signals, prices)
    assert not cfg.skip_suspended and result.trades[0].entry_date == DAYS[-1]


@pytest.mark.parametrize("observed", [None, "bear", "caution", "unrecognized"])
def test_supplied_bull_override_cannot_replace_the_scanner_observation(observed):
    cfg, signals, bars = _dated_replay()
    signals.attrs["market_sessions"][DAYS[0]]["regime"] = observed
    result = engine.run_backtest(cfg, signals, {"2603": bars}, {DAYS[0]: "bull"})
    assert not result.trades and not result.open_positions
    assert result.decisions[0]["reason"] == "missing_or_conflicting_regime"
    assert signals.attrs["market_sessions"][DAYS[0]]["regime"] == observed

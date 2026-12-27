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
        result = facade.run_portfolio_backtest(engine.BacktestConfig(DAYS[0], DAYS[-1], universe="2603"))
        assert all(s["stock_ids"] == ["2603"] and s["pit_filter"] and s["offline"] for s in scans)
        assert result.decisions[0]["regime"] == regime
        return result.trades[0].shares
    # Halving uses the planned shares at the observed 100 open. Impact
    # pushes the bull fill to 100.50, where the final 8% cap also binds.
    assert run("caution") == 400
    assert run("bull") == 796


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
    names = [str(i) for i in range(2300, 2315)]
    frame = pd.DataFrame([dict(date=d, open=100., high=101., low=99., close=100., volume=2_000_000)
                          for d in DAYS])
    orders = pd.DataFrame([
        dict(stock_id=code, entry_price=100., period="mid", direction=1, confidence=85.,
             atr=2., signal_date=DAYS[0], industry=str(i % 4), regime="caution")
        for i, code in enumerate(names)
    ])
    cfg = engine.BacktestConfig(DAYS[0], DAYS[-1])
    result = engine.run_backtest(cfg, orders, {k: frame for k in names})
    actual = sum(t.shares * t.entry_price for t in result.trades)
    assert actual <= cfg.initial_capital * .5
    assert sum(d["reason"] == "entered" for d in result.decisions) == 12
    assert sum(d["reason"] == "regime_exposure_cap" for d in result.decisions) == 3
    assert result.equity_curve.iloc[1].gross_market_value <= cfg.initial_capital * .5

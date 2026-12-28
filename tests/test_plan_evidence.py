"""Cash and evidence boundaries for the local rebalance planner."""
from types import SimpleNamespace

import pytest

from core import alpha_to_execution_pipeline as module
from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline, RebalanceStrategy
from core.oms.order import ExecutionAlgoType, OrderAction
from core.oms.router import PaperBrokerClient
from core.trading_calendar import get_trading_days
from core.trading_constants import BROKER_MIN_COMMISSION_TWD, STATUTORY_COMMISSION_RATE

DAY = "2026-09-15"
DATES = [d.isoformat() for d in get_trading_days("2026-07-01", DAY)][-31:]
RETURNS = [((n * 3) % 11 - 5) / 1000 for n in range(30)]
OTHER = [((n * 4) % 11 - 5) / 1000 for n in range(30)]


def signal(symbol="2330", **extras):
    defaults = dict(symbol=symbol, is_hard_veto_triggered=False, strategic_action="TACTICAL_BUY",
                    perfect_storm_score=78.0, target_position_pct=0.10, risk_multiplier=1.0)
    return SimpleNamespace(**{**defaults, **extras})


def propose(pipeline, **overrides):
    args = dict(reports=[signal()], current_prices={"2330": 600, "2317": 105},
                total_portfolio_capital=1_000_000, current_cash=1_000_000,
                returns_by_symbol={"2330": RETURNS, "2317": OTHER}, execution_algo=RebalanceStrategy.TWAP)
    return pipeline.generate_plan_from_omni_reports(**{**args, **overrides})


@pytest.fixture
def pipe(monkeypatch):
    def no_profile(*args, **kwargs):
        pytest.fail("a dated or explicitly sized plan cannot use a later price")

    monkeypatch.setattr("core.optimal_execution_trajectory.OptimalExecutionTrajectoryEngine.get_stock_market_profile",
                        no_profile)
    return AlphaToExecutionPipeline(router=PaperBrokerClient(initial_cash=1_000_000))


@pytest.mark.parametrize("key", ["strategic_action", "perfect_storm_score", "is_hard_veto_triggered"])
def test_missing_clearance_is_not_a_buy(key, pipe):
    report = signal()
    delattr(report, key)
    plan = propose(pipe, reports=[report])
    assert not plan.parent_orders and not plan.child_orders and not plan.target_weights
    assert plan.diagnostics


@pytest.mark.parametrize("bad", [
    {"strategic_action": ""}, {"strategic_action": True}, {"perfect_storm_score": True},
    {"perfect_storm_score": 69.99}, {"perfect_storm_score": 101}, {"perfect_storm_score": float("nan")},
    {"is_hard_veto_triggered": 0}, {"veto_reasons": ["unavailable"]}, {"risk_multiplier": 0},
    {"target_position_pct": 0}, {"target_position_pct": 1.1}, {"strategic_action": "AVOID_HOLD"},
    {"strategic_action": "ALPHA_CONVICTION_BUY"}, {"symbol": "TWII"},
])
def test_malformed_or_vetoed_buy_cannot_change_an_existing_position(pipe, bad):
    plan = propose(pipe, reports=[signal(**bad)], current_positions={"2330": 1000})
    assert not plan.parent_orders and not plan.child_orders
    assert plan.current_positions == {"2330": 1000} and not plan.delta_shares


@pytest.mark.parametrize("bad", [float("nan"), True, -1.0, float("inf"), None, "100"])
def test_one_bad_return_cannot_poison_the_other_ticker(pipe, bad):
    plan = propose(pipe, reports=[signal(), signal("2317")],
                   returns_by_symbol={"2330": RETURNS[:-1] + [bad], "2317": OTHER})
    assert set(plan.target_weights) == {"2317"}


def test_unfunded_or_stale_sells_do_not_pay_for_new_buys(pipe):
    plan = propose(pipe, reports=[signal(), signal("2317")], current_positions={"2330": 1000}, current_cash=100)
    assert plan.reserved_buy_cash == 0
    assert {o.action for o in plan.parent_orders} == {OrderAction.SELL}
    assert plan.delta_shares["2317"] == plan.target_shares["2317"] == 0
    assert any("CASH_LIMIT: 2317" in msg for msg in plan.diagnostics)


@pytest.mark.parametrize("budget", [0, 100, 125, 249.99, 619.99, 620, 1455, 20000, 1_000_000])
@pytest.mark.parametrize("method", [RebalanceStrategy.IMMEDIATE, RebalanceStrategy.TWAP])
def test_child_order_cash_includes_each_commission_and_never_uses_later_sells(pipe, budget, method):
    plan = propose(pipe, reports=[signal("2317"), signal()], current_cash=budget, execution_algo=method)
    actual = sum(
        o.price * o.quantity + max(BROKER_MIN_COMMISSION_TWD, o.price * o.quantity * STATUTORY_COMMISSION_RATE)
        for o in plan.child_orders if o.action == OrderAction.BUY
    )
    assert actual <= plan.reserved_buy_cash + 1e-8 <= budget + 1e-8
    assert all(weight <= 0.1 for weight in plan.target_weights.values())
    assert sum(o.quantity for o in plan.parent_orders) == sum(plan.delta_shares.values())
    assert len(plan.parent_orders) == len({o.stock_id for o in plan.child_orders})
    if budget >= 125:
        assert plan.child_orders
    if method == RebalanceStrategy.IMMEDIATE:
        assert all(o.algo_type is ExecutionAlgoType.DIRECT for o in plan.child_orders)
        assert len(plan.parent_orders) == len(plan.child_orders)


def test_cash_shortfall_scales_both_buys_instead_of_preferring_first_ticker(pipe):
    first = propose(pipe, reports=[signal(), signal("2317")], current_cash=50_000)
    other = propose(pipe, reports=[signal("2317"), signal()], current_cash=50_000)
    assert first.delta_shares == other.delta_shares and len(first.parent_orders) == 2
    assert all(24_000 < o.price * o.quantity < 26_000 for o in first.parent_orders)


def test_positional_reports_never_shift_returns_across_a_veto(pipe, monkeypatch):
    captured = {}
    original = pipe.generate_rebalance_plan

    def record(**kwargs):
        captured.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(pipe, "generate_rebalance_plan", record)
    propose(pipe, reports=[signal(is_hard_veto_triggered=True), signal("2317")],
            returns_by_symbol=None, historical_returns=[RETURNS, OTHER])
    assert captured["symbols"] == ["2317"] and captured["historical_returns"] == [OTHER]
    assert captured["confidence_scores"] == [78]
    with pytest.raises(ValueError, match="UNALIGNED_REPORT_ROWS"):
        propose(pipe, returns_by_symbol=None, historical_returns=[RETURNS, OTHER])
    with pytest.raises(ValueError, match="AMBIGUOUS_RETURN_SOURCE"):
        propose(pipe, historical_returns=[RETURNS])
    with pytest.raises(ValueError, match="DUPLICATE_REPORT"):
        propose(pipe, reports=[signal(), signal()])

    plan = propose(pipe, reports=[signal(), signal("2317")],
                   returns_by_symbol={"2330": RETURNS[1:], "2317": OTHER})
    assert not plan.parent_orders and any("unequal" in m for m in plan.diagnostics)


@pytest.mark.parametrize("wrong", [
    ([0.25, 0.5], ["2330", "2330"]), ([1], ["2317"]), ([0.1], ["2330", "2317"]),
    ([float("nan"), 0.1], ["2330", "2317"]), ([-0.01, 0.5], ["2330", "2317"]),
    ([0.6, 0.6], ["2330", "2317"]), ([True, 0.1], ["2330", "2317"]),
])
def test_invalid_optimizer_output_cannot_liquidate_holdings(pipe, wrong, monkeypatch):
    monkeypatch.setattr(module.InstitutionalPortfolioOptimizer, "optimize",
                        lambda *a, **kw: SimpleNamespace(weights=wrong[0], symbols=wrong[1], diagnostics=[]))
    holdings = {"2330": 200, "2317": 10}
    with pytest.raises(ValueError, match="INVALID_WEIGHTS"):
        propose(pipe, reports=[signal(), signal("2317")], current_positions=holdings)
    assert holdings == {"2330": 200, "2317": 10} and not pipe.history_plans


@pytest.mark.parametrize("bad", [
    {"current_cash": float("nan")}, {"current_cash": -1}, {"current_cash": True},
    {"total_portfolio_capital": 0}, {"total_portfolio_capital": float("inf")},
    {"current_positions": {"2330": 1.5}}, {"current_positions": {"2330": -1}},
    {"current_positions": {"2330": True}}, {"max_single_weight": 0},
    {"max_single_weight": True}, {"max_single_weight": 1.05},
    {"execution_algo": RebalanceStrategy.VWAP},
])
def test_invalid_account_or_missing_volume_curve_does_not_default_to_a_riskier_plan(pipe, bad):
    with pytest.raises(ValueError):
        propose(pipe, **bad)
    assert not pipe.history_plans


CLOSES = [600.0 + ((i * 3) % 5) / 2 for i in range(len(DATES))]
SECOND = [105.0 + ((i * 7) % 6) / 4 for i in range(len(DATES))]
VOLUME = [90 + (i % 5) for i in range(len(DATES))]


def dated(symbol="2330", latest=DAY, **meta):
    pit = {"latest_bar": latest, "requested_as_of": latest, "applied": True}
    return signal(symbol, pit_context={**pit, **meta})


def propose_dated(pipe, **kw):
    args = dict(reports=[dated()], returns_by_symbol=None, close_history={"2330": (DATES, CLOSES)})
    return propose(pipe, **{**args, **kw})


@pytest.mark.parametrize("extra", [
    {"requested_as_of": "2026-09-14"}, {"requested_as_of": "2026-09-16"},
    {"requested_as_of": "2100-01-01"}, {"requested_as_of": True}, {"requested_as_of": "2026-09-31"},
    {"latest_bar": ""}, {"latest_bar": "2026-09-10"}, {"applied": 1},
    {"requested_as_of": None}, {"latest_bar": None},
])
def test_inconsistent_cutoffs_cannot_change_existing_holdings(pipe, extra):
    plan = propose_dated(pipe, reports=[dated(**extra)], current_positions={"2330": 3})
    assert not plan.parent_orders and not plan.return_dates
    assert any("DATA_UNAVAILABLE: 2330" in msg for msg in plan.diagnostics)


def test_weekend_uses_exact_preceding_session(pipe):
    friday = "2026-09-11"
    plan = propose_dated(pipe, reports=[dated(latest=friday, requested_as_of="2026-09-13")],
                         current_prices={"2330": CLOSES[DATES.index(friday)]})
    assert plan.parent_orders and plan.return_dates[-1] == friday


def test_common_closes_precede_differencing_even_if_one_security_skips_a_session(pipe, monkeypatch):
    captured = {}
    original = pipe.generate_rebalance_plan

    def record(**kwargs):
        captured.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(pipe, "generate_rebalance_plan", record)
    days = DATES[:7] + DATES[8:]
    plan = propose_dated(pipe, reports=[dated(), dated("2317")],
                         close_history={"2330": (DATES, CLOSES), "2317": (days, SECOND[:7] + SECOND[8:])})
    assert plan.return_dates == days and len(plan.parent_orders) == 2
    first, second = captured["historical_returns"]
    assert len(first) == len(second) == len(days) - 1
    assert first[6] == pytest.approx(CLOSES[8] / CLOSES[6] - 1)
    assert second[6] == pytest.approx(SECOND[8] / SECOND[6] - 1)


def test_last_day_mismatch_and_undated_returns_cannot_satisfy_dated_plan(pipe):
    plan = propose_dated(pipe, reports=[dated(), dated("2317", DATES[-2])],
                         close_history={"2330": (DATES, CLOSES), "2317": (DATES[:-1], SECOND[:-1])},
                         current_prices={"2330": CLOSES[-1], "2317": SECOND[-2]})
    assert not plan.parent_orders and any("Last close dates differ" in msg for msg in plan.diagnostics)
    assert not propose(pipe, reports=[dated()]).parent_orders
    assert not propose(pipe, reports=[dated()], historical_returns=[RETURNS], returns_by_symbol=None).parent_orders


@pytest.mark.parametrize("history", [
    None, (DATES, CLOSES[:-1]), (DATES[:-1], CLOSES[:-1]), (DATES, CLOSES[:-1] + [600.05]),
    (DATES[:-2] + [DATES[-3], DAY], CLOSES), (DATES[::-1], CLOSES),
    (DATES, [False] + CLOSES[1:]), (DATES, [float("nan")] + CLOSES[1:]),
    (["2026-05-03"] + DATES[1:], CLOSES), (["2026-06-31"] + DATES[1:], CLOSES),
])
def test_no_substitution_of_malformed_explicit_close_history(pipe, history, monkeypatch):
    monkeypatch.setattr("core.data_provider.DataProvider._load_cached_kline", lambda *a, **k: pytest.fail("fallback"))
    assert not propose_dated(pipe, close_history={"2330": history}).parent_orders


def test_market_impact_needs_observed_volumes_and_twenty_consecutive_returns(pipe):
    kwargs = {"execution_algo": RebalanceStrategy.ALMGREN_CHRISS}
    for volumes in (None, [], VOLUME[:-1], VOLUME[:-1] + [0], VOLUME[:-1] + [True], [1.5] * len(DATES)):
        assert not propose_dated(pipe, volume_history={"2330": volumes}, **kwargs).parent_orders
    for dates, closes, vols in (
        (DATES[-20:], CLOSES[-20:], VOLUME[-20:]),
        (DATES[:-2] + [DAY], CLOSES[:-2] + [600], VOLUME[:-1]),
        (DATES, [600] * len(DATES), VOLUME),
    ):
        plan = propose_dated(pipe, close_history={"2330": (dates, closes)}, volume_history={"2330": vols}, **kwargs)
        assert not plan.parent_orders and any("DATA_UNAVAILABLE: 2330" in msg for msg in plan.diagnostics)


def test_only_completed_profile_on_signal_day_prices_the_slices(pipe):
    from statistics import mean, pstdev

    last_20 = [new / prev - 1 for new, prev in zip(CLOSES[-20:], CLOSES[-21:-1], strict=True)]
    for later in (0, 999999999):
        plan = propose_dated(pipe, close_history={"2330": (DATES + ["2026-09-16"], CLOSES + [later])},
                             volume_history={"2330": VOLUME + [later]}, current_cash=5_000,
                             execution_algo=RebalanceStrategy.ALMGREN_CHRISS)
        assert plan.return_dates == DATES
        parent, = plan.parent_orders
        assert parent.details["execution_as_of"] == DAY
        assert parent.details["adv_20_shares"] == mean(VOLUME[-20:]) < 1000
        assert parent.details["daily_volatility"] == pytest.approx(pstdev(last_20))
        assert 0 < parent.details["daily_volatility"] < 0.005
        assert 0 < sum(o.quantity for o in plan.child_orders) == parent.quantity
        assert all(0 < o.price <= parent.price for o in plan.child_orders)
        assert 0 < plan.reserved_buy_cash <= 5_000


def test_proportional_buy_budget_is_order_independent_and_bounds_every_split():
    import random
    from decimal import Decimal

    rng = random.Random(42)
    for n in range(1, 16):
        prices = {str(i): rng.randint(1, 500000) / 100 for i in range(n)}
        buys = [(s, rng.randint(1, 5000)) for s in prices]
        rank = {s: rng.randint(70, 99) for s in prices}
        for budget in (0, 100, 10000, rng.randint(1, 10000000), 10**12):
            cash = Decimal(budget)
            count = rng.randint(1, 30)
            result = module._funded_quantities(buys, prices, cash, count, rank)
            assert result == module._funded_quantities(buys[::-1], prices, cash, count, rank)
            assert all(0 <= result[s] <= desired for s, desired in buys)
            assert sum(module._buy_reserve(prices[s], q, count) for s, q in result.items()) <= cash
            for sym, qty in result.items():
                cuts = sorted([0, qty] + [rng.randint(0, qty) for _ in range(count - 1)])
                amounts = [Decimal(str(prices[sym])) * (b - a) for a, b in zip(cuts, cuts[1:]) if b > a]
                actual = sum(v + max(Decimal(str(BROKER_MIN_COMMISSION_TWD)),
                                     v * Decimal(str(STATUTORY_COMMISSION_RATE)))
                             for v in amounts)
                assert actual <= module._buy_reserve(prices[sym], qty, count)

"""The block end must not liquidate at a stale quote or invent auction priority."""
from dataclasses import replace

import pandas as pd
import pytest

from core.tick_mesh import ordinary_equity_band
from taiwan_strategy.backtest.engine import BacktestConfig, run_backtest
from taiwan_strategy.backtest.walkforward import _daily_sharpe, _return_pct

DAYS = ["2026-05-04", "2026-05-05", "2026-05-06", "2026-05-07"]


def inputs(direction=1):
    quote = dict(open=100., high=101., low=99., close=100., volume=10_000_000)
    clock = pd.DataFrame([dict(date=day, **quote) for day in DAYS])
    signals = pd.DataFrame([dict(stock_id="2330", signal_date=DAYS[0], direction=direction,
                                 confidence=90, period="mid", entry_price=100., stop_mult=2, atr=4, industry="tech")])
    config = BacktestConfig(DAYS[0], DAYS[-1], initial_capital=10000000.,
                            short_inventory={DAYS[1]: {"2330": 5000}})
    return config, signals, {"2330": clock.copy(), "clock": clock}


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("case", ["missing", "halt", "corrupt", "locked"])
def test_no_backdating_no_forced_release_and_no_walk_forward_score(direction, case):
    config, signals, data = inputs(direction)
    market = data["2330"]
    if case == "missing":
        data["2330"] = market.iloc[:-1]
    elif case == "corrupt":
        market.loc[3, "high"] = 80.
    else:
        price = 100 - 10 * direction
        market.loc[3] = [DAYS[-1], price, price, price, price, 100000 if case == "locked" else 0]
    result = run_backtest(config, signals, data)
    assert not result.trades and result.open_positions == 1
    item, = result.unsettled
    locked = case == "locked"
    assert item["reason"] == ("LOCKED_EXIT_QUEUE" if locked else "NO_CURRENT_SETTLEMENT_BAR")
    assert item["last_mark_date"] == DAYS[-1 if locked else -2]
    assert item["stock_id"] == "2330" and item["direction"] == direction
    assert not result.metrics["settled"] and not result.metrics["statistical_gate"]["gate_passed"]
    assert _daily_sharpe(result) is None
    with pytest.raises(ValueError, match="settled"):
        _return_pct(result)
    last, prev = result.equity_curve.iloc[-1], result.equity_curve.iloc[-2]
    assert last.stale_marks == int(not locked)
    assert last.open_positions == prev.open_positions == 1
    assert last.cash == prev.cash
    assert last.market_value == item["shares"] * (100 - 10 * direction if locked else 100) * direction
    if direction < 0:
        assert last.locked_margin == prev.locked_margin > 0
        assert last.short_proceeds == prev.short_proceeds > 0
    assert last.total_equity == pytest.approx(last.cash + last.market_value + last.short_proceeds + last.locked_margin)
    assert last.daily_return == pytest.approx(last.total_equity / prev.total_equity - 1)


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("opens_later", [True, False])
def test_opening_limit_uses_only_observable_open_and_prior_reference(side, opens_later):
    config, signals, data = inputs(side)
    price = 100 + 10 * side
    low, high = (min(price, 100), max(price, 100)) if opens_later else (price, price)
    data["2330"].loc[1] = [DAYS[1], price, high, low, price, 500000]
    result = run_backtest(config, signals, data)
    assert not result.trades and result.decisions[0]["reason"] == "opening_queue_unknown"
    # Preserve the published study's assumption for direct comparisons.
    original = run_backtest(replace(config, assume_opening_priority=True), signals, data)
    assert original.decisions[0]["reason"] == "entered"
    with pytest.raises(ValueError, match="priority"):
        run_backtest(replace(config, assume_opening_priority=1), signals, data)


def test_dated_reference_takes_precedence_over_yesterdays_close():
    config, signals, data = inputs()
    market = data["2330"]
    market.loc[1] = [DAYS[1], 99., 99., 98., 99., 5000]
    assert run_backtest(config, signals, data).decisions[0]["reason"] == "entered"
    market["reference_price"] = [100., 90., 99., 100.]
    assert run_backtest(config, signals, data).decisions[0]["reason"] == "opening_queue_unknown"


@pytest.mark.parametrize("mode", ["T1_open", "T1_open_slippage", "T1_pullback_limit"])
@pytest.mark.parametrize(("field", "value"), [
    ("volume", 0), ("volume", -1), ("volume", float("nan")), ("volume", 2.25),
    ("low", 101), ("high", 98), ("close", float("inf")), ("close", 102),
])
def test_missing_or_invalid_execution_bar_expires_without_retrying_later(mode, field, value):
    config, signals, data = inputs()
    data["2330"] = data["2330"].astype({field: float})
    data["2330"].loc[1, field] = value
    result = run_backtest(replace(config, entry_mode=mode), signals, data)
    assert not result.trades and result.decisions[0]["reason"] == "invalid_or_untraded_bar"
    assert result.metrics["settled"] and result.equity_curve.cash.eq(config.initial_capital).all()


def test_suspension_mid_holding_marks_last_close_and_waits_for_a_new_executable_quote():
    config, signals, data = inputs()
    data["2330"].loc[2] = [DAYS[2], 85, 85, 85, 85, 0]
    result = run_backtest(config, signals, data)
    assert result.equity_curve.stale_marks.tolist() == [0, 0, 1, 0]
    assert result.trades[0].exit_date == DAYS[-1] and result.trades[0].exit_reference == 100
    assert result.metrics["settled"] and not result.unsettled


def test_ordinary_share_band_uses_historical_session_and_inward_ticks():
    assert ordinary_equity_band(100, session="2015-05-29") == (93, 107)
    assert ordinary_equity_band(100, session="2015-06-01") == (90, 110)
    assert ordinary_equity_band(33.65, session="2021-05-18") == (30.30, 37)

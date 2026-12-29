"""Price-time and zero-value regressions from the 7cd672e review."""
import pandas as pd
import pytest

from taiwan_strategy.backtest.engine import BacktestConfig, Position, _check_exit
from taiwan_strategy.risk.health_monitor import HealthMonitor

DATE = "2026-04-02"


def exit_at(side, stop, trailing, opening, low, high, close, **extra):
    pos = Position("2330", "2026-04-01", 100, 1000, 100000, stop, trailing, 1,
                   direction=side, period="mid", atr=3, peak_close=100, max_hold_days=10)
    bar = dict(date=DATE, open=opening, low=low, high=high, close=close, **extra)
    return _check_exit(pos, bar, BacktestConfig("2026-04-01", DATE), current_date=DATE)[0]


@pytest.mark.parametrize("side", [1, -1])
def test_close_cannot_cancel_an_earlier_stop(side):
    low, high = (90.5, 101) if side == 1 else (99, 109.5)
    stop = 100 - 5 * side
    for move in (9.4, 9.5):
        assert exit_at(side, stop, 0, 100, low, high, 100 - side * move) == stop
    assert exit_at(side, stop, 0, 100 - side * 9.5, low, high, 100 - side * 9.5) == 100 - side * 9.5


@pytest.mark.parametrize("side", [1, -1])
def test_protective_stop_precedes_less_protective_stop(side):
    assert exit_at(side, 100 - 8 * side, 100 - side, 100, 91, 109, 100) == 100 - side
    assert exit_at(side, 100 - 8 * side, 100 - side, 100 - 3 * side, 91, 109, 100) == 100 - 3 * side


def test_queue_requires_a_single_price_and_respects_dated_reference():
    assert exit_at(1, 95, 0, 90, 90, 90, 90) is None
    assert exit_at(1, 95, 0, 90, 90, 90, 90, reference_price=98) == 90
    assert exit_at(-1, 105, 0, 110, 110, 110, 110) is None


def health(values):
    monitor = HealthMonitor()
    monitor.record_trades_from_df(pd.DataFrame({"pnl_pct": values, "confidence": 100}))
    return monitor.evaluate(1_000_000)


def test_zero_is_an_observation_and_insufficient_samples_are_distinct():
    flat, win = [health([-0.5] * 19 + [last]) for last in (0, 0.01)]
    assert flat.score <= win.score and not flat.can_open_new and flat.position_size_factor == 0
    assert flat.win_rate_short == flat.profit_factor_short == flat.high_conf_hit_rate == 0
    assert health([1] * 4).to_dict()["win_rate_short"] is None
    assert health([1] * 20).to_dict()["profit_factor_short"] is None


def test_reopening_is_dated_scoped_and_does_not_erase_the_ledger():
    from types import SimpleNamespace
    from taiwan_strategy.backtest.breaker import BreakerReviews
    dates = ["2026-04-01", DATE, "2026-04-07"]
    cfg = BacktestConfig(dates[0], dates[-1], breaker_reviews=((DATE, "mid", "review 17"),))
    reviews = BreakerReviews(cfg, dates)
    trades = [SimpleNamespace(period=p, pnl_pct=-1, exit_date="2026-03-31")
              for p in ("mid", "short") for _ in range(20)]
    with pytest.raises(ValueError):
        BreakerReviews(cfg, dates).evaluate(DATE, trades)
    assert reviews.evaluate(dates[0], trades)["mid"]["is_triggered"]
    state = reviews.evaluate(DATE, trades)
    assert state["short"]["is_triggered"] and state["mid"]["sample_size"] == 0
    assert len(trades) == 40 and reviews.audit[0]["reason"] == "review 17"
    assert reviews.evaluate(dates[-1], trades + trades)["mid"]["is_triggered"]
    cfg.breaker_reviews = ((DATE, "mid", ""),)
    with pytest.raises(ValueError):
        BreakerReviews(cfg, dates)


def test_replay_needs_a_review_when_no_more_positions_can_exit():
    from taiwan_strategy.backtest.engine import run_backtest

    days = pd.bdate_range("2025-02-03", periods=80).strftime("%Y-%m-%d").tolist()
    prices = pd.DataFrame(dict(date=days, open=100., high=101., low=94., close=100., volume=5000000))
    signals = pd.DataFrame([dict(signal_date=d, stock_id="2603", direction=1, period="mid",
                                 entry_price=100., stop_price=96., atr=2., stop_mult=2.,
                                 confidence=75., industry="航運業") for d in days[::3]])

    def replay(schedule=()):
        cfg = BacktestConfig(days[0], days[-1], initial_capital=10_000_000, breaker_reviews=schedule)
        return run_backtest(cfg, signals, {"2603": prices})

    paused = replay()
    assert paused.decisions[-1]["reason"] == "circuit_breaker_long"
    # The same stop loss repeats twenty times. A zero win rate trips the breaker,
    # while zero dispersion leaves trade Sharpe undefined.
    assert paused.decisions[-1]["sample_size"] == 20
    assert paused.decisions[-1]["win_rate"] == 0
    assert paused.decisions[-1]["trade_sharpe"] is None
    assert "breaker_reviews" not in paused.metrics
    resumed = replay(((days[69], "mid", "review 17"),))
    assert resumed.decisions[:23] == paused.decisions[:23]
    assert resumed.decisions[23]["sample_size"] == 0
    assert resumed.decisions[23]["entry_date"] == days[70]
    assert resumed.metrics["breaker_reviews"][0]["sample_size"] == 20
    assert len(resumed.trades) > len(paused.trades) == 20

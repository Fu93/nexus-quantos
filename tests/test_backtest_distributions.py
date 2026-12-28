"""Count entries after their last exit and preserve the loss sign in tail statistics."""
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from taiwan_strategy.backtest.engine import _compute_trade_metrics, compute_backtest_metrics


def leg(symbol, pnl, days, day="2026-11-03"):
    return SimpleNamespace(stock_id=symbol, signal_date=day, entry_date=day, hold_days=days, pnl_net=pnl)


def test_partial_wins_and_losses_recombine_before_counting_or_computing_ratios():
    legs = [leg("2603", 120, 2), leg("2603", -100, 4), leg("2330", -40, 3),
            leg("2603", 5, 1, "2026-11-12"), leg("2603", -5, 3, "2026-11-12")]
    info = _compute_trade_metrics(legs)
    assert (info["total_trades"], info["exit_count"], info["flat_count"]) == (3, 5, 1)
    assert info["win_count"] == info["loss_count"] == 1
    assert info["win_rate_pct"] == 33.3 and info["profit_factor"] == .5
    assert (info["avg_win"], info["avg_loss"], info["avg_hold_days"]) == (20, 40, 3.3)
    assert info["total_pnl"] == info["settled_pnl"] == -20


def test_partial_sale_with_a_position_still_open_moves_cash_but_cannot_score_as_a_win():
    pending = leg("2603", 10, 1)
    result = _compute_trade_metrics([pending, leg("2330", -3, 4)], [pending])
    assert result["win_rate_pct"] == 0 and result["win_count"] == 0 and result["loss_count"] == 1
    assert result["total_pnl"] == 7 and result["settled_pnl"] == -3
    assert result["exit_count"] == 2 and result["total_trades"] == 1


@pytest.mark.parametrize("legs", [[], [leg("2330", 1, 5)], [leg("2330", 0, 3)]])
def test_missing_denominators_are_null_and_strict_json(legs):
    info = _compute_trade_metrics(legs)
    assert info["profit_factor"] is None and info["avg_loss"] is None
    assert legs or info["win_rate_pct"] is None
    json.dumps(info, allow_nan=False)


def curve(returns):
    r = np.asarray(returns, dtype=float)
    return pd.DataFrame({"daily_return": r, "total_equity": 100_000 * np.cumprod(1 + r)})


def test_no_fake_omega_and_positive_returns_are_not_reported_as_a_tail_loss():
    info = compute_backtest_metrics(curve([.01] * 20))
    assert info["omega_ratio"] is None and info["cvar_95_pct"] == 0.
    assert compute_backtest_metrics(curve([.02] * 19))["cvar_95_pct"] is None


def test_tail_size_is_exact_even_on_ties_and_the_first_loss_counts_in_drawdown():
    info = compute_backtest_metrics(curve([-.05, -.03, -.03] + [.01] * 37))
    assert info["cvar_95_pct"] == 4.
    assert info["max_drawdown"] == round((.95 * .97 ** 2 - 1) * 100, 2)


@pytest.mark.parametrize(("field", "value"), [
    ("daily_return", np.nan), ("daily_return", np.inf), ("daily_return", -1.),
    ("total_equity", 0), ("total_equity", np.inf), ("total_equity", 500.0),
])
def test_inconsistent_daily_observations_fail_closed(field, value):
    account = curve([.01] * 22)
    account.loc[1, field] = value
    with pytest.raises(ValueError):
        compute_backtest_metrics(account)

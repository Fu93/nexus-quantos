"""Rolling, flat-start evaluation of the daily engine.

Fit stops and holding limits on completed sessions only. Each test starts
with fresh cash. Returns are in percentage points, positive ratios in [0, 1].
A window with no usable fit holds cash and has no retention ratio.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from itertools import product
from math import isfinite, sqrt
from typing import Any

import numpy as np
import pandas as pd

from core.trading_constants import TRADING_DAYS_PER_YEAR
from .engine import BacktestConfig, BacktestPrices, BacktestResult, MARKET_REGIMES, run_backtest


DEFAULT_TRAIN_DAYS = 120
DEFAULT_TEST_DAYS = 40
DEFAULT_STEP_DAYS = 40
MIN_WINDOWS = 3
OVERFIT_RATIO_THRESHOLD = 0.5
STOP_MULTIPLIERS = (1.5, 2.0, 2.5, 3.0)
HOLD_LIMITS = (10, 20, 30, 40)


@dataclass
class WindowResult:
    window_id: int
    is_start: str
    is_end: str
    oos_start: str
    oos_end: str
    is_metrics: dict = field(default_factory=dict)
    oos_metrics: dict = field(default_factory=dict)
    is_trades: int = 0
    oos_trades: int = 0
    oos_return: float = 0.0
    is_return: float = 0.0
    overfit_ratio: float | None = None
    best_stop_mult: float | None = None
    best_max_hold: int | None = None

    @property
    def status(self) -> str:
        if self.best_stop_mult is None:
            return "NO_FIT"
        if not self.oos_trades:
            return "FLAT"
        if self.overfit_ratio is None:
            return "NONPOSITIVE_IS"
        return "OK" if self.overfit_ratio >= OVERFIT_RATIO_THRESHOLD else "OVERFIT"


@dataclass
class WalkForwardResult:
    total_windows: int = 0
    windows: list[WindowResult] = field(default_factory=list)
    oos_avg_return: float | None = None
    oos_std_return: float | None = None
    oos_positive_ratio: float | None = None
    oos_avg_sharpe: float | None = None
    oos_sharpe_std: float | None = None
    avg_overfit_ratio: float | None = None
    is_overfitted: bool | None = None
    consistency_score: float | None = None
    recommendation: str = ""
    train_days: int = DEFAULT_TRAIN_DAYS
    test_days: int = DEFAULT_TEST_DAYS
    step_days: int = DEFAULT_STEP_DAYS
    unused_sessions: int = 0


def _generate_date_windows(
    all_dates: list[str],
    train_days: int = DEFAULT_TRAIN_DAYS,
    test_days: int = DEFAULT_TEST_DAYS,
    step_days: int = DEFAULT_STEP_DAYS,
) -> list[tuple[str, str, str, str]]:
    periods = train_days, test_days, step_days
    if (any(type(n) is not int for n in periods)
            or train_days < 2 or test_days < 2 or step_days <= 0):
        raise ValueError("Use integer train/test lengths >= 2 and a positive step")
    size = train_days + test_days
    return [
        (all_dates[i], all_dates[i + train_days - 1], all_dates[i + train_days], all_dates[i + size - 1])
        for i in range(0, len(all_dates) - size + 1, step_days)
    ]


def _dates(column: pd.Series) -> pd.Series:
    if column.isna().any():
        raise ValueError("Missing session date")
    return pd.to_datetime(column, errors="raise").dt.strftime("%Y-%m-%d")


def _require_research_sample(signals, config):
    config.validate()
    if config.entry_mode == "T_close":
        raise ValueError("T_close is diagnostic only and cannot be used for validation")
    if "recorded_entry_date" in signals:
        raise ValueError("A selected cohort of recorded fills cannot validate or fit a strategy")


def _observed_window(signals, start, end, days=None):
    """Keep dated scanner metadata inside the same training or test boundary."""
    timeline = signals.attrs.get("market_sessions")
    if timeline is None:
        return signals
    scoped = {d: info for d, info in timeline.items() if start <= d <= end}
    if days is not None and sorted(scoped) != days:
        raise ValueError("Incomplete scanner session calendar")
    if any(not isinstance(info, Mapping) or not isinstance(info.get("regime"), str)
           or info["regime"] not in MARKET_REGIMES for info in scoped.values()):
        raise ValueError("Unknown market regime during the evaluation window")
    result = signals.copy()
    result.attrs["market_sessions"] = scoped
    return result


def _prepare_inputs(signals_df, price_data, base_config, regime_at_date):
    _require_research_sample(signals_df, base_config)
    signals = signals_df.assign(signal_date=_dates(signals_df["signal_date"]))
    frames = {}
    calendar = set()
    for sid, frame in price_data.items():
        if not {"date", "open", "high", "low", "close"}.issubset(frame):
            raise ValueError(f"Incomplete quote schema for {sid}")
        bars = frame.assign(date=_dates(frame["date"])).sort_values("date")
        if bars.date.duplicated().any():
            raise ValueError(f"Duplicate session for {sid}")
        frames[sid] = bars
        calendar.update(bars.date)
    # Signals can be sparse. The last signal is not an end-of-test boundary.
    start = base_config.start_date or signals.signal_date.min()
    end = base_config.end_date or max(calendar, default=start)
    days = sorted(day for day in calendar if start <= day <= end)
    signals = _observed_window(signals[signals.signal_date.between(start, end)], start, end, days)
    for sid, group in signals.groupby("stock_id", dropna=False):
        if sid not in frames or not group.signal_date.isin(frames[sid].date).all():
            raise ValueError(f"Missing signal-day quote for {sid}")

    return signals, frames, days, _checked_regimes(signals, regime_at_date)


def _checked_regimes(signals, regimes):
    """Validate the direct grid entry point and the rolling evaluator alike."""
    if regimes is None and "regime" in signals:
        pairs = signals[["signal_date", "regime"]].drop_duplicates()
        if pairs.signal_date.duplicated().any():
            raise ValueError("Conflicting market regimes on one session")
        regimes = dict(zip(pairs.signal_date, pairs.regime))
    if regimes is not None:
        regimes = {pd.Timestamp(d).date().isoformat(): value for d, value in regimes.items()}
        if any(not isinstance(regimes.get(d), str) or regimes[d] not in MARKET_REGIMES for d in signals.signal_date):
            raise ValueError("Missing signal-day market regime")
        timeline = signals.attrs.get("market_sessions")
        if timeline is not None and any(timeline[d]["regime"] != regimes[d] for d in signals.signal_date):
            raise ValueError("Signal regime disagrees with the observed session")
        if "regime" in signals and not signals.regime.eq(signals.signal_date.map(regimes)).fillna(False).all():
            raise ValueError("Conflicting signal and validation regimes")
    return regimes


def _slice(signals, frames, regimes, start, end):
    rows = _observed_window(signals[signals.signal_date.between(start, end)], start, end)
    # The opening impact calculation uses the preceding 20 completed bars.
    # Keep that history even though the portfolio starts flat.
    prices = {}
    for sid, frame in frames.items():
        left = max(0, frame.date.searchsorted(start) - 20)
        right = frame.date.searchsorted(end, side="right")
        if left < right:
            prices[sid] = frame.iloc[left:right]
    states = None if regimes is None else {d: regimes[d] for d in rows.signal_date}
    return rows, prices, states


def _daily_sharpe(result: BacktestResult) -> float | None:
    # Select before display rounding. Flat portfolios have undefined Sharpe.
    if result.equity_curve.empty or result.open_positions or not result.trades:
        return None
    returns = result.equity_curve["daily_return"].to_numpy(dtype=float)
    if not np.isfinite(returns).all():
        raise ValueError("Non-finite daily return")
    if len(returns) < 2 or np.ptp(returns) == 0:
        return None
    return float(returns.mean() / returns.std(ddof=1) * sqrt(TRADING_DAYS_PER_YEAR))


def _return_pct(result: BacktestResult) -> float:
    if result.equity_curve.empty or result.open_positions:
        raise ValueError("No settled equity curve")
    final = float(result.equity_curve.total_equity.iloc[-1])
    if not isfinite(final):
        raise ValueError("Invalid settled equity")
    return (final - result.config.initial_capital) / result.config.initial_capital * 100


def fit_parameters(
    config: BacktestConfig, signals: pd.DataFrame, prices: dict[str, pd.DataFrame],
    regimes: dict[str, str] | None = None,
) -> BacktestResult | None:
    """Fit the declared grid on a training slice. Keep the first exact tie."""
    _require_research_sample(signals, config)
    if signals.empty:
        return None
    if (not signals.signal_date.between(config.start_date, config.end_date).all()
            or any((frame.date > config.end_date).any() for frame in prices.values())):
        raise ValueError("Training slice crosses the fit boundary")
    book = BacktestPrices(prices)
    if "market_sessions" in signals.attrs:
        days = [day for day in book.calendar if config.start_date <= day <= config.end_date]
        signals = _observed_window(signals, config.start_date, config.end_date, days)
    regimes = _checked_regimes(signals, regimes)
    best = None
    highest = -float("inf")
    for stop, hold in product(STOP_MULTIPLIERS, HOLD_LIMITS):
        cfg = replace(config, override_stop_mult=stop, override_max_hold=hold)
        candidate = run_backtest(cfg, signals, book, regimes)
        score = _daily_sharpe(candidate)
        if score is not None and isfinite(score) and score > highest:
            highest, best = score, candidate
    return best


def _summarize(result: WalkForwardResult) -> None:
    windows = result.windows
    result.total_windows = len(windows)
    returns = [w.oos_return for w in windows]
    sharpes = [w.oos_metrics["sharpe"] for w in windows if w.oos_metrics.get("sharpe") is not None]
    ratios = [w.overfit_ratio for w in windows if w.overfit_ratio is not None]
    result.oos_avg_return = float(np.mean(returns))
    result.oos_std_return = float(np.std(returns))
    result.oos_positive_ratio = sum(r > 0 for r in returns) / len(returns)
    if sharpes:
        result.oos_avg_sharpe = float(np.mean(sharpes))
    if len(sharpes) > 1:
        result.oos_sharpe_std = float(np.std(sharpes))
    if ratios:
        result.avg_overfit_ratio = float(np.mean(ratios))
    if len(ratios) < MIN_WINDOWS or not sharpes:
        result.recommendation = "INSUFFICIENT_COMPARABLE_WINDOWS"
        return
    result.is_overfitted = result.avg_overfit_ratio < OVERFIT_RATIO_THRESHOLD
    # Retain the existing descriptive score. It has no inferential meaning.
    consistency = (
        result.oos_positive_ratio * 40
        + max(0, min(20, result.oos_avg_return / 2))
        + max(0, min(20, 20 - result.oos_std_return))
        + max(0, min(10, result.oos_avg_sharpe * 5))
        + (0 if result.is_overfitted else 10)
    )
    result.consistency_score = round(min(100, consistency), 1)
    result.recommendation = "LOW_RETENTION" if result.is_overfitted else "DESCRIPTIVE_ONLY"


def run_walk_forward(
    signals_df: pd.DataFrame,
    price_data: dict[str, pd.DataFrame],
    base_config: BacktestConfig,
    train_days: int = DEFAULT_TRAIN_DAYS,
    test_days: int = DEFAULT_TEST_DAYS,
    step_days: int = DEFAULT_STEP_DAYS,
    regime_at_date: dict[str, str] | None = None,
) -> WalkForwardResult:
    """Use the configured trading calendar, with no cross-window positions."""
    result = WalkForwardResult(train_days=train_days, test_days=test_days, step_days=step_days)
    known_scan = bool(signals_df.attrs.get("market_sessions"))
    if (signals_df.empty and not known_scan) or not price_data:
        result.recommendation = "DATA_UNAVAILABLE"
        return result

    signals, prices, days, regimes = _prepare_inputs(signals_df, price_data, base_config, regime_at_date)
    windows = _generate_date_windows(days, train_days, test_days, step_days)
    if len(windows) < MIN_WINDOWS or (signals.empty and not known_scan):
        result.recommendation = "INSUFFICIENT_WINDOWS"
        return result
    result.unused_sessions = len(days) - 1 - days.index(windows[-1][-1])

    for i, dates in enumerate(windows):
        window = WindowResult(window_id=i, is_start=dates[0], is_end=dates[1],
                              oos_start=dates[2], oos_end=dates[3])
        result.windows.append(window)
        window.is_metrics = {"total_trades": 0}
        window.oos_metrics = {"total_trades": 0}
        trained = fit_parameters(
            replace(base_config, start_date=window.is_start, end_date=window.is_end),
            *_slice(signals, prices, regimes, window.is_start, window.is_end),
        )
        if trained is None:
            continue
        window.is_metrics = trained.metrics
        window.is_trades = len(trained.trades)
        window.is_return = _return_pct(trained)
        window.best_stop_mult = trained.config.override_stop_mult
        window.best_max_hold = trained.config.override_max_hold
        cfg = replace(trained.config, start_date=window.oos_start, end_date=window.oos_end)
        oos_inputs = _slice(signals, prices, regimes, window.oos_start, window.oos_end)
        if not oos_inputs[0].empty:
            tested = run_backtest(cfg, *oos_inputs)
            window.oos_metrics = tested.metrics
            window.oos_trades = len(tested.trades)
            window.oos_return = _return_pct(tested)
        if window.is_return > 0:
            window.overfit_ratio = (window.oos_return / test_days) / (window.is_return / train_days)

    _summarize(result)
    return result


def walkforward_summary_to_dict(result: WalkForwardResult) -> dict:
    """Stable JSON for the API and CLI. Undefined measurements remain null."""
    def rounded(number):
        return None if number is None else round(number, 6)

    return {
        "total_windows": result.total_windows,
        "train_days": result.train_days,
        "test_days": result.test_days,
        "step_days": result.step_days,
        "unused_sessions": result.unused_sessions,
        "cash_windows": sum(not w.oos_trades for w in result.windows),
        "comparable_windows": sum(w.overfit_ratio is not None for w in result.windows),
        "oos_avg_return": rounded(result.oos_avg_return),
        "oos_std_return": rounded(result.oos_std_return),
        "oos_positive_ratio": rounded(result.oos_positive_ratio),
        "oos_avg_sharpe": rounded(result.oos_avg_sharpe),
        "oos_sharpe_std": rounded(result.oos_sharpe_std),
        "avg_overfit_ratio": rounded(result.avg_overfit_ratio),
        "is_overfitted": result.is_overfitted,
        "consistency_score": result.consistency_score,
        "recommendation": result.recommendation,
        "windows": [
            {
                "window_id": w.window_id,
                "is_start": w.is_start, "is_end": w.is_end,
                "oos_start": w.oos_start, "oos_end": w.oos_end,
                "is_period": f"{w.is_start} ~ {w.is_end}",
                "oos_period": f"{w.oos_start} ~ {w.oos_end}",
                "is_return": rounded(w.is_return) if w.is_trades else None,
                "oos_return": rounded(w.oos_return),
                "overfit_ratio": rounded(w.overfit_ratio),
                "is_trades": w.is_trades, "oos_trades": w.oos_trades,
                "best_stop_mult": w.best_stop_mult, "best_max_hold": w.best_max_hold,
                "status": w.status,
            }
            for w in result.windows
        ],
    }


def run_parameter_sensitivity_analysis(
    signals_df: pd.DataFrame,
    price_data: dict[str, pd.DataFrame],
    base_config: BacktestConfig,
    param_variations: list[float] | None = None,
) -> dict[str, Any]:
    """Vary position and risk limits together. Undefined Sharpe cannot certify stability."""
    _require_research_sample(signals_df, base_config)
    if param_variations is None:
        param_variations = [-0.20, -0.10, 0.0, 0.10, 0.20]
    results = []
    regimes = None
    if not signals_df.empty and price_data:
        signals_df, price_data, _, regimes = _prepare_inputs(signals_df, price_data, base_config, None)
    for var in param_variations:
        if isinstance(var, bool) or not isinstance(var, (int, float)) or not isfinite(var) or var <= -1:
            raise ValueError("Invalid risk variation")
        cfg = replace(
            base_config,
            max_position_pct=base_config.max_position_pct * (1.0 + var),
            risk_per_trade=base_config.risk_per_trade * (1.0 + var),
        )
        bt_res = run_backtest(cfg, signals_df, price_data, regimes)
        results.append({
            "variation_pct": round(var * 100, 1),
            "risk_per_trade": round(cfg.risk_per_trade, 4),
            "max_position_pct": round(cfg.max_position_pct, 4),
            "total_return_pct": bt_res.metrics.get("cum_return"),
            "sharpe": bt_res.metrics.get("sharpe"),
            "max_drawdown": bt_res.metrics.get("max_drawdown"),
        })

    values = [r["sharpe"] for r in results if r["sharpe"] is not None and isfinite(r["sharpe"])]
    mean = float(np.mean(values)) if values else None
    std = float(np.std(values)) if len(values) > 1 else None
    complete = len(values) == len(results) and std is not None
    cv = std / mean if complete and mean > 0 else None
    return {
        "sensitivity_grid": results,
        "sharpe_mean": round(mean, 2) if mean is not None else None,
        "sharpe_std": round(std, 2) if std is not None else None,
        "coefficient_of_variation": round(cv, 3) if cv is not None else None,
        "is_stable": (cv is not None and cv < 0.35) if complete else None,
    }

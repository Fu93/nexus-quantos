"""One explicitly in-sample stress test for the terminal tour and benchmark.

This is an intentionally simple rule with the breaker disabled. The dashboard
runs the actual scanner separately and records each entry decision.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from core.frozen_prices import exchange_shares
from core.indicators import calc_indicators
from core.portfolio_history import aligned_returns
from core.tick_mesh import round_to_tick
from taiwan_strategy.backtest.engine import BacktestConfig, BacktestResult, run_backtest

# Market caps and BL views are scenario inputs, not historical observations.
SECTORS = {
    "2330": "Semiconductors", "2454": "Semiconductors",
    "2317": "Other electronics", "2382": "Computers", "2603": "Shipping",
}
MARKET_CAPS = (52.0e12, 2.2e12, 2.9e12, 1.1e12, 0.45e12)
VIEW_SCORES = (86.0, 79.0, 74.0, 77.0, 68.0)


def load_bars(folder: Path) -> dict[str, pd.DataFrame]:
    frames = {}
    for symbol in (*SECTORS, "0050"):
        source = pd.read_csv(folder / f"{symbol}.csv")
        bars = source.loc[source["volume"] > 0].copy()
        bars["date"] = pd.to_datetime(bars["date"]).dt.strftime("%Y-%m-%d")
        if (len(bars) < 66 or not bars["date"].is_monotonic_increasing
                or not bars["date"].is_unique or not bars["close"].gt(0).all()):
            raise ValueError(f"Invalid benchmark input for {symbol}")
        # Retain the stress study's original calendar and match each date to TWSE.
        bars["volume"] = bars["date"].map(exchange_shares(symbol))
        if not bars["volume"].gt(0).all():
            raise ValueError(f"Missing exchange volume for {symbol}")
        frames[symbol] = calc_indicators(bars.reset_index(drop=True))
    return frames


def allocation_sample(data: dict[str, pd.DataFrame]) -> tuple[list[str], list[list[float]]]:
    return aligned_returns(
        {symbol: (data[symbol]["date"], data[symbol]["close"]) for symbol in SECTORS},
        min_returns=60, window=160,
    )


def ema_signals(
    data: dict[str, pd.DataFrame], sectors: dict[str, str], evaluation_dates: list[str],
) -> pd.DataFrame:
    """The same close-of-day decision rule for both the tour and long replay.

    Prices must have already been filtered to traded observations, sorted by
    session and annotated with causal EMA21 and ATR. Group by date before
    handing the candidates to the backtest's deterministic priority sort.
    """
    by_date = {day: [] for day in evaluation_dates}
    for symbol, industry in sectors.items():
        frame = data[symbol]
        if len(frame) < 65:
            continue
        if not frame["date"].is_monotonic_increasing or not frame["date"].is_unique:
            raise ValueError(f"Unordered or duplicate sessions for {symbol}")
        candidates = (
            frame.date.isin(by_date)
            & (frame.close > frame.ema21)
            & (frame.close > (frame.momentum_base if "momentum_base" in frame else frame.close.shift(20)) * 1.02)
            & (frame.atr > 0)
        )
        for bar in frame.loc[candidates & (pd.RangeIndex(len(frame)) >= 64),
                             ["date", "close", "atr"]].itertuples(index=False):
            close, atr = float(bar.close), float(bar.atr)
            by_date[bar.date].append({
                "stock_id": symbol, "signal_date": bar.date, "period": "short", "direction": 1,
                "entry_price": close, "stop_price": round_to_tick(close - 2 * atr),
                "atr": round(atr, 2), "stop_mult": 2.0, "confidence": 78.0, "industry": industry,
            })
    return pd.DataFrame([row for daily in by_date.values() for row in daily], columns=[
        "stock_id", "signal_date", "period", "direction", "entry_price",
        "stop_price", "atr", "stop_mult", "confidence", "industry",
    ])


def run_stress_test(data: dict[str, pd.DataFrame], *, assume_opening_priority=False) -> BacktestResult:
    calendar = sorted({day for frame in data.values() for day in frame["date"]})
    signals = ema_signals(data, SECTORS, calendar[65::4])
    config = BacktestConfig(
        commit_open=False,  # Preserve the published historical replay.
        start_date=calendar[65], end_date=calendar[-1], initial_capital=10_000_000.0,
        entry_mode="T1_open", intrabar_policy="sl_first", enable_circuit_breaker=False,
        assume_opening_priority=assume_opening_priority,
    )
    result = run_backtest(config, signals, data)
    if result.equity_curve.empty or not result.trades or result.open_positions:
        raise RuntimeError("Expected a non-empty, closed stress test")
    delta = float(result.equity_curve.iloc[-1]["total_equity"]) - config.initial_capital
    if sum(round(trade.pnl_net * 100) for trade in result.trades) != round(delta * 100):
        raise RuntimeError("Sum of closed P&L does not match final equity")
    for trade in result.trades:
        gross = (trade.exit_price - trade.entry_price) * trade.shares * trade.direction
        if round(gross * 100) - round(trade.costs * 100) != round(trade.pnl_net * 100):
            raise RuntimeError("Exit costs do not reconcile")
    return result

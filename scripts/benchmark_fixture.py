"""One explicitly in-sample stress test for the terminal tour and benchmark.

This is an intentionally simple rule with the breaker disabled. The dashboard
runs the actual scanner separately and records each entry decision.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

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
        frames[symbol] = calc_indicators(bars.reset_index(drop=True))
    return frames


def allocation_sample(data: dict[str, pd.DataFrame]) -> tuple[list[str], list[list[float]]]:
    return aligned_returns(
        {symbol: (data[symbol]["date"], data[symbol]["close"]) for symbol in SECTORS},
        min_returns=60, window=160,
    )


def run_stress_test(data: dict[str, pd.DataFrame]) -> BacktestResult:
    calendar = sorted({day for frame in data.values() for day in frame["date"]})
    rows = []
    for day in calendar[65::4]:
        for symbol, industry in SECTORS.items():
            prices = data[symbol]
            past = prices[prices["date"] <= day]
            if len(past) < 65 or past.iloc[-1]["date"] != day:
                continue
            bar = past.iloc[-1]
            close, atr = float(bar["close"]), float(bar["atr"])
            if close > bar["ema21"] and close > past.iloc[-21]["close"] * 1.02 and atr > 0:
                rows.append({
                    "stock_id": symbol, "signal_date": day, "period": "short", "direction": 1,
                    "entry_price": close, "stop_price": round_to_tick(close - 2 * atr),
                    "atr": round(atr, 2), "stop_mult": 2.0, "confidence": 78.0, "industry": industry,
                })
    config = BacktestConfig(
        start_date=calendar[65], end_date=calendar[-1], initial_capital=10_000_000.0,
        entry_mode="T1_open", intrabar_policy="sl_first", enable_circuit_breaker=False,
    )
    result = run_backtest(config, pd.DataFrame(rows), data)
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

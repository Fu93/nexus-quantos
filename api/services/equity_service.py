"""Return series from observed account values, on common closing dates only."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from core.trading_constants import TRADING_DAYS_PER_YEAR


def _dated(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
    if frame["date"].isna().any() or frame["date"].duplicated().any():
        raise ValueError("Dates must be valid and unique")
    return frame.sort_values("date").set_index("date")


def aligned_performance(benchmark: pd.DataFrame, observations: list[dict], exits: list[dict],
                        *, frozen: bool = False, window: int = 120) -> dict:
    """Compare close to close. An exit is not an observation of portfolio NAV."""
    if frozen and not observations:
        raise ValueError("Missing backtest equity")
    frame = _dated(benchmark[["date", "close"]])
    run_id = None
    basis = "benchmark_only"
    if observations:
        nav = _dated(pd.DataFrame(observations))
        if frozen:
            run_ids = nav["run_id"].unique()
            if len(run_ids) != 1 or not run_ids[0]:
                raise ValueError("Mixed or unidentified backtest runs")
            run_id = str(run_ids[0])
            positions = pd.to_numeric(nav["open_positions"], errors="coerce")
            if not (positions.ge(0) & positions.mod(1).eq(0)).all():
                raise ValueError("Invalid position count")
        frame = frame.join(nav, how="inner", validate="one_to_one")
        basis = "backtest_mtm" if frozen else "portfolio_mtm"
    frame = frame.tail(window).copy()
    if frame.empty or (observations and len(frame) < 2):
        raise ValueError("No comparable closing dates")

    benchmark_closes = pd.to_numeric(frame["close"], errors="coerce")
    benchmark_valid = bool((np.isfinite(benchmark_closes) & (benchmark_closes > 0)).all())
    if not benchmark_valid and (frozen or observations):
        raise ValueError("Invalid benchmark close")
    # Preserve the legacy wire shape for an empty account. Consumers can
    # suppress the placeholder entirely via benchmark_valid.
    benchmark_pct = (benchmark_closes / benchmark_closes.iloc[0] - 1) * 100 if benchmark_valid else None
    strategy_pct = sharpe = drawdown = None
    if observations:
        equity = pd.to_numeric(frame["total_equity"], errors="coerce")
        if not (np.isfinite(equity) & (equity > 0)).all():
            raise ValueError("Invalid equity observation")
        strategy_pct = (equity / equity.iloc[0] - 1) * 100
        daily = equity.pct_change(fill_method=None).dropna()
        volatility = daily.std()
        if len(daily) > 1 and daily.nunique() > 1 and volatility > 0:
            sharpe = round(float(daily.mean() / volatility * math.sqrt(TRADING_DAYS_PER_YEAR)), 4)
        drawdown = round(float((equity / equity.cummax() - 1).min() * 100), 4)

    curve = []
    for day, row in frame.iterrows():
        bm = round(float(benchmark_pct.loc[day]), 8) if benchmark_valid else 0.0
        st = round(float(strategy_pct.loc[day]), 8) if observations else None
        point = {
            "date": day.strftime("%Y-%m-%d"), "benchmark": bm, "strategy": st,
            "benchmark_return": bm, "strategy_return": st,
            "benchmark_close": float(benchmark_closes.loc[day]) if benchmark_valid else None,
        }
        if observations:
            point["total_equity"] = float(equity.loc[day])
            for field in ("cash", "market_value", "open_positions"):
                if field in row and pd.notna(row[field]):
                    if not math.isfinite(float(row[field])):
                        raise ValueError(f"Invalid {field}")
                    point[field] = int(row[field]) if field == "open_positions" else float(row[field])
        curve.append(point)

    start, end = curve[0]["date"], curve[-1]["date"]
    last = curve[-1]
    excess = round(last["strategy"] - last["benchmark"], 8) if observations else None
    return {
        "basis": basis, "run_id": run_id, "benchmark_valid": benchmark_valid,
        "equity_curve": curve,
        "metrics": {
            "total_return": last["strategy"],
            "benchmark_return": last["benchmark"] if benchmark_valid else None,
            "excess_return": excess,
            "alpha": excess,  # Compatibility alias, not regression alpha.
            "sharpe_ratio": sharpe, "max_drawdown": drawdown,
            "trade_count": sum(start < str(x["exit_date"])[:10] <= end for x in exits),
            "note": None if observations else "NO_DAILY_EQUITY",
        },
    }

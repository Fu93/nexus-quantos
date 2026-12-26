"""Date-aligned observations shared by the JSON, PNG and HTML chart surfaces."""
from __future__ import annotations

import math
from typing import Any

import pandas as pd


def weekly_bars(daily: pd.DataFrame) -> pd.DataFrame:
    """Label even an unfinished trading week with its last observed session."""
    frame = daily.assign(session=daily.index)
    grouped = frame.resample("W-FRI").agg({
        "session": "last", "Open": "first", "High": "max", "Low": "min",
        "Close": "last", "Volume": "sum",
    })
    return grouped.dropna().set_index("session")


def benchmark_comparison(stock: pd.Series, benchmark: pd.Series) -> tuple[list[float], dict] | None:
    """Scale TAIEX at the first shared close and leave missing observations blank."""
    if not stock.index.is_monotonic_increasing or not stock.index.is_unique or not benchmark.index.is_unique:
        raise ValueError("Ambiguous chart dates")
    panel = pd.DataFrame({"stock": stock, "index": benchmark.reindex(stock.index)}).dropna()
    if len(panel) < 2:
        return None
    if not all(math.isfinite(p) and p > 0 for row in panel.values for p in row):
        raise ValueError("Non-positive or non-finite close")
    start, end = panel.iloc[0], panel.iloc[-1]
    relative = (end / start - 1.0) * 100
    overlay = panel["index"] * (start["stock"] / start["index"])
    return overlay.reindex(stock.index).tolist(), {
        "start": panel.index[0].date().isoformat(),
        "end": panel.index[-1].date().isoformat(),
        "observations": len(panel),
        "stock_pct": float(relative["stock"]),
        "taiex_pct": float(relative["index"]),
        "excess_pp": float(relative["stock"] - relative["index"]),
    }


def research_levels(card: Any, latest_date: str, close: float) -> dict | None:
    """Publish only levels computed for the same close by the decision engine.

    A pattern is a research observation. It never grants permission to open
    a position or implies that the backtest or a paper account is invested.
    """
    raw = getattr(card, "raw_data", None)
    if not isinstance(raw, dict) or raw.get("data_date") != latest_date:
        return None
    if not math.isclose(float(card.price), close, abs_tol=1e-6):
        return None

    def positive(value):
        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
            return float(value)
        return None

    pattern = raw.get("chart_pattern") or {}
    bearish = pattern.get("direction") == "bearish"
    entry = card.entry_range
    zone = None
    if not bearish and entry and len(entry) == 2 and all(positive(v) for v in entry) and entry[0] <= entry[1]:
        zone = [float(v) for v in entry]
    stop = positive(card.stop_loss)
    tp1 = positive(raw.get("take_profit_1")) or positive(card.take_profit)
    return {
        "source": "UnifiedAssetEngine",
        "status": "research_only",
        "data_date": latest_date,
        "action": card.action,
        "direction": pattern.get("direction"),
        "entry_range": zone,
        "stop_loss": stop,
        "tp1": None if bearish else tp1,
        "tp2": None if bearish else positive(raw.get("take_profit_2")),
        "down_target": positive(pattern.get("target") or pattern.get("target_price")) if bearish else None,
        "fair_price": positive(raw.get("fair_price")),
        "institutional_cost": positive(raw.get("inst_cost")),
        "rr_ratio": None if bearish else positive(getattr(card, "rr_ratio", None)),
        "risk_per_share": round(close - stop, 2) if not bearish and stop and close > stop else None,
    }

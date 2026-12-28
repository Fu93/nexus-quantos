"""Return series from observed account values, on common closing dates only."""
from __future__ import annotations

from collections import Counter
import math

import numpy as np
import pandas as pd

from core.trading_constants import TRADING_DAYS_PER_YEAR


def _decision_history(ordered, exits):
    """Demo T+1 decisions precede the current day's exits. Never use a later leg."""
    from bisect import bisect_left
    from collections import defaultdict

    periods = {(d["stock_id"], d["signal_date"]): d.get("period") for d in ordered}
    samples = defaultdict(list)
    for leg in exits:
        samples[periods[leg["stock_id"], leg["signal_date"]]].append(leg["exit_date"])
    for dates in samples.values():
        dates.sort()
    paused, result = {}, []
    for d in reversed(ordered):
        period, day = d.get("period"), d["signal_date"]
        if d.get("breaker_active"):
            paused.setdefault(period, day)
        else:
            paused.pop(period, None)
        dates = samples[period]
        n = bisect_left(dates, day)
        result.append(dict((k, v) for k, v in d.items() if k != "run_id") | {
            "sample_end": dates[n - 1] if n else None,
            "paused_since": paused.get(period),
        })
    return result[::-1]


def historical_review(observations: list[dict], decisions: list[dict], exits: list[dict]) -> dict:
    """Account for each candidate and each exit in a single, closed T+1 run."""
    if not observations:
        raise ValueError("Missing historical run")
    run_id = observations[0]["run_id"]
    if not run_id or any(row["run_id"] != run_id for row in (*observations, *decisions, *exits)):
        raise ValueError("Mixed or unidentified historical runs")
    daily = sorted(observations, key=lambda item: item["date"])
    by_date = {row["date"]: row for row in daily}
    if len(by_date) != len(daily) or daily[0]["open_positions"] or daily[-1]["open_positions"]:
        raise ValueError("Expected a closed run with unique daily observations")
    ordered = sorted(decisions, key=lambda d: (d["signal_date"], d["stock_id"]), reverse=True)
    candidates, blocked, entries = Counter(), Counter(), Counter()
    borrow_blocked, duplicates = Counter(), Counter()
    entered, seen = set(), set()
    for item in ordered:
        day = item["signal_date"]
        key = (item["stock_id"], day)
        if key in seen or not by_date[day]["scanned_symbols"]:
            raise ValueError("Missing scan or duplicate decision")
        seen.add(key)
        candidates[day] += 1
        entry = item["entry_date"]
        if item["reason"] == "entered":
            if entry not in by_date or entry <= day:
                raise ValueError("Invalid T+1 entry")
            entries[entry] += 1
            entered.add((*key, entry))
        elif entry is not None:
            raise ValueError("Rejected signal with an entry")
        elif item["reason"] in {"circuit_breaker_long", "bear_long"}:
            blocked[day] += 1
        elif item["reason"] == "short_inventory_unavailable":
            borrow_blocked[day] += 1
        elif item["reason"] == "dup_stock":
            duplicates[day] += 1
    if entered != {(t["stock_id"], t["signal_date"], t["entry_date"]) for t in exits}:
        raise ValueError("Decisions disagree with closed trades")
    closed = Counter(t["exit_date"] for t in exits)
    if any(t["exit_date"] not in by_date or t["exit_date"] < t["entry_date"] for t in exits):
        raise ValueError("Invalid exit date")
    net = sum(round(t["pnl_net"] * 100) for t in exits)
    if net != round((daily[-1]["total_equity"] - daily[0]["total_equity"]) * 100):
        raise ValueError("Daily equity and net P&L disagree")
    sessions = []
    for day, row in by_date.items():
        n = row["scanned_symbols"]
        if n is not None and not candidates[day] <= n <= row["universe_size"]:
            raise ValueError("Invalid scan coverage")
        sessions.append({
            "date": day, "scanned_symbols": n, "candidates": candidates[day] if n is not None else None,
            "risk_blocked": blocked[day] if n is not None else None,
            "borrow_blocked": borrow_blocked[day] if n is not None else None,
            "duplicates": duplicates[day] if n is not None else None,
            "entries": entries[day], "exits": closed[day], "open_positions": row["open_positions"],
            "cash": row["cash"], "market_value": row["market_value"], "total_equity": row["total_equity"],
        })
    return {
        "universe_size": daily[-1]["universe_size"],
        "net_pnl": net / 100, "costs": sum(round(t["costs"] * 100) for t in exits) / 100,
        "sessions": sessions, "decisions": _decision_history(ordered, exits),
    }


def _dated(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
    if frame["date"].isna().any() or frame["date"].duplicated().any():
        raise ValueError("Dates must be valid and unique")
    return frame.sort_values("date").set_index("date")


def health_history(observations: list[dict], trades: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    """Separate closing NAV observations from trailing statistics per exit."""
    from taiwan_strategy.risk.decay_monitor import DecayMonitor

    nav = {}
    if observations:
        series = _dated(pd.DataFrame(observations))["total_equity"].astype(float)
        if not (np.isfinite(series) & (series > 0)).all():
            raise ValueError("Invalid health equity observation")
        nav = {date.strftime("%Y-%m-%d"): float(value) for date, value in series.items()}
    daily = [{"date": d, "total_equity": value} for d, value in nav.items()]
    rolling = []
    monitor = DecayMonitor()
    window = monitor.rolling_window
    if not trades.empty and {"exit_date", "pnl_pct"} <= set(trades.columns):
        ordered = trades.dropna(subset=["exit_date", "pnl_pct"]).sort_values("exit_date", kind="stable")
        recent = ordered.tail(60 + window - 1)[["exit_date", "pnl_pct"]].to_dict("records")
        for end in range(window, len(recent) + 1):
            rate = monitor.evaluate_circuit_breaker(recent[end - window:end])
            date = str(recent[end - 1]["exit_date"])[:10]
            rolling.append({
                "date": date, "win_rate_20t": round(float(rate["win_rate"]) * 100, 1),
                "sharpe_20t": round(float(rate["sharpe"]), 2) if rate["sharpe"] is not None else None,
                "equity": nav.get(date),
            })
    return daily, rolling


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

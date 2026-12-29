"""Replay the predeclared Taiwan panel, offline. See docs/VALIDATION_PROTOCOL.md.

    python -m scripts.holdout_sources /path/to/private-cache
    python -m scripts.run_holdout /path/to/private-cache --check
    python -m scripts.run_holdout /path/to/private-cache --frozen --check

Only derived statistics, input fingerprints and a portfolio ledger are published.
A changed upstream history will give a different digest. Do not automatically
overwrite a published study with a revision.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import dataclass, replace
import hashlib
import io
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from pipelines import ta_compat as ta
from scripts.benchmark_fixture import ema_signals
from scripts.holdout_sources import END, SIZE, START, YEARS, PublicCache, ranking_days
from taiwan_strategy.backtest.engine import BacktestConfig, BacktestPrices, BacktestResult, run_backtest
from taiwan_strategy.backtest.walkforward import (
    HOLD_LIMITS, STOP_MULTIPLIERS, _daily_sharpe, _slice, fit_parameters,
)

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "docs/VALIDATION_PROTOCOL.md"
INITIAL = 10_000_000
SEED = 20261226
DRAWS = 10_000
FIT_DAYS = 120
CLOCK = "TAIEX"
ARMS = ("primary", "double_slip", "rolling")
INPUT = ("date", "open", "max", "min", "close", "Trading_Volume")
OHLCV = ("date", "open", "high", "low", "close", "volume")


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def money(value: float) -> int:
    """Backtest cash is settled to the cent, not rounded to whole TWD."""
    return round(float(value) * 100)


def features(bars: pd.DataFrame) -> pd.DataFrame:
    """Use the exact two causal indicator primitives from core.indicators."""
    if bars.empty:
        return bars.assign(ema21=np.nan, atr=np.nan, large_gap=False)
    return bars.assign(
        ema21=ta.ema(bars.close, 21),
        atr=ta.atr(bars.high, bars.low, bars.close, 14),
        # Compare integer cents to treat precisely +11% and -11% symmetrically.
        large_gap=((bars.open.mul(100).round() - bars.close.shift().mul(100).round()).abs() * 100
                   > bars.close.shift().mul(100).round() * 11),
    )


# First session in new units, new shares per old share. See VALIDATION_RESULTS.md.
# Only verified splits are mapped. Dividends and large opening gaps are not splits.
SPLITS = {
    "6531": {"2021-10-18": 2},
    "6415": {"2022-07-13": 4},
    "4763": {"2025-06-30": 10},
    "6919": {"2025-07-21": 10},
    "2327": {"2025-08-25": 4},
}


def split_features(bars: pd.DataFrame, events: dict[str, int]) -> pd.DataFrame:
    """Indicators in each day's own units. Keep the original executable OHLCV."""
    if not events or bars.empty:
        return bars
    if any(type(r) is not int or r < 2 for r in events.values()):
        raise ValueError("Expected whole-share forward split ratios")
    units = pd.Series(1, index=bars.index)
    for day, ratio in events.items():
        units.loc[bars.date >= day] *= ratio
    # Calculate in original share units, then convert back on the observation day.
    # No future action can change a prior observation, its tick or its order size.
    scaled = bars[["open", "high", "low", "close"]].mul(units, axis=0)
    indicators = features(scaled)
    return bars.assign(
        share_unit=units, ema21=indicators.ema21 / units, atr=indicators.atr / units,
        large_gap=indicators.large_gap,
        momentum_base=scaled.close.shift(20) / units,
    )


def prepare(rows: list[dict], sessions: set[str]) -> tuple[pd.DataFrame, dict[str, str], str]:
    """Exclude unusable OHLCV rows individually. Keep a dated reason for each."""
    valid, dropped, source = [], {}, []
    prior = ""
    for row in rows:
        day = row["date"]
        if not prior < day:
            raise ValueError(f"Duplicate or unordered date {day}")
        prior = day
        values = [row[key] for key in INPUT[1:]]
        if not all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
            source.append([day, *[str(v) for v in values]])
            dropped[day] = "nonfinite"
            continue
        source.append([day, *values])
        opening, high, low, close, volume = values
        if day not in sessions:
            dropped[day] = "off_clock"
        elif volume <= 0:
            dropped[day] = "no_volume"
        elif min(opening, low, high, close) <= 0:
            dropped[day] = "nonpositive_price"
        elif not low <= min(opening, close) <= max(opening, close) <= high:
            dropped[day] = "invalid_range"
        else:
            valid.append([day, *values])
    prices = pd.DataFrame(valid, columns=OHLCV)
    return features(prices), dropped, digest(source)


@dataclass
class Panel:
    bars: dict[str, pd.DataFrame]
    universes: dict[int, dict[str, float]]
    cutoffs: dict[int, str]
    fingerprints: list[dict]
    exclusions: list[dict]
    adjusted: bool = False

    @property
    def clock(self) -> pd.DataFrame:
        return self.bars[CLOCK]

    @classmethod
    def read(cls, cache: PublicCache, *, frozen: bool = False) -> Panel:
        index = cache.quotes(CLOCK)
        cutoffs = ranking_days(index)
        universes = cache.universes()
        members = sorted(set().union(*universes.values()))
        sessions = {r["date"] for r in index}
        bars, fingerprints, exclusions = {}, [], []
        for i, symbol in enumerate([CLOCK, *members]):
            rows = cache.quotes(symbol) if i else index
            frame, dropped, sha = prepare(rows, sessions)
            if not i and (dropped or frame.date.iloc[-1] != END):
                raise ValueError("Incomplete trading clock")
            bars[symbol] = frame if frozen else split_features(frame, SPLITS.get(symbol, {}))
            fingerprints.append({
                "symbol": symbol, "first": rows[0]["date"], "last": rows[-1]["date"],
                "observations": len(rows), "eligible": len(frame),
                "years": "|".join(str(y) for y, u in universes.items() if symbol in u),
                "sha256": sha,
            })
            exclusions.extend({"symbol": symbol, "date": day, "reason": reason} for day, reason in dropped.items())
            if i % 50 == 0 or i == len(members):
                print(f"Validated {i}/{len(members)} stocks", flush=True)
        return cls(bars, universes, cutoffs, fingerprints, exclusions, adjusted=not frozen)


def window(panel: Panel, year: int):
    """Training may use pre-window history, never prices from the test year."""
    cutoff, universe = panel.cutoffs[year], panel.universes[year]
    clock = panel.clock
    fit_sessions = clock.loc[clock.date <= cutoff, "date"].tail(FIT_DAYS).tolist()
    sessions = clock.loc[clock.date.str.startswith(str(year)), "date"].tolist()
    if len(fit_sessions) != FIT_DAYS or not sessions or not cutoff == fit_sessions[-1] < sessions[0]:
        raise ValueError(f"Invalid train/test boundary for {year}")
    frames = {s: panel.bars[s] for s in [CLOCK, *universe]}
    sectors = dict.fromkeys(universe, "unclassified")
    # Both rule and indicators only depend on rows ending on the signal date.
    # Build a separate truncated input for fitting as a second barrier.
    history = {s: df[df.date <= cutoff] for s, df in frames.items()}
    train_signals = ema_signals(history, sectors, fit_sessions[::4])
    signals = ema_signals(frames, sectors, sessions[::4])
    _, fit_prices, _ = _slice(train_signals, history, None, fit_sessions[0], cutoff)
    _, test_prices, _ = _slice(signals, frames, None, sessions[0], sessions[-1])
    return fit_sessions, train_signals, fit_prices, sessions, signals, test_prices


def check_availability(
    panel: Panel, year: int, dates: list[str], prices: dict[str, pd.DataFrame],
) -> tuple[dict, dict[str, list[str]]]:
    mismatches, missing, inactive, gaps = [], [], [], {}
    accounted = 0
    universe, cutoff = panel.universes[year], panel.cutoffs[year]
    for symbol, price in universe.items():
        df = prices.get(symbol)
        prior = None if df is None else df.loc[df.date == cutoff, "close"]
        if prior is None or prior.empty:
            missing.append(symbol)
        elif money(prior.iloc[0]) != money(price):
            mismatches.append(symbol)
        current = None if df is None else df[df.date >= dates[0]]
        if current is None or current.empty:
            inactive.append(symbol)
        else:
            accounted += len(current)
            gap_days = current.loc[current.large_gap, "date"].tolist()
            if gap_days:
                gaps[symbol] = gap_days
    return {
        "roster_sha256": digest([[key, money(px)] for key, px in universe.items()]),
        "members": len(universe), "no_opening_match": missing, "mismatch": mismatches,
        "no_traded_bars": inactive, "usable": accounted,
        "missing_sessions": len(dates) * len(universe) - accounted,
        "large_gaps": sum(map(len, gaps.values())),
    }, gaps


def _pct(return_fraction: float) -> float:
    return round(float(return_fraction) * 100, 8)


def ledger(result: BacktestResult, dates: list[str], index_returns: np.ndarray,
           gaps: dict[str, list[str]], membership: set[str], *, allow_marks=False) -> tuple[dict, list[dict]]:
    """Independently replay closed P&L, decision ordering and daily balance checks."""
    curve = result.equity_curve
    if (result.open_positions and not allow_marks) or curve.date.tolist() != dates or len(index_returns) != len(dates):
        raise ValueError("Unsettled, missing or misaligned sessions")
    cash = money(result.config.initial_capital)
    net, costs, gross = 0, 0, 0
    decisions = [d for d in result.decisions if d["reason"] == "entered"]
    order_ids = {(d["stock_id"], d["signal_date"], d["entry_date"]) for d in decisions}
    indices = {day: i for i, day in enumerate(dates)}
    if len(order_ids) != len(decisions):
        raise ValueError("Ambiguous entry")
    completed, affected, stale = set(), set(), set()
    opens, exits, fees, realized = Counter(), Counter(), Counter(), Counter()
    delayed = 0
    for code, day, entry in order_ids:
        if code not in membership or not dates[0] <= day < entry <= dates[-1]:
            raise ValueError("Signal must precede an in-window entry for a roster member")
        opens[entry] += 1
        delayed += indices[entry] > indices[day] + 1
    for trade in result.trades:
        order = trade.stock_id, trade.signal_date, trade.entry_date
        if (order not in order_ids or not trade.entry_date <= trade.exit_date <= dates[-1]
                or trade.direction != 1 or trade.shares <= 0):
            raise ValueError("Unmatched or out-of-window exit")
        completed.add(order)
        g = money((trade.exit_price - trade.entry_price) * trade.shares)
        f, p = money(trade.costs), money(trade.pnl_net)
        if f < 0 or g - f != p:
            raise ValueError(f"Trade cash mismatch for {trade.stock_id} at {trade.exit_date}")
        gross, costs, net = gross + g, costs + f, net + p
        exits[trade.exit_date] += 1
        fees[trade.exit_date] += f
        realized[trade.exit_date] += p
        for day in gaps.get(trade.stock_id, ()):
            if trade.entry_date < day <= trade.exit_date:
                affected.add((trade.stock_id, day))
        if trade.exit_date < dates[-1] and trade.exit_reason.startswith("回測結束"):
            stale.add((trade.stock_id, trade.exit_date))
    # A missing terminal quote is not a sale. Preserve the remaining inventory
    # separately, with its last mark and a zero-recovery sensitivity.
    marks = open_net = receivables = restricted = 0
    if allow_marks:
        for claim in result.claims:
            completed.add((claim["stock_id"], claim["signal_date"], claim["entry_date"]))
            proceeds, quoted = money(claim["receivable"]), money(claim["mark_value"])
            receivables += proceeds
            restricted += quoted
            marks += proceeds + quoted
            open_net += proceeds + quoted - money(claim["basis"]) - money(claim["entry_fee"])
        if len(result.unsettled) != result.open_positions:
            raise ValueError("Missing terminal inventory")
        for pos in result.unsettled:
            if pos["direction"] != 1 or not pos["last_mark_date"]:
                raise ValueError("Unsupported unmarked position")
            completed.add((pos["stock_id"], pos["signal_date"], pos["entry_date"]))
            marks += money(pos["mark_value"])
            open_net += money(pos["mark_value"]) - money(pos["basis"]) - money(pos["entry_fee"])
    if completed != order_ids:
        raise ValueError("Entry without exit")
    prior, peak = cash, cash
    weights, drawdowns, observations = [], [], []
    last_weight, scaled = 0.0, 1.0
    for row, benchmark in zip(curve.itertuples(index=False), index_returns, strict=True):
        equity, value = money(row.total_equity), money(row.market_value)
        credit = money(getattr(row, "receivables", 0.))
        if equity != value + money(row.cash) + credit or equity <= 0 or min(value, credit) < 0:
            raise ValueError("Portfolio cash and securities do not reconcile")
        if (not math.isfinite(benchmark) or not math.isclose(row.daily_return, equity / prior - 1,
                                                            rel_tol=1e-10, abs_tol=1e-12)):
            raise ValueError("Invalid daily return")
        peak = max(peak, equity)
        drawdowns.append(equity / peak - 1)
        scaled *= 1 + benchmark * last_weight
        weights.append(last_weight)
        observations.append({
            "date": row.date, "cash_cents": money(row.cash), "positions_cents": value,
            "nav_cents": equity, "holdings": int(row.open_positions),
            **(dict(receivable_cents=credit, restricted_cents=money(row.restricted_value)) if allow_marks else {}),
            "entries": opens[row.date], "exits": exits[row.date],
            "closed_cost_cents": fees[row.date], "closed_net_cents": realized[row.date],
            "taiex_return": f"{benchmark:.12f}", "lagged_exposure": f"{last_weight:.12f}",
        })
        prior, last_weight = equity, value / equity
    if (money(curve.iloc[-1].market_value) + credit != marks or credit != receivables
            or prior != cash + net + open_net or net != gross - costs):
        raise ValueError("Ending equity does not match net realized profit")
    ret, market, matched = (net + open_net) / cash, np.prod(1 + index_returns) - 1, scaled - 1
    flat = curve.open_positions.eq(0)
    if allow_marks:
        flat &= curve.restricted_value.eq(0) & curve.receivables.eq(0)
    return {
        **(dict(unsettled=result.unsettled, open_net_cents=open_net, mark_cents=marks,
                equity_change_cents=net + open_net,
                receivable_cents=receivables, restricted_cents=restricted,
                zero_recovery_pct=_pct(ret - marks / cash)) if allow_marks else {}),
        "return_pct": _pct(ret), "net_cents": net, "closed_cost_cents": costs,
        "gross_cents": gross, "max_drawdown_pct": _pct(min(drawdowns)),
        "mean_exposure_pct": _pct(np.mean(weights)),
        "taiex_pct": _pct(market), "scaled_taiex_pct": _pct(matched),
        "vs_taiex_pp": _pct(ret - market), "vs_scaled_pp": _pct(ret - matched),
        "signals": len(result.decisions), "entries": len(order_ids), "exits": len(result.trades),
        "flat_closes": int(flat.sum()), "delayed_entries": delayed,
        "gaps_held": sorted(affected), "stale_exits": sorted(stale),
        "entry_decisions": dict(Counter(d["reason"] for d in result.decisions)),
    }, observations


def exit_legs(year: int, rule: str, result: BacktestResult, book: BacktestPrices, *, detail=False) -> list[dict]:
    """Post-run attribution on the exact filled path, including partial exits.

    This is an accounting identity. Changing the prices in the simulation itself
    could change size, stops, exit dates, remaining cash and subsequent orders.
    """
    legs = []
    rebased = {(a["stock_id"], a["signal_date"]) for a in result.actions}
    for t in result.trades:
        if t.direction != 1 or t.entry_reference is None or t.exit_reference is None:
            raise ValueError("Missing long trade references")
        series = book.bars[t.stock_id]
        opening = series.rows[t.entry_date]["open"] / series.factor(t.entry_date, t.exit_date)
        if (t.stock_id, t.signal_date) in rebased:
            # For fractional conversions match the full order in cents in verify_orders.
            opening = t.entry_reference
        if t.entry_reference != opening:
            raise ValueError("T+1 entry reference differs from the opening observation")
        before = money((t.exit_reference - t.entry_reference) * t.shares)
        buy = money((t.entry_price - t.entry_reference) * t.shares)
        sell = money((t.exit_reference - t.exit_price) * t.shares)
        costs, net = money(t.costs), money(t.pnl_net)
        if min(buy, sell, costs) < 0 or before - buy - sell - costs != net:
            raise ValueError("Execution attribution does not reconcile")
        legs.append({
            "year": year, "rule": rule, "symbol": t.stock_id, "signal_date": t.signal_date,
            "entry_date": t.entry_date, "exit_date": t.exit_date, "exit_reason": t.exit_reason,
            "shares": t.shares, "reference_cents": before, "entry_drag_cents": buy,
            "exit_drag_cents": sell, "closed_cost_cents": costs, "net_cents": net,
        })
        if detail:
            # Validate after execution. The final range may reject a report,
            # never improve an order or change its size.
            exit_bar = series.rows[t.exit_date]
            if t.entry_fill != opening or not exit_bar["low"] <= t.exit_fill <= exit_bar["high"]:
                raise ValueError(f"Unsupported market fill for {t.stock_id} on {t.exit_date}")
            legs[-1].update(
                market_gross_cents=money((t.exit_fill - t.entry_fill) * t.shares),
                gap_cents=money(t.gap_haircut_twd), fixed_cents=money(t.fixed_slippage_twd),
                impact_ticks_cents=money(t.impact_ticks_twd), commission_cents=money(t.commission_twd),
                tax_cents=money(t.tax_twd), cash_slip_cents=money(t.cash_slippage_twd),
            )
            if result.config.locks_open:  # Keep the published protocol 2 schema byte-stable.
                legs[-1].update(
                    opening_value_cents=money(t.entry_reference * t.shares),
                    basis_cents=money(t.entry_price * t.shares), entry_fee_cents=money(t.entry_costs),
                    exit_reference_cents=money(t.exit_reference * t.shares),
                    exit_value_cents=money(t.exit_price * t.shares),
                    slippage_bp=round(t.slippage_pct * 10000, 8),
                )
    return legs


def _primary(start, end):
    # The original study assumed auction priority and waited for the next
    # eligible stock bar after a suspension. Report delayed entries separately.
    return BacktestConfig(
        commit_open=False,  # Preserve the published historical replay.
        start_date=start, end_date=end, initial_capital=INITIAL,
        entry_mode="T1_open", intrabar_policy="sl_first", enable_circuit_breaker=False,
        universe="prior_close_twse_turnover", assume_opening_priority=True, skip_suspended=False,
    )


def opening_sensitivity(panel: Panel, year: int) -> dict:
    """Post-study diagnostic. Never fit parameters or overwrite the frozen arms."""
    train, _, _, test, signals, prices = window(panel, year)
    _, gaps = check_availability(panel, year, test, prices)
    book = BacktestPrices(prices)
    closes = panel.clock.set_index("date").loc[[train[-1], *test], "close"].to_numpy(float)
    changes = closes[1:] / closes[:-1] - 1
    base = _primary(test[0], test[-1])
    row = {"year": year, "signals": len(signals)}
    for key, priority, expires in (
        ("original", True, False), ("no_priority", False, False),
        ("expiry_only", True, True), ("day_order", False, True),
    ):
        # Recompute each account from cash. Removing late fills after the
        # replay would miss the slots they occupied and the cash they used.
        config = replace(base, assume_opening_priority=priority, skip_suspended=expires)
        sim = run_backtest(config, signals, book)
        if len(sim.decisions) != len(signals):
            raise ValueError("Missing queue decisions")
        info, _ = ledger(sim, test, changes, gaps, set(panel.universes[year]))
        for field in ("entries", "exits", "net_cents", "return_pct", "closed_cost_cents"):
            row[f"{key}_{field}"] = info[field]
        row[f"{key}_delayed_entries"] = info["delayed_entries"]
        if expires and info["delayed_entries"]:
            raise ValueError("Day order executed outside its target session")
        if expires:
            row[f"{key}_expired"] = info["entry_decisions"].get("missing_next_session_quote", 0)
        if not priority:
            field = "queue_rejections" if not expires else "day_order_queue_rejections"
            row[field] = info["entry_decisions"].get("opening_queue_unknown", 0)
    row["delta_cents"] = row["no_priority_net_cents"] - row["original_net_cents"]
    row["expiry_delta_cents"] = row["expiry_only_net_cents"] - row["original_net_cents"]
    row["day_order_delta_cents"] = row["day_order_net_cents"] - row["no_priority_net_cents"]
    return row


def block(panel: Panel, year: int, *, fills: list[dict] | None = None) -> tuple[dict, list[dict]]:
    train, fit_rows, fit_book, test, signals, prices = window(panel, year)
    coverage, gaps = check_availability(panel, year, test, prices)
    base = _primary(test[0], test[-1])
    if tuple(STOP_MULTIPLIERS) != (1.5, 2.0, 2.5, 3.0) or tuple(HOLD_LIMITS) != (10, 20, 30, 40):
        raise ValueError("Training grid differs from the frozen protocol")
    fitted = fit_parameters(replace(base, start_date=train[0], end_date=train[-1]), fit_rows, fit_book)
    configs = {"primary": base, "double_slip": replace(base, slippage=2 * base.slippage)}
    stats = {
        "year": year, "selection_date": train[-1], "fit_start": train[0], "fit_end": train[-1],
        "start": test[0], "end": test[-1], "sessions": len(test), "coverage": coverage,
        "fit": None, "rolling": None,
    }
    if fitted is not None:
        score = _daily_sharpe(fitted)
        if score is None or not math.isfinite(score) or fitted.equity_curve.date.tolist() != train:
            raise ValueError("Invalid fitted window")
        stats["fit"] = {
            "sharpe": round(score, 8), "signals": len(fit_rows),
            "stop": fitted.config.override_stop_mult, "hold": fitted.config.override_max_hold,
        }
        configs["rolling"] = replace(fitted.config, start_date=test[0], end_date=test[-1])
    book = BacktestPrices(prices)
    closes = panel.clock.set_index("date").loc[[train[-1], *test], "close"].to_numpy(float)
    index_returns = closes[1:] / closes[:-1] - 1
    trace = []
    for arm, cfg in configs.items():
        result = run_backtest(cfg, signals, book)
        if len(result.decisions) != len(signals):
            raise ValueError("Missing decision records")
        summary, rows = ledger(result, test, index_returns, gaps, set(panel.universes[year]))
        if fills is not None:
            fills.extend(exit_legs(year, arm, result, book, detail=panel.adjusted))
        if panel.adjusted:
            summary["split_orders"] = [
                {key: row[key] for key in ("stock_id", "signal_date", "adjustment_date", "split_factor",
                                            "atr_before", "atr_after", "reason")}
                for row in result.decisions if "split_factor" in row
            ]
        stats[arm] = summary
        trace.extend({"year": year, "rule": arm, **row} for row in rows)
    return stats, trace


def interval(values: np.ndarray, draws: np.ndarray) -> dict:
    low, high = np.quantile(values[draws].mean(axis=1), [0.025, 0.975])
    return {"mean": round(float(values.mean()), 6), "low": round(float(low), 6), "high": round(float(high), 6)}


def summarize(blocks: list[dict]) -> dict:
    """Identical annual resamples across paired comparisons. Never drop a losing block."""
    rng = np.random.default_rng(SEED)
    draws = rng.integers(0, len(blocks), size=(DRAWS, len(blocks)))
    output = {}
    primary = np.array([b["primary"]["return_pct"] for b in blocks])
    for arm in ARMS:
        rows = [b[arm] for b in blocks]
        if any(row is None for row in rows):
            output[arm] = {"unscored": [b["year"] for b in blocks if b[arm] is None]}
            continue
        series = {field: np.array([r[field] for r in rows]) for field in (
            "return_pct", "taiex_pct", "scaled_taiex_pct", "vs_taiex_pp", "vs_scaled_pp",
        )}
        series["vs_primary_pp"] = series["return_pct"] - primary
        output[arm] = {
            "blocks": len(rows), "positive": int((series["return_pct"] > 0).sum()),
            "above_taiex": int((series["vs_taiex_pp"] > 0).sum()),
            "above_scaled": int((series["vs_scaled_pp"] > 0).sum()),
            "worst_drawdown_pct": min(row["max_drawdown_pct"] for row in rows),
            "held_gap_events": sum(len(row["gaps_held"]) for row in rows),
            "stale_settlements": sum(len(row["stale_exits"]) for row in rows),
            "mean_exposure_pct": round(float(np.mean([r["mean_exposure_pct"] for r in rows])), 6),
            **{k: sum(row[k] for row in rows) for k in (
                "signals", "entries", "exits", "flat_closes", "delayed_entries",
                "closed_cost_cents", "gross_cents", "net_cents",
            )},
            **({k: sum(row[k] for row in rows) for k in (
                "open_net_cents", "mark_cents", "equity_change_cents", "receivable_cents", "restricted_cents",
            )} if "equity_change_cents" in rows[0] else {}),
            **{k: interval(v, draws) for k, v in series.items()},
        }
    return output


def csv_text(rows, fields=None) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields or list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def run(panel: Panel) -> dict[str, str]:
    blocks, observations, fills = [], [], []
    for year in YEARS:
        if len(panel.universes[year]) != SIZE:
            raise ValueError("Incomplete roster")
        stats, trace = block(panel, year, fills=fills)
        blocks.append(stats)
        observations.extend(trace)
        print(year, "primary net %", stats["primary"]["return_pct"], flush=True)
    csvs = {
        "holdout_daily.csv": csv_text(observations),
        "holdout_fills.csv": csv_text(fills, None if panel.adjusted else (
            "year", "rule", "symbol", "signal_date", "entry_date", "exit_date", "exit_reason", "shares",
            "reference_cents", "entry_drag_cents", "exit_drag_cents", "closed_cost_cents", "net_cents",
        )),
        "holdout_inputs.csv": csv_text(panel.fingerprints),
        "holdout_exclusions.csv": csv_text(panel.exclusions, ("symbol", "date", "reason")),
    }
    report = {
        "protocol": 1, "protocol_sha256": hashlib.sha256(PROTOCOL.read_bytes()).hexdigest(),
        "start": START, "end": END, "fit_sessions": FIT_DAYS, "symbols": len(panel.bars) - 1,
        "calendar_sessions": len(panel.clock), "test_sessions": sum(b["sessions"] for b in blocks),
        "eligible_quotes": sum(r["eligible"] for r in panel.fingerprints[1:]),
        "input_rows": sum(r["observations"] for r in panel.fingerprints[1:]),
        "exclusions": dict(Counter(e["reason"] for e in panel.exclusions)),
        "seed": SEED, "draws": DRAWS, "initial_twd": INITIAL, "size": SIZE,
        "attribution": {
            arm: {
                name: sum(r[name] for r in fills if r["rule"] == arm)
                for name in ("reference_cents", "entry_drag_cents", "exit_drag_cents")
            } for arm in ARMS
        },
        "files": {name: hashlib.sha256(content.encode()).hexdigest() for name, content in csvs.items()},
        "summary": summarize(blocks), "blocks": blocks,
    }
    if panel.adjusted:
        report.update(protocol=2, forward_splits=SPLITS)
    variable = "QUANTOS_SPLIT" if panel.adjusted else "QUANTOS_HOLDOUT"
    return {**csvs, "holdout.js": f"window.{variable} = " + canonical(report) + ";\n"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Private offline cache from scripts.holdout_sources")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--frozen", action="store_true", help="Reproduce the original unadjusted protocol")
    parser.add_argument("--check", action="store_true", help="Compare without overwriting")
    parser.add_argument("--opening-sensitivity", action="store_true",
                        help="Vary opening priority and day-order expiry outside the frozen study")
    args = parser.parse_args()
    site = ROOT / "docs/site"
    if args.output is None:
        args.output = site if args.frozen else site / "split"
    if args.output.resolve() == (site / "split" if args.frozen else site).resolve():
        parser.error("Use separate directories for the original and split-adjusted accounts")
    panel = Panel.read(PublicCache(args.folder), frozen=args.frozen)
    if args.opening_sensitivity:
        changes = [opening_sensitivity(panel, year) for year in YEARS]
        files = {"holdout_opening.csv": csv_text(changes)}
    else:
        files = run(panel)
    if args.check:
        changed = [name for name, data in files.items() if not (args.output / name).is_file()
                   or (args.output / name).read_bytes() != data.encode("utf-8")]
        if changed:
            raise SystemExit(f"Different inputs or replay results for {', '.join(changed)}")
        print("Opening-price sensitivity matches." if args.opening_sensitivity else
              "All input fingerprints, exclusions, daily balances and summaries agree.")
        return
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output) as temp:
        for name, data in files.items():
            target = Path(temp) / name
            target.write_text(data, encoding="utf-8", newline="\n")
            target.replace(args.output / name)


if __name__ == "__main__":
    main()

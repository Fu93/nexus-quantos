"""Reprice protocol 3 on the pinned split-aware panel and preserve both earlier studies."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from scripts import run_holdout as h
from scripts.holdout_sources import YEARS, PublicCache
from taiwan_strategy.backtest.engine import BacktestPrices, run_backtest
from taiwan_strategy.backtest.walkforward import fit_parameters

SITE = h.ROOT / "docs/site"
SPEC = h.ROOT / "docs/EMA_AUCTION_PROTOCOL.md"


def priorities(panel, rows):
    """Economic tie breakers use the same observed returns as the signal, never a ticker."""
    if rows.empty:
        return rows.copy()
    scores = {}
    cutoff = rows.signal_date.max()
    for symbol in rows.stock_id.unique():
        bars = panel.bars[symbol]
        bars = bars.loc[bars.date <= cutoff]
        close = bars.close * bars.get("comparison_unit", bars.get("share_unit", 1))
        returns = close / close.shift(20) - 1
        turnover = (bars.close * bars.volume).rolling(20).mean()
        scores[symbol] = dict(zip(bars.date, zip(returns, turnover)))
    ranked = rows.copy()
    values = [scores[r.stock_id][r.signal_date] for r in rows.itertuples()]
    if not np.isfinite(values).all():
        raise ValueError("Incomplete ranking history")
    ranked["momentum"], ranked["turnover"] = zip(*values)
    keys = ["signal_date", "momentum", "turnover"]
    ranked["auction_tie"] = ranked.duplicated(keys, keep=False)
    ranked = ranked.sort_values(keys, ascending=[True, False, False])
    ranked["auction_rank"] = ranked.groupby("signal_date").cumcount() + 1
    return ranked.reset_index(drop=True)


def permute(rows, method):
    altered = rows.copy()
    if method in ("ascending", "descending"):
        key = rows.stock_id
    else:
        key = pd.Series([sha256(f"{method}|{r.signal_date}|{r.stock_id}".encode()).hexdigest()
                         for r in rows.itertuples()], index=rows.index)
    altered["auction_rank"] = key.groupby(rows.signal_date).rank(ascending=method != "descending")
    altered["auction_tie"] = False
    return altered


def scenarios(base, fitted):
    cfg = replace(base, skip_suspended=True, assume_opening_priority=False, commit_open=True, impact_scale=1.)
    yield "primary", cfg
    yield "double_slip", replace(cfg, slippage=2 * cfg.slippage)
    yield "rolling", replace(cfg, override_stop_mult=fitted.override_stop_mult,
                             override_max_hold=fitted.override_max_hold)
    yield "rank_only", base
    yield "locked_legacy_cost", replace(cfg, impact_scale=None)
    for name in ["ascending", "descending", *(f"seed_{i}" for i in range(10))]:
        yield name, cfg
    for scale in (0, 0.5, 2):
        yield f"impact_{scale}", replace(cfg, impact_scale=scale)
    for capital in (5, 20, 50):
        yield f"capital_{capital}m", replace(cfg, initial_capital=capital * 1_000_000)


def block(panel, year):
    train, fit_rows, train_prices, test, rows, prices = h.window(panel, year)
    members = sorted(panel.universes[year])
    coverage, gaps = h.check_availability(panel, year, test, prices)
    cfg = h._primary(test[0], test[-1])
    fit_cfg = replace(cfg, commit_open=True, skip_suspended=True, assume_opening_priority=False,
                      impact_scale=1., start_date=train[0], end_date=train[-1])
    fit = fit_parameters(fit_cfg, priorities(panel, fit_rows), train_prices)
    if fit is None or fit.equity_curve.date.tolist() != train:
        raise ValueError(f"Fit unavailable for {year}")
    ranked = priorities(panel, rows)
    book = BacktestPrices(prices)
    close = panel.clock.set_index("date").loc[[train[-1], *test], "close"].to_numpy(float)
    bench = close[1:] / close[:-1] - 1
    stats = {"year": year, "sessions": len(test), "coverage": coverage, "start": test[0], "end": test[-1],
             "fit": {"start": train[0], "end": train[-1], "stop": fit.config.override_stop_mult,
                     "hold": fit.config.override_max_hold}}
    controls, daily, legs, orders = [], [], [], []
    scores = {(r.signal_date, r.stock_id): r for r in ranked.itertuples()}
    for name, arm in scenarios(cfg, fit.config):
        alternative = name in ("ascending", "descending") or name.startswith("seed_")
        signals = permute(ranked, name) if alternative else ranked
        result = run_backtest(arm, signals, book)
        summary, trace = h.ledger(result, test, bench, gaps, set(members), allow_marks=True)
        if result.unsettled and not name.startswith("seed_"):
            raise ValueError(f"Unexpected open inventory for {year} {name}")
        fills = h.exit_legs(year, name, result, book, detail=True)
        decisions = result.decisions
        if len(decisions) != len(rows):
            raise ValueError("Missing candidates")
        entered = [d for d in decisions if d["reason"] == "entered"]
        counts = Counter(d["stock_id"] for d in entered)
        if arm.commit_open:
            verify_orders(decisions, fills, book, test, result.unsettled)
        controls.append(dict(year=year, arm=name, capital=arm.initial_capital,
                             **{k: summary[k] for k in ("signals", "entries", "return_pct", "net_cents",
                                 "mark_cents", "open_net_cents", "zero_recovery_pct",
                                 "max_drawdown_pct", "mean_exposure_pct", "scaled_taiex_pct", "taiex_pct")},
                             first10=sum(counts[s] for s in members[:10]), distinct=len(counts),
                             **{k: sum(r[k] for r in fills) for k in ("market_gross_cents", "gap_cents",
                                "fixed_cents", "impact_ticks_cents", "commission_cents", "tax_cents")}))
        if name in h.ARMS:
            stats[name] = summary
            daily.extend(dict(year=year, rule=name, **d) for d in trace)
            legs.extend(fills)
        if name == "primary":
            for d in decisions:
                symbol, day = d["stock_id"], d["signal_date"]
                score = scores[day, symbol]
                orders.append(dict(year=year, signal_date=day, symbol=symbol, code_rank=members.index(symbol)+1,
                                   priority=score.auction_rank, momentum=round(score.momentum, 10),
                                   turnover=round(score.turnover, 2), reserve=d.get("reserve_price"),
                                   submitted=d.get("order_shares", 0), filled=d.get("filled_shares", 0),
                                   entry_date=d["entry_date"], reason=d["reason"]))
    return stats, controls, daily, legs, orders


def verify_orders(decisions, fills, book, dates, inventory=()):
    """Match liquidation legs in original order units, including post-entry splits."""
    next_day = dict(zip(dates, dates[1:]))
    remaining = Counter()
    for d in decisions:
        qty = d.get("filled_shares", 0)
        if d.get("order_shares", 0) % 1000 or bool(qty) != (d["reason"] == "entered"):
            raise ValueError("Invalid auction lot")
        if qty:
            if qty != d["order_shares"] or d["entry_date"] != next_day[d["signal_date"]]:
                raise ValueError("Late or resized opening fill")
            remaining[d["stock_id"], d["signal_date"]] += qty
    for row in fills:
        series = book.bars[row["symbol"]]
        factor = series.factor(row["entry_date"], row["exit_date"])
        if row["shares"] % 1000 or row["shares"] % factor:
            raise ValueError("Unmatched sale quantity")
        row["split_factor"] = factor
        remaining[row["symbol"], row["signal_date"]] -= row["shares"] // factor
    for pos in inventory:
        factor = book.bars[pos["stock_id"]].factor(pos["entry_date"], pos["last_mark_date"])
        if pos["shares"] % factor:
            raise ValueError("Unmatched inventory quantity")
        remaining[pos["stock_id"], pos["signal_date"]] -= pos["shares"] // factor
    if any(remaining.values()):
        raise ValueError("Share ledger mismatch")


def run(panel):
    if not panel.adjusted or h.csv_text(panel.fingerprints).encode() != (SITE / "split/holdout_inputs.csv").read_bytes():
        raise ValueError("Expected published split-study panel")
    blocks, controls, daily, fills, orders = [], [], [], [], []
    for year in YEARS:
        outputs = block(panel, year)
        blocks.append(outputs[0])
        for target, rows in zip((controls, daily, fills, orders), outputs[1:], strict=True):
            target.extend(rows)
        print(year, blocks[-1]["primary"]["return_pct"], flush=True)
    files = {name + ".csv": h.csv_text(rows) for name, rows in (
        ("controls", controls), ("daily", daily), ("fills", fills), ("orders", orders))}
    comparison = {}
    for arm in dict.fromkeys(row["arm"] for row in controls):
        subset = [r for r in controls if r["arm"] == arm]
        comparison[arm] = dict(mean=round(float(np.mean([r["return_pct"] for r in subset])), 6),
                               first10=sum(r["first10"] for r in subset),
                               entries=sum(r["entries"] for r in subset),
                               annual=[r["return_pct"] for r in subset])
    report = dict(protocol=3, comparison=comparison, spec=sha256(SPEC.read_bytes()).hexdigest(), blocks=blocks,
                  files={k: sha256(v.encode()).hexdigest() for k, v in files.items()}, summary=h.summarize(blocks))
    files["auction.js"] = "window.QUANTOS_AUCTION = " + h.canonical(report) + ";\n"
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--output", type=Path, default=SITE / "auction")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    files = run(h.Panel.read(PublicCache(args.folder)))
    if args.check:
        for name, data in files.items():
            if (args.output / name).read_bytes() != data.encode():
                raise ValueError("Replay differs: " + name)
        return
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output) as tmp:
        for name, data in files.items():
            path = Path(tmp) / name
            path.write_bytes(data.encode())
            path.replace(args.output / name)


if __name__ == "__main__":
    main()

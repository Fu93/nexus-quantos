"""Audit the published replay from its CSV files, using only the standard library.

This verifies internal consistency and file identity. Rerunning run_holdout on a
matching private data cache is required to independently check order generation.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
import hashlib
import json
import math
from pathlib import Path
from statistics import fmean

ROOT = Path(__file__).resolve().parents[1]
FILES = ("holdout_inputs.csv", "holdout_exclusions.csv", "holdout_daily.csv", "holdout_fills.csv")
RULES = ("primary", "double_slip", "rolling")


def require(condition: bool, reason: str):
    if not condition:
        raise ValueError(reason)


def _check_close(number: float, expected: float, name: str) -> None:
    require(math.isclose(number, expected, abs_tol=1e-6, rel_tol=1e-12), f"Inconsistent {name}")


def _read(file: Path):
    with file.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def check_ledger(rows: list[dict], metrics: dict, initial: int) -> None:
    peak = nav = initial
    drawdown = 0.0
    exposure = 0.0
    market = matched = 1.0
    cash_days = 0
    weights = []
    for row in rows:
        index_return = float(row["taiex_return"])
        weight = float(row["lagged_exposure"])
        require(math.isfinite(index_return) and index_return > -1 and 0 <= weight <= 1,
                f"Invalid return or weight on {row['date']}")
        _check_close(weight, exposure, f"prior exposure on {row['date']}")
        weights.append(weight)
        market *= 1 + index_return
        matched *= 1 + index_return * weight
        nav, cash, positions = (int(row[key]) for key in ("nav_cents", "cash_cents", "positions_cents"))
        require(nav == cash + positions and nav > 0 and min(cash, positions) >= 0, f"Bad balance on {row['date']}")
        require(min(int(row[key]) for key in ("holdings", "entries", "exits", "closed_cost_cents")) >= 0,
                "Negative count or charge")
        require((positions == 0) == (int(row["holdings"]) == 0), "Market value disagrees with holdings")
        exposure = positions / nav
        peak = max(peak, nav)
        drawdown = min(drawdown, nav / peak - 1)
        cash_days += positions == 0
    require(exposure == 0 and cash_days == metrics["flat_closes"], "Missing cash days or open book")
    require(nav == initial + metrics["net_cents"], "Terminal NAV disagrees with net P&L")
    reasons = metrics["entry_decisions"]
    require(reasons.get("entered", 0) == metrics["entries"] and sum(reasons.values()) == metrics["signals"],
            "Decision counts disagree")
    require(metrics["gross_cents"] == metrics["net_cents"] + metrics["closed_cost_cents"], "Unreconciled costs")
    for column, key in (("closed_cost_cents", "closed_cost_cents"), ("closed_net_cents", "net_cents"),
                        ("entries", "entries"), ("exits", "exits")):
        require(sum(int(r[column]) for r in rows) == metrics[key], f"Incorrect ledger total for {key}")
    for name, value in (("max_drawdown_pct", drawdown), ("return_pct", nav / initial - 1),
                        ("mean_exposure_pct", fmean(weights)), ("taiex_pct", market - 1),
                        ("scaled_taiex_pct", matched - 1), ("vs_taiex_pp", nav / initial - market),
                        ("vs_scaled_pp", nav / initial - matched)):
        _check_close(value * 100, metrics[name], name)


def check_fills(fills: list[dict], daily: list[dict], members: list[str], metrics: dict) -> None:
    """Group partial sales by entry and reconstruct each end-of-day inventory."""
    index = {r["date"]: i for i, r in enumerate(daily)}
    last = {}
    exits, charges, net = Counter(), Counter(), Counter()
    for leg in fills:
        symbol, signal, entry, end = (leg[k] for k in ("symbol", "signal_date", "entry_date", "exit_date"))
        require(symbol in members and all(day in index for day in (signal, entry, end)),
                "Exit outside roster or test calendar")
        require(signal < entry <= end and index[signal] % 4 == 0, "Impossible signal or fill time")
        key = symbol, signal, entry
        last[key] = max(end, last.get(key, end))
        before, buy, sell, costs, pnl = (int(leg[k]) for k in (
            "reference_cents", "entry_drag_cents", "exit_drag_cents", "closed_cost_cents", "net_cents",
        ))
        require(min(buy, sell, costs) >= 0 and int(leg["shares"]) > 0 and leg["exit_reason"],
                "Invalid shares, exit or costs")
        require(before - buy - sell - costs == pnl, f"Unreconciled fill for {symbol} on {end}")
        if "market_gross_cents" in leg:
            gross, gap, fixed, impact, commission, tax, cash = (
                int(leg[k]) for k in ("market_gross_cents", "gap_cents", "fixed_cents", "impact_ticks_cents",
                                      "commission_cents", "tax_cents", "cash_slip_cents")
            )
            require(min(gap, fixed - cash, impact, commission, tax, cash) >= 0 and gross - gap == before
                    and fixed - cash + impact == buy + sell and commission + tax + cash == costs,
                    f"Invalid execution breakdown for {symbol} on {end}")
        exits[end] += 1
        charges[end] += costs
        net[end] += pnl
    require(sum(index[entry] > index[signal] + 1 for _, signal, entry in last) == metrics["delayed_entries"],
            "Delayed entries disagree")
    opens = Counter(entry for _, _, entry in last)
    closes = Counter(last.values())
    holdings = 0
    for row in daily:
        day = row["date"]
        holdings += opens[day] - closes[day]
        require(holdings == int(row["holdings"]), f"Incorrect inventory on {day}")
        require(opens[day] == int(row["entries"]) and exits[day] == int(row["exits"]),
                f"Fill counts disagree on {day}")
        require(charges[day] == int(row["closed_cost_cents"]) and net[day] == int(row["closed_net_cents"]),
                f"Closed P&L or charges disagree on {day}")


def verify(folder: Path) -> dict:
    payload = (folder / "holdout.js").read_text(encoding="utf-8")
    prefix = "window.QUANTOS_SPLIT = " if payload.startswith("window.QUANTOS_SPLIT = ") else "window.QUANTOS_HOLDOUT = "
    report = json.loads(payload.removeprefix(prefix).removesuffix(";\n"))
    adjusted = prefix == "window.QUANTOS_SPLIT = "
    require(report["protocol"] == (2 if adjusted else 1), "Unsupported study version")
    protocol = (ROOT / "docs/VALIDATION_PROTOCOL.md").read_bytes()
    require(hashlib.sha256(protocol).hexdigest() == report["protocol_sha256"], "Protocol changed")
    for name in FILES:
        require(hashlib.sha256((folder / name).read_bytes()).hexdigest() == report["files"][name],
                f"Content changed in {name}")
    manifest, exclusions, ledger, legs = (_read(folder / name) for name in FILES)
    symbols = {r["symbol"] for r in manifest}
    require(len(manifest) == len(symbols) == report["symbols"] + 1 and "TAIEX" in symbols,
            "Invalid input manifest")
    require(Counter(row["reason"] for row in exclusions) == report["exclusions"], "Exclusion totals disagree")
    dropped = Counter(row["symbol"] for row in exclusions)
    require(dropped.keys() <= symbols and "TAIEX" not in dropped, "Unexpected excluded symbol")
    require(len({(r["symbol"], r["date"]) for r in exclusions}) == len(exclusions), "Repeated exclusion")
    stocks = [r for r in manifest if r["symbol"] != "TAIEX"]
    require(sum(int(r["observations"]) for r in stocks) == report["input_rows"]
            and sum(int(r["eligible"]) for r in stocks) == report["eligible_quotes"], "Incorrect input totals")
    for row in manifest:
        require(int(row["observations"]) == int(row["eligible"]) + dropped[row["symbol"]],
                "Missing reason for an excluded observation")
    blocks = report["blocks"]
    require([b["year"] for b in blocks] == list(range(2015, 2026)), "Unexpected test horizon")
    require(report["size"] == 100 and report["initial_twd"] == 10_000_000, "Unexpected portfolio assumptions")
    require(report["test_sessions"] == sum(b["sessions"] for b in blocks), "Session count changed")
    grouped, fills = defaultdict(list), defaultdict(list)
    for row in ledger:
        grouped[int(row["year"]), row["rule"]].append(row)
    for leg in legs:
        require(("market_gross_cents" in leg) == (report["protocol"] == 2), "Unexpected ledger format")
        fills[int(leg["year"]), leg["rule"]].append(leg)
    for b in blocks:
        year = b["year"]
        if adjusted:
            for rule in RULES:
                for order in (b[rule] or {}).get("split_orders", []):
                    changes = report["forward_splits"][order["stock_id"]]
                    start, end = order["signal_date"], order["adjustment_date"]
                    factor = math.prod(r for day, r in changes.items() if start < day <= end)
                    require(factor > 1 and factor == order["split_factor"] and order["atr_before"] > 0,
                            "Invalid split factor")
                    _check_close(order["atr_before"] / factor, order["atr_after"], "adjusted ATR")
        members = [r["symbol"] for r in manifest if str(year) in r["years"].split("|")]
        require(len(members) == b["coverage"]["members"] == 100, "Wrong roster size")
        require(b["coverage"]["usable"] + b["coverage"]["missing_sessions"] == len(members) * b["sessions"],
                "Price coverage does not reconcile")
        require(b["fit_start"] < b["selection_date"] == b["fit_end"] < b["start"] <= b["end"],
                "Overlapping fit and evaluation dates")
        calendar = []
        for rule in RULES:
            if b[rule] is None:
                require(rule == "rolling" and b["fit"] is None, "Unexplained missing rule")
                continue
            daily = grouped.pop((year, rule), [])
            dates = [r["date"] for r in daily]
            require(len(dates) == b["sessions"] and dates == sorted(set(dates)), "Missing or repeated sessions")
            require(all(date.fromisoformat(day).year == year for day in dates)
                    and (dates[0], dates[-1]) == (b["start"], b["end"]), "Incorrect evaluation block")
            clock = [(r["date"], r["taiex_return"]) for r in daily]
            require(not calendar or calendar == clock, "Rule uses a different market clock")
            calendar = clock
            check_ledger(daily, b[rule], report["initial_twd"] * 100)
            check_fills(fills.pop((year, rule), []), daily, members, b[rule])
    require(not grouped and not fills, "Unexpected portfolios in ledger")
    for rule in RULES:
        for name in ("reference_cents", "entry_drag_cents", "exit_drag_cents"):
            require(sum(int(r[name]) for r in legs if r["rule"] == rule) == report["attribution"][rule][name],
                    f"Incorrect execution attribution for {name}")
        stats = report["summary"][rule]
        if "unscored" in stats:
            require(stats["unscored"] == [b["year"] for b in blocks if b[rule] is None], "Missing fit mismatch")
            continue
        for field in ("return_pct", "taiex_pct", "scaled_taiex_pct", "vs_scaled_pp", "vs_taiex_pp"):
            _check_close(fmean(b[rule][field] for b in blocks), stats[field]["mean"], field)
        _check_close(fmean(b[rule]["return_pct"] - b["primary"]["return_pct"] for b in blocks),
                     stats["vs_primary_pp"]["mean"], "difference from primary")
        _check_close(fmean(b[rule]["mean_exposure_pct"] for b in blocks), stats["mean_exposure_pct"], "exposure")
        _check_close(min(b[rule]["max_drawdown_pct"] for b in blocks), stats["worst_drawdown_pct"], "drawdown")
        for label, field in (("positive", "return_pct"), ("above_taiex", "vs_taiex_pp"),
                             ("above_scaled", "vs_scaled_pp")):
            require(stats[label] == sum(b[rule][field] > 0 for b in blocks), f"Wrong count for {label}")
        for field in ("net_cents", "gross_cents", "closed_cost_cents", "entries", "exits", "flat_closes",
                      "signals", "delayed_entries"):
            require(stats[field] == sum(b[rule][field] for b in blocks), f"Wrong total {field}")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", type=Path, default=ROOT / "docs/site")
    folder = parser.parse_args().folder
    result = verify(folder)
    if (folder / "split").is_dir():
        adjusted = verify(folder / "split")
        require(adjusted["protocol"] == 2 and all(
            result["files"][key] == adjusted["files"][key] for key in FILES[:2]
        ), "Split comparison has different source data")
        print("Verified the split-adjusted replay against the same input manifest.")
    print(f"Verified {result['symbols']} stock input records and {result['test_sessions']} test sessions.")

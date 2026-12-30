"""Reproduce the published long-only comparison from local files, without a trading engine."""

from __future__ import annotations

import csv
import itertools
import json
import math
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.export_demo_case import verify_window

SITE = ROOT / "docs" / "site"


def load_case(folder: Path = SITE) -> tuple[dict, list[dict]]:
    # Parse the generated JSON assignment as data. Never execute the JavaScript.
    source = (folder / "case.js").read_text(encoding="utf-8")
    case = json.loads(
        source.split("window.QUANTOS_CASE = ", 1)[-1].strip().removesuffix(";")
    )
    with (folder / "case-daily.csv").open(encoding="utf-8-sig", newline="") as stream:
        daily = list(csv.DictReader(stream))
    return case, daily


def compare(case: dict, daily: list[dict]) -> list[dict]:
    """Verify the published dates and allocations before compounding any returns."""
    verify_window(case)
    curve = case["curve"]
    dates = [date.fromisoformat(day["date"]) for day in daily]
    if len(daily) != case["run"]["sessions"] or dates != sorted(set(dates)):
        raise ValueError("Incomplete or unordered daily ledger")
    for day, (close, nav, _, positions, cash, market) in zip(
        daily[-len(curve) :], curve, strict=True
    ):
        if (
            day["date"] != close
            or int(day["open_positions"]) != positions
            or float(day["cash_twd"]) != cash
            or float(day["market_value_twd"]) != market
            or float(day["equity_twd"]) != nav
            or float(day["gross_market_value_twd"]) != market
            or float(day["short_proceeds_twd"]) != 0
            or float(day["locked_margin_twd"]) != 0
        ):
            raise ValueError(f"Chart and long-only ledger disagree on {close}")

    results = []
    for size in (30, 60, 120):
        window = curve[-size:]
        matched = 1.0
        for prior, current in itertools.pairwise(window):
            # The closing allocation is available only for the following interval.
            weight = prior[5] / prior[1]
            matched *= 1 + weight * (current[2] / prior[2] - 1)
            if not math.isfinite(matched) or matched <= 0:
                raise ValueError("Invalid matched index path")
        portfolio = window[-1][1] / window[0][1] - 1
        index = window[-1][2] / window[0][2] - 1
        results.append(
            {
                "closes": size,
                "start": window[0][0],
                "end": window[-1][0],
                "cash_only": sum(row[3] == 0 for row in window),
                "portfolio": portfolio,
                "taiex": index,
                "matched": matched - 1,
                "gap_pp": 100 * (portfolio - (matched - 1)),
            }
        )
    return results


if __name__ == "__main__":
    print(
        "Closes  First       Last        Cash only   Portfolio    TAIEX    Matched    Gap (pp)"
    )
    for r in compare(*load_case()):
        print(
            f"{r['closes']:>6}  {r['start']}  {r['end']}  {r['cash_only']:>9}   "
            f"{r['portfolio']:>9.4%} {r['taiex']:>9.4%}  {r['matched']:>9.4%}  {r['gap_pp']:>+9.4f}"
        )

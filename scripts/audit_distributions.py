"""Check which positions crossed TWSE ex-dates in the frozen price-only study.

    python -m scripts.audit_distributions
    python -m scripts.audit_distributions --cache ../ex-dates --fetch

The first command validates the published overlaps. The second loads complete
yearly tables and can also detect missing events. Neither changes the ledger.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from scripts.verify_holdout import ROOT, RULES, require, verify

DOCS = ROOT / "docs"
CSV = "holdout_distributions.csv"
MANIFEST = "holdout_distributions.json"
EVENT = ("symbol", "ex_date", "kind", "cash_per_share_twd")
COLUMNS = ("year", "rule", "symbol", "signal_date", "entry_date", "ex_date", "timing",
           "entry_shares", "prior_shares", "kind", "cash_per_share_twd", "gross_claim_twd")


def read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, strict=True))


def _cash(event: dict) -> Decimal | None:
    if event["kind"] != "cash":
        require(event["kind"] in {"rights", "mixed"} and event["cash_per_share_twd"] == "",
                "Cannot value subscription rights or mixed events as cash")
        return None
    amount = event["cash_per_share_twd"]
    require(bool(re.fullmatch(r"[0-9]+\.[0-9]{6}", amount)) and Decimal(amount) > 0,
            "Missing or invalid cash distribution")
    return Decimal(amount)


def crossings(fills: list[dict], events: list[dict]) -> list[dict]:
    """An exit on the ex-date retains the claim. An entry that day does not."""
    by_symbol = defaultdict(list)
    seen = set()
    for event in events:
        symbol, day = event["symbol"], event["ex_date"]
        require(date.fromisoformat(day).isoformat() == day and (symbol, day) not in seen,
                "Duplicate or invalid ex-date")
        seen.add((symbol, day))
        by_symbol[symbol].append((day, event, _cash(event)))

    # A fully closed long position can have multiple exit legs. At the prior
    # close its quantity is precisely the sum of the legs still to be sold.
    sales = defaultdict(Counter)
    for leg in fills:
        symbol, signal, entry, end = (leg[k] for k in ("symbol", "signal_date", "entry_date", "exit_date"))
        quantity = int(leg["shares"])
        require(signal < entry <= end and quantity > 0, "Invalid exit chronology or share count")
        sales[leg["year"], leg["rule"], symbol, signal, entry][end] += quantity
    result = []
    for (year, rule, symbol, signal, entry), exits in sorted(sales.items()):
        total = sum(exits.values())
        for day, event, cash in by_symbol[symbol]:
            if not signal < day <= max(exits):
                continue
            prior = sum(n for end, n in exits.items() if entry < day <= end)
            result.append({
                "year": year, "rule": rule, "symbol": symbol, "signal_date": signal, "entry_date": entry,
                "ex_date": day, "timing": "held" if prior else "before_or_at_entry",
                "entry_shares": str(total), "prior_shares": str(prior), "kind": event["kind"],
                "cash_per_share_twd": event["cash_per_share_twd"],
                "gross_claim_twd": "" if cash is None else f"{prior * cash:.6f}",
            })
    return sorted(result, key=lambda r: (r["year"], r["rule"], r["ex_date"], r["symbol"], r["entry_date"]))


def summary(rows: list[dict]) -> dict:
    """Keep amounts at source precision. No tax, payment date or reinvestment assumptions."""
    result = {}
    for rule in RULES:
        selected = [r for r in rows if r["rule"] == rule]
        held = [r for r in selected if r["timing"] == "held"]
        claims = [Decimal(r["gross_claim_twd"]) for r in held if r["kind"] == "cash"]
        result[rule] = {
            "before_or_at_entry": len(selected) - len(held),
            "held": len(held),
            "held_by_kind": dict(Counter(r["kind"] for r in held)),
            "gross_cash_only_twd": f"{sum(claims, Decimal(0)):.6f}",
        }
    return result


def encode(rows: list[dict]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def source_events(site: Path, folder: Path, fetch: bool) -> tuple[list[dict], list[dict]]:
    from scripts.holdout_sources import YEARS, PublicCache, distribution_dates

    cache = PublicCache(folder, fetch=fetch)
    roster = read(site / "holdout_inputs.csv")
    days = {r["date"] for r in read(site / "holdout_daily.csv")}
    audit, events = [], []
    for year in YEARS:
        start, end = distribution_dates(year)
        members = {r["symbol"] for r in roster if str(year) in r["years"].split("|")}
        rows = cache.distributions(year)
        normalized = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
        matched = [r for r in rows if r["symbol"] in members]
        # Preserve announced dates outside the trading clock. No day is added
        # to the ledger or shifted to a guessed replacement session.
        audit.append({
            "start": start, "end": end, "ordinary_rows": len(rows), "member_rows": len(matched),
            "outside_clock": sum(row["ex_date"] not in days for row in matched),
            "normalized_sha256": hashlib.sha256(normalized).hexdigest(),
        })
        events.extend(matched)
    return events, audit


def build(site: Path, cache: Path, fetch: bool) -> tuple[bytes, dict]:
    report = verify(site)
    events, audit = source_events(site, cache, fetch)
    rows = crossings(read(site / "holdout_fills.csv"), events)
    csv_bytes = encode(rows)
    return csv_bytes, {
        "source": "https://www.twse.com.tw/rwd/zh/exRight/TWT49U",
        "windows": audit, "holdout_fills_sha256": report["files"]["holdout_fills.csv"],
        "events_sha256": hashlib.sha256(csv_bytes).hexdigest(), "counts": summary(rows),
    }


def check(docs: Path = DOCS, cache: Path | None = None, *, fetch: bool = False) -> dict:
    site = docs / "site"
    saved = json.loads((docs / MANIFEST).read_bytes())
    windows = saved["windows"]
    require(len(windows) == 11 and saved["source"] == "https://www.twse.com.tw/rwd/zh/exRight/TWT49U",
            "Missing annual distribution tables")
    for year, window in enumerate(windows, start=2015):
        require(window["start"] == f"{year}0101" and window["end"] == min(f"{year}1231", "20251128")
                and 0 <= window["outside_clock"] <= window["member_rows"] <= window["ordinary_rows"]
                and window["member_rows"] > 0 and re.fullmatch("[a-f0-9]{64}", window["normalized_sha256"]),
                "Invalid annual distribution coverage")
    recorded = (docs / CSV).read_bytes()
    require(hashlib.sha256(recorded).hexdigest() == saved["events_sha256"], "Distribution CSV changed")
    if cache is not None:
        actual, observed = build(site, cache, fetch)
        require(actual == recorded and observed == saved, "TWSE inputs or reconstructed claims changed")
    else:
        require(not fetch, "Specify a private cache directory to fetch public data")
        report = verify(site)
        require(saved["holdout_fills_sha256"] == report["files"]["holdout_fills.csv"], "Changed source ledger")
        unique = {}
        for row in read(docs / CSV):
            event = {k: row[k] for k in EVENT}
            key = event["symbol"], event["ex_date"]
            require(unique.setdefault(key, event) == event, "Rules disagree on an event")
        rows = crossings(read(site / "holdout_fills.csv"), list(unique.values()))
        require(encode(rows) == recorded and summary(rows) == saved["counts"], "Distribution mismatch")
    return saved


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, help="Check the complete set of annual TWSE responses here")
    p.add_argument("--fetch", action="store_true", help="Download missing tables to --cache")
    p.add_argument("--output", type=Path, help="Generate a separate comparison in a new directory")
    args = p.parse_args()
    if (args.fetch or args.output) and args.cache is None:
        p.error("--fetch and --output require --cache")
    if args.output:
        data, result = build(DOCS / "site", args.cache, args.fetch)
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output / CSV).write_bytes(data)
        (args.output / MANIFEST).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    else:
        result = check(cache=args.cache, fetch=args.fetch)
    print(json.dumps(result["counts"], indent=2))
    print("Static ex-date exposures only. No amount has been credited to any simulated account.")
    if not args.cache:
        print("Only published events were checked. Provide --cache to test coverage against the source tables.")


if __name__ == "__main__":
    main()

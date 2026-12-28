"""Rerun the historical scanner with one instrument omitted at a time.

The 12 original histories still supply the calendar and any market references.
Only the investable universe changes. A fresh process validates and exports each
ledger. Run python -m scripts.audit_demo_universe --omit 2330 for a single pair.
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from scripts import export_demo_case as export
from scripts import seed_demo_snapshot as demo
from scripts.demo_runtime import demo_environment, offline_only, stage_runtime

PUBLISHED = demo.REPO_ROOT / "docs/site"
SUMMARY = "case-universe.csv"
SYMBOLS = ("0050", "0051", "0052", "1104", "2308", "2317", "2330", "2382", "2412", "2454", "2603", "2881")


def _measure(omitted):
    """Worker, isolated from the caller's databases and other replays."""
    offline_only()
    from api.services.equity_service import historical_review
    from core.logger import logger
    from core.replay_attribution import verified_replay

    root = Path.cwd()
    logger.setLevel(logging.WARNING)
    codes = sorted(f.stem.split("_")[0] for f in (root / "data/tw_cache").glob("*.json"))
    if tuple(codes) != SYMBOLS:
        raise ValueError("The frozen universe changed")
    demo._compute_real_demo_artifacts(root, codes, omit_symbol=omitted)
    daily, decisions, exits, report = verified_replay(root / "strategy.db")
    review = historical_review(daily, decisions, exits)
    if review["universe_size"] != len(codes) - int(omitted is not None):
        raise ValueError("Incorrect universe size")
    export._write_tables(root, review, report)


def _run(destination, omitted):
    with tempfile.TemporaryDirectory(prefix="quantos-universe-") as work:
        root = Path(work).resolve()
        demo.stage_inputs(root, bars_only=False)
        stage_runtime(root, web=False)
        for source in (Path(__file__), Path(demo.__file__), Path(export.__file__)):
            shutil.copyfile(source, root / "scripts" / source.name)
        env = {**os.environ, **demo_environment(root), "QUANTOS_OFFLINE": "1",
               "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
        subprocess.run([sys.executable, "-c",
                        "from scripts.audit_demo_universe import _measure; import sys; _measure(sys.argv[1] or None)",
                        omitted or ""], cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)
        destination.mkdir()
        for name in export.TABLES:
            shutil.copyfile(root / name, destination / name)


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _ledger(folder):
    decisions, fills, days = (_read(folder / name) for name in export.TABLES)
    reasons = {(r["signal_date"], r["stock_id"]): r["reason"] for r in decisions}
    if not days or len(reasons) != len(decisions):
        raise ValueError("Empty calendar or duplicate signal")
    return reasons, fills, days


def _dates(days):
    return [(r["date"], r["scanned_symbols"] != "") for r in days]


def _sum(rows, field):
    return sum((Decimal(r[field]) for r in rows), Decimal(0))


def compare(baseline, trial, symbol):
    """Separate arithmetic contribution from the changed decision and capital path."""
    original, reference, calendar = baseline
    reasons, fills, days = trial
    if symbol not in SYMBOLS or any(code == symbol for _, code in reasons) or any(
            r["stock_id"] == symbol for r in fills):
        raise ValueError("Invalid omission")
    if _dates(days) != _dates(calendar) or days[0]["equity_twd"] != calendar[0]["equity_twd"]:
        raise ValueError("Starting capital, session or scan dates changed")
    net = _sum(fills, "net_twd")
    gross = _sum(fills, "gross_twd")
    costs = _sum(fills, "costs_twd")
    if gross - costs != net or Decimal(days[-1]["equity_twd"]) - Decimal(days[0]["equity_twd"]) != net:
        raise ValueError("Cash or costs do not reconcile")
    before = {key: reason for key, reason in original.items() if key[1] != symbol}
    contribution = _sum((r for r in reference if r["stock_id"] == symbol), "net_twd")
    static = _sum(reference, "net_twd") - contribution
    return {
        "omitted_symbol": symbol,
        "contribution_twd": f"{contribution:.2f}",
        "static_remainder_twd": f"{static:.2f}",
        "sessions": len(days),
        "scans": sum(scanned for _, scanned in _dates(days)),
        "candidates": len(reasons),
        "added_candidates": len(reasons.keys() - before.keys()),
        "removed_candidates": len(before.keys() - reasons.keys()),
        "changed_reasons": sum(before[k] != reasons[k] for k in before.keys() & reasons.keys()),
        "entries": sum(x == "entered" for x in reasons.values()),
        "exit_fills": len(fills),
        "gross_twd": f"{gross:.2f}",
        "costs_twd": f"{costs:.2f}",
        "rerun_net_twd": f"{net:.2f}",
        "rerun_minus_static_twd": f"{net - static:.2f}",
        "max_drawdown_pct": f"{min(Decimal(d['drawdown_pct']) for d in days):.6f}",
    }



def summarize(root, symbols):
    for name in export.TABLES:
        if (root / "ALL" / name).read_bytes() != (PUBLISHED / name).read_bytes():
            raise ValueError(f"Baseline differs from the public ledger in {name}")
    baseline = _ledger(root / "ALL")
    rows = [compare(baseline, _ledger(root / symbol), symbol) for symbol in symbols]
    with (root / SUMMARY).open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--omit", choices=SYMBOLS, help="Only test this exclusion. Default tests all twelve.")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=1, help="Isolated processes to run in parallel")
    parser.add_argument("--output-dir", type=Path, help="Keep all three CSV ledgers per run in a new folder")
    args = parser.parse_args()
    if args.output_dir and (args.output_dir.exists() or args.output_dir.is_symlink()):
        parser.error("Choose a new output directory")
    offline_only()
    symbols = (args.omit,) if args.omit else SYMBOLS
    with tempfile.TemporaryDirectory(prefix="quantos-comparisons-") as work:
        root = Path(work)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = [pool.submit(_run, root / (code or "ALL"), code) for code in (None, *symbols)]
            for label, result in zip(("ALL", *symbols), results, strict=True):
                result.result()
                print(f"Verified ledger for {label}", flush=True)
        rows = summarize(root, symbols)
        if args.output_dir:
            shutil.copytree(root, args.output_dir)
        published = [r for r in _read(PUBLISHED / SUMMARY)
                     if not args.omit or r["omitted_symbol"] == args.omit]
        if _read(root / SUMMARY) != published:
            raise ValueError("The exclusion results differ from the published table")
        print("Omitted    Fixed remainder    Full rerun (TWD)")
        for r in rows:
            print(f"{r['omitted_symbol']}    {r['static_remainder_twd']:>14}    {r['rerun_net_twd']:>14}")


if __name__ == "__main__":
    main()

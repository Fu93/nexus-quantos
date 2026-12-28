"""Audit the historical walkthrough. Raw exchange reports stay in a private directory.

Run `python -m scripts.audit_demo_bars --replay` to reproduce the old and
corrected results offline. Optionally pass --cache PATH to include the TWSE
volume comparison. Only --fetch downloads monthly STOCK_DAY reports.
"""
from __future__ import annotations

import argparse
import csv
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

from core.stock_history import STOCK_DAY as URL, parse_month
from scripts import seed_demo_snapshot as demo
from scripts.demo_runtime import demo_environment, offline_only, stage_runtime

KEYS = ("open", "high", "low", "close")
HALF_CENT = Decimal(".005")
# A reference outcome for each version keeps both increases and decreases visible.
EXPECTED = {
    "archive": (324, 75, 125, 31751.81, 7152.54),
    "split_only": (329, 79, 131, 32856.3, 8100.08),
    "published": (333, 79, 131, 32866.88, 8346.70),
    "opening": (333, 79, 131, 33179.21, 21837.76),
    "exchange": (332, 79, 131, 32867.01, 8909.42),
    "restart": (326, 76, 127, 32495.71, 15910.09),
}


def read_rows(file):
    with file.open(encoding="utf-8-sig", newline="") as stream:
        return [row for row in csv.DictReader(stream) if Decimal(row["volume"]) > 0]


def archive():
    root = demo.SRC_SNAP_DIR / "price_cache"
    series = {p.stem: read_rows(p) for p in sorted(root.glob("*.csv")) if p.stem.isdigit()}
    if len(series) != 12 or sum(map(len, series.values())) != 2894:
        raise ValueError("The archived symbol or observation count has changed.")
    return series


def reports(cache, series, fetch=False):
    if fetch and (os.environ.get("QUANTOS_OFFLINE") == "1" or os.environ.get("QUANTOS_FROZEN_DEMO") == "1"):
        raise ValueError("Downloads disabled in offline mode")
    if cache.is_symlink() or cache.resolve().is_relative_to(demo.REPO_ROOT):
        raise ValueError("Choose a private cache outside the checkout")
    if fetch:
        cache.mkdir(exist_ok=True, parents=True)
    result = {}
    requested = False
    for symbol, rows in series.items():
        values = {}
        for month in sorted({r["date"][:7].replace("-", "") for r in rows}):
            path = cache / f"{symbol}_{month}.json"
            if path.is_symlink():
                raise ValueError("Refusing linked reports")
            if path.exists():
                data = path.read_bytes()
            else:
                if not fetch:
                    raise ValueError(f"Missing {path.name}. Supply the report or use --fetch.")
                if requested:
                    time.sleep(3.5)
                requested = True
                url = f"{URL}?date={month}01&stockNo={symbol}&response=json"
                with urlopen(Request(url, headers={"User-Agent": "Nexus-QuantOS/1.0"}), timeout=30) as response:
                    data = response.read(1_000_000)
                parse_month(json.loads(data), symbol, month)
                with path.open("xb") as target:
                    target.write(data)
                print(f"Saved {path.name}", flush=True)
            values.update(parse_month(json.loads(data), symbol, month))
        result[symbol] = values
    return result


def compare(series, market):
    differences = []
    volume_diff = over_ten = count = 0
    digest = hashlib.sha256()
    for symbol, rows in series.items():
        for row in rows:
            key = (symbol, row["date"])
            real = market[symbol].get(row["date"])
            if real is None:
                raise ValueError(f"Missing traded observation for {key}")
            digest.update((",".join(map(str, (*key, *real))) + "\n").encode())
            prices = [Decimal(row[k]) for k in KEYS]
            if any(abs(x - y) > HALF_CENT for x, y in zip(prices, real[:4])):
                differences.append(key)
                if symbol != "0052" or any(abs(x - y / 7) > HALF_CENT for x, y in zip(prices, real[:4])):
                    raise ValueError(f"Unexplained prices for {key}")
            change = abs(Decimal(row["volume"]) - real[-1])
            count += 1
            volume_diff += change != 0
            over_ten += change * 10 > real[-1]
    if differences != [("0052", "2025-11-17"), ("0052", "2025-11-18")]:
        raise ValueError(f"The source price differences changed: {differences[:5]}")
    return {"bars": count, "price_differences": differences, "volume_differences": volume_diff,
            "volume_difference_over_10pct": over_ten, "input_sha256": digest.hexdigest()}


FINGERPRINT = "50b2022b4cb1d7d8e8793b6c436e0501cf51aaac7469d544429c2a72a41ef732"


def restage(root, name, series, market):
    """Only change the selected inputs in a disposable, already staged copy."""
    if name in ("split_only", "published", "opening"):
        return
    for symbol, rows in series.items():
        path = root / "price_cache" / f"{symbol}.csv"
        adjusted = read_rows(path)
        if name == "archive":
            adjusted = rows
        else:
            if name == "restart" and symbol == "0052":
                adjusted = [r for r in adjusted if r["date"] >= "2025-11-26"]
            for r in adjusted:
                factor = 7 if symbol == "0052" and r["date"] < "2025-11-26" else 1
                r["volume"] = market[symbol][r["date"]][-1] * factor
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=adjusted[0].keys(), lineterminator="\n")
            writer.writeheader()
            writer.writerows(adjusted)
        cache = root / "data/tw_cache" / f"{symbol}_TW.json"
        doc = json.loads(cache.read_bytes())
        doc["dates"] = [r["date"] for r in adjusted]
        for field in (*KEYS, "volume"):
            doc[field[0]] = [float(r[field]) for r in adjusted]
        if name == "archive":
            doc.pop("split", None)
            doc.pop("price_basis", None)
        else:
            doc["volume_basis"] = "TWSE_STOCK_DAY"
        cache.write_text(json.dumps(doc, allow_nan=False), encoding="utf-8")


def measure(target_gap_policy="cap"):
    """Called once inside each temporary workspace to isolate strategy state."""
    offline_only()
    root = Path.cwd()
    from core.db_helper import db_session
    from api.services.equity_service import historical_review
    symbols = sorted(f.stem.split("_")[0] for f in (root / "data/tw_cache").glob("*.json"))
    demo._compute_real_demo_artifacts(root, symbols, target_gap_policy=target_gap_policy)
    with db_session(root / "strategy.db", readonly=True, row_factory=True) as db:
        def rows(query):
            return [dict(item) for item in db.execute(query)]

        days = rows("SELECT e.*, p.universe_size FROM demo_equity e JOIN pipeline_runs p USING(run_id)")
        orders = rows("SELECT * FROM demo_decisions")
        fills = rows("SELECT d.*, t.stock_id, t.date AS entry_date, t.exit_date FROM demo_fills d "
                     "JOIN trade_records t ON t.id=d.trade_id")
    review = historical_review(days, orders, fills)
    entries = sum(day["entries"] for day in review["sessions"])
    stats = (len(orders), entries, len(fills), review["costs"], review["net_pnl"])
    (root / "summary.json").write_text(json.dumps(stats, allow_nan=False), encoding="utf-8")


def replay(name, series, market):
    with tempfile.TemporaryDirectory(prefix="quantos-audit-") as folder:
        root = Path(folder).resolve()
        if name in ("published", "opening"):
            demo.stage_replay_inputs(root)
        else:
            # Control runs preserve the original input dates for the volume comparison.
            demo.stage_inputs(root, bars_only=False)
        restage(root, name, series, market)
        stage_runtime(root, web=False)
        for script in (Path(__file__), Path(demo.__file__)):
            shutil.copyfile(script, root / "scripts" / script.name)
        env = {**os.environ, **demo_environment(root), "QUANTOS_OFFLINE": "1"}
        policy = "opening" if name == "opening" else "cap"
        subprocess.run([sys.executable, "-c", "from scripts.audit_demo_bars import measure\nmeasure(" + repr(policy) + ")"],
                       cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)
        return tuple(json.loads((root / "summary.json").read_bytes()))


def complete_series():
    from core.frozen_prices import completed_rows

    result = {}
    for path in sorted((demo.SRC_SNAP_DIR / "price_cache").glob("[0-9]*.csv")):
        with path.open(encoding="utf-8-sig", newline="") as source:
            result[path.stem] = completed_rows(path, list(csv.DictReader(source)))
    return result


def verify_complete(series, market):
    """Check every OHLC and exchange share count including the extended sessions."""
    count = 0
    for code, rows in series.items():
        for row in rows:
            day = row["date"]
            factor = 7 if code == "0052" and day <= "2025-11-18" else 1
            raw = market[code].get(day)
            if (not raw or int(row["volume"]) != raw[-1] * factor
                    or any(abs(Decimal(row[field]) - price / factor) > HALF_CENT
                           for field, price in zip(KEYS, raw[:4], strict=True))):
                raise ValueError(f"Exchange bar mismatch {code} {day}")
            count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, help="Directory of private STOCK_DAY responses")
    parser.add_argument("--fetch", action="store_true", help="Download missing reports with 3.5s spacing")
    parser.add_argument("--replay", action="store_true", help="Recompute the historical decisions and fills offline")
    args = parser.parse_args()
    if args.fetch and not args.cache:
        parser.error("--fetch requires --cache")
    if not args.cache and not args.replay:
        parser.error("Choose --replay, --cache PATH, or both")
    series = archive()
    market = {}
    if args.cache:
        completed = complete_series()
        market = reports(args.cache, completed, args.fetch)
        stats = compare(series, market)
        stats["verified_replay_rows"] = verify_complete(completed, market)
        print(json.dumps(stats, indent=2))
        if stats["input_sha256"] != FINGERPRINT:
            raise ValueError("Exchange observations changed. Review the new vintage separately.")
    if args.replay:
        print("Case       Candidates Entries Exits  Charges (TWD)    Net (TWD)")
        for name, expected in EXPECTED.items():
            if not market and name in ("exchange", "restart"):
                continue
            n, entries, exits, charges, net = result = replay(name, series, market)
            print(f"{name:10} {n:10} {entries:7} {exits:5} {charges:14,.2f} {net:12,.2f}", flush=True)
            if result != expected:
                raise ValueError(f"Replay changed for {name}, expected {expected}")


if __name__ == "__main__":
    main()

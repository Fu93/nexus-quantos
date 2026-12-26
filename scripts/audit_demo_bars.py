"""Audit the historical walkthrough. Raw exchange reports stay in a private directory.

Run `python -m scripts.audit_demo_bars --replay` to reproduce the old and
corrected results offline. Optionally pass --cache PATH to include the TWSE
volume comparison. Only --fetch downloads monthly STOCK_DAY reports.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

from scripts import seed_demo_snapshot as demo
from scripts.demo_runtime import demo_environment, offline_only, stage_runtime

FIELDS = "日期 成交股數 成交金額 開盤價 最高價 最低價 收盤價 漲跌價差 成交筆數 註記".split()
KEYS = ("open", "high", "low", "close")
URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
HALF_CENT = Decimal(".005")
# A reference outcome for each version keeps both increases and decreases visible.
EXPECTED = {
    "archive": (300, 71, 119, 29076.55, 12914.55),
    "published": (311, 74, 123, 29724.00, 6616.55),
    "exchange": (314, 74, 123, 29735.57, 7384.53),
    "restart": (308, 71, 119, 29305.90, 14294.60),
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


def parse_month(doc, symbol, month):
    """Require dated individual security reports with whole share volume."""
    year, m = int(month[:4]) - 1911, int(month[4:])
    if (not isinstance(doc, dict) or doc.get("stat") != "OK" or doc.get("date") != month + "01"
            or not re.match(rf"^{year}年0?{m}月\s+{symbol}\s+", str(doc.get("title")))
            or doc.get("fields") != FIELDS or not isinstance(doc.get("data"), list)
            or not doc["data"] or doc.get("total") != len(doc["data"])):
        raise ValueError(f"Invalid monthly report {symbol}/{month}")
    values = {}
    for fields in doc["data"]:
        if not isinstance(fields, list) or len(fields) != len(FIELDS):
            raise ValueError("Truncated stock history")
        tag = fields[0]
        if not re.fullmatch(rf"{year}/{m:02}/[0-9]{{2}}", str(tag)):
            raise ValueError("Observation in a different month")
        day = date(year + 1911, m, int(tag[-2:])).isoformat()
        numbers = [str(fields[i]).strip() for i in (3, 4, 5, 6, 1)]
        if any(not re.fullmatch(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?", n)
               for n in numbers):
            raise ValueError(f"Invalid number for {symbol} on {day}")
        o, h, low, c, v = [Decimal(n.replace(",", "")) for n in numbers]
        if (not 0 < low <= min(o, c) <= max(o, c) <= h or v <= 0 or v != int(v)
                or day in values):
            raise ValueError(f"Invalid or duplicate bar for {symbol} on {day}")
        values[day] = (o, h, low, c, int(v))
    return values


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
    if name == "published":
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


def measure():
    """Called once inside each temporary workspace to isolate strategy state."""
    offline_only()
    root = Path.cwd()
    from core.db_helper import db_session
    from api.services.equity_service import historical_review
    symbols = sorted(f.stem.split("_")[0] for f in (root / "data/tw_cache").glob("*.json"))
    demo._compute_real_demo_artifacts(root, symbols)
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
        demo.stage_inputs(root, bars_only=False)
        restage(root, name, series, market)
        stage_runtime(root, web=False)
        for script in (Path(__file__), Path(demo.__file__)):
            shutil.copyfile(script, root / "scripts" / script.name)
        env = {**os.environ, **demo_environment(root), "QUANTOS_OFFLINE": "1"}
        subprocess.run([sys.executable, "-c", "from scripts.audit_demo_bars import measure\nmeasure()"],
                       cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)
        return tuple(json.loads((root / "summary.json").read_bytes()))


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
        market = reports(args.cache, series, args.fetch)
        stats = compare(series, market)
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

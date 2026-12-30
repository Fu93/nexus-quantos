"""Hold out issuers to test displayed-depth costs. No connection to the order simulator."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from datetime import date, datetime, time as clock_time
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import statistics
import time

import requests

from core import taiwan_board as board
from core.realtime_orderbook_engine import RealtimeOrderBookEngine
from core.taiwan_tape import MIS
from taiwan_strategy.backtest.engine import auction_risk

LOTS = (1, 5, 10, 20, 50)


def concession(levels, lots):
    """Adverse VWAP beyond the first quote, in bp. Do not extrapolate missing levels."""
    left, total = lots, 0.
    for price, available in levels:
        quantity = min(available, left)
        total += quantity * price
        left -= quantity
        if left == 0:
            return 10000 * abs(total / (lots * levels[0][0]) - 1)
    return None


def held_out(code):
    # Keep all sides, sizes and sessions of a security in the same partition.
    return hashlib.sha256(code.encode()).digest()[0] < 64


def evaluate(samples, calibration=None):
    train, test = [], []
    for sample in samples:
        code, size, x, y = sample
        if size not in LOTS or not all(math.isfinite(v) and v >= 0 for v in (x, y)):
            raise ValueError("Invalid depth sample")
        (test if held_out(code) else train).append(sample)
    if not test:
        raise ValueError("Insufficient independent depth samples")
    if calibration is None:
        denominator = sum(x*x for _, _, x, _ in train)
        if denominator <= 0:
            raise ValueError("Insufficient independent depth samples")
        beta = max(0., sum(x*y for _, _, x, y in train) / denominator)
        medians = {size: statistics.median(values) for size in LOTS
                   if (values := [y for _, lot, _, y in train if lot == size])}
        train_issuers, count = len({r[0] for r in train}), len(train)
    else:
        beta = calibration["fitted_scale"]
        medians = {int(k): v for k, v in calibration["training_median_bp"].items()}
        train_issuers, count = calibration["train_issuers"], calibration["train_samples"]
    if any(r[1] not in medians for r in test):
        raise ValueError("Missing training median for held-out size")

    def error(rows, scale):
        residuals = [(medians[size] if scale is None else min(500., scale*x)) - y for _, size, x, y in rows]
        return {"mae_bp": statistics.mean(map(abs, residuals)), "bias_bp": statistics.mean(residuals),
                "rmse_bp": math.sqrt(statistics.mean(v*v for v in residuals))}

    def metrics(rows):
        return dict(zero=error(rows, 0), unit=error(rows, 1), fitted=error(rows, beta), median=error(rows, None))

    return dict(train_issuers=train_issuers, train_samples=count,
                test_issuers=len({r[0] for r in test}), test_samples=len(test),
                fitted_scale=beta, training_median_bp=medians, **metrics(test),
                by_lot={size: dict(count=len(rows), observed_bp=statistics.mean(r[3] for r in rows), **metrics(rows))
                        for size in LOTS if (rows := [r for r in test if r[1] == size])})


def report_samples(rows, calibration=None):
    """Keep unavailable sides in the depth denominator, outside the error calculation."""
    samples, keys, missing_at = [], set(), {}
    for r in sorted(rows, key=lambda row: row["lots"]):
        key = r["symbol"], r["side"], r["lots"]
        if key in keys or key[1] not in ("bid", "ask") or key[2] not in LOTS:
            raise ValueError("Duplicate or invalid depth observation")
        keys.add(key)
        if not math.isfinite(r["unit_bp"]) or r["unit_bp"] < 0:
            raise ValueError("Invalid unit impact")
        if r["observed_bp"] is None:
            missing_at[key[:2]] = key[2]
        elif key[:2] in missing_at:
            raise ValueError("Larger order cannot fill beyond available depth")
        else:
            samples.append((key[0], key[2], r["unit_bp"], r["observed_bp"]))
    if len(keys) != 2 * len(LOTS) * len({k[0] for k in keys}):
        raise ValueError("Missing depth size or side")
    depth, incomplete = {}, {}
    for size in LOTS:
        group = [r for r in rows if r["lots"] == size]
        test = [r for r in group if held_out(r["symbol"])]
        missing = sum(r["observed_bp"] is None for r in group)
        incomplete[size] = missing
        depth[size] = dict(sides=len(group), fillable=len(group) - missing, unfilled=missing,
                           unfilled_pct=100 * missing / len(group) if group else None,
                           test_sides=len(test), test_unfilled=sum(r["observed_bp"] is None for r in test))
    return dict(depth=depth, incomplete=incomplete, **evaluate(samples, calibration))


def closing_batch(doc, session):
    """A live intraday response also carries today's date. Check the close independently."""
    clock = doc.get("queryTime") or {}
    timestamp = f"{clock.get('sysDate')} {clock.get('sysTime')}"
    captured = datetime.strptime(timestamp, "%Y%m%d %H:%M:%S")
    if (doc.get("rtcode") != "0000" or not doc.get("msgArray")
            or captured < datetime.combine(session, clock_time(13, 33))):
        raise ValueError("Expected a post-close MIS batch")
    for row in doc["msgArray"]:
        code = row["c"]
        if (row.get("ch") != code + ".tw" or row.get("ex") != "tse"
                or row.get("d") != session.strftime("%Y%m%d")
                or row.get("t") not in ("13:30:00", "13:33:00")):
            raise ValueError("Mismatched MIS identity or closing session")
    return timestamp


def audit(folder, through, session, *, calibration=None, observations=None):
    if session <= through or (calibration is not None and (
            calibration["session"] >= session.isoformat() or calibration["through"] != through.isoformat())):
        raise ValueError("Depth must follow the reference and calibration dates")
    days = list(board.dates(through.isoformat(), 20))
    markets = [board.session(day)["items"] for day in reversed(days)]
    codes = sorted(k for k, v in markets[-1].items() if v["board"] == "TSE" and v["kind"] == "STOCK")
    quotes, fetched = {}, []
    for path in sorted(folder.iterdir()):
        if not path.name.isdigit():
            continue
        doc = json.loads(path.read_bytes())
        fetched.append(closing_batch(doc, session))
        for row in doc["msgArray"]:
            code = row["c"]
            if code in quotes:
                raise ValueError("Duplicate MIS security")
            quotes[code] = row
    if sorted(quotes) != codes:
        raise ValueError("Incomplete closing roster")
    parser = RealtimeOrderBookEngine()
    rows, excluded = [], Counter()
    for code in codes:
        # Delayed closes belong to the roster, outside the regular 13:30 cross-section.
        snap = parser.parse_mis_data(quotes[code]) if quotes[code]["t"] == "13:30:00" else None
        if not snap or not snap.asks or not snap.bids:
            excluded["unusable_book"] += 1
            continue
        bars = [m[code] for m in markets if code in m and m[code]["board"] == "TSE" and m[code].get("price")]
        risk = auction_risk([dict(close=b["price"], volume=b["volume"]) for b in bars])
        if risk is None:
            excluded["missing_history"] += 1
            continue
        for side, levels in (("bid", snap.bids), ("ask", snap.asks)):
            for lots in LOTS:
                y = concession(levels, lots)
                adv, sigma = risk
                x = 10000 * sigma * math.sqrt(levels[0][0] * 1000 * lots / adv)
                rows.append(dict(session=session.isoformat(), symbol=code, side=side, lots=lots,
                                 unit_bp=x, observed_bp=y))
    if observations is not None:
        observations.extend(rows)
    return dict(through=through.isoformat(), session=session.isoformat(), roster=len(codes),
                calibration_session=calibration["session"] if calibration else session.isoformat(),
                captured_taipei=[min(fetched), max(fetched)], excluded=excluded,
                **report_samples(rows, calibration))


def capture(folder, through, session):
    """Resume a single closing session. Validate every existing batch before making a request."""
    if board.offline():
        raise ValueError("Offline workspace")
    if session <= through:
        raise ValueError("Capture must follow the reference date")
    items = board.session(through.isoformat())["items"]
    codes = sorted(c for c, v in items.items() if v["board"] == "TSE" and v["kind"] == "STOCK")
    if not codes:
        raise ValueError("Empty capture roster")
    batches = {str(start): codes[start:start+60] for start in range(0, len(codes), 60)}

    def validate(doc, expected):
        closing_batch(doc, session)
        if sorted(r["c"] for r in doc["msgArray"]) != expected:
            raise ValueError("MIS batch does not match the requested securities")

    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.iterdir():
        if path.name not in batches or path.is_symlink() or not path.is_file():
            raise ValueError("Expected a dedicated MIS capture directory")
        validate(json.loads(path.read_bytes()), batches.pop(path.name))

    with requests.Session() as client:
        for index, (name, group) in enumerate(batches.items()):
            if index:
                time.sleep(6)
            channels = "%7C".join("tse_" + c + ".tw" for c in group)
            doc = board.download(MIS + channels + "&json=1&delay=0", timeout=18, client=client)
            validate(doc, group)
            with (folder / name).open("x", encoding="utf-8") as stream:
                json.dump(doc, stream)


def presentation(report):
    """A synchronous display projection also works in a standalone HTML file."""
    return [{k: r[k] for k in ("session", "roster", "through", "test_issuers", "test_samples", "fitted_scale", "depth",
                                "unit", "zero", "fitted", "median")} for r in [report, *report["subsequent"]]]


def publish(report, rows, folder):
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as tmp:
        tmp = Path(tmp)
        samples = tmp / "depth-samples.csv"
        with samples.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        report["samples_sha256"] = hashlib.sha256(samples.read_bytes()).hexdigest()
        (tmp / "depth.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        payload = json.dumps(presentation(report), allow_nan=False, separators=(",", ":"))
        (tmp / "depth.js").write_text("window.QUANTOS_DEPTH = " + payload + ";\n", encoding="utf-8")
        for file in tmp.iterdir():
            file.replace(folder / file.name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("market", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--through", type=date.fromisoformat, required=True)
    p.add_argument("--session", type=date.fromisoformat, required=True)
    p.add_argument("--capture", action="store_true")
    p.add_argument("--later", nargs=2, metavar=("SESSION", "FOLDER"), action="append", default=[],
                   help="Newer MIS books. Keep the first date's coefficient and size medians fixed.")
    p.add_argument("--output", type=Path, help="Publish derived concessions and scores without raw quotes.")
    args = p.parse_args()
    sessions = [(args.session, args.folder)] + [(date.fromisoformat(s), Path(f)) for s, f in args.later]
    if (args.session <= args.through or any(a[0] >= b[0] for a, b in zip(sessions, sessions[1:]))
            or len({folder.resolve() for _, folder in sessions}) != len(sessions)):
        raise ValueError("Expected increasing sessions and distinct MIS folders")
    os.environ["QUANTOS_MARKET_DIR"] = str(args.market)
    if args.capture:
        day, folder = sessions[-1]
        capture(folder, args.through, day)
    rows = []
    report = audit(args.folder, args.through, args.session, observations=rows)
    report["subsequent"] = []
    for day, folder in sessions[1:]:
        report["subsequent"].append(audit(folder, args.through, day, calibration=report, observations=rows))
    if args.output:
        publish(report, rows, args.output)
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

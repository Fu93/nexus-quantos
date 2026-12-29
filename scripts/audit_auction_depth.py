"""Hold out issuers to test displayed-depth costs. No connection to the order simulator."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import time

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


def evaluate(samples):
    # Separate issuers before fitting. Every side and order size stays with its issuer.
    train, test = [], []
    for sample in samples:
        bucket = hashlib.sha256(sample[0].encode()).digest()[0]
        (test if bucket < 64 else train).append(sample)
    denominator = sum(x*x for _, _, x, _ in train)
    if not test or denominator <= 0:
        raise ValueError("Insufficient independent depth samples")
    beta = max(0., sum(x*y for _, _, x, y in train) / denominator)

    def error(rows, scale):
        residuals = [min(500., scale*x) - y for _, _, x, y in rows]
        return {"mae_bp": statistics.mean(map(abs, residuals)),
                "bias_bp": statistics.mean(residuals), "rmse_bp": math.sqrt(statistics.mean(v*v for v in residuals))}

    return dict(train_issuers=len({r[0] for r in train}), test_issuers=len({r[0] for r in test}),
                train_samples=len(train), test_samples=len(test), fitted_scale=beta,
                zero=error(test, 0), unit=error(test, 1), fitted=error(test, beta),
                by_lot={size: dict(count=len(rows), observed_bp=statistics.mean(r[3] for r in rows),
                                   unit=error(rows, 1), fitted=error(rows, beta))
                        for size in LOTS if (rows := [r for r in test if r[1] == size])})


def audit(folder, through, session):
    if session <= through:
        raise ValueError("Depth must follow the historical reference")
    days = list(board.dates(through.isoformat(), 20))
    markets = [board.session(day)["items"] for day in reversed(days)]
    codes = sorted(k for k, v in markets[-1].items() if v["board"] == "TSE" and v["kind"] == "STOCK")
    quotes = {}
    for path in sorted(folder.iterdir()):
        if not path.name.isdigit():
            continue
        doc = json.loads(path.read_bytes())
        if doc["rtcode"] != "0000":
            raise ValueError("Invalid batch")
        for row in doc["msgArray"]:
            code = row["c"]
            if (code in quotes or row.get("ch") != code + ".tw" or row.get("ex") != "tse"
                    or row.get("d") != session.strftime("%Y%m%d")):
                raise ValueError("Mismatched MIS identity or session")
            quotes[code] = row
    if sorted(quotes) != codes:
        raise ValueError("Incomplete closing roster")
    parser = RealtimeOrderBookEngine()
    samples, excluded, incomplete = [], Counter(), Counter()
    for code in codes:
        snap = parser.parse_mis_data(quotes[code])
        if not snap or not snap.asks or not snap.bids:
            excluded["unusable_book"] += 1
            continue
        bars = [m[code] for m in markets if code in m and m[code]["board"] == "TSE" and m[code].get("price")]
        risk = auction_risk([dict(close=b["price"], volume=b["volume"]) for b in bars])
        if risk is None:
            excluded["missing_history"] += 1
            continue
        for levels in (snap.bids, snap.asks):
            for lots in LOTS:
                y = concession(levels, lots)
                if y is None:
                    incomplete[lots] += 1
                    continue
                adv, sigma = risk
                x = 10000 * sigma * math.sqrt(levels[0][0] * 1000 * lots / adv)
                samples.append((code, lots, x, y))
    return dict(through=through.isoformat(), session=session.isoformat(), roster=len(codes),
                excluded=excluded, incomplete=incomplete, **evaluate(samples))


def capture(folder, through):
    """Optional local capture of public MIS responses. A single dated session per directory."""
    if board.offline():
        raise ValueError("Offline workspace")
    items = board.session(through.isoformat())["items"]
    codes = sorted(c for c, v in items.items() if v["board"] == "TSE" and v["kind"] == "STOCK")
    folder.mkdir(exist_ok=False)
    for start in range(0, len(codes), 60):
        if start:
            time.sleep(6)
        channels = "%7C".join("tse_" + c + ".tw" for c in codes[start:start+60])
        doc = board.download(MIS + channels + "&json=1&delay=0", timeout=18)
        (folder / str(start)).write_text(json.dumps(doc), encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("market", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--through", type=date.fromisoformat, required=True)
    p.add_argument("--session", type=date.fromisoformat, required=True)
    p.add_argument("--capture", action="store_true")
    args = p.parse_args()
    os.environ["QUANTOS_MARKET_DIR"] = str(args.market)
    if args.capture:
        capture(args.folder, args.through)
    print(json.dumps(audit(args.folder, args.through, args.session), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

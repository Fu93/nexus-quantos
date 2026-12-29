"""Compare a post-close TWSE MIS snapshot with a local TWSE/TPEx daily pair."""
from __future__ import annotations

import argparse
import csv
import time
from collections import Counter, defaultdict
from datetime import date, time as clock
from pathlib import Path

from core import taiwan_board as board
from core.market_time import market_now
from core.taiwan_sales import _day, mis_match, no_regular_match
from core.taiwan_tape import MIS, VENUES


def observations(items, day, docs, now):
    if _day(now) != day or (day == now.date() and now.time() < clock(13, 34)):
        raise ValueError("Run after the close and before the next opening.")
    grouped = defaultdict(list)
    for doc in docs:
        if doc.get("rtcode") != "0000":
            raise ValueError("MIS_UNAVAILABLE")
        for row in doc["msgArray"]:
            grouped[row["c"]].append(row)
    for code, item in sorted(items.items()):
        venue = item["board"]
        rows = grouped[code]
        result = dict(symbol=code, venue=venue, session=day.isoformat(), source="TWSE MIS",
                      time=None, price=None, match_lots=None, cumulative_lots=None,
                      daily_close=item["price"], daily_shares=item["volume"], status="unverified")
        if len(rows) == 1:
            row = rows[0]
            trade = mis_match(dict(rtcode="0000", msgArray=rows), code, venue, now)
            if trade:
                volume = int(row["v"])
                ok = trade["price"] == item["price"] and 1000 * volume <= item["volume"]
                result.update(time=trade["time"], price=trade["price"], match_lots=trade["lots"],
                              cumulative_lots=volume, status="close_matched" if ok else "different")
            elif item["price"] is None and no_regular_match(dict(rtcode="0000", msgArray=rows), code, venue, day):
                result.update(cumulative_lots=0, status="no_regular_match")
        yield result


def batches(items):
    codes = list(items)
    for start in range(0, len(codes), 80):
        if start:
            time.sleep(6)
        channels = [VENUES[items[c]["board"]] + "_" + c + ".tw" for c in codes[start:start + 80]]
        yield board.download(MIS + "%7C".join(channels) + "&json=1&delay=0", timeout=16)


def audit(items, day, docs, output):
    rows = list(observations(items, day, docs, market_now()))
    if not rows or _day(market_now()) != day:
        raise ValueError("Empty roster or session changed")
    with output.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return Counter(row["status"] for row in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=date.fromisoformat)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    items = board.session(args.through.isoformat())["items"]
    counts = audit(items, args.through, batches(items), args.output)
    print(dict(counts))
    if counts["unverified"] or counts["different"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

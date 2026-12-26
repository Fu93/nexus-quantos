"""Fetch the public inputs for docs/VALIDATION_PROTOCOL.md, once per symbol.

The download is explicit, slow, resumable and independent of the demo or any
trading account. Do not ship provider responses with the application.
"""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time

import requests


MI_INDEX = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
FINMIND = "https://api.finmindtrade.com/api/v4/data"
START, END = "2014-01-01", "2025-11-28"
YEARS = range(2015, 2026)
SIZE = 100


def roster(body: dict, day: str, size: int = SIZE) -> dict[str, float]:
    """Rank the point-in-time TWSE table. Return close prices in rank order."""
    stamp = day.replace("-", "")
    if (body.get("stat") != "OK" or body.get("date") != stamp
            or body.get("params", {}).get("type") != "ALLBUT0999"):
        raise ValueError(f"Wrong TWSE snapshot for {day}")
    tables = [t for t in body["tables"] if "每日收盤行情" in t.get("title", "")]
    if len(tables) != 1:
        raise ValueError(f"Missing or ambiguous TWSE quotes for {day}")
    table = tables[0]
    columns = [table["fields"].index(key) for key in ("證券代號", "成交金額", "收盤價")]
    ranked = {}
    for row in table["data"]:
        symbol, value, close = (row[i].strip().replace(",", "") for i in columns)
        if not re.fullmatch(r"[1-9][0-9]{3}", symbol) or value in ("", "--") or int(value) <= 0:
            continue
        if close in ("", "--") or float(close) <= 0:
            continue
        if symbol in ranked or not (float(close) < float("inf")):
            raise ValueError(f"Invalid TWSE row for {symbol} on {day}")
        ranked[symbol] = (int(value), float(close))
    if len(ranked) < size:
        raise ValueError(f"Only {len(ranked)} eligible stocks on {day}")
    members = sorted(ranked, key=lambda k: (-ranked[k][0], k))[:size]
    return {k: ranked[k][1] for k in members}


def price_rows(body: dict, symbol: str) -> list[dict]:
    """Provider returns unadjusted exchange prices. Reject partial API errors."""
    rows = body.get("data")
    if body.get("status") != 200 or not isinstance(rows, list) or not rows:
        raise ValueError(f"Missing FinMind data for {symbol}")
    prior = ""
    for row in rows:
        day = row["date"]
        if (row["stock_id"] != symbol or date.fromisoformat(day).isoformat() != day
                or day < START or day <= prior or day > "2025-12-01"):
            raise ValueError(f"Unexpected or unordered quotes for {symbol} on {day}")
        prior = day
    clipped = [r for r in rows if r["date"] <= END]
    if not clipped:
        raise ValueError(f"No in-sample data for {symbol}")
    return clipped


def ranking_days(index: list[dict]) -> dict[int, str]:
    sessions = [row["date"] for row in index]
    if sessions[-1] != END:
        raise ValueError("Incomplete TAIEX series")
    result = {}
    for year in YEARS:
        prior = [day for day in sessions if day.startswith(str(year - 1))]
        if len(prior) < 220 or prior[-1] < f"{year - 1}-12-26":
            raise ValueError(f"Incomplete TAIEX history for {year - 1}")
        result[year] = prior[-1]
    return result


class PublicCache:
    """Offline unless explicitly fetching. Respect throttling and stop on errors."""

    def __init__(self, folder: Path, *, fetch: bool = False):
        self.folder = folder
        self.fetch = fetch
        self._next = 0.0

    def _read(self, name: str, url: str, params: dict, parse):
        path = self.folder / name
        if path.is_file():
            return parse(json.loads(path.read_bytes()))
        if not self.fetch:
            raise FileNotFoundError(f"Missing {name}. Run python -m scripts.holdout_sources first.")
        self.folder.mkdir(parents=True, exist_ok=True)
        time.sleep(max(0, self._next - time.monotonic()))
        response = requests.get(
            url, params=params, timeout=(8, 60), allow_redirects=False,
            headers={"User-Agent": "Nexus-QuantOS/2.2 historical research (github.com/Fu93/nexus-quantos)"},
        )
        self._next = time.monotonic() + (15 if url == FINMIND else 5)
        response.raise_for_status()
        result = parse(response.json())
        # Commit only after checking the API payload, including HTTP 200 errors.
        # Use an independent staging path so a previously interrupted download
        # cannot block the next run or be mistaken for a complete symbol.
        with TemporaryDirectory(dir=self.folder) as folder:
            part = Path(folder) / name
            part.write_bytes(response.content)
            part.replace(path)
        return result

    def quotes(self, symbol: str) -> list[dict]:
        if symbol != "TAIEX" and not re.fullmatch(r"[1-9][0-9]{3}", symbol):
            raise ValueError("Unsupported symbol")
        params = {"dataset": "TaiwanStockPrice", "data_id": symbol,
                  "start_date": START, "end_date": "2025-12-01"}
        return self._read(f"{symbol}.json", FINMIND, params, lambda data: price_rows(data, symbol))

    def universes(self) -> dict[int, dict[str, float]]:
        result = {}
        for year, day in ranking_days(self.quotes("TAIEX")).items():
            params = {"date": day.replace("-", ""), "type": "ALLBUT0999", "response": "json"}
            result[year] = self._read(f"twse-{day}.json", MI_INDEX, params,
                                      lambda data, day=day: roster(data, day))
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Private directory for cached provider JSON")
    args = parser.parse_args()
    cache = PublicCache(args.folder, fetch=True)
    members = cache.universes()
    symbols = sorted(set().union(*members.values()))
    print(f"{len(members)} annual rosters, {len(symbols)} distinct stocks", flush=True)
    for i, symbol in enumerate(symbols, start=1):
        rows = cache.quotes(symbol)
        print(f"{i}/{len(symbols)} {symbol} {len(rows)} daily observations", flush=True)


if __name__ == "__main__":
    main()

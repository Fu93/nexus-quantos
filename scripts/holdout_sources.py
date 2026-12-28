"""Fetch the public inputs for docs/VALIDATION_PROTOCOL.md, once per symbol.

The download is explicit, slow, resumable and independent of the demo or any
trading account. Do not ship provider responses with the application.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

MI_INDEX = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TWT49U = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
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


def distribution_dates(year: int) -> tuple[str, str]:
    """Use calendar years with the final query capped at the last test close."""
    if type(year) is not int or year not in YEARS:
        raise ValueError("Outside the historical study")
    return f"{year}0101", min(f"{year}1231", END.replace("-", ""))


def distribution_rows(body: dict, year: int) -> list[dict]:
    """Separate cash-only events from rights. Never infer a payment from a price gap."""
    start, end = distribution_dates(year)
    columns = ["資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價", "權值+息值", "權/息"]
    if not isinstance(body, dict):
        raise TypeError("TWSE distribution response must be a JSON object")
    rows, fields = body.get("data"), body.get("fields")
    if (body.get("stat") != "OK" or body.get("strDate") != start or body.get("endDate") != end
            or not isinstance(fields, list) or fields[:7] != columns or not isinstance(rows, list) or not rows):
        raise ValueError(f"Invalid TWSE distribution table for {year}")
    kinds = {"息": "cash", "權": "rights", "權息": "mixed"}
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, list) or len(row) != len(fields) or not all(isinstance(x, str) for x in row[:7]):
            raise ValueError("Malformed TWSE distribution row")
        stamp, symbol, _, prior, reference, value, kind = row[:7]
        match = re.fullmatch(r"([0-9]{3})年([0-9]{2})月([0-9]{2})日", stamp)
        if not match or kind not in kinds or not re.fullmatch("[A-Za-z0-9]+", symbol):
            raise ValueError("Unknown TWSE ex-date, symbol or distribution type")
        roc, month, day = map(int, match.groups())
        event = date(roc + 1911, month, day)
        if event.year != year or event.isoformat() > END or (event, symbol) in seen:
            raise ValueError(f"Duplicate or out-of-range distribution for {symbol} on {event}")
        seen.add((event, symbol))
        if not re.fullmatch("[1-9][0-9]{3}", symbol):
            continue  # Same common-stock universe as the turnover ranking.
        if not all(re.fullmatch(r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,6})?", x)
                   for x in (prior, reference, value)):
            raise ValueError(f"Missing distribution amount for {symbol} on {event}")
        p, ref, delta = (Decimal(x.replace(",", "")) for x in (prior, reference, value))
        # The reference is displayed to two decimals. A subscription can have a negative rights value.
        if (min(p, ref) <= 0 or abs(p - ref - delta) > Decimal("0.01")
                or (kind == "息" and not 0 < delta < p)):
            raise ValueError(f"Inconsistent distribution for {symbol} on {event}")
        result.append({"symbol": symbol, "ex_date": event.isoformat(), "kind": kinds[kind],
                       "cash_per_share_twd": f"{delta:.6f}" if kind == "息" else ""})
    if not result:
        raise ValueError(f"No ordinary-share distributions for {year}")
    return sorted(result, key=lambda r: (r["ex_date"], r["symbol"]))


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
            if url == TWT49U:
                raise FileNotFoundError(f"Missing {name}. Use scripts.audit_distributions --cache DIR --fetch.")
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

    def distributions(self, year: int) -> list[dict]:
        start, end = distribution_dates(year)
        params = {"startDate": start, "endDate": end, "response": "json"}
        return self._read(f"TWT49U-{year}.json", TWT49U, params, lambda data: distribution_rows(data, year))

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

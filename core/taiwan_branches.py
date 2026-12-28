"""Dated market-wide branch reports. Public board lots and file-based shares stay separate."""

from __future__ import annotations

import sqlite3
import time
from collections import defaultdict
from datetime import date
from itertools import groupby
from pathlib import Path

from core import taiwan_branch_archive
from core.broker_branch_pipeline import (
    BrokerBranchPipeline,
    RankingNotPublished,
    RankingRateLimit,
    _accepted,
    _disclosures,
    _ranking,
)
from core.db_helper import db_session
from core.exchange_quotes import quote_day
from core.institutional_flows import clean_symbol
from core.paths import DATA_DIR
from core.taiwan_board import BAD_REPORT, dates, frozen, offline, root, session
from core.taiwan_history import esb_day
from core.trading_calendar import is_trading_day


def _sessions(day, limit):
    if (
        frozen()
        or type(limit) is not int
        or not 1 <= limit <= 250
        or date.fromisoformat(day).isoformat() != day
        or day > quote_day()
        or not is_trading_day(date.fromisoformat(day))
    ):
        raise ValueError("INVALID_BRANCH_RANGE")
    sessions = list(dates(day, limit))
    if len(sessions) != limit:
        raise ValueError("BRANCH_CALENDAR_MISSING")
    return sessions


def _verified_day(db, day):
    """Only matching row counts and totals can prove the depth of a short list."""
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    info = {}
    if "broker_branch_publications" in tables:
        info = {
            c: {day: tuple(depth)}
            for c, *depth in db.execute(
                "SELECT code,buyers,sellers,bought,sold FROM broker_branch_publications WHERE trade_date=?",
                (day,),
            )
        }
    if "broker_branch_daily" not in tables:
        return {}
    rows = db.execute(
        """
        SELECT code,direction,rank,broker_id,broker_name,buy_lots,sell_lots,net_lots,ratio_pct
        FROM broker_branch_daily WHERE trade_date=? ORDER BY code,direction,rank
    """,
        (day,),
    )
    valid = {}
    for code, group in groupby(rows, key=lambda row: row[0]):
        try:
            report = _ranking(
                code, day, [row[1:] for row in group], published=code in info
            )
            if _accepted(report, info.get(code, {})):
                valid[code] = len(report.top_buyers) + len(report.top_sellers)
        except (TypeError, ValueError, OverflowError):
            continue
    return valid


def _read_day(path, day, *, shares_needed=True):
    if not path.is_file() or path.is_symlink():
        return {}, set()
    with db_session(path, readonly=True) as db:
        valid = _verified_day(db, day)
        for report in _disclosures(db, day):
            valid.setdefault(report.code, 0)
        shares = set()
        if (
            shares_needed
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='branch_share_publications'"
            ).fetchone()
        ):
            shares = {
                r[0]
                for r in db.execute(
                    """SELECT code FROM branch_shares JOIN branch_share_publications USING(trade_date,code,venue)
                    WHERE trade_date=? GROUP BY code,venue
                    HAVING SUM(bought)=volume AND SUM(sold)=volume AND COUNT(*)=depth
                    AND volume>0 AND MIN(bought)>=0 AND MIN(sold)>=0""",
                    (day,),
                )
            }
        return valid, shares


def coverage(day, limit=5, *, db_path=None):
    if frozen():
        return []
    path = Path(db_path or DATA_DIR / "market_data.db")
    result = []
    for stamp in dates(day, limit):
        try:
            ranks, shares = _read_day(path, stamp)
        except (OSError, sqlite3.Error):
            continue
        try:
            regular = session(stamp)["items"]
        except BAD_REPORT:
            regular = None
        try:
            emerging = esb_day(stamp)
        except BAD_REPORT:
            emerging = None
        archived = taiwan_branch_archive.covered(stamp, regular)
        venues = {}
        for name in ("TSE", "OTC", "ESB"):
            items = emerging if name == "ESB" else regular
            if items is None:
                continue
            codes = {c for c, row in items.items() if row["board"] == name}
            priced = {c for c in codes if items[c].get("price") is not None}
            matched = codes & ranks.keys() if name != "ESB" else set()
            venues[name] = {
                "listed": len(codes),
                "priced": len(priced),
                "ranked": sum(bool(ranks[c]) for c in matched),
                "disclosed": sum(ranks[c] == 0 for c in matched),
                "full": sum(ranks[c] == 30 for c in matched),
                "shares": len(shares & codes),
                "covered": len(priced & (matched | shares)),
                "archived": len((priced & archived) - matched - shares)
                if name != "ESB"
                else 0,
            }
        result.append({"day": stamp, "venues": venues})
    return result


ESB_DAILY = "https://www.tpex.org.tw/www/zh-tw/emerging/dailyDl?name=EMdss004."
DIRECTORY = (
    "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanSecuritiesTraderInfo"
)


def _directory(day):
    from core.taiwan_board import download

    labels = {}
    for row in download(DIRECTORY)["data"]:
        branch, name = row["securities_trader_id"], row["securities_trader"]
        if (
            isinstance(branch, str)
            and isinstance(name, str)
            and 0 < len(name.strip()) <= 100
            and date.fromisoformat(row["date"]) <= date.fromisoformat(day)
        ):
            labels[branch] = name.strip()
    return labels


def parse_esb_shares(raw, day, instruments, labels):
    """TPEx DSS004 on-system trades only. DES010 independently supplies both daily totals."""
    import csv
    import io
    import re

    def quantity(value):
        if value == "-":
            return 0
        if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)", value):
            raise ValueError("INVALID_ESB_QUANTITY")
        return int(value.replace(",", ""))

    dt = date.fromisoformat(day)
    lines = csv.reader(io.StringIO(raw.decode("cp950")), strict=True)
    header = [
        ["TITLE", "買賣日報表"],
        ["DATADATE", f"日期:{dt.year - 1911}年{dt:%m月%d日}"],
        ["SUBTITLE", "興櫃股票電腦議價點選系統交易"],
        ["ALIGN", "C", "L", "C", "R", "R", "R"],
        [
            "HEADER",
            "證券代號",
            "證券名稱",
            "證券商代號",
            "成交價",
            "買進股數",
            "賣出股數",
        ],
    ]
    data = defaultdict(dict)
    seen = set()
    try:
        if any(next(lines, None) != row for row in header):
            raise ValueError("WRONG_ESB_REPORT")
        for line in lines:
            if line == ["SUBTITLE", "興櫃股票系統外議價交易"]:
                break
            kind, code, name, branch, price, buy, sell = (v.strip() for v in line)
            row = instruments.get(code)
            if (
                kind != "BODY"
                or not row
                or name != row["name"]
                or not re.fullmatch(r"[a-zA-Z0-9]{4}", branch)
                or (code, branch, price) in seen
            ):
                raise ValueError("BAD_ESB_BRANCH")
            seen.add((code, branch, price))
            if price == "-":
                if not branch.endswith("T"):
                    raise ValueError("MISSING_ESB_PRICE")
            elif (
                not re.fullmatch(r"\d+(?:\.\d+)?", price)
                or not row["low"] <= float(price) <= row["high"]
            ):
                raise ValueError("INVALID_ESB_PRICE")
            label = (labels[branch] + " · " if branch in labels else "") + branch
            values = data[code].setdefault(branch, [label, 0, 0])
            bought, sold = quantity(buy), quantity(sell)
            if not bought + sold:
                raise ValueError("EMPTY_ESB_TRADE")
            values[1] += bought
            values[2] += sold
        else:
            raise ValueError("TRUNCATED_ESB_REPORT")
    except csv.Error as exc:
        raise ValueError("INVALID_ESB_CSV") from exc
    expected = {c for c, row in instruments.items() if row.get("volume")}
    if data.keys() != expected or any(
        sum(v[i] for v in group.values()) != instruments[c]["volume"]
        for c, group in data.items()
        for i in (1, 2)
    ):
        raise ValueError("ESB_BRANCH_VOLUME_MISMATCH")
    return data


ESB_TABLE = "https://www.tpex.org.tw/www/zh-tw/emerging/dss004?date={}&response=json"


def _esb_table(raw, day):
    """Normalize the TPEx JSON edition for the same per-branch and volume checks."""
    import csv
    import io
    import json

    doc = json.loads(raw)
    dt = date.fromisoformat(day)
    header = ["證券代號", "證券名稱", "證券商代號", "成交價", "買進股數", "賣出股數"]
    first, second = doc["tables"]
    if (
        doc["stat"] != "ok"
        or doc["date"] != dt.strftime("%Y%m%d")
        or first["title"] != "日統計"
        or first["title2"] != "買賣日報表"
        or first["subtitle"] != "興櫃股票電腦議價點選系統交易"
        or second["subtitle"] != "興櫃股票系統外議價交易"
        or any(
            table["date"] != f"{dt.year - 1911}/{dt:%m/%d}"
            or table["fields"] != header
            or not isinstance(table["data"], list)
            or len(table["data"]) != table["totalCount"]
            for table in (first, second)
        )
    ):
        raise ValueError("WRONG_ESB_REPORT")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(
        [
            ["TITLE", first["title2"]],
            ["DATADATE", f"日期:{dt.year - 1911}年{dt:%m月%d日}"],
            ["SUBTITLE", first["subtitle"]],
            ["ALIGN", "C", "L", "C", "R", "R", "R"],
            ["HEADER", *header],
        ]
    )
    for row in first["data"]:
        if (
            not isinstance(row, list)
            or len(row) != 6
            or not all(isinstance(v, str) for v in row)
        ):
            raise ValueError("BAD_ESB_BRANCH")
        writer.writerow(["BODY", *row])
    writer.writerow(["SUBTITLE", second["subtitle"]])
    return buf.getvalue().encode("cp950")


def _fetch_esb(day, *, table=False):
    import requests

    if offline():
        raise ValueError("OFFLINE")
    url = (
        ESB_TABLE.format(day.replace("-", "/"))
        if table
        else ESB_DAILY + day.replace("-", "") + "-C.csv"
    )
    with requests.get(
        url, timeout=(8, 60), stream=True, allow_redirects=False
    ) as response:
        if response.status_code in (403, 429):
            raise RankingRateLimit("BRANCH_RATE_LIMIT")
        if 500 <= response.status_code < 600:
            raise OSError("TEMPORARY_ESB_ERROR")
        if response.status_code != 200:
            raise ValueError("ESB_REPORT_UNAVAILABLE")
        raw = bytearray()
        for chunk in response.iter_content(65536):
            raw.extend(chunk)
            if len(raw) > 32 * 1024**2:
                raise ValueError("ESB_REPORT_TOO_LARGE")
        return _esb_table(raw, day) if table else raw


def sync_market(
    day,
    limit,
    *,
    symbols=None,
    emerging_only=False,
    gaps_only=False,
    progress=None,
    stop=None,
    db_path=None,
):
    """Resume newest-first, using each day's own TWSE and TPEx roster."""
    days = _sessions(day, limit)
    if offline():
        raise ValueError("OFFLINE")
    chosen = {clean_symbol(s) for s in symbols} if symbols is not None else None
    if chosen == set():
        raise ValueError("EMPTY_SELECTION")
    directory = root()
    archive = BrokerBranchPipeline(db_path)
    path = Path(archive.db_path)
    state = {
        "done": 0,
        "total": 0,
        "saved": 0,
        "reused": 0,
        "failed": 0,
        "noPrice": 0,
        "notListed": 0,
        "retries": 0,
        "archived": 0,
        "missingDays": 0,
        "days": limit,
    }
    found = set()
    labels = None
    next_start = 0.0

    def check():
        if offline() or root() != directory or (stop and stop.is_set()):
            raise InterruptedError("STOPPED")

    def notify(label):
        if progress:
            progress({**state, "current": label})

    def wait():
        nonlocal next_start
        delay = max(0, next_start - time.monotonic())
        if stop is not None:
            stop.wait(delay)
        else:
            time.sleep(delay)
        check()
        next_start = time.monotonic() + 2.5

    for index, stamp in enumerate(days, 1):
        check()
        state["dayNumber"] = index
        notify(stamp)
        entries = {}
        if not emerging_only:
            try:
                try:
                    entries = session(stamp)["items"]
                except BAD_REPORT:
                    wait()
                    entries = session(stamp, fetch=True)["items"]
            except InterruptedError:
                raise
            except BAD_REPORT:
                state["missingDays"] += 1
                state["failed"] += 1
        previous, shares = _read_day(
            path,
            stamp,
            shares_needed=gaps_only or not chosen or bool(chosen - entries.keys()),
        )
        selected = set(entries) if chosen is None else set(chosen)
        if chosen is None or chosen - entries.keys():
            try:
                try:
                    emerging = esb_day(stamp)
                except BAD_REPORT:
                    wait()
                    emerging = esb_day(stamp, fetch=True)
                relevant = emerging.keys() - entries.keys()
                if chosen is not None:
                    relevant &= chosen
                    selected -= relevant
                    found.update(relevant)
                priced = {c for c in relevant if emerging[c].get("volume")}
                pending = priced - shares
                state["total"] += len(relevant)
                state["noPrice"] += len(relevant) - len(priced)
                state["reused"] += len(priced) - len(pending)
                state["done"] += len(relevant) - len(pending)
                if pending:
                    notify(stamp + " · ESB")
                    for attempt in range(3):
                        wait()
                        try:
                            raw = _fetch_esb(stamp, table=attempt == 1)
                            break
                        except (RankingRateLimit, InterruptedError):
                            raise
                        except OSError:
                            if attempt == 2:
                                raise
                            state["retries"] += 1
                            next_start = time.monotonic() + 5 * (2**attempt)
                            notify(stamp + " · ESB")
                    if labels is None:
                        try:
                            labels = _directory(days[-1])
                        except BAD_REPORT:
                            labels = {}
                    data = parse_esb_shares(raw, stamp, emerging, labels)
                    check()
                    _store_shares(
                        stamp, emerging, {c: data[c] for c in pending}, set(), path
                    )
                    state["saved"] += len(pending)
                    state["done"] += len(pending)
            except RankingRateLimit:
                state["rateLimited"] = True
                state["failed"] += 1
                return state
            except InterruptedError:
                raise
            except BAD_REPORT:
                state["missingDays"] += 1
                state["failed"] += max(1, state["total"] - state["done"])
                state["done"] = state["total"]
        archived = taiwan_branch_archive.covered(stamp, entries) if gaps_only else set()
        roster = sorted(
            selected & entries.keys(), key=lambda c: (-entries[c]["amount"], c)
        )
        state["total"] += len(selected)
        absent = len(selected) - len(roster)
        state["notListed"] += absent
        found.update(roster)
        state["done"] += absent
        failures = 0
        for code in roster:
            check()
            if code in previous or (gaps_only and code in shares):
                state["reused"] += 1
            elif code in archived:
                state["archived"] += 1
            elif entries[code]["price"] is None:
                state["noPrice"] += 1
            else:
                wait()
                notify(stamp + " · " + code)
                try:
                    archive.sync_ranking(code, stamp)
                except RankingRateLimit:
                    state["rateLimited"] = True
                    state["failed"] += 1
                    return state
                except RankingNotPublished:
                    state["failed"] += 1
                    failures = 0
                except ValueError:
                    state["failed"] += 1
                    failures += 1
                else:
                    state["saved"] += 1
                    failures = 0
            state["done"] += 1
            if failures >= 8:
                # Avoid repeatedly hitting an unavailable publisher.
                state["paused"] = True
                return state
        notify(stamp)
    if chosen:
        state["failed"] += len(chosen - found)
    return state


def _signed_download(day, output):
    """An explicit CLI request only. A signed object never receives the FinMind token."""
    import os
    from urllib.parse import urlsplit

    import requests

    token = os.environ.get("QUANTOS_FINMIND_TOKEN", "").strip()
    if not token or offline():
        raise ValueError("FINMIND_AUTH_REQUIRED")
    url = "https://api.finmindtrade.com/api/v4/storage_objects"
    params = {"date": day, "dataset": "TaiwanStockTradingDailyReport"}
    headers = {"Authorization": f"Bearer {token}"}
    for hop in range(2):
        with requests.get(
            url,
            params=params,
            headers=headers,
            timeout=(7, 45),
            allow_redirects=False,
            stream=True,
        ) as response:
            if not hop and response.status_code in (301, 302, 303, 307, 308):
                url = response.headers["Location"]
                destination = urlsplit(url)
                host = destination.hostname or ""
                if (
                    destination.scheme != "https"
                    or destination.username
                    or destination.password
                    or destination.port not in (None, 443)
                    or not host.endswith(
                        (
                            ".finmindtrade.com",
                            ".amazonaws.com",
                            ".r2.cloudflarestorage.com",
                            ".storage.googleapis.com",
                        )
                    )
                ):
                    raise ValueError("UNTRUSTED_STORAGE")
                headers, params = {}, {}
                continue
            if response.status_code != 200:
                raise ValueError("FINMIND_REPORT_UNAVAILABLE")
            for chunk in response.iter_content(65536):
                if output.tell() + len(chunk) > 256 * 1024**2:
                    raise ValueError("PARQUET_TOO_LARGE")
                output.write(chunk)
            output.seek(0)
            if output.read(4) != b"PAR1":
                raise ValueError("NOT_PARQUET")
            output.seek(0)
            return


def _share_totals(stream, day, instruments):
    """Aggregate the documented TaiwanStockTradingDailyReport price buckets in shares."""
    import math
    import re

    from pyarrow import parquet

    names = [
        "date",
        "stock_id",
        "securities_trader_id",
        "securities_trader",
        "buy",
        "sell",
        "price",
    ]
    file = parquet.ParquetFile(stream)
    if not 0 < file.metadata.num_rows <= 15_000_000 or any(
        file.schema_arrow.names.count(key) != 1 for key in names
    ):
        raise ValueError("INVALID_PARQUET")
    result = defaultdict(dict)
    invalid = set()
    for chunk in file.iter_batches(batch_size=32768, columns=names):
        values = chunk.to_pydict()
        for stamp, code, branch, name, buy, sell, price in zip(
            *(values[key] for key in names), strict=True
        ):
            if str(stamp) != day:
                raise ValueError("WRONG_BRANCH_DATE")
            if code not in instruments or code in invalid:
                continue
            row = instruments[code]
            if (
                not isinstance(branch, str)
                or not re.fullmatch("[a-zA-Z0-9]{1,20}", branch)
                or not isinstance(name, str)
                or not name.strip()
                or len(name) > 120
                or not all(type(n) is int and 0 <= n <= 10**12 for n in (buy, sell))
                or not buy + sell
                or type(price) not in (int, float)
                or not math.isfinite(price)
                or not 0 <= price < 1e9
                or (not price and not (row["board"] == "ESB" and branch.endswith("T")))
            ):
                invalid.add(code)
                continue
            bucket = result[code].setdefault(branch, [name.strip(), 0, 0])
            if bucket[0] != name.strip():
                invalid.add(code)
            bucket[1] += buy
            bucket[2] += sell
    for code, traders in result.items():
        volume = instruments[code].get("volume")
        if not volume or any(
            sum(x[i] for x in traders.values()) != volume for i in (1, 2)
        ):
            invalid.add(code)
    return {c: group for c, group in result.items() if c not in invalid}, invalid


def import_shares(day, filename=None, *, db_path=None):
    """Validate against the same day's local reports. Never replace good rows on rejection."""
    from tempfile import TemporaryFile

    _sessions(day, 1)
    regular = session(day)["items"]
    emerging = esb_day(day)
    if regular.keys() & emerging.keys():
        raise ValueError("VENUE_CONFLICT")
    instruments = {**regular, **emerging}
    if filename is not None:
        source = Path(filename)
        if (
            source.is_symlink()
            or not source.is_file()
            or source.stat().st_size > 256 * 1024**2
        ):
            raise ValueError("INVALID_BRANCH_FILE")
        with source.open("rb") as stream:
            data, rejected = _share_totals(stream, day, instruments)
    else:
        with TemporaryFile() as stream:
            _signed_download(day, stream)
            data, rejected = _share_totals(stream, day, instruments)
    if not data:
        raise ValueError("NO_MATCHING_SHARE_TOTALS")
    return _store_shares(day, instruments, data, rejected, db_path)


def _store_shares(day, instruments, data, rejected, db_path):
    path = Path(db_path or DATA_DIR / "market_data.db")
    path.parent.mkdir(exist_ok=True, parents=True)
    with db_session(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS branch_shares (
            trade_date TEXT, code TEXT, venue TEXT, branch TEXT, name TEXT, bought INTEGER, sold INTEGER,
            PRIMARY KEY (trade_date,code,branch))""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_share_history ON branch_shares(code,trade_date DESC)"
        )
        db.execute("""CREATE TABLE IF NOT EXISTS branch_share_publications (
            trade_date TEXT, code TEXT, venue TEXT, volume INTEGER, depth INTEGER,
            PRIMARY KEY(trade_date,code))""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_share_reports ON branch_share_publications(code,trade_date DESC)"
        )
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            "INSERT OR REPLACE INTO branch_share_publications VALUES (?,?,?,?,?)",
            [
                (
                    day,
                    c,
                    instruments[c]["board"],
                    instruments[c]["volume"],
                    len(data[c]),
                )
                for c in data
            ],
        )
        db.executemany(
            "DELETE FROM branch_shares WHERE trade_date=? AND code=?",
            [(day, c) for c in data],
        )
        db.executemany(
            "INSERT INTO branch_shares VALUES (?,?,?,?,?,?,?)",
            (
                (day, c, instruments[c]["board"], branch, *values)
                for c, traders in data.items()
                for branch, values in traders.items()
            ),
        )
    return {
        "day": day,
        "saved": len(data),
        "rejected": len(rejected),
        "rows": sum(len(v) for v in data.values()),
        "absent": sum(
            1
            for c, row in instruments.items()
            if row.get("volume") and c not in data and c not in rejected
        ),
    }


def share_history(symbol, venue, through, *, db_path=None, limit=20):
    if type(limit) is not int or not 1 <= limit <= 250:
        raise ValueError("INVALID_BRANCH_RANGE")
    path = Path(db_path or DATA_DIR / "market_data.db")
    if frozen() or not path.is_file() or path.is_symlink():
        return []
    code = clean_symbol(symbol)
    cutoff = min(through, quote_day())
    output = []
    try:
        with db_session(path, readonly=True) as db:
            rows = db.execute(
                """
                SELECT trade_date,name,bought,sold,volume,depth FROM branch_shares
                JOIN branch_share_publications USING(trade_date,code,venue)
                WHERE code=? AND venue=? AND trade_date<=? ORDER BY trade_date DESC,branch
            """,
                (code, venue, cutoff),
            )
            for day, group in groupby(rows, key=lambda r: r[0]):
                entries = list(group)
                volume, depth = entries[0][-2:]
                if (
                    depth != len(entries)
                    or volume <= 0
                    or any(
                        min(row[i] for row in entries) < 0
                        or sum(row[i] for row in entries) != volume
                        for i in (2, 3)
                    )
                ):
                    continue
                data = [(name, buy - sell) for _, name, buy, sell, _, _ in entries]
                data.sort(key=lambda point: point[1], reverse=True)
                output.append(
                    {
                        "date": day,
                        "count": len(data),
                        "buyers": [v for v in data if v[1] > 0][:15],
                        "sellers": [v for v in reversed(data) if v[1] < 0][:15],
                    }
                )
                if len(output) == limit:
                    break
    except (OSError, sqlite3.Error, TypeError):
        return []
    return output

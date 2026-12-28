#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TDCC weekly custody bands, in reported shares, people and percentage points."""
from __future__ import annotations

import csv
from datetime import date, timedelta
from decimal import Decimal
import io
import math
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from typing import Any, Optional
import urllib.request

from core.db_helper import db_session
from core.market_time import market_now
from core.paths import DATA_DIR, FROZEN_DEMO
from core.revenue_history import report_date
from core.signal_lifecycle import SignalLifecycleEngine
from core.trading_calendar import previous_trading_day

BASE_DIR = str(DATA_DIR.parent)
DB_PATH = str(DATA_DIR / "institutional.db")
CACHE_DIR = str(DATA_DIR / "tdcc_cache")
URLS = (
    "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5",
    "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5",
)
_HEADER = ["資料日期", "證券代號", "持股分級", "人數", "股數", "占集保庫存數比例%"]
_UPPER = (0, 999, 5000, 10000, 15000, 20000, 30000, 40000, 50000, 100000, 200000,
          400000, 600000, 800000, 1000000)
_MAX_BYTES = 32 * 1024 * 1024


class TDCCDataError(ValueError):
    """The distribution cannot be validated against its date, bands or totals."""


def _closed():
    return date.fromisoformat(SignalLifecycleEngine.last_closed_session(market_now()))


def _week_end(day):
    return previous_trading_day(day + timedelta(days=7 - day.weekday()))


def _symbol(value):
    match = re.fullmatch(r"([A-Z0-9]{2,8})(?:\.TWO?)?", str(value or "").strip().upper())
    if not match:
        raise TDCCDataError("Invalid custody code")
    return match.group(1)


def _count(raw):
    if not re.fullmatch(r"(?:[0-9]{1,16}|[0-9]{1,3}(?:,[0-9]{3}){1,4})", raw):
        raise TDCCDataError("Missing or invalid custody count")
    return int(raw.replace(",", ""))


def _reconcile(code, tiers):
    if set(tiers) != set(range(1, 18)):
        raise TDCCDataError(f"Missing TDCC rows for {code}")
    people, shares, pct = tiers[17]
    # Tier 16 is a difference adjustment, outside the fifteen holder bands.
    if (not people or not shares or pct != 10000
            or sum(tiers[i][0] for i in range(1, 16)) != people
            or sum(tiers[i][1] for i in range(1, 16)) - tiers[16][1] != shares):
        raise TDCCDataError(f"Custody totals do not reconcile for {code}")
    for band, (holders, amount, bp) in tiers.items():
        if amount * 10000 // shares != bp:
            raise TDCCDataError(f"Custody percentage mismatch for {code} band {band}")
        if band <= 15 and (bool(holders) != bool(amount) or amount < (_UPPER[band-1] + 1) * holders
                          or (band < 15 and amount > _UPPER[band] * holders)):
            raise TDCCDataError(f"Shares outside the reported band for {code}")


def _parse(payload):
    if not payload or len(payload) > _MAX_BYTES:
        raise TDCCDataError("Empty or oversized TDCC report")
    reader = csv.reader(io.StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    if next(reader, []) != _HEADER:
        raise TDCCDataError("Unexpected TDCC CSV columns")
    stamp, securities = None, {}
    for line in reader:
        if len(line) != 6:
            raise TDCCDataError(f"Invalid TDCC row {reader.line_num}")
        day, code, tier, people, shares, pct = [s.strip() for s in line]
        if stamp is None:
            stamp = day
        if not (day == stamp and re.fullmatch("[0-9]{8}", day) and re.fullmatch(r"[A-Z0-9]{2,8}", code)
                and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?", pct)):
            raise TDCCDataError(f"Invalid TDCC date, symbol or ratio on line {reader.line_num}")
        band = _count(tier)
        tiers = securities.setdefault(code, {})
        if band in tiers or not 1 <= band <= 17:
            raise TDCCDataError(f"Invalid or duplicate custody band for {code}")
        tiers[band] = (_count(people), _count(shares), int(Decimal(pct) * 100))
    if not stamp:
        raise TDCCDataError("No TDCC data rows")
    session = date.fromisoformat(stamp)
    if session > _closed() or session != _week_end(session):
        raise TDCCDataError(f"Not a completed weekly custody statement: {session}")
    for code, tiers in securities.items():
        _reconcile(code, tiers)
    return session.isoformat(), securities


def _init_tdcc_db(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tdcc_distribution (
            date TEXT,
            stock_id TEXT,
            total_shareholders INTEGER DEFAULT 0,
            total_shares INTEGER DEFAULT 0,
            large_1000_ratio REAL DEFAULT 0.0,
            large_1000_people INTEGER DEFAULT 0,
            large_400_ratio REAL DEFAULT 0.0,
            large_400_people INTEGER DEFAULT 0,
            retail_10_ratio REAL DEFAULT 0.0,
            retail_10_people INTEGER DEFAULT 0,
            retail_50_ratio REAL DEFAULT 0.0,
            retail_50_people INTEGER DEFAULT 0,
            avg_shares_per_person REAL DEFAULT 0.0,
            updated_at TEXT,
            PRIMARY KEY (date, stock_id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_tdcc_stock ON tdcc_distribution(stock_id, date)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_tdcc_date ON tdcc_distribution(date)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tdcc_bands (
            stock_id TEXT NOT NULL, date TEXT NOT NULL, band INTEGER NOT NULL,
            people INTEGER NOT NULL, shares INTEGER NOT NULL, basis_points INTEGER NOT NULL,
            PRIMARY KEY (stock_id, date, band)
        ) WITHOUT ROWID
    """)


def download_tdcc_csv(target_path: Optional[str] = None) -> Optional[str]:
    """Only replace the local file after validation. Never revive an old file on HTTP failure."""
    if FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        return None
    for url in URLS:
        try:
            request = urllib.request.Request(url, headers={"Accept": "text/csv", "User-Agent": "Nexus-QuantOS"})
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read(_MAX_BYTES + 1)
            session, _ = _parse(raw)
        except (OSError, ValueError, csv.Error):
            continue
        path = Path(target_path) if target_path else Path(CACHE_DIR) / f"tdcc_{session}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            temporary = Path(temp.name)
            try:
                temp.write(raw)
                temp.close()
                temporary.replace(path)
                return str(path)
            finally:
                temporary.unlink(missing_ok=True)
    return None


def _summary(day, code, tiers, now):
    people, shares, _ = tiers[17]
    # The existing summary uses lots, including for average stock per holder.
    # Sum the published (truncated) percentages to keep archives comparable.
    result = [day, code, people, shares / 1000]
    for group in (range(15, 16), range(12, 16), range(1, 4), range(1, 9)):
        result.extend((sum(tiers[i][2] for i in group) / 100, sum(tiers[i][0] for i in group)))
    return (*result, round(shares / (1000 * people), 6), now)


def import_week(csv_path=None, db_path=None, *, expected_date=None):
    """Publish a complete statement and its exact band counts atomically."""
    source = download_tdcc_csv() if csv_path is None else csv_path
    if not source:
        raise TDCCDataError("TDCC weekly statement unavailable")
    with Path(source).open("rb") as file:
        session, securities = _parse(file.read(_MAX_BYTES + 1))
    if expected_date is not None and date.fromisoformat(str(expected_date)).isoformat() != session:
        raise TDCCDataError(f"Requested {expected_date}, received TDCC report for {session}")
    now = market_now().isoformat(timespec="seconds")
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    with db_session(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _init_tdcc_db(db)
        prior = {r[0] for r in db.execute("SELECT stock_id FROM tdcc_distribution WHERE date=?", (session,))}
        if prior - securities.keys():
            raise TDCCDataError("Incomplete replacement of previously stored TDCC week")
        db.executemany("""
            INSERT OR REPLACE INTO tdcc_distribution (
                date, stock_id, total_shareholders, total_shares,
                large_1000_ratio, large_1000_people, large_400_ratio, large_400_people,
                retail_10_ratio, retail_10_people, retail_50_ratio, retail_50_people,
                avg_shares_per_person, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (_summary(session, code, tiers, now) for code, tiers in securities.items()))
        db.executemany("""
            INSERT OR REPLACE INTO tdcc_bands(stock_id, date, band, people, shares, basis_points)
            VALUES (?,?,?,?,?,?)
        """, ((code, session, band, *values) for code, tiers in securities.items()
              for band, values in tiers.items()))
    return {"date": session, "count": len(securities), "band_count": len(securities) * 17}


def sync_tdcc_data(csv_path: Optional[str] = None, db_path=None, *, expected_date=None) -> int:
    return import_week(csv_path, db_path, expected_date=expected_date)["count"]


def _bounded(value, maximum=100):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum


def _week(row, bands):
    day = date.fromisoformat(row["date"])
    if day.isoformat() != row["date"] or _week_end(day) != day:
        raise TDCCDataError("Invalid TDCC week")
    people, lots = row["total_shareholders"], row["total_shares"]
    if (type(people) is not int or people <= 0 or not _bounded(lots, 10**13)
            or not _bounded(row["large_1000_ratio"])):
        raise TDCCDataError("Invalid TDCC summary")
    result = dict(row)
    result.pop("updated_at", None)
    result.update({
        "date": day.isoformat(), "unit": "lots", "total_lots": lots, "custody_shares": None,
        "adjustment_shares": None, "bands": None, "band_hhi": None, "grouped_gini": None,
        "hhi": None, "gini": None, "source": "ARCHIVE_SUMMARY",
    })
    if bands:
        _reconcile(row["stock_id"], bands)
        summary = _summary(day.isoformat(), row["stock_id"], bands, None)
        fields = ("total_shareholders", "total_shares", "large_1000_ratio", "large_1000_people",
                  "large_400_ratio", "large_400_people", "retail_10_ratio", "retail_10_people",
                  "retail_50_ratio", "retail_50_people", "avg_shares_per_person")
        if any(row[key] != value for key, value in zip(fields, summary[2:-1], strict=True)):
            raise TDCCDataError("Inconsistent TDCC summary and band counts")
        shares = bands[17][1]
        result.update({
            "source": "TDCC_1_5", "custody_shares": shares, "adjustment_shares": bands[16][1],
            "bands": [{"level": i, "people": bands[i][0], "shares": bands[i][1],
                       "pct": bands[i][2] / 100} for i in range(1, 16)],
        })
        if bands[16][1] == 0:
            # Sum of squared *band* weights, and a Lorenz lower bound assuming
            # equal holdings within each band. Individual balances are unobserved.
            cumulative = area2 = hhi = 0
            for band in result["bands"]:
                weight = band["shares"] / shares
                hhi += weight ** 2
                area2 += (2 * cumulative + weight) * band["people"] / people
                cumulative += weight
            result["band_hhi"] = round(hhi * 10000, 2)
            result["grouped_gini"] = round(max(0, 1 - area2), 6)
    else:
        # Some old summaries contain just the headline tier. Do not infer the
        # other cohorts or exact share precision from schema defaults.
        for key in ("large_1000", "large_400", "retail_10", "retail_50"):
            ratio, count = row[key + "_ratio"], row[key + "_people"]
            if not _bounded(ratio) or type(count) is not int or not 0 <= count <= people:
                raise TDCCDataError("Invalid legacy custody band")
            if count == 0 and ratio > 0:
                result[key + "_people"] = None
        if result["large_400_ratio"] < result["large_1000_ratio"]:
            result["large_400_ratio"] = result["large_400_people"] = None
        if lots == 0:
            result["total_lots"] = result["total_shares"] = None
        if not result["avg_shares_per_person"] or lots == 0:
            result["avg_shares_per_person"] = None
    return result


def _read_history(path, code, cutoff, weeks):
    if not path.is_file():
        return []
    with db_session(path, readonly=True, row_factory=True) as db:
        db.execute("BEGIN")
        rows = db.execute("""
            SELECT * FROM tdcc_distribution WHERE stock_id=? AND date<=?
            ORDER BY date DESC LIMIT ?
        """, (code, cutoff, weeks + 4)).fetchall()
        if not rows:
            return []
        raw = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tdcc_bands'").fetchone():
            for day, level, count, shares, bp in db.execute("""
                    SELECT date, band, people, shares, basis_points FROM tdcc_bands
                    WHERE stock_id=? AND date BETWEEN ? AND ?
            """, (code, rows[-1]["date"], cutoff)):
                if (type(level) is not int or not 1 <= level <= 17 or level in raw.get(day, {})
                        or not all(type(n) is int and n >= 0 for n in (count, shares, bp))):
                    raise TDCCDataError("Invalid stored custody band")
                raw.setdefault(day, {})[level] = (count, shares, bp)
    return [_week(dict(row), raw.get(row["date"])) for row in rows]


def _change(current, previous, key):
    if previous is None or current[key] is None or previous[key] is None:
        return None
    return round(current[key] - previous[key], 2)


def _comparison_weeks(reports):
    by_week = {}
    for report in reports:
        day = date.fromisoformat(report["date"])
        monday = day - timedelta(days=day.weekday())
        if monday in by_week:
            raise TDCCDataError("Conflicting custody observations for one week")
        by_week[monday] = report

    for monday, row in by_week.items():
        weeks = [by_week.get(monday - timedelta(weeks=i)) for i in range(5)]
        for lag in (1, 4):
            prior = weeks[lag]
            row[f"base_{lag}w"] = prior["date"] if prior else None
            for label, key in (("people", "total_shareholders"), ("l1000", "large_1000_ratio"),
                               ("l400", "large_400_ratio"), ("r10", "retail_10_ratio")):
                row[f"diff_{lag}w_{label}"] = _change(row, prior, key)
        for label, key, direction in (("whale_streak", "large_1000_ratio", 1),
                                      ("retail_exit_streak", "retail_10_people", -1)):
            streak = None
            for newer, older in zip(weeks, weeks[1:]):
                if not older or not newer or older[key] is None or newer[key] is None:
                    break
                if streak is None:
                    streak = 0
                if direction * (newer[key] - older[key]) <= 0:
                    break
                streak += 1
            row[label] = streak
        delta = row["diff_1w_l1000"]
        row["regime"] = ("NO_COMPARISON" if delta is None else "HIGHER" if delta > 0
                         else "LOWER" if delta < 0 else "UNCHANGED")
        row["regime_label"] = {"HIGHER": "千張以上占比上升", "LOWER": "千張以上占比下降",
                               "UNCHANGED": "千張以上占比持平", "NO_COMPARISON": "缺少前週資料"}[row["regime"]]
        row["history_count"] = sum(entry is not None for entry in weeks)
    return reports


def get_stock_tdcc_history(stock_id, db_path=None, *, weeks=26, as_of_date=None):
    """Read through the requested date. Compare exact calendar weeks, including holiday shifts."""
    path = Path(db_path or DB_PATH)
    try:
        code = _symbol(stock_id)
        if type(weeks) is not int or not 1 <= weeks <= 104:
            return []
        cutoff = report_date(path.parent, _closed().isoformat())
        if as_of_date is not None:
            cutoff = min(cutoff, date.fromisoformat(str(as_of_date)).isoformat())
        reports = _read_history(path, code, cutoff, weeks)
        return _comparison_weeks(reports)[:weeks]
    except (ValueError, TypeError, KeyError, sqlite3.Error, OSError, OverflowError):
        return []


def get_stock_tdcc_profile(stock_id: str, db_path=None, *, as_of_date=None) -> Optional[dict[str, Any]]:
    reports = get_stock_tdcc_history(stock_id, db_path, weeks=1, as_of_date=as_of_date)
    return reports[0] if reports else None


def get_stock_tdcc_profile_with_intraweek_estimate(
    stock_id: str, db_path=None, *, as_of_date=None,
) -> Optional[dict[str, Any]]:
    """Retain the historical API as an explicit, one-sided sensitivity scenario.

    A top-five buy list cannot identify eventual owners. Never feed this
    scenario into a score or overwrite the actual reported ownership share.
    """
    prof = get_stock_tdcc_profile(stock_id, db_path, as_of_date=as_of_date)
    if not prof:
        return None
    scenario = {
        "base_date": prof["date"], "trade_dates_used": [], "intraweek_net_lots": 0,
        "ratio_delta": 0.0, "estimated_large_1000_ratio": None, "trend": None,
        "trend_label": None, "is_interpolated": False, "status": "NO_OBSERVATIONS",
        "assumption": "IF_ALL_REPORTED_TOP_FIVE_BUYS_JOINED_THE_LARGEST_BAND",
    }
    prof["intraweek_estimate"] = scenario
    path = Path(db_path or DB_PATH).parent
    archive = path / "market_data.db"
    if not archive.is_file() and path == Path(BASE_DIR):
        archive = path / "data" / "market_data.db"
    if not archive.is_file() or not prof["total_lots"]:
        return prof
    anchor = date.fromisoformat(prof["date"])
    close = min(report_date(path, _closed().isoformat()), _week_end(anchor + timedelta(weeks=1)).isoformat())
    if as_of_date is not None:
        close = min(close, date.fromisoformat(str(as_of_date)).isoformat())
    try:
        with db_session(archive, readonly=True) as db:
            rows = db.execute("""
                SELECT trade_date, rank, net_lots FROM broker_branch_daily
                WHERE code=? AND direction='BUY' AND rank BETWEEN 1 AND 5
                  AND trade_date>? AND trade_date<=? ORDER BY trade_date, rank
            """, (prof["stock_id"], prof["date"], close)).fetchall()
        if not rows:
            return prof
        from core.trading_calendar import is_trading_day
        seen, dates, total = set(), [], 0
        for day, rank, lots in rows:
            if (type(rank) is not int or type(lots) is not int or lots <= 0 or (day, rank) in seen
                    or not is_trading_day(date.fromisoformat(day)) or (rank != 1 and (day, rank-1) not in seen)):
                return prof
            if rank == 1:
                dates.append(day)
            seen.add((day, rank))
            total += lots
        delta = 100 * total / prof["total_lots"]
        conditional = prof["large_1000_ratio"] + delta
        if conditional > 100:
            return prof
        scenario.update({
            "trade_dates_used": dates, "intraweek_net_lots": total,
            "ratio_delta": round(delta, 3), "estimated_large_1000_ratio": round(conditional, 2),
            "is_interpolated": True, "status": "SCENARIO_ONLY",
        })
    except (sqlite3.Error, TypeError, ValueError, OSError):
        scenario["status"] = "DATA_UNAVAILABLE"
    return prof


if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            # 2026-09-30: 裸 except 會連 KeyboardInterrupt 一起吞掉
            pass
    print("=== Testing TDCC Shareholder Distribution Engine ===")
    count = sync_tdcc_data()
    print(f"Synced {count} TDCC records into database.")
    for test_sym in ["2330", "6907", "2454", "2603", "3035"]:
        prof = get_stock_tdcc_profile(test_sym)
        print(f"\nProfile for {test_sym}:")
        if prof:
            for k, v in prof.items():
                print(f"  {k}: {v}")
        else:
            print("  No TDCC data found.")



# Restored 2026-09-27 via transcript/pyc, bytecode-verified

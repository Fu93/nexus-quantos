"""Explicit long-only portfolio inputs. Never join the user's files to tour data."""
from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from core.db_helper import db_session
from core.forming_bar_fix import settled_session
from core.frozen_prices import completed_rows
from core.market_beta import finite
from core.market_time import parse_as_of_date
from core.portfolio_history import aligned_returns
from core.trading_calendar import has_calendar_coverage, is_trading_day, next_trading_day

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo_snapshot"
INDEX = "TAIEX"


def weights(instructions: str):
    """Bare codes share the whole budget. Explicit fractions preserve unallocated cash."""
    if not isinstance(instructions, str) or not instructions.strip():
        raise ValueError("PORTFOLIO_REQUIRED")
    parts = [item.strip().upper() for item in instructions.split(",")]
    weighted = any(":" in item for item in parts)
    out = {}
    for item in parts:
        code, sep, raw = item.partition(":")
        code = code.strip()
        if not re.fullmatch(r"[0-9]{4,6}[A-Z]?", code) or code in out:
            raise ValueError(f"INVALID_OR_DUPLICATE_ASSET: {code!r}")
        if bool(sep) != weighted:
            raise ValueError("MIXED_PORTFOLIO_WEIGHTS")
        if weighted:
            raw = raw.strip()
            if not re.fullmatch(r"(?:[0-9]{1,3}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})%?", raw):
                raise ValueError(f"INVALID_WEIGHT: {code}")
            weight = Decimal(raw.rstrip("%")) / (100 if raw.endswith("%") else 1)
            if not 0 < weight <= 1:
                raise ValueError(f"INVALID_WEIGHT: {code}")
        else:
            weight = Decimal(1) / len(parts)
        out[code] = weight
    if weighted and sum(out.values()) > 1:
        raise ValueError("WEIGHTS_EXCEED_CAPITAL")
    return {key: float(value) for key, value in out.items()}


@dataclass
class Panel:
    source: str
    instruments: dict
    dates: list[str]
    returns: dict[str, list[float]]
    index: float
    latest: dict[str, str]


def _csv(path, cutoff, *, demo=False):
    if not path.is_file():
        raise ValueError(f"MISSING_PRICE_HISTORY: {path.name}")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields) or not {"date", "close"} <= set(fields):
            raise ValueError(f"INVALID_HEADER: {path.name}")
        quotes = {}
        prior = None
        rows = completed_rows(path, list(reader)) if demo else reader
        for i, row in enumerate(rows, 2):
            try:
                day = parse_as_of_date(row["date"])
                if day > cutoff:
                    continue
                if prior is not None and day <= prior:
                    raise ValueError("out of order or duplicate date")
                prior = day
                volume = float(row["volume"]) if "volume" in fields else None
                if volume is not None:
                    if not math.isfinite(volume) or volume < 0:
                        raise ValueError("bad volume")
                    if not volume:
                        continue
                close = float(row["close"])
                if not math.isfinite(close) or close <= 0 or None in row:
                    raise ValueError("bad close")
                quotes[day.isoformat()] = (close, volume)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"INVALID_PRICE_HISTORY: {path.name} line {i}") from exc
        return quotes


def _cached(code, cutoff):
    from core.data_provider import UnifiedDataProvider

    from core.stock_history import resolve_codes

    # Require the security's registered exchange. Bare codes can fall back to
    # close-only rows without a venue or known share units.
    symbol = "^TWII" if code == INDEX else code + resolve_codes(code)[code].board
    data = UnifiedDataProvider.get_cached_close_series(symbol, days=100000)
    if not data:
        raise ValueError(f"MISSING_PRICE_HISTORY: {code}")
    out = {}
    for day, price in zip(*data, strict=True):
        if parse_as_of_date(day) > cutoff:
            continue
        if day in out or not finite(price) or price <= 0:
            raise ValueError(f"INVALID_PRICE_HISTORY: {code}")
        out[day] = (float(price), None)
    return out


def dated_index_close(*, through=None) -> tuple[str, float]:
    """Return an observed, settled TAIEX close for a dated hedge scenario."""
    from core.paths import PRICE_CACHE_DIR, FROZEN_DEMO

    cutoff = settled_session()
    if through is not None:
        cutoff = min(cutoff, parse_as_of_date(through))
    if FROZEN_DEMO:
        bars = _csv(Path(PRICE_CACHE_DIR) / "TAIEX.csv", cutoff)
        if not bars:
            raise ValueError("MISSING_INDEX_CLOSE")
        latest = max(bars)
        day, price = parse_as_of_date(latest), bars[latest][0]
    else:
        from core.data_provider import UnifiedDataProvider
        series = UnifiedDataProvider.get_kline("^TWII")
        if (getattr(series, "board", None) != ".index" or getattr(series, "code", None) not in ("TWII", "^TWII")
                or not series.dates or len(series.dates) != len(series.closes)):
            raise ValueError("MISSING_INDEX_CLOSE")
        days = list(map(parse_as_of_date, series.dates))
        if any(a >= b for a, b in zip(days, days[1:])):
            raise ValueError("INVALID_INDEX_DATE")
        n = sum(d <= cutoff for d in days)
        if not n:
            raise ValueError("MISSING_INDEX_CLOSE")
        day, price = days[n - 1], series.closes[n - 1]
    if not has_calendar_coverage(day) or not is_trading_day(day):
        raise ValueError("INVALID_INDEX_DATE")
    if not finite(price) or price <= 1000:
        raise ValueError("INVALID_INDEX_CLOSE")
    return day.isoformat(), float(price)


def _classifications(folder, demo):
    """Optional snapshot labels are descriptive only and never enter the historical fit."""
    from core.twse_industries import OFFICIAL_SECTOR_NAMES

    db = folder / ("market_data_demo.db" if demo else "market_data.db")
    if not db.is_file():
        return {}
    location = db.resolve().as_uri() + ("?mode=ro&immutable=1" if demo else "?mode=ro")
    try:
        with db_session(location, readonly=True) as con:
            columns = {r[1] for r in con.execute("PRAGMA table_info(market)")}
            stamp = "industry_date" if "industry_date" in columns else "snapshot_date"
            rows = con.execute(f"SELECT code, industry, {stamp} FROM market GROUP BY code HAVING count(*)=1")
            return {str(code): (OFFICIAL_SECTOR_NAMES.get(str(key).zfill(2)), parse_as_of_date(day).isoformat())
                    for code, key, day in rows if day}
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return {}


def _quality(folder, last, *, demo=False):
    # Month-only observations enter the scenario only after the entire publication month.
    path = folder / "roe_monthly.json"
    if not path.is_file():
        return {}
    try:
        by_code = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(by_code, dict):
            return {}
        result = {}
        if demo:
            from core.frozen_prices import completion
            from core.mops_fundamentals import _derive_single_quarters
            from core.quarterly_quality import metrics

            for code, filings in completion()["filings"].items():
                existing = [r for r in by_code.get(code, []) if r[0] < "2026-08"]
                # Use the two publication months of the pinned Q1–Q3 extract.
                # Loading the live PIT service here initializes a local workspace.
                measured = metrics(_derive_single_quarters(filings))
                by_code[code] = existing + [(m, r.roe) for m, r in
                                             zip(("2026-08", "2026-11"), measured, strict=True)]
        for code, rows in by_code.items():
            seen = {}
            for month, value in rows:
                if parse_as_of_date(month + "-01").isoformat()[:7] >= last[:7]:
                    continue
                if not finite(value) or month in seen:
                    seen.clear()
                    break
                seen[month] = float(value)
            if seen:
                month = max(seen)
                result[code] = (seen[month], month)
        return result
    except (OSError, TypeError, ValueError):
        return {}


def panel(codes, *, source="local", days=60, as_of=None, prices_dir=None):
    if source not in ("demo", "local") or (prices_dir is not None and source != "local"):
        raise ValueError("INVALID_PRICE_SOURCE")
    if type(days) is not int or not 20 <= days <= 1250:
        raise ValueError("INVALID_WINDOW: 20..1250")
    latest = settled_session()
    cutoff = parse_as_of_date(as_of) if as_of is not None else latest
    if cutoff > latest or not has_calendar_coverage(cutoff) or not is_trading_day(cutoff):
        raise ValueError("INVALID_OR_UNSETTLED_DATE")
    if source == "demo":
        folder = DEMO / "price_cache"
    elif prices_dir is not None:
        folder = Path(prices_dir)
    else:
        from core.paths import PRICE_CACHE_DIR
        folder = Path(PRICE_CACHE_DIR)
    keys = [*codes, INDEX]
    files = {key: folder / f"{key}.csv" for key in keys}
    if not files[INDEX].is_file() and (folder / "^TWII.csv").is_file():
        files[INDEX] = folder / "^TWII.csv"
    csv_mode = source == "demo" or prices_dir is not None or any(path.exists() for path in files.values())
    info = "demo_csv" if source == "demo" else ("local_csv" if csv_mode else "local_cache")
    bars = {key: _csv(files[key], cutoff, demo=source == "demo") if csv_mode else _cached(key, cutoff)
            for key in keys}
    missing = [key for key in keys if not bars[key]]
    if missing:
        raise ValueError("MISSING_PRICE_HISTORY: " + ", ".join(missing))
    latest_by_code = {key: max(rows) for key, rows in bars.items()}
    last = cutoff.isoformat() if as_of is not None else min(latest_by_code.values())
    unpriced = [key for key, rows in bars.items() if last not in rows]
    if unpriced:
        raise ValueError(f"MISSING_CLOSE_ON_{last}: " + ", ".join(unpriced))
    series = {key: (list(rows), [row[0] for row in rows.values()]) for key, rows in bars.items()}
    dates, returns = aligned_returns(series, min_returns=20, window=days)
    for i, raw in enumerate(dates):
        day = parse_as_of_date(raw)
        if (not has_calendar_coverage(day) or not is_trading_day(day)
                or (i and next_trading_day(parse_as_of_date(dates[i - 1])) != day)):
            raise ValueError(f"PRICE_HISTORY_GAP: {raw}")

    ancillary = DEMO if source == "demo" else folder.parent / "data"
    sectors = _classifications(ancillary, source == "demo") if prices_dir is None else {}
    quality = _quality(ancillary, last, demo=source == "demo") if prices_dir is None else {}
    instruments = {}
    for code in codes:
        volume = [bars[code][d][1] for d in dates[-20:]]
        adv = math.fsum(volume) / 20 if all(v is not None for v in volume) else None
        price = bars[code][last][0]
        sector, snapshot = sectors.get(code, (None, None))
        # A fixed replay cannot use later classification exports. An
        # undated review shows current descriptive labels with their own dates.
        if as_of is not None and snapshot and snapshot > last:
            sector, snapshot = None, None
        roe, month = quality.get(code, (None, None))
        instruments[code] = {
            "code": code, "close_twd": price, "adv20_shares": adv,
            "momentum20_pct": 100 * (price / bars[code][dates[-21]][0] - 1),
            "sector": sector, "classification_date": snapshot, "roe_pct": roe, "roe_month": month,
        }
    return Panel(info, instruments, dates, dict(zip(keys, returns, strict=True)), bars[INDEX][last][0], latest_by_code)

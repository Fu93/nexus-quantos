"""Shared local monthly revenue contract.

Both storage formats use NT$ millions. Currency conversion belongs to each
provider adapter, never to a threshold based on the size of the issuer.
"""
from __future__ import annotations

from datetime import date
import json
import logging
import math
from pathlib import Path
import re
import sqlite3

from core.db_helper import db_session
from core.market_time import market_today
from core.paths import FROZEN_DEMO

logger = logging.getLogger(__name__)


def finite(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def prior_month(ym: str, lag: int = 1) -> str:
    year, month = map(int, ym.split("-"))
    offset, zero_month = divmod(month - 1 - lag, 12)
    return f"{year + offset:04d}-{zero_month + 1:02d}"


def report_date(data_dir: str | Path, as_of: str | None = None) -> str:
    """Use the session date in demo mode, even if viewed on another day."""
    requested = date.fromisoformat(str(as_of)[:10]) if as_of else None
    marker = Path(data_dir) / "DEMO_SNAPSHOT.json"
    if FROZEN_DEMO and marker.is_file():
        boundary = date.fromisoformat(json.loads(marker.read_text(encoding="utf-8"))["as_of_date"])
        return min(requested or boundary, boundary).isoformat()
    return (requested or market_today()).isoformat()


def normalize_series(records: list[dict], as_of: str) -> list[dict]:
    """Resolve duplicates by source order, then derive only exact calendar lags."""
    from core.pit_engine import PointInTimeCalendar

    by_month = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        ym = str(row.get("ym", ""))
        revenue = finite(row.get("revenue"))
        if revenue is None or not re.fullmatch(r"[1-9]\d{3}-(0[1-9]|1[0-2])", ym):
            continue
        if PointInTimeCalendar.get_revenue_deadline(ym) > as_of:
            continue
        by_month[ym] = {
            "ym": ym, "revenue": revenue, "mom": finite(row.get("mom")), "yoy": finite(row.get("yoy")),
        }
    for ym, row in by_month.items():
        for key, lag in (("mom", 1), ("yoy", 12)):
            base = by_month.get(prior_month(ym, lag))
            if row[key] is None and base and base["revenue"] > 0:
                row[key] = finite(round((row["revenue"] / base["revenue"] - 1) * 100, 2))
    return [by_month[ym] for ym in sorted(by_month)]


def local_history(
    code: str, data_dir: str | Path, *, as_of: str | None = None,
    db_path: str | Path | None = None, cache_path: str | Path | None = None,
) -> list[dict]:
    """Read both histories without writing a new cache on the request path.

    The database takes precedence for overlapping periods. In particular it
    supersedes legacy cache rows that were divided by 1,000 a second time.
    """
    clean = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
    root = Path(data_dir)
    cache = Path(cache_path) if cache_path else root / "revenue_monthly.json"
    database = Path(db_path) if db_path else root / "institutional.db"
    rows = []
    if cache.is_file():
        try:
            contents = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(contents, dict):
                for key in (clean + ".TW", clean + ".TWO", clean):
                    if isinstance(contents.get(key), list):
                        rows.extend(contents[key])
        except (OSError, ValueError) as exc:
            logger.warning("Cannot read monthly revenue cache: %s", exc)
    if database.is_file():
        try:
            with db_session(str(database), readonly=True, row_factory=True) as con:
                rows.extend(dict(r) for r in con.execute(
                    "SELECT year_month AS ym, revenue, mom_pct AS mom, yoy_pct AS yoy "
                    "FROM monthly_revenue WHERE code = ? ORDER BY year_month", (clean,),
                ))
        except (sqlite3.Error, OSError) as exc:
            logger.debug("Monthly revenue table unavailable for %s: %s", clean, exc)
    return normalize_series(rows, report_date(root, as_of))

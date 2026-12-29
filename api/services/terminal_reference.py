"""Dated display references for the shipped desk, never inputs to a strategy or order."""
import csv
from hashlib import sha256
import json
from pathlib import Path

from core import paths

_FILE = Path(__file__).resolve().parents[2] / "examples/terminal_close_reference.json"
_DIGEST = "935f91aa3028f4c55fa92ed633a75268c0166d62c0997871ed1e0b093865e5d1"


def _reference():
    if not paths.FROZEN_DEMO or not (paths.DATA_DIR / "DEMO_SNAPSHOT.json").is_file():
        return {}
    try:
        # US and FX closes on Dec 21 became observable on Dec 22 in Taipei.
        marker = json.loads((paths.DATA_DIR / "DEMO_SNAPSHOT.json").read_bytes())
        if (not isinstance(marker, dict) or marker.get("as_of_date") != "2026-12-22"
                or marker.get("scan_date") != "2026-12-21"
                or marker.get("mode") != "FROZEN_HISTORICAL_DEMO_SNAPSHOT"
                or marker.get("source") != "examples/demo_snapshot/" or marker.get("bars_only") is not False
                or _FILE.is_symlink()):
            return {}
        data = _FILE.read_bytes().replace(b"\r\n", b"\n")
        if sha256(data).hexdigest() != _DIGEST:
            return {}
        return json.loads(data)
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def closing_valuation(code, day, close):
    """Only match the same issue, exchange date and published unadjusted close."""
    doc = _reference()
    row = doc.get("closing_20261221", {}).get(code) if day == "2026-12-21" else None
    row = row or doc.get("valuations", {}).get(code)
    if not row or row["date"] != day or row["close"] != close:
        return {}
    return {**row, "source": doc["sources"][day]}


def tape_closes():
    """Independent local session dates, not simultaneous quotes or a basis."""
    return _reference().get("tape")


def market_context(day):
    rows = _reference().get("breadth", {})
    if not day or rows.get("date") != day:
        return {}
    return {"total_" + k: rows["twse"][k] + rows["tpex"][k] for k in ("advance", "decline")}


def benchmark_closes(day):
    """Accept the published close-only series or the same series extended through Dec 21."""
    tape = tape_closes()
    if not tape or tape["date"] != day:
        return {}
    path = paths.PRICE_CACHE_DIR / "TAIEX.csv"
    try:
        if path.is_symlink():
            return {}
        raw = path.read_bytes()
    except OSError:
        return {}
    # Allow checkouts with CRLF, but no changes to observations or ordering.
    if sha256(raw.replace(b"\r\n", b"\n")).hexdigest() not in {
        "23caa56b2e937c28ab2c84249e0a4c07a801dc4929ee5160817b7ae75d5ae6df",
        "caf7169ae46c47ef5f4c172ee9094cf87a9177fdeac3e959504beb5d85e30b61",
    }:
        return {}
    series = csv.DictReader(raw.decode("utf-8-sig").splitlines())
    return {**{r["date"]: float(r["close"]) for r in series}, day: tape["taiex"]}


def statement_reference(code, day, close):
    """Only publish a matched consolidated filing for the completed historical session."""
    if not closing_valuation(code, day, close) or day != "2026-12-21":
        return None
    from core.frozen_prices import DEMO_FORMAT_VERSION, completion

    try:
        marker = json.loads((paths.DATA_DIR / "DEMO_SNAPSHOT.json").read_bytes())
        if marker.get("format") != DEMO_FORMAT_VERSION:
            return None
        payload = completion()
        reports = payload["filings"][code]
        file = paths.DATA_DIR / "quality_filings" / code / "2026Q3.json"
        if file.is_symlink() or json.loads(file.read_bytes()) != {
            "quarters": reports, "unit": "TWD_THOUSANDS", "source": "MOPS"
        }:
            return None
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None
    latest = reports[-1]
    result = {
        "issuer": code, "period": "2026Q3", "eps_quarter": latest["eps_quarter"],
        "eps_ytd": latest["eps_ytd"], "source": "MOPS",
    }
    if code == "2881":
        def equity_ratio(row):
            balance = row["balance"]
            return balance["total_equity"] / balance["assets"] * 100
        result.update(equity_assets_pct=equity_ratio(latest),
                      previous_equity_assets_pct=equity_ratio(reports[-2]))
    return result

"""Dated display references for the shipped desk, never inputs to a strategy or order."""
import csv
from hashlib import sha256
import json
from pathlib import Path

from core import paths

_FILE = Path(__file__).resolve().parents[2] / "examples/terminal_close_reference.json"
_DIGEST = "e7763921ea110874efb0883ced74480cac3d89411b4deef2f957046adbeb0885"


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
    row = doc.get("valuations", {}).get(code)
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
    """The demo's close-only file ends on Dec 18. Add the verified next close for reports only."""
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
    if sha256(raw.replace(b"\r\n", b"\n")).hexdigest() != "23caa56b2e937c28ab2c84249e0a4c07a801dc4929ee5160817b7ae75d5ae6df":
        return {}
    series = csv.DictReader(raw.decode("utf-8-sig").splitlines())
    return {**{r["date"]: float(r["close"]) for r in series}, day: tape["taiex"]}

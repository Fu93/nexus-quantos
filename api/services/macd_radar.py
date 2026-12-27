"""A MACD screen observes completed sessions. Pending setups are not fills."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import logging
from pathlib import Path
import re

from core import data_provider
from core.data_provider import UnifiedDataProvider
from core.data_router import _offline
from core.macd_strategy_engine import MACDStrategyEngine
from core.market_time import market_now
from core.paths import file_revision
from core.securities_master import SecuritiesMaster
from core.trading_calendar import get_trading_days

logger = logging.getLogger(__name__)
WINDOW = 90
MIN_SESSIONS = 50


def digest(value):
    raw = json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Inputs:
    session: str
    names: dict[str, str]
    available: int
    local: bool
    revision: str


def inputs(limit: int) -> Inputs:
    """Prefer actual imported histories in offline mode, even without name_map.json."""
    if type(limit) is not int or limit <= 0:
        raise ValueError("Invalid scan limit")
    directory = Path(data_provider.TW_CACHE_DIR)
    expected = UnifiedDataProvider._expected_latest_bar_date()
    local = _offline()
    names = {}
    if not local:
        for code, item in UnifiedDataProvider.get_name_map().items():
            if (isinstance(item, dict) and re.fullmatch(r"[0-9][A-Z0-9]{3,7}", code)
                    and isinstance(item.get("name", ""), str)):
                names[code] = item.get("name") or code
    if not names:
        master = SecuritiesMaster.get()
        for path in directory.glob("*_TW*.json"):
            code = path.stem.split("_", 1)[0]
            sec = master.lookup(code)
            if (sec and sec.kind in ("STOCK", "ETF") and path.name == f"{code}_{sec.board[1:]}.json"
                    and not path.is_symlink() and path.is_file()):
                names[code] = sec.name or code

    selected = {code: names[code] for code in sorted(names)[:limit]}
    revisions = [(code, file_revision(directory / f"{code}_TW.json"),
                  file_revision(directory / f"{code}_TWO.json")) for code in selected]
    revision = digest(["radar-v2", expected, local, selected, len(names), revisions])
    return Inputs(expected, selected, len(names), local, revision)


def scan(batch: Inputs, workers: int):
    def one(code):
        if not batch.session:
            return None, "SESSION_UNKNOWN"
        try:
            series = UnifiedDataProvider.get_kline(code, days=WINDOW)
            if not series or len(series.closes) < MIN_SESSIONS:
                return None, "INSUFFICIENT_HISTORY"
            if (series.code != code or series.is_stale or series.latest_date != batch.session
                    or not series.dates or series.dates[-1] != batch.session):
                return None, "SESSION_MISMATCH"
            days = get_trading_days(series.dates[0], batch.session)
            if series.dates != [day.isoformat() for day in days]:
                return None, "INCOMPLETE_HISTORY"
            result = MACDStrategyEngine.scan_symbol(
                series.dates, series.opens, series.highs, series.lows, series.closes, series.volumes,
            )
            state = result.get("symbol_status")
            if state == "FLAT":
                return None, None
            if state not in ("SIGNAL_PENDING", "LONG"):
                return None, result.get("status") or "INVALID_RESULT"
            name = batch.names[code]
            return dict(result, code=code, name=name, symbol=f"{code} {name}".strip()), None
        except Exception as exc:
            logger.warning("MACD skipped %s (%s)", code, type(exc).__name__)
            return None, "CALCULATION_FAILED"

    rows, failures = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for code, (row, problem) in zip(batch.names, pool.map(one, batch.names), strict=True):
            if problem:
                failures.append({"code": code, "error": problem})
            elif row is not None:
                rows.append(row)
    counts = {}
    for failure in failures:
        reason = failure["error"]
        counts[reason] = counts.get(reason, 0) + 1
    meta = {
        "source": "local_history" if batch.local else "live_lakehouse",
        "as_of_date": batch.session or None,
        "scan_time": market_now().isoformat(timespec="seconds"),
        "total_pending": sum(row["symbol_status"] == "SIGNAL_PENDING" for row in rows),
        "total_confirmed": sum(row["symbol_status"] == "LONG" for row in rows),
        "available_universe": batch.available,
        "scanned_universe": len(batch.names),
        "completed_symbols": len(batch.names) - len(failures),
        "failed_symbols": len(failures),
        "failed_symbol_details": failures[:20],
        "failure_counts": counts,
        "is_stale": False,
        "persist_error": None,
        "revision": batch.revision,
    }
    return rows, meta

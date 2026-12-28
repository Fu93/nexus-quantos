"""
短線機會精選模組
================
將每日掃描的短線訊號落盤為 CSV，並依排序保留具營收或單季 EPS 評分依據的候選，
作為儀表板「今日短線機會」的驗證資料來源（取代純技術基準測試）。

資料流:
    scan_market() results
        → persist_short_signals()  → daily_short_signals_{YYYYMMDD}.csv
        → generate_top_picks()     → daily_top_picks_{YYYYMMDD}.csv
        → resolve_dashboard_source() → 儀表板讀取（精選優先）
"""

import csv
import io
import math
import os
from numbers import Real
from pathlib import Path
from typing import Optional, Tuple

from core.paths import DAILY_SCAN_DIR

_SHORT_TMPL = "daily_short_signals_{date_str}.csv"
_PICKS_TMPL = "daily_top_picks_{date_str}.csv"


def _date_str(date_str: Optional[str] = None) -> str:
    """Use a complete local trading date, never a path fragment or a timestamp."""
    from core.market_time import market_today, parse_as_of_date

    if date_str is None:
        date_str = os.environ.get("STRATEGY_AS_OF_DATE", "").strip() or market_today().isoformat()
    if isinstance(date_str, str) and len(date_str) == 8 and date_str.isascii() and date_str.isdigit():
        date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
    return parse_as_of_date(date_str).strftime("%Y%m%d")


def _signals_path(date_str: Optional[str] = None) -> Path:
    return DAILY_SCAN_DIR / _SHORT_TMPL.format(date_str=_date_str(date_str))


def _picks_path(date_str: Optional[str] = None) -> Path:
    return DAILY_SCAN_DIR / _PICKS_TMPL.format(date_str=_date_str(date_str))


_FIELDS = (
    "stock_id", "stock_name", "industry", "as_of_date", "short", "mid", "long", "direction",
    "entry_price", "avg_turnover", "turnover_basis", "confidence_effective", "confidence",
    "fund_score", "score", "score_basis", "tech_score", "tech_reason", "supertrend_dir",
    "ml_enhanced", "valuation_position", "xgb_confidence", "lorentzian_pred", "lz_boost",
)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def persist_short_signals(results, date_str: Optional[str] = None, min_turnover: float = 5_000_000.0) -> Optional[Path]:
    """Publish a completed short-horizon screen using its original turnover measurement.

    No data or a broken/misdated scan cannot replace a good snapshot. A valid
    screen with no short-horizon candidates publishes the header alone, so
    yesterday's trades are never mistaken for today's.
    """
    import pandas as pd
    from core.atomic_storage import atomic_write
    from taiwan_strategy.contracts import entry_intent

    ds = _date_str(date_str)
    session = f"{ds[:4]}-{ds[4:6]}-{ds[6:]}"
    threshold = _number(min_turnover)
    if threshold is None or threshold < 0:
        raise ValueError("Invalid turnover threshold")
    if not isinstance(results, list) or not results:
        return None

    seen = set()
    rows = []
    for signal in results:
        if not isinstance(signal, dict) or signal.get("as_of_date", session) != session:
            return None
        code = signal.get("stock_id")
        if not isinstance(code, str) or not code.isascii() or not code.isalnum() or code in seen:
            return None
        seen.add(code)
        short = _number(signal.get("short"))
        if short == 0:
            continue
        if short not in (-1, 1) or entry_intent(signal) is None:
            return None
        amount = _number(signal.get("avg_turnover"))
        if amount is None or amount < 0:
            return None
        if amount < threshold:
            continue
        row = {field: signal.get(field) for field in _FIELDS}
        row.update(as_of_date=session, direction="LONG" if short > 0 else "SHORT")
        rows.append(row)

    df = pd.DataFrame(rows, columns=_FIELDS)
    if not df.empty:
        df["confidence_effective"] = df["confidence_effective"].map(_number)
        df = df.sort_values("confidence_effective", ascending=False, kind="stable")
    path = _signals_path(ds)
    atomic_write(path, df.to_csv(index=False, lineterminator="\n").encode("utf-8-sig"))
    return path


def _covered_rows(source: bytes, ds: str):
    """Keep scan priority. A model starting value does not constitute a report."""
    reader = csv.DictReader(io.StringIO(source.decode("utf-8-sig"), newline=""), strict=True)
    if not reader.fieldnames or not set(_FIELDS).issubset(reader.fieldnames):
        return []
    session = f"{ds[:4]}-{ds[4:6]}-{ds[6:]}"
    seen = set()
    covered = []
    for row in reader:
        code = row["stock_id"]
        if (not code or not code.isascii() or not code.isalnum() or code in seen
                or row["as_of_date"] != session or None in row):
            raise ValueError("Inconsistent daily screen")
        seen.add(code)
        if row["score_basis"] not in ("REVENUE", "EPS", "REVENUE_AND_EPS"):
            continue
        score = float(row["fund_score"])
        if not 0 <= score <= 100:
            raise ValueError("Invalid reported score")
        side = float(row["short"])
        if side not in (-1, 1) or row["direction"] != ("LONG" if side > 0 else "SHORT"):
            raise ValueError("Inconsistent short-horizon direction")
        covered.append({field: row[field] for field in _FIELDS})
    return covered


def _pick_csv(rows) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=_FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def generate_top_picks(date_str: Optional[str] = None, top_n: int = 20) -> Optional[Path]:
    """Keep at most top_n rows with a measured financial input, in original scan order."""
    from core.atomic_storage import atomic_write

    if type(top_n) is not int or top_n <= 0:
        raise ValueError("top_n must be a positive integer")
    ds = _date_str(date_str)
    src = _signals_path(ds)
    if not src.is_file() or src.is_symlink():
        return None
    rows = _covered_rows(src.read_bytes(), ds)
    if not rows:
        return None
    path = _picks_path(ds)
    atomic_write(path, _pick_csv(rows[:top_n]))
    return path


def _source_on(ds: str) -> Tuple[Optional[Path], str]:
    signals = _signals_path(ds)
    if not signals.is_file() or signals.is_symlink():
        return None, ""
    picks = _picks_path(ds)
    if picks.is_file() and not picks.is_symlink():
        try:
            # Ignore a shortlist left by an earlier revision or a failed rescan.
            source = _covered_rows(signals.read_bytes(), ds)
            saved = picks.read_bytes()
            count = len(_covered_rows(saved, ds))
            if count and count <= len(source) and _pick_csv(source[:count]) == saved:
                return picks, "基本面精選"
        except (csv.Error, OSError, TypeError, ValueError):
            pass
    return signals, "短線訊號"


def resolve_dashboard_source(date_str: Optional[str] = None) -> Tuple[Optional[Path], str]:
    """A dated query needs that session. An undated lookup may use an older, labelled session."""
    ds = _date_str(date_str)
    result = _source_on(ds)
    if result[0] or date_str is not None or os.environ.get("STRATEGY_AS_OF_DATE", "").strip():
        return result
    for path in sorted(DAILY_SCAN_DIR.glob(_SHORT_TMPL.format(date_str="????????")), reverse=True):
        stamp = path.stem.rsplit("_", 1)[-1]
        if stamp >= ds:
            continue
        try:
            stamp = _date_str(stamp)
        except ValueError:
            continue
        selected, label = _source_on(stamp)
        if selected:
            return selected, f"{label}（{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}）"
    return None, ""

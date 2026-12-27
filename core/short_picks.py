"""
短線機會精選模組
================
將每日掃描的短線訊號落盤為 CSV，並以基本面篩選出 10-20 檔精選清單，
作為儀表板「今日短線機會」的驗證資料來源（取代純技術基準測試）。

資料流:
    scan_market() results
        → persist_short_signals()  → daily_short_signals_{YYYYMMDD}.csv
        → generate_top_picks()     → daily_top_picks_{YYYYMMDD}.csv
        → resolve_dashboard_source() → 儀表板讀取（精選優先）
"""

import importlib.util
import os
import math
from numbers import Real
from pathlib import Path
from typing import List, Optional, Tuple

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


def _load_fundamental_filter_module():
    """載入 scripts/fundamental_filter.py。

    scripts 目錄非套件（無 __init__.py），以 importlib 依檔案路徑載入。
    """
    path = Path(__file__).resolve().parent.parent / "scripts" / "fundamental_filter.py"
    spec = importlib.util.spec_from_file_location("fundamental_filter", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def generate_top_picks(date_str: Optional[str] = None, top_n: int = 20) -> Optional[Path]:
    """讀取當日短線訊號並以基本面篩選，產出精選清單。

    Args:
        date_str: 日期字串 YYYYMMDD，預設今天。
        top_n: 精選檔數上限，預設 20。

    Returns:
        精選清單檔案路徑；無輸入訊號或篩選失敗回傳 None。
    """
    src = _signals_path(date_str)
    ds = _date_str(date_str)
    if not src.exists():
        return None

    try:
        mod = _load_fundamental_filter_module()
        df_top = mod.filter_by_fundamental(date_str=ds, top_n=top_n)
    except Exception:
        return None

    if df_top is None or len(df_top) == 0:
        return None
    return _picks_path(ds)


def _latest_available_source() -> Tuple[Optional[Path], str]:
    """於 DAILY_SCAN_DIR 中依檔名找尋最新可用日期之資料來源。

    優先選用基本面精選，其次短線訊號；兩者皆無回傳 (None, "").
    日期由檔名 {prefix}_{YYYYMMDD}.csv 解析，YYYYMMDD 字串可直接字典序比較。

    Returns:
        (檔案路徑, 標籤) — 標籤為「基本面精選」或「短線訊號」。
    """
    if not DAILY_SCAN_DIR.exists():
        return None, ""
    try:
        picks = sorted(
            DAILY_SCAN_DIR.glob(_PICKS_TMPL.format(date_str="*")),
            key=lambda p: p.stem,
            reverse=True,
        )
        if picks:
            return picks[0], "基本面精選"
        signals = sorted(
            DAILY_SCAN_DIR.glob(_SHORT_TMPL.format(date_str="*")),
            key=lambda p: p.stem,
            reverse=True,
        )
        if signals:
            return signals[0], "短線訊號"
    except Exception:
        return None, ""
    return None, ""


def resolve_dashboard_source(date_str: Optional[str] = None) -> Tuple[Optional[Path], str]:
    """解析儀表板「今日短線機會」資料來源。

    優先回傳基本面精選清單，其次原始短線訊號。
    若指定日期無資料，自動回退至 DAILY_SCAN_DIR 中最新可用日期之檔案。

    Returns:
        (檔案路徑, 標籤) — 標籤為「基本面精選」或「短線訊號」；皆無時回傳 (None, "").
    """
    ds = _date_str(date_str)
    picks = _picks_path(ds)
    if picks.exists():
        return picks, "基本面精選"
    signals = _signals_path(ds)
    if signals.exists():
        return signals, "短線訊號"
    return _latest_available_source()
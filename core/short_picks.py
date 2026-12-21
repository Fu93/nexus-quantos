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
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from core.paths import DAILY_SCAN_DIR

_SHORT_TMPL = "daily_short_signals_{date_str}.csv"
_PICKS_TMPL = "daily_top_picks_{date_str}.csv"


def _date_str(date_str: Optional[str] = None) -> str:
    """回傳日期字串（格式 YYYYMMDD）。

    優先序：顯式參數 > 環境變數 STRATEGY_AS_OF_DATE（歷史補跑用）> 今天。
    """
    if date_str:
        return date_str
    env = os.environ.get("STRATEGY_AS_OF_DATE", "").strip()
    if env:
        return env.replace("-", "")
    return datetime.now().strftime("%Y%m%d")


def _signals_path(date_str: Optional[str] = None) -> Path:
    return DAILY_SCAN_DIR / _SHORT_TMPL.format(date_str=_date_str(date_str))


def _picks_path(date_str: Optional[str] = None) -> Path:
    return DAILY_SCAN_DIR / _PICKS_TMPL.format(date_str=_date_str(date_str))


def persist_short_signals(results, date_str: Optional[str] = None, min_turnover: float = 5_000_000.0) -> Optional[Path]:
    """將掃描結果中的短線訊號（short != 0）過濾成交量流動性後落盤為 CSV。

    Args:
        results: scan_market() 回傳的訊號 dict 清單。
        date_str: 日期字串 YYYYMMDD，預設今天。
        min_turnover: 最低日均成交金額（預設 500 萬台幣）

    Returns:
        成功寫入回傳檔案路徑；無短線訊號或輸入非法回傳 None。
    """
    import pandas as pd

    if not isinstance(results, list):
        return None

    short_sigs = []
    for s in results:
        if isinstance(s, dict) and s.get("short", 0) != 0:
            # 檢查日均成交金額門檻
            avg_turnover = s.get("avg_turnover")
            if avg_turnover is None:
                avg_volume = s.get("avg_volume_20d")
                close = s.get("close")
                avg_turnover = avg_volume * close if avg_volume is not None and close is not None else None
            if avg_turnover is not None and avg_turnover >= min_turnover:
                short_sigs.append(s)

    if not short_sigs:
        return None

    df = pd.DataFrame(short_sigs)
    # 確保必要欄位存在（缺少時以空值補齊）
    for col in ("stock_id", "confidence_effective", "confidence", "short", "mid", "long",
                "tech_reason", "supertrend_dir", "ml_enhanced", "valuation_position", "entry_price",
                "tech_score"):
        if col not in df.columns:
            df[col] = "" if col == "stock_id" else 0

    # 移除非純量欄位（dict/list），避免寫入 CSV 後變成醜陋的字串表示
    for col in ("signal_details", "reasons"):
        if col in df.columns:
            df = df.drop(columns=[col])

    if "confidence_effective" in df.columns:
        df = df.sort_values("confidence_effective", ascending=False)

    DAILY_SCAN_DIR.mkdir(parents=True, exist_ok=True)
    path = _signals_path(date_str)
    df.to_csv(path, index=False, encoding="utf-8-sig")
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
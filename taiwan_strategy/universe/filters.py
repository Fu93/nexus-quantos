"""
流動性過濾器 (Liquidity Filters)
================================
依成交量、股價、市值篩選具流動性的股票。
"""

import pandas as pd
import numpy as np
from typing import List, Set, Optional, Tuple, Dict


MIN_AVG_VOLUME_20D = 500_000      # 20日均量下限
MIN_CLOSE_PRICE = 5.0              # 股價下限（元）
MAX_CLOSE_PRICE = 5000.0           # 股價上限（元）
MIN_LISTING_DAYS = 60              # 上市櫃天數下限
LIQUIDITY_WINDOW_DAYS = 20         # 均量計算窗口


TWSE_200_COMPONENTS: Set[str] = set()
EXCHANGE_ETF_PREFIXES = ("0050", "0051", "0052", "0053", "0054", "0055",
                          "0056", "0057", "0058", "0059", "006",
                          "007", "008", "009")


def truncate_to_date(price_data: pd.DataFrame, as_of_date: Optional[str]):
    """把價格 DataFrame 截斷到 as_of_date (含)。

    2026-09-30 新增: 這是消除股票池存續者偏差的關鍵。

    舊碼的 filter_by_liquidity / filter_by_price 直接對**整份** CSV 計算,
    而 `tail(20)` 與 `iloc[-1]` 取到的是「回測執行當日」的資料。
    於是:
      - 2026-10 流動的股票才進 2024 年的股票池 (當時冷清的被排除)
      - 2026-10 的股價卡 5~5000 元的價格門檻 (對歷史不成立)

    傳入 as_of_date 後, 所有篩選都只看基準日及之前的資料。
    """
    if price_data is None or len(price_data) == 0:
        return price_data
    if not as_of_date:
        return price_data
    from core.market_time import parse_as_of_date
    if "date" not in price_data.columns:
        return price_data.iloc[:0]
    cutoff = pd.Timestamp(parse_as_of_date(as_of_date))
    price_data = price_data.reset_index(drop=True)
    days = pd.to_datetime(price_data["date"], errors="coerce").dt.normalize()
    known = days[days <= cutoff]
    if known.duplicated().any() or known.empty or known.max() != cutoff:
        return price_data.iloc[:0]
    return price_data.loc[known.sort_values().index]


def filter_by_liquidity(
    price_data: pd.DataFrame,
    min_avg_volume: float = MIN_AVG_VOLUME_20D,
    window: int = LIQUIDITY_WINDOW_DAYS,
) -> bool:
    """
    檢查單檔股票是否通過流動性過濾。

    Args:
        price_data: 價格 DataFrame，需有 volume 欄位
        min_avg_volume: 20日均量下限
        window: 均量計算窗口

    Returns:
        True if liquid
    """
    if type(window) is not int or window < 1 or price_data is None or len(price_data) < window:
        return False

    price_data = price_data.tail(window)
    # 跨成交量欄位自動融合串接，支援 Trading_Volume / volume / Volume 多源資料混合
    vol_series = pd.Series(np.nan, index=price_data.index, dtype=float)
    for c in ["Trading_Volume", "volume", "Volume"]:
        if c in price_data.columns:
            if any(isinstance(v, (bool, np.bool_)) for v in price_data[c]):
                return False
            vol_series = vol_series.combine_first(pd.to_numeric(price_data[c], errors="coerce"))

    tail_vols = vol_series.to_numpy(dtype=float, na_value=np.nan)
    if not np.isfinite(tail_vols).all() or (tail_vols < 0).any():
        return False
    mean = float(tail_vols.mean())
    return bool(np.isfinite(mean) and mean >= min_avg_volume)


def filter_by_price(
    price_data: pd.DataFrame,
    min_price: float = MIN_CLOSE_PRICE,
    max_price: float = MAX_CLOSE_PRICE,
) -> bool:
    """
    檢查最新股價是否在可交易範圍內。
    """
    if price_data is None or len(price_data) == 0:
        return False
    close_col = next((c for c in ["close", "Close"] if c in price_data.columns), None)
    if close_col is None:
        return False
    latest = price_data[close_col].iloc[-1]
    if isinstance(latest, (bool, np.bool_)):
        return False
    try:
        price = float(latest)
    except (TypeError, ValueError, OverflowError):
        return False
    return bool(np.isfinite(price) and min_price <= price <= max_price)


def get_liquid_universe(
    all_stock_ids: List[str],
    price_cache_dir: Optional[str] = None,
    min_avg_volume: float = MIN_AVG_VOLUME_20D,
    min_price: float = MIN_CLOSE_PRICE,
    max_price: float = MAX_CLOSE_PRICE,
    exclude_etf: bool = True,
    exclude_dr: bool = True,
    as_of_date: Optional[str] = None,
    min_history: int = 60,
) -> List[str]:
    """
    取得通過流動性過濾的股票清單。

    Args:
        all_stock_ids: 全部股票代碼
        price_cache_dir: 預設走與掃描器相同的本機行情，明確傳入其他目錄時僅讀該目錄的 CSV
        min_avg_volume: 20日均量下限
        min_price: 股價下限
        max_price: 股價上限
        exclude_etf: 排除 ETF
        exclude_dr: 排除 TDR
        as_of_date: 基準日 (YYYY-MM-DD)。**回測時必須傳入** ——
            未傳入時篩選會使用價格檔最後一列 (通常是「今天」),
            在回測中這代表以今日流動性與今日股價篩選全部歷史標的,
            是存續者偏差的主要來源。
        min_history: 該檔在基準日時至少需有的 K 棒數。舊碼用 60 且不看日期,
            導致近幾年上市的標的因「今日總長度 >= 60」而被納入更早的回測。

    Returns:
        通過過濾的股票代碼清單
    """
    from pathlib import Path
    from .exclusion import is_excluded

    from core import data_loader

    result: List[str] = []
    active = Path(data_loader.PRICE_CACHE_DIR).resolve()
    cache_dir = Path(price_cache_dir).resolve() if price_cache_dir is not None else active

    for sid_str in sorted({str(sid).strip() for sid in all_stock_ids if type(sid) in (int, str)}):
        if not sid_str.isascii() or not sid_str.isalnum():
            continue

        if exclude_etf and sid_str.startswith(EXCHANGE_ETF_PREFIXES):
            continue
        if exclude_dr and sid_str.startswith("9"):
            continue
        if is_excluded(sid_str, as_of_date=as_of_date):
            continue

        try:
            if cache_dir == active:
                # Resolve the same complete exchange / Parquet / CSV series
                # the scanner will actually trade, including CLI-only imports.
                df = data_loader.get_price_cached(sid_str, offline=True)
            else:
                # A caller-supplied research folder stays isolated.
                path = cache_dir / f"{sid_str}.csv"
                if not path.is_file() or path.is_symlink():
                    continue
                df = pd.read_csv(path)
            if df is None or df.empty:
                continue
            # 2026-09-30 修復(存續者偏差): 先截斷到基準日, 再做所有篩選。
            #   舊碼直接對整份 CSV 用 tail(20)/iloc[-1], 等於用「今日」的
            #   成交量與股價去篩選歷史標的。
            df = truncate_to_date(df, as_of_date)
            if len(df) < min_history:
                continue
            if not filter_by_liquidity(df, min_avg_volume):
                continue
            if not filter_by_price(df, min_price, max_price):
                continue
            result.append(sid_str)
        except (ValueError, KeyError, OSError, TypeError, OverflowError):
            continue

    return result


MIN_AVG_TURNOVER_20D = 5_000_000.0  # 20日日均成交金額下限（500萬台幣）


def average_turnover(
    price_data: pd.DataFrame,
    window: int = LIQUIDITY_WINDOW_DAYS,
) -> Tuple[Optional[float], Optional[str]]:
    """Mean of complete daily amounts, or a clearly labelled daily price proxy.

    A provider may include an entirely empty Trading_money column. Never
    combine a partial amount series with a different measurement basis.
    """
    if type(window) is not int or window < 1 or price_data is None or len(price_data) < window:
        return None, None
    df = price_data.tail(window)
    if "date" in df:
        days = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
        if days.isna().any() or not days.is_monotonic_increasing or days.duplicated().any():
            return None, None

    def series(field, *, positive=False):
        if field not in df or any(isinstance(x, (bool, np.bool_)) for x in df[field]):
            return None
        values = pd.to_numeric(df[field], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
        if not np.isfinite(values).all() or (values < 0).any() or (positive and (values == 0).any()):
            return None
        return values

    with np.errstate(over="ignore", invalid="ignore"):
        if "Trading_money" in df and df["Trading_money"].notna().any():
            amounts = series("Trading_money")
            basis = "REPORTED_TURNOVER"
        else:
            close = series("close", positive=True)
            volume = series("volume" if "volume" in df else "Trading_Volume")
            if close is None or volume is None:
                return None, None
            amounts = close * volume
            basis = "CLOSE_TIMES_SHARES"
        if amounts is not None:
            mean = float(amounts.mean())
            if np.isfinite(mean):
                return mean, basis
    return None, None


def filter_by_turnover_value(
    price_data: pd.DataFrame,
    min_avg_turnover: float = MIN_AVG_TURNOVER_20D,
    window: int = LIQUIDITY_WINDOW_DAYS,
) -> bool:
    """Require a complete window at the requested TWD threshold."""
    amount, _ = average_turnover(price_data, window)
    return bool(amount is not None and amount >= min_avg_turnover)


def detect_market_regime(
    taiex_df: pd.DataFrame,
    dd_threshold: float = 0.09,
) -> Tuple[str, Dict[str, float]]:
    """
    大盤環境適應判讀 (Market Regime Filter - V5 實證最佳版本)

    雙軌判斷邏輯 (V5)：
    - 條件 A：從 52 週高點回撤 <= -dd_threshold (預設 9%)
    - 條件 B：指數同時跌破 20MA 與 60MA
    
    - "bear": 條件 A 成立 AND 條件 B 成立 (強制進入 0% 曝險/全現金)
    - "caution": 條件 A 成立 OR 條件 B 成立 (倉位上限減半 50% 曝險)
    - "bull": 條件 A 不成立 AND 條件 B 不成立 (允許 100% 滿倉)

    Returns:
        (regime_str, details_dict)
    """
    if taiex_df is None or len(taiex_df) < 60:
        return "caution", {"reason": "大盤數據不足", "exposure_limit": 0.5}

    df = taiex_df.copy().sort_values("date").reset_index(drop=True)
    close_series = df["close"] if "close" in df.columns else df["Close"]

    current_close = float(close_series.iloc[-1])
    
    sma20 = float(close_series.rolling(window=20).mean().iloc[-1])
    sma60 = float(close_series.rolling(window=60).mean().iloc[-1])
    
    high52w = float(close_series.rolling(window=252, min_periods=60).max().iloc[-1])
    drawdown = (current_close - high52w) / high52w
    
    cond_a = drawdown <= -dd_threshold
    cond_b = (current_close < sma20) and (current_close < sma60)

    if cond_a and cond_b:
        regime = "bear"
        exposure_limit = 0.0  # 全現金避險
    elif cond_a or cond_b:
        regime = "caution"
        exposure_limit = 0.5  # 減半曝險
    else:
        regime = "bull"
        exposure_limit = 1.0

    # 最新交易日加權指數成交量 (股)；無真實值時為 None (交由前端誠實顯示 N/A)
    latest_volume = None
    vol_cols = [c for c in ["Trading_Volume", "volume", "Volume"] if c in df.columns]
    if vol_cols:
        v = df.iloc[-1][vol_cols[0]]
        if pd.notna(v):
            latest_volume = float(v)

    # 200 日均線（長線多空分水嶺）；樣本不足時為 None，前端以 '--' 誠實顯示
    sma200 = None
    if len(close_series) >= 60:
        try:
            sma200 = float(close_series.rolling(window=200, min_periods=60).mean().iloc[-1])
        except Exception:
            sma200 = None

    return regime, {
        "current_close": current_close,
        "sma20": sma20,
        "sma60": sma60,
        "sma200": sma200,
        "high52w": high52w,
        "drawdown_pct": round(drawdown * 100, 2),
        "exposure_limit": exposure_limit,
        "taiex_volume": latest_volume,
    }


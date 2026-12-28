"""
資料載入模組
負責從 FinMind API 取得股票資料，包含股價、基本面、籌碼面等
"""

import json
import logging
import os
import tempfile
import pandas as pd
import requests
import numpy as np
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

# Local imports
from .dividend import adjust_price_for_dividends

logger = logging.getLogger(__name__)


# 價格快取目錄
from core.paths import PRICE_CACHE_DIR, file_revision

# API 連線與限流
_api_conn = None
_finmind_init_error = None
_last_request_time = 0
MIN_REQUEST_INTERVAL = 0.5  # 500ms 間隔（更保守）
MAX_RETRIES = 3  # 最大重試次數
RETRY_DELAY = 5  # 重試等待秒數


def _ensure_api():
    """確保 FinMind API 連線可用"""
    global _api_conn, _finmind_init_error
    if _api_conn is not None:
        return _api_conn
    if _finmind_init_error:
        return None
    
    try:
        from FinMind.data import DataLoader
        _api_conn = DataLoader()
        return _api_conn
    except Exception as e:
        _finmind_init_error = str(e)
        print(f"FinMind API 初始化失敗: {e}")
        return None


def _rate_limiter_wait():
    """API 請求限流"""
    global _last_request_time
    import time
    now = time.time()
    elapsed = now - _last_request_time
    if elapsed < MIN_REQUEST_INTERVAL:
        time.sleep(MIN_REQUEST_INTERVAL - elapsed)
    _last_request_time = time.time()


def _api_request_with_retry(request_func, *args, **kwargs):
    """帶重試機制的 API 請求"""
    import time
    for attempt in range(MAX_RETRIES):
        try:
            _rate_limiter_wait()
            return request_func(*args, **kwargs)
        except Exception as e:
            error_msg = str(e)
            if "ip banned" in error_msg.lower():
                wait_time = RETRY_DELAY * (2 ** attempt)  # 指數退避
                print(f"IP 被限制，等待 {wait_time} 秒後重試 ({attempt+1}/{MAX_RETRIES})...")
                time.sleep(wait_time)
            elif "upper limit" in error_msg.lower():
                print(f"API 請求達到上限，等待 {RETRY_DELAY} 秒後重試 ({attempt+1}/{MAX_RETRIES})...")
                time.sleep(RETRY_DELAY)
            else:
                raise e
    return None


def _price_cache_path(stock_id):
    """取得股價快取檔案路徑"""
    return os.path.join(PRICE_CACHE_DIR, f"{stock_id}.csv")


def _data_source_fallback_enabled() -> bool:
    """檢查 data_source_fallback 功能旗標。

    延遲匯入避免模組層級耦合；讀取失敗或缺旗標時回退預設 False（關閉備援）。
    """
    try:
        from taiwan_strategy.config import FEATURE_FLAGS
        return bool(FEATURE_FLAGS.get("data_source_fallback", False))
    except Exception:
        return False


def _normalize_price_columns(df: pd.DataFrame) -> pd.DataFrame:
    """將爬蟲輸出（open/high/low/close/volume）轉為 price_cache 相容欄位。

    price_cache/*.csv 與 calc_indicators 使用 FinMind 命名（max=高、min=低），
    並含數個選填欄位；備援來源回傳 high/low 時需統一以避免下游缺欄/KeyError。
    """
    out = df.rename(columns={"high": "max", "low": "min"}).copy()
    for col in ("Trading_Volume", "Trading_money", "spread", "Trading_turnover"):
        if col not in out.columns:
            out[col] = None
    cols = ["date", "stock_id", "open", "max", "min", "close", "volume",
            "Trading_Volume", "Trading_money", "spread", "Trading_turnover"]
    out = out[[c for c in cols if c in out.columns]]
    return out


def _fetch_price_range_twse(stock_id, start_date):
    """TWSE 爬蟲備援：抓取股價並轉換為 price_cache 相容欄位。

    僅在 FinMind 失敗且 data_source_fallback 開啟時呼叫。
    """
    try:
        from taiwan_strategy.crawler import TWSECrawler
        crawler = TWSECrawler()
        end = datetime.now()
        df = crawler.fetch_daily_price(
            str(stock_id),
            start_date,
            end.strftime("%Y-%m-%d"),
        )
        if df is None or df.empty:
            return None
        return _normalize_price_columns(df)
    except Exception as e:
        print(f"TWSE 備援抓取股價失敗 {stock_id}: {e}")
        return None


#: 指數代號 → Yahoo chart symbol 對映（TWSE STOCK_DAY 不支援指數）
_INDEX_YAHOO_SYMBOL = {"TAIEX": "^TWII"}
#: Yahoo 指數更新節流（秒）— 盤中資料未發布前，避免每 15s 背景刷新反覆重試
_INDEX_LAST_FETCH: dict = {"ts": 0.0}
_INDEX_MIN_INTERVAL = 1800  # 30 分鐘


def _fetch_index_from_yahoo(stock_id, start_date):
    """Yahoo Finance chart API 抓取指數日線收盤（TAIEX → ^TWII）。

    回傳 DataFrame（date, close），與 price_cache/TAIEX.csv 契約一致。
    """
    sym = _INDEX_YAHOO_SYMBOL.get(stock_id)
    if not sym:
        return None
    period2 = int(time.time())
    period1 = int((datetime.now(timezone.utc) - timedelta(days=520)).timestamp())
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
        params={"period1": period1, "period2": period2, "interval": "1d", "events": "history"},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=20,
    )
    r.raise_for_status()
    payload = r.json()
    chart = payload.get("chart") if isinstance(payload, dict) else None
    error = chart.get("error") if isinstance(chart, dict) else None
    results = chart.get("result") if isinstance(chart, dict) else None
    if error or not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise ValueError(f"Yahoo chart response has no usable result: {error!r}")

    result = results[0]
    timestamps = result.get("timestamp")
    indicators = result.get("indicators")
    quote_list = indicators.get("quote") if isinstance(indicators, dict) else None
    quote = quote_list[0] if isinstance(quote_list, list) and quote_list else None
    closes = quote.get("close") if isinstance(quote, dict) else None
    if not isinstance(timestamps, list) or not isinstance(closes, list):
        raise ValueError("Yahoo chart response is missing timestamp/close arrays")
    if len(timestamps) != len(closes):
        raise ValueError("Yahoo chart timestamp/close arrays have different lengths")

    rows_by_date = {}
    taipei_tz = timezone(timedelta(hours=8))
    for timestamp, raw_close in zip(timestamps, closes):
        if raw_close is None:
            continue
        try:
            close = float(raw_close)
            if not np.isfinite(close) or close <= 0:
                continue
            # Yahoo epochs are UTC instants; convert to the Taiwan exchange date, not host local time.
            session_date = datetime.fromtimestamp(
                float(timestamp), tz=timezone.utc
            ).astimezone(taipei_tz).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        rows_by_date[session_date] = round(close, 2)

    df = pd.DataFrame(sorted(rows_by_date.items()), columns=["date", "close"])
    if df.empty:
        return None
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date"])
    if start_date:
        df = df[df["date"] >= pd.to_datetime(start_date)]
    return df.sort_values("date").reset_index(drop=True)


def _fetch_price_range(stock_id, start_date):
    """抓取指定日期範圍的股價：FinMind 為主，TWSE 爬蟲備援（個股）。

    2026-10-02：重新啟用 TWSE 爬蟲備援（FinMind 未安裝）。
    價格快取缺失時自動以 TWSE 公開日線補齊，恢復績效/執行功能所需之價格資料。

    2026-10-03 (debug): 指數代號（如 TAIEX）不得送進 STOCK_DAY 個股端點 —
    會回「沒有符合條件的資料」；改走 Yahoo chart API，並以 30 分鐘節流
    避免 overview 背景執行緒每 15s 反覆觸發無效請求。
    """
    if not str(stock_id).isdigit():
        now = time.time()
        if now - _INDEX_LAST_FETCH["ts"] < _INDEX_MIN_INTERVAL:
            return None
        _INDEX_LAST_FETCH["ts"] = now
        try:
            return _fetch_index_from_yahoo(stock_id, start_date)
        except Exception as e:
            print(f"Yahoo 指數抓取失敗 {stock_id}: {e}")
            return None
    return _fetch_price_range_twse(stock_id, start_date)


def _incremental_write_price(path, cached, new_rows):
    """
    增量寫入股價快取，避免每次全量重寫整檔 CSV。

    策略：
    - 快取檔已有資料（含表頭）時，僅將新增列附加到檔尾（header=False），
      下次讀取時仍會依 date 排序，順序不受影響。
    - 快取為空或需回寫全部時，退回全量覆寫，確保表頭與資料一致。

    Args:
        path: 快取檔路徑
        cached: 檔中既有資料（DataFrame，可能為空）
        new_rows: 本次新增的列（DataFrame）
    """
    if len(cached) > 0 and len(new_rows) > 0:
        new_rows.to_csv(path, mode="a", header=False, index=False, encoding="utf-8-sig")
    else:
        merged = pd.concat([cached, new_rows], ignore_index=True) if len(new_rows) > 0 else cached
        merged.to_csv(path, index=False, encoding="utf-8-sig")


_in_memory_cache = {}

def _apply_dividend_adjust(df_x):
    """2026-09-29 (debug-deep8): 四條回傳路徑統一套用的除權息還原出口。
    還原失敗時誠實回原表(不中斷取價)。

    2026-10-02 (perf): 缺必要欄位時直接回原表，避免每次呼叫都因 KeyError
    建構例外回溯 —— Python 3.12 例外建構成本高，TAIEX/close-only CSV 曾拖慢
    get_price_cached 至 400ms+。"""
    try:
        if df_x is None or len(df_x) == 0:
            return df_x
        # 僅處理有完整價量欄位的個股。max/min 以 high/low 兼容。
        cols = set(df_x.columns)
        if not {"open", "close"}.issubset(cols):
            return df_x
        if not ({"max", "min"}.issubset(cols) or {"high", "low"}.issubset(cols)):
            return df_x
        return adjust_price_for_dividends(df_x, dividend_df=None)
    except Exception as _div_err:
        # 2026-10-12 修復(數學 U7): 舊碼 `return df_x` 是靜默 fail-open —— 除權息還原
        #   一旦抛錯，呼叫端拿到「未還原」的價格，且沒有任何標記可辨識，除息假跳空
        #   會直接污染 ATR/波動率指標卻無人知道（與本檔「誠實回原表」的註解意圖相反）。
        #   改為記錄並在回傳的 DataFrame 上留下可檢驗標記（與 core/dividend.py 的
        #   成功路徑同口徑），使呼叫端能區分「還原成功」與「失敗退回原表」。
        logger.warning("[dividend] 除權息還原失敗，退回原表（未還原）: %s", _div_err)
        df_x.attrs["dividend_adjustment_source"] = "fallback_raw"
        df_x.attrs["dividend_adjustment_degraded"] = True
        df_x.attrs["dividend_adjustment_error"] = str(_div_err)[:200]
        return df_x


def exchange_history_path(stock_id):
    """Locate a regular, local exchange import without guessing its listing board."""
    from core.data_provider import TW_CACHE_DIR
    from core.paths import FROZEN_DEMO

    if FROZEN_DEMO:
        return None
    if stock_id == "TAIEX":
        return Path(TW_CACHE_DIR) / "TWII_index.json"
    from core.securities_master import SecuritiesMaster
    from core.stock_history import supports_history

    sec = SecuritiesMaster.get().lookup(stock_id)
    if not supports_history(sec) or sec.code != stock_id:
        return None
    return Path(TW_CACHE_DIR) / f"{sec.code}_{sec.board[1:]}.json"


def price_revision(stock_id):
    """A short server TTL must not mask a just-completed CLI import."""
    paths = (Path(PRICE_CACHE_DIR).parent / "price_cache_parquet" / f"{stock_id}.parquet",
             _price_cache_path(stock_id), exchange_history_path(stock_id))
    return tuple(file_revision(path) for path in paths)


def read_exchange_history(stock_id):
    """Use a single validated raw track. Index volume counts market shares."""
    from core.data_provider import UnifiedDataProvider
    from core.exchange_quotes import _valid_bar
    from core.trading_calendar import get_trading_days, has_calendar_coverage

    path = exchange_history_path(stock_id)
    if path is None or path.is_symlink() or not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        is_index = stock_id == "TAIEX"
        code = "TWII" if is_index else stock_id
        board = ".index" if is_index else "." + path.stem.split("_")[1]
        dates = raw.get("dates")
        if (not isinstance(dates, list) or not dates or raw.get("n", len(dates)) != len(dates)
                or any(k in raw for k in ("split", "raw_o", "raw_h", "raw_l", "raw_c"))):
            return None
        if is_index:
            verified = raw.get("twse_sessions")
            if (raw.get("sym") not in ("TWII", "^TWII") or not isinstance(verified, list)
                    or not verified or sorted(set(verified)) != verified
                    or not set(verified).issubset(dates)
                    or raw.get("twse_volume_basis") != "FMTQIK_MARKET_SHARES"):
                return None
        elif (raw.get("sym") != code + board or raw.get("volume_basis") != "exchange"
              or raw.get("volume_unit") != "shares" or raw.get("price_basis") != "raw"):
            return None
        valid = UnifiedDataProvider._validated_history(raw, code, board)
        if not valid or valid["dates"] != dates:
            return None
        rows = list(zip(*(raw[k] for k in ("o", "h", "l", "c", "v")), strict=True))
        if any(not _valid_bar(bar) or (is_index and bar[1] == bar[2]) for bar in rows):
            return None
        if is_index:
            # A legacy row in the same file is not exchange-certified.
            by_day = dict(zip(dates, rows, strict=True))
            dates = verified
            rows = [by_day[d] for d in dates]
        if (not all(has_calendar_coverage(datetime.fromisoformat(d).date()) for d in dates)
                or dates != [d.isoformat() for d in get_trading_days(dates[0], dates[-1])]):
            return None
        frame = pd.DataFrame(rows, columns=["open", "max", "min", "close", "volume"])
        frame.insert(0, "date", pd.to_datetime(dates))
        frame["stock_id"] = stock_id
        frame["Trading_Volume"] = frame["volume"]
        frame.attrs.update(source="exchange", price_basis="raw", volume_unit="shares")
        return frame
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        logger.warning("Invalid exchange history %s (%s)", stock_id, type(exc).__name__)
        return None


def get_price_cached(stock_id, lookback_days=400, offline=False):
    """
    取得股價資料（帶快取）

    比較交易所日線、Parquet 與 CSV 的末筆日期，整份採用最新來源。
    同日優先採用已核對的交易所紀錄。離線時無資料則回傳 None。

    Args:
        stock_id: 股票代號
        lookback_days: 回溯天數
        offline: True 表示回測模式，強制依賴本地快取，不觸發 API

    Returns:
        DataFrame or None
    """
    from core.data_router import _offline
    offline = offline or _offline()
    stock_id = str(stock_id)
    parquet_path = Path(PRICE_CACHE_DIR).parent / "price_cache_parquet" / f"{stock_id}.parquet"
    csv_path = _price_cache_path(stock_id)
    if offline:
        lookback_days = 99999
        revisions = price_revision(stock_id)
        cached = _in_memory_cache.get(stock_id)
        if cached is not None and cached[0] == revisions:
            return cached[1].copy()

    # ── 1. 收集本地快取候選（Parquet + CSV），取「資料尾端最新」者 ────────────
    #    Parquet 是 bulk_backfill 的離線產物（回測快）；CSV 由每日管線 Stage 1 增量更新。
    #    兩者皆為本地來源，但 Parquet 不會隨每日管線同步，可能停在上一交易日。
    #    若一律優先 Parquet：
    #      - live 模式會用過期價，觸發 scan_market 資料原子性閘門全池 0 訊號（08-17 根因）；
    #      - offline 顯示（/api/execution 浮動損益）會算錯損益（2332 parquet 停在 08-14 收 22.6，
    #        誤報 08-18 進場 +7.62%）。
    #    故一律改取「最新者」；回測因有 as_of 截斷，用較新的 CSV 歷史不受影響。
    today = pd.Timestamp.now().normalize()
    full_start = (today - timedelta(days=int(lookback_days))).strftime("%Y-%m-%d")
    # 2026-10-12 修復(深度審計): 快取新鮮度不得用「主機本地時鐘」判斷 —— best_last 是台北
    #   交易日, 主機非台北時區時每日約 8 小時兩者不一致, 會把昨日收盤當成「今日已更新」
    #   直接採用。改用台北時區語義的「應有最新交易日」(單一事實來源); 曆法不可用才回退舊行為。
    #   註: today 仍供 full_start 回溯窗使用, 不受影響。
    try:
        from core.data_router import _expected_latest_tw_bar_day  # 函式內延遲匯入避免循環匯入
        current_bar_day = pd.Timestamp(_expected_latest_tw_bar_day())
    except Exception:
        current_bar_day = today

    candidates: list[tuple[pd.Timestamp, pd.DataFrame]] = []

    official = read_exchange_history(stock_id)
    if official is not None:
        candidates.append((official["date"].max(), official))

    if parquet_path.exists():
        try:
            df = pd.read_parquet(parquet_path)
            if not df.empty and "date" in df.columns and "close" in df.columns:
                df["date"] = pd.to_datetime(df["date"], errors="coerce")
                df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
                candidates.append((df["date"].max(), df))
        except Exception as e:
            # 2026-10-18 (靜默失敗可觀測化): 壞檔仍被跳過 (避免中斷整條載入)，
            #   但必須留下檔名與原因，否則「資料老舊」與「parquet 損壞」無法區分。
            logger.warning(
                "price_cache PARQUET_READ_FAILED stock=%s path=%s error=%s: %s",
                stock_id, parquet_path, type(e).__name__, e
            )

    if os.path.exists(csv_path):
        try:
            df = pd.read_csv(csv_path, parse_dates=["date"])
            if not df.empty and "date" in df.columns and "close" in df.columns:
                df["date"] = pd.to_datetime(df["date"], errors="coerce")
                df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
                candidates.append((df["date"].max(), df))
        except Exception as e:
            # 2026-10-18 (靜默失敗可觀測化): 同 parquet 分支，跳過但留下壞檔痕跡。
            logger.warning(
                "price_cache CSV_READ_FAILED stock=%s path=%s error=%s: %s",
                stock_id, csv_path, type(e).__name__, e
            )

    if candidates:
        best_last, best_df = max(candidates, key=lambda c: c[0])
        # offline：一律用本地快取（回測不打 API），取最新來源。
        # live：僅在本地來源夠新（>= 今日）時直接回傳；過舊則落到下方 CSV 增量更新，
        #       避免「價格停在上一交易日」觸發 scan_market 資料原子性閘門全池 0 訊號。
        if offline or best_last.normalize() >= current_bar_day:
            # 2026-09-29 修復(debug-deep8): 還原語義統一 — 舊碼只有增量路徑做除權息還原,
            #   同一檔股票今天拿原始價、明天拿還原價, 指標跨日不可比。四條回傳路徑一律套用。
            result = best_df[best_df["date"] >= pd.to_datetime(full_start)].reset_index(drop=True)
            result = _apply_dividend_adjust(result)
            if offline:
                _in_memory_cache[stock_id] = (revisions, result)
            return result.copy()

    # ── 2. offline 模式：本地快取皆不可用，直接返回 None，不打 API ──────────
    if offline:
        return None

    # ── 3. 原有 CSV 快取 + FinMind 增量更新邏輯 ───────────────────────────────
    path = _price_cache_path(stock_id)

    # 嘗試從快取讀取
    if os.path.exists(path):
        try:
            cached = pd.read_csv(path, parse_dates=["date"])
            if len(cached) > 0:
                # 混用日期格式時強制轉換，避免 pandas parse_dates 失敗
                cached["date"] = pd.to_datetime(cached["date"], errors="coerce")
                cached = cached.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
        except Exception:
            cached = pd.DataFrame()
    else:
        cached = pd.DataFrame()

    # 檢查快取是否有效（以「日期」比較，避免時區/當日時點造成誤判）
    if len(cached) > 0:
        last_date = cached["date"].max()
        if last_date.normalize() >= today:
            return _apply_dividend_adjust(
                cached[cached["date"] >= pd.to_datetime(full_start)].reset_index(drop=True))

        # 增量更新：從最後交易日往前多抓 2 個日曆日，捕捉週末/假日缺口
        delta_start = (last_date - timedelta(days=2)).strftime("%Y-%m-%d")
        delta = _fetch_price_range(stock_id, delta_start)
        new_rows = pd.DataFrame()
        if delta is not None and len(delta) > 0:
            delta["date"] = pd.to_datetime(delta["date"], errors="coerce")
            delta = delta.dropna(subset=["date"])
            # 僅保留真正新增的列（避免重複寫入）
            new_rows = delta[~delta["date"].isin(cached["date"])]
        merged = pd.concat([cached, new_rows], ignore_index=True).sort_values("date") if len(new_rows) > 0 else cached
    else:
        # 全新抓取
        full = _fetch_price_range(stock_id, full_start)
        if full is None or len(full) == 0:
            return None
        full["date"] = pd.to_datetime(full["date"], errors="coerce")
        full = full.dropna(subset=["date"]).sort_values("date")
        # 全新快取：直接整檔寫入
        full.to_csv(path, index=False, encoding="utf-8-sig")
        return _apply_dividend_adjust(
            full[full["date"] >= pd.to_datetime(full_start)].reset_index(drop=True))

    # 僅在有新增資料時才寫入快取（避免無謂的全量重寫）
    if len(new_rows) > 0:
        _incremental_write_price(path, cached, new_rows)

    final_df = merged[merged["date"] >= pd.to_datetime(full_start)].reset_index(drop=True)

    # 在回傳前，進行股價還原 (防止 ATR 等波動率指標被除權息假跳空污染)
    # 缺少事件表時保留價量原值，避免用尚未發生的跳空回寫歷史。
    # 2026-10-03 (debug): 統一改用 _apply_dividend_adjust — 舊碼直呼 adjust_price_for_dividends，
    # 對 close-only 快取（如 TAIEX）在增量更新路徑仍會 KeyError('open') 崩潰。
    final_df = _apply_dividend_adjust(final_df)

    return final_df


def get_prices_concurrent(stock_ids, max_workers=4):
    """
    並行取得多檔股票股價
    
    Args:
        stock_ids: 股票代號列表
        max_workers: 最大並行數
    
    Returns:
        dict: {stock_id: DataFrame}
    """
    results = {}
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(get_price_cached, sid): sid for sid in stock_ids}
        for future in as_completed(futures):
            sid = futures[future]
            results[sid] = future.result()
    return results


# One table for ingestion, industry exclusions and allocation constraints.
# Keep the public alias for callers importing the historical name.
from .sector_engine import OFFICIAL_SECTOR_NAMES as TWSE_INDUSTRY_CODE_MAP


def _fetch_stock_list_twse():
    """從 TWSE 官方公開資料抓取上市/上櫃股票名稱與產業。

    這是最權威且穩定的來源，不依賴 FinMind 套件安裝。

    2026-09-30 修復(嚴重): 舊碼只用 `isin.twse.com.tw` + `pd.read_html`,
    而 pandas 的 read_html 需要 lxml。實測本機未安裝 lxml ->
    `Missing optional dependency 'lxml'` -> 該來源**完全失效**;
    連帶 FinMind 也未安裝, 於是 get_twse_stock_list() 降級到
    `_get_fallback_stock_list()` 只掃 price_cache/ -> **實測只拿到 13 檔**。
    也就是說實盤與回測的股票池長期只有 13 檔, 且每檔的產業都是『其他』。

    修正: 新增 TWSE openapi JSON 端點作為優先來源 (純標準庫, 無 lxml 需求):
      - STOCK_DAY_ALL  -> name_map (1094 檔 4 位數字代號)
      - t187ap03_L     -> industry_map (1089 檔, 產業代碼經對照表轉名稱)
    isin.twse.com.tw 保留為後備 (它涵蓋上櫃, openapi 只涵蓋上市)。

    Returns:
        tuple: (name_map, industry_map) 或 (None, None) 表示失敗
    """
    import re
    name_map, industry_map = {}, {}

    # ── 來源 1 (新增): TWSE openapi JSON, 不依賴 pandas.read_html/lxml ──
    try:
        import urllib.request as _ureq
        _hdr = {"User-Agent": "Mozilla/5.0"}

        def _get_json(url):
            with _ureq.urlopen(_ureq.Request(url, headers=_hdr), timeout=25) as _r:
                return json.loads(_r.read().decode("utf-8"))

        # 名稱: 上市公司每日行情 (含 Code / Name)
        for _row in _get_json(
                "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"):
            _c = str(_row.get("Code", "")).strip()
            if len(_c) == 4 and _c.isdigit():
                name_map[_c] = str(_row.get("Name", "")).strip()

        # 產業: 公司基本資料 (產業別為 01..36 數字代碼)
        for _row in _get_json(
                "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"):
            _c = str(_row.get("公司代號", "")).strip()
            if len(_c) != 4 or not _c.isdigit():
                continue
            _code = str(_row.get("產業別", "")).strip()
            industry_map[_c] = TWSE_INDUSTRY_CODE_MAP.get(_code.zfill(2), _code or "其他")
    except Exception as _e:
        print(f"TWSE openapi 股票清單抓取失敗: {_e}")

    # ── 來源 2 (後備): isin.twse.com.tw, 涵蓋上櫃 (openapi 只涵蓋上市) ──
    if len(name_map) < 500:
        import io
        import requests as _requests
        # strMode=2 上市, strMode=4 上櫃
        for mode in ("2", "4"):
            try:
                url = f"https://isin.twse.com.tw/isin/C_public.jsp?strMode={mode}"
                resp = _requests.get(url, timeout=15)
                resp.encoding = "big5"
                df = pd.read_html(io.StringIO(resp.text))[0]
                df.columns = ["code_name", "isin", "list_date", "market",
                              "industry", "cfi", "note"]
                for _, row in df.iterrows():
                    cn = str(row["code_name"]).strip()
                    m = re.match(r"^(\d{4})\s+(.+)$", cn)
                    if not m:
                        continue
                    sid, sname = m.group(1), m.group(2)
                    name_map.setdefault(sid, sname)
                    if sid not in industry_map:
                        industry_map[sid] = (str(row["industry"]).strip()
                                             if pd.notna(row["industry"]) else "其他")
            except Exception as e:
                print(f"TWSE isin 股票清單抓取失敗 (mode={mode}): {e}")

    if name_map:
        # 門檻調整為 500: TWSE openapi 的 STOCK_DAY_ALL 只涵蓋**上市**市場
        # (實測 1094 檔), 上櫃需靠 isin.twse.com.tw 補齊 (約 780 檔)。
        # 舊門檻 1500 會讓「只有上市資料」的情況被判為失敗並降級到
        # price_cache (實測只剩 13 檔) —— 那比少拿上櫃嚴重得多。
        _n_industry = sum(1 for v in industry_map.values() if v and v != "其他")
        print(f"  [TWSE 官方] 載入 {len(name_map)} 檔股票, "
              f"{_n_industry} 檔有明確產業別")
        if len(name_map) < 500:
            print(f"  [TWSE 官方] 僅 {len(name_map)} 檔, 遠低於預期 —— "
                  f"端點可能異常, 股票池將不完整")
        return name_map, industry_map
    return None, None


def get_twse_stock_list(*, offline: bool = False):
    """
    取得台股上市股票清單
    
    Returns:
        tuple: (name_map, industry_map)
            - name_map: {stock_id: stock_name}
            - industry_map: {stock_id: industry_category}
    """
    from core.data_router import _offline
    local_only = offline or _offline()
    if not local_only and getattr(get_twse_stock_list, "_cache", None) is not None:
        return get_twse_stock_list._cache

    def _get_fallback_stock_list():
        try:
            root = Path(PRICE_CACHE_DIR)
            cache_files = [*root.glob("*.csv"), *(root.parent / "price_cache_parquet").glob("*.parquet")]
            name_map = {}
            industry_map = {}
            for f in cache_files:
                sid = f.stem
                if len(sid) == 4 and sid.isascii() and sid.isdigit() and f.is_file() and not f.is_symlink():
                    name_map[sid] = sid
                    industry_map[sid] = "其他"
            if name_map:
                print(f"  [降級備案] 從本地 price_cache 載入 {len(name_map)} 檔股票清單")
                return name_map, industry_map
        except Exception:
            pass
        return {}, {}

    if local_only:
        from core.data_provider import TW_CACHE_DIR
        from core.securities_master import SecuritiesMaster
        master = SecuritiesMaster.get()
        names, industries = _get_fallback_stock_list()
        for code in names:
            security = master.lookup(code)
            if security:
                # A display name is safe here. Today's classification cannot
                # stand in for historical industry membership on old CSVs.
                names[code] = security.name
        for path in Path(TW_CACHE_DIR).glob("*_TW*.json"):
            code = path.stem.split("_")[0]
            sec = master.lookup(code)
            if (sec and sec.kind == "STOCK" and path == exchange_history_path(code)
                    and not path.is_symlink() and path.is_file()):
                names[code] = sec.name
                industries[code] = sec.sector
        return names, industries

    # 優先來源 1：TWSE 官方公開資料（最穩定，不需 FinMind 套件）
    try:
        twse_name, twse_ind = _fetch_stock_list_twse()
        if twse_name:
            get_twse_stock_list._cache = (twse_name, twse_ind)
            return twse_name, twse_ind
    except Exception as e:
        print(f"TWSE 載入失敗: {e}")

    # 優先來源 2：FinMind API
    conn = _ensure_api()
    if conn is not None:
        def _do_fetch():
            return conn.taiwan_stock_info()
        try:
            info = _api_request_with_retry(_do_fetch)
            if info is not None and not info.empty:
                # 過濾條件
                info = info[info["type"] == "twse"]  # 上市（小寫 twse）
                info = info[~info["industry_category"].isin(["大盤", "Index", "所有證券"])]
                info = info[~info["stock_id"].isin(["TAIEX"])]
                info = info[info["stock_id"].astype(str).str.match(r"^\d{4}$")]
                info = info.drop_duplicates(subset="stock_id")
                
                name_map = dict(zip(info["stock_id"], info["stock_name"]))
                industry_map = dict(zip(info["stock_id"], info["industry_category"]))
                if name_map:
                    get_twse_stock_list._cache = (name_map, industry_map)
                    return name_map, industry_map
        except Exception as e:
            print(f"FinMind 載入失敗: {e}")

    # 降級備份：從 price_cache/ 載入
    name_map, industry_map = _get_fallback_stock_list()
    # 2026-10-12 修復(深度審計): 空的股票清單不得寫入 _cache —— 該快取無 TTL, 一次瞬斷
    #   就會把「0 檔股票」釘死整個行程, fetch_market_data 整天全空。空結果不快取,
    #   下次呼叫重新嘗試。
    if name_map:
        get_twse_stock_list._cache = (name_map, industry_map)
    return name_map, industry_map


def get_fundamentals_raw(stock_id, need_fin=True, need_rev=True, need_hold=True):
    """
    取得基本面原始資料（財報、營收、籌碼）
    
    Args:
        stock_id: 股票代號
        need_fin: 是否需要財報
        need_rev: 是否需要營收
        need_hold: 是否需要籌碼
    
    Returns:
        tuple: (finance, revenue, holders)
    """
    conn = _ensure_api()
    start_date = (datetime.now() - timedelta(days=400)).strftime("%Y-%m-%d")
    finance = revenue = holders = None
    
    if conn is None:
        return finance, revenue, holders
    
    if need_fin:
        try:
            _rate_limiter_wait()
            finance = conn.taiwan_stock_financial_statement(stock_id=stock_id, start_date=start_date)
        except Exception as e:
            print(f"抓取財報失敗 {stock_id}: {e}")
    
    if need_rev:
        try:
            _rate_limiter_wait()
            revenue = conn.taiwan_stock_month_revenue(stock_id=stock_id, start_date=start_date)
        except Exception as e:
            print(f"抓取營收失敗 {stock_id}: {e}")
    
    if need_hold:
        try:
            _rate_limiter_wait()
            holders = conn.taiwan_stock_institutional_investors(stock_id=stock_id, start_date=start_date)
        except Exception as e:
            print(f"抓取籌碼失敗 {stock_id}: {e}")
    
    return finance, revenue, holders


def fetch_market_data(regime, progress_callback=None):
    """
    取得全市場資料（技術初篩）
    
    Args:
        regime: 市場環境
        progress_callback: 進度回調函數
    
    Returns:
        tuple: (candidates, industry_map)
            - candidates: {stock_id: (name, price_df)}
            - industry_map: {stock_id: industry}
    """
    # 2026-10-03 修正: 原為 `from indicators import ...`（裸名）。根目錄沒有
    # indicators.py，只有 core/indicators.py，因此這一行在執行期必定
    # ModuleNotFoundError —— fetch_market_data() 一被呼叫就死。實測:
    #   python -c "import indicators"                    → ModuleNotFoundError
    #   from core.indicators import calc_indicators, ... → OK
    # 改用套內相對匯入（與 core/ 其他模組一致的寫法）。
    from .indicators import calc_indicators, technical_prescreen
    
    if progress_callback:
        progress_callback(10, "取得股票清單...")
    
    name_map, industry_map = get_twse_stock_list()
    if not name_map:
        return {}, {}
    
    stock_ids = list(name_map.keys())
    total = len(stock_ids)
    
    if progress_callback:
        progress_callback(15, f"開始抓取 {total} 檔股價...")
    
    candidates = {}
    processed = 0
    
    # 分批處理
    batch_size = 50
    for i in range(0, total, batch_size):
        batch = stock_ids[i:i+batch_size]
        prices = get_prices_concurrent(batch)
        
        for sid, df in prices.items():
            processed += 1
            if df is None or len(df) < 60:
                continue
            
            # 計算技術指標
            df = calc_indicators(df)
            
            # 技術初篩
            if technical_prescreen(df, regime):
                candidates[sid] = (name_map[sid], df)
        
        if progress_callback:
            pct = 15 + (processed / total) * 25  # 15-40%
            progress_callback(pct, f"技術初篩進度: {processed}/{total}")
    
    if progress_callback:
        progress_callback(40, f"技術初篩完成,候選 {len(candidates)} 檔")
    
    return candidates, industry_map


def fetch_market_data_with_progress(regime, progress_callback=None):
    """
    取得全市場資料（帶進度條）
    
    Args:
        regime: 市場環境
        progress_callback: 進度回調函數
    
    Returns:
        tuple: (candidates, industry_map)
    """
    return fetch_market_data(regime, progress_callback)

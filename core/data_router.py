# -*- coding: utf-8 -*-
"""
core/data_router.py
機構級三級資料路由器與斷線自愈引擎 (Triple-Source Resilient Data Router)
================================================================================
純 Python 標準庫實作，零外部 C/C++ 重型依賴。

架構設計：
1. 三級數據來源梯隊 (Triple-Tier Routing Priority):
   - Tier 1 (Primary 一級主線): 核對交易日的本機日線快取。
   - Tier 2 (Secondary 二級備援): Yahoo Finance Chart API + 限流信號量 + yfinance 備援。
   - Tier 3 (Tertiary 三級防禦): 本地持久化結構化快取池 (data/tw_cache/*.json)，
     離線時只讀取本機資料，缺少完整觀測時回報不可用。
2. 來源熔斷器模式 (Circuit Breaker Pattern):
   - 狀態機：CLOSED (正常) -> OPEN (熔斷隔離) -> HALF_OPEN (冷卻後心跳探針)。
   - 連續失敗達到門檻 (預設 3 次) 自動熔斷，降級至下一級來源，防範雪崩與線程超時阻塞。
3. 指數退避與抖動 (Exponential Backoff with Jitter):
   - 遭遇暫時性網路抖動或 429 速率限制時，自動按 T = base * 2^attempt + jitter 退避。
4. 數據拓撲交叉驗證與衛生清洗 (Cross-Source Sanity Checker):
   - 嚴格保證 Low <= Open <= High 且 Low <= Close <= High。
   - 2026-10-11 (P2-4): 缺漏收盤一律剔除該列，不再以前值 Forward Fill 製造價點。
"""

import os
import re
import sys
import json
import time
import math
import random
import logging
import threading
import urllib.request
import urllib.error
from datetime import date, datetime, timezone, timedelta
from typing import List, Dict, Any, Optional, Tuple

from core.forming_bar_fix import last_bar_is_forming as _last_bar_is_forming
from core.forming_bar_fix import settled_session as _expected_latest_tw_bar_day

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from core.paths import DATA_DIR as _DATA_DIR, FROZEN_DEMO
DATA_DIR = str(_DATA_DIR)
TW_CACHE_DIR = os.path.join(DATA_DIR, "tw_cache")
_DEFAULT_PROD_CACHE_DIR = os.path.abspath(TW_CACHE_DIR)

logger = logging.getLogger("data_router")


def _running_under_test() -> bool:
    """當前行程是否為 pytest 測試行程。

    2026-10-11 新增（深度審計 P1-4）：`conftest.py` 記載的歷史事故是「測試把 mock
    資料寫成正式 `data/tw_cache/9999_TWO.json`，生產端讀到假價格」。原本唯一的守衛
    是 conftest 的 `builtins.open` monkeypatch —— 但那只在 pytest 載入 rootdir
    conftest 時生效，且擋不住任何繞過 open 的路徑。此處在**寫入端**補上獨立的
    行程級判斷，讓「測試行程寫正式快取」這件事本身就不可能發生。

    2026-10-18 修復(排程污染)：舊碼用 `"unittest" in sys.modules` 判定，任何正式
    行程只要載入了 unittest（pandas/第三方套件常見）就會被誤判為測試行程，
    `write_local_cache` 直接拋 TEST POLLUTION GUARD —— 實測 twse 排程因此寫不進
    tw_cache。判定必須只看「本次執行是否由 pytest 發起」：明確的 pytest 環境變數，
    或 sys.argv 真的帶 pytest；不得用模組是否被載入來猜。
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PYTEST_RUNNING"):
        return True
    argv = " ".join(str(a) for a in sys.argv).lower()
    if "pytest" in argv or "py.test" in argv:
        return True
    return False


def _settled_series(columns, is_tw):
    """Apply the provider cut-off equally to network, local, raw and adjusted tracks."""
    if columns and is_tw and _last_bar_is_forming(columns[0]):
        from bisect import bisect_right

        end = bisect_right(columns[0], _expected_latest_tw_bar_day().isoformat(), hi=len(columns[0]) - 1)
        return tuple(col[:end] for col in columns)
    return columns


class CircuitState:
    CLOSED = "CLOSED"         # 正常閉合：流量允許正常通過
    OPEN = "OPEN"             # 熔斷開啟：來源暫時隔離，直接跳過
    HALF_OPEN = "HALF_OPEN"   # 半開探針：冷卻期滿，允許單次探針試探


class SourceCircuitBreaker:
    """單一資料來源之熔斷器與健康度計量器"""

    def __init__(self, name: str, failure_threshold: int = 3, recovery_timeout: float = 30.0):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.success_count = 0
        self.last_failure_time = 0.0
        self.last_state_change = time.time()
        self._lock = threading.Lock()

    def can_execute(self) -> bool:
        """判定當前來源是否允許發起請求"""
        with self._lock:
            now = time.time()
            if self.state == CircuitState.OPEN:
                if now - self.last_failure_time >= self.recovery_timeout:
                    self.state = CircuitState.HALF_OPEN
                    self.last_state_change = now
                    return True
                return False
            return True

    def record_success(self):
        """記錄請求成功，若處於半開狀態則重置為正常閉合"""
        with self._lock:
            self.failure_count = 0
            self.success_count += 1
            if self.state in (CircuitState.OPEN, CircuitState.HALF_OPEN):
                self.state = CircuitState.CLOSED
                self.last_state_change = time.time()

    def record_failure(self):
        """記錄請求失敗，若達到門檻則觸發熔斷"""
        with self._lock:
            self.failure_count += 1
            self.last_failure_time = time.time()
            if self.failure_count >= self.failure_threshold or self.state == CircuitState.HALF_OPEN:
                self.state = CircuitState.OPEN
                self.last_state_change = self.last_failure_time

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "state": self.state,
                "failure_count": self.failure_count,
                "success_count": self.success_count,
                "last_failure_time": self.last_failure_time
            }


def _offline() -> bool:
    return FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1"


def _positive(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _checked_dates(values):
    """The feed must supply one ordered ISO session key per observation."""
    if isinstance(values, (str, bytes, dict)):
        raise ValueError("INVALID_DATES")
    days = []
    for value in values:
        day = value.date().isoformat() if isinstance(value, datetime) else str(value)
        if date.fromisoformat(day).isoformat() != day or (days and day <= days[-1]):
            raise ValueError("UNORDERED_DATES")
        days.append(day)
    return days


def _adjusted_series(dates, closes):
    days = _checked_dates(dates)
    if not days or isinstance(closes, (str, bytes, dict)) or len(days) != len(closes):
        raise ValueError("MISALIGNED_ADJUSTMENT")
    values = [_positive(v) for v in closes]
    if None in values:
        raise ValueError("MISSING_ADJUSTMENT")
    return days, values


def _route(symbol: str):
    """Use the same exchange and symbol for both raw and adjusted history."""
    if not isinstance(symbol, str) or not re.fullmatch(r"\^?[A-Z0-9][A-Z0-9.=_-]{0,30}", symbol.strip().upper()):
        raise ValueError("Invalid market symbol")
    name = symbol.strip().upper()
    from core.trading_constants import is_foreign_currency_etf
    if is_foreign_currency_etf(name):
        raise RuntimeError("UNSUPPORTED_QUOTE_CURRENCY")
    if name.startswith("^") or name in ("TWII", "TWOII"):
        index = name.lstrip("^")
        return name, "", "^"+index, index in ("TWII", "TWOII")
    if name.endswith((".TWO", ".TW")):
        code, board = name.rsplit(".", 1)
        return code, "."+board, name, True
    if re.fullmatch(r"[0-9]{4,5}O", name):
        return name[:-1], ".TWO", name[:-1]+".TWO", True
    if re.fullmatch(r"[0-9]{4,6}[A-Z]?", name):
        from core.board_registry import guess_board
        board = guess_board(name)
        return name, board, name + board, True
    return name, "", name, False


def _cache_name(code, board_ext):
    if code.lstrip("^") in ("TWII", "TWOII"):
        return code.lstrip("^") + "_index.json"
    return f"{code}_{'TWO' if board_ext == '.TWO' else 'TW'}.json"


def validate_cache_identity(entry, code, board_ext):
    """An explicit identity must agree with the requested symbol and filename.

    Older files often have only a filename. Keep reading those but never
    ignore conflicting metadata when it is present.
    """
    index = code.startswith("^") or code in ("TWII", "TWOII")
    if index:
        symbol = "^" + code.lstrip("^")
        names = {symbol, symbol[1:]}
    else:
        symbol = code + board_ext
        names = {code, symbol}
    for field in ("code", "symbol", "sym"):
        if field in entry and str(entry[field]).strip().upper() not in names:
            raise ValueError("SYMBOL_MISMATCH")
    if "board" in entry:
        board = str(entry["board"]).strip().upper()
        venue = {"TW": ".TW", "TWSE": ".TW", "TWO": ".TWO", "TPEX": ".TWO"}.get(board, board)
        expected = (".TWO" if symbol == "^TWOII" else ".TW") if index else board_ext
        if venue != expected and not (index and venue == ".INDEX"):
            raise ValueError("BOARD_MISMATCH")
    return symbol


def _match_closes(expected, days, closes):
    """Reject an adjustment for a different revision of the same session."""
    reference = dict(zip(*_adjusted_series(days, closes), strict=True))
    if any(d not in reference or not math.isclose(reference[d], v, rel_tol=1e-7, abs_tol=1e-8)
           for d, v in zip(*expected, strict=True)):
        raise ValueError("RAW_TRACK_REVISED")


def _chart_dates(result, symbol):
    meta = result.get("meta") or {}
    if meta.get("symbol") and str(meta["symbol"]).upper() != symbol.upper():
        raise ValueError("MISMATCHED_SYMBOL")
    offset = meta.get("gmtoffset", 0)
    if symbol.endswith((".TW", ".TWO")) or symbol in ("^TWII", "^TWOII"):
        offset = 8 * 3600
    tz = timezone(timedelta(seconds=offset))
    return [datetime.fromtimestamp(t, tz).date().isoformat() for t in result["timestamp"]]


class DataSanitizer:
    """Reject ambiguous series, and omit individual bars with insufficient evidence."""

    @staticmethod
    def sanitize_ohlcv(dates, opens, highs, lows, closes, volumes):
        result = ([], [], [], [], [], [])
        columns = (opens, highs, lows, closes, volumes)
        try:
            days = _checked_dates(dates)
            if any(isinstance(col, (str, bytes, dict)) or len(col) != len(days) for col in columns):
                return result
        except (TypeError, ValueError, OverflowError):
            return result
        for day, raw_o, raw_h, raw_l, raw_c, size in zip(days, *columns, strict=True):
            o, h, low, c = map(_positive, (raw_o, raw_h, raw_l, raw_c))
            if (None in (o, h, low, c) or not low <= min(o, c) <= max(o, c) <= h
                    or isinstance(size, bool)):
                continue
            try:
                volume = float(size)
            except (TypeError, ValueError, OverflowError):
                continue
            if not (0 <= volume < 2**53 and volume.is_integer()):
                continue
            for column, value in zip(result, (day, o, h, low, c, int(volume)), strict=True):
                column.append(value)
        return result


class DataRouter:
    """三級資料路由器與斷線自愈引擎主體"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            with cls._lock:
                if not cls._instance:
                    cls._instance = super(DataRouter, cls).__new__(cls)
                    cls._instance._init_router()
        return cls._instance

    def _init_router(self):
        self.breaker_primary = SourceCircuitBreaker("RECENT_LOCAL_HISTORY", failure_threshold=3, recovery_timeout=45.0)
        self.breaker_secondary = SourceCircuitBreaker("YAHOO_FINANCE", failure_threshold=3, recovery_timeout=30.0)
        self.breaker_tertiary = SourceCircuitBreaker("LOCAL_CACHE", failure_threshold=5, recovery_timeout=10.0)

        self._fetch_sema = threading.Semaphore(4)
        self._stats = {
            "total_requests": 0,
            "primary_hits": 0,
            "secondary_hits": 0,
            "tertiary_hits": 0,
            "fallbacks_triggered": 0
        }

    # ----------------------------------------------------------------------
    # 核心 API：取得標準 OHLCV
    # ----------------------------------------------------------------------
    def get_ohlcv(
        self,
        symbol: str,
        range_: str = "1y",
        force_source: Optional[str] = None
    ) -> Tuple[List[str], List[float], List[float], List[float], List[float], List[float]]:
        """
        智慧三級路由獲取 OHLCV 序列：
        1. 優先 Primary (交易日期相符的本機歷史資料)
        2. 降級 Secondary (Yahoo Finance API)
        3. 兜底 Tertiary (本地持久化快取)
        """
        clean_code, board_ext, full_symbol, is_tw = _route(symbol)
        is_two = board_ext == ".TWO" or full_symbol == "^TWOII"

        with self._lock:
            self._stats["total_requests"] += 1

        if _offline():
            force_source = "TERTIARY"
        # 1. 嘗試 Primary (若允許且為台股標的)
        if is_tw and force_source in (None, "PRIMARY") and self.breaker_primary.can_execute():
            try:
                res = self._fetch_primary(clean_code, is_two)
                cleaned = _settled_series(DataSanitizer.sanitize_ohlcv(*res), is_tw) if res else None
                # 2026-10-17 修復(獨立探針 probe_failclosed): 舊碼只檢查 `len(res[0]) >= 1`
                #   就算命中 —— 來源回傳「全 NaN/全無效」payload 時，清洗後一根有效 bar 都
                #   沒有，primary_hits 卻上升（把「無可用資料」記成健康命中），再回傳空序列給
                #   呼叫端。改為清洗後仍需至少一根有效 bar 才算命中，否則視為來源失敗。
                if not (cleaned and len(cleaned[0]) >= 1):
                    raise ValueError(f"PRIMARY 回傳無有效 bar 的 payload ({full_symbol})")
                self.breaker_primary.record_success()
                with self._lock:
                    self._stats["primary_hits"] += 1
                return cleaned
            except Exception:
                self.breaker_primary.record_failure()
                with self._lock:
                    self._stats["fallbacks_triggered"] += 1

        # 2. 嘗試 Secondary (Yahoo Finance)
        if force_source in (None, "SECONDARY") and self.breaker_secondary.can_execute():
            try:
                res = self._fetch_secondary_with_backoff(full_symbol, range_)
                cleaned = _settled_series(DataSanitizer.sanitize_ohlcv(*res), is_tw) if res else None
                # 2026-10-17 修復(獨立探針 probe_failclosed): 同上，且必須避免把全 NaN
                #   payload 寫進本地三級快取（舊碼在判定有效前就 _update_local_cache_async，
                #   等於用垃圾 payload 污染自愈快取）。
                if not (cleaned and len(cleaned[0]) >= 1):
                    raise ValueError(f"SECONDARY 回傳無有效 bar 的 payload ({full_symbol})")
                self.breaker_secondary.record_success()
                with self._lock:
                    self._stats["secondary_hits"] += 1
                # 抓取成功同步更新本地三級快取 (Self-Healing 持久化)
                self._update_local_cache_async(clean_code, board_ext, *cleaned)
                return cleaned
            except Exception:
                self.breaker_secondary.record_failure()
                with self._lock:
                    self._stats["fallbacks_triggered"] += 1

        # 3. 嘗試 Tertiary (本地持久化快取兜底)
        res_tertiary = self._fetch_tertiary(clean_code, board_ext)
        cleaned_tertiary = _settled_series(DataSanitizer.sanitize_ohlcv(*res_tertiary), is_tw) if res_tertiary else None
        if cleaned_tertiary and len(cleaned_tertiary[0]) >= 1:
            self.breaker_tertiary.record_success()
            with self._lock:
                self._stats["tertiary_hits"] += 1
            return cleaned_tertiary
        if res_tertiary:
            # 2026-10-17 修復(獨立探針 probe_failclosed): 本地快取同樣不得以全 NaN payload
            #   記為命中（健康指標必須誠實）；清洗後無有效 bar → 記為失敗。
            self.breaker_tertiary.record_failure()

        # 全面落空
        raise RuntimeError(f"三級資料路由皆不可用 ({full_symbol})")

    # ----------------------------------------------------------------------
    # 核心 API：取得除權息復權收盤價
    # ----------------------------------------------------------------------
    def get_ohlcv_dual(self, symbol: str, range_: str = "1y") -> Dict[str, Any]:
        """Join by date. Keep the raw track usable if adjustment coverage is incomplete."""
        dates, raw_o, raw_h, raw_l, raw_c, v = self.get_ohlcv(symbol, range_=range_)
        raw = {"dates": dates, "raw_o": raw_o, "raw_h": raw_h, "raw_l": raw_l, "raw_c": raw_c,
               "v": v, "price": raw_c[-1] if raw_c else None}
        try:
            days, closing = _adjusted_series(dates, raw_c)
            adj_dates, adjusted = _adjusted_series(*self.get_ohlcv_adj(
                symbol, range_=range_, expected_raw=(days, closing),
            ))
            adj_map = dict(zip(adj_dates, adjusted, strict=True))
            adj_close = [adj_map[d] for d in days]
            ratios = [a / c for a, c in zip(adj_close, closing, strict=True)]
            if any(_positive(ratio) is None for ratio in ratios):
                raise ValueError("INVALID_ADJUSTMENT")
            tracks = {
                name: [value * factor for value, factor in zip(prices, ratios, strict=True)]
                for name, prices in (("o", raw_o), ("h", raw_h), ("l", raw_l))
            }
            if any(_positive(v) is None for series in tracks.values() for v in series):
                raise ValueError("INVALID_ADJUSTED_SERIES")
        except (OSError, RuntimeError, TypeError, LookupError, ArithmeticError, ValueError) as exc:
            logger.info("ADJUSTMENT_UNAVAILABLE symbol=%s kind=%s", symbol, type(exc).__name__)
            return {**raw, **{k: [None] * len(dates) for k in ("o", "h", "l", "c", "adj_factors")},
                    "adj_available": False, "data_quality": "DATA_UNAVAILABLE_ADJ_FACTORS"}
        return {**raw, **tracks, "c": adj_close, "adj_factors": ratios, "adj_available": True, "data_quality": "OK"}

    def get_ohlcv_adj(self, symbol: str, range_: str = "5y", *, expected_raw=None, local_only=False) -> Tuple[List[str], List[float]]:
        """Never backfill a missing adjusted observation or infer the factor from a raw close."""
        code, board, full_symbol, is_tw = _route(symbol)
        if not local_only and not _offline() and self.breaker_secondary.can_execute():
            try:
                url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{full_symbol}"
                       f"?interval=1d&range={range_}&events=div,splits")
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as response:
                    result = json.load(response)["chart"]["result"][0]
                dates = _chart_dates(result, full_symbol)
                if expected_raw is not None:
                    _match_closes(expected_raw, dates, result["indicators"]["quote"][0]["close"])
                series = _settled_series(_adjusted_series(dates, result["indicators"]["adjclose"][0]["adjclose"]), is_tw)
                if not series[0]:
                    raise ValueError("NO_SETTLED_ADJUSTMENTS")
                self.breaker_secondary.record_success()
                return series
            except (OSError, TypeError, ValueError, LookupError, ArithmeticError, AttributeError, RuntimeError):
                self.breaker_secondary.record_failure()
        try:
            # A single read keeps the dates, closes and factors in the same file generation.
            entry = self._read_cache(code, board)
            if entry.get("price_basis", "raw") != "raw":
                raise ValueError("UNVERIFIED_ADJUSTMENT_BASIS")
            days, closes = _adjusted_series(entry["dates"], entry["c"])
            if expected_raw is not None:
                _match_closes(expected_raw, days, closes)
            _, factors = _adjusted_series(days, entry["adj_factors"])
            series = _settled_series(_adjusted_series(days, [c * k for c, k in zip(closes, factors, strict=True)]), is_tw)
            if not series[0]:
                raise ValueError("NO_SETTLED_ADJUSTMENTS")
            return series
        except (OSError, TypeError, ValueError, LookupError, ArithmeticError, AttributeError) as exc:
            raise RuntimeError(f"DATA_UNAVAILABLE_ADJ_FACTORS ({full_symbol})") from exc

    @staticmethod
    def _read_cache(code, board_ext, *, primary=False, directory=None):
        candidates = [_cache_name(code, board_ext)]
        if code in ("^TWII", "TWII"):
            candidates.extend((f"{code}_TW.json", f"{code}.json"))
        for filename in candidates:
            path = os.path.join(TW_CACHE_DIR if directory is None else directory, filename)
            if not os.path.isfile(path):
                continue
            if os.path.islink(path):
                raise ValueError("SYMLINK_CACHE")
            with open(path, "r", encoding="utf-8-sig") as f:
                entry = json.load(f)
            if not isinstance(entry, dict) or not isinstance(entry.get("dates"), list) or not entry["dates"]:
                raise ValueError("INVALID_LOCAL_HISTORY")
            validate_cache_identity(entry, code, board_ext)
            if any("raw_" + key in entry and entry["raw_" + key] != entry.get(key) for key in "ohlc"):
                if not all(isinstance(entry.get("raw_" + k), list)
                           and len(entry["raw_" + k]) == len(entry["dates"]) for k in "ohlc"):
                    raise ValueError("AMBIGUOUS_RAW_HISTORY")
                entry = {**entry, **{k: entry["raw_" + k] for k in "ohlc"}}
            split = entry.get("split") or {}
            split_replay = (
                FROZEN_DEMO and entry.get("price_basis") == "post_split_units"
                and isinstance(split, dict) and split.get("symbol") == code
                and type(split.get("new_per_old")) is int and split["new_per_old"] > 1
            )
            if (entry.get("adjusted") or entry.get("adj_factor") not in (None, 1.0)
                    or (entry.get("price_basis", "raw") != "raw" and not split_replay)
                    or entry.get("volume_unit", "shares") != "shares"):
                raise ValueError("INCOMPATIBLE_LOCAL_HISTORY")
            if not primary and entry.get("updated_at") and not _offline():
                age = datetime.now() - datetime.strptime(entry["updated_at"], "%Y-%m-%d %H:%M:%S")
                if age > timedelta(days=30):
                    raise ValueError("STALE_LOCAL_HISTORY")
            return entry
        raise FileNotFoundError("Local history unavailable")

    @staticmethod
    def _bars(entry):
        columns = tuple(entry[name] for name in ("dates", "o", "h", "l", "c", "v"))
        if not all(isinstance(col, list) for col in columns):
            raise ValueError("INVALID_LOCAL_HISTORY")
        return columns

    def _fetch_primary(self, code: str, is_two: bool) -> Optional[Tuple]:
        """A recent local bar is only a cache hit. It is not a new exchange observation."""
        try:
            entry = self._read_cache(code, ".TWO" if is_two else ".TW", primary=True)
            bars = self._bars(entry)
            try:
                expected = _expected_latest_tw_bar_day().isoformat()
            except Exception:
                # Preserve a readable cache when the calendar is unavailable.
                return bars
            clean = DataSanitizer.sanitize_ohlcv(*bars)
            if clean[0] and clean[0][-1] == expected:
                return clean
        except (OSError, TypeError, ValueError, LookupError):
            return None
        return None

    def _fetch_secondary_with_backoff(self, symbol: str, range_: str) -> Tuple:
        if _offline():
            raise RuntimeError("OFFLINE_MARKET_DATA")
        max_retries = 2
        base_delay = 0.4

        for attempt in range(max_retries + 1):
            with self._fetch_sema:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range={range_}"
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
                    with urllib.request.urlopen(req, timeout=12) as r:
                        d = json.load(r)
                    res = d["chart"]["result"][0]
                    dates = _chart_dates(res, symbol)
                    quote = res["indicators"]["quote"][0]
                    # Quote metadata and rough projections are not daily executions.
                    columns = (dates, *(quote[k] for k in ("open", "high", "low", "close", "volume")))
                    return columns
                except urllib.error.HTTPError as he:
                    if he.code == 429:  # 限流退避
                        jitter = random.uniform(0.1, 0.5)
                        sleep_t = base_delay * (2 ** attempt) + jitter
                        time.sleep(sleep_t)
                    else:
                        raise
                except Exception:
                    if attempt < max_retries:
                        jitter = random.uniform(0.1, 0.3)
                        time.sleep(base_delay * (2 ** attempt) + jitter)
                    else:
                        raise

        # 嘗試 yfinance 子進程備援
        try:
            from pipelines.tw_technical import _yf_fallback
            return _yf_fallback(symbol, range_)
        except Exception as e:
            raise RuntimeError(f"Yahoo 與 yfinance 備援皆失敗: {e}")

    # ----------------------------------------------------------------------
    # 內部實作：Tertiary (本地持久化快取兜底)
    # ----------------------------------------------------------------------
    def _fetch_tertiary(self, code: str, board_ext: str) -> Optional[Tuple]:
        try:
            return self._bars(self._read_cache(code, board_ext))
        except (OSError, TypeError, ValueError, LookupError):
            return None

    _ALLOWED_INDEX_CODES = frozenset((
        "^TWII", "TWII", "^TWOII", "TWOII", "^GSPC", "^HSI", "^IXIC", "^KS11", "^N225", "^SOX", "^DJI", "^FTSE",
    ))
    _EQUITY_CODE_RE = re.compile(r"^\d{4,6}[A-Z]?$")

    @classmethod
    def _is_writable_cache_code(cls, code: str) -> bool:
        """代號是否允許寫入正式 tw_cache。

        2026-10-11 新增（深度審計 P1-4）：`conftest.py:8` 記載的歷史事故
        （mock 資料寫成 `data/tw_cache/9999_TWO.json`，生產端 tertiary 路由讀到
        103/105 假價格，決策卡全面失真）**從未在執行期修復** —— 唯一的守衛是
        `conftest.py:83-98` 的測試期 `builtins.open` monkeypatch，對正式執行毫無
        保護，且 pytest 只載入 rootdir conftest，任何手動腳本都能再次寫入假快取。
        此處補上真正的執行期硬閘門：非白名單代號一律拒寫並拋錯（不得靜默回 False）。
        """
        c = str(code or "").strip()
        if not c:
            return False
        if c in cls._ALLOWED_INDEX_CODES:
            return True
        return bool(cls._EQUITY_CODE_RE.match(c))

    def write_local_cache(self, code: str, board_ext: str, dates, o, h, l, c, v) -> bool:
        """同步寫入本地三級快取 (原子寫)。回傳是否寫入成功。

        2026-09-30 新增(debug-deep10): 從 _update_local_cache_async 抽出的同步版本,
        供需要「寫完才繼續」的呼叫端 (如 DataProvider 過期快取自動保鮮) 使用。"""
        # 2026-10-11 (P1-4): 執行期代號閘門 —— 嚴禁把任意字串(含 mock 代號)寫成正式快取。
        if not self._is_writable_cache_code(code):
            raise ValueError(
                f"[CACHE SYMBOL GUARD] 拒絕寫入非合法代號的快取檔: {code!r}。"
                f"合法格式為 4~6 位數字(可帶 1 碼字母)或指數白名單；"
                f"此閘門用於防止 mock/測試資料汙染正式 tw_cache(見 9999_TWO.json 事故)。"
            )
        # 2026-10-11 (P1-4): 測試行程嚴禁寫入正式 tw_cache。
        if _running_under_test() and os.path.abspath(str(TW_CACHE_DIR)) == _DEFAULT_PROD_CACHE_DIR:
            raise RuntimeError(
                f"[TEST POLLUTION GUARD] 測試行程禁止寫入正式快取: {code!r} -> {TW_CACHE_DIR}。"
                f"請使用 tmp_path fixture 或 monkeypatch TW_CACHE_DIR。"
            )
        if board_ext not in (".TW", ".TWO") and not (board_ext == "" and code in self._ALLOWED_INDEX_CODES):
            raise ValueError("Invalid cache exchange")
        checked = DataSanitizer.sanitize_ohlcv(dates, o, h, l, c, v)
        if not checked[0] or len(checked[0]) != len(dates):
            return False
        with self._cache_lock:
            return self._store_checked(code, board_ext, checked)

    _cache_lock = threading.Lock()

    def _store_checked(self, code, board_ext, checked) -> bool:
        try:
            p = os.path.join(TW_CACHE_DIR, _cache_name(code, board_ext))
            os.makedirs(TW_CACHE_DIR, exist_ok=True)
            if os.path.isfile(p):
                old = self._read_cache(code, board_ext, primary=True)
                # A short provider response must not erase earlier sessions,
                # corporate action factors or an official exchange history.
                if (old.get("volume_basis", "provider") != "provider" or old.get("price_basis", "raw") != "raw"
                        or any(k in old for k in ("adj_factors", "adj_factor"))
                        or not set(old.get("dates", [])).issubset(checked[0])):
                    return False
            payload = dict(zip(("dates", "o", "h", "l", "c", "v"), checked, strict=True))
            payload.update(sym=validate_cache_identity({}, code, board_ext),
                           updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                           price_basis="raw", volume_basis="provider", volume_unit="shares")
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                    f.flush()
                # Windows transient lock retry
                replaced = False
                for attempt in range(5):
                    try:
                        os.replace(tmp, p)
                        replaced = True
                        break
                    except (PermissionError, OSError):
                        time.sleep(0.02 * (attempt + 1))
                if not replaced:
                    os.replace(tmp, p)
                return True
            # 2026-10-12 修復(深度審計): 裸 BaseException 會把 KeyboardInterrupt/Ctrl-C
            #   一起吞掉並回報「寫入失敗」; 改只攔 Exception, 中斷訊號照常向外傳遞
            #   (tmp 殘檔仍由下方 finally 清除)。
            except Exception:
                return False
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
        except Exception:
            return False

    def _update_local_cache_async(self, code: str, board_ext: str, dates, o, h, l, c, v):
        """異步或安全回寫快取

        2026-10-11 (P1-4): 先過代號閘門。非法代號不得進入背景執行緒 ——
        否則 ValueError 會在 daemon thread 內被吞掉，閘門形同虛設且留下無聲失敗。
        """
        if not self._is_writable_cache_code(code):
            logger.warning(
                f"[CACHE SYMBOL GUARD] 略過非合法代號的快取回寫: {code!r} "
                f"(防 mock/測試資料汙染正式 tw_cache)"
            )
            return
        if _running_under_test() and os.path.abspath(str(TW_CACHE_DIR)) == _DEFAULT_PROD_CACHE_DIR:
            # 測試行程不啟動背景執行緒寫入正式快取（直接呼叫 write_local_cache 仍會拋出硬性 RuntimeError）
            logger.debug("[TEST POLLUTION GUARD] 測試行程略過背景快取寫入: %s", code)
            return
        t = threading.Thread(
            target=self.write_local_cache,
            args=(code, board_ext, dates, o, h, l, c, v),
            daemon=True
        )
        t.start()

    def get_status(self) -> Dict[str, Any]:
        """回傳三級路由器即時狀態與統計"""
        with self._lock:
            return {
                "stats": dict(self._stats),
                "circuits": {
                    "primary": self.breaker_primary.to_dict(),
                    "secondary": self.breaker_secondary.to_dict(),
                    "tertiary": self.breaker_tertiary.to_dict()
                }
            }

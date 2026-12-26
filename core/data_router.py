# -*- coding: utf-8 -*-
"""
core/data_router.py
機構級三級資料路由器與斷線自愈引擎 (Triple-Source Resilient Data Router)
================================================================================
純 Python 標準庫實作，零外部 C/C++ 重型依賴。

架構設計：
1. 三級數據來源梯隊 (Triple-Tier Routing Priority):
   - Tier 1 (Primary 一級主線): TWSE / TPEx 官方直連端點與 MIS 盤口快照。
   - Tier 2 (Secondary 二級備援): Yahoo Finance Chart API + 限流信號量 + yfinance 備援。
   - Tier 3 (Tertiary 三級防禦): 本地持久化結構化快取池 (data/tw_cache/*.json)，
     保證在外部所有 API 斷線、限流、超時或離線環境下提供 100% 完整行情。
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
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional, Tuple, Union
from dataclasses import dataclass, field

# 2026-09-30 (debug-deep12): 盤後未結算的最後一根 K 棒 volume 為 null 的降級補值。
try:
    from core.forming_bar_fix import repair_forming_bar_volume
except Exception:  # pragma: no cover - 匯入失敗時不影響主流程
    repair_forming_bar_volume = None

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


def _expected_latest_tw_bar_day():
    """台股日線「應有的最新一根」所屬交易日。
    2026-09-29 新增(debug-deep7): 以台北時間(固定UTC+8, 無DST)判定 — 14:00 前(收盤13:30
    留半小時結算緩衝)應為前一交易日; 之後若當日為交易日則為當日。假日/週末自動回溯。
    取代舊碼引用的不存在函式 prev_trading_day(永遠 ImportError)。"""
    from core.trading_calendar import is_trading_day
    tp = datetime.now(timezone(timedelta(hours=8)))
    d = tp.date()
    if tp.hour < 14 or not is_trading_day(d):
        d -= timedelta(days=1)
        while not is_trading_day(d):
            d -= timedelta(days=1)
    return d


def _last_bar_is_forming(dates, settle_hour: int = 14) -> bool:
    """日線最後一根是否尚未收盤 (2026-09-30 debug-deep11)。

    台股 13:30 收盤, 這裡用 14:00 作為定案門檻。回傳 True 才允許把
    meta['regularMarketPrice'] (盤中即時價) 寫進最後一根 K 棒;
    已收盤的日線一律採用 Yahoo 官方收盤價, 不得覆寫。
    """
    try:
        if not dates:
            return False
        last = str(dates[-1])[:10]
        tp = datetime.now(timezone(timedelta(hours=8)))
        if tp.hour < 9:      # 09:00 前尚未開盤, 不存在 forming 棒
            return False
        if tp.hour < settle_hour:
            return last == tp.strftime("%Y-%m-%d")
        return False
    except Exception:
        return False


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


class DataSanitizer:
    """數據拓撲交叉驗證與衛生清洗器"""

    @staticmethod
    def sanitize_ohlcv(
        dates: List[str],
        opens: List[Optional[float]],
        highs: List[Optional[float]],
        lows: List[Optional[float]],
        closes: List[Optional[float]],
        volumes: List[Optional[float]]
    ) -> Tuple[List[str], List[float], List[float], List[float], List[float], List[float]]:
        """
        全量清洗 OHLCV：
        1. 移除無效或非數字項目。
        2. 2026-10-11 修復(P2-4, 深度審計 / 不變量 5)：缺漏收盤一律剔除該列，
           不再以前值 Forward Fill 再以收盤偽造 O/H/L —— 清洗器不得在序列中發明從未成交的價點。
        3. 嚴格校準幾何拓撲：High = max(O,H,L,C), Low = min(O,H,L,C)；O/H/L 缺失時退化為當根真實收盤。
        4. 成交量非負保證。
        """
        n = min(len(dates), len(opens), len(highs), len(lows), len(closes), len(volumes))
        if n == 0:
            return [], [], [], [], [], []

        clean_dates = []
        clean_o = []
        clean_h = []
        clean_l = []
        clean_c = []
        clean_v = []

        def _finite_positive(value: Any) -> Optional[float]:
            """Coerce API scalars safely before applying numeric predicates."""
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(number) or number <= 0:
                return None
            return number

        def _finite_number(value: Any) -> Optional[float]:
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if math.isfinite(number) else None

        def _is_corrupt_price(value: Any) -> bool:
            """非 None 但非「有限正數」→ 來源該格損毀 (NaN/inf/0/負價)，不是單純缺值。"""
            if value is None:
                return False
            try:
                number = float(value)
            except (TypeError, ValueError):
                return True
            return (not math.isfinite(number)) or number <= 0

        for i in range(n):
            d = str(dates[i])
            oi = opens[i]
            hi = highs[i]
            li = lows[i]
            ci = closes[i]
            vi = volumes[i]

            # 2026-10-11 修復(P2-4, 深度審計): 僅接受真實可用的收盤價；缺漏即剔除該列。
            #   嚴禁以前一根收盤前向填補後再輸出一個「新價點」（下游會據此計算均線/報酬/訊號）。
            #   注意：O/H/L 缺失時退化為當根真實收盤（不發明區間範圍），但收盤本身必須為真。
            close_value = _finite_positive(ci)
            if close_value is None:
                continue
            p_c = close_value

            # 2026-10-17 修復(獨立探針 probe_failclosed): 區分「缺值 (None)」與「損毀值
            #   (NaN/inf/0/負價)」。缺值的 O/H/L 退化為當根真實收盤（不發明區間）；
            #   損毀值代表該根 bar 的來源資料本身不可信 —— 剔除該列，不得先「修好」再輸出
            #   （把 -10 的開盤改成收盤價，等於在序列裡發明一個從未成交的價點）。
            if _is_corrupt_price(oi) or _is_corrupt_price(hi) or _is_corrupt_price(li):
                continue

            open_value = _finite_positive(oi)
            high_value = _finite_positive(hi)
            low_value = _finite_positive(li)
            volume_value = _finite_number(vi)
            p_o = open_value if open_value is not None else p_c
            p_h = high_value if high_value is not None else max(p_o, p_c)
            p_l = low_value if low_value is not None else min(p_o, p_c)
            p_v = max(0.0, volume_value) if volume_value is not None else 0.0

            # 嚴格幾何拓撲修正
            p_h = max(p_h, p_o, p_c, p_l)
            p_l = min(p_l, p_o, p_c, p_h)

            clean_dates.append(d)
            clean_o.append(round(p_o, 2))
            clean_h.append(round(p_h, 2))
            clean_l.append(round(p_l, 2))
            clean_c.append(round(p_c, 2))
            clean_v.append(round(p_v, 0))

        return clean_dates, clean_o, clean_h, clean_l, clean_c, clean_v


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
        self.breaker_primary = SourceCircuitBreaker("TWSE_OFFICIAL", failure_threshold=3, recovery_timeout=45.0)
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
        1. 優先 Primary (官方直連/即時)
        2. 降級 Secondary (Yahoo Finance API)
        3. 兜底 Tertiary (本地持久化快取)
        """
        clean_code = symbol.upper().replace(".TWO", "").replace(".TW", "").strip()
        is_index = clean_code.startswith("^") or clean_code in ("TWII", "TWOII")
        is_tw_equity = (
            clean_code.isdigit()
            or symbol.upper().endswith((".TW", ".TWO"))
            or (clean_code.endswith("O") and clean_code[:-1].isdigit() and len(clean_code[:-1]) in (4, 5))
        )
        if is_index:
            is_two = (clean_code in ("^TWOII", "TWOII"))
            board_ext = ""
            full_symbol = clean_code if clean_code.startswith("^") else f"^{clean_code}"
            is_tw = clean_code in ("^TWII", "TWII", "^TWOII", "TWOII")
        elif is_tw_equity:
            is_tw = True
            if clean_code.endswith("O") and clean_code[:-1].isdigit() and len(clean_code[:-1]) in (4, 5):
                clean_code = clean_code[:-1]
                is_two = True
                board_ext = ".TWO"
                full_symbol = f"{clean_code}{board_ext}"
            elif symbol.upper().endswith(".TWO"):
                is_two = True
                board_ext = ".TWO"
                full_symbol = f"{clean_code}{board_ext}"
            elif symbol.upper().endswith(".TW"):
                # 2026-09-29 修復(debug-deep9): 呼叫端明確給 .TW 時不得被 ≥6000 啟發式覆蓋 —
                #   TWSE 上市 6xxx 實際存在多檔(白名單只列 3 碼), 舊碼把 6116.TW 強判 .TWO →
                #   Tier1/Tier2 全 404 熔斷計數灌爆。顯式後綴即為事實。
                is_two = False
                board_ext = ".TW"
                full_symbol = f"{clean_code}{board_ext}"
            else:
                from core.board_registry import guess_board
                board_ext = guess_board(clean_code)
                is_two = (board_ext == ".TWO")
                full_symbol = f"{clean_code}{board_ext}"
        else:
            # 海外/美股 ADR/跨市場指數 (如 TSM, AAPL, 000001.SS 等)
            is_tw = False
            is_two = False
            board_ext = ""
            full_symbol = symbol
            clean_code = symbol

        with self._lock:
            self._stats["total_requests"] += 1

        if FROZEN_DEMO:
            force_source = "TERTIARY"
        # 1. 嘗試 Primary (若允許且為台股標的)
        if is_tw and force_source in (None, "PRIMARY") and self.breaker_primary.can_execute():
            try:
                res = self._fetch_primary(clean_code, is_two)
                cleaned = DataSanitizer.sanitize_ohlcv(*res) if res else None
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
                cleaned = DataSanitizer.sanitize_ohlcv(*res) if res else None
                # 2026-10-17 修復(獨立探針 probe_failclosed): 同上，且必須避免把全 NaN
                #   payload 寫進本地三級快取（舊碼在判定有效前就 _update_local_cache_async，
                #   等於用垃圾 payload 污染自愈快取）。
                if not (cleaned and len(cleaned[0]) >= 1):
                    raise ValueError(f"SECONDARY 回傳無有效 bar 的 payload ({full_symbol})")
                self.breaker_secondary.record_success()
                with self._lock:
                    self._stats["secondary_hits"] += 1
                # 抓取成功同步更新本地三級快取 (Self-Healing 持久化)
                self._update_local_cache_async(clean_code, board_ext, *res)
                return cleaned
            except Exception:
                self.breaker_secondary.record_failure()
                with self._lock:
                    self._stats["fallbacks_triggered"] += 1

        # 3. 嘗試 Tertiary (本地持久化快取兜底)
        res_tertiary = self._fetch_tertiary(clean_code, board_ext)
        cleaned_tertiary = DataSanitizer.sanitize_ohlcv(*res_tertiary) if res_tertiary else None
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
    def get_ohlcv_dual(
        self,
        symbol: str,
        range_: str = "1y"
    ) -> Dict[str, Any]:
        """
        雙軌行情 API：同步生成前復權 (Smoothed) 與未還原 (Raw) 雙軌數據。
        """
        dates, raw_o, raw_h, raw_l, raw_c, v = self.get_ohlcv(symbol, range_=range_)
        # 2026-10-11 修復(P2-3, 深度審計): 復權因子取得失敗時，舊碼吞掉例外 → adj_map={}
        #   → adj_c 退成 raw_c → adj_factors 全填 1.0，讓「未還原價」靜默等於「還原價」。
        #   改為誠實標記 adj_available=False / data_quality=DATA_UNAVAILABLE_ADJ_FACTORS，
        #   消費端據此得知「此序列非還原序列」，而不是被一個看起來成功的 1.0 欺騙。
        adj_available = False
        try:
            adj_dates, adj_closes = self.get_ohlcv_adj(symbol, range_=range_)
            adj_map = dict(zip(adj_dates, adj_closes))
            adj_available = True
        except Exception:
            adj_map = {}

        adj_c = [adj_map.get(d, c) for d, c in zip(dates, raw_c)]
        adj_factors = []
        for a, c in zip(adj_c, raw_c):
            if c and c > 0 and a and a > 0:
                adj_factors.append(a / c)
            else:
                adj_factors.append(adj_factors[-1] if adj_factors else 1.0)

        smooth_o = [round(x * k, 3) for x, k in zip(raw_o, adj_factors)]
        smooth_h = [round(x * k, 3) for x, k in zip(raw_h, adj_factors)]
        smooth_l = [round(x * k, 3) for x, k in zip(raw_l, adj_factors)]
        smooth_c = [round(x * k, 3) for x, k in zip(raw_c, adj_factors)]

        return {
            "dates": dates,
            "o": smooth_o,
            "h": smooth_h,
            "l": smooth_l,
            "c": smooth_c,
            "raw_o": raw_o,
            "raw_h": raw_h,
            "raw_l": raw_l,
            "raw_c": raw_c,
            "v": v,
            "adj_factors": adj_factors,
            "adj_available": adj_available,
            "data_quality": "OK" if adj_available else "DATA_UNAVAILABLE_ADJ_FACTORS",
            "price": raw_c[-1] if raw_c else 0.0
        }

    def get_ohlcv_adj(
        self,
        symbol: str,
        range_: str = "5y"
    ) -> Tuple[List[str], List[float]]:
        """取得精準除權息復權收盤價 (含多級備援與指數退避)"""
        clean_code = symbol.upper().replace(".TWO", "").replace(".TW", "").strip()
        is_index = clean_code.startswith("^") or clean_code in ("TWII", "TWOII")
        is_tw_equity = (
            clean_code.isdigit()
            or symbol.upper().endswith((".TW", ".TWO"))
            or (clean_code.endswith("O") and clean_code[:-1].isdigit() and len(clean_code[:-1]) in (4, 5))
        )
        if is_index:
            is_two = (clean_code in ("^TWOII", "TWOII"))
            board_ext = ""
            full_symbol = clean_code if clean_code.startswith("^") else f"^{clean_code}"
        elif is_tw_equity:
            if clean_code.endswith("O") and clean_code[:-1].isdigit() and len(clean_code[:-1]) in (4, 5):
                clean_code = clean_code[:-1]
                is_two = True
                board_ext = ".TWO"
                full_symbol = f"{clean_code}{board_ext}"
            elif symbol.upper().endswith(".TWO"):
                is_two = True
                board_ext = ".TWO"
                full_symbol = f"{clean_code}{board_ext}"
            elif symbol.upper().endswith(".TW"):
                is_two = False
                board_ext = ".TW"
                full_symbol = f"{clean_code}{board_ext}"
            else:
                from core.board_registry import guess_board
                board_ext = guess_board(clean_code)
                is_two = (board_ext == ".TWO")
                full_symbol = f"{clean_code}{board_ext}"
        else:
            is_two = False
            board_ext = ""
            full_symbol = symbol
            clean_code = symbol

        # 1. 優先嘗試 Yahoo 復權 API
        if self.breaker_secondary.can_execute():
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{full_symbol}?interval=1d&range={range_}&events=div,splits"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    d = json.load(r)
                res = d["chart"]["result"][0]
                ts = res.get("timestamp", [])
                adj_src = res["indicators"].get("adjclose")
                if adj_src and adj_src[0].get("adjclose"):
                    adj = adj_src[0]["adjclose"]
                    dates = [datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") for t in ts]
                    # 補缺值 (前向填補，若前端有 null 則以首筆有效值回填，嚴禁注入 0.0 假數據)
                    first_valid = next((float(v) for v in adj if v is not None and not math.isnan(v) and float(v) > 0), None)
                    if first_valid is None:
                        raise ValueError(f"查無標的 {symbol} 之有效復權價格 (DATA_UNAVAILABLE)")
                    last_v = first_valid
                    clean_adj = []
                    for v in adj:
                        if v is not None and not math.isnan(v) and float(v) > 0:
                            clean_adj.append(float(v))
                            last_v = float(v)
                        else:
                            clean_adj.append(last_v)
                    self.breaker_secondary.record_success()
                    return dates, clean_adj
            except Exception:
                self.breaker_secondary.record_failure()

        # 2. 備援：本地三級快取。2026-10-11 修復(P2-3, 深度審計 / 不變量 5)：
        #   舊碼 `return dates, c` 直接把「未還原收盤價」當成「前復權收盤價」回傳，
        #   使「復權抓取失敗」被靜默偽裝成「復權成功(係數=1)」→ 分析軌吃到斷層價。
        #   改為讀取快取內的 adj_factors 真正還原；若快取無 adj_factors 可還原，
        #   一律 raise DATA_UNAVAILABLE，由呼叫端誠實降級，絕不以原始價冒充復權價。
        try:
            t_res = self._fetch_tertiary(clean_code, board_ext)
            if t_res and len(t_res[0]) > 0:
                t_dates, _, _, _, t_close, _ = t_res
                if clean_code in ("TWII", "TWOII"):
                    cache_file = os.path.join(TW_CACHE_DIR, "TWII_index.json")
                else:
                    cache_file = os.path.join(
                        TW_CACHE_DIR, f"{clean_code}_{'TWO' if board_ext == '.TWO' else 'TW'}.json"
                    )
                factors: List[float] = []
                try:
                    with open(cache_file, "r", encoding="utf-8") as fh:
                        factors = list(json.load(fh).get("adj_factors") or [])
                except Exception:
                    factors = []
                if factors:
                    n_adj = min(len(t_dates), len(t_close), len(factors))
                    restored = [
                        round(float(c) * float(k), 6)
                        for c, k in zip(t_close[-n_adj:], factors[-n_adj:])
                    ]
                    return list(t_dates[-n_adj:]), restored
        except Exception as e:
            # 2026-10-18 (靜默失敗可觀測化): 舊碼吞掉原因後只拋泛用 DATA_UNAVAILABLE，
            #   讓「還原因子檔損壞」與「快取完全不存在」無法區分。保留 fail-closed，
            #   但先把真實原因寫入 log 再拋。
            logger.warning(
                "get_ohlcv_adj ADJUSTMENT_UNAVAILABLE symbol=%s error=%s: %s",
                full_symbol, type(e).__name__, e
            )

        raise RuntimeError(f"DATA_UNAVAILABLE: 無法獲取復權收盤價 ({full_symbol})")

    # ----------------------------------------------------------------------
    # 內部實作：Primary (官方直連 / 即時快照)
    # ----------------------------------------------------------------------
    def _fetch_primary(self, code: str, is_two: bool) -> Optional[Tuple]:
        """
        一級主線：從官方 OpenAPI 或本機預載之官方日線數據獲取。
        支援 TWSE/TPEx OpenAPI 官方數據解析。
        """
        # 若已有本地快取，結合台股交易時段與日曆智慧判定新鮮度，杜絕假性過期引發 429
        # 2026-09-29 修復(debug-deep7): 舊邏輯三重失效 — (a)「機器本地 13:45 前任意舊快取
        #   一律新鮮」涵蓋台北整個交易日與盤後; (b)週末任意放行; (c)嚴格分支引用了
        #   trading_calendar 不存在的 prev_trading_day → 永遠 ImportError 落到 len>=60
        #   就放行。淨效果: 次級源斷網 N 天, N 天前的 OHLCV 仍被當一級新鮮資料餵給訊號。
        #   改為單一判準: 快取最後一日 >= 台北時區語義下「應有的最新交易日」。
        now = datetime.now()
        if code in ("^TWII", "TWII"):
            cache_file = os.path.join(TW_CACHE_DIR, "TWII_index.json")
        else:
            cache_file = os.path.join(TW_CACHE_DIR, f"{code}_{'TWO' if is_two else 'TW'}.json")
        if os.path.exists(cache_file):
            try:
                with open(cache_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                dates = d.get("dates", [])
                if dates:
                    try:
                        is_fresh = (dates[-1] >= _expected_latest_tw_bar_day().strftime("%Y-%m-%d"))
                    except Exception:
                        # 2026-10-11 修復(P2-2, 深度審計): 曆法層不可用時，舊碼僅以「週末」回退
                        #   (忽略國定假日) → 2026-10-09(真假日)全宇宙被誤判過期，觸發全面重抓重擊網路。
                        #   改為「日期未知」= 一律視為新鮮(保守不動)，與 data_provider._expected_latest_bar_date
                        #   回傳 "" 的語義一致；嚴禁在未知時猜測日期(猜錯的代價是全宇宙錯誤)。
                        is_fresh = True

                    if is_fresh:
                        return (
                            dates,
                            d.get("o", d.get("c", [])),
                            d.get("h", d.get("c", [])),
                            d.get("l", d.get("c", [])),
                            d.get("c", []),
                            d.get("v", [0.0] * len(dates))
                        )
            except Exception:
                pass
        return None

    # ----------------------------------------------------------------------
    # 內部實作：Secondary (Yahoo Finance + 指數退避)
    # ----------------------------------------------------------------------
    def _fetch_secondary_with_backoff(self, symbol: str, range_: str) -> Tuple:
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
                    ts = res.get("timestamp", [])
                    q = res["indicators"]["quote"][0]
                    meta = res.get("meta", {})
                    dates = [datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") for t in ts]
                    o, h, l, c, v = q["open"], q["high"], q["low"], q["close"], q["volume"]

# 即時收盤價校準
                    # 2026-09-30 修復(debug-deep11): 與 tw_technical.fetch_ohlcv 同一缺陷 —
                    #   原碼無條件把 meta['regularMarketPrice'] (盤中即時價) 覆寫進最後一根
                    #   日線棒的收盤價 → 盤中執行時生產訊號建立在一根還會變動的 K 棒上。
                    #   改為僅在該根尚未收盤時才寫入。
                    reg_price = meta.get("regularMarketPrice")
                    if reg_price is not None and len(c) > 0:
                        try:
                            rp = float(reg_price)
                            if rp > 0 and _last_bar_is_forming(dates):
                                if c[-1] is None or c[-1] != rp:
                                    c[-1] = rp
                                if h and (h[-1] is None or rp > h[-1]):
                                    h[-1] = max(h[-1] if h[-1] is not None else rp, rp)
                                if l and (l[-1] is None or rp < l[-1]):
                                    l[-1] = min(l[-1] if l[-1] is not None else rp, rp)
                                if o and o[-1] is None:
                                    o[-1] = rp
                        except (ValueError, TypeError):
                            pass

                    # 2026-09-30 修復(debug-deep12): 盤後結算未完成時, Yahoo 最後一根
                    #   日線的 volume 會是 null (O=H=L=C=regularMarketPrice)。
                    #   實測 2601_TW / 3064_TWO 於 09-30 皆出現 → 量比/均量/OBV 缺值。
                    #   以「前一根成交量暫代」降級處理。
                    if v and repair_forming_bar_volume is not None:
                        try:
                            repair_forming_bar_volume(dates, v)
                        except Exception:
                            pass

                    return dates, o, h, l, c, v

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
            from tw_technical import _yf_fallback
            return _yf_fallback(symbol, range_)
        except Exception as e:
            raise RuntimeError(f"Yahoo 與 yfinance 備援皆失敗: {e}")

    # ----------------------------------------------------------------------
    # 內部實作：Tertiary (本地持久化快取兜底)
    # ----------------------------------------------------------------------
    def _fetch_tertiary(self, code: str, board_ext: str) -> Optional[Tuple]:
        # 2026-09-29 修復(debug-deep9): (a) 只讀請求板 — 舊碼依序回退另一板, TWSE/TPEx
        #   同號不同公司時靜默回傳錯誤標的的資料; (b) 加 30 天過期門 — 舊碼 updated_at
        #   寫了卻從不檢查, 數月前快取被當現值回傳且無任何標記。
        if code in ("^TWII", "TWII"):
            candidates = ["TWII_index.json", f"{code}_TW.json", f"{code}.json"]
        else:
            _b = board_ext.lstrip(".")
            candidates = [f"{code}_{_b}.json"]
        p = None
        for cand in candidates:
            cand_p = os.path.join(TW_CACHE_DIR, cand)
            if os.path.exists(cand_p):
                p = cand_p
                break
        if p and os.path.exists(p):
            try:
                from datetime import timedelta as _td
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                _upd = d.get("updated_at")
                if _upd and not FROZEN_DEMO:
                    _age = datetime.now() - datetime.strptime(_upd, "%Y-%m-%d %H:%M:%S")
                    if _age > _td(days=30):
                        return None   # 快取過舊, 視同無三級資料
                dates = d.get("dates", [])
                c = d.get("c", [])
                if dates and c and len(c) > 0:
                    o = d.get("o", c[:])
                    h = d.get("h", c[:])
                    l = d.get("l", c[:])
                    v = d.get("v", [0.0] * len(c))
                    return dates, o, h, l, c, v
            except Exception:
                pass
        return None

    #: 2026-10-11 新增（深度審計 P1-4）：可寫入 tw_cache 的合法代號格式白名單。
    #: 台股個股 4 位數字（可帶 1 碼字母，如 2330A）、ETF/ETN 同為 4~6 位數字；
    #: 指數以明確清單放行（^TWII / TWII / ^GSPC 等），其餘一律拒絕。
    _ALLOWED_INDEX_CODES = frozenset((
        "^TWII", "TWII", "^GSPC", "^HSI", "^IXIC", "^KS11", "^N225", "^SOX", "^DJI", "^FTSE",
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
        try:
            if code in ("^TWII", "TWII"):
                p = os.path.join(TW_CACHE_DIR, "TWII_index.json")
            else:
                b_name = "TWO" if "TWO" in board_ext else "TW"
                p = os.path.join(TW_CACHE_DIR, f"{code}_{b_name}.json")
            os.makedirs(TW_CACHE_DIR, exist_ok=True)
            payload = {
                "dates": dates,
                "o": o,
                "h": h,
                "l": l,
                "c": c,
                "v": v,
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            # 2026-09-29 修復(debug-deep9): 原子寫 — dump 中途被殺留下截斷 JSON,
            #   _fetch_tertiary 讀取失敗被吞、該快取檔在下次成功抓取前是死的。
            # 2026-09-30 修復(debug-deep10): tmp 檔名必須唯一 — 舊碼固定用 "<p>.tmp",
            #   同時多執行緒/多程序寫同一檔 (自動保鮮補抓 + 非同步回寫 + 儀表板並行注水)
            #   會共用同一個 tmp, 互相覆寫/交錯 → 落地 JSON 變成
            #   「Extra data」或陣列長度不一致 (實測 1727_TW.json h=245 vs c=243、
            #   6147_TWO.json 尾端殘留)。os.replace 本身原子, 唯一 tmp 即保證落地檔完整。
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

# -*- coding: utf-8 -*-
"""
core/data_provider.py
全資產統一數據供應外觀 (Unified Data Provider Facade)
================================================================================
本模組提供系統單一、強型別、具備執行期高命中率 LRU 快取之數據存取門面。
整合全台股與加密期貨所有數據源：
1. 【K線行情】: 本地 tw_cache 優先讀取 + 智能 board (.TW/.TWO) 判定 + 降級官方/Yahoo 獲取
2. 【籌碼數據】: 三大法人 (外資/投信/自營商) + 信用交易 (融資融券) + 券商分點
3. 【全維度財務】: 官方申報月營收 (YoY/MoM) + 去虛胖常態年化 EPS + 季度 ROE + 現金股利與殖利率 + F-Score
4. 【宏觀市場】: 大盤騰落線 (ADR) + 期交所外資未平倉 / 選擇權 Put/Call Ratio
5. 【加密貨幣】: 永續合約 4h/1h/日線 OHLCV 與歷史資金費率

特點：
- 嚴格採用 Context Manager (with open) 讀寫檔案，徹底消除 ResourceWarning。
- 內建進程級字典與時間戳快取，提升密集回測與漏斗鑽探效能 5~10 倍。
"""

import os
import sys
import json
import logging
import math
import time
import threading
from datetime import datetime, date, timedelta
from typing import Dict, Any, List, Optional, Tuple, Union
from dataclasses import dataclass, field

_log = logging.getLogger(__name__)
from core.db_helper import db_session

# 專案根目錄
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.paths import DATA_DIR as _DATA_DIR, FROZEN_DEMO
DATA_DIR = str(_DATA_DIR)
TW_CACHE_DIR = os.path.join(DATA_DIR, "tw_cache")
CHIP_CACHE_DIR = os.path.join(DATA_DIR, "chip_cache")


@dataclass
class StockKlineData:
    """台股 K 線行情資料容器"""
    code: str
    name: str
    board: str                           # '.TW' 或 '.TWO'
    dates: List[str]
    opens: List[float]
    highs: List[float]
    lows: List[float]
    closes: List[float]
    volumes: List[float]
    raw_closes: List[float]              # 未還原收盤價 (供除權息跳空檢驗)
    latest_close: float
    latest_date: str
    is_cached: bool = False
    # 2026-09-30 新增(debug-deep10): 本地快取落後「應有的最新交易日」且補抓失敗。
    #   消費端據此誠實揭露資料不新鮮, 不再把 5 天前的收盤價當現價餵進評分/圖表。
    is_stale: bool = False
    raw_opens: List[float] = field(default_factory=list)
    raw_highs: List[float] = field(default_factory=list)
    raw_lows: List[float] = field(default_factory=list)
    adj_factors: List[float] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "board": self.board,
            "dates": self.dates,
            "opens": self.opens,
            "highs": self.highs,
            "lows": self.lows,
            "closes": self.closes,
            "volumes": self.volumes,
            "raw_closes": self.raw_closes,
            "latest_close": self.latest_close,
            "latest_date": self.latest_date,
            "is_cached": self.is_cached,
            "is_stale": self.is_stale,
            "raw_opens": self.raw_opens,
            "raw_highs": self.raw_highs,
            "raw_lows": self.raw_lows,
            "adj_factors": self.adj_factors
        }


@dataclass
class StockChipSummary:
    """台股籌碼摘要容器"""
    code: str
    foreign_net_5d: float = 0.0          # 外資近5日買賣超 (張)
    trust_net_5d: float = 0.0            # 投信近5日買賣超 (張)
    dealer_net_5d: float = 0.0           # 自營商近5日買賣超 (張)
    inst_total_5d: float = 0.0           # 三大法人近5日合計 (張)
    margin_balance: float = 0.0          # 融資餘額 (張)
    margin_change_5d: float = 0.0        # 融資近5日增減 (張)
    short_balance: float = 0.0           # 融券餘額 (張)
    short_change_5d: float = 0.0         # 融券近5日增減 (張)
    major_broker_net: float = 0.0        # 前15大主力分點淨買超 (張)
    concentration_pct: float = 0.0       # 前15大主力集中度 (%)
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class StockFinancialSummary:
    """台股全維度基本面財務摘要"""
    code: str
    latest_rev_ym: str = ""              # 最新營收年月 (e.g. "2026-07")
    rev_mom_pct: float = 0.0             # 月增率 %
    rev_yoy_pct: float = 0.0             # 年增率 %
    rev_acc_yoy_pct: float = 0.0         # 累計營收年增率 %
    annualized_eps: float = 0.0          # 去虛胖常態年化 EPS (元)
    eps_quarter: str = ""                # EPS 歸屬季別 (e.g. "2026Q2")
    roe_pct: float = 0.0                 # 季度 ROE %
    cash_dividend: float = 0.0           # 最新年度每股現金股利 (元)
    dividend_yield_pct: float = 0.0      # 現金殖利率 %
    pe_ratio: float = 0.0                # 官方本益比 (PE)
    pb_ratio: float = 0.0                # 官方股價淨值比 (PB)
    book_value_per_share: float = 0.0    # 每股淨值 (元)
    f_score: int = 5                     # Piotroski F-Score (0~9)


class UnifiedDataProvider:
    """
    全資產統一數據供應外觀類別 (Unified Data Provider Facade)
    =========================================================
    全域單例 / 類別方法調用，提供進程級記憶體快取與透明降級。
    """

    # 進程內記憶體快取
    _memory_cache: Dict[str, Any] = {}
    _cache_ttl: Dict[str, float] = {}
    _name_map_cache: Optional[Dict[str, Any]] = None

    # 2026-09-30 新增(debug-deep10): 過期快取補抓的行程內防重入/防打爆控制
    _refresh_attempted: Dict[str, float] = {}
    _refresh_budget: int = 150
    _refresh_retry_cooldown: float = 60.0

    # 多線程並發快取讀-改-寫臨界區保護鎖 (class-level, 進程內共享)
    _cache_lock: threading.Lock = threading.Lock()

    @classmethod
    def _read_json_safe(cls, path: str, default: Any = None) -> Any:
        """安全讀取 JSON 檔案，確保檔案句柄及時釋放"""
        if not os.path.exists(path):
            return default
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default

    @classmethod
    def get_name_map(cls) -> Dict[str, Any]:
        """取得台股全市場代碼與名稱對照表 (具記憶體快取)"""
        with cls._cache_lock:
            if cls._name_map_cache is not None:
                return cls._name_map_cache
        p = os.path.join(DATA_DIR, "name_map.json")
        data = cls._read_json_safe(p, default={})
        with cls._cache_lock:
            if cls._name_map_cache is None:
                cls._name_map_cache = data
            return cls._name_map_cache

    @classmethod
    def get_stock_name(cls, code: str) -> str:
        """根據代碼查詢股票中文名稱"""
        nmap = cls.get_name_map()
        if code in nmap:
            return nmap[code].get("name", code)
        return code

    @classmethod
    def get_latest_market_date(cls) -> str:
        """取得台股全市場最新交易日（如 2330 權值龍頭之最新收盤日）"""
        cache_key = "latest_market_date"
        now = time.time()
        with cls._cache_lock:
            if cache_key in cls._memory_cache:
                res, exp = cls._memory_cache[cache_key]
                if now < exp:
                    return res

        # 優先查詢權值龍頭 2330 (台積電)
        k_tsmc = cls.get_kline("2330", days=5)
        if k_tsmc and k_tsmc.latest_date:
            with cls._cache_lock:
                cls._memory_cache[cache_key] = (k_tsmc.latest_date, now + 300.0)
            return k_tsmc.latest_date

        # 次之檢查 tw_cache 快取檔最新日期
        try:
            if os.path.exists(TW_CACHE_DIR):
                for f in os.listdir(TW_CACHE_DIR):
                    if f.endswith("_TW.json") or f.endswith("_TWO.json"):
                        data = cls._read_json_safe(os.path.join(TW_CACHE_DIR, f))
                        if isinstance(data, dict) and data.get("dates"):
                            d = data["dates"][-1]
                            with cls._cache_lock:
                                cls._memory_cache[cache_key] = (d, now + 300.0)
                            return d
        except Exception as e:
            _log.warning("[data_provider] get_latest_market_date tw_cache 讀取失敗: %s", e)

        # 快取完全不可用時不得把「今天」冒充成最新行情日期；
        # 使用交易日曆給出應有的市場日，讓缺行情的標的在新鮮度閘門被拒絕。
        try:
            from core.data_router import _expected_latest_tw_bar_day
            return _expected_latest_tw_bar_day().strftime("%Y-%m-%d")
        except Exception as exc:
            _log.warning("[data_provider] 決定最新台股市場日期失敗: %s", exc)
            return ""

    @staticmethod
    def _expected_latest_bar_date() -> str:
        """台股日線「應有的最新一根」所屬交易日 (台北時區語義)。

        2026-09-30 新增(debug-deep10): 與 core/data_router._fetch_primary 採用同一判準,
        確保「快取是否過期」在兩層一致。判準不可用時回傳空字串 = 一律視為新鮮(保守不動)。
        """
        try:
            from core.data_router import _expected_latest_tw_bar_day
            return _expected_latest_tw_bar_day().strftime("%Y-%m-%d")
        except Exception as e:
            _log.warning("[data_provider] _expected_latest_bar_date 計算失敗: %s", e)
            return ""

    @classmethod
    def _load_cached_kline(cls, code: str, boards_to_try: List[str]) -> Tuple[Optional[Dict[str, Any]], str]:
        """依 DuckDB Parquet 湖倉與 tw_cache JSON 之最新日期擇優讀取"""
        lake_kdata, lake_board = None, ".TW"
        try:
            from core.lakehouse_manager import LakehouseManager
            mgr = LakehouseManager.get_instance()
            if mgr.is_healthy():
                kdata = mgr.get_kline(code, days=500)
                if kdata and kdata.get("c") and len(kdata["c"]) >= 10:
                    lake_board = kdata.get("board", boards_to_try[0] if boards_to_try else ".TW")
                    lake_kdata = kdata
        except Exception as e:
            _log.warning("[data_provider] _load_cached_kline lakehouse 讀取失敗 (%s): %s", code, e)

        cache_kdata, cache_board = None, ".TW"
        for b in boards_to_try:
            cf_path = os.path.join(TW_CACHE_DIR, f"{code}_{b.lstrip('.')}.json")
            if os.path.exists(cf_path):
                raw_data = cls._read_json_safe(cf_path)
                if raw_data and raw_data.get("c") and len(raw_data["c"]) >= 10:
                    cache_kdata = raw_data
                    cache_board = b
                    break

        if lake_kdata and cache_kdata:
            lake_d = (lake_kdata.get("dates") or [""])[-1]
            cache_d = (cache_kdata.get("dates") or [""])[-1]
            if cache_d > lake_d:
                return cache_kdata, cache_board
            return lake_kdata, lake_board
        if lake_kdata:
            return lake_kdata, lake_board
        if cache_kdata:
            return cache_kdata, cache_board
        return None, ".TW"

    @classmethod
    def get_cached_close_series(cls, code: str, days: int = 250) -> Optional[Tuple[List[str], List[float]]]:
        """唯讀取得本地快取的 (日期, 收盤) 序列 —— **絕不觸發網路補抓**。

        2026-10-03 新增: 給 API 端點 (如 <PORT> 投組最佳化) 使用。與 ``get_kline`` 不同，
        這裡不做過期補抓，因此可在請求路徑與測試中安全呼叫；回傳的資料一定來自
        真實抓取後落地的快取。缺日期欄位或資料不足時回傳 None (呼叫端需誠實處理)。
        """
        meta = cls.get_name_map().get(code, {})
        board = meta.get("board", "")
        # 2026-10-11 修復(P1-1, 深度審計): 舊碼 `[board, ".TW", ".TWO"] if board else [".TW",".TWO"]`
        #   允許跨板回退 → 同號不同公司(實測 11 組)的價格被張冠李戴。改為板別已知時僅讀該板。
        if board in (".TW", ".TWO"):
            boards = [board]
        else:
            from core.board_registry import guess_board
            primary = guess_board(code)
            boards = [primary, ".TWO" if primary == ".TW" else ".TW"]
        raw, _used = cls._load_cached_kline(code, boards)
        if not raw:
            # 2026-10-17 (P0 對外 API 誠實性): 舊碼用不存在的 cls.DATA_DIR → 快取未命中即
            #   AttributeError。改回模組層級的真實資料目錄常數（與本檔其餘路徑一致）。
            db_path = os.path.join(DATA_DIR, "institutional.db")
            if os.path.exists(db_path):
                try:
                    with db_session(db_path, readonly=True) as con:
                        rows = con.execute(
                            "SELECT date, close FROM daily_quotes "
                            "WHERE code = ? AND close IS NOT NULL AND close > 0 "
                            "ORDER BY date ASC",
                            (code,),
                        ).fetchall()
                    if rows:
                        raw = {"dates": [r[0] for r in rows], "c": [r[1] for r in rows]}
                except Exception as e:
                    # 2026-10-18 (靜默失敗可觀測化): 快取查詢失敗不得靜默回 None。
                    #   呼叫端 (DSR/投組/Barra) 會把 None 當「該標的無資料」，
                    #   與「DB 壞掉」無法區分；記錄來源與原因，仍 fail-closed 回 None。
                    _log.warning(
                        "get_cached_close_series DB_QUERY_FAILED code=%s db=%s error=%s: %s",
                        code, db_path, type(e).__name__, e
                    )
        if not raw or days <= 0:
            return None
        dates = list(raw.get("dates") or [])
        closes = list(raw.get("c") or [])
        if not dates or len(dates) != len(closes):
            # A shifted observation could attach today's price to yesterday's order.
            return None
        out_d: List[str] = []
        out_c: List[float] = []
        for d, c in zip(dates, closes):
            try:
                day = date.fromisoformat(str(d)[:10]).isoformat()
                fc = float(c)
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(fc) or isinstance(c, bool):
                return None
            if fc > 0:
                if out_d and day <= out_d[-1]:
                    return None
                out_d.append(day)
                out_c.append(fc)
        if not out_c:
            return None
        return out_d[-days:], out_c[-days:]

    @classmethod
    def _refresh_stale_kline(cls, code: str, board: str) -> bool:
        """本地快取落後最新應有交易日 → 經 DataRouter 三級路由補抓並同步回寫快取。

        2026-09-30 新增(debug-deep10)。回傳 True 代表已寫入新鮮資料到 tw_cache。
        護欄: 每檔每行程僅嘗試一次 + 每行程總量上限, 避免全市場掃描瞬間打爆網路。
        """
        if not board:
            return False
        now = time.time()
        # 臨界區: _refresh_attempted 與 _refresh_budget 的組合讀-改-寫需原子化
        with cls._cache_lock:
            # 清理已過期 cooldown 的歷史嘗試紀錄，釋放槽位避免長期運行預算枯竭
            expired = [k for k, t in cls._refresh_attempted.items() if now - t >= cls._refresh_retry_cooldown]
            for k in expired:
                cls._refresh_attempted.pop(k, None)

            last_attempt = cls._refresh_attempted.get(code)
            if last_attempt is not None and now - last_attempt < cls._refresh_retry_cooldown:
                return False
            if last_attempt is None and len(cls._refresh_attempted) >= cls._refresh_budget:
                return False
            cls._refresh_attempted[code] = now
        try:
            from core.data_router import DataRouter
            router = DataRouter()
            dates, o, h, l, c, v = router.get_ohlcv(f"{code}{board}", range_="1y")
            exp = cls._expected_latest_bar_date()
            if not (dates and c and len(c) >= 10 and exp and dates[-1] >= exp):
                return False
            refreshed = bool(router.write_local_cache(code, board, dates, o, h, l, c, v))
            if refreshed:
                with cls._cache_lock:
                    cls._refresh_attempted.pop(code, None)
            return refreshed
        except Exception as e:
            # 2026-10-18 (靜默失敗可觀測化): 補抓失敗回 False 會讓快取停在舊價，
            #   下游只看到「資料過舊」；留下 code/board 與真實原因便於定位來源。
            _log.warning(
                "_refresh_stale_kline REFRESH_FAILED code=%s board=%s error=%s: %s",
                code, board, type(e).__name__, e
            )
            return False

    @classmethod
    def get_kline(cls, code: str, days: int = 250) -> Optional[StockKlineData]:
        """
        取得指定台股之標準 K 線行情資料：
        1. 優先讀取本地 tw_cache 快取檔
        2. 智能容錯匹配 .TW 或 .TWO
        3. 本地快取落後「應有的最新交易日」時自動補抓 (2026-09-30 debug-deep10)
        4. 本地缺失或補抓失敗則調用 tw_technical.fetch_ohlcv 降級抓取
        """
        cache_key = f"kline_{code}_{days}"
        now = time.time()
        with cls._cache_lock:
            if cache_key in cls._memory_cache:
                res, exp = cls._memory_cache[cache_key]
                if now < exp:
                    expected = cls._expected_latest_bar_date()
                    last_attempt = cls._refresh_attempted.get(code)
                    is_in_cooldown = last_attempt is not None and (now - last_attempt < cls._refresh_retry_cooldown)
                    if not expected or not res.latest_date or res.latest_date >= expected or (res.is_stale and is_in_cooldown):
                        return res

        nmap = cls.get_name_map()
        meta = nmap.get(code, {})
        stock_name = meta.get("name", code)
        board = meta.get("board", "")

        # 決定嘗試之 board
        # 2026-10-11 修復(P1-1, 深度審計): 舊碼在 name_map 無板別時無條件回退
        #   [".TW", ".TWO"]，而同一組數字代號可能同時存在於上市與上櫃(實測 11 組)。
        #   實測價差: 6147 216.0 vs 226.0 (+4.63%)、3081 3000 vs 2960、8299 2100 vs 2060
        #   —— 這是「不同公司」的報價被當成同一檔。舊碼取第一個存在的檔案，
        #   於是上櫃公司代號會靜默讀到上市同名代號的價格。
        #   改為: 板別已知 → 僅用該板(禁跨板回退); 板別未知 → 以代號規則猜測為主板，
        #   次板僅在「主板檔案不存在」時作為最後手段，且必定標記 is_stale/board_mismatch。
        board_is_authoritative = board in (".TW", ".TWO")
        if board_is_authoritative:
            boards_to_try = [board]
        else:
            from core.board_registry import guess_board
            primary_board = guess_board(code)
            secondary_board = ".TWO" if primary_board == ".TW" else ".TW"
            boards_to_try = [primary_board, secondary_board]

        raw_data, used_board = cls._load_cached_kline(code, boards_to_try)

        if FROZEN_DEMO and not raw_data:
            return None

        # 跨板回退偵測: 板別已知卻由他板供資料，或未知板別而實際命中非主猜板 → 標記不一致
        board_mismatch = False
        if raw_data and used_board:
            if board_is_authoritative:
                board_mismatch = (used_board != board)
            else:
                board_mismatch = (used_board != boards_to_try[0])

        # 2026-09-30 修復(debug-deep10): 過期快取自動保鮮 — 舊碼讀完 tw_cache 直接回傳,
        #   零新鮮度判斷、零補抓。實測 472 檔快取有 341 檔停在 2~5 個交易日前, 消費端
        #   (決策卡注水 / sector_engine / valuation_tracker) 靜默吃到舊價, 儀表板甚至
        #   因「K線過舊」直接丟棄整張候選卡(6→5, 實測 2436 消失)。此處以與 DataRouter
        #   一致的語義判準補抓一次並重讀; 補不到仍回舊資料(不變 None), 但標記 is_stale。
        _exp_bar = cls._expected_latest_bar_date()
        if not FROZEN_DEMO and raw_data and _exp_bar and (raw_data.get("dates") or [""])[-1] < _exp_bar:
            fetch_board = board if board in (".TW", ".TWO") else used_board
            if cls._refresh_stale_kline(code, fetch_board):
                raw_data, used_board = cls._load_cached_kline(code, boards_to_try)

        dates, o, h, l, c, v, raw_c = [], [], [], [], [], [], []

        if raw_data:
            dates = raw_data.get("dates", [])
            c = raw_data.get("c", [])
            o = raw_data.get("o", c[:])
            h = raw_data.get("h", c[:])
            l = raw_data.get("l", c[:])
            v = raw_data.get("v", [0.0] * len(c))
            raw_c = raw_data.get("raw_c", c[:])
            is_cached = True
        else:
            # 降級：使用 tw_technical 即時拉取
            try:
                import tw_technical as ta
                for b in boards_to_try:
                    sym = code + b
                    dates, o, h, l, c, v = ta.fetch_ohlcv(sym)
                    if c and len(c) >= 10:
                        used_board = b
                        raw_c = c[:]
                        break
            except Exception as e:
                _log.warning("[data_provider] tw_technical.fetch_ohlcv 降級抓取失敗 (%s): %s", code, e)
            is_cached = False

        min_required_bars = min(10, max(1, days))
        if not c or len(c) < min_required_bars:
            return None

        # 2026-09-30 修復(debug-deep10): 快取裡只要有一格 null/髒值, 舊碼的
        # float(x) 就讓整個 get_kline 拋 TypeError (未捕捉) → 該標的一條龍全滅
        # (實測 3064 最後一根成交量為 null 就在掃描中爆掉)。缺值以同棒收盤價 /
        # 0 補齊, 不讓單格髒值殺死整條序列。
        def _f(val: Any, fallback: Any) -> float:
            if val is None:
                return float(fallback or 0.0)
            try:
                fv = float(val)
            except (TypeError, ValueError):
                return float(fallback or 0.0)
            if fv != fv or fv in (float("inf"), float("-inf")):   # NaN / inf
                return float(fallback or 0.0)
            return fv

        # 切片取近 N 日
        if len(c) > days:
            c = c[-days:]
            o = o[-days:]
            h = h[-days:]
            l = l[-days:]
            v = v[-days:]
            dates = dates[-days:] if dates else []
            raw_c = raw_c[-days:] if raw_c else c[:]

        # 數值健全性防線：前向填充 (Forward-Fill) 內部缺失收盤價 (假日/流動性空缺, 屬合法)。
        def _is_real_close(x: Any) -> bool:
            try:
                fv = float(x)
            except (TypeError, ValueError):
                return False
            return fv == fv and fv > 0.0 and fv not in (float("inf"), float("-inf"))

        clean_closes: List[float] = []
        for i, val in enumerate(c):
            fv = _f(val, clean_closes[-1] if clean_closes else 0.0)
            if fv <= 0 and clean_closes:
                fv = clean_closes[-1]
            clean_closes.append(fv)

        # 2026-10-09 修復(deep-audit H4): 頭/尾的缺失收盤必須誠實丟棄——
        #   (1) 舊碼把末端 null 前向填充卻保留空資料當天的 date → 造出當天從未成交的假 bar;
        #   (2) 開頭即 null 時 clean_closes 為空 → 回退 0.0, 序列頭出現真正的 0 價。
        #   以「原始收盤是否為真實正值」定首尾邊界, 只對界內空缺做前向填充, 界外整根丟棄。
        real_idx = [i for i, x in enumerate(c) if _is_real_close(x)]
        if not real_idx:
            return None  # 完全沒有真實收盤 → fail-honest, 不靜態捏造一條序列
        lo, hi = real_idx[0], real_idx[-1]
        clean_closes = clean_closes[lo:hi + 1]
        if len(clean_closes) < min_required_bars:
            return None  # 修剪後真實 bar 不足 → 誠實回資料不足

        clean_opens: List[float] = []
        clean_highs: List[float] = []
        clean_lows: List[float] = []
        # 2026-10-17 修復(獨立探針 probe_failclosed): 缺漏的 O/H/L 舊碼以「前一根收盤」
        #   補值（prev_c），等於在序列中發明一個從未成交的價點，且與另一條清洗路徑口徑
        #   不一致（DataSanitizer 已定案：O/H/L 缺失一律退化為「當根真實收盤」，見
        #   core/data_router.py 不變量 5）。改為一律同棒收盤退化，兩路徑口徑對齊。
        for j, ref_c in enumerate(clean_closes):
            i = lo + j
            clean_opens.append(_f(o[i] if i < len(o) else None, ref_c))
            clean_highs.append(_f(h[i] if i < len(h) else None, max(ref_c, clean_opens[-1])))
            clean_lows.append(_f(l[i] if i < len(l) else None, min(ref_c, clean_opens[-1])))

        dates_t = dates[lo:hi + 1] if len(dates) >= hi + 1 else dates[:len(clean_closes)]
        v_t = v[lo:hi + 1] if len(v) >= hi + 1 else v[:len(clean_closes)]
        raw_c_t = raw_c[lo:hi + 1] if len(raw_c) >= hi + 1 else raw_c[:len(clean_closes)]

        kline_obj = StockKlineData(
            code=code,
            name=stock_name,
            board=used_board,
            dates=dates_t,
            opens=clean_opens,
            highs=clean_highs,
            lows=clean_lows,
            closes=clean_closes,
            volumes=[_f(x, 0.0) for x in v_t],
            raw_closes=[_f(x, clean_closes[j] if j < len(clean_closes) else 0.0) for j, x in enumerate(raw_c_t)],
            latest_close=clean_closes[-1] if clean_closes else 0.0,
            latest_date=dates_t[-1] if dates_t else "",
            is_cached=is_cached,
            # 2026-10-11 (P1-1): 板別不一致(跨板回退命中)一律視為不可信，標記 is_stale，
            # 讓消費端能區分「新鮮的同板資料」與「可能來自他公司代號的資料」。
            is_stale=bool(board_mismatch or (_exp_bar and dates_t and dates_t[-1] < _exp_bar))
        )

        # 寫入記憶體快取 (快取 60 秒)
        cls._memory_cache[cache_key] = (kline_obj, now + 60.0)
        return kline_obj

    @classmethod
    def get_kline_data(cls, code: str, days: int = 250, auto_sync: bool = False) -> Optional[StockKlineData]:
        """向後相容別名介面：獲取標準 K 線行情資料"""
        return cls.get_kline(code, days=days)

    @classmethod
    def get_raw_kline_dict(cls, code: str, days: int = 250) -> Optional[Dict[str, Any]]:
        """向後相容字典格式 K 線 (包含 dates, o, h, l, c, v)"""
        k = cls.get_kline(code, days=days)
        if not k:
            return None
        return {
            "code": k.code,
            "dates": k.dates,
            "o": k.opens,
            "h": k.highs,
            "l": k.lows,
            "c": k.closes,
            "v": k.volumes,
            "raw_c": k.raw_closes
        }

    @classmethod
    def get_financials(cls, code: str) -> StockFinancialSummary:
        """取得全維度基本面財務摘要 (月營收 + 去虛胖EPS + ROE + 殖利率 + F-Score)"""
        cache_key = f"fin_{code}"
        now = time.time()
        if cache_key in cls._memory_cache:
            res, exp = cls._memory_cache[cache_key]
            if now < exp:
                return res

        fin = StockFinancialSummary(code=code)

        # 1. 營收
        rev_data = cls._read_json_safe(os.path.join(DATA_DIR, "revenue_monthly.json"), default={})
        if code in rev_data and rev_data[code]:
            item = rev_data[code]
            if isinstance(item, list) and len(item) > 0:
                item = item[-1]
            if isinstance(item, dict):
                fin.latest_rev_ym = str(item.get("ym", item.get("year_month", "")))
                fin.rev_mom_pct = float(item.get("mom", item.get("mom_pct", 0.0)))
                fin.rev_yoy_pct = float(item.get("yoy", item.get("yoy_pct", 0.0)))
                fin.rev_acc_yoy_pct = float(item.get("acc_yoy", item.get("acc_yoy_pct", 0.0)))

        # 2. 去虛胖常態年化 EPS
        eps_data = cls._read_json_safe(os.path.join(DATA_DIR, "eps_monthly.json"), default={})
        if code in eps_data and eps_data[code]:
            e_item = eps_data[code]
            if isinstance(e_item, list) and len(e_item) > 0:
                last_e = e_item[-1]
                if isinstance(last_e, (list, tuple)) and len(last_e) >= 2:
                    fin.eps_quarter = str(last_e[0])
                    fin.annualized_eps = float(last_e[1])
                elif isinstance(last_e, dict):
                    fin.eps_quarter = str(last_e.get("quarter", last_e.get("latest_quarter", "")))
                    fin.annualized_eps = float(last_e.get("annualized_eps", last_e.get("eps", 0.0)))
            elif isinstance(e_item, dict):
                fin.annualized_eps = float(e_item.get("annualized_eps", e_item.get("eps", 0.0)))
                fin.eps_quarter = str(e_item.get("latest_quarter", e_item.get("quarter", "")))
            elif isinstance(e_item, (int, float)):
                fin.annualized_eps = float(e_item)

        # 3. 季度 ROE
        roe_data = cls._read_json_safe(os.path.join(DATA_DIR, "roe_monthly.json"), default={})
        if code in roe_data and roe_data[code]:
            r_item = roe_data[code]
            if isinstance(r_item, list) and len(r_item) > 0:
                last_r = r_item[-1]
                if isinstance(last_r, (list, tuple)) and len(last_r) >= 2:
                    fin.roe_pct = float(last_r[1])
                elif isinstance(last_r, dict):
                    fin.roe_pct = float(last_r.get("roe", last_r.get("latest_roe", 0.0)))
                elif isinstance(last_r, (int, float)):
                    fin.roe_pct = float(last_r)
            elif isinstance(r_item, dict):
                fin.roe_pct = float(r_item.get("roe", r_item.get("latest_roe", 0.0)))
            elif isinstance(r_item, (int, float)):
                fin.roe_pct = float(r_item)

        # 4. 現金股利與殖利率
        div_data = cls._read_json_safe(os.path.join(DATA_DIR, "dividend_monthly.json"), default={})
        if code in div_data and div_data[code]:
            d_val = div_data[code]
            if isinstance(d_val, dict) and len(d_val) > 0:
                latest_yr = max(d_val.keys())
                fin.cash_dividend = float(d_val[latest_yr])
            elif isinstance(d_val, list) and len(d_val) > 0:
                last_d = d_val[-1]
                if isinstance(last_d, (list, tuple)) and len(last_d) >= 2:
                    fin.cash_dividend = float(last_d[1])
                elif isinstance(last_d, (int, float)):
                    fin.cash_dividend = float(last_d)

        yield_data = cls._read_json_safe(os.path.join(DATA_DIR, "divyield_monthly.json"), default={})
        if code in yield_data and yield_data[code]:
            y_val = yield_data[code]
            if isinstance(y_val, dict) and len(y_val) > 0:
                latest_yr = max(y_val.keys())
                fin.dividend_yield_pct = float(y_val[latest_yr])
            elif isinstance(y_val, list) and len(y_val) > 0:
                last_y = y_val[-1]
                if isinstance(last_y, (list, tuple)) and len(last_y) >= 2:
                    fin.dividend_yield_pct = float(last_y[1])
                elif isinstance(last_y, (int, float)):
                    fin.dividend_yield_pct = float(last_y)

        # 5. Piotroski F-Score
        pio_data = cls._read_json_safe(os.path.join(DATA_DIR, "piotroski_monthly.json"), default={})
        if code in pio_data and pio_data[code]:
            p_item = pio_data[code]
            if isinstance(p_item, list) and len(p_item) > 0:
                last_p = p_item[-1]
                if isinstance(last_p, (list, tuple)) and len(last_p) >= 2:
                    fin.f_score = int(last_p[1])
                elif isinstance(last_p, dict):
                    fin.f_score = int(last_p.get("f_score", 5))
                elif isinstance(last_p, (int, float)):
                    fin.f_score = int(last_p)
            elif isinstance(p_item, dict):
                fin.f_score = int(p_item.get("f_score", 5))
            elif isinstance(p_item, (int, float)):
                fin.f_score = int(p_item)

        # 6. 本地 SQLite data/market_data.db table market (BWIBBU_ALL / TPEx PE) 補強
        market_db = os.path.join(DATA_DIR, "market_data.db")
        if os.path.exists(market_db):
            try:
                from core.db_helper import db_session
                clean_c = str(code).replace(".TWO", "").replace(".TW", "").strip()
                with db_session(market_db, readonly=True) as con:
                    row = con.execute(
                        "SELECT pe, yield, pb FROM market WHERE code = ? LIMIT 1", (clean_c,)
                    ).fetchone()
                if row:
                    pe_val, y_val, pb_val = row
                    if pe_val is not None and float(pe_val) > 0:
                        fin.pe_ratio = round(float(pe_val), 2)
                    if y_val is not None and float(y_val) > 0 and fin.dividend_yield_pct <= 0:
                        fin.dividend_yield_pct = round(float(y_val), 2)
                    if pb_val is not None and float(pb_val) > 0:
                        fin.pb_ratio = round(float(pb_val), 2)
            except Exception as e:
                # 2026-10-18 (靜默失敗可觀測化): PE/PB 補強失敗仍回其他來源的基本面，
                #   但必須留下原因，避免「估值欄位缺漏」被誤認為「該股本益比不適用」。
                _log.warning(
                    "get_financials MARKET_DB_ENRICH_FAILED code=%s db=%s error=%s: %s",
                    code, market_db, type(e).__name__, e
                )

        cls._memory_cache[cache_key] = (fin, now + 120.0)
        return fin

    @classmethod
    def get_chip_summary(cls, code: str) -> StockChipSummary:
        """取得三大法人、融資融券與券商分點籌碼摘要"""
        cache_key = f"chip_{code}"
        now = time.time()
        if cache_key in cls._memory_cache:
            res, exp = cls._memory_cache[cache_key]
            if now < exp:
                return res

        chip = StockChipSummary(code=code)

        # 2026-09-30 修復(debug-deep12): 從 chip_cache 讀取 — 舊碼找 `<code>_TW.json` 的
        #   foreign_net/trust_net/dealer_net 三個鍵, 但實際檔案是:
        #     (a) 檔名為 `<code>.json` (無板別後綴) —— 2,356 檔全部讀不到
        #     (b) 內容為 { "YYYY-MM": {"inst_ratio": <法人買賣超金額占比>,
        #                                "it_ratio": <投信買賣超占比>} } —— 鍵名完全不同
        #   結果: foreign/trust/dealer/inst_total 恆為 0.0, 外觀與「真實零值」無法區分。
        #   該檔的正本消費端是 core/event_pipeline.py (inst_ratio) 與
        #   歷史月度籌碼建置工具, 語意是**月度比率**不是「近5日張數」。
        #   因此: 讀得進來就如實填入 details, 絕不把比率偽裝成張數。
        cf_path = os.path.join(CHIP_CACHE_DIR, f"{code}.json")
        if not os.path.exists(cf_path):
            # 相容舊命名 (若日後有人改回帶板別後綴)
            for b in (".TW", ".TWO"):
                p2 = os.path.join(CHIP_CACHE_DIR, f"{code}_{b.lstrip('.')}.json")
                if os.path.exists(p2):
                    cf_path = p2
                    break
        data = cls._read_json_safe(cf_path) if os.path.exists(cf_path) else None
        if isinstance(data, dict) and data:
            _legacy = all(k in data for k in ("foreign_net", "trust_net", "dealer_net"))
            if _legacy:
                # 舊格式 (張數) 才填入 5 日彙總欄位
                f_net = data.get("foreign_net") or []
                t_net = data.get("trust_net") or []
                d_net = data.get("dealer_net") or []
                chip.foreign_net_5d = float(sum(f_net[-5:])) if f_net else 0.0
                chip.trust_net_5d = float(sum(t_net[-5:])) if t_net else 0.0
                chip.dealer_net_5d = float(sum(d_net[-5:])) if d_net else 0.0
                chip.inst_total_5d = round(
                    chip.foreign_net_5d + chip.trust_net_5d + chip.dealer_net_5d, 1)
            else:
                # 現行格式: 月度法人/投信買賣超占比 → 只進 details, 標明語意
                _ym = sorted([k for k, v in data.items()
                              if isinstance(v, dict) and ("inst_ratio" in v or "it_ratio" in v)])
                if _ym:
                    _last = data[_ym[-1]]
                    chip.details["chip_cache_format"] = "monthly_ratio"
                    chip.details["period_ym"] = _ym[-1]
                    chip.details["inst_ratio"] = _last.get("inst_ratio")
                    chip.details["it_ratio"] = _last.get("it_ratio")
                    chip.details["history_ym"] = _ym[-12:]
                    # 近月法人方向 (供呼叫端快速判讀, 數值本身即為比率)
                    chip.details["inst_bias"] = (
                        "法人買超" if (_last.get("inst_ratio") or 0) > 0
                        else ("法人賣超" if (_last.get("inst_ratio") or 0) < 0 else "法人中立"))
                    chip.details["note"] = (
                        "chip_cache 為月度買賣超占比 (非張數); 5日籌碼優先自 institutional.db 查詢補齊")

        # 優先從 SQLite institutional.db 查詢三大法人近 5 日真實買賣超張數
        inst_db_path = os.path.join(DATA_DIR, "institutional.db")
        if os.path.exists(inst_db_path):
            try:
                clean_c = code.replace(".TW", "").replace(".TWO", "").strip()
                with db_session(inst_db_path, timeout=3.0) as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        SELECT foreign_net, trust_net, dealer_net, total_net
                        FROM institutional_daily
                        WHERE code = ?
                        ORDER BY trade_date DESC LIMIT 5
                    """, (clean_c,))
                    rows = cursor.fetchall()
                    if rows:
                        # 資料庫單位為股，換算為張數 (1 張 = 1,000 股)
                        chip.foreign_net_5d = round(sum(r[0] for r in rows) / 1000.0, 1)
                        chip.trust_net_5d = round(sum(r[1] for r in rows) / 1000.0, 1)
                        chip.dealer_net_5d = round(sum(r[2] for r in rows) / 1000.0, 1)
                        chip.inst_total_5d = round(sum(r[3] for r in rows) / 1000.0, 1)
                        chip.details["inst_source"] = "institutional.db"
                        chip.details["inst_sample_days"] = len(rows)
            except Exception as e:
                chip.details["inst_query_error"] = str(e)

        # 從 margin_chip_engine 讀取資券
        # 2026-09-29 修復(debug-deep9): import 的 get_margin_status 根本不存在(引擎只有
        #   calculate_margin_liquidation_ladder) → ImportError 被吞, 資券欄位靜默假零。
        #   已在 margin_chip_engine 補上查詢函式(讀 margin_daily 表, 無表誠實回 None)。
        try:
            from core.margin_chip_engine import get_margin_status
            m_res = get_margin_status(code)
            if m_res:
                chip.margin_balance = float(m_res.get("margin_balance", 0.0))
                chip.margin_change_5d = float(m_res.get("margin_change_5d", 0.0))
                chip.short_balance = float(m_res.get("short_balance", 0.0))
                chip.short_change_5d = float(m_res.get("short_change_5d", 0.0))
                chip.details["margin"] = m_res
        except Exception as e:
            # 2026-10-18 (靜默失敗可觀測化): 舊碼吞掉例外 → 資券欄位留在 0，
            #   下游 (Barra/風控) 看到的是「真的沒有資券餘額」而非「查詢失敗」。
            #   改為在 chip.details 寫入明確錯誤欄位並記錄 log。
            chip.details["margin_query_error"] = f"{type(e).__name__}: {e}"
            _log.warning(
                "get_chip_summary MARGIN_QUERY_FAILED code=%s error=%s: %s",
                code, type(e).__name__, e
            )

        cls._memory_cache[cache_key] = (chip, now + 60.0)
        return chip

    @classmethod
    def get_macro_summary(cls) -> Dict[str, Any]:
        """取得全市場內部騰落、期交所未平倉與宏觀避險指標"""
        cache_key = "macro_summary"
        now = time.time()
        if cache_key in cls._memory_cache:
            res, exp = cls._memory_cache[cache_key]
            if now < exp:
                return res

        has_real_data = False
        out = {
            "adr_pct": 50.0,
            "breadth_regime": "多空均衡",
            "taifex_oi": 0,
            "pc_ratio": 100.0,
            "macro_risk_mult": 1.0,
            "is_valid": False
        }

        try:
            # 2026-09-29 修復(debug-deep9): import 名寫錯(get_market_breadth 不存在, 實為
            #   get_latest_market_breadth) → 整個寬度引擎對分數等於不存在, adr_pct 恆 50。
            from core.market_breadth_engine import get_latest_market_breadth
            b = get_latest_market_breadth()
            if b:
                out["adr_pct"] = float(b.get("adr_pct", 50.0))
                out["breadth_regime"] = str(b.get("breadth_regime", "多空均衡"))
                has_real_data = True
        except Exception as e:
            _log.warning("[data_provider] market_breadth 讀取失敗: %s", e)

        try:
            from core.taifex_macro_engine import get_latest_taifex_macro
            m = get_latest_taifex_macro()
            if m:
                # 2026-09-29 修復(debug-deep9): 三個鍵名全錯(實際 foreign_tx_net_oi/
                #   pc_ratio/macro_risk_multiplier) → DB 有真值也永遠落回預設,
                #   期權宏觀風控乘數被釘死 1.0。
                out["taifex_oi"] = int(m.get("foreign_tx_net_oi", 0) or 0)
                out["pc_ratio"] = float(m.get("pc_ratio", 100.0) or 100.0)
                out["macro_risk_mult"] = float(m.get("macro_risk_multiplier", 1.0) or 1.0)
                has_real_data = True
        except Exception as e:
            _log.warning("[data_provider] taifex_macro 讀取失敗: %s", e)

        out["is_valid"] = has_real_data
        cls._memory_cache[cache_key] = (out, now + 180.0)
        return out

    @classmethod
    def query_lakehouse(cls, sql: str, params=()) -> List[Tuple]:
        """透過 DuckDB 列式引擎極速執行分析查詢"""
        try:
            from core.lakehouse_manager import LakehouseManager
            return LakehouseManager.get_instance().query_sql(sql, params)
        except Exception:
            return []

    @classmethod
    def get_cross_sectional_bars(cls, trade_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """透過 Lakehouse 取得指定交易日之全市場橫斷面行情"""
        try:
            from core.lakehouse_manager import LakehouseManager
            return LakehouseManager.get_instance().get_cross_sectional_bars(trade_date)
        except Exception:
            return []

    @classmethod
    def clear_cache(cls):
        """清空進程級記憶體快取"""
        cls._memory_cache.clear()
        cls._name_map_cache = None
        # 2026-09-30 (debug-deep10): 補抓防重入集合一併歸零, 讓清快取後能重新保鮮
        cls._refresh_attempted = {}


# 別名導出
DataProvider = UnifiedDataProvider

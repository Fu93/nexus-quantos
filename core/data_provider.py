# -*- coding: utf-8 -*-
"""
core/data_provider.py
全資產統一數據供應外觀 (Unified Data Provider Facade)
================================================================================
本模組提供系統單一、強型別、具備執行期時效快取之數據存取門面。
整合全台股與加密期貨所有數據源：
1. 【K線行情】: 本地 tw_cache 優先讀取 + 智能 board (.TW/.TWO) 判定 + 降級官方/Yahoo 獲取
2. 【籌碼數據】: 三大法人 (外資/投信/自營商) + 信用交易 (融資融券) + 券商分點
3. 【全維度財務】: 官方申報月營收 (YoY/MoM) + 去虛胖常態年化 EPS + 季度 ROE + 現金股利與殖利率 + F-Score
4. 【宏觀市場】: 大盤騰落線 (ADR) + 期交所外資未平倉 / 選擇權 Put/Call Ratio
5. 【加密貨幣】: 永續合約 4h/1h/日線 OHLCV 與歷史資金費率

特點：
- 嚴格採用 Context Manager (with open) 讀寫檔案，徹底消除 ResourceWarning。
- 內建進程級字典與時間戳快取。
"""

import os
import sys
import json
import logging
from copy import deepcopy
import math
import re
import sqlite3
import time
import threading
from datetime import date
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field

_log = logging.getLogger(__name__)
from core.db_helper import db_session

# 專案根目錄
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.paths import DATA_DIR as _DATA_DIR, FROZEN_DEMO, file_revision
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
    excluded_rows: int = 0
    price_basis: str = "raw"
    volume_basis: Optional[str] = None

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
            "adj_factors": self.adj_factors,
            "excluded_rows": self.excluded_rows,
            "price_basis": self.price_basis,
            "volume_basis": self.volume_basis,
        }


@dataclass
class StockChipSummary:
    """台股籌碼摘要容器"""
    code: str
    foreign_net_5d: Optional[float] = None          # 外資近5日買賣超 (張)
    trust_net_5d: Optional[float] = None            # 投信近5日買賣超 (張)
    dealer_net_5d: Optional[float] = None           # 自營商近5日買賣超 (張)
    inst_total_5d: Optional[float] = None           # 三大法人近5日合計 (張)
    margin_balance: Optional[float] = None          # 融資餘額 (張)
    margin_change_5d: Optional[float] = None        # 融資近5日增減 (張)
    short_balance: Optional[float] = None           # 融券餘額 (張)
    short_change_5d: Optional[float] = None         # 融券近5日增減 (張)
    major_broker_net: Optional[float] = None        # 前15大主力分點淨買超 (張)
    concentration_pct: Optional[float] = None       # 前15大主力集中度 (%)
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class StockFinancialSummary:
    """Dated issuer observations. A missing measure is distinct from a reported zero."""
    code: str
    latest_rev_ym: Optional[str] = None
    rev_mom_pct: Optional[float] = None
    rev_yoy_pct: Optional[float] = None
    rev_acc_yoy_pct: Optional[float] = None
    annualized_eps: Optional[float] = None
    eps_quarter: Optional[str] = None
    roe_pct: Optional[float] = None
    cash_dividend: Optional[float] = None
    dividend_yield_pct: Optional[float] = None
    pe_ratio: Optional[float] = None
    pb_ratio: Optional[float] = None
    book_value_per_share: Optional[float] = None
    f_score: Optional[int] = None
    as_of: Optional[str] = None
    roe_month: Optional[str] = None
    f_score_month: Optional[str] = None
    cash_dividend_year: Optional[int] = None
    annual_mean_price_yield_pct: Optional[float] = None
    multiples_date: Optional[str] = None


def dated_multiples(folder, code, cutoff):
    """Independently dated closing valuation snapshot. Never use a later revision."""
    from core.market_time import parse_as_of_date
    from core.revenue_history import finite
    path = Path(folder) / "market_data.db"
    if not path.is_file() or not cutoff:
        return {}
    try:
        with db_session(path, readonly=True) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(market)")}
            if not {"snapshot_date", "pe", "pb", "code"} <= columns:
                return {}
            field = "yield" if "yield" in columns else "yield_value" if "yield_value" in columns else "NULL"
            rows = db.execute(
                f"SELECT snapshot_date, pe, pb, {field} FROM market WHERE code=? AND snapshot_date<=? "
                "ORDER BY snapshot_date DESC LIMIT 2", (code, cutoff),
            ).fetchall()
        if not rows or (len(rows) > 1 and rows[0][0] == rows[1][0]):
            return {}
        day = parse_as_of_date(rows[0][0]).isoformat()
        pe, pb, dividend_yield = map(finite, rows[0][1:])
        return dict(date=day, pe=pe if pe and pe > 0 else None, pb=pb if pb and pb > 0 else None,
                    yield_pct=dividend_yield if dividend_yield is not None and dividend_yield >= 0 else None)
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        _log.warning("MARKET_DB_ENRICH_FAILED code=%s reason=%s", code, exc)
        return {}


def _issuer_records(folder, filename, code):
    path = Path(folder) / filename
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        _log.warning("FINANCIAL_CACHE_UNAVAILABLE file=%s reason=%s", filename, exc)
        return None
    return records.get(code) if isinstance(records, dict) else None


def dated_quality(folder, code, cutoff, *, fscore=False):
    """Use the filing deadline, including its day. Caches are keyed by filing month."""
    from core.quarterly_quality import filed_rows
    if not cutoff:
        return None, None
    name = "piotroski_monthly.json" if fscore else "roe_monthly.json"
    rows = filed_rows(_issuer_records(folder, name, code), cutoff, fscore=fscore)
    return (rows[-1][0], rows[-1][2]) if rows else (None, None)


def _annual_values(records, cutoff):
    from core.revenue_history import finite
    if isinstance(records, dict):
        records = list(records.items())
    values, disputed = {}, set()
    for item in records if isinstance(records, list) else ():
        if (not isinstance(item, (list, tuple)) or len(item) != 2 or
                not re.fullmatch(r"[1-9][0-9]{3}", str(item[0]))):
            continue
        year, value = int(item[0]), finite(item[1])
        if year >= int(cutoff[:4]) or value is None or value < 0:
            continue
        if year in values and value != values[year]:
            disputed.add(year)
        values[year] = value
    return {y: values[y] for y in values.keys() - disputed}


def _ytd_growth(rows):
    """Require the same complete set of calendar months in both years."""
    from core.revenue_history import finite
    year, month = map(int, rows[-1]["ym"].split("-"))
    amounts = {row["ym"]: row["revenue"] for row in rows}
    try:
        now, prior = (sum(amounts[f"{y}-{m:02d}"] for m in range(1, month + 1)) for y in (year, year - 1))
    except KeyError:
        return None
    if prior <= 0 or not math.isfinite(prior):
        return None
    return finite(round((now / prior - 1) * 100, 2))


class UnifiedDataProvider:
    """
    全資產統一數據供應外觀類別 (Unified Data Provider Facade)
    =========================================================
    全域單例 / 類別方法調用，提供進程級記憶體快取與透明降級。
    """

    # 進程內記憶體快取
    _memory_cache: Dict[Any, Any] = {}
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
                cls._name_map_cache = data if isinstance(data, dict) else {}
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
        """Latest local traded session, bounded by the last completed market day."""
        from core.data_router import _expected_latest_tw_bar_day

        try:
            expected = _expected_latest_tw_bar_day().isoformat()
        except Exception:
            expected = ""
        cache_key = ("latest_market_date", TW_CACHE_DIR, expected)
        now = time.time()
        with cls._cache_lock:
            if cache_key in cls._memory_cache:
                res, exp = cls._memory_cache[cache_key]
                if now < exp:
                    return res

        latest = ""
        try:
            from core.lakehouse_manager import LakehouseManager

            mgr = LakehouseManager.get_instance()
            if mgr.is_healthy():
                records = mgr.query_sql(
                    "SELECT MAX(date) FROM daily_bars WHERE board IN ('.TW', '.TWO') AND date <= ?",
                    (expected or "9999-12-31",),
                )
                if records and records[0][0]:
                    latest = records[0][0]
        except Exception as exc:
            _log.warning("LAKEHOUSE_DATE_UNAVAILABLE type=%s", type(exc).__name__)
        try:
            if latest != expected or not latest:
                files = sorted(os.listdir(TW_CACHE_DIR), key=lambda f: f != "2330_TW.json")
                for filename in files:
                    match = re.fullmatch(r"([A-Z0-9]{4,8})_(TWO?)\.json", filename)
                    if not match:
                        continue
                    raw = cls._read_json_safe(os.path.join(TW_CACHE_DIR, filename))
                    data = cls._validated_history(raw, match[1], "." + match[2])
                    if data:
                        latest = max(latest, next((d for d in reversed(data["dates"])
                                                   if not expected or d <= expected), ""))
                    if latest and latest == expected:
                        break
        except FileNotFoundError:
            pass
        except OSError as exc:
            _log.warning("LATEST_MARKET_DATE_UNAVAILABLE type=%s", type(exc).__name__)
        if latest:
            with cls._cache_lock:
                cls._memory_cache[cache_key] = (latest, now + 300.0)
            return latest

        # The expected day is only a freshness boundary for an empty store.
        return expected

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

    @staticmethod
    def _validated_history(raw, code, board):
        """Keep columns in the same units, on the same board and observed dates."""
        from core.data_router import DataSanitizer, validate_cache_identity

        if not isinstance(raw, dict):
            return None
        try:
            validate_cache_identity(raw, code, board)
        except ValueError:
            return None
        split = raw.get("split") or {}
        split_replay = (
            FROZEN_DEMO and raw.get("price_basis") == "post_split_units" and isinstance(split, dict)
            and split.get("symbol") == code and type(split.get("new_per_old")) is int
            and split["new_per_old"] > 1
        )
        if (raw.get("adjusted") or raw.get("adj_factor") not in (None, 1.0)
                or (raw.get("price_basis", "raw") != "raw" and not split_replay)):
            return None
        if raw.get("volume_unit", "shares") != "shares":
            return None
        keys = ("dates", "o", "h", "l", "c", "v")
        if not all(isinstance(raw.get(k), (list, tuple)) for k in keys):
            return None
        # A mixed adjusted/raw record must supply its full underlying track.
        if any("raw_"+key in raw and raw["raw_"+key] != raw[key] for key in "ohlc"):
            if not all(isinstance(raw.get("raw_"+k), (list, tuple)) for k in "ohlc"):
                return None
            raw = {**raw, **{key: raw["raw_"+key] for key in "ohlc"}}
        columns = DataSanitizer.sanitize_ohlcv(*(raw[k] for k in keys))
        from core.forming_bar_fix import settled_session
        if columns[0]:
            from bisect import bisect_right
            stop = bisect_right(columns[0], settled_session().isoformat())
            if stop < len(columns[0]):
                columns = tuple(col[:stop] for col in columns)
        if board != ".index" and 0 in columns[-1]:
            keep = [i for i, size in enumerate(columns[-1]) if size]
            columns = tuple([col[i] for i in keep] for col in columns)
        if not columns[0]:
            return None
        obj = dict(zip(keys, columns, strict=True))
        omitted = raw.get("excluded_rows", 0)
        if type(omitted) is not int or omitted < 0:
            return None
        obj.update(board=board, price_basis=raw.get("price_basis", "raw"), split=split,
                   volume_basis=raw.get("volume_basis"),
                   excluded_rows=omitted + len(raw["dates"]) - len(columns[0]))
        return obj

    @classmethod
    def _load_cached_kline(cls, code: str, boards_to_try: List[str]) -> Tuple[Optional[Dict[str, Any]], str]:
        """Compare only validated candidates, using their last genuine session."""
        candidates = []

        def add(raw, board):
            if board in boards_to_try:
                valid = cls._validated_history(raw, code, board)
                if valid:
                    candidates.append((valid, board))

        for board in boards_to_try:
            path = os.path.join(TW_CACHE_DIR, f"{code}_{board.lstrip('.')}.json")
            add(cls._read_json_safe(path), board)
        try:
            from core.lakehouse_manager import LakehouseManager

            mgr = LakehouseManager.get_instance()
            if mgr.is_healthy():
                for board in boards_to_try:
                    lake = mgr.get_kline(code + board, days=2**31 - 1)
                    if isinstance(lake, dict) and lake.get("board") == board:
                        add(lake, board)
        except Exception as exc:
            _log.warning("LAKEHOUSE_KLINE_UNAVAILABLE symbol=%s type=%s", code, type(exc).__name__)

        if not candidates:
            return None, ""
        # An inferred venue does not override another explicit venue. At
        # equal recency prefer the longer history and keep one source intact.
        return max(candidates, key=lambda item: (item[0]["dates"][-1], len(item[0]["dates"])))

    @classmethod
    def _history_request(cls, code: str):
        """Resolve a stock or benchmark once for every history reader."""
        if not isinstance(code, str):
            return None
        symbol = code.strip().upper()
        if symbol in ("^TWII", "TWII", "^TWOII", "TWOII"):
            return symbol.lstrip("^"), [".index"], symbol.lstrip("^")
        match = re.fullmatch(r"([A-Z0-9]{4,8})(\.TWO?)?", symbol)
        if not match:
            return None
        code, explicit = match.groups()
        from core.trading_constants import is_foreign_currency_etf
        if is_foreign_currency_etf(code):
            return None
        meta = cls.get_name_map().get(code, {})
        if not isinstance(meta, dict):
            return None
        board = meta.get("board")
        if board in (".TW", ".TWO") and explicit and explicit != board:
            return None
        if explicit or board in (".TW", ".TWO"):
            boards = [explicit or board]
        else:
            from core.board_registry import guess_board
            primary = guess_board(code)
            boards = [primary, ".TWO" if primary == ".TW" else ".TW"]
        return code, boards, meta.get("name", code)

    @classmethod
    def get_cached_close_series(cls, code: str, days: int = 250) -> Optional[Tuple[List[str], List[float]]]:
        """Read ordered, positive local closes without any network or secondary-board fallback."""
        request = cls._history_request(code)
        if not request or type(days) is not int or days < 1:
            return None
        explicit = "." in code
        code, boards, _ = request
        raw, _used = cls._load_cached_kline(code, boards)
        if not raw and not explicit and boards != [".index"]:
            # The legacy close-only table has no exchange or index field.
            # 2026-10-17 (P0 對外 API 誠實性): 舊碼用不存在的 cls.DATA_DIR → 快取未命中即
            #   AttributeError。改回模組層級的真實資料目錄常數（與本檔其餘路徑一致）。
            db_path = os.path.join(DATA_DIR, "institutional.db")
            if os.path.exists(db_path):
                try:
                    with db_session(db_path, readonly=True) as con:
                        # An institutional-only import has no daily quote table yet.
                        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_quotes'").fetchone():
                            return None
                        rows = con.execute(
                            "SELECT date, close FROM daily_quotes "
                            "WHERE code = ? AND close IS NOT NULL AND close > 0 AND date <= ? "
                            "ORDER BY date ASC",
                            (code, cls._expected_latest_bar_date()),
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
                day = date.fromisoformat(d).isoformat()
                if d != day:
                    return None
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
        """Read a window of validated observations. Never carry a close across a hole."""
        from core.data_router import DataRouter, _offline

        request = cls._history_request(code)
        if not request or type(days) is not int or days < 1:
            return None
        code, boards, stock_name = request
        is_index = boards == [".index"]
        offline = FROZEN_DEMO or _offline()
        now = time.time()
        expected = cls._expected_latest_bar_date()
        revisions = tuple(file_revision(os.path.join(TW_CACHE_DIR, f"{code}_{board[1:]}.json"))
                          for board in boards)
        cache_key = ("kline", TW_CACHE_DIR, code, tuple(boards), days, offline, FROZEN_DEMO, expected, revisions)
        with cls._cache_lock:
            if cache_key in cls._memory_cache:
                result, expires = cls._memory_cache[cache_key]
                attempted = cls._refresh_attempted.get(code)
                cooldown = attempted is not None and now - attempted < cls._refresh_retry_cooldown
                if now < expires and (offline or not expected or result.latest_date == expected or cooldown):
                    return deepcopy(result)

        def load_local():
            candidate, venue = cls._load_cached_kline(code, boards)
            if venue not in boards:
                return None, ""
            return cls._validated_history(candidate, code, venue), venue

        raw, used_board = load_local()
        if raw and not offline and not is_index and expected and raw["dates"][-1] < expected:
            if cls._refresh_stale_kline(code, used_board):
                refreshed, venue = load_local()
                if refreshed and refreshed["dates"][-1] >= raw["dates"][-1]:
                    raw, used_board = refreshed, venue

        cached = raw is not None
        if not raw and not offline:
            for venue in boards:
                try:
                    ticker = "^"+code if is_index else code+venue
                    fetched = DataRouter().get_ohlcv(ticker)
                    series = dict(zip(("dates", "o", "h", "l", "c", "v"), fetched, strict=True))
                    raw = cls._validated_history(series, code, venue)
                    if raw:
                        used_board = venue
                        break
                except Exception as exc:
                    _log.warning("KLINE_SOURCE_UNAVAILABLE symbol=%s board=%s type=%s",
                                 code, venue, type(exc).__name__)
        if not raw:
            return None

        # A recorded zero can be meaningful for price-only indices. It is
        # not a traded session for an individual stock or ETF.
        if len(raw["dates"]) < min(10, days):
            return None
        dates, opens, highs, lows, closes, volumes = (
            raw[key][-days:] for key in ("dates", "o", "h", "l", "c", "v")
        )
        result = StockKlineData(
            code=code, name=stock_name, board=used_board, dates=dates, opens=opens, highs=highs,
            lows=lows, closes=closes, volumes=volumes, raw_closes=closes.copy(),
            raw_opens=opens.copy(), raw_highs=highs.copy(), raw_lows=lows.copy(),
            latest_close=closes[-1], latest_date=dates[-1], is_cached=cached,
            is_stale=bool(expected and dates[-1] != expected),
            excluded_rows=raw["excluded_rows"],
            price_basis=raw["price_basis"], volume_basis=raw["volume_basis"],
        )
        with cls._cache_lock:
            if len(cls._memory_cache) >= 2048:
                cls._memory_cache.pop(next(iter(cls._memory_cache)))
            cls._memory_cache[cache_key] = (deepcopy(result), now + 60.0)
        return result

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
            "raw_c": k.raw_closes,
            "board": k.board,
            "price_basis": k.price_basis,
            "volume_basis": k.volume_basis,
            "excluded_rows": k.excluded_rows,
        }

    @classmethod
    def get_financials(cls, code: str, *, as_of_date=None) -> StockFinancialSummary:
        """Summarise only published issuer data. Keep quoted and annual yields separate."""
        from core.market_time import parse_as_of_date
        from core.pit_engine import PITFinancialService
        from core.revenue_history import local_history, report_date

        clean = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        cutoff = report_date(DATA_DIR)
        if as_of_date is not None:
            cutoff = min(cutoff, parse_as_of_date(as_of_date).isoformat())
        fin = StockFinancialSummary(code=clean, as_of=cutoff)
        if not re.fullmatch(r"[1-9][0-9]{3}", clean):
            return fin

        rows = local_history(clean, DATA_DIR, as_of=cutoff)
        if rows:
            fin.latest_rev_ym = rows[-1]["ym"]
            fin.rev_mom_pct = rows[-1]["mom"]
            fin.rev_yoy_pct = rows[-1]["yoy"]
            fin.rev_acc_yoy_pct = _ytd_growth(rows)

        eps = PITFinancialService.get_pit_quarterly_eps(clean, cutoff, 1, data_dir=DATA_DIR)
        if eps:
            fin.eps_quarter = eps[0]["quarter_str"]
            fin.annualized_eps = eps[0]["eps_annualized"]
        fin.roe_month, fin.roe_pct = dated_quality(DATA_DIR, clean, cutoff)
        fin.f_score_month, fin.f_score = dated_quality(DATA_DIR, clean, cutoff, fscore=True)

        cash = _annual_values(_issuer_records(DATA_DIR, "dividend_monthly.json", clean), cutoff)
        if cash:
            year = max(cash)
            fin.cash_dividend_year, fin.cash_dividend = year, cash[year]
            yields = _annual_values(_issuer_records(DATA_DIR, "divyield_monthly.json", clean), cutoff)
            fin.annual_mean_price_yield_pct = yields.get(year)

        market = dated_multiples(DATA_DIR, clean, cutoff)
        fin.pe_ratio, fin.pb_ratio = market.get("pe"), market.get("pb")
        fin.multiples_date = market.get("date")
        fin.dividend_yield_pct = market.get("yield_pct")
        return fin

    @classmethod
    def get_chip_summary(cls, code: str, *, as_of_date=None) -> StockChipSummary:
        """Read dated observations. Files can be replaced while a process is running."""
        from core.institutional_flows import clean_symbol, history, net_lots, reporting_day
        from core.margin_chip_engine import get_margin_status
        from core.revenue_history import report_date

        chip = StockChipSummary(code=code)
        try:
            clean = clean_symbol(code)
            cutoff = report_date(DATA_DIR, reporting_day())
            if as_of_date is not None:
                cutoff = min(cutoff, date.fromisoformat(str(as_of_date)).isoformat())
        except (ValueError, TypeError, KeyError, OSError) as exc:
            chip.details["inst_query_error"] = type(exc).__name__
            return chip

        # Monthly ratios and undated arrays cannot establish five dated trading sessions.
        # Keep monthly metadata separate, and out of historical queries without release dates.
        if as_of_date is None:
            for suffix in ("", "_TW", "_TWO"):
                filename = os.path.join(CHIP_CACHE_DIR, f"{clean}{suffix}.json")
                if os.path.isfile(filename):
                    cls._chip_period_metadata(chip, cls._read_json_safe(filename), cutoff)
                    break

        path = os.path.join(DATA_DIR, "institutional.db")
        try:
            series = history(path, clean, as_of_date=cutoff, limit=5)
            chip.details.update({
                "inst_source": series[0].source if series else None,
                "inst_as_of": cutoff, "inst_sample_days": len(series),
                "inst_date": series[0].day if series else None,
                "inst_dates": [item.day for item in series],
            })
            chip.foreign_net_5d = net_lots(series, "foreign", 5)
            chip.trust_net_5d = net_lots(series, "trust", 5)
            chip.dealer_net_5d = net_lots(series, "dealer", 5)
            chip.inst_total_5d = net_lots(series, "total", 5)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
            chip.details["inst_query_error"] = type(exc).__name__
        try:
            margin = get_margin_status(clean, db_path=path, as_of_date=cutoff)
            if margin:
                chip.margin_balance = margin.get("margin_balance")
                chip.margin_change_5d = margin.get("margin_change_5d")
                chip.short_balance = margin.get("short_balance")
                chip.short_change_5d = margin.get("short_change_5d")
                chip.details["margin"] = margin
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
            chip.details["margin_query_error"] = type(exc).__name__
        return chip

    @staticmethod
    def _chip_period_metadata(chip, data, cutoff):
        if not isinstance(data, dict):
            return
        if all(k in data for k in ("foreign_net", "trust_net", "dealer_net")):
            chip.details["chip_cache_format"] = "undated"
            return
        months = sorted(k for k, row in data.items()
                        if isinstance(row, dict) and ("inst_ratio" in row or "it_ratio" in row)
                        and re.fullmatch(r"[1-9]\d{3}-(?:0[1-9]|1[0-2])", k) and k < cutoff[:7])
        if not months:
            return

        def ratio(field):
            value = data[months[-1]].get(field)
            return value if type(value) in (float, int) and math.isfinite(value) else None

        net = ratio("inst_ratio")
        direction = None if net is None else "法人買超" if net > 0 else "法人賣超" if net < 0 else "法人中立"
        chip.details.update({
            "chip_cache_format": "monthly_ratio", "period_ym": months[-1],
            "inst_ratio": net, "it_ratio": ratio("it_ratio"), "history_ym": months[-12:],
            "inst_bias": direction, "note": "月度買賣超占比，五日淨額另按每日報表計算。",
        })

    @classmethod
    def get_macro_summary(cls, *, as_of_date=None) -> Dict[str, Any]:
        """A joint observation requires two verified reports from the very same session."""
        from core.exchange_quotes import quote_day
        from core.market_time import parse_as_of_date
        from core.market_breadth_engine import get_latest_market_breadth
        from core.taifex_macro_engine import get_latest_taifex_macro
        from core.revenue_history import report_date

        cutoff = min(quote_day(), report_date(DATA_DIR))
        day = parse_as_of_date(as_of_date).isoformat() if as_of_date is not None else cutoff
        out = dict(date=day, adr_pct=None, breadth_regime=None, taifex_oi=None, pc_ratio=None,
                   macro_risk_mult=None, card_macro_multiplier=None, breadth_available=False,
                   taifex_available=False, is_valid=False)
        db = Path(DATA_DIR) / "institutional.db"
        if not db.is_file() or day > cutoff:
            return out
        try:
            b = get_latest_market_breadth(db_path=str(db), target_date=day)
            if b and b["date"] == day:
                out.update(adr_pct=b["adr_pct"], breadth_regime=b["breadth_regime"], breadth_available=True)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            _log.warning("MARKET_BREADTH_UNAVAILABLE day=%s reason=%s", day, exc)
        try:
            m = get_latest_taifex_macro(db_path=str(db), target_date=day)
            if m and m["date"] == day:
                factor = m["macro_risk_multiplier"]
                out.update(taifex_oi=m["foreign_tx_net_oi"], pc_ratio=m["pc_ratio"], macro_risk_mult=factor,
                           card_macro_multiplier=min(1., factor), taifex_available=True)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            _log.warning("TAIFEX_UNAVAILABLE day=%s reason=%s", day, exc)
        out["is_valid"] = out["breadth_available"] and out["taifex_available"]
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

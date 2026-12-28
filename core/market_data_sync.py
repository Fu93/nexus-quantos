# -*- coding: utf-8 -*-
"""
core/market_data_sync.py
台灣市場多源數據自動同步引擎 (Market Data Synchronizer)

2026-09-30 (debug-deep10): 五個 sync_* 過往為 pyc 還原未完成的 NotImplementedError stub,
    導致 main.py 兩處「全域數據自動保鮮 (Auto-Heal Sync)」呼叫點 (scan/dashboard/event/
    darkhorse/revenue/sector/risk/workflow) 全部靜默無效 — 每次跑都回 -1 卻被 except 吞掉,
    sync_log 卻被寫成「已同步」→ 假新鮮。本檔以官方 OpenAPI Bulk 端點全數還原:
      行情  : TWSE MI_INDEX「每日收盤行情」+ TPEx dailyQuotes
      法人  : TWSE T86 + TPEx dailyTrade
      營收  : TWSE t187ap05_L + TPEx mopsfin_t187ap05_O
      EPS   : TWSE t187ap06_L_ci + TPEx mopsfin_t187ap14_O (套去虛胖常態年化)
      股利  : Yahoo chart events=div (免 token) + 本地日K均價概算殖利率
    全部走「一次請求 → 全市場」模式, 零逐檔請求。
"""
import os
import sys
import json
import urllib.request
import urllib.error
import ssl
import time
import math
import re
import threading
from datetime import timedelta, datetime, timezone
from typing import Optional, Dict, Any, List, Tuple
from core.market_time import market_now, market_today
from core.db_helper import db_session, get_db_connection

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
TW_CACHE_DIR = os.path.join(DATA_DIR, "tw_cache")
CHIP_CACHE_DIR = os.path.join(DATA_DIR, "chip_cache")
REV_FILE = os.path.join(DATA_DIR, "monthly_revenue.json")
DB_PATH = os.path.join(DATA_DIR, "institutional.db")
MARKET_DB_PATH = os.path.join(DATA_DIR, "market_data.db")
NAME_MAP_FILE = os.path.join(DATA_DIR, "name_map.json")

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
_TPEX_SSL = ssl.create_default_context()

_TWSE_URLS = {
    "mi_index": "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALLBUT0999",
    "t86": "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&selectType=ALLBUT0999",
    "revenue": "https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
    "eps": "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci",
    "valuation": "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL",
    "industry": "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
}
_TPEX_URLS = {
    "quotes": "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes",
    "insti": "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily",
    "revenue": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
    "eps": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O",
    "valuation": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis",
    "industry": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
}


def source_error(stats: Dict[str, Any], twse_key: str = "twse_count",
                  tpex_key: str = "tpex_count") -> Optional[str]:
    """雙邊官方源必須都有資料；單邊 0 列 = 半套資料，不可視為成功。"""
    twse = int(stats.get(twse_key, 0) or 0)
    tpex = int(stats.get(tpex_key, 0) or 0)
    if twse <= 0 and tpex <= 0:
        return "BOTH_SOURCES_EMPTY"
    if twse <= 0:
        return "TWSE_EMPTY"
    if tpex <= 0:
        return "TPEX_EMPTY"
    if int(stats.get("total_updated", 0) or 0) <= 0:
        return "NO_ROWS_WRITTEN"
    if stats.get("json_merged") is False:
        return "PROJECTION_WRITE_FAILED"
    return None


def dividend_error(stats: Dict[str, Any]) -> Optional[str]:
    if not stats.get("attempted"):
        return "NO_DIVIDEND_TARGETS"
    if stats.get("json_merged") is False:
        return "PROJECTION_WRITE_FAILED"
    if stats.get("errors") != 0:
        return "DIVIDEND_SOURCE_ERROR"
    if stats.get("attempted") != stats.get("processed"):
        return "DIVIDEND_SYNC_INCOMPLETE"
    return None


def _http_json(url: str, tpex: bool = False, timeout: int = 30, retries: int = 3) -> Any:
    """Use trusted HTTPS and back off on rate limits. Offline mode never starts a request."""
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        return None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=_UA)
            if tpex:
                with urllib.request.urlopen(req, timeout=timeout, context=_TPEX_SSL) as r:
                    return json.loads(r.read().decode("utf-8"))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as he:
            if he.code not in (408, 429, 500, 502, 503, 504) or attempt >= retries:
                return None
            # Respect server backoff. A longer or date-based Retry-After
            # requires a later invocation instead of an early retry.
            hint = (he.headers or {}).get("Retry-After")
            if hint is not None and (not re.fullmatch(r"[0-9]{1,2}", str(hint)) or int(hint) > 30):
                return None
            time.sleep(max(2 ** (attempt + 1), int(hint or 0)))
        except Exception:
            if attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            return None
    return None


def _clean_num(v: Any) -> Optional[float]:
    """官方欄位常帶千分位/HTML/空字串/底線, 統一轉 float; 無法解析回 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if not (math.isnan(v) or math.isinf(v)) else None
    s = re.sub(r"<[^>]+>", "", str(v))
    s = s.replace(",", "").replace("+", "").replace("−", "-").strip()
    if s in ("", "-", "--", "---", "N/A", "null", "None", "X"):
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _clean_code(v: Any) -> str:
    """官方代號欄位常帶空白; 僅保留數字/英數, 非 4~6 碼者視為無效 (ETF/權證等)。"""
    s = re.sub(r"[^0-9A-Za-z]", "", str(v or ""))
    if not s or not s.isdigit() or len(s) > 6:
        return ""
    return s


def _roc_to_ad(roc: str) -> str:
    """民國年份/月日 → 西元。
    官方欄位格式實測: 年度 '115'、年月 '11508' 或 '115/08'、年月日 '1150930'。
    → '2026' / '2026-08' / '2026-09-30'"""
    s = re.sub(r"\D", "", str(roc or ""))
    if not s:
        return ""
    if len(s) == 7:      # YYYYMMDD
        y, m, d = int(s[:3]) + 1911, s[3:5], s[5:7]
        return f"{y:04d}-{m}-{d}"
    if len(s) == 5:      # YYMM (民國 3 位年 + 2 位月)
        return f"{int(s[:3]) + 1911:04d}-{s[3:5]}"
    if len(s) == 6:      # YYYYMM
        return f"{int(s[:3]) + 1911:04d}-{s[4:6]}"
    if len(s) >= 3:      # YYYY
        return str(int(s[:3]) + 1911)
    return ""


def _normalize_date(value: Optional[str]) -> str:
    """接受 '2026-09-30' / '20260930' / '1150930' → 一律回傳 'YYYY-MM-DD'。"""
    if not value:
        return ""
    s = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    digits = re.sub(r"\D", "", s)
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    if len(digits) == 7:
        return _roc_to_ad(digits)
    return ""


def _atomic_write_json(path: str, payload: Any, indent: Optional[int] = 1) -> bool:
    """原子寫 JSON。tmp 檔名帶 pid+thread id, 避免並行寫同一路徑互相覆寫 (見
    core/data_router.write_local_cache 同款修法)。"""
    tmp = None
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=indent, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except BaseException as exc:
        if tmp:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
        if not isinstance(exc, (OSError, TypeError, ValueError)):
            raise
        return False


def _load_json(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _load_json_for_merge(path: str) -> Tuple[bool, Dict[str, Any]]:
    """供「讀取既有 JSON → 合併 → 寫回」使用。回傳 (可安全寫回, 內容)。

    2026-09-30 修復(debug-deep11): 這一組檔 (revenue/eps/dividend/divyield_monthly) 是
    多年歷史的唯一來源, 覆寫不可逆。舊碼 `_load_json(path, {})` 在遇到任何讀取失敗
    (Windows 檔案鎖、寫到一半被中斷的 tmp 剛落地、編碼錯誤) 時都回 {}, 接著照樣把
    「只有本輪新抓的那幾檔」寫回去 → 實測把 1,979 檔的營收歷史整份洗成 4 檔。
    正確做法: 檔案不存在才可從空開始; 存在但讀不出來 → 絕不寫回, 保留原檔等下次。
    """
    if not os.path.exists(path):
        return True, {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"[WARN] 讀取失敗, 本輪不寫回 (保留原檔): {path} ({type(e).__name__}: {e})")
        return False, {}
    if not isinstance(data, dict):
        print(f"[WARN] 結構非 dict, 本輪不寫回 (保留原檔): {path}")
        return False, {}
    return True, data


def _safe_float(v: Any, default: float = 0.0) -> float:
    """Safely convert value to float, returning default on failure."""
    try:
        if v is None:
            return default
        return float(v)
    except (ValueError, TypeError):
        return default


def _safe_int(v: Any, default: int = 0) -> int:
    """Safely convert value to int, returning default on failure."""
    try:
        if v is None:
            return default
        return int(float(v))
    except (ValueError, TypeError):
        return default


def normalize_and_annualize_eps(
    eps: Any,
    season: Any,
    op_income: Any = None,
    non_op_income: Any = None,
    pre_tax_income: Any = None
) -> float:
    """
    會計去虛胖常態年化 EPS 演算法 (Accounting De-biasing Normalization).

    對季報 EPS 進行去業外膨脹的年化處理：
    - 若本業佔比正常 (core_ratio 在 0.8~1.2 之間), 直接乘4/season 年化。
    - 若業外收益偏高 (core_ratio < 0.8), 本業部分正常年化, 業外部分保留當期值,
      避免一次性業外收入被盲目放大四倍。
    - Q4 (season=4) 全年結算, 直接回傳原始累計值。

    Args:
        eps: 本年度截至該季之累計每股盈餘 (元)
        season: 季別 (1-4)
        op_income: 營業利益 (可選)
        non_op_income: 業外收益 (可選)
        pre_tax_income: 稅前淨利 (可選)

    Returns:
        float: 去虛胖年化 EPS (元), 四捨五入至小數點後兩位
    """
    eps_f = _safe_float(eps)
    season_i = _safe_int(season)

    if season_i <= 0 or season_i > 4:
        return eps_f

    # Q4 is the full-year settled figure; return as-is
    if season_i == 4:
        return round(eps_f, 2)

    # If we cannot compute core/non-op ratio, do naive annualization
    op = _safe_float(op_income)
    pbt = _safe_float(pre_tax_income)

    if _clean_num(op_income) is None or pbt == 0.0:
        return round(eps_f * 4.0 / season_i, 2)

    if pbt <= 0.0 or eps_f <= 0.0:
        return round(eps_f * 4.0 / season_i, 2)

    core_ratio = op / pbt

    # Normal range: business income dominates -> naive annualize
    if 0.8 <= core_ratio <= 1.2:
        return round(eps_f * 4.0 / season_i, 2)

    # Clamp core_ratio to [0, 1] for decomposition
    core_ratio_clamped = max(0.0, min(1.0, core_ratio))
    core_eps = eps_f * core_ratio_clamped
    non_op_eps = eps_f * (1.0 - core_ratio_clamped)

    # Core earnings: annualize; non-op earnings: keep as one-time (no multiplier)
    normalized = core_eps * (4.0 / season_i) + non_op_eps
    return round(normalized, 2)


def _statement_number(*fields) -> float | None:
    """Income statements allow group separators and parentheses for losses."""
    for field in fields:
        token = str(field).strip().replace("−", "-")
        if token.startswith("(") and token.endswith(")"):
            token = "-" + token[1:-1]
        if re.fullmatch(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", token):
            value = float(token.replace(",", ""))
            if math.isfinite(value):
                return value
    return None


def _eps_period(year, season) -> tuple[str, int] | None:
    """Accept ROC years or an explicit four-digit calendar year, never a partial period."""
    y, q = str(year).strip(), str(season).strip()
    if not re.fullmatch(r"(?:[0-9]{2,3}|(?:19|20)[0-9]{2})", y) or not re.fullmatch(r"0?[1-4]", q):
        return None
    return (str(int(y) + 1911) if len(y) < 4 else y, int(q))


class MarketDataSync:
    """
    台灣市場多源數據自動同步主控引擎.

    方法:
        sync_daily_quotes        -- 同步每日報價 (TWSE + TPEx)
        sync_institutional_chips -- 同步三大法人買賣超 (TWSE、TPEx 日報)
        sync_monthly_revenue     -- 同步月營收
        sync_official_eps        -- 同步官方季報 EPS
        sync_dividends           -- 同步股利政策
        auto_sync_if_needed      -- 條件式自動全量同步
    """

    def __init__(self, db_path: str = DB_PATH, market_db_path: Optional[str] = None):
        self.db_path = db_path
        self.market_db_path = market_db_path or MARKET_DB_PATH
        self._init_db()

    def _init_db(self) -> None:
        """Initialize SQLite database schema if not already present."""
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        conn = get_db_connection(self.db_path)
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS daily_quotes (
                code TEXT NOT NULL,
                date TEXT NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL,
                volume INTEGER,
                PRIMARY KEY (code, date)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS monthly_revenue (
                code TEXT NOT NULL,
                year_month TEXT NOT NULL,
                revenue REAL,
                mom_pct REAL,
                yoy_pct REAL,
                PRIMARY KEY (code, year_month)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS eps_quarterly (
                code TEXT NOT NULL,
                year INTEGER NOT NULL,
                season INTEGER NOT NULL,
                eps REAL,
                op_income REAL,
                non_op_income REAL,
                pre_tax_income REAL,
                eps_annualized REAL,
                PRIMARY KEY (code, year, season)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS dividends (
                code TEXT NOT NULL,
                year INTEGER NOT NULL,
                cash_dividend REAL,
                stock_dividend REAL,
                record_date TEXT,
                ex_date TEXT,
                PRIMARY KEY (code, year)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS institutional_daily (
                trade_date TEXT NOT NULL,
                code TEXT NOT NULL,
                foreign_net INTEGER DEFAULT 0,
                trust_net INTEGER DEFAULT 0,
                dealer_net INTEGER DEFAULT 0,
                dealer_prop_net INTEGER,
                dealer_hedge_net INTEGER,
                total_net INTEGER DEFAULT 0,
                fetched_at TEXT,
                PRIMARY KEY (trade_date, code)
            )
        """)
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_inst_code_date "
            "ON institutional_daily (code, trade_date DESC)"
        )
        c.execute("""
            CREATE TABLE IF NOT EXISTS sync_log (
                task TEXT NOT NULL,
                last_sync TEXT NOT NULL,
                PRIMARY KEY (task)
            )
        """)
        conn.commit()
        conn.close()

    # ------------------------------------------------------------------
    # 內部工具
    # ------------------------------------------------------------------
    def _tracked_codes(self) -> Dict[str, str]:
        """回傳 {code: board}，取自 name_map.json (決策卡 universe 的正本)。"""
        raw = _load_json(NAME_MAP_FILE, {})
        out = {}
        for code, meta in (raw or {}).items():
            c = _clean_code(code)
            if not c:
                continue
            b = (meta or {}).get("board", "")
            out[c] = b if b in (".TW", ".TWO") else ""
        return out

    def _fetch_twse_daily_quotes(self, trade_date: str):
        from core.exchange_quotes import parse_twse
        url = f"{_TWSE_URLS['mi_index']}&date={trade_date.replace('-', '')}"
        return parse_twse(_http_json(url), trade_date, details=True)

    def _fetch_tpex_daily_quotes(self, trade_date: str):
        from core.exchange_quotes import parse_tpex
        url = f"{_TPEX_URLS['quotes']}?response=json&date={trade_date.replace('-', '/')}"
        return parse_tpex(_http_json(url, tpex=True, timeout=60), trade_date, details=True)

    # ------------------------------------------------------------------
    # 0. 全市場估值/產業快照 (官方 Bulk, 無逐檔請求)
    # ------------------------------------------------------------------
    @staticmethod
    def _clean_industry(value: Any) -> str:
        token = str(value).strip()
        if re.fullmatch(r"[0-9]{1,3}(?:\.0+)?", token):
            return str(int(token.partition(".")[0]))
        return ""

    def _fetch_market_snapshot_rows(self, snapshot_date: str):
        return self.read_market_snapshot(snapshot_date, _http_json)

    @classmethod
    def read_market_snapshot(cls, snapshot_date, fetch):
        """Reconcile each issuer's valuation day. Keep separate industry export dates."""
        counts = {}

        def source_day(row, key):
            raw = str(row.get(key, ""))
            if not re.fullmatch(r"[0-9]{7,8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
                return None
            try:
                return datetime.strptime(_normalize_date(raw), "%Y-%m-%d").date().isoformat()
            except ValueError:
                return None

        def amount(item, field):
            raw = item.get(field)
            if raw is None or str(raw).strip() in ("", "N/A", "-", "--", "---"):
                return None
            value = _statement_number(raw)
            if value is None:
                raise ValueError(f"INVALID_VALUATION_FIELD:{field}")
            return value

        def report(otc):
            exchange, board = ("TPEX", ".TWO") if otc else ("TWSE", ".TW")
            prefix = exchange.lower()
            urls = _TPEX_URLS if otc else _TWSE_URLS
            code_field = "SecuritiesCompanyCode" if otc else "Code"
            columns = (("PriceEarningRatio", "YieldRatio", "PriceBookRatio") if otc
                       else ("PEratio", "DividendYield", "PBratio"))
            raw = fetch(urls["valuation"], tpex=otc, timeout=60 if otc else 45)
            if not isinstance(raw, list) or not raw:
                raise ValueError(f"{exchange}_VALUATION_EMPTY")
            rows = {}
            for item in raw:
                if not isinstance(item, dict) or source_day(item, "Date") != snapshot_date:
                    raise ValueError(f"{exchange}_VALUATION_DATE_MISMATCH")
                code = str(item.get(code_field, "")).strip()
                if not re.fullmatch(r"[1-9][0-9]{3}", code):
                    raise ValueError(f"INVALID_{exchange}_VALUATION_SYMBOL")
                if code in rows:
                    raise ValueError(f"DUPLICATE_{exchange}_VALUATION")
                pe, yld, pb = (amount(item, name) for name in columns)
                rows[code] = {
                    "board": board,
                    "pe": pe if pe and pe > 0 else None,
                    "yield": yld if yld is not None and yld >= 0 else None,
                    "pb": pb if pb and pb > 0 else None,
                    "industry": None,
                }
            if not any(row[k] is not None for row in rows.values() for k in ("pe", "yield", "pb")):
                raise ValueError(f"{exchange}_VALUATION_EMPTY")
            counts[prefix + "_valuation"] = len(rows)
            industry = fetch(urls["industry"], tpex=otc, timeout=45)
            if not isinstance(industry, list) or not industry:
                raise ValueError(f"{exchange}_INDUSTRY_EMPTY")
            for item in industry:
                if not isinstance(item, dict):
                    raise ValueError(f"{exchange}_INDUSTRY_INVALID")
                code = str(item.get("SecuritiesCompanyCode" if otc else "公司代號", "")).strip()
                if code not in rows:
                    continue
                value = cls._clean_industry(item.get("SecuritiesIndustryCode" if otc else "產業別"))
                exported = source_day(item, "Date" if otc else "出表日期")
                if value and exported:
                    if rows[code]["industry"] is not None:
                        raise ValueError(f"DUPLICATE_{exchange}_INDUSTRY")
                    rows[code].update(industry=value, industry_date=exported)
            dates = {row["industry_date"] for row in rows.values() if row["industry"]}
            if not dates:
                raise ValueError(f"{exchange}_INDUSTRY_EMPTY")
            if len(dates) != 1:
                raise ValueError(f"{exchange}_INDUSTRY_MIXED_DATES")
            counts[prefix + "_industry_date"] = dates.pop()
            counts[prefix + "_industry"] = sum(bool(row["industry"]) for row in rows.values())
            return rows

        twse, tpex = report(False), report(True)
        if twse.keys() & tpex.keys():
            raise ValueError("DUPLICATE_MARKET_ISSUER")
        return twse, tpex, counts

    def _market_inst_totals(self, day):
        """Only a verified two-board publication can supply signed same-day shares."""
        from core.institutional_flows import has_both_boards
        with db_session(self.db_path, readonly=True) as src:
            src.execute("BEGIN")
            if not has_both_boards(src, day):
                return {}
            rows = src.execute("""
                SELECT i.code, i.total_net, i.foreign_net, i.trust_net, i.dealer_net,
                       i.dealer_prop_net, i.dealer_hedge_net
                FROM institutional_daily AS i
                JOIN institutional_coverage AS c
                  ON c.trade_date=i.trade_date AND c.fetched_at=i.fetched_at
                WHERE i.trade_date=?
            """, (day,)).fetchall()
            if any(any(type(n) is not int or abs(n) > 10**16 for n in row[1:])
                   or sum(row[2:5]) != row[1] or sum(row[5:]) != row[4] for row in rows):
                return {}
            totals = {row[0]: row[1] for row in rows}
            return totals if len(totals) == len(rows) else {}

    def _write_market_snapshot(self, rows: Dict[str, Dict[str, Any]],
                               snapshot_date: str) -> int:
        """Publish valuation, classification and same-day institutional facts in one transaction."""
        if not rows:
            return 0
        os.makedirs(os.path.dirname(os.path.abspath(self.market_db_path)), exist_ok=True)
        with db_session(self.market_db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS market (
                    code TEXT PRIMARY KEY, board TEXT, pe REAL, yield REAL, pb REAL,
                    industry TEXT, inst_total REAL, fetched_at TEXT, snapshot_date TEXT)
            """)
            # 既有 market 表（fetch_daily_data.py 建立）沒有 snapshot_date；補欄位。
            # `yield` 是既有欄位名，SQLite 接受，且 DataProvider 的 SELECT 直接用它。
            cols = {r[1] for r in cur.execute("PRAGMA table_info(market)").fetchall()}
            if "snapshot_date" not in cols:
                cur.execute("ALTER TABLE market ADD COLUMN snapshot_date TEXT")
            if "industry_date" not in cols:
                cur.execute("ALTER TABLE market ADD COLUMN industry_date TEXT")
            yield_col = "yield" if "yield" in cols else "yield_value"
            now_ts = market_now().isoformat(timespec="microseconds")
            payload = [
                (code, r.get("board"), r.get("pe"), r.get("yield"), r.get("pb"),
                 r.get("industry") or None, r.get("inst_total"), now_ts, snapshot_date, r.get("industry_date"))
                for code, r in rows.items()
            ]
            cur.executemany(
                f"INSERT INTO market (code, board, pe, {yield_col}, pb, industry, inst_total, fetched_at, snapshot_date, industry_date)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(code) DO UPDATE SET"
                " board=excluded.board,"
                # 本輪有列 = 本輪快照的事實；缺值寫 NULL，不保留舊 PE/PB/產業
                # 再掛上新 snapshot_date（那會是「舊值冒充新鮮」）。
                " pe=excluded.pe,"
                f" {yield_col}=excluded.{yield_col},"
                " pb=excluded.pb,"
                " industry=excluded.industry, industry_date=excluded.industry_date,"
                " inst_total=excluded.inst_total,"
                " fetched_at=excluded.fetched_at,"
                " snapshot_date=excluded.snapshot_date",
                payload,
            )
            written = cur.execute(
                "SELECT COUNT(*) FROM market WHERE snapshot_date=? AND fetched_at=?", (snapshot_date, now_ts)
            ).fetchone()[0]
            if written != len(payload):
                raise ValueError("VALUATION_WRITE_INCOMPLETE")
            return written

    def sync_market_snapshot(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """Both boards publish only the latest valuation report. Never backdate it."""
        from core.exchange_quotes import quote_day

        day = quote_day(target_date)
        latest = quote_day()
        if day != latest:
            raise ValueError(f"MARKET_SNAPSHOT_ONLY_LATEST:{day}!={latest}")
        listed, otc, counts = self._fetch_market_snapshot_rows(day)
        if not listed or not otc or listed.keys() & otc.keys():
            raise ValueError("INCOMPLETE_MARKET_VALUATION")
        rows = {**listed, **otc}
        totals = self._market_inst_totals(day)
        for code, record in rows.items():
            record["inst_total"] = totals.get(code)
        matched = len(rows.keys() & totals.keys())
        written = self._write_market_snapshot(rows, day)
        return {
            **counts, "twse_count": len(listed), "tpex_count": len(otc), "total_updated": written,
            "snapshot_date": day, "inst_total_refreshed": matched > 0, "institutional_matches": matched,
            "pe_count": sum(row["pe"] is not None for row in rows.values()),
            "pb_count": sum(row["pb"] is not None for row in rows.values()),
            "yield_count": sum(row["yield"] is not None for row in rows.values()),
        }

    # ------------------------------------------------------------------
    # 1. 每日收盤行情
    # ------------------------------------------------------------------
    def sync_daily_quotes(self, target_date: Optional[str] = None, *, index_months: int = 1,
                          refresh_cache: bool = True, progress=None) -> Dict[str, Any]:
        """Publish a pair of reconciled, same-session TWSE and TPEx tables."""
        from core.exchange_quotes import publish, quote_day

        trade_date = quote_day(target_date)
        if progress:
            progress(f"  TWSE · {trade_date}")
        listed, index_close = self._fetch_twse_daily_quotes(trade_date)
        if progress:
            progress(f"  TPEx · {trade_date}")
        otc = self._fetch_tpex_daily_quotes(trade_date)
        merged = publish(self.db_path, trade_date, listed, otc, index_close=index_close)
        issues = {}
        updated = self._apply_quotes_to_tw_cache(merged, trade_date, issues=issues) if refresh_cache else 0
        index_updated, index_issue = False, None
        try:
            self.sync_index_history(trade_date, months=index_months, expected_close=index_close, progress=progress)
            index_updated = True
        except (ValueError, OSError) as exc:
            index_issue = str(exc)
        return {
            "twse_count": len(listed), "tpex_count": len(otc), "volume_unit": "shares",
            "updated_cache_files": updated, "cache_issues": issues,
            "total_updated": len(merged), "trade_date": trade_date, "index_updated": index_updated,
            "index_issue": index_issue,
        }

    def _apply_quotes_to_tw_cache(self, quotes, trade_date, *, issues=None) -> int:
        """Update only existing same-board files. Never mix quote sources to hide a gap."""
        from core.data_router import validate_cache_identity
        from core.exchange_quotes import merge_cache
        from core.trading_constants import is_foreign_currency_etf

        if not os.path.isdir(TW_CACHE_DIR):
            return 0
        issues = {} if issues is None else issues
        updated = 0
        for fname in sorted(os.listdir(TW_CACHE_DIR)):
            match = re.fullmatch(r"([0-9]{2}[0-9A-Z]{2,5})_(TWO?)\.json", fname)
            if not match:
                continue
            code, board = match.groups()
            q = quotes.get(code)
            if not q or is_foreign_currency_etf(code):
                continue
            path = os.path.join(TW_CACHE_DIR, fname)
            try:
                if q.get("board") != "." + board:
                    raise ValueError("BOARD_MISMATCH")
                if os.path.islink(path):
                    raise ValueError("SYMLINK")
                current = _load_json(path, None)
                if isinstance(current, dict):
                    validate_cache_identity(current, code, "." + board)
                merged = merge_cache(current, trade_date, q)
                merged["sym"] = f"{code}.{board}"
                # Updating an old date cannot make a stale cache look fresh.
                if trade_date == merged["dates"][-1]:
                    from core.market_time import market_now
                    merged["updated_at"] = market_now().strftime("%Y-%m-%d %H:%M:%S")
                if not _atomic_write_json(path, merged, indent=None):
                    raise ValueError("CACHE_WRITE_FAILED")
                updated += 1
            except ValueError as exc:
                issues[fname] = str(exc)
        return updated

    def sync_index_history(self, through=None, *, months=14, expected_close=None, progress=None):
        """Use the exchange's own range and activity reports, including the target month."""
        from core.taiex_history import update
        path = os.path.join(TW_CACHE_DIR, "TWII_index.json")
        return update(path, through, months=months, expected_close=expected_close, progress=progress)

    def _heal_twii_index(self) -> bool:
        """Restore sufficient history for the moving averages only when requested."""
        try:
            return self.sync_index_history(months=5)["sessions"] >= 65
        except (ValueError, OSError) as exc:
            print(f"[WARN] 無法核對加權指數歷史資料。{exc}", file=sys.stderr)
            return False

    def _sync_twii_index(self, days: int = 90) -> int:
        """Compatibility wrapper for callers expecting a count of updated files."""
        if type(days) is not int or not 1 <= days <= 1000:
            raise ValueError("Invalid index window")
        self.sync_index_history(months=1 + math.ceil(days / 18))
        return 1

    # ------------------------------------------------------------------
    # 2. 三大法人籌碼
    # ------------------------------------------------------------------
    def sync_institutional_chips(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """Publish both boards for the same verified close in signed shares."""
        from core.institutional_flows import publish, reporting_day
        day = reporting_day(target_date)
        twse = self._fetch_twse_t86(day)
        tpex = self._fetch_tpex_institutional(day)
        count = publish(self.db_path, day, twse, tpex)
        return {"trade_date": day, "twse_count": len(twse), "tpex_count": len(tpex), "total_updated": count}

    def _fetch_twse_t86(self, trade_date: str) -> List[dict]:
        from core.institutional_flows import parse_twse
        url = f"{_TWSE_URLS['t86']}&date={trade_date.replace('-', '')}"
        return parse_twse(_http_json(url), trade_date)

    def _fetch_tpex_institutional(self, trade_date: str) -> List[dict]:
        from core.institutional_flows import parse_tpex
        url = f"{_TPEX_URLS['insti']}&date={trade_date.replace('-', '/')}&response=json"
        return parse_tpex(_http_json(url, tpex=True), trade_date)

    def _update_chip_cache_month(self, year: int, month: int) -> int:
        """月度法人/投信持股比率快取 (data/chip_cache/<code>.json) 已由
        月度籌碼建置工具 負責建置; 官方日頻資料不寫入該檔
        (格式不同, 混寫會污染 core/event_pipeline 的 inst_ratio 消費)。
        回傳 0 並保留介面, 避免呼叫端 AttributeError。"""
        return 0

    # ------------------------------------------------------------------
    # 3. 月營收
    # ------------------------------------------------------------------
    def _fetch_revenue_rows(self) -> Tuple[List[dict], int, int]:
        """(TWSE t187ap05_L + TPEx mopsfin_t187ap05_O) → (rows, twse_n, tpex_n)"""
        rows: List[dict] = []
        twse_n = tpex_n = 0
        for url, is_tpex in ((_TWSE_URLS["revenue"], False), (_TPEX_URLS["revenue"], True)):
            data = _http_json(url, tpex=is_tpex)
            if not isinstance(data, list):
                continue
            for r in data:
                if not isinstance(r, dict):
                    continue
                code = str(r.get("公司代號") or r.get("SecuritiesCompanyCode") or "").strip()
                period = re.fullmatch(r"([0-9]{3}|(?:19|20)[0-9]{2})[/-]?(0[1-9]|1[0-2])",
                                      str(r.get("資料年月")).strip())
                revenue = _statement_number(r.get("營業收入-當月營收"))
                if not re.fullmatch(r"[0-9]{4,6}", code) or not period or revenue is None:
                    continue
                year = period[1] if len(period[1]) == 4 else str(1911 + int(period[1]))
                ym = f"{year}-{period[2]}"
                # MOPS t187ap05 reports NT$ thousands for every issuer. SQLite
                # and revenue_monthly.json use millions, including small issuers.
                revenue = revenue / 1000.0
                mom = _statement_number(r.get("營業收入-上月比較增減(%)"))
                yoy = _statement_number(r.get("營業收入-去年同月增減(%)"))
                if yoy is None:
                    last_y = _statement_number(r.get("營業收入-去年當月營收"))
                    if last_y is not None and last_y > 0:
                        yoy = (revenue / (last_y / 1000.0) - 1.0) * 100.0
                rows.append({"code": code, "ym": ym, "revenue": revenue,
                             "mom": mom, "yoy": yoy})
                if is_tpex:
                    tpex_n += 1
                else:
                    twse_n += 1
        return rows, twse_n, tpex_n

    def sync_monthly_revenue(self) -> Dict[str, Any]:
        """官方申報月營收同步 (TWSE t187ap05_L + TPEx mopsfin_t187ap05_O)。

        2026-09-30 還原(debug-deep10)。回傳 dict:
            {twse_count, tpex_count, total_updated, latest_ym}
        落庫 monthly_revenue 表, 並合併進 data/revenue_monthly.json
        (core/data_provider.get_financials 的實際消費檔)。
        """
        return self._write_revenue(*self._fetch_revenue_rows())

    def sync_revenue_history(self, through: str, months: int, *, progress=None):
        from core.revenue_archive import fetch_months
        return self._write_revenue(*fetch_months(through, months, progress=progress))

    def _write_revenue(self, rows, twse_n, tpex_n):
        stats = {"twse_count": twse_n, "tpex_count": tpex_n,
                 "total_updated": 0, "latest_ym": ""}
        if not rows or not twse_n or not tpex_n:
            return stats
        if len({(r["code"], r["ym"]) for r in rows}) != len(rows):
            raise ValueError("DUPLICATE_MONTHLY_REVENUE")
        stats["latest_ym"] = max(r["ym"] for r in rows)

        conn = get_db_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if any("exported" in row for row in rows):
                from core.sector_sessions import save_industries
                save_industries(conn, rows)
            conn.executemany(
                "INSERT OR REPLACE INTO monthly_revenue (code, year_month, revenue, mom_pct, yoy_pct)"
                " VALUES (?,?,?,?,?)",
                [(r["code"], r["ym"], r["revenue"], r["mom"], r["yoy"]) for r in rows],
            )
            conn.commit()
        finally:
            conn.close()
        stats["total_updated"] = len(rows)

        # 合併進 JSON 消費檔: 每檔每年月一筆, 已存在則覆寫, 依 ym 排序
        jpath = os.path.join(DATA_DIR, "revenue_monthly.json")
        # 2026-09-30 修復(debug-deep11): 讀不到就絕不寫回 (見 _load_json_for_merge 說明)
        merge_ok, db = _load_json_for_merge(jpath)
        if not merge_ok:
            stats["json_merged"] = False
            return stats
        for r in rows:
            series = db.get(r["code"], [])
            if not isinstance(series, list) or any(not isinstance(x, dict) or not x.get("ym") for x in series):
                stats["json_merged"] = False
                return stats
            item = {"ym": r["ym"], "revenue": round(r["revenue"], 3)}
            if r["mom"] is not None:
                item["mom"] = round(r["mom"], 2)
            if r["yoy"] is not None:
                item["yoy"] = round(r["yoy"], 2)
            series = [x for x in series if not (isinstance(x, dict) and x.get("ym") == r["ym"])]
            series.append(item)
            series.sort(key=lambda x: str(x.get("ym", "")))
            db[r["code"]] = series[-60:]   # 保留近 5 年, 避免檔案無限膨脹
        stats["json_merged"] = _atomic_write_json(jpath, db)
        return stats

    # ------------------------------------------------------------------
    # 4. 官方季 EPS (去虛胖常態年化)
    # ------------------------------------------------------------------
    def _fetch_eps_rows(self) -> Tuple[List[dict], int, int, int]:
        """(TWSE t187ap06_L_ci + TPEx mopsfin_t187ap14_O) → (rows, twse_n, tpex_n, debiased)"""
        rows: List[dict] = []
        twse_n = tpex_n = debiased = 0

        twse = _http_json(_TWSE_URLS["eps"])
        for r in (twse if isinstance(twse, list) else []):
            if not isinstance(r, dict):
                continue
            code = str(r.get("公司代號", "")).strip()
            period = _eps_period(r.get("年度"), r.get("季別"))
            if not re.fullmatch(r"[0-9]{4,6}", code) or not period:
                continue
            year, season = period
            op = _statement_number(r.get("營業利益（損失）"), r.get("營業利益"))
            pbt = _statement_number(r.get("稅前淨利（淨損）"), r.get("稅前淨利"))
            eps = _statement_number(r.get("基本每股盈餘（元）"), r.get("基本每股盈餘"))
            if eps is None:
                continue
            ann = normalize_and_annualize_eps(eps, season, op, None, pbt)
            rows.append({"code": code, "year": year,
                         "season": season, "eps": eps, "op": op, "pbt": pbt,
                         "annualized": ann})
            twse_n += 1
            if abs(ann - eps * (4.0 / season)) > 1e-9:
                debiased += 1

        tpex = _http_json(_TPEX_URLS["eps"], tpex=True)
        for r in (tpex if isinstance(tpex, list) else []):
            if not isinstance(r, dict):
                continue
            code = str(r.get("SecuritiesCompanyCode", "")).strip()
            period = _eps_period(r.get("Year"), r.get("季別"))
            if not re.fullmatch(r"[0-9]{4,6}", code) or not period:
                continue
            year, season = period
            op = _statement_number(r.get("營業利益"))
            non_op = _statement_number(r.get("營業外收入及支出"))
            eps = _statement_number(r.get("基本每股盈餘"))
            if eps is None:
                continue
            # TPEx 季報端點無「稅前淨利」, 以 營業利益 + 營業外收支 推算
            # (單一損益表下 稅前淨利 = 營業利益 + 營業外收入及支出)
            pbt = (op + non_op) if (op is not None and non_op is not None) else None
            ann = normalize_and_annualize_eps(eps, season, op, non_op, pbt)
            rows.append({"code": code, "year": year,
                         "season": season, "eps": eps, "op": op, "pbt": pbt,
                         "annualized": ann, "non_op": non_op})
            tpex_n += 1
            if abs(ann - eps * (4.0 / season)) > 1e-9:
                debiased += 1
        return rows, twse_n, tpex_n, debiased

    def sync_official_eps(self) -> Dict[str, Any]:
        """官方季 EPS 同步 + 去虛胖常態年化。

        2026-09-30 還原(debug-deep10)。回傳 dict:
            {twse_count, tpex_count, debiased_count, total_updated, latest_period}
        落庫 eps_quarterly (year 存西元年), 並合併進 data/eps_monthly.json
        (消費端 analyze.py / core/funnel_screener / get_financials 都把它當「年化 EPS」用)。
        """
        rows, twse_n, tpex_n, debiased = self._fetch_eps_rows()
        stats = {"twse_count": twse_n, "tpex_count": tpex_n, "debiased_count": debiased,
                 "total_updated": 0, "latest_period": ""}
        rows = [r for r in rows if r.get("year")]
        if not rows or not twse_n or not tpex_n:
            return stats
        if len({(r["code"], r["year"], r["season"]) for r in rows}) != len(rows):
            raise ValueError("DUPLICATE_EPS_STATEMENT")
        latest = max((int(r["year"]), r["season"]) for r in rows)
        stats["latest_period"] = f"{latest[0]}Q{latest[1]}"

        conn = get_db_connection(self.db_path)
        try:
            conn.executemany(
                "INSERT OR REPLACE INTO eps_quarterly"
                " (code, year, season, eps, op_income, non_op_income, pre_tax_income, eps_annualized)"
                " VALUES (?,?,?,?,?,?,?,?)",
                [(r["code"], int(r["year"]), r["season"], r["eps"], r.get("op"),
                  r.get("non_op"), r.get("pbt"), r["annualized"]) for r in rows],
            )
            conn.commit()
        finally:
            conn.close()
        stats["total_updated"] = len(rows)

        jpath = os.path.join(DATA_DIR, "eps_monthly.json")
        # 2026-09-30 修復(debug-deep11): 同上 — 讀不到就不寫回, 避免歷史 EPS 被洗掉
        merge_ok, db = _load_json_for_merge(jpath)
        if not merge_ok:
            stats["json_merged"] = False
            return stats
        for r in rows:
            code = r["code"]
            seq = db.get(code, [])
            if not isinstance(seq, list) or any(not isinstance(x, list) or len(x) < 2 for x in seq):
                stats["json_merged"] = False
                return stats
            label = f"{r['year']}Q{r['season']}"
            seq = [x for x in seq if not (isinstance(x, (list, tuple)) and len(x) >= 2 and x[0] == label)]
            seq.append([label, round(r["annualized"], 4)])
            seq.sort(key=lambda x: str(x[0]))
            db[code] = seq[-24:]
        stats["json_merged"] = _atomic_write_json(jpath, db)
        return stats

    # ------------------------------------------------------------------
    # 5. 現金股利與殖利率
    # ------------------------------------------------------------------
    def _fetch_dividend_events(self, symbol: str) -> Optional[List[Tuple[str, float]]]:
        """Validate the Yahoo event window before interpreting an empty list.

        Keep only complete calendar years. The first bucket in a rolling
        eight-year window can begin in December, the last is year-to-date.
        """
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
               "?interval=1d&range=8y&events=div%2Csplits")
        doc = _http_json(url)
        today = market_today()
        zone = timezone(timedelta(hours=8))

        def local_day(stamp):
            if type(stamp) is not int or stamp <= 0:
                raise ValueError("INVALID_EVENT_TIMESTAMP")
            return datetime.fromtimestamp(stamp, zone).date()

        try:
            chart = doc["chart"]
            result, = chart["result"]
            meta = result["meta"]
            if (chart.get("error") or meta["symbol"] != symbol or meta["currency"] != "TWD"
                    or meta["exchangeName"] != ("TWO" if symbol.endswith(".TWO") else "TAI")
                    or meta["exchangeTimezoneName"] != "Asia/Taipei" or meta["range"] != "8y"):
                return None
            days = [local_day(stamp) for stamp in result["timestamp"]]
            if (not days or days != sorted(set(days)) or days[-1] > today
                    or (today - days[-1]).days > 31):
                return None
            events = result.get("events", {})
            dividends = events.get("dividends", {})
            # Yahoo can restate old per-share amounts after a split. Never
            # mix those amounts with the unadjusted exchange close series.
            splits = events.get("splits", {})
            if not isinstance(dividends, dict) or not isinstance(splits, dict):
                return None
            first_year = max(today.year - 7, days[0].year + 1)
            for stamp, item in splits.items():
                day = local_day(item["date"])
                if str(item["date"]) != stamp or not days[0] <= day <= days[-1]:
                    return None
                first_year = max(first_year, day.year + 1)
            out = {}
            for stamp, item in dividends.items():
                day = local_day(item["date"])
                amount = item["amount"]
                if (str(item["date"]) != stamp or day not in days or day in out
                        or type(amount) not in (int, float) or not math.isfinite(amount) or amount <= 0):
                    return None
                out[day] = float(amount)
            return sorted((day.isoformat(), amt) for day, amt in out.items()
                          if first_year <= day.year < today.year)
        except (AttributeError, IndexError, KeyError, OSError, OverflowError, TypeError, ValueError):
            return None

    def _annual_avg_close(self, code: str) -> Dict[str, float]:
        """Require every exchange session in the same year, in unadjusted TWD."""
        from core.data_loader import read_exchange_history
        from core.trading_calendar import get_trading_days

        series = read_exchange_history(code)
        if series is None or series.empty:
            return {}
        out = {}
        for year, part in series.groupby(series.date.dt.year):
            if year >= market_today().year:
                continue
            expected = get_trading_days(f"{year}-01-01", f"{year}-12-31")
            if expected and part.date.dt.date.tolist() == expected:
                out[str(year)] = float(part.close.mean())
        return out

    def _dividend_targets(self):
        """Use local tracked instruments and exchange imports for untargeted refreshes."""
        from pathlib import Path
        from core.securities_master import SecuritiesMaster
        from core.stock_history import supports_history

        master = SecuritiesMaster.get()
        codes = set(self._tracked_codes())
        for path in Path(TW_CACHE_DIR).glob("*_TW*.json"):
            code = path.name.split("_")[0]
            security = master.lookup(code)
            if (supports_history(security) and not path.is_symlink() and path.is_file()
                    and path.name == f"{security.code}_{security.board[1:]}.json"):
                codes.add(code)
        return sorted(code for code in codes if supports_history(master.lookup(code)))

    def sync_dividends(self, codes: Optional[List[str]] = None, limit: Optional[int] = None,
                       time_budget_s: Optional[float] = None) -> Dict[str, Any]:
        """Download public distributions before locking the per-issuer merge."""
        from pathlib import Path
        from core.atomic_storage import exclusive_lock
        from core.stock_history import resolve_codes

        if limit is not None and (type(limit) is not int or limit <= 0):
            raise ValueError("請使用正整數指定股利補檔上限。")
        targets = self._dividend_targets() if codes is None else codes
        securities = resolve_codes(",".join(targets)) if targets else {}
        selected = list(securities.items())[:limit]
        stats = {"total_updated": 0, "yield_updated": 0, "attempted": len(selected),
                 "errors": 0, "failed_codes": [], "processed": 0}
        started = time.monotonic()
        updates = {}
        for idx, (code, security) in enumerate(selected):
            if time_budget_s is not None and idx and time.monotonic() - started > time_budget_s:
                break
            stats["processed"] += 1
            events = self._fetch_dividend_events(f"{code}{security.board}")
            if events is None:
                stats["errors"] += 1
                stats["failed_codes"].append(code)
            elif events:
                by_year: Dict[str, float] = {}
                for day, amt in events:
                    by_year[day[:4]] = by_year.get(day[:4], 0.0) + amt
                annual = {y: round(v, 6) for y, v in by_year.items()}
                avg = self._annual_avg_close(code)
                yields = {y: round(v / avg[y] * 100.0, 2) for y, v in annual.items() if avg.get(y)}
                updates[code] = (annual, yields)
            if (idx + 1) % 20 == 0:
                time.sleep(0.2)
        if not updates:
            return stats

        div_path = os.path.join(DATA_DIR, "dividend_monthly.json")
        yld_path = os.path.join(DATA_DIR, "divyield_monthly.json")
        with exclusive_lock(Path(DATA_DIR) / ".dividends.lock"):
            div_ok, div_db = _load_json_for_merge(div_path)
            yld_ok, yld_db = _load_json_for_merge(yld_path)
            if not div_ok or not yld_ok or any(
                    not isinstance(db.get(code, {}), dict) for code in updates for db in (div_db, yld_db)):
                stats["json_merged"] = False
                return stats
            db_rows = []
            for code, (annual, yields) in updates.items():
                div_db.setdefault(code, {}).update(annual)
                cached = yld_db.setdefault(code, {})
                for year, amount in annual.items():
                    db_rows.append((code, int(year), amount))
                    cached.pop(year, None)
                cached.update(yields)
                if not cached:
                    del yld_db[code]
                if yields:
                    stats["yield_updated"] += 1
            conn = get_db_connection(self.db_path)
            try:
                conn.executemany(
                    "INSERT OR REPLACE INTO dividends (code, year, cash_dividend) VALUES (?,?,?)",
                    db_rows,
                )
                conn.commit()
            finally:
                conn.close()
            stats["total_updated"] = len(updates)
            stats["json_merged"] = (_atomic_write_json(div_path, div_db)
                                    and _atomic_write_json(yld_path, yld_db))
        return stats

    def _dividend_priority_codes(self, limit: int) -> List[str]:
        """挑出股利最需要補抓的標的: 先補「完全沒資料」與「最新年度落後 2 年以上」的,
        再依代碼排序。避免 auto_sync 每次都只刷同一批低代碼。"""
        div_db = _load_json(os.path.join(DATA_DIR, "dividend_monthly.json"), {})
        this_year = market_today().year
        if not isinstance(div_db, dict):
            div_db = {}
        missing, aging = [], []
        for code in self._dividend_targets():
            series = div_db.get(code)
            years = series.keys() if isinstance(series, dict) else ()
            if not years:
                missing.append(code)
                continue
            try:
                newest = max(int(y) for y in years)
            except ValueError:
                aging.append(code)
                continue
            if newest < this_year - 1:
                aging.append(code)
        return (missing + aging)[:limit]

    def auto_sync_if_needed(
        self,
        max_age_hours: float = 24.0,
        codes: Optional[List[str]] = None
    ) -> Dict[str, int]:
        """
        Run all sync tasks if data is stale (older than max_age_hours).
        Returns a dict of {task_name: records_synced}.

        2026-09-30 (debug-deep10): 各 sync_* 現已回傳 dict, 這裡取 total_updated 記錄數;
        股利任務預設限 200 檔 (Yahoo 逐檔請求, 全市場近 2000 檔會跑數十分鐘且易被限流),
        完整補檔請用 `python main.py sync --type dividend --codes ...`。
        """
        results: Dict[str, int] = {}
        conn = get_db_connection(self.db_path)
        c = conn.cursor()
        # 2026-09-29 修復(debug-deep7): 原 conn.close() 無 finally — 第一支 SELECT 在 DB 鎖死
        #   等例外時直接向上拋, 連線洩漏。呼叫端(main.py 全域保鮮閘門)本就 try/except 包住,
        #   這裡保證連線必關。
        try:
            now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            threshold = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).strftime("%Y-%m-%dT%H:%M:%S")

            tasks = [
                ("daily_quotes", lambda: self.sync_daily_quotes()),
                ("institutional_chips", lambda: self.sync_institutional_chips()),
                ("monthly_revenue", self.sync_monthly_revenue),
                ("official_eps", self.sync_official_eps),
                ("dividends", lambda: self.sync_dividends(
                    codes=self._dividend_priority_codes(200), time_budget_s=45.0)),
            ]

            for task_name, task_fn in tasks:
                c.execute("SELECT last_sync FROM sync_log WHERE task = ?", (task_name,))
                row = c.fetchone()
                if row is None or row[0] < threshold:
                    try:
                        res = task_fn()
                        n = int(res.get("total_updated", 0)) if isinstance(res, dict) else int(res or 0)
                        ok = n > 0
                        # 2026-09-30: 雙邊源 (TWSE + TPEx) 任一邊全滅 = 半套資料, 必須視為失敗,
                        # 否則 sync_log 寫成成功後 24h 內不再重試, 上櫃/上市會長期缺一根。
                        if ok and isinstance(res, dict) and "twse_count" in res and "tpex_count" in res:
                            ok = source_error(res) is None
                        if task_name == "daily_quotes" and isinstance(res, dict):
                            if res.get("index_issue") or res.get("cache_issues"):
                                ok = False
                        # 股利任務: 源正常但「該檔無股利資料」是事實而非故障, 以 errors 判斷
                        if task_name == "dividends" and isinstance(res, dict):
                            if res.get("attempted") == 0:
                                results[task_name] = 0
                                continue
                            ok = dividend_error(res) is None
                        # 抓不到任何資料 (官方源故障/非交易日) 一律視為失敗: 不寫 sync_log,
                        # 否則 24 小時內全部跳過 = 假新鮮 (2026-09-29 的教訓)。
                        if not ok:
                            results[task_name] = -1
                            continue
                        results[task_name] = n
                        c.execute(
                            "INSERT OR REPLACE INTO sync_log (task, last_sync) VALUES (?, ?)",
                            (task_name, now_str)
                        )
                        conn.commit()
                    except Exception:
                        results[task_name] = -1
                else:
                    results[task_name] = 0
        finally:
            conn.close()
        return results


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="台灣市場多源數據同步工具")
    parser.add_argument("--code", default=None, help="股票代碼 (僅股利任務使用)")
    parser.add_argument("--task", choices=["quotes", "chips", "revenue", "eps", "dividends", "all"],
                        default="all", help="同步任務類別")
    parser.add_argument("--date", default=None, help="目標交易日 (YYYY-MM-DD, 預設最新應有交易日)")
    parser.add_argument("--limit", type=int, default=None, help="股利任務檔數上限")
    args = parser.parse_args()

    syncer = MarketDataSync()
    if args.task == "quotes":
        print(syncer.sync_daily_quotes(args.date))
    elif args.task == "chips":
        print(syncer.sync_institutional_chips(args.date))
    elif args.task == "revenue":
        print(syncer.sync_monthly_revenue())
    elif args.task == "eps":
        print(syncer.sync_official_eps())
    elif args.task == "dividends":
        print(syncer.sync_dividends(codes=[args.code] if args.code else None, limit=args.limit))
    else:
        results = syncer.auto_sync_if_needed()
        for task, count in results.items():
            print(f"  {task}: {count} records synced")


if __name__ == "__main__":
    main()

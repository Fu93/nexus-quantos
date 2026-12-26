# -*- coding: utf-8 -*-
"""
core/market_data_sync.py
台灣市場多源數據自動同步引擎 (Market Data Synchronizer)

2026-09-30 (debug-deep10): 五個 sync_* 過往為 pyc 還原未完成的 NotImplementedError stub,
    導致 main.py 兩處「全域數據自動保鮮 (Auto-Heal Sync)」呼叫點 (scan/dashboard/event/
    darkhorse/revenue/sector/risk/workflow) 全部靜默無效 — 每次跑都回 -1 卻被 except 吞掉,
    sync_log 卻被寫成「已同步」→ 假新鮮。本檔以官方 OpenAPI Bulk 端點全數還原:
      行情  : TWSE MI_INDEX「每日收盤行情」+ TPEx tpex_mainboard_daily_close_quotes
      法人  : TWSE T86 + TPEx tpex_3insti_daily_trading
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
from datetime import date, timedelta, datetime, timezone
from typing import Optional, Dict, Any, List, Tuple
from core.board_registry import guess_board
from core.db_helper import get_db_connection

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
    "quotes": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
    "insti": "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading",
    "revenue": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
    "eps": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O",
    "valuation": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis",
    "industry": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
}


def _http_json(url: str, tpex: bool = False, timeout: int = 30, retries: int = 3) -> Any:
    """抓取 JSON。TPEx 需略過憑證驗證；429 自動退避重試。失敗回 None (不拋)。"""
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=_UA)
            if tpex:
                with urllib.request.urlopen(req, timeout=timeout, context=_TPEX_SSL) as r:
                    return json.loads(r.read().decode("utf-8"))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as he:
            if he.code == 429 and attempt < retries:
                time.sleep(1.0 * (attempt + 1))
                continue
            return None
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


def _scalar_db(db_path: str, sql: str, params: tuple = ()) -> Any:
    """內部唯讀 scalar 查詢；失敗回 None，不建立 DB。"""
    try:
        from core.db_helper import get_db_connection
        conn = get_db_connection(db_path, readonly=True)
        try:
            row = conn.execute(sql, params).fetchone()
            return row[0] if row else None
        finally:
            conn.close()
    except Exception:
        return None


def _atomic_write_json(path: str, payload: Any, indent: Optional[int] = 1) -> bool:
    """原子寫 JSON。tmp 檔名帶 pid+thread id, 避免並行寫同一路徑互相覆寫 (見
    core/data_router.write_local_cache 同款修法)。"""
    tmp = None
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=indent)
            f.flush()
        os.replace(tmp, path)
        return True
    except BaseException:
        if tmp:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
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
        sync_institutional_chips -- 同步三大法人籌碼 (TWSE 分點資料)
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
                dealer_prop_net INTEGER DEFAULT 0,
                dealer_hedge_net INTEGER DEFAULT 0,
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
    @staticmethod
    def _resolve_trade_date(target_date: Optional[str] = None) -> str:
        """同步目標交易日。未指定時取台北時區語義下「應有的最新一根」(與
        core/data_router._fetch_primary 同一判準), 避免週末/盤中把未收盤日寫成資料。"""
        if target_date:
            n = _normalize_date(target_date)
            if n:
                return n
        try:
            from core.data_router import _expected_latest_tw_bar_day
            return _expected_latest_tw_bar_day().strftime("%Y-%m-%d")
        except Exception:
            return datetime.now().strftime("%Y-%m-%d")

    @staticmethod
    def _require_trading_day(target_date: str) -> str:
        """顯式指定日期時必須是交易日；否則官方端點可能回空、或把上一個交易日
        的資料寫到週末/假日 (2026-10-18 實測風險: TPEx 端點只給當日，若 target
        是週六，會把週五報價寫成週六)。失敗一律 raise，不靜默回退。"""
        n = _normalize_date(target_date)
        if not n:
            raise ValueError(f"INVALID_TARGET_DATE:{target_date!r}")
        from datetime import date as _date
        from core.trading_calendar import is_trading_day
        if not is_trading_day(_date.fromisoformat(n)):
            raise ValueError(f"NOT_A_TRADING_DAY:{n}")
        return n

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

    def _fetch_twse_daily_quotes(self, trade_date: str) -> Tuple[Dict[str, Dict[str, float]], Optional[float]]:
        """TWSE MI_INDEX → ({code: {o,h,l,c,v}}, 加權指數收盤)。"""
        url = f"{_TWSE_URLS['mi_index']}&date={trade_date.replace('-', '')}"
        d = _http_json(url)
        if not isinstance(d, dict) or d.get("stat") != "OK":
            return {}, None
        quotes: Dict[str, Dict[str, float]] = {}
        twii_close = None
        for tbl in (d.get("tables") or []):
            title = str(tbl.get("title") or "")
            flds = tbl.get("fields") or []
            rows = tbl.get("data") or []
            if "價格指數" in title and flds and "指數" in flds:
                for row in rows:
                    if row and str(row[0]).strip() == "發行量加權股價指數":
                        twii_close = _clean_num(row[1])
                        break
            if "每日收盤行情" not in title or not flds or not rows:
                continue
            try:
                i_c = flds.index("證券代號"); i_o = flds.index("開盤價")
                i_h = flds.index("最高價"); i_l = flds.index("最低價")
                i_p = flds.index("收盤價"); i_v = flds.index("成交股數")
            except ValueError:
                continue
            for row in rows:
                if len(row) <= i_v:
                    continue
                code = _clean_code(row[i_c])
                close = _clean_num(row[i_p])
                if not code or close is None or close <= 0:
                    continue
                quotes[code] = {
                    "o": _clean_num(row[i_o]) or close,
                    "h": _clean_num(row[i_h]) or close,
                    "l": _clean_num(row[i_l]) or close,
                    "c": close,
                    "v": _clean_num(row[i_v]) or 0.0,
                }
        return quotes, twii_close

    def _fetch_tpex_daily_quotes(self) -> Tuple[Dict[str, Dict[str, float]], str]:
        """TPEx 每日收盤行情 (僅當日, 官方端點無日期參數) → ({code:...}, 交易日)。

        2026-09-30: 實測此端點體積大 (11,772 列) 且 chunked transfer 會被伺服器截斷,
        單次成功率約 60% (IncompleteRead / ConnectionReset) → 提高重試次數與 timeout,
        否則每日同步會有 4 成機率整個上櫃半邊缺能。
        """
        rows = _http_json(_TPEX_URLS["quotes"], tpex=True, timeout=60, retries=6)
        if not isinstance(rows, list):
            return {}, ""
        quotes: Dict[str, Dict[str, float]] = {}
        trade_date = ""
        for r in rows:
            code = _clean_code(r.get("SecuritiesCompanyCode"))
            close = _clean_num(r.get("Close"))
            if not code or close is None or close <= 0:
                continue
            if not trade_date:
                trade_date = _normalize_date(r.get("Date"))
            quotes[code] = {
                "o": _clean_num(r.get("Open")) or close,
                "h": _clean_num(r.get("High")) or close,
                "l": _clean_num(r.get("Low")) or close,
                "c": close,
                "v": (_clean_num(r.get("TradingShares")) or 0.0) / 1000.0,  # 股 → 張
            }
        return quotes, trade_date

    # ------------------------------------------------------------------
    # 0. 全市場估值/產業快照 (官方 Bulk, 無逐檔請求)
    # ------------------------------------------------------------------
    @staticmethod
    def _clean_industry(value: Any) -> str:
        """官方產業別欄位可能是 '31' / 31 / '31.0'; 統一存成既有格式的代碼字串。"""
        s = re.sub(r"<[^>]+>", "", str(value or "")).strip()
        if not s:
            return ""
        n = _clean_num(s)
        if n is not None and float(n).is_integer():
            return str(int(n))
        return s

    def _fetch_market_snapshot_rows(
        self,
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, int]]:
        """官方估值 (BWIBBU_ALL / TPEx peratio) + 產業別 → (twse, tpex, counts).

        2026-10-18 新增: 市場快照不得再依賴逐檔 Yahoo/fetch_daily_data 的 45 檔 universe。
        這裡只打 4 個官方 Bulk 端點; 任一來源失敗回空 dict, 由呼叫端標記 partial/error,
        絕不以舊值或合成值冒充本輪快照。
        """
        counts = {
            "twse_valuation": 0, "tpex_valuation": 0,
            "twse_industry": 0, "tpex_industry": 0,
        }

        twse_base: Dict[str, Dict[str, Any]] = {}
        twse_raw = _http_json(_TWSE_URLS["valuation"], timeout=45, retries=3)
        if isinstance(twse_raw, list):
            for r in twse_raw:
                code = _clean_code(r.get("Code"))
                if not code:
                    continue
                pe = _clean_num(r.get("PEratio"))
                yld = _clean_num(r.get("DividendYield"))
                pb = _clean_num(r.get("PBratio"))
                if pe is not None and pe <= 0:
                    pe = None
                if pb is not None and pb <= 0:
                    pb = None
                if yld is not None and yld < 0:
                    yld = None
                if pe is None and yld is None and pb is None:
                    continue
                twse_base[code] = {"board": ".TW", "pe": pe, "yield": yld, "pb": pb,
                                   "industry": ""}
            counts["twse_valuation"] = len(twse_base)

        tpex_base: Dict[str, Dict[str, Any]] = {}
        tpex_raw = _http_json(_TPEX_URLS["valuation"], tpex=True, timeout=60, retries=6)
        if isinstance(tpex_raw, list):
            for r in tpex_raw:
                code = _clean_code(r.get("SecuritiesCompanyCode"))
                if not code:
                    continue
                pe = _clean_num(r.get("PriceEarningRatio"))
                yld = _clean_num(r.get("YieldRatio"))
                pb = _clean_num(r.get("PriceBookRatio"))
                if pe is not None and pe <= 0:
                    pe = None
                if pb is not None and pb <= 0:
                    pb = None
                if yld is not None and yld < 0:
                    yld = None
                if pe is None and yld is None and pb is None:
                    continue
                tpex_base[code] = {"board": ".TWO", "pe": pe, "yield": yld, "pb": pb,
                                   "industry": ""}
            counts["tpex_valuation"] = len(tpex_base)

        twse_ind = _http_json(_TWSE_URLS["industry"], timeout=45, retries=3)
        if isinstance(twse_ind, list):
            for r in twse_ind:
                code = _clean_code(r.get("公司代號"))
                industry = self._clean_industry(r.get("產業別"))
                if code and industry and code in twse_base:
                    twse_base[code]["industry"] = industry
                    counts["twse_industry"] += 1

        tpex_ind = _http_json(_TPEX_URLS["industry"], tpex=True, timeout=45, retries=4)
        if isinstance(tpex_ind, list):
            for r in tpex_ind:
                code = _clean_code(r.get("SecuritiesCompanyCode"))
                industry = self._clean_industry(r.get("SecuritiesIndustryCode"))
                if code and industry and code in tpex_base:
                    tpex_base[code]["industry"] = industry
                    counts["tpex_industry"] += 1

        return twse_base, tpex_base, counts

    def _write_market_snapshot(self, rows: Dict[str, Dict[str, Any]],
                               snapshot_date: str) -> int:
        """UPSERT 至 data/market_data.db 的 market 表。

        本輪有列 = 本輪快照的事實；pe/yield/pb/industry 缺值一律寫 NULL，不保留
        舊值再掛上新 snapshot_date（舊值冒充新鮮）。inst_total 由
        `_refresh_market_inst_totals` 在 institutional_daily 同日可用的情況下刷新；
        若不可用，sync_market_snapshot 會回報 INST_TOTAL_NOT_REFRESHED。
        """
        if not rows:
            return 0
        os.makedirs(os.path.dirname(os.path.abspath(self.market_db_path)), exist_ok=True)
        conn = get_db_connection(self.market_db_path)
        try:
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
            yield_col = "yield" if "yield" in cols else "yield_value"
            now_ts = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            payload = [
                (code, r.get("board"), r.get("pe"), r.get("yield"), r.get("pb"),
                 r.get("industry") or None, now_ts, snapshot_date)
                for code, r in rows.items()
            ]
            cur.executemany(
                f"INSERT INTO market (code, board, pe, {yield_col}, pb, industry, inst_total, fetched_at, snapshot_date)"
                " VALUES (?,?,?,?,?,?,NULL,?,?)"
                " ON CONFLICT(code) DO UPDATE SET"
                " board=excluded.board,"
                # 本輪有列 = 本輪快照的事實；缺值寫 NULL，不保留舊 PE/PB/產業
                # 再掛上新 snapshot_date（那會是「舊值冒充新鮮」）。
                " pe=excluded.pe,"
                f" {yield_col}=excluded.{yield_col},"
                " pb=excluded.pb,"
                " industry=excluded.industry,"
                " fetched_at=excluded.fetched_at,"
                " snapshot_date=excluded.snapshot_date",
                payload,
            )
            conn.commit()
            return len(payload)
        finally:
            conn.close()

    def _refresh_market_inst_totals(self, snapshot_date: str) -> bool:
        """把 market.inst_total 對齊同一天的 institutional_daily.total_net。

        market 表的 inst_total 是 T86 當日買賣超（股），不是持股餘額。若只更新
        PE/PB/industry 卻保留舊 inst_total，會讓新 snapshot_date 看起來涵蓋一個
        過期欄位。只有 institutional_daily 的 latest 正好等於 snapshot_date 才刷新；
        否則不動，並由 caller 回報 false。
        """
        try:
            inst_latest = _scalar_db(self.db_path, "SELECT MAX(trade_date) FROM institutional_daily")
            if not inst_latest or str(inst_latest) != snapshot_date:
                return False
            from core.db_helper import get_db_connection as _get_conn
            src = _get_conn(self.db_path, readonly=True)
            try:
                rows = src.execute(
                    "SELECT code, total_net FROM institutional_daily WHERE trade_date=?",
                    (snapshot_date,),
                ).fetchall()
            finally:
                src.close()
            if not rows:
                return False
            dst = _get_conn(self.market_db_path)
            try:
                # 先清空本輪 snapshot 的 inst_total，再用同日法人資料填回；
                # 沒有當日法人的代號寧可 NULL，也不留舊值假裝新鮮。
                dst.execute("UPDATE market SET inst_total=NULL WHERE snapshot_date=?", (snapshot_date,))
                dst.executemany(
                    "UPDATE market SET inst_total=? WHERE code=? AND snapshot_date=?",
                    [(r[1], r[0], snapshot_date) for r in rows],
                )
                dst.commit()
            finally:
                dst.close()
            return True
        except Exception:
            return False

    def sync_market_snapshot(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """全市場估值/產業快照同步 (TWSE BWIBBU_ALL + TPEx peratio + 產業別)。

        回傳 {twse_count, tpex_count, total_updated, snapshot_date, ...counts}。
        兩邊都空 → 不寫入, total_updated=0, 呼叫端必須視為失敗。
        """
        snapshot_date = self._resolve_trade_date(target_date)
        if target_date:
            snapshot_date = self._require_trading_day(snapshot_date)
            # 估值端點是「當前快照」不是歷史表；指定非最新交易日會把今天/上一個
            # 交易日的估值貼到錯的日期。只允許 expected_latest_tw_bar_day。
            try:
                from core.data_router import _expected_latest_tw_bar_day
                expected = _expected_latest_tw_bar_day().strftime("%Y-%m-%d")
            except Exception:
                expected = ""
            if expected and snapshot_date != expected:
                raise ValueError(
                    f"MARKET_SNAPSHOT_ONLY_LATEST:{snapshot_date}!={expected}"
                )
        twse_rows, tpex_rows, counts = self._fetch_market_snapshot_rows()
        stats: Dict[str, Any] = {
            "twse_count": len(twse_rows),
            "tpex_count": len(tpex_rows),
            "total_updated": 0,
            "snapshot_date": snapshot_date,
        }
        stats.update(counts)
        if not twse_rows and not tpex_rows:
            return stats
        merged = {**twse_rows, **tpex_rows}
        stats["total_updated"] = self._write_market_snapshot(merged, snapshot_date)
        stats["inst_total_refreshed"] = self._refresh_market_inst_totals(snapshot_date)
        return stats

    # ------------------------------------------------------------------
    # 1. 每日收盤行情
    # ------------------------------------------------------------------
    def sync_daily_quotes(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """全市場每日收盤行情同步 (TWSE MI_INDEX + TPEx 官方 Bulk)。

        2026-09-30 還原(debug-deep10)。回傳 dict:
            {twse_count, tpex_count, updated_cache_files, total_updated, trade_date}

        這是 K 線保鮮的正解: 2 次 HTTP 請求即可補齊全部 470+ 檔 tw_cache 最後一根,
        不必逐檔打 Yahoo (舊的 get_kline 逐檔補抓會 470 次請求)。
        """
        trade_date = self._resolve_trade_date(target_date)
        if target_date:
            trade_date = self._require_trading_day(trade_date)
        twse_q, twii_close = self._fetch_twse_daily_quotes(trade_date)
        tpex_q, tpex_date = self._fetch_tpex_daily_quotes()
        # TPEx 端點只給當日; 若呼叫端未指定日期且官方回傳了別的日期, 以官方為準。
        # 若明確指定歷史/未來日期，TPEx 仍只回當日 → 混寫會產生假日期，必須中止。
        if target_date and tpex_q and tpex_date and tpex_date != trade_date:
            raise ValueError(f"TPEX_DATE_MISMATCH:{tpex_date}!={trade_date}")
        if not target_date and tpex_date and tpex_date != trade_date:
            trade_date = tpex_date

        stats = {
            "twse_count": len(twse_q),
            "tpex_count": len(tpex_q),
            "updated_cache_files": 0,
            "repaired_cache_files": 0,
            "total_updated": 0,
            "trade_date": trade_date,
        }
        merged = {**twse_q, **tpex_q}
        if not merged:
            return stats

        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn = get_db_connection(self.db_path)
        try:
            rows = [
                (code, trade_date, q["o"], q["h"], q["l"], q["c"], q["v"])
                for code, q in merged.items()
            ]
            conn.executemany(
                "INSERT OR REPLACE INTO daily_quotes (code, date, open, high, low, close, volume)"
                " VALUES (?,?,?,?,?,?,?)",
                rows,
            )
            conn.commit()
            stats["total_updated"] = len(rows)
        finally:
            conn.close()

        stats["updated_cache_files"] = self._apply_quotes_to_tw_cache(merged, trade_date)
        stats["repaired_cache_files"] = self._repair_holed_tw_cache()
        if twii_close is not None:
            self._apply_twii_to_cache(trade_date, twii_close)
        return stats

    @staticmethod
    def _is_next_trading_day(last_date: str, trade_date: str) -> bool:
        """last_date 與 trade_date 之間有沒有交易日 (有的話就是「補根」而非「接續」)。

        2026-09-30: 官方每日 Bulk 只能給當日一根。若快取停滯了兩個交易日以上, 直接 append
        會在 K 線序列中留下永久空洞 (實測 2359: 09-24 直接跳 09-30, 中間三根不見),
        MA/ATR/形態計算全被扭曲 —— 這種檔案必須整段重抓, 不能只補一根。
        """
        try:
            from datetime import date as _date
            from core.trading_calendar import is_trading_day
            d = _date(*[int(x) for x in last_date.split("-")])
            end = _date(*[int(x) for x in trade_date.split("-")])
            cur = d + timedelta(days=1)
            while cur < end:
                if is_trading_day(cur):
                    return False
                cur += timedelta(days=1)
            return True
        except Exception:
            # 日曆層不可用時採保守態度: 差一天就當接續, 差兩天以上重抓
            try:
                a = date(*[int(x) for x in last_date.split("-")])
                b = date(*[int(x) for x in trade_date.split("-")])
                return (b - a).days <= 4
            except Exception:
                return False

    def _refresh_gapped_tw_cache(self, filenames: List[str]) -> int:
        """對序列有空洞的快取檔做整段重抓 (直接走 Yahoo 次級源)。

        2026-09-30: 必須 force_source="SECONDARY" — DataRouter 一級源就是本地快取本身
        (且只檢查 dates[-1] 新不新鮮, 檢查不出序列中间的空洞), 讓它自補會拿到同一份
        壞資料空轉。
        """
        if not filenames:
            return 0
        fixed = 0
        try:
            from core.data_router import DataRouter
            router = DataRouter()
        except Exception as e:
            # 2026-10-04 修復(debug-deep13): 舊碼這裡是無聲的 `return 0`。
            #   回傳 0 的語意是「沒有需要修的檔」= 成功且無事可做; 但「DataRouter
            #   根本建不起來」是完全沒修。兩者回傳值完全相同 → 呼叫端
            #   (_repair_holed_tw_cache / _apply_quotes_to_tw_cache) 會把它加進
            #   `updated` 並向上回報成功, 空洞永久留在序列裡而無人知情
            #   (缺 K 棒會讓 MA/ATR/形態計算全錯)。
            #   只補日誌不動回傳語意: 上層用這個數字做統計, 改成哨兵值會波及其他呼叫端。
            print(f"[WARN] DataRouter 建構失敗, {len(filenames)} 個空洞快取檔本輪未修復 "
                  f"(回傳的 0 代表「未修復」而非「無需修復」): {type(e).__name__}: {e}")
            return 0
        exp = self._resolve_trade_date()
        failed = 0
        for fname in filenames:
            code = _clean_code(os.path.splitext(fname)[0].split("_")[0])
            board = ".TWO" if fname.upper().endswith("TWO.JSON") else ".TW"
            if not code:
                continue
            try:
                dates, o, h, l, c, v = router.get_ohlcv(f"{code}{board}", range_="1y",
                                                         force_source="SECONDARY")
                if dates and c and len(c) >= 10 and dates[-1] >= exp:
                    if router.write_local_cache(code, board, dates, o, h, l, c, v):
                        fixed += 1
            except Exception:
                failed += 1
                continue
        if failed:
            # 全批失敗時明確說出「本輪空洞沒修掉」, 避免上層把 0 讀成「無需修」。
            note = " (全批失敗, 空洞未被修補)" if fixed == 0 else ""
            print(f"[WARN] 空洞修復 {fixed} 成功 / {failed} 失敗{note} (共 {len(filenames)} 檔)")
        return fixed

    def _market_day_reference(self, window: int = 20, lookback: int = 40) -> List[str]:
        """推導「市場實際有交易的日期」序列 (作為空洞判定的基準)。

        2029-09-30 實測教訓: 不可用 core/trading_calendar.is_trading_day 當唯一基準 —
        2026-09-28 全市場停市 (颱風/休市), 但日曆判為交易日 → 481 檔被誤判成
        「缺 09-28 這根 K」。改以「出現次數 ≥ 一半檔數」的日期為市場實際交易日,
        自動吸收任何日曆沒記錄的臨時休市。
        """
        if not os.path.isdir(TW_CACHE_DIR):
            return []
        counter: Dict[str, int] = {}
        files = 0
        for fname in os.listdir(TW_CACHE_DIR):
            if not fname.endswith(".json") or fname.startswith("TWII"):
                continue
            kd = _load_json(os.path.join(TW_CACHE_DIR, fname), None)
            if not isinstance(kd, dict):
                continue
            dates = kd.get("dates") or []
            if len(dates) < 10:
                continue
            files += 1
            for ds in {str(x) for x in dates[-lookback:]}:
                counter[ds] = counter.get(ds, 0) + 1
        if not files:
            return []
        threshold = max(3, int(files * 0.5))
        return sorted(ds for ds, n in counter.items() if n >= threshold)[-window:]

    def _repair_holed_tw_cache(self, limit: int = 120) -> int:
        """掃描 K 線序列內部是否有交易日空洞, 有則整段重抓 (自癒網)。

        2026-09-30 新增: 官方每日 Bulk 只能給當日一根, 連續漏跑時 append 會在序列中
        留下永久缺口 (缺 K 棒會讓 MA/ATR/形態計算全錯)。基準日曆見 _market_day_reference。
        """
        expected = self._market_day_reference()
        if not expected or not os.path.isdir(TW_CACHE_DIR):
            return 0
        exp_set = set(expected)
        holed: List[str] = []
        for fname in os.listdir(TW_CACHE_DIR):
            if not fname.endswith(".json") or fname.startswith("TWII"):
                continue
            kd = _load_json(os.path.join(TW_CACHE_DIR, fname), None)
            if not isinstance(kd, dict):
                holed.append(fname)
                continue
            dates = [str(x) for x in (kd.get("dates") or [])]
            if len(dates) < 10:
                continue
            # 只檢查「序列內部」: 晚於該檔最後一根的日期不算空洞 (那是新鮮度問題)
            interior = {d for d in exp_set if dates[0] < d < dates[-1]}
            if interior - set(dates):
                holed.append(fname)
        return self._refresh_gapped_tw_cache(holed[:limit])

    def _apply_quotes_to_tw_cache(self, quotes: Dict[str, Dict[str, float]], trade_date: str) -> int:
        """把官方收盤價增量寫入「已存在的」tw_cache 檔 (原檔補根/覆寫該日, 不新建)。

        長度防護: 先把所有陣列裁到同長, 再 append/覆寫 — 舊碼直接 kd['c'][idx] 寫入,
        遇到長度不一致的壞檔會 IndexError 或錯位, 讓整檔靜默留舊值。
        空洞檔 (停滯超過一個交易日) 不硬 append, 交由 _refresh_gapped_tw_cache 整段重抓。
        """
        if not os.path.isdir(TW_CACHE_DIR):
            return 0
        updated = 0
        gapped: List[str] = []
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for fname in os.listdir(TW_CACHE_DIR):
            if not fname.endswith(".json") or fname.startswith("TWII"):
                continue
            code = _clean_code(os.path.splitext(fname)[0].split("_")[0])
            q = quotes.get(code)
            if not code or not q:
                continue
            fpath = os.path.join(TW_CACHE_DIR, fname)
            kd = _load_json(fpath, None)
            if not isinstance(kd, dict):
                continue
            dates = kd.get("dates") or []
            if not dates:
                continue
            n = min([len(dates)] + [len(kd.get(k) or []) for k in ("o", "h", "l", "c", "v")] +
                    [len(dates)])
            for k in ("o", "h", "l", "c", "v"):
                arr = kd.get(k)
                if isinstance(arr, list) and len(arr) > n:
                    del arr[n:]
            dates = kd["dates"][:n]
            if trade_date in dates:
                idx = dates.index(trade_date)
                for k in ("o", "h", "l", "c", "v"):
                    kd.setdefault(k, [None] * len(dates))
                kd["c"][idx] = q["c"]; kd["o"][idx] = q["o"]
                kd["h"][idx] = q["h"]; kd["l"][idx] = q["l"]; kd["v"][idx] = q["v"]
            elif not self._is_next_trading_day(dates[-1], trade_date):
                gapped.append(fname)
                continue
            else:
                dates.append(trade_date)
                kd.setdefault("c", []).append(q["c"])
                kd.setdefault("o", []).append(q["o"])
                kd.setdefault("h", []).append(q["h"])
                kd.setdefault("l", []).append(q["l"])
                kd.setdefault("v", []).append(q["v"])
            kd["dates"] = dates
            # 一律收斂成等長、無 null 的序列: 下游 DataProvider 會直接 float() 這些值,
            # 一格 null 就讓整檔報廢 (實測 3064 成交量 null → get_kline 直接 TypeError)
            n2 = len(dates)
            for key, fb in (("c", q["c"]), ("o", q["o"]), ("h", q["h"]), ("l", q["l"]), ("v", 0.0)):
                raw_arr = [_clean_num(x) for x in (kd.get(key) or [])][:n2]
                raw_arr = raw_arr + [None] * (n2 - len(raw_arr))
                # 2026-10-11 修復(P2-5, 深度審計): 舊碼 `x if x is not None else fb` 會用
                #   「今日報價 fb」填充所有歷史空洞 → 歷史列被今日價污染（失真且不當）。
                #   改為正規 forward fill（沿用前一根）；僅在整段完全無有效值時才以 fb 保底，
                #   維持「等長、無 null」的既有契約（下游 DataProvider 直接 float() 這些值）。
                filled = []
                last_val = None
                for x in raw_arr:
                    if x is not None:
                        last_val = x
                    filled.append(last_val)
                if any(v is None for v in filled):
                    seed = next((x for x in raw_arr if x is not None), fb)
                    filled = [seed if v is None else v for v in filled]
                kd[key] = filled
            kd["updated_at"] = stamp
            if _atomic_write_json(fpath, kd, indent=None):
                updated += 1
        updated += self._refresh_gapped_tw_cache(gapped)
        return updated

    def _apply_twii_to_cache(self, trade_date: str, close: float, volume: float = 0.0) -> bool:
        """把加權指數收盤寫入 TWII_index.json (該檔 O/H/L/C 慣例同值、volume=0)。

        2026-09-30: 與個股檔同樣的空洞風險 —— 官方 Bulk 只給當日一根, 漏跑數日後直接
        append 會在指數序列留下缺口 (實測 09-24 直接跳 09-30, 09-29 不見)。
        遇到非「接續交易日」就整段重抓 ^TWII。
        """
        p = os.path.join(TW_CACHE_DIR, "TWII_index.json")
        kd = _load_json(p, None)
        if not isinstance(kd, dict):
            kd = {"sym": "^TWII", "dates": [], "n": 0, "o": [], "h": [], "l": [], "c": [], "v": []}
        dates = kd.get("dates") or []
        if not dates:
            return False
        if trade_date not in dates and not self._is_next_trading_day(str(dates[-1]), trade_date):
            return self._heal_twii_index()
        if trade_date in dates:
            idx = dates.index(trade_date)
            for k in ("o", "h", "l", "c"):
                if idx < len(kd.get(k) or []):
                    kd[k][idx] = close
        else:
            dates.append(trade_date)
            for k in ("o", "h", "l", "c"):
                kd.setdefault(k, []).append(close)
            kd.setdefault("v", []).append(volume)
        kd["dates"] = dates
        kd["n"] = len(dates)
        return _atomic_write_json(p, kd, indent=None)

    def _heal_twii_index(self) -> bool:
        """TWII_index.json 序列有空洞 → 整段重抓 ^TWII。

        註: 不能走 DataRouter — 它會把 "^TWII" 洗成 "TWII.TW" (clean_code 只留英數),
        拿回的是另一檔東西、且停在一個月前。指數直接對 Yahoo 取 ^TWII。
        """
        try:
            url = "https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?interval=1d&range=5y"
            d = _http_json(url)
            res = (d or {}).get("chart", {}).get("result", [None])[0]
            if not res:
                return False
            ts = res.get("timestamp") or []
            q = (res.get("indicators", {}).get("quote") or [{}])[0]
            from datetime import timezone as _tz
            dates = [datetime.fromtimestamp(int(t), tz=_tz.utc).strftime("%Y-%m-%d") for t in ts]
            o = [_clean_num(x) for x in (q.get("open") or [])]
            h = [_clean_num(x) for x in (q.get("high") or [])]
            low = [_clean_num(x) for x in (q.get("low") or [])]
            c = [_clean_num(x) for x in (q.get("close") or [])]
            v = [_clean_num(x) or 0.0 for x in (q.get("volume") or [])]
            n = min(len(dates), len(o), len(h), len(low), len(c), len(v))
            if n < 100:
                return False
            first_valid = next((i for i, x in enumerate(c) if x is not None and float(x) > 0), None)
            if first_valid is None:
                return False
            dates = dates[first_valid:n]
            o, h, low, c, v = o[first_valid:n], h[first_valid:n], low[first_valid:n], c[first_valid:n], v[first_valid:n]
            n = len(c)
            if n < 30:
                return False

            # 收盤價前值填補（已裁切前導 null，故第一個元素保證 > 0，不注入 0.0 假數據）
            filled_c, prev = [], c[0]
            for x in c:
                prev = x if x is not None else prev
                filled_c.append(prev)
            c = filled_c
            o = [x if x is not None else cc for x, cc in zip(o, c)]
            h = [x if x is not None else max(oo, cc) for x, oo, cc in zip(h, o, c)]
            low = [x if x is not None else min(oo, cc) for x, oo, cc in zip(low, o, c)]
            v = [x if x is not None else 0.0 for x in v]
            payload = {
                "sym": "^TWII", "dates": dates, "n": n,
                "o": o, "h": h, "l": low, "c": c, "v": v,
                "raw_c": c, "raw_o": o, "raw_h": h, "raw_l": low,
                "adj_factors": [1.0] * n, "adj_factor": 1.0,
            }
            return _atomic_write_json(os.path.join(TW_CACHE_DIR, "TWII_index.json"), payload, indent=None)
        except Exception:
            return False

    def _sync_twii_index(self, days: int = 90) -> int:
        """同步加權指數 (TWII)。回傳寫入檔案數。"""
        trade_date = self._resolve_trade_date()
        _, twii_close = self._fetch_twse_daily_quotes(trade_date)
        if twii_close is None:
            return 0
        return 1 if self._apply_twii_to_cache(trade_date, twii_close) else 0

    # ------------------------------------------------------------------
    # 2. 三大法人籌碼
    # ------------------------------------------------------------------
    def sync_institutional_chips(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """全市場三大法人買賣超同步 (TWSE T86 + TPEx 3-Inst) → institutional_daily。

        2026-09-30 還原(debug-deep10)。回傳 dict: {twse_count, tpex_count, total_updated, trade_date}
        註: 不寫 data/chip_cache — 該檔是 月度法人持股比率快取格式,
            由 core/event_pipeline 消費; 官方日頻資料的正本就是 institutional_daily。
        """
        trade_date = self._resolve_trade_date(target_date)
        if target_date:
            trade_date = self._require_trading_day(trade_date)
        twse_rows, twse_date = self._fetch_twse_t86(trade_date)
        tpex_rows, tpex_date = self._fetch_tpex_institutional()
        if target_date:
            for label, cand in (("TWSE", twse_date), ("TPEX", tpex_date)):
                if cand and cand != trade_date:
                    raise ValueError(f"{label}_DATE_MISMATCH:{cand}!={trade_date}")
        if not target_date:
            for cand in (tpex_date, twse_date):
                if cand and cand != trade_date:
                    trade_date = cand
                    break

        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        payload = [(trade_date, c, f, t, d, t + f + d, now_ts) for (c, f, t, d) in twse_rows]
        payload += [(trade_date, c, f, t, d, t + f + d, now_ts) for (c, f, t, d) in tpex_rows]
        stats = {
            "twse_count": len(twse_rows),
            "tpex_count": len(tpex_rows),
            "total_updated": 0,
            "trade_date": trade_date,
        }
        if not payload:
            return stats
        conn = get_db_connection(self.db_path)
        try:
            conn.executemany(
                "INSERT OR REPLACE INTO institutional_daily"
                " (trade_date, code, foreign_net, trust_net, dealer_net, total_net, fetched_at)"
                " VALUES (?,?,?,?,?,?,?)",
                payload,
            )
            conn.commit()
            stats["total_updated"] = len(payload)
        finally:
            conn.close()
        return stats

    def _fetch_twse_t86(self, trade_date: str) -> Tuple[List[Tuple[str, int, int, int]], str]:
        """TWSE T86 → [(code, foreign, trust, dealer), ...] (單位: 股)"""
        url = f"{_TWSE_URLS['t86']}&date={trade_date.replace('-', '')}"
        d = _http_json(url)
        if not isinstance(d, dict) or d.get("stat") != "OK" or not d.get("data"):
            return [], ""
        flds = d.get("fields") or []

        def _idx(*cands):
            for c in cands:
                if c in flds:
                    return flds.index(c)
            for i, f in enumerate(flds):
                if any(c in f for c in cands):
                    return i
            return -1

        i_code = _idx("證券代號")
        i_f = _idx("外陸資買賣超股數(不含外資自營商)", "外陸資買賣超")
        i_t = _idx("投信買賣超股數")
        i_d = _idx("自營商買賣超股數")
        if i_code < 0 or i_f < 0 or i_t < 0 or i_d < 0:
            return [], ""
        out = []
        for row in d.get("data") or []:
            if len(row) <= max(i_code, i_f, i_t, i_d):
                continue
            code = _clean_code(row[i_code])
            if not code:
                continue
            out.append((
                code,
                int(_clean_num(row[i_f]) or 0),
                int(_clean_num(row[i_t]) or 0),
                int(_clean_num(row[i_d]) or 0),
            ))
        return out, _normalize_date(d.get("date"))

    def _fetch_tpex_institutional(self) -> Tuple[List[Tuple[str, int, int, int]], str]:
        """TPEx 三大法人 → [(code, foreign, trust, dealer), ...] (單位: 股)"""
        rows = _http_json(_TPEX_URLS["insti"], tpex=True)
        if not isinstance(rows, list):
            return [], ""
        trade_date = ""
        out = []
        for r in rows:
            code = _clean_code(r.get("SecuritiesCompanyCode"))
            if not code:
                continue
            if not trade_date:
                trade_date = _normalize_date(r.get("Date"))
            f = _clean_num(r.get("ForeignInvestorsIncludeMainlandAreaInvestors-TotalBuy"))
            fs = _clean_num(r.get("ForeignInvestorsIncludeMainlandAreaInvestors-TotalSell"))
            t = _clean_num(r.get("SecuritiesInvestmentTrustCompanies-TotalBuy"))
            ts = _clean_num(r.get("SecuritiesInvestmentTrustCompanies-TotalSell"))
            d = _clean_num(r.get("Dealers-TotalBuy"))
            ds = _clean_num(r.get("Dealers-TotalSell"))
            f_net = _clean_num(r.get("ForeignInvestorsIncludeMainlandAreaInvestors-Difference"))
            if f_net is None:
                f_net = (f or 0) - (fs or 0)
            t_net = (t or 0) - (ts or 0)
            d_net = (d or 0) - (ds or 0)
            out.append((code, int(f_net), int(t_net), int(d_net)))
        return out, trade_date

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
                code = _clean_code(r.get("公司代號") or r.get("SecuritiesCompanyCode"))
                ym = _roc_to_ad(r.get("資料年月"))
                revenue = _clean_num(r.get("營業收入-當月營收"))
                if not code or not ym or revenue is None:
                    continue
                # MOPS t187ap05 reports NT$ thousands for every issuer. SQLite
                # and revenue_monthly.json use millions, including small issuers.
                revenue = revenue / 1000.0
                mom = _clean_num(r.get("營業收入-上月比較增減(%)"))
                yoy = _clean_num(r.get("營業收入-去年同月增減(%)"))
                if yoy is None:
                    last_y = _clean_num(r.get("營業收入-去年當月營收"))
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
        rows, twse_n, tpex_n = self._fetch_revenue_rows()
        stats = {"twse_count": twse_n, "tpex_count": tpex_n,
                 "total_updated": 0, "latest_ym": ""}
        if not rows:
            return stats
        stats["latest_ym"] = max(r["ym"] for r in rows)

        conn = get_db_connection(self.db_path)
        try:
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
            series = db.get(r["code"])
            if not isinstance(series, list):
                series = []
            item = {"ym": r["ym"], "revenue": round(r["revenue"], 3)}
            if r["mom"] is not None:
                item["mom"] = round(r["mom"], 2)
            if r["yoy"] is not None:
                item["yoy"] = round(r["yoy"], 2)
            series = [x for x in series if not (isinstance(x, dict) and x.get("ym") == r["ym"])]
            series.append(item)
            series.sort(key=lambda x: str(x.get("ym", "")))
            db[r["code"]] = series[-60:]   # 保留近 5 年, 避免檔案無限膨脹
        _atomic_write_json(jpath, db)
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
        if not rows:
            return stats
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
            seq = db.get(code)
            if not isinstance(seq, list):
                seq = []
            label = f"{r['year']}Q{r['season']}"
            seq = [x for x in seq if not (isinstance(x, (list, tuple)) and len(x) >= 2 and x[0] == label)]
            seq.append([label, round(r["annualized"], 4)])
            seq.sort(key=lambda x: str(x[0]))
            db[code] = seq[-24:]
        _atomic_write_json(jpath, db)
        return stats

    # ------------------------------------------------------------------
    # 5. 現金股利與殖利率
    # ------------------------------------------------------------------
    def _fetch_dividend_events(self, symbol: str) -> Optional[List[Tuple[str, float]]]:
        """Yahoo chart events=div → [(除息日 YYYY-MM-DD, 每股現金股利), ...]。

        2026-09-30: 區分「抓取失敗」(回 None) 與 「源正常但無股利資料」(回 [])——
        前者是故障, 後者是事實, 不可混為一談 (否則 auto_sync 會把正常結果當失敗,
        sync_log 永不寫入 → 每跑一次就重試一次)。"""
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
               f"?interval=1d&range=8y&events=div")
        d = _http_json(url)
        try:
            divs = ((d["chart"]["result"][0].get("events") or {}).get("dividends") or {})
        except Exception:
            return None
        out = []
        for ts, item in divs.items():
            amt = _clean_num((item or {}).get("amount"))
            if amt is None or amt <= 0:
                continue
            try:
                day = datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                continue
            out.append((day, amt))
        out.sort()
        return out

    def _annual_avg_close(self, code: str) -> Dict[str, float]:
        """從 tw_cache 日K算每年平均收盤價 → {西元年: 均價}"""
        out: Dict[str, float] = {}
        boards = self._tracked_codes().get(code)
        cands = [f"{code}_{boards.lstrip('.')}.json"] if boards else []
        cands += [f"{code}_TW.json", f"{code}_TWO.json"]
        for fname in cands:
            kd = _load_json(os.path.join(TW_CACHE_DIR, fname), None)
            if not isinstance(kd, dict):
                continue
            dates = kd.get("dates") or []
            closes = kd.get("c") or []
            acc: Dict[str, List[float]] = {}
            for ds, cp in zip(dates, closes):
                px = _clean_num(cp)
                if not ds or px is None or px <= 0:
                    continue
                acc.setdefault(str(ds)[:4], []).append(px)
            for y, vals in acc.items():
                out[y] = round(sum(vals) / len(vals), 2)
            if out:
                break
        return out

    def sync_dividends(self, codes: Optional[List[str]] = None, limit: Optional[int] = None,
                       time_budget_s: Optional[float] = None) -> Dict[str, Any]:
        """歷史現金股利與年均殖利率同步 (Yahoo events=div, 免 token)。

        2026-09-30 還原(debug-deep10)。回傳 dict: {total_updated, yield_updated, attempted}
        落庫 dividends 表, 合併進 data/dividend_monthly.json 與 data/divyield_monthly.json。
        time_budget_s: 給逐檔 Yahoo 請求設時間上限 (auto_sync 會傳, 避免拖慢主流程);
        到期即停止, 已抓到的照常落地。
        """
        tracked = self._tracked_codes()
        if codes:
            targets = [c.strip() for c in codes if c.strip()]
        else:
            targets = sorted(tracked.keys())
        if limit:
            targets = targets[:limit]

        stats = {"total_updated": 0, "yield_updated": 0, "attempted": len(targets), "errors": 0}
        # 2026-09-30 修復(debug-deep11): 股利/殖利率同樣是不可逆的多年歷史,
        #   讀取失敗時絕不寫回 (否則會把 1,700+ 檔的股利歷史洗掉)。
        div_path = os.path.join(DATA_DIR, "dividend_monthly.json")
        yld_path = os.path.join(DATA_DIR, "divyield_monthly.json")
        div_ok, div_db = _load_json_for_merge(div_path)
        yld_ok, yld_db = _load_json_for_merge(yld_path)
        json_write_ok = div_ok and yld_ok

        t_start = time.time()
        db_rows = []
        processed = 0
        for idx, code in enumerate(targets):
            if time_budget_s is not None and idx > 0 and (time.time() - t_start) > time_budget_s:
                break
            processed = idx + 1
            board = tracked.get(code) or guess_board(code)
            events = self._fetch_dividend_events(f"{code}{board}")
            if events is None:
                stats["errors"] += 1
                continue
            if events:
                by_year: Dict[str, float] = {}
                for day, amt in events:
                    by_year[day[:4]] = round(by_year.get(day[:4], 0.0) + amt, 3)
                div_db[code] = by_year
                avg = self._annual_avg_close(code)
                yld = {y: round(v / avg[y] * 100.0, 2) for y, v in by_year.items() if avg.get(y)}
                if yld:
                    yld_db[code] = yld
                    stats["yield_updated"] += 1
                for y, v in by_year.items():
                    db_rows.append((code, int(y), v))
                stats["total_updated"] += 1
            if (idx + 1) % 20 == 0:
                time.sleep(0.2)
        stats["processed"] = processed

        if db_rows:
            conn = get_db_connection(self.db_path)
            try:
                conn.executemany(
                    "INSERT OR REPLACE INTO dividends (code, year, cash_dividend) VALUES (?,?,?)",
                    db_rows,
                )
                conn.commit()
            finally:
                conn.close()
        if stats["total_updated"] and json_write_ok:
            _atomic_write_json(div_path, div_db)
            _atomic_write_json(yld_path, yld_db)
        elif stats["total_updated"] and not json_write_ok:
            stats["json_merged"] = False   # DB 已入庫, JSON 保留原檔待下次補寫
        return stats

    def _dividend_priority_codes(self, limit: int) -> List[str]:
        """挑出股利最需要補抓的標的: 先補「完全沒資料」與「最新年度落後 2 年以上」的,
        再依代碼排序。避免 auto_sync 每次都只刷同一批低代碼。"""
        div_db = _load_json(os.path.join(DATA_DIR, "dividend_monthly.json"), {})
        this_year = datetime.now().year
        if not isinstance(div_db, dict):
            div_db = {}
        missing, aging = [], []
        for code in sorted(self._tracked_codes().keys()):
            years = (div_db.get(code) or {}).keys()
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
                            ok = int(res.get("twse_count", 0)) > 0 and int(res.get("tpex_count", 0)) > 0
                        # 股利任務: 源正常但「該檔無股利資料」是事實而非故障, 以 errors 判斷
                        if not ok and task_name == "dividends" and isinstance(res, dict) \
                                and int(res.get("errors", 1)) == 0 and int(res.get("processed", 0)) > 0:
                            ok = True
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

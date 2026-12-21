# -*- coding: utf-8 -*-
"""
core/taifex_options_sync.py
Synchronizes empirical TAIFEX TXO Options Daily Settlement & Open Interest
into SQLite data/institutional.db table: taifex_options_daily.
100% Zero-Emoji and Zero-Mock Policy: strictly stores real exchange settlements.
"""
import re
import ssl
import time
import datetime
import urllib.request
from pathlib import Path
from typing import Any, List, Optional, Tuple
from core.db_helper import db_session
from core.market_time import market_now
from core.trading_calendar import is_trading_day

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "institutional.db"


class TaifexOptionsError(RuntimeError):
    """TAIFEX 選擇權資料不可用；不得以零值或舊資料補齊。"""


class TaifexOptionsSourceError(TaifexOptionsError):
    """官方選擇權端點無法提供可用的當日 OI。"""

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

def init_options_table(db_path: Path = DB_PATH):
    with db_session(str(db_path)) as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS taifex_options_daily (
            trade_date TEXT,
            contract_month TEXT,
            expiry_date TEXT,
            strike REAL,
            option_type TEXT,
            close_price REAL,
            settlement_price REAL,
            volume INTEGER,
            open_interest INTEGER,
            fetched_at TEXT,
            PRIMARY KEY (trade_date, contract_month, strike, option_type)
        )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_opt_date_strike ON taifex_options_daily (trade_date, strike)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_opt_month ON taifex_options_daily (contract_month, option_type)")
        conn.commit()

def _to_num(val: str, is_float: bool = True):
    """把報表文字轉數字；價格/成交量缺值沿用 0。OI 請用 _to_optional_int。"""
    v = val.replace(",", "").replace("-", "").strip()
    if not v:
        return 0.0 if is_float else 0
    try:
        return float(v) if is_float else int(float(v))
    except (ValueError, TypeError):
        return 0.0 if is_float else 0


def _to_optional_int(val: Any) -> Optional[int]:
    """OI 專用：'-' / '--' / 空字串 = 缺失 (None)，真正 '0' 才是 0。

    這是本次修復的核心：舊碼把『未沖銷契約量』的 '-' 也轉成 0，
    結果整張表在盤前/夜盤同步時會留下看起來像真實零 OI 的列。
    """
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if not s or s in ("-", "--", "N/A"):
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


# 期交所每日行情表的欄位順序（2026-10-04 實測 18 欄）。用它而非硬寫索引，
# 否則期交所插入欄位時會靜默錯位 —— 2026-10-04 就因大小寫敏感的 <td>
# 漏抓兩個 <TD>（成交量/未沖銷量），導致 volume 寫入「最後最佳買價」。
# 2025-12-08 起期交所新增「契約到期日」欄，故本清單對應的是新版頁面。
_COLUMNS = (
    "contract",          # 0  契約 (TXO)
    "contract_month",    # 1  到期月份(週別)
    "expiry_date",       # 2  契約到期日
    "strike",            # 3  履約價
    "option_type",       # 4  買賣權 (Call/Put)
    "open_price",        # 5  開盤價
    "high_price",        # 6  最高價
    "low_price",         # 7  最低價
    "last_price",        # 8  最後成交價
    "settlement_price",  # 9  結算價
    "change_price",      # 10 漲跌價
    "change_pct",        # 11 漲跌%
    "volume",            # 12 *成交量
    "open_interest",     # 13 *未沖銷契約量
    "best_bid",          # 14 最後最佳買價
    "best_ask",          # 15 最後最佳賣價
    "hist_high",         # 16 歷史最高價
    "hist_low",          # 17 歷史最低價
)
EXPECTED_COLS = len(_COLUMNS)

# 20 欄為一般交易時段（日盤/全日結算行情表，marketCode=0），包含盤後、一般、合計成交量與未沖銷契約量(OI)。
_COLUMNS_20 = (
    "contract",          # 0  契約 (TXO)
    "contract_month",    # 1  到期月份(週別)
    "expiry_date",       # 2  契約到期日
    "strike",            # 3  履約價
    "option_type",       # 4  買賣權 (Call/Put)
    "open_price",        # 5  開盤價
    "high_price",        # 6  最高價
    "low_price",         # 7  最低價
    "last_price",        # 8  最後成交價
    "settlement_price",  # 9  結算價
    "change_price",      # 10 漲跌價
    "change_pct",        # 11 漲跌%
    "night_volume",      # 12 *盤後交易時段成交量
    "day_volume",        # 13 *一般交易時段成交量
    "volume",            # 14 *合計成交量
    "open_interest",     # 15 *未沖銷契約量
    "best_bid",          # 16 最後最佳買價
    "best_ask",          # 17 最後最佳賣價
    "hist_high",         # 18 歷史最高價
    "hist_low",          # 19 歷史最低價
)
EXPECTED_COLS_REGULAR = len(_COLUMNS_20)
EXPECTED_COLS_NIGHT = EXPECTED_COLS

# parse_txa_html() 回傳 record tuple 的欄位順序。這**不是** _COLUMNS 的子集順序：
# _COLUMNS 是期交所 HTML 的 18 欄（含 best_bid/best_ask/hist_* 等未落庫欄），
# 而 record 是寫進 SQLite 的 10 欄，且把 last_price 改名為 close_price。
RECORD_FIELDS = (
    "trade_date",       # 0  交易日期（由頁面日期欄帶入，非 HTML 欄）
    "contract_month",   # 1
    "expiry_date",      # 2
    "strike",           # 3
    "option_type",      # 4
    "close_price",      # 5  ← _COLUMNS["last_price"]
    "settlement_price", # 6
    "volume",           # 7
    "open_interest",    # 8
    "fetched_at",       # 9
)
# 2026-10-10 修復: 原先以模組層 `assert` 表達此不變量, 但 `python -O` 會 strip 掉
# assert —— 屆時欄位數漂移不會有任何錯誤, 只會讓寫入 SQLite 的 tuple 靜默錯位。
# 改為顯式 raise (永不因最佳化而消失)。
if len(RECORD_FIELDS) != 10:
    raise RuntimeError(
        f"RECORD_FIELDS 必須為 10 欄(對應 write_record 的 SQLite schema), "
        f"實得 {len(RECORD_FIELDS)}; 欄位數漂移會造成落庫 tuple 靜默錯位。"
    )

# 表頭文字 → _COLUMNS 索引。用來自我驗證「期交所改版時立刻失敗」而非靜默錯位。
_HEADER_ALIASES = {
    "last_price": "最後成交價",
    "settlement_price": "結算價",
    "volume": "成交量",
    "open_interest": "未沖銷契約量",
    "contract_month": "到期月份(週別)",
    "expiry_date": "契約到期日",
    "strike": "履約價",
    "option_type": "買賣權",
}

_HEADER_ALIASES_20 = {
    "last_price": (8, "最後成交價"),
    "settlement_price": (9, "結算價"),
    "volume": (14, "合計成交量"),
    "open_interest": (15, "未沖銷契約量"),
    "contract_month": (1, "到期月份(週別)"),
    "expiry_date": (2, "契約到期日"),
    "strike": (3, "履約價"),
    "option_type": (4, "買賣權"),
}


def _cells(row_html: str) -> List[str]:
    """把一列 <tr> 拆成純文字儲存格。

    必須用 re.IGNORECASE：期交所在「成交量/未沖銷契約量」兩欄用的是大寫 <TD>，
    大小寫敏感的 <td[^>]*> 會直接漏掉這兩格並讓後面所有欄位左移（2026-10-04 實測）。
    """
    return [
        re.sub(r"<[^>]+>", "", c).strip()
        for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.DOTALL | re.IGNORECASE)
    ]


def _norm_header(text: str) -> str:
    """表頭正規化：去掉 <br> 造成的換行、空白與「*」附註前綴。"""
    return re.sub(r"\s+", "", text).lstrip("*").strip()


def _verify_header(html: str) -> Optional[List[str]]:
    """取出表頭並確認關鍵欄位順序與 _COLUMNS (18 欄) 或 _COLUMNS_20 (20 欄) 一致；不一致回 None。"""
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL | re.IGNORECASE):
        ths = [
            re.sub(r"<[^>]+>", "", c).strip()
            for c in re.findall(r"<th[^>]*>(.*?)</th>", row_html, re.DOTALL | re.IGNORECASE)
        ]
        if len(ths) == EXPECTED_COLS_REGULAR:
            norm = [_norm_header(t) for t in ths]
            if all(norm[idx] == want for idx, want in _HEADER_ALIASES_20.values()):
                return norm
        elif len(ths) == EXPECTED_COLS:
            norm = [_norm_header(t) for t in ths]
            if all(norm[_COLUMNS.index(f)] == want
                   for f, want in _HEADER_ALIASES.items()):
                return norm
    return None


def parse_txa_html(html: str, fetched_at: str) -> Tuple[str, List[tuple]]:
    """把期交所 optDailyMarketReport 頁面轉成 DB 列。

    純函式（不打網路、不碰 DB），因此可離線測試。
    支援 20 欄（日盤全日結算行情，含真實 OI）與 18 欄（夜盤行情）。
    回傳 (trade_date, records)；records 每列對應 taifex_options_daily 的 10 欄。
    表頭不符預期時拋 RuntimeError —— 寧可同步失敗，也不可寫入錯欄資料。
    """
    header = _verify_header(html)
    if header is None:
        raise RuntimeError(
            "TAIFEX 每日行情表表頭與預期不符（期交所可能改版／欄位增減），"
            f"拒絕解析以免寫入錯欄資料。支援 18 欄與 20 欄。"
        )

    expected_len = len(header)
    m_date = re.search(r"日期[：:]\s*(\d{4})/(\d{1,2})/(\d{1,2})", html)
    if not m_date:
        raise RuntimeError("TAIFEX_OPTIONS_DATE_MISSING")
    trade_date = f"{m_date.group(1)}-{int(m_date.group(2)):02d}-{int(m_date.group(3)):02d}"
    try:
        datetime.date.fromisoformat(trade_date)
    except ValueError as exc:
        raise RuntimeError(f"TAIFEX_OPTIONS_DATE_INVALID:{trade_date}") from exc

    records: List[tuple] = []
    skipped_short = 0
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL | re.IGNORECASE):
        cols = _cells(row_html)
        if len(cols) != expected_len:
            if cols and cols[0] == "TXO":
                skipped_short += 1
            continue
        if cols[0] != "TXO":
            continue

        strike = _to_num(cols[3], is_float=True)
        opt_type = cols[4].strip()
        if strike <= 0 or opt_type not in ("Call", "Put"):
            continue

        if expected_len == 20:
            vol = _to_num(cols[14], False)
            oi = _to_optional_int(cols[15])
        else:
            vol = _to_num(cols[12], False)
            oi = _to_optional_int(cols[13])

        records.append((
            trade_date,
            cols[1].strip(),          # contract_month
            cols[2].strip(),          # expiry_date
            strike,
            opt_type,
            _to_num(cols[8]),         # last_price      ← close_price
            _to_num(cols[9]),         # settlement_price
            vol,                      # volume
            oi,                       # open_interest
            fetched_at,
        ))

    if skipped_short:
        print(f"[TAIFEX OPTIONS SYNC] 警告: {skipped_short} 列 TXO 欄位數 != {expected_len}，已跳過")
    return trade_date, records


def taifex_options_source_valid(
    records: List[tuple], expected_date: Optional[str] = None,
) -> Tuple[bool, str]:
    """判斷一頁選擇權資料是否可寫入；任何缺 OI/全零都 fail closed。

    契約層的 0 可能是真實零未沖銷（例如深度價外履約價），因此保留 0；
    但 '-' 必須是 None，且整日 call/put 總 OI 都必須 > 0 才算可用。
    """
    if not records:
        return False, "NO_TXO_ROWS"
    dates = {str(r[0]) for r in records}
    if len(dates) != 1:
        return False, f"MULTIPLE_TRADE_DATES:{','.join(sorted(dates))}"
    actual_date = next(iter(dates))
    if expected_date and actual_date != expected_date:
        return False, f"DATE_MISMATCH:expected={expected_date},actual={actual_date}"

    missing_oi = sum(1 for r in records if r[8] is None)
    if missing_oi:
        return False, f"OI_MISSING:{missing_oi}/{len(records)}"

    call_oi = sum(int(r[8]) for r in records if r[4] == "Call")
    put_oi = sum(int(r[8]) for r in records if r[4] == "Put")
    if call_oi <= 0 or put_oi <= 0:
        return False, f"OI_NOT_POSITIVE:call={call_oi},put={put_oi}"
    return True, "OK"


def _fetch_options_html(query_date: str) -> str:
    """抓取單一日期的一般交易時段 (marketCode=0) 每日行情表。"""
    import urllib.parse

    params = {
        "queryType": "2",
        "marketCode": "0",
        "commodity_id": "TXO",
        "queryDate": query_date,
    }
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        "https://www.taifex.com.tw/cht/3/optDailyMarketReport",
        data=data,
        headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
    )
    last_err: Optional[BaseException] = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=20) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            if not html.strip() or "<th" not in html.lower():
                raise TaifexOptionsSourceError(
                    f"TAIFEX_OPTIONS_NOT_HTML:date={query_date}"
                )
            return html
        except TaifexOptionsSourceError:
            raise
        except Exception as exc:  # noqa: BLE001 - 只重試連線層錯誤
            last_err = exc
            if attempt == 0:
                time.sleep(1.5)
    raise TaifexOptionsSourceError(
        f"TAIFEX_OPTIONS_FETCH_FAILED:date={query_date},"
        f"err={type(last_err).__name__}:{last_err}"
    ) from last_err


def _recent_trading_dates(now: Optional[datetime.datetime] = None,
                          lookback_days: int = 7) -> List[str]:
    """以台北時間回推最近交易日；15:00 前先從前一交易日開始。"""
    now = now or market_now()
    start = now.date()
    if now.hour < 15:
        start -= datetime.timedelta(days=1)
    dates: List[str] = []
    for offset in range(lookback_days + 1):
        d = start - datetime.timedelta(days=offset)
        if is_trading_day(d):
            dates.append(d.isoformat())
    return dates


def _replace_options_date(db_path: Path, trade_date: str, records: List[tuple]) -> None:
    """先刪除同日所有舊列再寫入，避免缺漏履約價被舊資料補齊。"""
    with db_session(str(db_path)) as conn:
        conn.execute("DELETE FROM taifex_options_daily WHERE trade_date=?", (trade_date,))
        conn.executemany("""
        INSERT INTO taifex_options_daily
        (trade_date, contract_month, expiry_date, strike, option_type,
         close_price, settlement_price, volume, open_interest, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, records)
        conn.commit()


def fetch_and_store_taifex_options(db_path: Path = DB_PATH, query_date: Optional[str] = None) -> int:
    """同步 TAIFEX 選擇權每日結算至 SQLite；沒有真實 OI 就不寫。

    只接受一般交易時段 (marketCode=0) 的 20 欄表，且整日 call/put OI 都必須 > 0。
    若指定日期失敗，或最近交易日都無法取得完整 OI，拋 TaifexOptionsSourceError
    （cron_runner 會記 rc=1），不以零值、舊履約價或前一交易日資料代替。
    """
    init_options_table(db_path)
    candidates = (
        [query_date.replace("/", "-")]
        if query_date
        else _recent_trading_dates()
    )
    if not candidates:
        raise TaifexOptionsSourceError("TAIFEX_OPTIONS_NO_RECENT_TRADING_DAY")

    errors: List[str] = []
    for target in candidates:
        try:
            html = _fetch_options_html(target.replace("-", "/"))
            fetched_at = market_now().isoformat(timespec="seconds")
            trade_date, records = parse_txa_html(html, fetched_at)
            ok, reason = taifex_options_source_valid(records, expected_date=target)
            if not ok:
                errors.append(f"{target}:{reason}")
                continue
            _replace_options_date(db_path, trade_date, records)
            call_oi = sum(int(r[8]) for r in records if r[4] == "Call")
            put_oi = sum(int(r[8]) for r in records if r[4] == "Put")
            print(
                f"[TAIFEX OPTIONS SYNC] {trade_date}: {len(records)} 列，"
                f"Call OI={call_oi:,}, Put OI={put_oi:,}"
            )
            return len(records)
        except TaifexOptionsSourceError as exc:
            errors.append(str(exc))
        except Exception as exc:  # noqa: BLE001 - 逐日保留原因，最後 fail closed
            errors.append(f"{target}:{type(exc).__name__}:{exc}")

    raise TaifexOptionsSourceError(
        "TAIFEX_OPTIONS_SYNC_FAILED:" + ";".join(errors)
    )


if __name__ == "__main__":
    fetch_and_store_taifex_options()

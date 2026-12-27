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
from typing import List, Optional, Tuple

from core import taifex_public as public
from core.data_router import _offline
from core.db_helper import db_session
from core.market_time import market_now
from core.paths import DATA_DIR
from core.trading_calendar import has_calendar_coverage, is_trading_day, next_trading_day

DB_PATH = DATA_DIR / "institutional.db"


class TaifexOptionsError(RuntimeError):
    """TAIFEX 選擇權資料不可用；不得以零值或舊資料補齊。"""


class TaifexOptionsSourceError(TaifexOptionsError):
    """官方選擇權端點無法提供可用的當日 OI。"""

_SSL_CTX = ssl.create_default_context()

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
        conn.execute("""
        CREATE TABLE IF NOT EXISTS taifex_options_reports (
            trade_date TEXT PRIMARY KEY, source TEXT NOT NULL, row_count INTEGER NOT NULL,
            call_volume INTEGER NOT NULL, put_volume INTEGER NOT NULL,
            call_oi INTEGER NOT NULL, put_oi INTEGER NOT NULL, fetched_at TEXT NOT NULL,
            chain_digest TEXT NOT NULL
        )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_opt_date_strike ON taifex_options_daily (trade_date, strike)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_opt_month ON taifex_options_daily (contract_month, option_type)")
        conn.commit()


def _price(value, *, optional=False):
    raw = str(value).strip()
    if optional and raw in ("-", "--", ""):
        return None
    if (len(raw) > 20
            or not re.fullmatch(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?", raw)):
        raise TaifexOptionsSourceError("TXO_INVALID_PRICE")
    price = float(raw.replace(",", ""))
    if not 0 < price < 10**8:
        raise TaifexOptionsSourceError("TXO_INVALID_PRICE")
    return price


def contract_expiry(code: str) -> datetime.date:
    """TAIFEX tXO specification. Weekly Wed/Fri, monthly third Wed, next open session on holidays."""
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}(?:W[1245]|F[12345])?", code):
        raise TaifexOptionsSourceError("TXO_INVALID_CONTRACT")
    try:
        first = datetime.date(int(code[:4]), int(code[4:6]), 1)
        week = int(code[7]) if len(code) == 8 else 3
        weekday = 4 if code[6:7] == "F" else 2
        day = first + datetime.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (week - 1))
    except (ValueError, OverflowError) as exc:
        raise TaifexOptionsSourceError("TXO_INVALID_CONTRACT") from exc
    if day.month != first.month or not has_calendar_coverage(day):
        raise TaifexOptionsSourceError("TXO_UNKNOWN_EXPIRY")
    if not is_trading_day(day):
        day = next_trading_day(day)
        if not has_calendar_coverage(day) or not is_trading_day(day):
            raise TaifexOptionsSourceError("TXO_UNKNOWN_EXPIRY")
    return day


def _validate_pairs(keys):
    pairs = {}
    for code, strike, side in keys:
        bucket = pairs.setdefault((code, strike), set())
        if side not in ("Call", "Put") or side in bucket:
            raise TaifexOptionsSourceError("TXO_DUPLICATE_OR_INVALID_SIDE")
        bucket.add(side)
    if any(len(sides) != 2 for sides in pairs.values()):
        raise TaifexOptionsSourceError("TXO_INCOMPLETE_PAIR")


def _totals(records):
    return {
        f"{side.lower()}_{field}": sum(r[index] for r in records if r[4] == side)
        for field, index in (("volume", 7), ("oi", 8)) for side in ("Call", "Put")
    }


def parse_daily_options(rows, reference, day: str, fetched_at: str) -> List[tuple]:
    """Join after-hours volume by identity. OI and settlement are regular-session observations."""
    if not reference or reference.get("date") != day:
        raise TaifexOptionsSourceError("TXO_RATIO_DATE_MISMATCH")
    regular, night, expiries = {}, {}, {}
    for row in rows:
        if row.get("Contract") != "TXO":
            continue
        if public.session_date(row.get("Date")) != day:
            raise TaifexOptionsSourceError("TXO_DATE_MISMATCH")
        code = row.get("ContractMonth(Week)")
        if not isinstance(code, str) or code not in expiries:
            expiry = contract_expiry(code)
            if expiry.isoformat() < day:
                raise TaifexOptionsSourceError("TXO_EXPIRED_CONTRACT")
            expiries[code] = expiry.strftime("%Y%m%d")
        side = {"買權": "Call", "賣權": "Put"}.get(row.get("CallPut"))
        if not side or row.get("TradingHalt") != "":
            raise TaifexOptionsSourceError("TXO_UNKNOWN_SIDE_OR_HALT")
        key = code, _price(row.get("StrikePrice")), side
        volume = public.count(row.get("Volume"))
        session = row.get("TradingSession")
        if session == "盤後":
            if key in night or row.get("OpenInterest") != "-" or row.get("SettlementPrice") != "-":
                raise TaifexOptionsSourceError("TXO_INVALID_NIGHT_SESSION")
            night[key] = volume
        elif session == "一般":
            if key in regular:
                raise TaifexOptionsSourceError("TXO_DUPLICATE_DAY_CONTRACT")
            close = _price(row.get("Close"), optional=volume == 0)
            if volume == 0 and close is not None:
                raise TaifexOptionsSourceError("TXO_CLOSE_WITHOUT_TRADE")
            expires_today = expiries[code] == day.replace("-", "")
            settle = _price(row.get("SettlementPrice"), optional=expires_today)
            oi = public.count(row.get("OpenInterest"))
            regular[key] = (close, settle, volume, oi)
        else:
            raise TaifexOptionsSourceError("TXO_UNKNOWN_SESSION")
    _validate_pairs(regular)
    _validate_pairs(night)
    if night.keys() - regular.keys():
        raise TaifexOptionsSourceError("TXO_UNMATCHED_NIGHT_CONTRACT")
    records = [
        (day, code, expiries[code], strike, side, close, settle,
         volume + night.get((code, strike, side), 0), oi, fetched_at)
        for (code, strike, side), (close, settle, volume, oi) in regular.items()
    ]
    for name, value in _totals(records).items():
        if reference.get(name) != value or value <= 0:
            raise TaifexOptionsSourceError(f"TXO_TOTAL_MISMATCH:{name}")
    return records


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
    "night_volume": (12, "盤後交易時段成交量"),
    "day_volume": (13, "一般交易時段成交量"),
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
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL | re.IGNORECASE):
        cols = _cells(row_html)
        if not cols or cols[0] != "TXO":
            continue
        if len(cols) != expected_len or cols[4] not in ("Call", "Put"):
            raise TaifexOptionsSourceError("TXO_MALFORMED_ROW")

        column = 14 if expected_len == 20 else 12
        volume = public.count(cols[column])
        if expected_len == 20 and public.count(cols[12]) + public.count(cols[13]) != volume:
            raise TaifexOptionsSourceError("TXO_SESSION_VOLUME_MISMATCH")
        raw_oi = cols[column + 1]
        oi = None if raw_oi in ("", "-", "--", "N/A") else public.count(raw_oi)
        records.append((
            trade_date, cols[1], cols[2], _price(cols[3]), cols[4],
            _price(cols[8], optional=True), _price(cols[9], optional=True),
            volume, oi, fetched_at,
        ))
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
    if any(not isinstance(r, (tuple, list)) or len(r) != len(RECORD_FIELDS) for r in records):
        return False, "TXO_MALFORMED_ROW"
    dates = {str(r[0]) for r in records}
    if len(dates) != 1:
        return False, f"MULTIPLE_TRADE_DATES:{','.join(sorted(dates))}"
    actual_date = next(iter(dates))
    if expected_date and actual_date != expected_date:
        return False, f"DATE_MISMATCH:expected={expected_date},actual={actual_date}"

    missing_oi = sum(1 for r in records if r[8] is None)
    if missing_oi:
        return False, f"OI_MISSING:{missing_oi}/{len(records)}"
    try:
        public.session_date(actual_date)
    except public.TaifexSourceError as exc:
        return False, str(exc)

    if any(type(r[i]) is not int or r[i] < 0 for r in records for i in (7, 8)):
        return False, "TXO_INVALID_COUNTS"
    totals = _totals(records)
    if min(totals["call_oi"], totals["put_oi"]) <= 0:
        return False, f"OI_NOT_POSITIVE:call={totals['call_oi']},put={totals['put_oi']}"
    try:
        _validate_pairs((r[1], r[3], r[4]) for r in records)
        expiries = {}
        for row in records:
            code, raw = row[1:3]
            if not isinstance(code, str):
                return False, "TXO_INVALID_CONTRACT"
            if code not in expiries:
                expiries[code] = contract_expiry(code)
            if (not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", str(raw))
                    or datetime.date.fromisoformat(str(raw)) != expiries[code]
                    or expiries[code].isoformat() < actual_date):
                return False, "TXO_EXPIRY_MISMATCH"
            _price(row[3])
    except (TaifexOptionsSourceError, TypeError, ValueError) as exc:
        return False, str(exc)
    return True, "OK"


def _fetch_options_html(query_date: str) -> str:
    """抓取單一日期的一般交易時段 (marketCode=0) 每日行情表。"""
    import urllib.parse

    if _offline():
        raise TaifexOptionsSourceError("OFFLINE_MARKET_DATA")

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


def _replace_options_date(db_path: Path, trade_date: str, records: List[tuple], source: str) -> None:
    """Replace the entire session and its independent reconciliation record together."""
    totals = _totals(records)
    with db_session(str(db_path)) as conn:
        conn.execute("DELETE FROM taifex_options_daily WHERE trade_date=?", (trade_date,))
        conn.executemany("""
        INSERT INTO taifex_options_daily
        (trade_date, contract_month, expiry_date, strike, option_type,
         close_price, settlement_price, volume, open_interest, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, records)
        conn.execute("""
        INSERT OR REPLACE INTO taifex_options_reports
        (trade_date, source, row_count, call_volume, put_volume, call_oi, put_oi, fetched_at, chain_digest)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (trade_date, source, len(records), totals["call_volume"], totals["put_volume"],
              totals["call_oi"], totals["put_oi"], records[0][9],
              public.chain_digest([(*r[:5], r[7], r[8], r[6]) for r in records])))


def fetch_and_store_taifex_options(db_path: Path = DB_PATH, query_date: Optional[str] = None) -> int:
    """Import the requested session only. Latest data must match the independent P/C publication."""
    try:
        now = market_now()
        target = public.settled_date(query_date, now=now)
        fetched_at = now.isoformat(timespec="seconds")
        if target == public.settled_date(now=now):
            source = "TAIFEX_OPENAPI"
            rows = public.read_report("options")
            reference = public.put_call(public.read_report("ratio")).get(target)
            records = parse_daily_options(rows, reference, target, fetched_at)
        else:
            source = "TAIFEX_DAILY_HTML"
            html = _fetch_options_html(target.replace("-", "/"))
            if len(_verify_header(html) or ()) != EXPECTED_COLS_REGULAR:
                raise TaifexOptionsSourceError("TXO_NEEDS_REGULAR_SESSION")
            _, records = parse_txa_html(html, fetched_at)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        init_options_table(db_path)
        ok, reason = taifex_options_source_valid(records, expected_date=target)
        if not ok:
            raise TaifexOptionsSourceError(reason)
    except (public.TaifexSourceError, ValueError, TypeError, RuntimeError) as exc:
        raise TaifexOptionsSourceError(f"TAIFEX_OPTIONS_SYNC_FAILED:{exc}") from exc

    _replace_options_date(db_path, target, records, source)
    totals = _totals(records)
    label = ("期交所日夜盤逐筆配對，與買賣權統計表核對。到期日依契約規則和休市曆計算。"
             if source == "TAIFEX_OPENAPI" else "期交所歷史日報，成交量與到期日採用原表，未交叉核對。")
    print(f"[TXO] {target} · {len(records):,} 筆 · {len({r[1] for r in records})} 個到期系列\n"
          f"  買權成交 {totals['call_volume']:,} 口 · 未平倉 {totals['call_oi']:,} 口\n"
          f"  賣權成交 {totals['put_volume']:,} 口 · 未平倉 {totals['put_oi']:,} 口\n"
          f"  {label}")
    return len(records)


if __name__ == "__main__":
    fetch_and_store_taifex_options()

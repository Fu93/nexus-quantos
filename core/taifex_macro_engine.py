# -*- coding: utf-8 -*-
"""
core/taifex_macro_engine.py
Taiwan Futures Exchange (TAIFEX) Institutional Futures and Options Macro Engine.
"""

import os
import sys
import csv
import io
import time
import sqlite3
import urllib.request
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple, Any
from core.db_helper import db_session, get_db_connection
from core.market_time import market_now

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "institutional.db")

# Universal bulletproof keyword definitions via codepoints
TX_NAME = chr(33274) + chr(32929) + chr(26399) + chr(36008)  # 臺股期貨
TX_NAME_2 = chr(21488) + chr(32929) + chr(26399) + chr(36008)  # 台股期貨
# MTX 必須是完整契約名。舊碼用「小」做 substring，會同時命中
# 小型臺指期貨、小型電子期貨、小型金融期貨；後三者依 CSV 列序覆寫同一個欄位，
# 實際存到的是最後一列（小型金融期貨），不是小型臺指期貨。
MTX_NAME = (chr(23567) + chr(22411) + chr(33274) + chr(25351)
            + chr(26399) + chr(36008))  # 小型臺指期貨
IGNORED_SMALL_CONTRACTS = (
    chr(23567) + chr(22411) + chr(38651) + chr(23376) + chr(26399) + chr(36008),  # 小型電子期貨
    chr(23567) + chr(22411) + chr(37329) + chr(34701) + chr(26399) + chr(36008),  # 小型金融期貨
)
FOREIGN_ID = chr(22806) + chr(36039)  # 外資
ITRUST_ID = chr(25237) + chr(20449)  # 投信
DEALER_ID = chr(33258) + chr(29151)  # 自營


class TaifexSourceError(RuntimeError):
    """官方端點回應不可用（非 CSV 錯誤頁、連線失敗等）。"""


def clamp_trading_window(start_d: datetime, end_d: datetime) -> Tuple[datetime, datetime]:
    """把區間兩端夾到交易日；區間內部的週末/假日官方可接受。

    2026-10-18 修復: TAIFEX `futContractsDateDown` 只要 queryStartDate 或
    queryEndDate 落在非交易日，就回 HTTP 200 + 992 bytes HTML 錯誤頁（不是 CSV）。
    日線同步與歷史回補都必須共用這個夾取規則，否則回補會再次寫入 0。
    """
    from core.trading_calendar import is_trading_day

    start_d = datetime(start_d.year, start_d.month, start_d.day)
    end_d = datetime(end_d.year, end_d.month, end_d.day)
    for _ in range(31):
        if end_d <= start_d or is_trading_day(end_d.date()):
            break
        end_d -= timedelta(days=1)
    for _ in range(31):
        if start_d >= end_d or is_trading_day(start_d.date()):
            break
        start_d += timedelta(days=1)
    return start_d, end_d


def _query_window(target_date: Optional[str]) -> Tuple[datetime, datetime]:
    """回傳端點可接受的起訖日，且兩端都必須是交易日。"""
    if target_date:
        d = datetime.strptime(target_date.replace("/", "-"), "%Y-%m-%d")
        return d, d

    now = market_now()  # 台北營業日；勿用機器本地時間
    end_d = (now - timedelta(days=1)) if now.hour < 15 else now
    return clamp_trading_window(end_d - timedelta(days=7), end_d)


def _fetch_taifex_csv(url: str, label: str) -> str:
    """抓取官方 CSV；HTML 錯誤頁/連線失敗一律拋錯，不讓空資料偽裝成成功。

    維持 15s timeout（不靠放寬 timeout 掩蓋問題）；僅對連線層錯誤做 2 次嘗試。
    """
    last_err: Optional[BaseException] = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("cp950", errors="ignore")
            head = text.lstrip()[:160]
            if not text.strip() or head.startswith("<"):
                raise TaifexSourceError(
                    f"{label}_NOT_CSV url={url} body={head!r}"
                )
            return text
        except TaifexSourceError:
            raise
        except Exception as e:  # noqa: BLE001 - 轉成可審計的來源錯誤
            last_err = e
            if attempt == 0:
                time.sleep(1.5)
    raise TaifexSourceError(
        f"{label}_FETCH_FAILED url={url} err={type(last_err).__name__}:{last_err}"
    )

def _init_taifex_db(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS taifex_macro_daily (
            date TEXT PRIMARY KEY,
            foreign_tx_net_oi INTEGER DEFAULT 0,
            foreign_tx_long_oi INTEGER DEFAULT 0,
            foreign_tx_short_oi INTEGER DEFAULT 0,
            foreign_tx_daily_diff INTEGER DEFAULT 0,
            foreign_mtx_net_oi INTEGER DEFAULT 0,
            itrust_tx_net_oi INTEGER DEFAULT 0,
            dealer_tx_net_oi INTEGER DEFAULT 0,
            pc_ratio REAL DEFAULT 100.0,
            put_oi INTEGER DEFAULT 0,
            call_oi INTEGER DEFAULT 0,
            macro_bias TEXT DEFAULT 'NEUTRAL',
            macro_risk_multiplier REAL DEFAULT 1.0,
            updated_at TEXT
        )
    """)
    conn.commit()

def _clean_int(val: Any) -> int:
    if val is None:
        return 0
    s = str(val).replace(",", "").strip()
    if not s or s == "--" or s == "N/A":
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0

def _clean_float(val: Any) -> float:
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("%", "").strip()
    if not s or s == "--" or s == "N/A":
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0

def parse_pc_ratio_csv(text: str) -> Dict[str, Any]:
    """解析 TAIFEX PC ratio CSV；日線同步與歷史回補共用此唯一 parser。"""
    if not text.strip() or text.lstrip().startswith("<"):
        raise TaifexSourceError("PC_RATIO_NOT_CSV")

    results = {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) >= 7 and "/" in r[0]:
            raw_d = r[0].strip().replace("/", "-")
            results[raw_d] = {
                'date': raw_d,
                'put_oi': _clean_int(r[4]),
                'call_oi': _clean_int(r[5]),
                'pc_ratio': _clean_float(r[6]),
            }
    return results


def parse_futures_oi_csv(text: str) -> Dict[str, Any]:
    """解析 TAIFEX 三大法人期貨 CSV；契約→欄位映射的唯一擁有者。

    只認完整契約名：
      - 臺股期貨 / 台股期貨 → foreign_tx_*, itrust_tx_*, dealer_tx_*
      - 小型臺指期貨       → foreign_mtx_net_oi
    刻意忽略小型電子期貨、小型金融期貨（以及其他所有契約）；
    舊碼用「小」substring，會讓後兩者依列序覆寫 foreign_mtx_net_oi。
    """
    if not text.strip() or text.lstrip().startswith("<"):
        raise TaifexSourceError("FUTURES_OI_NOT_CSV")

    results = {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) < 15:
            continue
        d_raw = r[0].strip().replace('/', '-')
        contract = r[1].strip()
        identity = r[2].strip()
        if contract in IGNORED_SMALL_CONTRACTS:
            continue
        is_tx = contract in (TX_NAME, TX_NAME_2)
        is_mtx = contract == MTX_NAME
        if not is_tx and not is_mtx:
            continue

        if d_raw not in results:
            results[d_raw] = {
                "foreign_tx_net_oi": 0,
                "foreign_tx_long_oi": 0,
                "foreign_tx_short_oi": 0,
                "foreign_tx_daily_diff": 0,
                # None = 官方 CSV 沒有小型臺指期貨列；不得用 0 冒充淨持平。
                "foreign_mtx_net_oi": None,
                "itrust_tx_net_oi": 0,
                "dealer_tx_net_oi": 0,
            }

        long_oi = _clean_int(r[9])
        short_oi = _clean_int(r[11])
        net_oi = _clean_int(r[13])
        daily_diff = _clean_int(r[7])

        if is_tx:
            if FOREIGN_ID in identity:
                results[d_raw]["foreign_tx_net_oi"] = net_oi
                results[d_raw]["foreign_tx_long_oi"] = long_oi
                results[d_raw]["foreign_tx_short_oi"] = short_oi
                results[d_raw]["foreign_tx_daily_diff"] = daily_diff
            elif ITRUST_ID in identity:
                results[d_raw]["itrust_tx_net_oi"] = net_oi
            elif DEALER_ID in identity:
                results[d_raw]["dealer_tx_net_oi"] = net_oi
        elif FOREIGN_ID in identity:
            results[d_raw]["foreign_mtx_net_oi"] = net_oi

    return results


def fetch_taifex_pc_ratio(target_date: Optional[str] = None) -> Dict[str, Any]:
    start_d, end_d = _query_window(target_date)
    url = (
        "https://www.taifex.com.tw/cht/3/pcRatioDown"
        f"?queryStartDate={start_d.strftime('%Y/%m/%d')}"
        f"&queryEndDate={end_d.strftime('%Y/%m/%d')}"
    )
    return parse_pc_ratio_csv(_fetch_taifex_csv(url, "PC_RATIO"))


def fetch_taifex_futures_oi(target_date: Optional[str] = None) -> Dict[str, Any]:
    start_d, end_d = _query_window(target_date)
    url = (
        "https://www.taifex.com.tw/cht/3/futContractsDateDown"
        f"?queryStartDate={start_d.strftime('%Y/%m/%d')}"
        f"&queryEndDate={end_d.strftime('%Y/%m/%d')}"
    )
    return parse_futures_oi_csv(_fetch_taifex_csv(url, "FUTURES_OI"))


def taifex_source_valid(pc: Dict[str, Any], fut: Dict[str, Any]) -> bool:
    """同一日期必須同時有有效的 PC ratio 與期貨 OI 才算完整。

    2026-10-18 修復: 舊碼只要求「有任何一邊」就寫入，另一邊缺資料時用 0 補；
    TAIFEX futures 端點 timeout 時，foreign_tx_net_oi/long/short 全被寫成 0，
    外觀上是成功的最新列，實際上把風控的期貨部位歸零。
    """
    try:
        pc_ratio = float(pc.get('pc_ratio') or 0)
        long_oi = int(fut.get('foreign_tx_long_oi') or 0)
        short_oi = int(fut.get('foreign_tx_short_oi') or 0)
        mtx_oi = fut.get('foreign_mtx_net_oi')
        # 小型臺指期貨列缺失時整列不可用；0 可能是真實淨持平，不能拿來代替缺失。
        return pc_ratio > 0 and (long_oi > 0 or short_oi > 0) and mtx_oi is not None
    except (TypeError, ValueError):
        return False


def compute_macro_bias(pc_ratio: Optional[float], tx_net: Optional[int]) -> Tuple[str, float]:
    """由 PC ratio 與外資 TX 淨 OI 計算 macro bias / risk multiplier。

    日線同步與歷史回補共用，避免 backfill 用另一套閾值算出不同的 bias。
    """
    pc_valid = pc_ratio is not None and pc_ratio > 0
    tx_valid = tx_net is not None
    if not pc_valid and not tx_valid:
        return "UNKNOWN_NO_DATA", 1.0
    net = int(tx_net or 0)
    if net < -35000 and pc_valid and pc_ratio < 85.0:
        return "EXTREME_BEARISH_HEDGE", 0.75
    if net < -30000 or (pc_valid and pc_ratio < 85.0):
        return "DEFENSIVE_HEDGE", 0.85
    if net > 5000 and pc_valid and pc_ratio > 105.0:
        return "AGGRESSIVE_BULLISH", 1.15
    if net > 0 or (pc_valid and pc_ratio > 100.0):
        return "MILD_BULLISH", 1.05
    return "NEUTRAL", 1.00


def sync_taifex_macro_report(db_path: str = DB_PATH) -> Dict[str, Any]:
    """同步 TAIFEX 並回傳可審計的結果；只有「PC + 期貨 OI 都完整」的日期才寫入。

    回傳 {written, pc_dates, futures_dates, complete_dates, skipped_dates, error}。
    任一端點失敗或無交集 → written=0 + error，呼叫端不得當成成功。
    """
    stats: Dict[str, Any] = {
        "written": 0, "pc_dates": 0, "futures_dates": 0,
        "complete_dates": 0, "skipped_dates": [], "error": None,
    }
    errors = []
    try:
        pc_data = fetch_taifex_pc_ratio()
    except Exception as exc:  # noqa: BLE001 - 來源錯誤需保留原始訊息給 chain
        pc_data = {}
        errors.append(f"PC_RATIO_SOURCE_ERROR:{exc}")
    try:
        fut_data = fetch_taifex_futures_oi()
    except Exception as exc:  # noqa: BLE001
        fut_data = {}
        errors.append(f"FUTURES_OI_SOURCE_ERROR:{exc}")
    stats["pc_dates"] = len(pc_data)
    stats["futures_dates"] = len(fut_data)

    if not pc_data and not any(e.startswith("PC_RATIO_") for e in errors):
        errors.append("PC_RATIO_EMPTY")
    if not fut_data and not any(e.startswith("FUTURES_OI_") for e in errors):
        errors.append("FUTURES_OI_EMPTY")

    complete = sorted(set(pc_data) & set(fut_data))
    valid = [d for d in complete if taifex_source_valid(pc_data[d], fut_data[d])]
    stats["complete_dates"] = len(complete)
    stats["skipped_dates"] = [d for d in complete if d not in valid]
    if not valid:
        stats["error"] = ";".join(errors) or (
            "FUTURES_FIELDS_ZERO" if complete else "NO_COMPLETE_DATE"
        )
        return stats

    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = get_db_connection(db_path)
    _init_taifex_db(conn)
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    count = 0

    for d in valid:
        pc = pc_data[d]
        fut = fut_data[d]

        tx_net = fut.get('foreign_tx_net_oi', 0)
        tx_long = fut.get('foreign_tx_long_oi', 0)
        tx_short = fut.get('foreign_tx_short_oi', 0)
        tx_diff = fut.get('foreign_tx_daily_diff', 0)
        mtx_net = fut.get('foreign_mtx_net_oi', 0)
        itrust_net = fut.get('itrust_tx_net_oi', 0)
        dealer_net = fut.get('dealer_tx_net_oi', 0)
        
        pc_ratio = pc.get('pc_ratio', 100.0)
        p_oi = pc.get('put_oi', 0)
        c_oi = pc.get('call_oi', 0)

        # 2026-10-10 修復(deep-audit N1): 缺資料不得被誤判為看多。
        # 2026-10-19: 抽到 compute_macro_bias，日線同步與 backfill 共用同一套判斷。
        bias, risk_mul = compute_macro_bias(pc_ratio, tx_net)
            
        cursor.execute("""
            INSERT OR REPLACE INTO taifex_macro_daily (
                date, foreign_tx_net_oi, foreign_tx_long_oi, foreign_tx_short_oi, foreign_tx_daily_diff,
                foreign_mtx_net_oi, itrust_tx_net_oi, dealer_tx_net_oi,
                pc_ratio, put_oi, call_oi, macro_bias, macro_risk_multiplier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            d, tx_net, tx_long, tx_short, tx_diff,
            mtx_net, itrust_net, dealer_net,
            pc_ratio, p_oi, c_oi, bias, risk_mul, now_str
        ))
        count += 1
        
    conn.commit()
    conn.close()
    stats["written"] = count
    if errors:
        # 有寫入但另一來源仍失敗：保留 error 讓呼叫端知道本輪不是完整成功。
        stats["error"] = ";".join(errors)
    return stats


def sync_taifex_macro(db_path: str = DB_PATH) -> int:
    """相容舊介面：回傳實際寫入的完整日期數。"""
    return int(sync_taifex_macro_report(db_path).get("written", 0))


def get_latest_taifex_macro(db_path: str = DB_PATH, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not os.path.exists(db_path):
        return None
    with db_session(db_path, readonly=True) as conn:
        cursor = conn.cursor()
        if target_date is not None:
            cursor.execute("""
                SELECT date, foreign_tx_net_oi, foreign_tx_long_oi, foreign_tx_short_oi, foreign_tx_daily_diff,
                       foreign_mtx_net_oi, itrust_tx_net_oi, dealer_tx_net_oi,
                       pc_ratio, put_oi, call_oi, macro_bias, macro_risk_multiplier
                FROM taifex_macro_daily
                WHERE date <= ?
                ORDER BY date DESC
                LIMIT 1
            """, (target_date,))
        else:
            cursor.execute("""
                SELECT date, foreign_tx_net_oi, foreign_tx_long_oi, foreign_tx_short_oi, foreign_tx_daily_diff,
                       foreign_mtx_net_oi, itrust_tx_net_oi, dealer_tx_net_oi,
                       pc_ratio, put_oi, call_oi, macro_bias, macro_risk_multiplier
                FROM taifex_macro_daily
                ORDER BY date DESC
                LIMIT 1
            """)
        row = cursor.fetchone()
    if not row:
        return None
        
    d, f_net, f_long, f_short, f_diff, mtx_net, it_net, d_net, pc, p_oi, c_oi, bias, r_mul = row
    # 2026-10-18 修復: 舊碼在 futures 端點 timeout 時把 long/short OI 寫成 0，
    # 讀取端卻照樣回傳「最新宏觀資料」。全 0 的期貨 OI 不是真實部位，
    # 一律視為不可用，讓上游走 UNKNOWN/降級，而不是拿 0 去餵風控。
    if int(f_long or 0) <= 0 and int(f_short or 0) <= 0:
        return None
    if float(pc or 0) <= 0:
        return None
    return {
        'date': d,
        'foreign_tx_net_oi': f_net,
        'foreign_tx_long_oi': f_long,
        'foreign_tx_short_oi': f_short,
        'foreign_tx_daily_diff': f_diff,
        'foreign_mtx_net_oi': mtx_net,
        'itrust_tx_net_oi': it_net,
        'dealer_tx_net_oi': d_net,
        'pc_ratio': pc,
        'put_oi': p_oi,
        'call_oi': c_oi,
        'macro_bias': bias,
        'macro_risk_multiplier': r_mul
    }

if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            # 2026-09-30: 裸 except 會連 KeyboardInterrupt 一起吞掉
            pass
    print("=== Testing TAIFEX Macro Engine ===")
    c = sync_taifex_macro()
    print(f"Synced {c} TAIFEX daily macro records.")
    latest = get_latest_taifex_macro()
    print("Latest TAIFEX Macro Snapshot:")
    if latest:
        for k, v in latest.items():
            print(f"  {k}: {v}")



# Restored 2026-09-27 via transcript/pyc, bytecode-verified

# -*- coding: utf-8 -*-
"""
core/taifex_macro_engine.py
Taiwan Futures Exchange (TAIFEX) Institutional Futures and Options Macro Engine.
"""

import os
import csv
import io
import time
import sqlite3
import urllib.request
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple, Any
from core.db_helper import db_session
from core import taifex_public as public
from core.taifex_public import TaifexSourceError
from core.data_router import _offline
from core.market_time import market_now

from core.paths import DATA_DIR

DB_PATH = str(DATA_DIR / "institutional.db")

TX_NAME, TX_NAME_2, MTX_NAME = "臺股期貨", "台股期貨", "小型臺指期貨"
FOREIGN_ID, ITRUST_ID, DEALER_ID = "外資", "投信", "自營"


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
    if _offline():
        raise TaifexSourceError("OFFLINE_MARKET_DATA")
    last_err: Optional[BaseException] = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("cp950")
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
            foreign_tx_net_oi INTEGER,
            foreign_tx_long_oi INTEGER,
            foreign_tx_short_oi INTEGER,
            foreign_tx_daily_diff INTEGER,
            foreign_mtx_net_oi INTEGER,
            itrust_tx_net_oi INTEGER,
            dealer_tx_net_oi INTEGER,
            pc_ratio REAL,
            put_oi INTEGER,
            call_oi INTEGER,
            macro_bias TEXT,
            macro_risk_multiplier REAL,
            updated_at TEXT
        )
    """)
    conn.commit()

def _rows(text, name):
    if not isinstance(text, str) or not text.strip() or text.lstrip().startswith("<"):
        raise TaifexSourceError(f"{name}_NOT_CSV")
    try:
        for row in csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True):
            if row and any(value.strip() for value in row):
                yield [value.strip() for value in row]
    except csv.Error as exc:
        raise TaifexSourceError(f"{name}_MALFORMED_CSV") from exc


def parse_pc_ratio_csv(text: str) -> Dict[str, Any]:
    columns = ("Date", "PutVolume", "CallVolume", "PutCallVolumeRatio%", "PutOI", "CallOI", "PutCallOIRatio%")
    rows = _rows(text, "PC_RATIO")
    header = next(rows, [])
    if (len(header) < 7 or "日期" not in header[0]
            or "成交" not in header[1] or "未平倉" not in header[4]):
        raise TaifexSourceError("PC_RATIO_HEADER_INVALID")
    return public.put_call(dict(zip(columns, r[:7])) for r in rows)


def parse_futures_oi_csv(text: str) -> Dict[str, Any]:
    rows = _rows(text, "FUTURES_OI")
    header = next(rows, [])
    names = {
        0: "日期", 1: "商品名稱", 2: "身份別", 3: "多方交易口數", 5: "空方交易口數", 7: "多空交易口數淨額",
        9: "多方未平倉口數", 11: "空方未平倉口數", 13: "多空未平倉口數淨額",
    }
    if any(i >= len(header) or header[i].replace("身分", "身份") != name for i, name in names.items()):
        raise TaifexSourceError("FUTURES_OI_HEADER_INVALID")
    columns = dict(zip(names, ("Date", "ContractCode", "Item", "TradingVolume(Long)", "TradingVolume(Short)",
                              "TradingVolume(Net)", "OpenInterest(Long)", "OpenInterest(Short)", "OpenInterest(Net)"),
                       strict=True))
    return public.positions({name: row[i] for i, name in columns.items() if i < len(row)} for row in rows)


def _daily(name, target_date, label, page, parse, decode):
    latest = public.settled_date(now=market_now())
    day = public.settled_date(target_date, now=market_now()) if target_date else latest
    reason = None
    if day == latest:
        try:
            reports = decode(public.read_report(name))
            if day in reports:
                return {day: reports[day]}
            reason = "NO_CURRENT_OPENAPI_REPORT"
        except TaifexSourceError as exc:
            reason = str(exc)
            if reason == "OFFLINE_MARKET_DATA":
                raise
    # The open data endpoint for positions only publishes one date. A
    # historical response must identify the requested session independently.
    stamp = day.replace("-", "/")
    url = f"https://www.taifex.com.tw/cht/3/{page}?queryStartDate={stamp}&queryEndDate={stamp}"
    try:
        reports = parse(_fetch_taifex_csv(url, label))
        if set(reports) != {day}:
            raise TaifexSourceError(f"{label}_SESSION_MISMATCH:{day}")
        return reports
    except TaifexSourceError as exc:
        if reason:
            raise TaifexSourceError(f"{reason} | {exc}") from exc
        raise


def fetch_taifex_pc_ratio(target_date: Optional[str] = None) -> Dict[str, Any]:
    return _daily("ratio", target_date, "PC_RATIO", "pcRatioDown", parse_pc_ratio_csv, public.put_call)


def fetch_taifex_futures_oi(target_date: Optional[str] = None) -> Dict[str, Any]:
    return _daily("positions", target_date, "FUTURES_OI", "futContractsDateDown", parse_futures_oi_csv, public.positions)


def taifex_source_valid(pc: Dict[str, Any], fut: Dict[str, Any]) -> bool:
    """同一日期必須同時有有效的 PC ratio 與期貨 OI 才算完整。

    2026-10-18 修復: 舊碼只要求「有任何一邊」就寫入，另一邊缺資料時用 0 補；
    TAIFEX futures 端點 timeout 時，foreign_tx_net_oi/long/short 全被寫成 0，
    外觀上是成功的最新列，實際上把風控的期貨部位歸零。
    """
    if not isinstance(pc, dict) or not isinstance(fut, dict):
        return False
    ratio = pc.get("pc_ratio")
    buys, sells = fut.get("foreign_tx_long_oi"), fut.get("foreign_tx_short_oi")
    return (type(ratio) in (float, int) and 0 < ratio < 1e12
            and all(type(qty) is int and 0 <= qty < 10**12 for qty in (buys, sells))
            and buys + sells > 0 and type(fut.get("foreign_mtx_net_oi")) is int)


def _complete(day, pc, fut):
    if (not taifex_source_valid(pc, fut) or pc.get("date", day) != day
            or not public.ratio_matches(pc.get("put_oi"), pc.get("call_oi"), pc["pc_ratio"])):
        return False
    try:
        if public.session_date(day) != day:
            return False
    except TaifexSourceError:
        return False
    fields = ("foreign_tx_net_oi", "foreign_tx_daily_diff", "foreign_mtx_net_oi", "itrust_tx_net_oi", "dealer_tx_net_oi")
    if any(type(fut.get(k)) is not int or abs(fut[k]) >= 10**12 for k in fields):
        return False
    if any(k in pc for k in ("put_volume", "call_volume", "volume_ratio")) and not public.ratio_matches(
            pc.get("put_volume"), pc.get("call_volume"), pc.get("volume_ratio")):
        return False
    return fut["foreign_tx_long_oi"] - fut["foreign_tx_short_oi"] == fut["foreign_tx_net_oi"]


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


def sync_taifex_macro_report(db_path: str = DB_PATH, target_date: Optional[str] = None) -> Dict[str, Any]:
    """同步 TAIFEX 並回傳可審計的結果；只有「PC + 期貨 OI 都完整」的日期才寫入。

    回傳 {written, pc_dates, futures_dates, complete_dates, skipped_dates, error}。
    任一端點失敗或無交集 → written=0 + error，呼叫端不得當成成功。
    """
    stats: Dict[str, Any] = {
        "written": 0, "pc_dates": 0, "futures_dates": 0,
        "complete_dates": 0, "skipped_dates": [], "error": None,
    }
    errors = []
    requested = None if target_date is None else public.settled_date(target_date, now=market_now())
    try:
        pc_data = fetch_taifex_pc_ratio(requested) if requested else fetch_taifex_pc_ratio()
    except Exception as exc:  # noqa: BLE001 - 來源錯誤需保留原始訊息給 chain
        pc_data = {}
        errors.append(f"PC_RATIO_SOURCE_ERROR:{exc}")
    try:
        fut_data = fetch_taifex_futures_oi(requested) if requested else fetch_taifex_futures_oi()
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
    valid = [d for d in complete if (requested is None or requested == d) and _complete(d, pc_data[d], fut_data[d])]
    stats["complete_dates"] = len(complete)
    stats["skipped_dates"] = [d for d in complete if d not in valid]
    if not valid:
        invalid = "TAIFEX_INVALID_OBSERVATIONS"
        if complete and all(not fut_data[d].get("foreign_tx_long_oi")
                            and not fut_data[d].get("foreign_tx_short_oi") for d in complete):
            invalid = "FUTURES_FIELDS_ZERO"
        stats["error"] = ";".join(errors) or (invalid if complete else "NO_COMPLETE_DATE")
        return stats
    stats["written"] = write_macro_reports(db_path, pc_data, fut_data, valid)
    stats["dates"] = valid
    if errors:
        stats["error"] = ";".join(errors)
    return stats


def write_macro_reports(db_path, pc_data, fut_data, dates):
    """One transaction for daily and backfilled reports. Discard stale volume on correction."""
    if not dates:
        return 0
    if len(set(dates)) != len(dates):
        raise TaifexSourceError("DUPLICATE_TAIFEX_DAY")
    rows, volumes = [], []
    now = market_now().isoformat(timespec="seconds")
    for day in dates:
        pc, fut = pc_data[day], fut_data[day]
        if not _complete(day, pc, fut) or day > public.settled_date(now=market_now()):
            raise TaifexSourceError(f"INVALID_TAIFEX_PUBLICATION:{day}")
        bias, risk = compute_macro_bias(pc["pc_ratio"], fut["foreign_tx_net_oi"])
        rows.append((
            day, fut["foreign_tx_net_oi"], fut["foreign_tx_long_oi"], fut["foreign_tx_short_oi"],
            fut["foreign_tx_daily_diff"], fut["foreign_mtx_net_oi"], fut["itrust_tx_net_oi"],
            fut["dealer_tx_net_oi"], pc["pc_ratio"], pc["put_oi"], pc["call_oi"], bias, risk, now,
        ))
        if "volume_ratio" in pc:
            volumes.append((day, pc["put_volume"], pc["call_volume"], pc["volume_ratio"]))
    with db_session(db_path) as conn:
        _init_taifex_db(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS taifex_put_call_volume (
            date TEXT PRIMARY KEY, put_volume INTEGER NOT NULL, call_volume INTEGER NOT NULL,
            volume_ratio REAL NOT NULL)""")
        conn.executemany("""
            INSERT OR REPLACE INTO taifex_macro_daily (
                date, foreign_tx_net_oi, foreign_tx_long_oi, foreign_tx_short_oi, foreign_tx_daily_diff,
                foreign_mtx_net_oi, itrust_tx_net_oi, dealer_tx_net_oi,
                pc_ratio, put_oi, call_oi, macro_bias, macro_risk_multiplier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
        conn.executemany("DELETE FROM taifex_put_call_volume WHERE date=?", [(d,) for d in dates])
        conn.executemany("INSERT INTO taifex_put_call_volume VALUES (?,?,?,?)", volumes)
    return len(rows)


def sync_taifex_macro(db_path: str = DB_PATH) -> int:
    """相容舊介面：回傳實際寫入的完整日期數。"""
    return int(sync_taifex_macro_report(db_path).get("written", 0))


def get_latest_taifex_macro(db_path: str = DB_PATH, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not os.path.exists(db_path):
        return None
    from core.revenue_history import report_date
    from pathlib import Path
    cutoff = report_date(Path(db_path).parent, target_date)
    with db_session(db_path, readonly=True, row_factory=True) as conn:
        conn.execute("BEGIN")
        row = conn.execute("""
            SELECT date, foreign_tx_net_oi, foreign_tx_long_oi, foreign_tx_short_oi, foreign_tx_daily_diff,
                   foreign_mtx_net_oi, itrust_tx_net_oi, dealer_tx_net_oi,
                   pc_ratio, put_oi, call_oi, macro_bias, macro_risk_multiplier
            FROM taifex_macro_daily WHERE date <= ? ORDER BY date DESC LIMIT 1
        """, (cutoff,)).fetchone()
        if not row:
            return None
        report = dict(row)
        if not _complete(report["date"], report, report):
            return None
        # Apply the configured classification to verified inputs. Do not let
        # an arbitrary multiplier in a legacy row enter a risk calculation.
        report["macro_bias"], report["macro_risk_multiplier"] = compute_macro_bias(
            report["pc_ratio"], report["foreign_tx_net_oi"]
        )
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='taifex_put_call_volume'").fetchone():
            flow = conn.execute(
                "SELECT put_volume, call_volume, volume_ratio FROM taifex_put_call_volume WHERE date=?",
                (report["date"],),
            ).fetchone()
            if flow and public.ratio_matches(*flow):
                report.update(dict(flow))
    report["foreign_tx_net_volume"] = report["foreign_tx_daily_diff"]
    return report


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

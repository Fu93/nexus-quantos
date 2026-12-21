# -*- coding: utf-8 -*-
"""
tools/backfill_macro_and_margin.py
Institutional TAIFEX Macro & Margin Flow Historical Backfiller.

Fetches:
1. TAIFEX Institutional Futures OI & Options Put/Call Ratio (Monthly chunks, 2021-2026).
2. TWSE & TPEx Margin Trading & Short Sales (MI_MARGN / TPEx margin balance).
3. Empirical Market Breadth calculation from DuckDB daily bars.
"""

import os
import sys
import time
import json
import sqlite3
import urllib.error
import urllib.request
import ssl
from datetime import datetime, timedelta, date
from typing import Dict, List, Any, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from core.taifex_macro_engine import (  # noqa: E402 - path set above
    clamp_trading_window,
    compute_macro_bias,
    parse_futures_oi_csv,
    parse_pc_ratio_csv,
    taifex_source_valid,
)

DB_PATH = os.path.join(BASE_DIR, "data", "institutional.db")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def _clean_int(val: Any) -> int:
    if val is None:
        return 0
    s = str(val).replace(",", "").strip()
    if not s or s in ("--", "N/A", "-"):
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def _clean_float(val: Any) -> float:
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("%", "").strip()
    if not s or s in ("--", "N/A", "-"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _clamped_url_range(start_d: str, end_d: str) -> Tuple[str, str]:
    """月區間兩端可能是週末/假日；端點會回 HTML，先夾到交易日。"""
    start_dt, end_dt = clamp_trading_window(
        datetime.strptime(start_d, "%Y-%m-%d"),
        datetime.strptime(end_d, "%Y-%m-%d"),
    )
    return start_dt.strftime("%Y/%m/%d"), end_dt.strftime("%Y/%m/%d")


def fetch_taifex_pc_month(start_d: str, end_d: str) -> Dict[str, Dict[str, Any]]:
    """Fetch 1 month of TAIFEX PC ratio with backoff retry."""
    start_q, end_q = _clamped_url_range(start_d, end_d)
    url = f"https://www.taifex.com.tw/cht/3/pcRatioDown?queryStartDate={start_q}&queryEndDate={end_q}"
    req = urllib.request.Request(url, headers=UA)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return parse_pc_ratio_csv(resp.read().decode("cp950", errors="ignore"))
        except urllib.error.HTTPError as he:
            if he.code == 429:
                time.sleep(2.0 * (attempt + 1))
                continue
            break
        except Exception as e:
            if attempt < 3:
                time.sleep(1.0)
                continue
            print(f"[TAIFEX] PC ratio error for {start_d}~{end_d}: {e}")
    return {}


def fetch_taifex_futures_month(start_d: str, end_d: str) -> Dict[str, Dict[str, Any]]:
    """Fetch 1 month of TAIFEX institutional futures OI with backoff retry.

    契約→欄位映射與日線同步共用 core.taifex_macro_engine.parse_futures_oi_csv。
    """
    start_q, end_q = _clamped_url_range(start_d, end_d)
    url = f"https://www.taifex.com.tw/cht/3/futContractsDateDown?queryStartDate={start_q}&queryEndDate={end_q}"
    req = urllib.request.Request(url, headers=UA)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return parse_futures_oi_csv(resp.read().decode("cp950", errors="ignore"))
        except urllib.error.HTTPError as he:
            if he.code == 429:
                time.sleep(2.0 * (attempt + 1))
                continue
            break
        except Exception as e:
            if attempt < 3:
                time.sleep(1.0)
                continue
            print(f"[TAIFEX] Futures error for {start_d}~{end_d}: {e}")
    return {}


def backfill_taifex_history(start_year: int = 2021, end_year: int = 2026):
    """Backfill TAIFEX macro table from start_year to current date."""
    print(f"[*] Starting TAIFEX macro backfill ({start_year} -> {end_year})...")
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    now_dt = datetime.now()
    total_inserted = 0
    for y in range(start_year, max(end_year, now_dt.year) + 1):
        for m in range(1, 13):
            if (y, m) > (now_dt.year, now_dt.month):
                break
            start_date = f"{y:04d}-{m:02d}-01"
            # Calculate end of month
            if m == 12:
                next_start = date(y + 1, 1, 1)
            else:
                next_start = date(y, m + 1, 1)
            end_date = (next_start - timedelta(days=1)).strftime("%Y-%m-%d")

            pc_data = fetch_taifex_pc_month(start_date, end_date)
            time.sleep(0.3)
            fut_data = fetch_taifex_futures_month(start_date, end_date)
            time.sleep(0.3)

            all_dates = sorted(list(set(list(pc_data.keys()) + list(fut_data.keys()))))
            written = 0
            skipped = 0
            for d in all_dates:
                pc = pc_data.get(d)
                fut = fut_data.get(d)
                # Fail closed: 缺任一邊就不寫，不用 0 補出一列看似成功的資料。
                if not pc or not fut or not taifex_source_valid(pc, fut):
                    skipped += 1
                    continue

                tx_net = fut.get("foreign_tx_net_oi", 0)
                tx_long = fut.get("foreign_tx_long_oi", 0)
                tx_short = fut.get("foreign_tx_short_oi", 0)
                tx_diff = fut.get("foreign_tx_daily_diff", 0)
                mtx_net = fut.get("foreign_mtx_net_oi", 0)
                itrust_net = fut.get("itrust_tx_net_oi", 0)
                dealer_net = fut.get("dealer_tx_net_oi", 0)

                put_oi = pc.get("put_oi", 0)
                call_oi = pc.get("call_oi", 0)
                pc_ratio = pc.get("pc_ratio", 100.0)
                bias, risk_m = compute_macro_bias(pc_ratio, tx_net)

                cursor.execute(
                    """
                    INSERT OR REPLACE INTO taifex_macro_daily (
                        date, foreign_tx_net_oi, foreign_tx_long_oi, foreign_tx_short_oi,
                        foreign_tx_daily_diff, foreign_mtx_net_oi, itrust_tx_net_oi,
                        dealer_tx_net_oi, pc_ratio, put_oi, call_oi,
                        macro_bias, macro_risk_multiplier, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        d,
                        tx_net,
                        tx_long,
                        tx_short,
                        tx_diff,
                        mtx_net,
                        itrust_net,
                        dealer_net,
                        pc_ratio,
                        put_oi,
                        call_oi,
                        bias,
                        risk_m,
                        now_str,
                    ),
                )
                total_inserted += 1
                written += 1

            conn.commit()
            print(f"  [+] Synced {y:04d}-{m:02d}: {written} complete days, "
                  f"skipped {skipped} incomplete (total: {total_inserted})")

    conn.close()
    print(f"[SUCCESS] TAIFEX macro backfill completed: {total_inserted} records.")


def fetch_twse_margin_date(trade_date: str) -> List[Tuple]:
    """Fetch TWSE MI_MARGN for a specific date (YYYY-MM-DD)."""
    d_str = trade_date.replace("-", "")
    url = f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&selectType=ALL&date={d_str}"
    req = urllib.request.Request(url, headers=UA)
    rows = []
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
        if data.get("stat") != "OK":
            return []
        tables = data.get("tables", [])
        if len(tables) < 2:
            return []
        t_stock = tables[1]
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for r in t_stock.get("data", []):
            if len(r) < 16:
                continue
            code = str(r[0]).strip()
            name = str(r[1]).strip()
            if not code or len(code) > 6 or not code[:4].isdigit():
                continue

            mbuy = _clean_int(r[2])
            msell = _clean_int(r[3])
            mrepay = _clean_int(r[4])
            mprev = _clean_int(r[5])
            mbal = _clean_int(r[6])
            mlim = _clean_int(r[7])
            mdiff = mbal - mprev
            m_util = round((mbal / mlim * 100.0), 2) if mlim > 0 else 0.0

            sbuy = _clean_int(r[8])
            ssell = _clean_int(r[9])
            srepay = _clean_int(r[10])
            sprev = _clean_int(r[11])
            sbal = _clean_int(r[12])
            slim = _clean_int(r[13])
            sdiff = sbal - sprev
            s_util = round((sbal / slim * 100.0), 2) if slim > 0 else 0.0

            sm_ratio = round((sbal / mbal * 100.0), 2) if mbal > 0 else 0.0
            offset = _clean_int(r[14])
            note = str(r[15]).strip()

            rows.append(
                (
                    trade_date,
                    code,
                    name,
                    mbuy,
                    msell,
                    mrepay,
                    mbal,
                    mdiff,
                    mlim,
                    m_util,
                    sbuy,
                    ssell,
                    srepay,
                    sbal,
                    sdiff,
                    slim,
                    s_util,
                    sm_ratio,
                    0,
                    0,
                    0,
                    "TWSE",
                    now_ts,
                    note,
                    0,
                )
            )
    except Exception as e:
        print(f"[Margin] TWSE error for {trade_date}: {e}")
    return rows


def fetch_tpex_margin_date(trade_date: str) -> List[Tuple]:
    """Fetch TPEx margin balance for a specific date (YYYY-MM-DD)."""
    # TPEx expects ROC date YYY/MM/DD
    try:
        parts = trade_date.split("-")
        roc_y = int(parts[0]) - 1911
        roc_str = f"{roc_y:03d}/{parts[1]}/{parts[2]}"
    except Exception:
        return []

    url = f"https://www.tpex.org.tw/web/stock/margin_trading/margin_balance/margin_bal_result.php?l=zh-tw&o=json&d={roc_str}&s=0,asc"
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers=UA)
    rows = []
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            data = json.load(resp)
        tables = data.get("tables", [])
        if not tables:
            return []
        t0 = tables[0]
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for r in t0.get("data", []):
            if len(r) < 18:
                continue
            code = str(r[0]).strip()
            name = str(r[1]).strip()
            if not code or len(code) > 6 or not code[:4].isdigit():
                continue

            mprev = _clean_int(r[2])
            mbuy = _clean_int(r[3])
            msell = _clean_int(r[4])
            mrepay = _clean_int(r[5])
            mbal = _clean_int(r[6])
            offset = _clean_int(r[7])
            m_util = _clean_float(r[8])
            mlim = _clean_int(r[9])
            mdiff = mbal - mprev

            sprev = _clean_int(r[10])
            ssell = _clean_int(r[11])
            sbuy = _clean_int(r[12])
            srepay = _clean_int(r[13])
            sbal = _clean_int(r[14])
            s_util = _clean_float(r[16])
            slim = _clean_int(r[17])
            sdiff = sbal - sprev
            sm_ratio = round((sbal / mbal * 100.0), 2) if mbal > 0 else 0.0
            note = str(r[19]).strip() if len(r) > 19 else ""

            rows.append(
                (
                    trade_date,
                    code,
                    name,
                    mbuy,
                    msell,
                    mrepay,
                    mbal,
                    mdiff,
                    mlim,
                    m_util,
                    sbuy,
                    ssell,
                    srepay,
                    sbal,
                    sdiff,
                    slim,
                    s_util,
                    sm_ratio,
                    0,
                    0,
                    0,
                    "TPEX",
                    now_ts,
                    note,
                    0,
                )
            )
    except Exception as e:
        print(f"[Margin] TPEx error for {trade_date}: {e}")
    return rows


def backfill_margin_recent_dates(num_days: int = 30):
    """Backfill margin data for the most recent trading days."""
    print(f"[*] Starting Margin flow backfill for last {num_days} days...")
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS margin_daily (
            date TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            stock_name TEXT,
            margin_buy INTEGER,
            margin_sell INTEGER,
            margin_cash_repay INTEGER,
            margin_balance INTEGER,
            margin_diff INTEGER,
            margin_limit INTEGER,
            margin_utilization REAL,
            short_buy INTEGER,
            short_sell INTEGER,
            short_stock_repay INTEGER,
            short_balance INTEGER,
            short_diff INTEGER,
            short_limit INTEGER,
            short_utilization REAL,
            short_margin_ratio REAL,
            sbl_balance INTEGER,
            sbl_diff INTEGER,
            sbl_sell INTEGER,
            market TEXT,
            updated_at TEXT,
            note TEXT,
            sbl_limit INTEGER,
            PRIMARY KEY (date, stock_id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_margin_stock_date ON margin_daily (stock_id, date DESC)")
    conn.commit()

    # Get distinct dates from institutional_daily as known trading days
    cursor.execute("SELECT DISTINCT trade_date FROM institutional_daily ORDER BY trade_date DESC LIMIT ?", (num_days,))
    trading_dates = [r[0] for r in cursor.fetchall()]

    total_rows = 0
    for d in trading_dates:
        # Check if already present
        cursor.execute("SELECT COUNT(1) FROM margin_daily WHERE date = ?", (d,))
        if cursor.fetchone()[0] > 100:
            print(f"  [-] Date {d} already has margin data, skipping.")
            continue

        twse_rows = fetch_twse_margin_date(d)
        time.sleep(0.5)
        tpex_rows = fetch_tpex_margin_date(d)
        time.sleep(0.5)

        all_rows = twse_rows + tpex_rows
        if all_rows:
            cursor.executemany(
                """
                INSERT OR REPLACE INTO margin_daily (
                    date, stock_id, stock_name, margin_buy, margin_sell, margin_cash_repay,
                    margin_balance, margin_diff, margin_limit, margin_utilization,
                    short_buy, short_sell, short_stock_repay, short_balance, short_diff,
                    short_limit, short_utilization, short_margin_ratio, sbl_balance,
                    sbl_diff, sbl_sell, market, updated_at, note, sbl_limit
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                all_rows,
            )
            conn.commit()
            total_rows += len(all_rows)
            print(f"  [+] Date {d}: synced {len(twse_rows)} TWSE + {len(tpex_rows)} TPEx margin records.")

    conn.close()
    print(f"[SUCCESS] Margin backfill completed: {total_rows} records.")


def backfill_market_breadth_from_parquet():
    """Compute empirical market breadth from Lakehouse Parquet daily bars."""
    parquet_path = os.path.join(BASE_DIR, "data", "lakehouse", "bars", "daily_bars.parquet")
    if not os.path.exists(parquet_path):
        print(f"[!] Parquet file not found at {parquet_path}, skipping breadth computation.")
        return

    import duckdb

    print("[*] Computing empirical market breadth from Lakehouse daily_bars.parquet...")
    con = duckdb.connect()
    df = con.execute(
        f"""
        SELECT 
            date,
            SUM(CASE WHEN (close - open) / open > 0.0005 THEN 1 ELSE 0 END) AS total_adv,
            SUM(CASE WHEN (close - open) / open < -0.0005 THEN 1 ELSE 0 END) AS total_dec,
            SUM(CASE WHEN ABS((close - open) / open) <= 0.0005 THEN 1 ELSE 0 END) AS total_flt,
            SUM(CASE WHEN (close - open) / open >= 0.095 THEN 1 ELSE 0 END) AS lim_up,
            SUM(CASE WHEN (close - open) / open <= -0.095 THEN 1 ELSE 0 END) AS lim_down
        FROM read_parquet('{parquet_path.replace(chr(92), "/")}')
        GROUP BY date
        ORDER BY date ASC
    """
    ).df()

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    inserted = 0
    for _, row in df.iterrows():
        d = str(row["date"])
        adv = int(row["total_adv"])
        dec = int(row["total_dec"])
        flt = int(row["total_flt"])
        lim_u = int(row["lim_up"])
        lim_d = int(row["lim_down"])
        tot = adv + dec
        adr = round((adv / tot * 100.0), 2) if tot > 0 else 50.0

        if adr > 65.0:
            regime = "BREADTH_EXPANSION"
            risk_m = 0.90
        elif adr < 35.0:
            regime = "BREADTH_DIVERGENCE"
            risk_m = 1.30
        else:
            regime = "BREADTH_NEUTRAL"
            risk_m = 1.0

        cursor.execute(
            """
            INSERT OR REPLACE INTO market_breadth_daily (
                date, twse_advance, twse_decline, twse_flat, twse_limit_up, twse_limit_down,
                tpex_advance, tpex_decline, tpex_flat, total_advance, total_decline,
                adr_pct, tsmc_change_pct, is_tsmc_camouflage, breadth_regime, risk_multiplier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                d,
                adv,
                dec,
                flt,
                lim_u,
                lim_d,
                0,
                0,
                0,
                adv,
                dec,
                adr,
                0.0,
                0,
                regime,
                risk_m,
                now_str,
            ),
        )
        inserted += 1

    conn.commit()
    conn.close()
    print(f"[SUCCESS] Empirical market breadth backfilled: {inserted} trading dates.")


if __name__ == "__main__":
    backfill_taifex_history(start_year=2021, end_year=2026)
    backfill_margin_recent_dates(num_days=30)
    backfill_market_breadth_from_parquet()

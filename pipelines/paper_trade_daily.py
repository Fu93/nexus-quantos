#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按訊號日期更新紙上交易。

讀取最近三天的 crypto_sig。等待中與持有中的計畫可繼續追蹤。
結算或到期後保留原始紀錄。沒有訊號時不建立日誌。
"""

import argparse
from contextlib import closing
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys

pwd = os.path.dirname(os.path.abspath(__file__))
if not __package__ and os.path.dirname(pwd) not in sys.path:
    sys.path.insert(0, os.path.dirname(pwd))

from core.db_helper import get_db_connection
from pipelines import paper_logger as pl


SIG_DB = os.path.join(os.path.dirname(pwd), "data", "crypto_signals.db")
LOOKBACK_DAYS = 3  # 讀取最近的訊號天數(涵蓋持有中單窗口滿)


def _load_settled():
    """A pending limit or an open position must be replayed on subsequent runs."""
    return {
        (row["ts"], row["symbol"], row["direction"])
        for path in Path(pl.LOG_DIR).glob("paper_trade_log_*.csv")
        for row in pl.read_records(path)
        if row["exit_reason"] in pl.FINAL_REASONS
    }


def _read_signals(start, end):
    with closing(get_db_connection(SIG_DB, readonly=True)) as con:
        cols = {row[1] for row in con.execute("PRAGMA table_info(crypto_sig)")}
        price = "price" if "price" in cols else "NULL"
        return con.execute(
            f"SELECT ts,symbol,direction,entry_low,entry_high,{price} "
            "FROM crypto_sig WHERE ts>=? AND ts<=? ORDER BY ts",
            (start + " 00:00", end + " 23:59"),
        ).fetchall()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=pl.mt.now_naive().strftime("%Y-%m-%d"))
    ap.add_argument("--lookback", type=int, default=LOOKBACK_DAYS)
    a = ap.parse_args()
    if a.lookback < 1:
        ap.error("--lookback must be positive")
    today = datetime.strptime(a.date, "%Y-%m-%d")
    start = (today - timedelta(days=a.lookback - 1)).strftime("%Y-%m-%d")

    settled = _load_settled()  # 全部已結算鍵 → 冪等保護
    if not os.path.exists(SIG_DB):
        # 2026-09-29 修復(debug-deep8): 舊碼印完 return → exit 0, heartbeat 記「成功」,
        #   doctor 永遠不會報 paper 停擺 — 帳本靜默停更無人知。帳本存檔遺失是大聲失敗。
        print(f"[FAIL] 無訊號DB: {SIG_DB}")
        sys.exit(1)
    rows = _read_signals(start, a.date)
    print(f"[read {start} ~ {a.date}] crypto_sig 訊號: {len(rows)} 筆", flush=True)
    printed = 0
    skipped = 0
    nodata = 0
    # 逐交易日累積該日的記錄dict(供upsert)
    day_records = {}
    for ts, sym, dir_, el, eh, px in rows:
        key = (ts, sym, dir_)
        if key in settled:
            skipped += 1
            continue
        rec = pl.simulate_trade(sym, dir_, ts, el, eh, signal_price=px)
        if rec is None:
            nodata += 1
            continue
        # 寫入該訊號的交易日檔案(以訊號日期歸檔, 不是執行日)
        sig_date = ts[:10]
        day_records.setdefault(sig_date, []).append(rec)
        print(f"  → {sym} {dir_} @{ts} 進場{rec['entry_price']} {rec['exit_reason']}", flush=True)
        if rec["exit_reason"] in pl.FINAL_REASONS:
            settled.add(key)
        printed += 1
    for sig_date, recs in day_records.items():
        try:
            pl.publish_records(sig_date, recs)
        except RuntimeError as error:
            print(f"[FAIL] {sig_date} {error}")
            sys.exit(1)
    # (2026-09-29 註記: 0訊號日不寫任何 CSV — tests/test_schedule_health 釘住此契約
    #   「掃0筆→不得產生CSV」; 任務有無正常執行由 cron_runner 心跳 rc 判定, 不靠 CSV。)
    print(f"  新增/更新: {printed} 筆 | 已結算去重跳過: {skipped} 筆 | 資料不足: {nodata} 筆")
    for sig_date in day_records:
        print(f"  日誌({sig_date}): {pl._log_path(sig_date)}")
    print("  (純記錄/追蹤, 未做任何統計/PF/好壞判斷)")


if __name__ == "__main__":
    main()

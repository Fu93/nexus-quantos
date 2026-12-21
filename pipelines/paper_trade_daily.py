#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper_trade_daily.py — 每日紙上交易執行器(方案B, 不改核心) — v2(2026-08-22 量化規範授權擴追蹤)
來源: crypto_signals.db 的 crypto_sig(由 crypto_futures 每日自動產生的真實訊號)
流程: 讀取最近 LOOKBACK_DAYS 天訊號 → 對每筆用 paper_logger 模擬追蹤(SL/TP/16h時間止損) → 記錄到當日CSV
紀律:
  - 只記錄, 不做任何統計/PF/好壞判斷
  - 冪等: 同一訊號(ts,symbol,direction)已結算 → 永不重跑; 持有中 → 窗口滿後由下次run補結算
  - 「已結算」(TP/SL/時間止損) 為唯一鍵, 去重保護
  - 「持有中」允許重跑刷新結算(窗口滿 → 時間止損), 採 upsert(覆寫同key) 避免重複記錄

v2 變更(2026-08-22, 量化規範授權「讀取範圍擴展+持有中補結算」, 嚴格不動V1.0策略):
  - 讀取範圍: 今日 → 過去 LOOKBACK_DAYS(預設3)天訊號
  - 去重: _load_seen 掃全部 paper_logs CSV 的「已結算」筆(持有中不納入→允許補結算)
  - 跨日追蹤: 持有中單窗口滿後, 下次run重新模擬結算(upsert覆寫當日檔案該key)

用法: python3 paper_trade_daily.py [--date 2026-08-21] [--lookback 3]  (預設今日+過去3天)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, sqlite3, argparse, csv
from datetime import datetime, timedelta
pwd=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,pwd)
import paper_logger as pl
from core.db_helper import get_db_connection

SIG_DB=os.path.join(os.path.dirname(pwd),"data","crypto_signals.db")
LOOKBACK_DAYS=3              # 讀取最近的訊號天數(涵蓋持有中單窗口滿)
LOG_DIR=pl.LOG_DIR
# 2026-10-03 修復（評價報告 2-2）: 原本這裡自己抄了一份 14 欄 HEADER，而
# paper_logger 加了新欄位（entry_mode/zone_low/...）後，本檔的 DictWriter 會
# **把新欄位整批寫掉**（DictWriter 只寫 fieldnames 給的欄）。CSV schema 必須
# 單一來源，否則兩個寫入端會互相覆蓋成不同格式。
HEADER=pl.CSV_FIELDS

def _all_csv_files():
    if not os.path.isdir(LOG_DIR): return []
    return sorted(f for f in os.listdir(LOG_DIR) if f.endswith('.csv'))

def _load_settled():
    """掃描全部 paper_logs CSV, 收集所有「已結算」訊號鍵 (ts,symbol,direction).
    持有中(exclude_reason in '持有中'/'時窗外')不納入 seen → 允許日後補結算. 冪等保護皆來自此. """
    settled=set()
    for fn in _all_csv_files():
        p=os.path.join(LOG_DIR,fn)
        try:
            # 2026-09-29 修復(debug-deep8): 明確 utf-8 — 裸 open 在 cp950 環境會把
            # 「時間止損」等欄寫壞/讀壞, per-file except 把整日檔靜默丟棄 → 統計缺失
            # + dedup 鍵丟失 → 整批重結算(配合 breaker 雙重計帬)。
            with open(p,encoding="utf-8") as f:
                for row in csv.reader(f):
                    if len(row)>=7 and row[0]!="ts":
                        reason=row[6]
                        if reason not in ('持有中','時窗外(資料不足)'):
                            settled.add((row[0],row[1],row[2]))
        except Exception: pass
    return settled

def _read_records(datestr):
    """讀回某交易日的全部記錄(list of dict), 供 upsert 重寫"""
    path=pl._log_path(datestr)
    out=[]
    if os.path.exists(path):
        with open(path,encoding="utf-8") as f:
            for row in csv.DictReader(f):
                out.append(row)
    return out

def _write_records(datestr, records):
    """把該交易日所有記錄(去重 by key, 後寫覆蓋)整段重寫回當日檔 — 冪等 upsert"""
    path=pl._log_path(datestr)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    by_key={}
    for r in records:
        key=(r.get('ts'),r.get('symbol'),r.get('direction'))
        by_key[key]=r
    with open(path,'w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=HEADER)
        w.writeheader()
        for key in sorted(by_key):
            w.writerow(by_key[key])

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--date',default=datetime.now().strftime('%Y-%m-%d'))
    ap.add_argument('--lookback',type=int,default=LOOKBACK_DAYS)
    a=ap.parse_args()
    today=datetime.strptime(a.date,'%Y-%m-%d')
    start=(today-timedelta(days=a.lookback-1)).strftime('%Y-%m-%d')

    settled=_load_settled()   # 全部已結算鍵 → 冪等保護
    if not os.path.exists(SIG_DB):
        # 2026-09-29 修復(debug-deep8): 舊碼印完 return → exit 0, heartbeat 記「成功」,
        #   doctor 永遠不會報 paper 停擺 — 帳本靜默停更無人知。帳本存檔遺失是大聲失敗。
        print(f"[FAIL] 無訊號DB: {SIG_DB}")
        sys.exit(1)
    con = get_db_connection(SIG_DB)
    cur = con.cursor()
    cur.execute("PRAGMA table_info(crypto_sig)")
    cols = {row[1] for row in cur.fetchall()}
    has_price = "price" in cols
    query = ("SELECT ts,symbol,direction,entry_low,entry_high,price FROM crypto_sig WHERE ts>=? AND ts<=? ORDER BY ts"
             if has_price else
             "SELECT ts,symbol,direction,entry_low,entry_high,NULL FROM crypto_sig WHERE ts>=? AND ts<=? ORDER BY ts")
    cur.execute(query, (start+" 00:00", a.date+" 23:59"))
    rows=cur.fetchall()
    print(f"[read {start} ~ {a.date}] crypto_sig 訊號: {len(rows)} 筆", flush=True)
    printed=0; skipped=0; nodata=0
    breaker_fail=False
    # 逐交易日累積該日的記錄dict(供upsert)
    day_records={}
    for ts,sym,dir_,el,eh,px in rows:
        if el is None or eh is None or el<=0 or eh<=0: continue
        key=(ts,sym,dir_)
        if key in settled:
            skipped+=1; continue
        rec=pl.simulate_trade(sym,dir_,ts,el,eh,signal_price=px)
        if rec is None:
            nodata+=1; continue
        # 寫入該訊號的交易日檔案(以訊號日期歸檔, 不是執行日)
        sig_date=ts[:10]
        day_records.setdefault(sig_date,[]).append(rec)
        print(f"  → {sym} {dir_} @{ts} 進場{rec['entry_price']} {rec['exit_reason']}", flush=True)
        # 若已結算 → 該鍵今後不再重跑
        if rec['exit_reason'] not in ('持有中','時窗外(資料不足)'):
            settled.add(key)
            # ── 2026-09-28 風控通電修復: 結算寫入點補接斷路器 ──
            # 本檔寫 CSV 走自己的 _write_records(upsert), 不經 pl.log_trade →
            # wave2 接在 log_trade 裡的 record_breaker_pnl 生產路徑無人觸發,
            # trade_pnl 表恆 0 筆, check_pre_trade 日/週損恆 0, L2/L3 永不熔斷。
            # 2026-09-29 修復(debug-deep8): record_breaker_pnl 現帶冪等鍵並如實回傳 —
            #   落庫失敗時不寫 CSV 標記、exit 1, 下次 run 重試; 去重鍵保證重試不雙記。
            # 2026-10-03 修復(評價報告 2-2): 只有「真的有成交並結算」的出場原因才該
            #   進斷路器（SL/TP/時間止損）。否則「未觸及進場區」這種沒有交易的紀錄
            #   會讓 record_breaker_pnl 回 False（它正確地不記），卻被這裡誤判成
            #   「落庫失敗」→ 印出誤導訊息並 exit 1。
            if (rec['exit_reason'] in pl._CLOSED_REASONS
                    and pl.breaker_enabled() and not pl.record_breaker_pnl(rec)):
                breaker_fail=True
                print(f"  [警告] 斷路器PnL落庫失敗: {sym} {dir_} @{ts} — 本輪不寫CSV標記, 待重試", flush=True)
        printed+=1
    if breaker_fail:
        print("[FAIL] 有結算的斷路器PnL未落庫 — 不寫CSV(避免該鍵被標記已結算而永久漏計), 留待下次run重試")
        sys.exit(1)
    # 對有變動的交易日執行 upsert 重寫(整段去重覆寫, 冪等)
    for sig_date, recs in day_records.items():
        existing=_read_records(sig_date)
        _write_records(sig_date, existing+recs)
    # (2026-09-29 註記: 0訊號日不寫任何 CSV — tests/test_schedule_health 釘住此契約
    #   「掃0筆→不得產生CSV」; 任務有無正常執行由 cron_runner 心跳 rc 判定, 不靠 CSV。)
    print(f"  新增/更新: {printed} 筆 | 已結算去重跳過: {skipped} 筆 | 資料不足: {nodata} 筆")
    for sig_date in day_records:
        print(f"  日誌({sig_date}): {pl._log_path(sig_date)}")
    print("  (純記錄/追蹤, 未做任何統計/PF/好壞判斷)")

if __name__=='__main__':
    main()

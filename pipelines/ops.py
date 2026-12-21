#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / ops.py
「自動化上線工具」— 日誌, 時間檢查, 報告歸檔, 執行歷史, 失敗告警

量化規範(14:18)：上線前補「監控/重試/時間檢查/歸檔」四件小事。
用法(在 pipeline/universe_builder 中):
  import ops
  ops.setup_log("pipeline")          # 建立 logs/pipeline_YYYYMMDD.log
  ops.log("階段1 完成, 通過16檔")     # 寫到 log + console(帶時間戳)
  ops.check_time(14, 30)             # <14:30 警告並 sys.exit(0)(可用 --force 跳過)
  ops.archive("pipeline", data)      # 歸檔報告+快照到 reports/YYYY-MM-DD/
  ops.record_run(...)                # 寫入 run_history SQLite
  ops.alert("pipeline 失敗", details) # 失敗時通知(目前落 log + 印出)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, time, json, sqlite3, shutil
from datetime import datetime
from core.db_helper import get_db_connection
from core.market_time import market_now

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass  # stdout reconfigure 非關鍵 (僅 Windows 終端編碼)
        pass

BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGDIR=os.path.join(BASE,"logs"); REPDIR=os.path.join(BASE,"reports")
DB=os.path.join(BASE,"data","run_history.db")
_logfh=None

def setup_log(name):
    """建立 logs/<name>_<日期>.log, 回傳 log 前綴"""
    global _logfh
    os.makedirs(LOGDIR, exist_ok=True)
    date=datetime.now().strftime("%Y%m%d")
    path=os.path.join(LOGDIR, f"{name}_{date}.log")
    _logfh=open(path,"a",encoding="utf-8")
    return f"[{name}]"

def log(msg, tag=""):
    """寫 log + 印 console(帶時間戳)"""
    ts=datetime.now().strftime("%H:%M:%S")
    line=f"[{ts}] {msg}"
    print(f"  {line}", flush=True)
    if _logfh:
        _logfh.write(line+"\n"); _logfh.flush()

def check_time(hour, minute, force_flag=False):
    """盤後檢查: 若台北時間早於 hour:minute 且未 force, 警告並退出。

    2026-10-18 修復(排程時區)：舊碼用 datetime.now()（機器本地時間）。本機是
    Europe/London，台北 14:35 是倫敦 07:35；舊碼會誤判「尚未盤後」而 exit 1，
    或反過來在倫敦 14:35（台北 21:35）才放行。盤後語義只認台北時間。
    """
    if force_flag: return True
    now = market_now()
    if now.hour < hour or (now.hour==hour and now.minute<minute):
        log(f"[WARN] 現在 {now.strftime('%H:%M')} (台北) 早於 {hour}:{minute:02d}(盤後), 資料可能未update。請稍後或加 --force。")
        sys.exit(1)  # 非零退出碼, 讓 cron/CI 正確偵測為「未執行」
    return True

def archive(name, report_text, extras=None):
    """歸檔報告+選配快照到 reports/YYYY-MM-DD/. 回傳檔案路徑"""
    date=datetime.now().strftime("%Y-%m-%d")
    d=os.path.join(REPDIR, date)
    os.makedirs(d, exist_ok=True)
    ts=datetime.now().strftime("%H%M%S")
    base=f"{name}_{ts}"
    txt=os.path.join(d, base+".md")
    with open(txt,"w",encoding="utf-8") as f: f.write(report_text+"\n")
    jsonp=None
    if extras:
        jsonp=os.path.join(d, base+"_data.json")
        with open(jsonp,"w",encoding="utf-8") as f:
            json.dump(extras, f, ensure_ascii=False, indent=1, default=str)
    log(f" 已歸檔: {txt}" + (f" + {jsonp}" if jsonp else ""))
    return txt, jsonp

def record_run(name, summary):
    """寫入 run_history.db: 日期/大盤狀態/候選數/TOP/耗時等"""
    try:
        os.makedirs(os.path.dirname(DB), exist_ok=True)
        con=get_db_connection(DB)
        con.execute("""CREATE TABLE IF NOT EXISTS run_history (
            date TEXT, time TEXT, name TEXT, regime TEXT, initial INT,
            stage1 INT, stage2 INT, final INT, duration_s REAL,
            top TEXT, note TEXT)""")
        con.execute("INSERT INTO run_history VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (datetime.now().strftime("%Y-%m-%d"), datetime.now().strftime("%H:%M"),
             name, summary.get('regime'), summary.get('initial'),
             summary.get('stage1'), summary.get('stage2'), summary.get('final'),
             summary.get('duration_s'), summary.get('top'), summary.get('note')))
        con.commit(); con.close()
    except Exception as e:
        log(f"[WARN] run_history 寫入失敗: {e}")

def list_runs(limit=10):
    """回傳最近幾次執行摘要(回溯用)"""
    try:
        con=get_db_connection(DB)
        rows=con.execute("SELECT date,time,name,regime,initial,stage1,final,duration_s,top FROM run_history ORDER BY rowid DESC LIMIT ?",(limit,)).fetchall()
        con.close(); return rows
    except Exception: return []

def alert(subject, details=""):
    """失敗告警: 目前寫 log + 明確印出(可擴充 Telegram/LINE webhook)"""
    msg=f"[警報] [{subject}] {details}"
    print(f"\n{msg}", flush=True)
    if _logfh:
        _logfh.write(msg+"\n"); _logfh.flush()
    # TODO: 之後可加 Telegram Bot / LINE Notify webhook

if __name__=="__main__":
    # 回溯執行歷史
    if len(sys.argv)>1 and sys.argv[1]=="history":
        print("最近執行歷史 (date time name regime init s1 final 耗時s TOP):")
        for r in list_runs(15):
            print("  ".join(str(x) for x in r))
    else:
        print("用法: python3 ops.py history  # 回溯執行歷史")

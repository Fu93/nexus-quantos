#!/usr/bin/env python3
"""
cron_runner.py — 直接執行台股/加密自動流並推送 LINE。
不走 LLM 包裝層，腳本自帶 notify_line 直推，最穩最快。

用法:
    python3 cron_runner.py crypto        # 加密合約自動流 (每日3次: 08:30/14:30/22:30)
    python3 cron_runner.py twse          # 台股深度整合總覽 (交易日 14:35)
    python3 cron_runner.py intraday      # 盤中進場區提醒 (交易日 09:55/12:25)
    python3 cron_runner.py paper         # 紙上交易日誌 (每日 01:00; 取代舊 Linux paper_v2_scheduler)
    python3 cron_runner.py weekly        # 加密前向驗證週報 (週五 18:00)
    python3 cron_runner.py --force twse  # 跳過時間檢查強制跑

日誌: logs/{name}_{YYYYMMDD}.log
退出碼: 0 = 成功(含無訊號), 非0 = 失敗
"""

import os as _os, sys as _sys
_PIPELINES_BOOT = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'pipelines')
if _os.path.isdir(_PIPELINES_BOOT) and _PIPELINES_BOOT not in _sys.path:
    _sys.path.insert(0, _PIPELINES_BOOT)
import os
import sys
import json
import shutil
import subprocess
import datetime
import traceback
from core.db_helper import get_db_connection
from core.market_time import market_now, market_today

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass  # stdout reconfigure 非關鍵 (僅 Windows 終端編碼)


PWD = os.path.dirname(os.path.abspath(__file__))
LOGDIR = os.path.join(PWD, "logs")
HEALTHDIR = os.path.join(PWD, "data", "health")
BACKUPDIR = os.path.join(PWD, "data", "backups")
os.makedirs(LOGDIR, exist_ok=True)

# 2026-09-29 心跳/doctor: 各任務兩次「成功」的最大容許間隔(小時, 含跨週末/假日寬限)。
# 超過 → doctor 列入「排程鏈 X 小時未成功」告警。對應 SCHEDULE.md 任務一覽表。
PERIOD_MAX_HOURS = {
    "crypto": 13,        # 3次/天(08:30/14:30/22:30), 最大間隔 8h + 假日寬限
    "twse": 96,          # 平日 → 跨長假 4天
    "premarket": 96,
    "intraday": 96,
    "paper": 48,         # 每日 01:00 → 跨週末
    "weekly": 192,       # 週五 → 8天
    # 2026-10-04: 選擇權日結算僅影響 derivatives_engine 的 flow/greeks 分析面，
    # 而該引擎另有指數現價與 TAIFEX 大額交易兩根獨立資料軸會降級運行，
    # 故給較寬的 5 天上限(跨長假仍不誤報)。
    "taifex_options_sync": 120,
}

# 每日備份的關鍵 DB/檔案（sqlite online backup API, 非檔案複製 — WAL 安全）
# 2026-10-03 校正: 原清單只有 3 個加密相關 DB，漏掉「不可重建」的台股訊號、
#   選股池歷史與兩份前瞻帳本 —— 這些遺失就真的沒有了，而行情快取可以重抓。
_BACKUP_DBS = [
    "crypto_signals.db",     # 加密訊號
    "circuit_breaker.db",    # 斷路器 PnL 與事件（回寫鏈的落地處）
    "market_data.db",        # 台股行情/法人/市場快照
    "signals.db",            # 台股訊號（決策卡落地處）
    "universe.db",           # 選股池歷史 — 存續者偏誤修正的唯一來源
    "crypto_sig_hist.db",    # 加密歷史訊號
]
_BACKUP_FILES = [
    "crypto_streak_state.json",
    "prediction_ledger.json",        # 前瞻預測帳本（含結算結果）— 不可重建
    "valuation_ledger.json",         # 估值帳本 — 不可重建
    "dynamic_factor_weights.json",   # 因子權重回饋（目前無讀者，但仍屬產出）
    "paper_v2_log.csv",              # 紙上交易 v2 帳本
    "paper_omni_ledger.json",       # Omni 閉環 Paper 帳戶 (現金/持倉/高水位) — 不可重建
]
# 大型但「可重建」的快取: institutional.db 約 157MB，可由 market_data_sync.py
#   重新抓取，但重抓成本高、歷史可能已下架，所以仍要備份 —— 只是不能每天，
#   否則 14 天輪替會吃掉約 2.2GB。改為僅在每週日備份（最多留 3 份 ≈ 470MB）。
_BACKUP_DBS_WEEKLY = ["institutional.db"]
_BACKUP_WEEKLY_WEEKDAY = 6   # Monday=0 … Sunday=6
_BACKUP_KEEP_DAYS = 14


def log(name, msg):
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    path = os.path.join(LOGDIR, f"{name}_{datetime.datetime.now():%Y%m%d}.log")
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _write_heartbeat(name, rc):
    """2026-09-29: 任務心跳 — data/health/heartbeat.json(原子覆寫, 供 doctor 讀)
    + run_log.jsonl(append-only 歷史)。失敗不外拋(心跳本身不得害死任務)。"""
    try:
        os.makedirs(HEALTHDIR, exist_ok=True)
        rec = {"task": name, "rc": int(rc), "ts": datetime.datetime.now().isoformat(timespec="seconds")}
        # 任務可能由不同排程器重疊結束；暫存檔必須按任務區隔，否則 A 的
        # os.replace 可能搬走 B 剛寫好的內容，造成錯誤的健康狀態。
        tmp = os.path.join(HEALTHDIR, f"heartbeat_{name}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(HEALTHDIR, f"heartbeat_{name}.json"))
        with open(os.path.join(HEALTHDIR, "run_log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _last_success_age_hours(name):
    """回傳該任務距最後一次成功的時數；無成功紀錄才回 None。

    heartbeat 檔保存的是「最近一次執行」，可能是失敗；真正的健康度必須往
    append-only run_log 找最近的 rc=0，否則短暫失敗會把先前成功誤判為從未成功。
    """
    p = os.path.join(HEALTHDIR, "run_log.jsonl")
    try:
        last_success = None
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                    if rec.get("task") == name and int(rec.get("rc", 1)) == 0:
                        last_success = datetime.datetime.fromisoformat(rec["ts"])
                except (TypeError, ValueError, json.JSONDecodeError, KeyError):
                    continue
        if last_success is None:
            return None
        return (datetime.datetime.now() - last_success).total_seconds() / 3600.0
    except Exception:
        return None


def _backup_plan(today=None):
    """回傳當日應備份的 (dbs, files)。

    大型可重建快取只在 _BACKUP_WEEKLY_WEEKDAY 納入。刻意抽成純函式：原本這段
    判斷埋在 cmd_backup 的 I/O 之中，無法在不動到真實 data/ 的前提下驗證。
    """
    today = today or market_today()
    dbs = list(_BACKUP_DBS)
    if today.weekday() == _BACKUP_WEEKLY_WEEKDAY:
        dbs += list(_BACKUP_DBS_WEEKLY)
    return dbs, list(_BACKUP_FILES)


def _backup_sqlite(src, dst):
    """用 sqlite online backup API 做一致性快照（WAL 安全，非檔案複製）。

    檔案不存在回 False；成功回 True。連線一律在 finally 關閉 —— 2026-09-29 曾因
    只在成功路徑關閉，導致 backup() 丟例外的當天洩漏兩個連線（每日 01:00 排程，
    長期累積會把檔案句柄吃光）。
    """
    if not os.path.exists(src):
        return False
    scon = dcon = None
    try:
        scon = get_db_connection(src, readonly=True)
        dcon = get_db_connection(dst, wal_mode=False)
        scon.backup(dcon)
        return True
    finally:
        for con in (dcon, scon):
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass


def _rotate_backups(backupdir=None, keep_days=None, today=None):
    """刪除超過保留期的日期目錄，回傳被刪除的目錄名單。非日期命名的目錄不動。"""
    backupdir = backupdir or BACKUPDIR
    keep_days = _BACKUP_KEEP_DAYS if keep_days is None else keep_days
    today = today or market_today()
    cutoff = today - datetime.timedelta(days=keep_days)
    removed = []
    if not os.path.isdir(backupdir):
        return removed
    for d in os.listdir(backupdir):
        try:
            if datetime.date.fromisoformat(d) < cutoff:
                def _force_rm(func, path, exc):
                    import stat
                    try:
                        os.chmod(path, stat.S_IWRITE)
                        func(path)
                    except Exception:
                        pass
                shutil.rmtree(os.path.join(backupdir, d), onexc=_force_rm)
                removed.append(d)
        except ValueError:
            continue   # 非日期命名的目錄不動
    return removed


def cmd_backup():
    """2026-09-29: 每日離峰備份 — sqlite online backup API(WAL 安全, 非檔案複製)
    + 關鍵 JSON/紙上交易 CSV。保留 _BACKUP_KEEP_DAYS 天。掛在 paper 任務(01:00)前置。
    2026-10-03: 備份清單改由 _backup_plan() 決定（含不可重建的帳本；大型快取僅週日）。"""
    from core.paths import STRATEGY_DB_PATH

    made = []
    failed = []
    try:
        dbs, files = _backup_plan()
        day = market_today().isoformat()
        dest = os.path.join(BACKUPDIR, day)
        os.makedirs(dest, exist_ok=True)
        for dbn in dbs:
            try:
                if _backup_sqlite(os.path.join(PWD, "data", dbn),
                                  os.path.join(dest, dbn)):
                    made.append(dbn)
            except Exception as e:
                failed.append(f"{dbn}: {e}")
                log("backup", f"[警告] {dbn} 備份失敗: {e}")
        # 補齊核心策略庫 strategy.db（支援 QUANTOS_STRATEGY_DB_PATH 持久磁碟區）
        try:
            if _backup_sqlite(str(STRATEGY_DB_PATH),
                              os.path.join(dest, "strategy.db")):
                made.append("strategy.db")
        except Exception as e:
            failed.append(f"strategy.db: {e}")
            log("backup", f"[警告] strategy.db 備份失敗: {e}")
        for fn in files:
            src = os.path.join(PWD, "data", fn)
            if os.path.exists(src):
                shutil.copy2(src, os.path.join(dest, fn)); made.append(fn)
        plogs = os.path.join(PWD, "data", "paper_logs")
        if os.path.isdir(plogs):
            dpl = os.path.join(dest, "paper_logs")
            shutil.copytree(plogs, dpl, dirs_exist_ok=True)
            made.append("paper_logs/")
        removed = _rotate_backups()
        if removed:
            log("backup", f"輪替刪除: {removed}")
        if failed:
            log("backup", f"[FAIL] 備份部分失敗 ({len(failed)}): {failed} | 成功: {made}")
            return 1
        log("backup", f"完成: {made} → {dest}")
        return 0
    except Exception:
        log("backup", f"例外: {traceback.format_exc()[-300:]}")
        return 1


def cmd_doctor():
    """2026-09-29: 排程鏈健檢 — 掛在每日 crypto 任務尾端(不新增排程), 亦可手動跑。
    ① 各任務距上次成功是否超過 PERIOD_MAX_HOURS; ② 關鍵 DB quick_check。
    有異常時經 LINE 推送(失敗靜默, 不影響主任務 rc)。"""
    from core.db_helper import db_session
    from core.paths import STRATEGY_DB_PATH

    issues = []
    for name, max_h in PERIOD_MAX_HOURS.items():
        age = _last_success_age_hours(name)
        if age is None:
            issues.append(f"  {name}: 無成功記錄或最近一次未成功")
        elif age > max_h:
            issues.append(f"  {name}: {age:.0f} 小時未成功 (上限 {max_h}h)")
    # 關鍵 DB 完整性快檢（含 QUANTOS_STRATEGY_DB_PATH）
    db_checks = [(dbn, os.path.join(PWD, "data", dbn)) for dbn in _BACKUP_DBS]
    db_checks.append(("strategy.db", str(STRATEGY_DB_PATH)))
    for dbn, p in db_checks:
        if not os.path.exists(p):
            continue
        try:
            with db_session(p, readonly=True) as con:
                r = con.execute("PRAGMA quick_check").fetchone()
            if not r or r[0] != "ok":
                issues.append(f"  {dbn}: quick_check={r and r[0]}")
        except Exception as e:
            issues.append(f"  {dbn}: quick_check 例外 {e}")
    if issues:
        msg = "[排程健檢] 發現異常:\n" + "\n".join(issues)
    else:
        msg = "[排程健檢] 全部正常 [OK]"
    log("doctor", msg.replace("\n", " | "))
    try:
        import crypto_futures as _cf
        _cf.notify_line(msg)
    except Exception:
        pass
    return 1 if issues else 0


def run_crypto(force=False):
    rc = run_target("crypto", ["pipelines/crypto_futures.py", "--push", "--deep", "--top", "5"])
    try:
        from core.empirical_tracker import EmpiricalTracker
        settle_res = EmpiricalTracker().auto_settle_ledger(persist=True)
        log("crypto", f"預測帳本自動結案: 新增結算 {settle_res['newly_settled']} 筆 (累計結算 {settle_res['total_settled']}/{settle_res['total_records']} 筆)")
    except Exception as e:
        log("crypto", f"預測帳本自動結案異常: {e}")
    # 2026-09-29: 健檢掛在每日 crypto 尾端(不新增排程); 只在早場跑以免一日三擾
    if market_now().hour < 10:
        try:
            cmd_doctor()
        except Exception:
            pass
    return rc


def run_intraday(force=False):
    """盤中進場區提醒 — 在 09:55 / 12:25 由排程器呼叫。"""
    cmd = ["pipelines/intraday_alert.py"]
    if force:
        cmd.append("--force")
    return run_target("intraday", cmd)


def run_twse(force=False):
    # 2026-10-18 新增(Phase 1): 每日資料鏈固定順序
    #   日曆 → 官方 Bulk 同步 → 新鮮度/覆蓋率驗證 → dashboard/scan。
    #   過去 run_twse 只跑 dashboard.py，行情/法人/估值/營收/EPS/TAIFEX 靠其他入口
    #   或 auto_sync 才會動；且 sync_log 容易把「有寫」誤當「新鮮」。
    #   鏈本身會逐 domain 回報 latest/expected/coverage/source/last_sync/error，
    #   任何來源失敗或缺憑證都會留在 data/daily_chain_report.json，不以舊值冒充成功。
    chain_report = None
    try:
        from core.daily_data_chain import run_daily_chain, format_report
        chain_report = run_daily_chain(log_fn=lambda msg: log("twse", msg))
        log("twse", "資料鏈摘要: " + format_report(chain_report).replace("\n", " | "))
    except Exception as e:
        log("twse", f"[警告] 每日資料鏈異常: {e}")

    cmd = ["pipelines/dashboard.py", "--top", "3", "--push"]
    if force:
        cmd.append("--force")
    rc = run_target("twse", cmd)
    try:
        from core.empirical_tracker import EmpiricalTracker
        settle_res = EmpiricalTracker().auto_settle_ledger(persist=True)
        log("twse", f"預測帳本自動結案: 新增結算 {settle_res['newly_settled']} 筆 (累計結算 {settle_res['total_settled']}/{settle_res['total_records']} 筆)")
    except Exception as e:
        log("twse", f"預測帳本自動結案異常: {e}")
    # 台股紙上交易出場結算：補 T+1 進場價並模擬停利/停損/時間出場
    try:
        from taiwan_strategy.live.paper_trading import update_paper_trade_exits
        n_ex = update_paper_trade_exits()
        if n_ex:
            log("twse", f"台股紙上交易出場結算: {n_ex} 筆更新")
    except Exception as e:
        log("twse", f"台股紙上交易出場結算異常: {e}")

    # 2026-09-30 新增: 重建投資組合帳務帳本 (閉環關鍵)
    #   為何需要: portfolio_accounting.reconstruct_portfolio_ledger() 是
    #   portfolio_equity 表**唯一的寫入端**, 但從未被任何排程呼叫。
    #   實測該表 0 筆 —— 導致:
    #     1. 總權益 / 現金 / 曝險無從得知
    #     2. calc_portfolio_var / calc_cvar / check_sector_concentration 等
    #        需要部位市值的風控函式無法接線 (它們本體已完整實作)
    #     3. trade_records 的 quantity/position_value/risk_budget 一直是 NULL
    #
    #   放在出場結算之後: 此時 trade_records 已有今日平倉, 帳本才正確。
    #   純本地運算 (讀 trade_records + price_cache), 無網路請求。
    try:
        from taiwan_strategy.risk.portfolio_accounting import (
            reconstruct_portfolio_ledger)
        _led = reconstruct_portfolio_ledger(initial_capital=1_000_000)
        if _led.get("status") == "success" and _led.get("total_records"):
            log("twse", f"投資組合帳本重建: {_led['total_records']} 筆交易 / "
                        f"{_led['days_processed']} 個交易日, 總權益 "
                        f"{_led['final_equity']:,.0f}, 最大回撤 "
                        f"{_led['max_drawdown']:.2f}%")
        elif _led.get("status") == "success":
            log("twse", "投資組合帳本重建: 無交易紀錄")
        else:
            log("twse", f"投資組合帳本重建異常: {_led.get('message', _led)}")
    except Exception as e:
        log("twse", f"投資組合帳本重建失敗: {e}")

    # 2026-10-14 新增: 全模組六維情報大腦與機構級再平衡拆單閉環作戰
    try:
        from core.omni_master_orchestrator import OmniMasterOrchestrator
        omni_res = OmniMasterOrchestrator(
            simulation=True,
            ledger_path=os.path.join(PWD, "data", "paper_omni_ledger.json"),
        ).run_cycle()
        log("twse", f"全維情報大腦閉環: 標的 {omni_res.get('total_candidates')} 檔, "
                    f"通過 {omni_res.get('approved_signals')} 檔, "
                    f"執行狀態 {omni_res.get('execution_status')}")
    except Exception as e:
        log("twse", f"全維情報大腦閉環異常: {e}")

    # 只有「硬失敗」(來源失敗/缺資料/覆蓋不足) 才讓排程心跳轉紅；
    # `stale` 已在 report 與 log 誠實列出，但官方月營收/EPS 落後 expected 時
    # 不應讓 dashboard 的成功被掩蓋，也不應把整個排程誤判成 crash。
    if chain_report and chain_report.get("summary", {}).get("error"):
        log("twse", "[警告] 資料鏈有硬失敗 domain: "
                    + ", ".join(chain_report["summary"].get("hard_error_domains", [])))
        return rc or 1
    return rc



def run_target(name, cmd):
    log(name, "cron_runner 啟動")
    full_cmd = [sys.executable] + cmd
    log(name, "命令: " + " ".join(full_cmd))
    # 2026-09-27 強化: 子行程強制 UTF-8 輸出(Windows pipe 預設跟隨 locale cp950,
    # 子腳本若未 reconfigure stdout 會把亂碼寫進 logs/), 並繼承環境變數(SETTLE_PROFILE 等)
    child_env = dict(os.environ)
    child_env.setdefault("PYTHONIOENCODING", "utf-8")
    child_env.setdefault("PYTHONUTF8", "1")
    rc = 1
    try:
        proc = subprocess.run(
            full_cmd, cwd=PWD, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=1800,
            env=child_env
        )

        # 輸出寫入日誌
        if proc.stdout:
            log(name, proc.stdout[-3000:])
        if proc.stderr:
            log(name, "[stderr] " + proc.stderr[-2000:])
        if proc.returncode == 0:
            log(name, "執行成功 (exit 0)")
            rc = 0
        else:
            log(name, f"執行失敗 (exit {proc.returncode})")
            rc = proc.returncode
    except subprocess.TimeoutExpired:
        log(name, "執行逾時 (>1800s)")
        rc = 124
    except Exception as e:
        log(name, "例外: " + traceback.format_exc())
        rc = 1
    finally:
        _write_heartbeat(name, rc)   # 2026-09-29: 成功/失敗都記, doctor 據此判停擺
    return rc


def run_premarket(force=False):
    """盤前情報與開盤預測晨報 — 在 08:30 由排程器呼叫。"""
    cmd = ["pipelines/pre_market.py", "--push"]
    return run_target("premarket", cmd)


def run_paper(force=False):
    """紙上交易日誌 (每日) — 取代舊 Linux 環境的 paper_v2_scheduler 定時鏈。
    讀 crypto_signals.db 近 N 天訊號 → paper_logger 模擬追蹤 → data/paper_logs/ 當日CSV。
    做空被凍結(ENABLE_SHORT_ALPHA=False)時掃描 0 筆 short 訊號屬正常, 仍需正常寫 header/exit 0。"""
    try:
        cmd_backup()   # 2026-09-29: 每日 01:00 離峰前置備份(online backup, 保留14天)
    except Exception:
        pass
    # 2026-09-29 修復(debug-deep8): lookback 3→7 — 持有中單靠下次 run 重掃補結算,
    #   窗口只有 3 天時, 跨 ≥3 天停機(連假+週末+關機)的「持有中」單會滑出窗口,
    #   永久卡死、靜默退出統計; 訊號結算窗口最長 7 天, lookback=7 恰好覆蓋全部在場單。
    cmd = ["pipelines/paper_trade_daily.py", "--date", market_today().strftime("%Y-%m-%d"), "--lookback", "7"]
    return run_target("paper", cmd)


def run_weekly(force=False):
    """加密前向驗證週報 — 週五 18:00 由排程器呼叫 (統計+逐筆結算+LINE)。"""
    return run_target("weekly", ["pipelines/crypto_weekly_validate.py"])


def run_taifex_options_sync(force=False):
    """同步 TAIFEX 選擇權每日結算與庫存至 data/institutional.db (taifex_options_daily)。
    資料來源為 TAIFEX 公開報表網頁，零 API Key、原始結算數。
    適合安排在交易日收盤後或每日固定時間執行；本任務僅寫入資料，不推送 LINE。
    """
    try:
        import core.taifex_options_sync  # noqa: F401  — 預先載入, 失敗即誠實回報 rc=1
    except Exception as e:
        log("taifex_options_sync", f"[錯誤] 無法載入 core.taifex_options_sync: {e}")
        _write_heartbeat("taifex_options_sync", 1)
        return 1

    log("taifex_options_sync", "開始同步 TAIFEX 選擇權日結算資料")
    try:
        rc = _run_taifex_options_sync()
    except Exception as e:
        log("taifex_options_sync", f"[異常] 同步失敗: {e}")
        rc = 1

    # 本任務在同行程內直接呼叫 core 模組(不經 run_target 的子行程)，
    # 因此心跳必須自己寫 —— 少了這行 doctor 會把它當成「從未成功」而漏報停擺。
    _write_heartbeat("taifex_options_sync", rc)
    return rc


def _run_taifex_options_sync() -> int:
    """實際執行同步，回傳 0(成功) / 1(異常)。異常不外拋，交由 cron_runner 寫心跳。"""
    from core import taifex_options_sync as _tos
    try:
        n = _tos.fetch_and_store_taifex_options()
    except Exception as e:
        log("taifex_options_sync", f"[錯誤] fetch_and_store_taifex_options 拋出例外: {e}")
        return 1

    if n > 0:
        log("taifex_options_sync", f"成功寫入 {n} 列 TAIFEX 選擇權日結算資料")
        return 0
    else:
        log("taifex_options_sync", "本次無新可寫入資料 (頁面無 TXO 或解析不出)")
        return 0


TARGETS = {
    "crypto": run_crypto,
    "twse": run_twse,
    "intraday": run_intraday,
    "premarket": run_premarket,
    "paper": run_paper,
    "weekly": run_weekly,
    "taifex_options_sync": run_taifex_options_sync,   # 2026-10-04: 選擇權日結算同步任務(資料庫僅寫,不推送)
    "doctor": lambda force=False: cmd_doctor(),   # 2026-09-29: 手動健檢
    "backup": lambda force=False: cmd_backup(),   # 2026-09-29: 手動備份
}


def main(argv):
    force = "--force" in argv
    args = [a for a in argv if not a.startswith("--")]
    if len(args) < 1 or args[0] not in TARGETS:
        print(__doc__)
        return 2
    fn = TARGETS[args[0]]
    if fn:
        return fn(force)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

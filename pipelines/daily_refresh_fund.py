#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / daily_refresh_fund.py
每日自動補抓財務資料 (ROE / Piotroski F-Score)
================================================================
策略:
  1. 用 yfinance 補「缺失的標的」(免費無限流)
  2. 對 yfinance 拿不到的上櫃小股, 用 FinMind 補(需 token; 遇額度 402 自動停)
  3. 全部合併模式(不覆寫既有歷史)

掃描範圍:
  - 預設: data/universe_100.json + QUANTOS_EXTRA_UNIVERSE_CODES (快速每日 scope)
  - --full: data/name_map.json 全市場 tracked universe (目前 1,997 檔)
  - --codes: 自訂清單 (優先於 --full)

誠實原則:
  本腳本不再把 universe_100 補齊說成「資料庫完整」。每次執行都會用
  core.fundamental_coverage 重新計算全市場覆蓋，寫入
  data/fundamentals_status.json；沒有 yfinance/uv 或 FinMind token 時，
  明確輸出 [PARTIAL] 與原因，不會假裝完成。

用法: python3 daily_refresh_fund.py [--codes a,b,c] [--full] [--finmind-only] [--workers 4]
      [--mops-limit N]  # 啟用官方 MOPS 財報補抓，每日最多 N 檔普通股
      [--public-limit N] # 啟用免 token FinMind 公開端點，每日最多 N 檔普通股
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import datetime
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from importlib.util import find_spec

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

ROE_PATH = os.path.join(BASE, "data", "roe_monthly.json")
FS_PATH = os.path.join(BASE, "data", "piotroski_monthly.json")

from core.fundamental_coverage import (  # noqa: E402
    compute_and_write_status,
    format_status,
    select_codes,
    source_capabilities,
)

_YF_MODULE = find_spec("yfinance") is not None
_UV = shutil.which("uv")


def _load_json(p):
    """2026-09-29 修復(debug-deep7): 舊版直接 json.load — 一次行程中斷造成截斷 JSON 後,
    每日財務補抓永久 JSONDecodeError(無自癒路徑)。改: 讀失敗把壞檔隔離為 .corrupt 後回 {},
    讓本輪視為全缺重建。"""
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        try:
            os.replace(p, p + ".corrupt")
            print(f"[警告] {os.path.basename(p)} 損毀({e}), 已隔離為 .corrupt, 本輪重建")
        except OSError:
            print(f"[警告] {os.path.basename(p)} 損毀且無法隔離: {e}")
        return {}


def _dump_json(obj, p):
    """2026-09-29 修復(debug-deep7): open(p,'w') 先截斷再寫 — dump 途中被殺/斷電會落下
    截斷 JSON 毒化 ROE/F-Score 資料庫。改暫存檔 + os.replace 原子置換(比照 cron_runner 心跳)。"""
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _merge_quarters(old, new):
    """2026-09-29 修復(debug-deep7): 舊碼 roe_db[code]=rl 整批取代 — yfinance 只回近 4-5 季,
    檔案一旦走過 yf 路徑, FinMind 抓的數年歷史就被永久截短(不可逆, 無備份)。
    改逐季合併: 既有季保留(不被短歷史覆寫), 只補缺漏季。"""
    if not old:
        return list(new)
    m = {str(k): v for k, v in old}
    for k, v in new:
        if str(k) not in m:
            m[str(k)] = v
    return sorted(m.items())


def _yf_fetch(code):
    from core.mops_fundamentals import is_stock_code
    if not is_stock_code(code) or os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        return None
    try:
        from core.board_registry import guess_board
        board = guess_board(code)
    except Exception:
        board = ".TW"
    ticker = f"{code}{board}"
    script = [
        "import yfinance as yf, json",
        "import sys",
        "t = yf.Ticker(sys.argv[1])",
        "d = {}",
        "for name, attr in [('inc','quarterly_income_stmt'),('bal','quarterly_balance_sheet'),('cf','quarterly_cashflow')]:",
        "    try:",
        "        df = getattr(t, attr)",
        "        if df is None or len(df)==0: d[name] = {}; continue",
        "        out = {}",
        "        for idx in df.index:",
        "            field = str(idx)",
        "            out[field] = {}",
        "            for k, v in df.loc[idx].items():",
        "                key = str(k.date()) if hasattr(k,'date') else str(k)",
        "                try:",
        "                    val = (None if (v!=v) else float(v))",
        "                except (TypeError, ValueError):",
        "                    val = None",
        "                out[field][key] = val",
        "        d[name] = out",
        "    except Exception as e:",
        "        d[name] = {'err': str(e)}",
        "print(json.dumps(d, default=str))",
    ]
    if _YF_MODULE:
        cmd = [sys.executable, "-c", "\n".join(script)]
    elif _UV:
        cmd = [_UV, "run", "--with", "yfinance", "python", "-c", "\n".join(script)]
    else:
        return None
    cmd.append(ticker)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            return None
        d = json.loads(r.stdout.strip().split("\n")[-1])
        inc = d.get("inc", {})
        bal = d.get("bal", {})
        cf = d.get("cf", {})
        # yfinance 回傳 inc 是 {field: {date: value}}；只接受真的有淨利的標的。
        if not inc or not inc.get("Net Income"):
            return None
        return {"inc": inc, "bal": bal, "cf": cf}
    except Exception:
        return None


def _avail(ym):
    from core.quarterly_quality import filing_month, period
    key = period(ym)
    if key is None:
        raise ValueError("財報日期必須是季末")
    return filing_month(*key)


def _compute(fin):
    """Yahoo supplies quarterly flows. Never award a nine-item score on seven checks."""
    from core.quarterly_quality import metrics, period, series

    def lookup(table, field):
        data = fin.get(table)
        cols = data.get(field) if isinstance(data, dict) else None
        return cols if isinstance(cols, dict) else {}

    quarters = []
    for day in lookup("inc", "Net Income"):
        key = period(day)
        if key is None:
            continue
        quarters.append({
            "year": key[0], "season": key[1],
            "income": {
                "parent_profit": lookup("inc", "Net Income").get(day),
                "net_income": lookup("inc", "Net Income Including Noncontrolling Interests").get(day),
                "revenue": lookup("inc", "Total Revenue").get(day),
                "gross_profit": lookup("inc", "Gross Profit").get(day),
            },
            "balance": {
                "equity_basis": "parent", "equity": lookup("bal", "Stockholders Equity").get(day),
                "assets": lookup("bal", "Total Assets").get(day),
                "current_assets": lookup("bal", "Current Assets").get(day),
                "current_liabilities": lookup("bal", "Current Liabilities").get(day),
                # Long Term Debt may include bonds. Share counts differ from book capital.
                "long_term_borrowings": lookup("bal", "Long Term Borrowings").get(day),
                "shares": lookup("bal", "Common Stock").get(day),
            },
            "cashflow": {"operating_cash_flow": lookup("cf", "Operating Cash Flow").get(day)},
        })
    return series(metrics(quarters))


def _arg_value(args, name):
    if name in args:
        i = args.index(name)
        if i + 1 < len(args) and not args[i + 1].startswith("-"):
            return args[i + 1]
    return None


def _int_arg(args, name, default):
    try:
        return max(1, int(_arg_value(args, name) or default))
    except (TypeError, ValueError):
        return default


def _nonneg_int_arg(args, name, default=0):
    try:
        return max(0, int(_arg_value(args, name) or default))
    except (TypeError, ValueError):
        return default


def _fetch_yf_codes(codes, workers, roe_db, fs_db):
    """回傳 (attempted, fetched, failed_codes)。"""
    if not codes:
        return 0, 0, []
    fetched = 0
    failed = []
    workers = max(1, min(int(workers), 8))

    def _one(code):
        fin = _yf_fetch(code)
        if not fin:
            return code, None, None
        return code, *_compute(fin)

    if workers == 1:
        iterator = (_one(c) for c in codes)
    else:
        executor = ThreadPoolExecutor(max_workers=workers)
        futures = [executor.submit(_one, c) for c in codes]
        iterator = (f.result() for f in as_completed(futures))

    try:
        for i, (code, rl, fl) in enumerate(iterator, 1):
            if rl:
                roe_db[code] = _merge_quarters(roe_db.get(code), rl)
            if fl:
                fs_db[code] = _merge_quarters(fs_db.get(code), fl)
            if rl or fl:
                fetched += 1
            else:
                failed.append(code)
            if i % 50 == 0 or i == len(codes):
                print(f"  yfinance 進度 {i}/{len(codes)} | 成功 {fetched} | 失敗 {len(failed)}")
    finally:
        if workers > 1:
            executor.shutdown(wait=True)
    return len(codes), fetched, failed


def main():
    args = sys.argv[1:]
    finmind_only = "--finmind-only" in args
    full = "--full" in args
    codes_arg = _arg_value(args, "--codes")
    custom = [c.strip() for c in codes_arg.split(",") if c.strip()] if codes_arg else None
    scope = "custom" if custom else ("full" if full else "universe_100")
    codes = select_codes(full=full, codes=custom)
    mops_limit = _nonneg_int_arg(args, "--mops-limit", 0)
    public_limit = _nonneg_int_arg(args, "--public-limit", 0)

    roe_db = _load_json(ROE_PATH)
    fs_db = _load_json(FS_PATH)
    initial_both = len([c for c in codes if c in roe_db and c in fs_db])
    todo = [c for c in codes if c not in roe_db or c not in fs_db]
    caps = source_capabilities()

    print(f"每日財務補抓 | scope={scope} | 掃描 {len(codes)} 檔 | 需補 {len(todo)} 檔")
    if not todo:
        status = compute_and_write_status(run_scope=scope, scope_codes=codes,
                                          scanned=len(codes), attempted=0,
                                          fetched=0, sources=caps)
        print(format_status(status))
        return 0

    if (not caps["yfinance"] and not caps["finmind_token"]
            and mops_limit <= 0 and public_limit <= 0):
        status = compute_and_write_status(run_scope=scope, scope_codes=codes,
                                          scanned=len(codes), attempted=0,
                                          fetched=0, sources=caps)
        print("[PARTIAL] 本機無 yfinance/uv 或 FINMIND_TOKEN；"
              "官方 MOPS 需以 --mops-limit N 啟用")
        print(format_status(status))
        return 0

    attempted = 0
    fetched = 0
    fm_todo = list(todo)
    workers = _int_arg(args, "--workers", 4 if full else 1)

    if not finmind_only and caps["yfinance"]:
        print(f"第一段: yfinance 補 {len(todo)} 檔 (workers={workers})...")
        n, got, failed = _fetch_yf_codes(todo, workers, roe_db, fs_db)
        attempted += n
        fetched += got
        if got:
            _dump_json(roe_db, ROE_PATH)
            _dump_json(fs_db, FS_PATH)
        # 有 ROE 但缺 F-Score 的代碼仍要交給 FinMind；不能只看「完全失敗」清單。
        fm_todo = [c for c in todo if c not in roe_db or c not in fs_db]
        print(f"[{'OK' if got else 'PARTIAL'}] yfinance 完成: 成功 {got}/{n} 檔")
    elif finmind_only:
        print("第一段: --finmind-only，跳過 yfinance")

    if fm_todo and caps["finmind_token"]:
        print(f"第二段: FinMind 補 {len(fm_todo)} 檔 (需 token)...")
        try:
            import fetch_roe_finmind
            import fetch_piotroski
            fetch_roe_finmind.main(["--codes", ",".join(fm_todo), "--out", ROE_PATH])
            fetch_piotroski.main(["--codes", ",".join(fm_todo), "--out", FS_PATH])
            roe_db = _load_json(ROE_PATH)
            fs_db = _load_json(FS_PATH)
            remain = [c for c in fm_todo if c not in roe_db or c not in fs_db]
            attempted += len(fm_todo)
            fm_todo = remain
            print(f"  FinMind 補完: 剩餘缺 {len(remain)} 檔")
        except Exception as e:
            print(f"  [警告] FinMind 補抓失敗: {e}")
    elif fm_todo:
        print(f"第二段: {len(fm_todo)} 檔需 FinMind，但 FINMIND_TOKEN 未設定 → 保留為缺失")

    # 第三段: 官方 MOPS 財報 (免 token)。只處理 4 位數普通股；ETF/權證
    # 沒有這三張財報，不能拿來假裝覆蓋。每日上限由 --mops-limit 控制。
    if mops_limit > 0 and caps.get("mops", True) and fm_todo:
        from core.mops_fundamentals import backfill as mops_backfill, is_stock_code
        # Prefer symbols missing both series so a daily run makes real coverage
        # progress instead of retrying ROE-only financials that cannot produce
        # the balance-sheet inputs for an F-Score.
        candidates = [c for c in fm_todo if is_stock_code(c)]
        candidates.sort(key=lambda c: (c in roe_db) + (c in fs_db))
        mops_codes = candidates[:mops_limit]
        if mops_codes:
            print(f"第三段: MOPS 官方財報補 {len(mops_codes)} 檔 (免 token)...")
            try:
                stats = mops_backfill(
                    mops_codes,
                    years=[datetime.datetime.now().year - 1, datetime.datetime.now().year],
                    sleep=0.25,
                )
                roe_db = _load_json(ROE_PATH)
                fs_db = _load_json(FS_PATH)
                attempted += len(mops_codes)
                fm_todo = [c for c in fm_todo if c not in roe_db or c not in fs_db]
                print(f"  MOPS 完成: codes={stats['codes_with_data']} "
                      f"roe_added={stats['roe_added']} fscore_added={stats['fscore_added']} "
                      f"failed={len(stats['failed'])}")
            except Exception as e:
                print(f"  [警告] MOPS 補抓失敗: {e}")
        else:
            print("第三段: MOPS 無可處理的普通股代碼 (ETF/權證已跳過)")

    # 第四段: 免 token 的 FinMind 公開端點。它是現有 108 檔的同一來源，
    # 逐季合併、不覆寫既有值；每日上限由 --public-limit 控制。
    if public_limit > 0 and fm_todo:
        from core.fundamentals_backfill import bulk_backfill as public_backfill, select_todo as public_todo
        public_codes = public_todo(codes=fm_todo)[:public_limit]
        if public_codes:
            print(f"第四段: FinMind 公開端點補 {len(public_codes)} 檔 (免 token)...")
            try:
                stats = public_backfill(public_codes, workers=2, pause=0.5)
                roe_db = _load_json(ROE_PATH)
                fs_db = _load_json(FS_PATH)
                attempted += len(public_codes)
                fm_todo = [c for c in fm_todo if c not in roe_db or c not in fs_db]
                print(f"  FinMind 公開端點完成: ok={stats['with_data']} "
                      f"partial={stats['partial']} no_data={stats['no_data']} "
                      f"errors={stats['errors']}")
            except Exception as e:
                print(f"  [警告] FinMind 公開端點補抓失敗: {e}")

    after_both = len([c for c in codes if c in roe_db and c in fs_db])
    status = compute_and_write_status(
        run_scope=scope,
        scope_codes=codes,
        scanned=len(codes),
        attempted=attempted,
        fetched=max(0, after_both - initial_both),
        sources=caps,
    )
    print(format_status(status))
    return 0


if __name__ == "__main__":
    sys.exit(main())

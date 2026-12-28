#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / fetch_piotroski.py
Piotroski F-Score 抓取與計算 (外部研究 策略B)
================================================================
9 項會計品質打分(0-9), 升級 ROE 防禦過濾, 避開「ROE被借貸/增發灌水」。
資料: FinMind (損益 FinancialStatements + 資產負債 BalanceSheet + 現金流 CashFlows)
以法定申報期限近似可用日期，比較相鄰兩季

9 項:
  1 正ROA(淨利>0) 2 正OCF(營運現金流>0) 3 ROA改善 4 OCF>淨利(應計品質)
  5 降槓桿(長期借款降) 6 流動性升(流動比升) 7 不增發(股本未增) 8 毛利改善 9 資產周轉升

輸出: data/piotroski_monthly.json {code: [(ym, fscore), ...]}
用法: python3 fetch_piotroski.py [--codes a,b,c] [--out path]
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json
import os
from pathlib import Path
import sys
import time
import urllib.request

from core import fundamentals_backfill as provider
from core.mops_fundamentals import is_stock_code, merge_quality_file
from core.quarterly_quality import cache_rows, from_finmind, metrics, series


def _offline():
    return os.getenv("QUANTOS_FROZEN_DEMO") == "1" or os.getenv("QUANTOS_OFFLINE") == "1"


def _token():
    return "" if _offline() else provider._token()


def _finmind(ds, code, start="2018-01-01", retries=2):
    if _offline():
        return []
    try:
        return provider._finmind(ds, code, start, timeout=25, retries=retries)
    except (ValueError, OSError, RuntimeError):
        return []


def get_fscore(code, use_cache=True, *, cache_path=None):
    """僅在九項財報輸入齊備時給分，缺資料保留空值。"""
    code = str(code).strip().upper()
    if code.endswith((".TW", ".TWO")):
        code = code.split(".")[0] if code.count(".") == 1 else ""
    if not is_stock_code(code):
        return []
    if cache_path is None:
        cache_path = Path(__file__).resolve().parents[1] / "data" / "piotroski_monthly.json"
    if use_cache:
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                db = json.load(f)
            if not isinstance(db, dict):
                return []
            if code in db:
                return cache_rows(db[code], fscore=True)
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            return []

    if _offline():
        return []
    fin = _finmind("TaiwanStockFinancialStatements", code)
    bal = _finmind("TaiwanStockBalanceSheet", code)
    cf = _finmind("TaiwanStockCashFlowsStatement", code)
    return series(metrics(from_finmind(fin, bal, cf, code=code)))[1]


def main(args=None):
    if args is None:
        args = sys.argv[1:]
    try:
        pool = json.load(open("data/universe_100.json"))
        codes = [s["code"] for s in pool]
    except (json.JSONDecodeError, ValueError, OSError, KeyError): codes = ["2330"]
    if "--codes" in args: codes = [c.strip() for c in args[args.index("--codes")+1].split(",") if c]
    out_path = "data/piotroski_monthly.json"
    if "--out" in args: out_path = args[args.index("--out")+1]
    print(f"Piotroski F-Score 抓取 | {len(codes)} 檔")
    if not _token():
        print("無 TOKEN 或離線模式")
        return
    all_fs = {}
    ok=0
    for code in codes:
        try:
            s = get_fscore(code, use_cache=False)
            if s: all_fs[code]=s; ok+=1; print(f"  {code}: {len(s)}季 (最新{max(s)})")
            else: print(f"  {code}: 無資料")
        except Exception as e: print(f"  {code} 失敗 {type(e).__name__}")
        time.sleep(0.9)
    added = merge_quality_file(out_path, all_fs)
    print(f"[OK] {ok} 檔取得季度財務指標，新增 {added} 筆至 {out_path}")


if __name__ == "__main__":
    main()

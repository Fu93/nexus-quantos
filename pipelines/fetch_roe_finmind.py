#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / fetch_roe_finmind.py
從 FinMind 抓取季度 ROE (Phase 1 資料預備 — FinMind 免費版)
================================================================
量化規範框架:
  - 用 FinMind TaiwanStockFinancialStatements (免費, 需 token)
  - 優先用歸屬母公司業主淨利與平均母公司權益
  - 總權益只可搭配合併淨利。兩季權益須採用相同口徑
  - 依申報期限近似可用日期，輸出單季年化 ROE

用法: python3 fetch_roe_finmind.py [--codes 2330,2454,..] [--out data/roe_monthly.json]
token: 讀 ~/.config/finmind/env
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json
import os
import sys
import time

from core import fundamentals_backfill as provider
from core.mops_fundamentals import is_stock_code, merge_quality_file
from core.quarterly_quality import filing_month, from_finmind, metrics, period, series


def _offline():
    return os.getenv("QUANTOS_FROZEN_DEMO") == "1" or os.getenv("QUANTOS_OFFLINE") == "1"


def _finmind(dataset, code, start_date, retries=2):
    if _offline():
        return []
    return provider._finmind(dataset, code, start_date, timeout=25, retries=retries)


def _available_month(report_date):
    key = period(report_date)
    if key is None:
        raise ValueError("財報日期必須是季末")
    return filing_month(*key)


def get_roe_series(code, start_date="2018-01-01"):
    """依相鄰兩季權益與對應的當季淨利，計算年化 ROE。"""
    code = str(code).strip()
    if _offline() or not is_stock_code(code):
        return []
    fin = _finmind("TaiwanStockFinancialStatements", code, start_date)
    bal = _finmind("TaiwanStockBalanceSheet", code, start_date)
    return series(metrics(from_finmind(fin, bal, code=code)))[0]


def main(args=None):
    if args is None:
        args = sys.argv[1:]
    try:
        pool = json.load(open("data/universe_100.json"))
        codes = [s["code"] for s in pool]
    except Exception:
        codes = ["2330"]
    if "--codes" in args:
        i = args.index("--codes")
        codes = [c.strip() for c in args[i + 1].split(",") if c.strip()]
    out_path = "data/roe_monthly.json"
    if "--out" in args:
        out_path = args[args.index("--out") + 1]

    print(f"FinMind ROE 抓取 | {len(codes)} 檔 | 公告日對齊 | 年化ROE")
    if _offline() or not provider._token():
        print("[WARN] 離線模式或無 FINMIND_TOKEN")
        return

    all_roe = {}
    ok = 0
    for code in codes:
        try:
            series = get_roe_series(code)
            if series:
                all_roe[code] = series
                ok += 1
                print(f"  {code}: {len(series)} 季ROE (最新{series[-1][0]}={series[-1][1]}%)")
            else:
                print(f"  {code}: 無資料")
        except Exception as e:
            print(f"  {code} 失敗 {type(e).__name__}")
        time.sleep(0.9)

    added = merge_quality_file(out_path, all_roe)
    print(f"[OK] {ok} 檔取得 ROE，新增 {added} 筆至 {out_path}")


if __name__ == "__main__":
    main()

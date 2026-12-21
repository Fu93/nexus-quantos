#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pre_market.py — 盤前國際全景、台股開盤落點預測與標的掛單導航 CLI 入口
========================================================================
排程: 交易日 08:30 (由 cron_runner.py premarket 呼叫)
手動: python pre_market.py [--push]

功能:
  1. 匯集美股昨夜收盤、台積電 ADR、亞股先行指標 (日經/韓股已開盤數據)
  2. 240日歷史 OLS 迴歸預測台股加權指數開盤點位與 1σ 置信區間
  3. 大盤體制判定與今日紀律指引
  4. 候選標的分級導航 (已達進場區 / 接近進場區 / 暫時拉開 / 跌破止損)
  5. 專項防線追蹤 (QUANTOS_FOCUS_SYMBOLS)
  6. 支援 --push 推播至量化規範 LINE (自帶 30天 Token 快取與長度防護)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os
import sys
import argparse

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.pre_market_engine import PreMarketEngine


def main():
    parser = argparse.ArgumentParser(description="台股盤前情報與開盤預測引擎")
    parser.add_argument("--push", action="store_true", help="將盤前精簡速報推播至 LINE")
    parser.add_argument("--verbose", action="store_true", help="顯示詳細偵錯數據")
    args = parser.parse_args()

    engine = PreMarketEngine()
    rep = engine.build_full_report()

    # 終端輸出完整大表
    print(rep["terminal_text"])

    # LINE 推播
    if args.push:
        try:
            import crypto_futures as cf
            line_msg = rep["line_text"]
            if len(line_msg) > 3900:
                line_msg = line_msg[:3850] + "\n\n…（已截斷，完整報告請見 Dashboard）"
            ok = cf.notify_line(line_msg, max_len=3900)
            status_str = "成功" if ok else "失敗"
            print(f"\n 盤前速報 LINE 推播: {status_str}")
        except Exception as e:
            print(f"\n[WARN] LINE 推播異常: {e}")

    return 0


if __name__ == "__main__":
    sys.exit(main())

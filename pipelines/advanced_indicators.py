#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台股/加密 進階技術指標門面 (advanced_indicators.py)
================================================================================
向後相容門面 (Facade): 介面與簽名 100% 保持相容，底層計算全面收攏至 core.indicators (SSOT)。
涵蓋:
  波動:  ATR, ATR_pct
  量能:  VWAP, rolling_vwap, MFI, CMF
  動能:  StochRSI, WilliamsR, CCI
  趨勢:  SAR, Ichimoku
  輔助:  AD, ChaikinOsc
  總成:  all_advanced
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import sys
import os

from core.indicators import (
    atr_series as ATR,
    atr_pct_series as ATR_pct,
    vwap_series as VWAP,
    rolling_vwap_series as rolling_vwap,
    mfi_series as MFI,
    cmf_series as CMF,
    ad_line_series as AD,
    chaikin_osc_series as ChaikinOsc,
    stoch_rsi_series as StochRSI,
    williams_r_series as WilliamsR,
    cci_series as CCI,
    sar_series as SAR,
    ichimoku_series as Ichimoku,
    all_advanced_dict as all_advanced
)

# ─────────── 通用工具 ───────────
def _last(lst):
    """回傳最後一個非 None 值"""
    for x in reversed(lst):
        if x is not None:
            return x
    return None

# ─────────── 獨立測試 ───────────
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from tw_technical import fetch_ohlcv, clean
    if len(sys.argv) < 2:
        print("用法: python3 advanced_indicators.py BTC-USD|2330.TW|6907.TWO")
        sys.exit(1)
    sym = sys.argv[1]
    dates, o, h, l, c, v = fetch_ohlcv(sym)
    c = clean(c); h = clean(h); l = clean(l); o = clean(o)
    d = all_advanced(h, l, c, o, v)
    print(f"━━━ {sym} 進階指標 ({len(c)} 交易日) ━━━")
    print(f"[波動] ATR={d['ATR']:.2f}  ATR%={d['ATR_pct']:.2f}%")
    print(f"[量能] VWAP={d['VWAP']:.2f}  MFI={d['MFI']:.1f}  CMF={d['CMF']:.3f}")
    print(f"[動能] StochRSI K={d['StochRSI_K']:.1f} D={d['StochRSI_D']:.1f}  WilliamsR={d['WilliamsR']:.1f}  CCI={d['CCI']:.1f}")
    print(f"[趨勢] SAR={d['SAR']:.2f}  Ichimoku 轉換線={d['Ichimoku_tenkan']:.2f} 基準線={d['Ichimoku_kijun']:.2f}")
    print(f"       雲A={d['Ichimoku_senA']:.2f} 雲B={d['Ichimoku_senB']:.2f}  ChaikinOsc={d['ChaikinOsc']:.2f}")

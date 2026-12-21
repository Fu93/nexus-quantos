#!/usr/bin/env python3
# /// script
# dependencies = ["yfinance"]
# ///
# -*- coding: utf-8 -*-
"""
twstock-technical / yf_fallback.py — 台股歷史K線備援源 (A2: yfinance via uv)

當 Yahoo fetch_ohlcv 全面失敗(Yahoo 429/掛點)時, tw_technical 用 uv run 此腳本
抓取台股(TWSE .TW / TPEx .TWO)歷史日K, 輸出 JSON 供主系統解析。

用法(由 tw_technical._yf_fallback 呼叫, 也可手動測):
  uv run yf_fallback.py 6907.TWO 1y
輸出: JSON (symbol, dates[], open[], high[], low[], close[], volume[])
格式與 tw_technical.fetch_ohlcv 回傳一致(dates 在前)。
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import sys, json, time

def main():
    sym = sys.argv[1] if len(sys.argv) > 1 else "2330.TW"
    range_ = sys.argv[2] if len(sys.argv) > 2 else "1y"
    # 對應 fetch_ohlcv 的 range 縮寫→yfinance period
    period_map = {"1mo":"1mo","3mo":"3mo","6mo":"6mo","1y":"1y","2y":"2y","5y":"5y","max":"max"}
    period = period_map.get(range_, "1y")
    import yfinance as yf
    for attempt in range(3):
        try:
            df = yf.download(sym, period=period, interval="1d",
                             progress=False, auto_adjust=False, timeout=30)
            if len(df) == 0:
                print(json.dumps({"symbol": sym, "error": f"yf empty for {sym}"})); return
            c, o, h, l, v = df['Close'], df['Open'], df['High'], df['Low'], df['Volume']
            # 新版 yfinance 回傳 MultiIndex columns ('Close','2330.TW') → 取內層實際數值列
            def _ser(s):
                if hasattr(s, 'columns') and s.columns is not None and len(s.columns) > 0:
                    return s.iloc[:, 0]
                return s
            c = _ser(c); o = _ser(o); h = _ser(h); l = _ser(l); v = _ser(v)
            dates = [str(d.date()) for d in df.index]
            out = {
                "symbol": sym,
                "dates": dates,
                "open":  [float(x) if x == x else None for x in o],
                "high":  [float(x) if x == x else None for x in h],
                "low":   [float(x) if x == x else None for x in l],
                "close": [float(x) if x == x else None for x in c],
                "volume":[float(x) if x == x else None for x in v],
            }
            print("JSON_START")
            print(json.dumps(out))
            return
        except Exception as e:
            if attempt < 2:
                time.sleep(1.0 + attempt)
            else:
                print(json.dumps({"symbol": sym, "error": f"{type(e).__name__}: {e}"})); return

if __name__ == "__main__":
    main()

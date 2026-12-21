#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hist_data_fetch.py — 歷史K線抓取(分批, 供回測樣本擴充)
(量化規範 2026-08-21: 用歷史數據訓練AI盤感, 突破單一牛市樣本瓶頸)

Binance K線 API 單次最多1500根。5年1h=~44000根, 需分批(startTime游標)。
本模組提供:
  fetch_klines_hist(symbol, interval, days) → 完整歷史K線(list), 自動分批
    
用法:
  uv run --quiet --with pandas python3 hist_data_fetch.py  # 自測
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json, time, urllib.request
from datetime import datetime, timedelta
UA={'User-Agent':'Mozilla/5.0'}
_BIN_BASE="https://fapi.binance.com/fapi/v1/klines"

def fetch_batch(symbol, interval, start_ms, limit=1500, retries=3):
    for a in range(retries):
        try:
            url=f"{_BIN_BASE}?symbol={symbol}&interval={interval}&startTime={start_ms}&limit={limit}"
            # 2026-09-29: with 包裹, 讀取逾時等例外路徑不洩漏 socket
            with urllib.request.urlopen(urllib.request.Request(url,headers=UA),timeout=25) as _resp:
                d=json.load(_resp)
            if not d: return []
            return [{"ts_ms":int(x[0]),"o":float(x[1]),"h":float(x[2]),"l":float(x[3]),
                     "c":float(x[4]),"v":float(x[5])} for x in d]
        except Exception:
            time.sleep(1.5*(a+1))
    return []

_INTERVAL_MS={"1h":3600000,"4h":14400000,"15m":900000}

# 2026-09-28 效能: 進程內快取(同一排程 run 內多訊號同幣不再重抓)。
#   以 (symbol,interval) 為鍵, 快取「已抓天數」; 請求天數 <= 已抓天數 → 回傳超集
#   (由舊到新排序不變, 尾端 K 線一致 — 下游皆以 ts 過濾/取尾, 超集安全)。
#   失敗(空結果)不快取, 保留重試語義。
_HIST_CACHE={}   # (symbol,interval) -> (days_fetched, klines)

def fetch_klines_hist(symbol, interval, days=1825, verbose=True):
    """抓 symbol 最近 days 天歷史K線, 分批自動串接(由舊到新)。"""
    ck=(symbol,interval)
    hit=_HIST_CACHE.get(ck)
    if hit and hit[0] >= days:
        return hit[1]
    step=_INTERVAL_MS.get(interval, 3600000)
    end_ms=int(datetime.now().timestamp()*1000)
    start_ms=end_ms - days*86400000
    out=[]; cursor=start_ms
    # 抓第一個cursor, 對齊到整根
    b0=fetch_batch(symbol,interval,start_ms,1)
    if b0: cursor=b0[0]['ts_ms']
    batches=0
    while cursor < end_ms:
        b=fetch_batch(symbol,interval,cursor,1500)
        if not b: break
        # 去重(游標可能重疊)
        existing={k['ts_ms'] for k in out}
        newb=[k for k in b if k['ts_ms'] not in existing]
        out.extend(newb)
        batches+=1
        if len(b)<1500: break  # 到底了
        cursor=b[-1]['ts_ms']+step
        if batches>=400: break  # 安全上限
        if verbose and batches%20==0: pass
    out.sort(key=lambda x:x['ts_ms'])
    if out:
        _HIST_CACHE[ck]=(days,out)
    return out

if __name__=="__main__":
    print("=== 歷史K線抓取自測 ===")
    for iv in ("4h","1h"):
        k=fetch_klines_hist("BTCUSDT",iv,days=3,verbose=False)
        if k:
            f=datetime.fromtimestamp(k[0]['ts_ms']/1000); l=datetime.fromtimestamp(k[-1]['ts_ms']/1000)
            print(f"  BTC {iv}: {len(k)}根 ({f} ~ {l})")
        else:
            print(f"  BTC {iv}: 抓取失敗")

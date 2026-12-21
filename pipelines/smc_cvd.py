#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / smc_cvd.py
SMC(訂單流) + 真taker CVD 獨立模組 (research_backlog [空]#1)
================================================================
量化規範 2026-08-24 13:00: SMC/訂單流整合, 階段一先做獨立模組, 不碰主系統。

本模組輸入:
  o,h,l,c,v  : OHLCV (與 crypto_futures 快取格式一致)
  taker_buy  : Binance fapi/v1/klines 第9欄 takerBuyBaseVolume (真主動買量)
               若無 → 退用 OHLC 合成近似(volume_momentum.cvd)

輸出三個核心結構:
  1. FVG (Fair Value Gap / 公允價值缺口) : 3根K 缺口 → 價格磁吸區(回補機率高)
  2. OB  (Order Block / 訂單塊)           : 趨勢起點的反向大K → 機構掛單區
  3. MSS / CHoCH (市場結構轉變)           : 擺點結構跌破/升破 → 趨勢翻轉確認
  4. CVD (Cumulative Volume Delta)        : 真taker累積買賣差 → 買賣力道
  5. 背離偵測                              : 價創高/低 但 CVD 未創高/低 → 反轉警訊

關鍵設計取捨(誠實):
  - [OK] CVD 用「真 taker 量」比 volume_momentum.cvd 的 OHLC 合成精準
  - [WARN] SMC 的 OB/FVG/MSS 本質是「事後可辨識、事中主觀」框架,學術預測力證據薄弱
    → 階段二必須用 zone_oos / forward_validate 驗證「有增量才整合」,
      沒增量就退回 backlog, 不硬塞進 crypto_futures
  純 Python 標準庫(符合 PEP668 不能 pip)。

用法(測試):
  python3 smc_cvd.py --sym BTCUSDT --interval 4h --limit 200
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json, urllib.request, argparse
import statistics

UA={'User-Agent':'Mozilla/5.0'}


def fetch_binance_klines(symbol="BTCUSDT", interval="4h", limit=300):
    """抓 Binance 期貨K線, 含真 taker 量。回傳 (o,h,l,c,v,taker_buy) 或 None。
    taker_buy 為每根的主動買入量(單位base資產)。"""
    try:
        url=f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval={interval}&limit={limit}"
        d=json.load(urllib.request.urlopen(urllib.request.Request(url,headers=UA),timeout=15))
        if not d: return None
        o=[float(x[1]) for x in d]; h=[float(x[2]) for x in d]
        l=[float(x[3]) for x in d]; c=[float(x[4]) for x in d]; v=[float(x[5]) for x in d]
        tb=[float(x[9]) for x in d]  # takerBuyBaseVolume
        if len(c)<30: return None
        return o,h,l,c,v,tb
    except Exception:
        return None


def cvd_taker(taker_buy, vol, o=None, c=None, fallback=False):
    """真taker累積成交量差值。
    delta = takerBuy 視為主動買壓(+), 反之主動賣壓(-):
        delta_i = 2*taker_buy_i - vol_i   (taker賣 = vol - taker買)
        cvd_i   = Σ delta
    若 fallback(無taker) → 用 OHLC 合成(close>open為買壓, 同 volume_momentum.cvd)。
    回傳 (cvd_list, delta_list)"""
    cvd_l=[]; delta_l=[]; acc=0.0; prev_close=None
    n=len(vol)
    for i in range(n):
        vi=vol[i] if vol[i] else 0
        if fallback:
            sign=0
            if o and c and i<len(o) and i<len(c) and o[i] is not None and c[i] is not None:
                if c[i]>o[i]: sign=1
                elif c[i]<o[i]: sign=-1
            elif prev_close is not None:
                sign=1 if (c and i<len(c) and c[i]>prev_close) else (-1 if (c and i<len(c) and c[i]<prev_close) else 0)
            delta=sign*vi
        else:
            tbi=taker_buy[i] if i<len(taker_buy) and taker_buy[i] is not None else 0
            delta=2*tbi-vi  # 買壓-賣壓
        acc+=delta
        cvd_l.append(acc); delta_l.append(delta)
        if c and i<len(c) and c[i] is not None: prev_close=c[i]
    return cvd_l, delta_l


def find_fvg(h, l, window=3, tol=0.0):
    """FVG 公允價值缺口 (正統 SMC 3 根 K 棒失衡):
    看漲FVG (Bullish Imbalance / FVG): 
        第 1 根 (i-2) 的高點 < 第 3 根 (i) 的低點 (即 l[i] > h[i-2] + tol)，
        代表強烈向上衝刺留下未成交失衡區間 [h[i-2], l[i]]，後續為做多回踩支撐。
    看跌FVG (Bearish Imbalance / FVG): 
        第 1 根 (i-2) 的低點 > 第 3 根 (i) 的高點 (即 h[i] < l[i-2] - tol)，
        代表強烈向下貫穿留下未成交失衡區間 [h[i], l[i-2]]，後續為做空反彈阻力。
    """
    res=[]
    for i in range(2, len(h)):
        # CF-W5 fix: 修正 3-bar 缺口判定與方向邏輯
        if l[i] > h[i-2] + tol:   # 看漲 FVG (向上暴衝留下缺口)
            res.append({"idx": i-1, "top": l[i], "bottom": h[i-2], "direction": "bullish",
                        "filled": False})
        elif h[i] < l[i-2] - tol:  # 看跌 FVG (向下暴跌留下缺口)
            res.append({"idx": i-1, "top": l[i-2], "bottom": h[i], "direction": "bearish",
                        "filled": False})
    return res[-window:] if window else res


def find_ob(o, h, l, c, window=3, body_pct=0.6):
    """OB 訂單塊: 結構轉換前的反向大K(機構掛單區).
    簡化規則: 大實體K(實體/rng≥body_pct) 且 方向與前根相反:
      - 陰線(收<開) 且 前根為陽 → 空方OB(上方掛單區)
      - 陽線(收>開) 且 前根為陰 → 多方OB(下方掛單區)
    回傳 list[ {idx, price_low, price_high, direction} ] (取最近 window 個) 由舊到新"""
    n=len(c)
    res=[]
    start=max(1, n-80)
    for i in range(start, n):
        oi=o[i] if i<len(o) and o[i] is not None else (c[i-1] if i>0 else c[i])
        body=abs(c[i]-oi)
        rng=(h[i]-l[i]) or 1e-9
        is_big=body/rng>=body_pct
        if not is_big or i<1: continue
        # 前根方向
        prev_o=o[i-1] if i-1<len(o) and o[i-1] is not None else (c[i-2] if i>1 else c[i-1])
        prev_bull=c[i-1]>prev_o
        if c[i]<oi and prev_bull:      # 陰線 + 前根陽 → 空方OB
            res.append({"idx":i,"price_low":l[i],"price_high":h[i],"direction":"bearish"})
        elif c[i]>oi and not prev_bull: # 陽線 + 前根陰 → 多方OB
            res.append({"idx":i,"price_low":l[i],"price_high":h[i],"direction":"bullish"})
    return res[-window:] if window else res


def _swings(h, l, window=3):
    """簡易擺點(高低交替). 回傳 [(idx, price, is_high)]"""
    pts=[]
    n=len(h)
    for i in range(window, n-window):
        seg_h=h[i-window:i+window+1]; seg_l=l[i-window:i+window+1]
        if h[i]==max(seg_h): pts.append((i,h[i],True))
        if l[i]==min(seg_l): pts.append((i,l[i],False))
    # 交替過濾
    out=[]; last=None
    for idx,pr,ish in sorted(pts,key=lambda x:x[0]):
        if last is not None and ish==last:
            if out: out[-1]=(idx,pr,ish)
            continue
        out.append((idx,pr,ish)); last=ish
    return out


def detect_mss(h, l, lookback=40):
    """MSS / CHoCH 市場結構轉變.
    看漲MSS: 價格跌破最近低點(結構破壞)後又收復 → 轉多
    看跌MSS: 價格升破最近高點後又跌回   → 轉空
    簡化: 用擺點判斷「最近一次結構突破方向」.
    回傳 dict: {structure, last_break, direction, confirmed}"""
    n=len(h)
    swings=_swings(h[-lookback:], l[-lookback:], window=3)
    if len(swings)<3:
        return {"structure":"未知","direction":"盤整","confirmed":False,"last_break":None}
    last=swings[-1]; prev=swings[-2]
    # 結構: 高點墊高=多頭結構, 低點走低=空頭結構
    # 簡化判: 最後擺點方向 與 前前擺點比
    direction="盤整"
    if len(swings)>=3:
        p3=swings[-3]
        if prev[2]:  # 前一個是 高點
            direction="空頭" if last[1]<p3[1] else "多頭"
        else:
            direction="多頭" if last[1]>p3[1] else "空頭"
    return {"structure":direction,"direction":(direction),
            "confirmed":len(swings)>=4,"last_break":(last[0],last[1])}


def cvd_divergence(c, cvd_l, lookback=30):
    """背離偵測: 價創近期高/低 但 CVD 未創 → 反轉警訊.
    回傳 dict: {bearish_div(看跌背離):價高CVD低, bullish_div(看漲背離):價低CVD高}"""
    if len(c)<lookback or len(cvd_l)<lookback:
        return {"bearish_div":False,"bullish_div":False}
    seg_c=c[-lookback:]; seg_cvd=[x for x in cvd_l[-lookback:] if x is not None]
    if not seg_cvd: return {"bearish_div":False,"bullish_div":False}
    price_high=seg_c[-1]==max(seg_c)
    price_low=seg_c[-1]==min(seg_c)
    cvd_high=seg_cvd[-1]==max(seg_cvd)
    cvd_low=seg_cvd[-1]==min(seg_cvd)
    bearish_div = price_high and not cvd_high   # 價創高 CVD沒創高 → 空頭背離
    bullish_div  = price_low  and not cvd_low    # 價創低 CVD沒創低 → 多頭背離
    return {"bearish_div":bearish_div,"bullish_div":bullish_div}


def detect_structure_absorption(h, l, c, delta_l, ob_zones=None, fvg_zones=None, lookback=10):
    """
    關鍵結構位 (OB / FVG) CVD 訂單流吸收檢驗 (Order Flow Absorption at Key Levels):
    ==============================================================================
    當價格回踩多方結構位 (Bullish OB 或 Bullish FVG) 時：
    1. 多方被動吸收 (Bullish Passive Absorption):
       若回踩期間主動賣盤大量湧出 (Delta 顯著為負)，但價格收盤並未有效跌破該結構區間下緣，
       代表機構大單在該結構位以被動限價買單 (Limit Buy) 全數吃單吸收 (Iceberg Absorption)。
    2. 主動反攻確認 (Delta Turnaround):
       若回踩結構位後，下一根 Delta 迅速翻正且實體收紅，確認賣壓耗竭。
    """
    if not delta_l or len(c) < 3:
        return {
            "has_absorption": False,
            "absorption_type": "NONE",
            "structure_tested": "",
            "delta_sum": 0.0,
            "desc": "數據不足"
        }

    n = len(c)
    recent_l = l[-lookback:] if n >= lookback else l
    recent_c = c[-lookback:] if n >= lookback else c
    recent_delta = delta_l[-lookback:] if len(delta_l) >= lookback else delta_l

    # 1. 檢驗多方結構 (Bullish OB / Bullish FVG)
    bull_structures = []
    if ob_zones:
        for ob in ob_zones:
            if ob.get("direction") == "bullish":
                bull_structures.append(("OB", ob.get("price_low", 0.0), ob.get("price_high", 0.0)))
    if fvg_zones:
        for fvg in fvg_zones:
            if fvg.get("direction") == "bullish":
                bull_structures.append(("FVG", fvg.get("bottom", 0.0), fvg.get("top", 0.0)))

    for st_type, low_bound, high_bound in bull_structures:
        if low_bound <= 0 or high_bound <= 0:
            continue
        test_indices = [
            i for i in range(len(recent_l))
            if (low_bound <= recent_l[i] <= high_bound) or (recent_l[i] <= low_bound and recent_c[i] >= low_bound)
        ]
        if test_indices:
            start_idx = test_indices[0]
            delta_during_test = sum(recent_delta[start_idx:])
            curr_c = recent_c[-1]
            if delta_during_test < 0 and curr_c >= low_bound:
                turnaround = recent_delta[-1] > 0
                desc = (f"價格回踩多方 {st_type} [{low_bound:.2f}~{high_bound:.2f}] 遭遇主動賣壓 (Delta {delta_during_test:+.1f})，"
                        f"但價格收盤完全守穩 ({curr_c:.2f} >= {low_bound:.2f})！主力限價單冰山強力吸收"
                        + ("，當前主動 Delta 已翻正確認！" if turnaround else "。"))
                return {
                    "has_absorption": True,
                    "absorption_type": "BULLISH_ABSORPTION",
                    "structure_tested": f"Bullish_{st_type}",
                    "delta_sum": round(delta_during_test, 1),
                    "desc": desc
                }

    # 2. 檢驗空方結構 (Bearish OB / Bearish FVG)
    bear_structures = []
    if ob_zones:
        for ob in ob_zones:
            if ob.get("direction") == "bearish":
                bear_structures.append(("OB", ob.get("price_low", 0.0), ob.get("price_high", 0.0)))
    if fvg_zones:
        for fvg in fvg_zones:
            if fvg.get("direction") == "bearish":
                bear_structures.append(("FVG", fvg.get("bottom", 0.0), fvg.get("top", 0.0)))

    for st_type, low_bound, high_bound in bear_structures:
        if low_bound <= 0 or high_bound <= 0:
            continue
        test_indices = [
            i for i in range(len(recent_l))
            if (low_bound <= recent_c[i] <= high_bound) or (recent_c[i] >= high_bound and recent_c[-1] <= high_bound)
        ]
        if test_indices:
            start_idx = test_indices[0]
            delta_during_test = sum(recent_delta[start_idx:])
            curr_c = recent_c[-1]
            if delta_during_test > 0 and curr_c <= high_bound:
                desc = (f"價格反彈衝擊空方 {st_type} [{low_bound:.2f}~{high_bound:.2f}] 湧現主動買盤 (Delta {delta_during_test:+.1f})，"
                        f"但價格遭強力壓制收黑 ({curr_c:.2f} <= {high_bound:.2f})！空方主力被動掛單吸收完畢。")
                return {
                    "has_absorption": True,
                    "absorption_type": "BEARISH_ABSORPTION",
                    "structure_tested": f"Bearish_{st_type}",
                    "delta_sum": round(delta_during_test, 1),
                    "desc": desc
                }

    return {
        "has_absorption": False,
        "absorption_type": "NONE",
        "structure_tested": "",
        "delta_sum": 0.0,
        "desc": "未檢出結構位吸收"
    }


def analyze(o,h,l,c,v,taker_buy=None, verbose=False):
    """整合分析. 回傳 dict 含 FVG/OB/MSS/CVD/背離/結構位吸收."""
    fallback = (taker_buy is None or len(taker_buy)!=len(v))
    cvd_l, delta_l = cvd_taker(taker_buy, v, o, c, fallback)
    fvg=find_fvg(h,l)
    ob=find_ob(o,h,l,c)
    mss=detect_mss(h,l)
    div=cvd_divergence(c,cvd_l)
    absorption=detect_structure_absorption(h,l,c,delta_l,ob_zones=ob,fvg_zones=fvg)
    # 最後CVD方向
    cvd_dir="平"
    if cvd_l and cvd_l[-1] is not None:
        cvd_dir="多" if cvd_l[-1]>0 else ("空" if cvd_l[-1]<0 else "平")
    return {"fvg":fvg,"ob":ob,"mss":mss,"cvd":cvd_l,"cvd_dir":cvd_dir,
            "bearish_div":div["bearish_div"],"bullish_div":div["bullish_div"],
            "absorption":absorption,
            "taker_active":(not fallback),"last_taker_buy_pct":(
                (taker_buy[-1]/v[-1]*100 if v[-1] else 0) if not fallback else None)}


if __name__=="__main__":
    ap=argparse.ArgumentParser(description="SMC/訂單流 + 真taker CVD 測試")
    ap.add_argument("--sym", default="BTCUSDT")
    ap.add_argument("--interval", default="4h")
    ap.add_argument("--limit", type=int, default=200)
    a=ap.parse_args()
    r=fetch_binance_klines(a.sym,a.interval,a.limit)
    if not r:
        print("[FAIL] 抓取失敗"); sys.exit(1)
    o,h,l,c,v,tb=r
    res=analyze(o,h,l,c,v,tb,verbose=True)
    print(f"{'═'*60}")
    print(f"  SMC/訂單流分析: {a.sym} {a.interval} ({len(c)}根)")
    print(f"{'═'*60}")
    print(f"  真taker量: {'[OK] 已用' if res['taker_active'] else '[WARN] 用OHLC合成'} | 最後taker買佔比: "
          f"{round(res['last_taker_buy_pct'],1) if res['last_taker_buy_pct'] is not None else 'NA'}%")
    print(f"  CVD方向: {res['cvd_dir']} | 最後CVD={round(res['cvd'][-1],1)}")
    print(f"  背離: 看跌{'[WARN]' if res['bearish_div'] else '無'} / 看漲{'[WARN]' if res['bullish_div'] else '無'}")
    print(f"  MSS結構: {res['mss']['structure']} (確認={res['mss']['confirmed']})")
    print(f"  FVG: {len(res['fvg'])}個 | OB: {len(res['ob'])}個")
    if res['fvg']:
        last_fvg=res['fvg'][-1]
        print(f"    最近FVG: {last_fvg['direction']} 區[{last_fvg['bottom']:.2f}~{last_fvg['top']:.2f}]")
    if res['ob']:
        last_ob=res['ob'][-1]
        print(f"    最近OB: {last_ob['direction']} 區[{last_ob['price_low']:.2f}~{last_ob['price_high']:.2f}] @idx{last_ob['idx']}")

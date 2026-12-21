#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / multiframe.py
「多週期共振 (Multi-Timeframe Confluence)」模組 — 短/中/長線三層分工 + 兩段式決策

借鑒開源界 MTF Confluence 策略核心價值 + 可驗證勝率研究:
  長線(最上層) 定大方向 → 中線 定波段 → 短線 定進出觸發
  長+中兩層共振才給買點; 短線當切點/止損輔助 (非強制同向)

兩段式誠實決策 (量化規範指定):
  ① 保守買點 → 誠實給「勉強可以進」的條件(標明為逆勢/分歧/勝率打折 + 嚴設止損)
  ② 誠實勸退 → 明確列出扣分項 + 一句「想進可以, 但這是投機不是投資」結論

勝率(可驗證): 用引擎對「短線/進場時間框架」歷史自回測, 輸出實測勝率,
  對照全網 MTF 基準(單一時框≈45%, MTF≈60-75%)。樣本<30 標「數據不足不可靠」。

兩種模式:
  -- 台股: 長線(週K) / 中線(日K) / 短線(60分K)
  -- 加密: 長線(4h) / 中線(1h) / 短線(15m)  (短線小槓桿適用)

用法:
  python3 multiframe.py 2330.TW              # 台股模式(自動)
  python3 multiframe.py 6907.TWO
  python3 multiframe.py BTC-USD              # 加密模式(自動, 含 -USD)
  python3 multiframe.py 6907.TWO --mode crypto # 強制加密模式(自訂時間框)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json, urllib.request, statistics, sys
from datetime import datetime, timezone

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

UA = {"User-Agent": "Mozilla/5.0"}

# ─────────── 資料層 (Yahoo) ───────────
def fetch_ohlcv(symbol, interval, range_):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval={interval}&range={range_}")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    res = d["chart"]["result"][0]
    ts = res.get("timestamp", [])
    q = res["indicators"]["quote"][0]
    # C-5 fix: 同步回傳時間戳陣列 ts，供跨時框共振校對
    return (fill_none([x for x in q["close"]]),
            fill_none([x for x in q["open"]]),
            fill_none([x for x in q["high"]]),
            fill_none([x for x in q["low"]]),
            fill_none([x for x in q["volume"]]),
            ts)

def fill_none(vals):
    out=[]; prev=None
    for x in vals:
        if x is None: out.append(prev)
        else: out.append(x); prev=x
    return out

# ─────────── 基礎指標 (與 tw_technical 一致, 純標準庫) ───────────
def sma(vals, p):
    return None if len(vals)<p else sum(vals[-p:])/p

def ema(vals, p):
    k=2/(p+1); out=[]; prev=None
    for v in vals:
        prev = v if prev is None else v*k+prev*(1-k)
        out.append(prev)
    return out

def rsi_last(closes, p=14):
    if len(closes)<=p: return None
    g=[]; ls=[]
    for i in range(1,len(closes)):
        ch=closes[i]-closes[i-1]; g.append(max(ch,0)); ls.append(max(-ch,0))
    ag=sum(g[:p])/p; al=sum(ls[:p])/p
    for i in range(p,len(g)):
        ag=(ag*(p-1)+g[i])/p; al=(al*(p-1)+ls[i])/p
    return 100 if al==0 else 100-100/(1+ag/al)

def macd_last(c, fast=12, slow=26, sig=9):
    if len(c)<slow: return None,None,None
    ef=ema(c,fast); es=ema(c,slow)
    dif=[a-b for a,b in zip(ef,es)]
    dea=ema(dif,sig)
    return dif[-1], dea[-1], 2*(dif[-1]-dea[-1])

def trend_vote(closes, ps, pm, pl=None):
    c=closes
    if len(c)<pm: return 0
    ma_s, ma_m = sma(c,ps), sma(c,pm)
    ma_l = sma(c,pl) if pl and len(c)>=pl else None
    score=0
    score += 1 if ma_s>ma_m else -1
    if ma_l is not None:
        score += 1 if c[-1]>ma_l else -1
    return 1 if score>=2 else (-1 if score<=-2 else 0)

# ─────────── 引擎自回測勝率 (可驗證) ───────────
def backtest_winrate(closes, lookback=None, hold=5):
    """
    在短線/進場時間框架上回測「金叉買進、持 hold 根」的實測勝率。
    回傳 dict: trades/winrate/avg_ret (樣本<10 視為不可靠)
    """
    if len(closes)<30: return {"trades":0,"winrate":None,"avg_ret":None}
    ma5=sma_series(closes,5); ma20=sma_series(closes,20)
    # C-4 fix: 清晰的 lookback 賦值，防止為 0 或負數
    lb = lookback if lookback is not None else (len(closes) - 30)
    lb = max(1, lb)
    results=[]
    # W-6 fix: 金叉在 i 確認，交易在 i+1 開盤或成交，持倉至 i+1+hold
    for i in range(max(20, len(closes)-lb-hold-1), len(closes)-hold-1):
        if ma5[i-1] is not None and ma20[i-1] is not None:
            if ma5[i-1]<=ma20[i-1] and ma5[i]>ma20[i]:  # 金叉確認於 i
                entry=closes[i+1]  # 次根開盤/收盤進場
                exitp=closes[i+1+hold]
                results.append((exitp-entry)/entry)
    trades=len(results)
    if trades==0: return {"trades":0,"winrate":None,"avg_ret":None}
    wins=[r for r in results if r>0]
    return {"trades":trades,
            "winrate":len(wins)/trades*100,
            "avg_ret":sum(results)/trades*100}

def sma_series(vals,p):
    out=[None]*len(vals)
    s=0
    for i in range(len(vals)):
        s+=vals[i]
        if i>=p: s-=vals[i-p]
        if i>=p-1: out[i]=s/p
    return out

# ─────────── 單層趨勢判斷 ───────────
def layer_trend(closes, label, ps=5, pm=20, pl=60):
    diag={'收盤': round(closes[-1],2) if closes else None}
    ma_s,ma_m,ma_l = sma(closes,ps), sma(closes,pm), (sma(closes,pl) if len(closes)>=pl else None)
    diag['MA%d'%ps]=round(ma_s,2) if ma_s else None
    diag['MA%d'%pm]=round(ma_m,2) if ma_m else None
    diag['MA%d'%pl]=round(ma_l,2) if ma_l else None
    r=rsi_last(closes); diag['RSI14']=round(r,1) if r else None
    dif,dea,h=macd_last(closes)
    diag['DIF-DEA']= ('金叉' if dif>dea else '死叉') if dif is not None else None
    diag['MACD柱']=round(h,3) if h is not None else None
    v=trend_vote(closes,ps,pm,pl)
    if r is not None and r>70: v=max(v-1,-1)
    if r is not None and r<30: v=min(v+1,1)
    dirmap={1:'多頭',-1:'空頭',0:'盤整'}
    diag['方向']=dirmap[v]; diag['方向分']=v
    return diag

def fmt_layer(label, r):
    return (f"[{label}]  {r['方向']}  收盤{r['收盤']}  RSI{r['RSI14']}  "
            f"MA5{r['MA5']} MA20{r['MA20']} MA60{r['MA60']}  MACD{r['DIF-DEA']}(柱{r['MACD柱']})")

# ─────────── 兩段式決策 (保守買點 + 誠實勸退) ───────────
def two_stage(w, d, m, is_crypto, entry_bt, entry_label):
    """w/d/m 為三層 layer_trend dict, entry_bt 為短線自回測勝率"""
    wv, dv, mv = w['方向分'], d['方向分'], m['方向分']
    print("─"*60)
    print(f"  三層共振: 長{'+' if wv>0 else '-' if wv<0 else '0'}({w['方向']}) "
          f"中{'+' if dv>0 else '-' if dv<0 else '0'}({d['方向']}) "
          f"短{'+' if mv>0 else '-' if mv<0 else '0'}({m['方向']})")
    # ── 勝率資料 (可驗證: 引擎自回測 + MTF 基準) ──
    if entry_bt and entry_bt['trades']>=10:
        win_line = (f"實測勝率(引擎自回測, {entry_label}金叉持5): {entry_bt['winrate']:.0f}% "
                    f"({entry_bt['trades']}次樣本)")
        reliable=True
    else:
        n=trade_cnt=entry_bt['trades'] if entry_bt else 0
        win_line = (f"實測樣本不足({n}次<10), 勝率不可靠; 暫以全網MTF基準估 "
                    f"單一時框≈45% / 多週期共振≈60-75%")
        reliable=False
    print(f"  勝率: {win_line}")

    # ── 決策分派 ──
    long_ok = (wv>0 and dv>0)      # 長+中共振(作多方向)
    lines=[]
    if wv<0:
        # 長線空頭: 一律不建議多 (與紀律一致, 加密也不逆勢)
        print("\n  [禁止] 長線空頭")
        lines.append("SELL/WAIT")
        print("  ① 保守買點: 無。長線偏空, 不建議逆勢做多。")
        print("     (加密若做空: 可 4h/1h 共振時找反彈阻力放空, 1:2 盈虧比, 嚴設止損)")
        print("  ② 誠實勸退: 大方向向下, 任何做多都是搶反彈/逆勢。"
              + (f"\n     長線未轉多前, 勝率偏低(參考{win_line.split(';')[0]}); "
                 "想進可以, 但這是投機不是投資, 止損務必設在波段高點上方。" 
                 if not reliable else
                 f"\n     長線空頭下實測勝率僅 {entry_bt['winrate']:.0f}%; 想進可以, 但這是投機不是投資, 止損務必設死。"))
    elif long_ok and mv>0:
        print("\n  [OK] 三層多頭同向 (最強)")
        lines.append("BUY")
        print("  ① 保守買點: 多頭共振成立, 可於短線回撤至中線支撐附近進場。")
        print(f"     止損設短線波段低點下方; 盈虧比目標≥2:1。")
        print(f"  ② 提醒: 多頭環境, 但行情不會直線, 建議分批+移動止損保護獲利。")
    elif long_ok:
        print("\n  [時間] 長+中共振多, 短線拉回/盤整 (作多優先)")
        lines.append("WAIT_BUY")
        print("  ① 保守買點(逆勢短線拉回): 可於中線支撐(MA20/MA60)附近低接,")
        print("     但短線仍弱, 屬『逢回不破支撐』的試單, 勝率會打折。")
        print("  ② 誠實勸退: 短線未走多, 進場偏早。建議等短線出現止跌K線/金叉")
        print("     再進, 否則只是接刀。想試可以, 但這是投機, 止損設定在支撐下緣。")
    elif wv>0 and dv<=0 and mv>0:
        print("\n  [WARN] 長多、中盤/空、短多 (方向分歧)")
        lines.append("WAIT")
        print("  ① 保守買點: 短線反彈雖有動能, 但中線未轉多, 易被壓回。")
        print("  ② 誠實勸退: 中線才是波段主軸, 中線未站上就不算波段轉多。")
        print("     想短打可以, 但這是投機, 快進快出+嚴止損, 別當波段抱。")
    else:
        print("\n  [WARN] 長線盤整或三層分歧 → 觀望")
        lines.append("WAIT")
        print("  ① 保守買點: 無明確方向, 若一定要進, 只能短線區間低買高賣。")
        print("  ② 誠實勸退: 盤整區勝率最難捉, 進場容易被來回打臉。")
        print("     紀律做法是空手等待, 等突破出現方向再進。")
    print("─"*60)
    return lines

# ─────────── 記憶體直接調用介面 (消除 subprocess 開銷) ───────────
def check_multiframe_confluence(sym: str, mode: str = "stock") -> bool:
    """記憶體直接調用：檢驗長線與中線是否共振偏多 (長+中共振或三層多頭)。"""
    try:
        is_crypto = ('-USD' in sym or '-USDT' in sym or mode == 'crypto')
        long_i, mid_i = ("4h", "1h") if is_crypto else ("1wk", "1d")
        long_rng, mid_rng = ("1y", "6mo") if is_crypto else ("2y", "1y")
        long_lbl, mid_lbl = ("長線/4h", "中線/1h") if is_crypto else ("長線/週K", "中線/日K")

        wk = fetch_ohlcv(sym, long_i, long_rng)
        dd = fetch_ohlcv(sym, mid_i, mid_rng)

        if not dd or not dd[0] or len(dd[0]) < 20:
            return False

        wv = layer_trend(wk[0], long_lbl).get('方向分', 0) if (wk and wk[0] and len(wk[0]) >= 20) else 0
        dv = layer_trend(dd[0], mid_lbl).get('方向分', 0)

        # 長+中兩層共振偏多
        return bool(wv > 0 and dv > 0)
    except Exception:
        return False

# ─────────── 主流程 ───────────
def main(args):
    if not args:
        print("用法: python3 multiframe.py <代號> [--mode stock|crypto]"); return
    sym=args[0]
    mode = 'crypto' if ('-USD' in sym or ('-USDT' in sym)) else 'stock'
    if '--mode' in args:
        mode = args[args.index('--mode')+1]
    # 時間框架設定
    if mode=='crypto':
        long_i, mid_i, short_i = "4h","1h","15m"
        long_rng, mid_rng, short_rng = "1y","6mo","1mo"   # 15m Yahoo 上限約60日, 用1mo
        long_lbl, mid_lbl, short_lbl = "長線/4h","中線/1h","短線/15m"
        mode_note="加密短線模式 (4h/1h/15m, 小槓桿適用)"
    else:
        long_i, mid_i, short_i = "1wk","1d","60m"
        long_rng, mid_rng, short_rng = "2y","1y","6mo"
        long_lbl, mid_lbl, short_lbl = "長線/週K","中線/日K","短線/60分K"
        mode_note="台股模式 (週K/日K/60分K)"
    print(f"{'═'*60}")
    print(f"  多週期共振分析: {sym}  [{mode_note}]")
    print(f"{'═'*60}")
    # 抓三層
    def safe_fetch(iv, rng):
        try:
            return fetch_ohlcv(sym, iv, rng)
        except Exception as e:
            print(f"  ({iv}抓取失敗: {e})")
            return None
    wk=safe_fetch(long_i, long_rng)
    dd=safe_fetch(mid_i, mid_rng)
    mm=safe_fetch(short_i, short_rng)
    if not dd:
        print("中線資料不足, 無法分析。"); return
    results={}
    if wk and len(wk[0])>=20:
        r=layer_trend(wk[0], long_lbl); results['w']=r
        print(f"\n[{long_lbl}]  {r['方向']}  收盤{r['收盤']}  RSI{r['RSI14']}  "
              f"MA5{r['MA5']} MA20{r['MA20']} MA60{r['MA60']}  MACD{r['DIF-DEA']}(柱{r['MACD柱']})")
    else:
        results['w']={'方向分':0,'方向':'資料不足'}; print(f"\n[{long_lbl}]  資料不足(<20根)")
    r=layer_trend(dd[0], mid_lbl); results['d']=r
    print(f"[{mid_lbl}]  {r['方向']}  收盤{r['收盤']}  RSI{r['RSI14']}  "
          f"MA5{r['MA5']} MA20{r['MA20']} MA60{r['MA60']}  MACD{r['DIF-DEA']}(柱{r['MACD柱']})")
    results['m']=None
    if mm and len(mm[0])>=20:
        r=layer_trend(mm[0], short_lbl, pl=60); results['m']=r
        print(f"[{short_lbl}]  {r['方向']}  收盤{r['收盤']}  RSI{r['RSI14']}  "
              f"MA5{r['MA5']} MA20{r['MA20']}  MACD{r['DIF-DEA']}(柱{r['MACD柱']})")
        entry_bt=backtest_winrate(mm[0], hold=5)   # 短線自回測勝率
    else:
        print(f"[{short_lbl}]  資料不足, 以中線同向視為準")
        results['m']={'方向分':results['d']['方向分'],'方向':results['d']['方向']}
        entry_bt=backtest_winrate(dd[0], hold=5)   # 退回中線回測
    print()
    two_stage(results['w'], results['d'], results['m'],
              mode=='crypto', entry_bt, short_lbl)
    print("\n[WARN] 僅供研究參考非投資建議 | 勝率為歷史回測與全網基準, 非未來保證 | 永遠帶停損")

if __name__=="__main__":
    main(sys.argv[1:])

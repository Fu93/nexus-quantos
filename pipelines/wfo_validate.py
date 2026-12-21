#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
wfo_validate.py — Walk-Forward Optimization (前推樣本外驗證)
==============================================================
目的: 取代「等2週真實前向」, 用已抓的 Binance 4h 歷史資料快速樣本外驗證訊號 edge。
方法(研究 ceiling_validation_accel): 滑動 IS(樣本內定參) → OOS(樣本外檢驗) → 滾動。
訊號: Donchian 20/55 通道突破(業界標準低頻趨勢訊號) × ATR 止損/目標。
純標準庫, 無 numpy/pandas。OOS 只測一次(避免過擬合)。
用法:
  python3 wfo_validate.py              # BTC/ETH/SOL, 預設參數
  python3 wfo_validate.py --syms BTC-USD --cost 0.002
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json, time, math, statistics, urllib.request, os, sys, argparse
from concurrent.futures import ThreadPoolExecutor

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

UA={'User-Agent':'Mozilla/5.0'}
CACHE_DIR=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),'data','kline_cache')

# ── Binance 分頁抓 4h(支援長歷史) ──
_SYM_MAP={'BTC-USD':'BTCUSDT','ETH-USD':'ETHUSDT','SOL-USD':'SOLUSDT',
          'BNB-USD':'BNBUSDT','XRP-USD':'XRPUSDT','DOGE-USD':'DOGEUSDT',
          'ADA-USD':'ADAUSDT','LINK-USD':'LINKUSDT'}
def fetch_paged(bsym, interval='4h', start_ms=None, end_ms=None, limit=1500):
    url=f'https://fapi.binance.com/fapi/v1/klines?symbol={bsym}&interval={interval}&limit={limit}'
    if start_ms: url+=f'&startTime={start_ms}'
    if end_ms: url+=f'&endTime={end_ms}'
    d=json.load(urllib.request.urlopen(urllib.request.Request(url,headers=UA),timeout=20))
    return d

def get_4h(ysym, months=36):
    """抓 ysym 過去 N 個月 4h, 回傳 (o,h,l,c,v,t)。帶磁碟快取。"""
    os.makedirs(CACHE_DIR,exist_ok=True)
    cache=os.path.join(CACHE_DIR,f'{ysym}_4h_{months}m.json')
    if os.path.exists(cache):
        try:
            o,h,l,c,v,t=json.load(open(cache))
            return o,h,l,c,v,t
        except (json.JSONDecodeError, ValueError, OSError, KeyError): pass
    bsym=_SYM_MAP.get(ysym, ysym.replace('-',''))
    now=int(time.time()*1000)
    end=now; start=end-months*30*24*3600*1000
    all_k=[]
    while True:
        d=fetch_paged(bsym,start_ms=max(start,end-1500*4*3600*1000),end_ms=end)
        if not d: break
        all_k=d+all_k
        end=d[0][0]-1
        if d[0][0]<=start or len(d)<1500: break
    o=[float(x[1]) for x in all_k]; h=[float(x[2]) for x in all_k]
    l=[float(x[3]) for x in all_k]; c=[float(x[4]) for x in all_k]
    v=[float(x[5]) for x in all_k]; t=[int(x[0]) for x in all_k]
    json.dump([o,h,l,c,v,t],open(cache,'w'))
    return o,h,l,c,v,t

# ── 指標 ──
def atr_slice(h,l,c,atr_p):
    """回傳 ATR 序列(Wilder), 前面 None"""
    n=len(c); tr=[None]*n
    for i in range(1,n):
        tr[i]=max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1]))
    out=[None]*n
    if n<=atr_p: return out
    seed=sum(tr[1:atr_p+1])/atr_p; out[atr_p]=seed
    for i in range(atr_p+1,n):
        out[i]=(out[i-1]*(atr_p-1)+tr[i])/atr_p
    return out

def donchian_break_signal(o,h,l,c, atr_p, chan_n, sl_mult, tp_mult, kind, hold_max=48):
    """Donchian 通道突破訊號。回傳 list of dict {entry,stop,target,side,idx}。
    做多: 收盤破前 chan_n 高; 做空: 收盤破前 chan_n 低。ATR 止損/目標。RR檢核。"""
    n=len(c); atr=atr_slice(h,l,c,atr_p)
    sig=[]
    for i in range(max(chan_n+2, atr_p+2), min(n-hold_max, n)):
        if atr[i] is None or atr[i]<=0: continue
        # 突破確認(收盤突破)
        # BUG-25 fix: 實盤收盤確認後，次根開盤才能成交進場
        entry_idx = i + 1
        if entry_idx >= n: continue
        entry_px = o[entry_idx]

        if kind=='long' and c[i]>max(h[i-chan_n:i]):
            entry=entry_px
            stop=entry-sl_mult*atr[i]
            target=entry+tp_mult*atr[i]
            risk=entry-stop; reward=target-entry
            if risk<=0: continue
            rr=reward/risk
            if rr<1.2: continue
            sig.append({'idx':i,'entry_idx':entry_idx,'entry':entry,'stop':stop,'target':target,'side':'long','rr':rr})
        elif kind=='short' and c[i]<min(l[i-chan_n:i]):
            entry=entry_px
            stop=entry+sl_mult*atr[i]
            target=entry-tp_mult*atr[i]
            risk=stop-entry; reward=entry-target
            if risk<=0: continue
            rr=reward/risk
            if rr<1.2: continue
            sig.append({'idx':i,'entry_idx':entry_idx,'entry':entry,'stop':stop,'target':target,'side':'short','rr':rr})
    return sig

def exit_pnl(sig, o,h,l,c, cost, max_idx=None):
    """事件驅動: entry後找 stop/target 先觸發。回傳淨盈虧(R), 含成本。
    量綱不變量: cost 為名目價格比例(如 0.002 = 0.2%), 必須換算為風險單位 cost_r = (cost * entry) / risk。
    同根碰撞鐵律: 同根 K 棒同時觸及止損與目標價時, 嚴格採保守先觸損 (sl_first / adverse selection)。
    """
    j=sig.get('entry_idx', sig['idx']+1); entry=sig['entry']; stop=sig['stop']; target=sig['target']
    # BUG-26 fix: 限制掃描上限至 max_idx，防止 IS 階段定參看穿至 OOS K線
    end_bar = min(len(c), max_idx) if max_idx else len(c)
    # 若進場時間點已超出或等於可觀測邊界，該交易在當前窗口尚未實際成立，不應產生幽靈交易與損益
    if j >= end_bar:
        return None
    risk = abs(entry - stop) if entry != stop else 1e-9
    cost_r = (cost * entry) / risk if (entry > 0 and risk > 1e-9) else cost
    for k in range(j, end_bar):
        if sig['side'] == 'long':
            is_sl = l[k] <= stop
            is_tp = h[k] >= target
            if is_sl:
                # 保守先觸損 (sl_first): 即使同根亦觸及 target, 仍嚴格以止損或向下跳空開盤價結算
                actual_r = max(1.0, (entry - o[k]) / risk) if o[k] <= stop else 1.0
                return -actual_r - cost_r
            elif is_tp:
                return sig['rr'] - cost_r
        else:
            is_sl = h[k] >= stop
            is_tp = l[k] <= target
            if is_sl:
                actual_r = max(1.0, (o[k] - entry) / risk) if o[k] >= stop else 1.0
                return -actual_r - cost_r
            elif is_tp:
                return sig['rr'] - cost_r
    # 到期未結: 以最後一根收盤的浮動盈虧結算(MTM), 避免抹除浮虧/浮盈
    last_price = c[end_bar - 1] if end_bar > 0 else sig['entry']
    if sig['side'] == 'long':
        mtm_r = (last_price - entry) / risk
    else:
        mtm_r = (entry - last_price) / risk
    return mtm_r - cost_r  # 浮動盈虧(R) - R單位摩擦成本

def eval_params(o,h,l,c, atr_p, chan_n, sl_mult, tp_mult, cost, idx_range):
    """在指定 index 範圍內產生訊號並回傳(總R, 筆數, 各筆R)。"""
    pls=[]
    for kind in ('long','short'):
        sigs=donchian_break_signal(o,h,l,c, atr_p, chan_n, sl_mult, tp_mult, kind)
        for s in sigs:
            if idx_range[0]<=s['idx']<idx_range[1]:
                # 傳入 idx_range[1] 確保 IS 階段不出界
                p = exit_pnl(s,o,h,l,c,cost, max_idx=idx_range[1])
                if p is not None:
                    pls.append(p)
    return sum(pls), len(pls), pls

# ── WFO ──
def wfo(o,h,l,c, cost=0.001, is_len=1800, oos_len=450, step=None, param_grid=None):
    """Walk-Forward: 每窗 IS定参(参数網格掃描选期望值最高) → OOS檢驗。
    回傳 OOS 匯總。OOS 只測一次。"""
    if step is None: step=oos_len
    n=len(c)
    if n<is_len+oos_len+50: return None
    param_grid=param_grid or [(7,20,1.5,2.5),(7,20,2.0,3.0),(7,55,1.5,2.5),(14,20,1.5,2.5),(7,20,2.5,3.5)]
    oos_pls=[]; best_params=[]
    s=is_len
    splits=[]
    while s+oos_len<=n:
        splits.append((s-is_len,s, s,s+oos_len))
        s+=step
    for (iss,ise,oos,ooe) in splits:
        best_p=None; best_ev=-9e9
        for p in param_grid:
            atr_p,chan_n,sl_m,tp_m=p
            ev,cc,_=eval_params(o,h,l,c, atr_p,chan_n,sl_m,tp_m, cost,(iss,ise))
            if cc>5 and ev/cc>best_ev:
                best_ev=ev/cc; best_p=p
        if best_p is None: best_p=param_grid[0]
        best_params.append(best_p)
        ev,cc,pls=eval_params(o,h,l,c, best_p[0],best_p[1],best_p[2],best_p[3], cost,(oos,ooe))
        oos_pls+=pls
    return _summarize(oos_pls, best_params)

def _summarize(pls, best_params):
    n=len(pls)
    if n==0: return None
    mean=sum(pls)/n
    stdev=statistics.stdev(pls) if n>1 else 0
    tval=mean/(stdev/math.sqrt(n)) if stdev>0 else 0
    wins=sum(1 for x in pls if x>0); gross_win=sum(x for x in pls if x>0); gross_loss=abs(sum(x for x in pls if x<0))
    pf=gross_win/gross_loss if gross_loss>0 else float('inf')
    # 2026-10-09 修復(deep-audit M1): Sortino 分母應為「下行偏差」 sqrt(mean(min(0,r)^2))
    #   over ALL returns; 舊碼用「負報酬的樣本標準差 stdev(neg)」是錯的母體與錯的標準化
    #   (虧損等幅時 stdev→0 使 sortino=0, 把真實風險/收益掩蓋成 0)。
    downside=math.sqrt(sum(min(0.0,x)**2 for x in pls)/n) if n>0 else 0.0
    sortino=mean/downside if downside>0 else 0
    cum=0; peak=0; mdd=0
    for x in pls:
        cum+=x
        if cum>peak: peak=cum
        dd=peak-cum
        if dd>mdd: mdd=dd
    return {'n':n,'mean_R':mean,'t':round(tval,2),'winrate':wins/n*100 if n else 0,
            'pf':round(pf,2),'sortino':round(sortino,2),'mdd_R':round(mdd,1),
            'best_params':best_params, 'pls': pls}

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--syms',default='BTC-USD,ETH-USD,SOL-USD')
    ap.add_argument('--months',type=int,default=36)
    ap.add_argument('--cost',type=float,default=0.001,help='單邊成本(費+滑點)')
    ap.add_argument('--is_len',type=int,default=1800)
    ap.add_argument('--oos_len',type=int,default=450)
    args=ap.parse_args()
    print("="*72)
    print(" WFO 前推樣本外驗證 | Donchian突破 × ATR止損 | 純標準庫")
    print(f" IS={args.is_len}根 OOS={args.oos_len}根 成本{args.cost*100:.1f}%/邊 歷史{args.months}月")
    print("="*72)
    for sym in args.syms.split(','):
        o,h,l,c,v,t=get_4h(sym,args.months)
        n=len(c)
        r=wfo(o,h,l,c, cost=args.cost, is_len=args.is_len, oos_len=args.oos_len)
        d1='%04d-%02d'%(time.localtime(t[0]/1000).tm_year,time.localtime(t[0]/1000).tm_mon)
        d2='%04d-%02d'%(time.localtime(t[-1]/1000).tm_year,time.localtime(t[-1]/1000).tm_mon)
        print(f"\n▍{sym} ({n}根 {d1}~{d2})")
        if not r:
            print("  樣本不足, 跳過"); continue
        grade='[多]可上線' if (r['t']>=2 and r['mean_R']>0 and r['pf']>1.3) else ('[中立]需觀察' if (r['mean_R']>0 and r['t']>1) else '[空]汰除')
        print(f"  OOS樣本 {r['n']}筆 | 期望值{r['mean_R']:+.3f}R/筆 | t={r['t']:.2f} | 勝率{r['winrate']:.0f}%")
        print(f"  ProfitFactor {r['pf']} | Sortino {r['sortino']} | MaxDD {r['mdd_R']}R | 評級 {grade}")
        # ── Deflated Sharpe Ratio (DSR) 偽發現控制審計 ──
        try:
            from core.backtest_score_validator import validate_strategy_dsr
            pls_rets = [x * 0.015 for x in r.get('pls', [])]
            if len(pls_rets) >= 10:
                dsr_out = validate_strategy_dsr(pls_rets, num_trials=12)
                psr_str = f"{dsr_out['psr']*100:.1f}%" if dsr_out.get('psr') is not None else "N/A"
                dsr_str = f"{dsr_out['dsr']*100:.1f}%" if dsr_out.get('dsr') is not None else "N/A"
                risk_lvl = dsr_out.get('false_discovery_risk', 'UNKNOWN')
                print(f"  [DSR 偽發現檢定] 觀測夏普: {dsr_out['observed_sharpe']:.2f} ｜ PSR: {psr_str} ｜ DSR: {dsr_str} ｜ 風險等級: {risk_lvl}")
        except Exception:
            pass
        # 成本敏感(高成本)
        r2=wfo(o,h,l,c, cost=0.002, is_len=args.is_len, oos_len=args.oos_len)
        if r2:
            print(f"  [高成本0.2%] 期望{r2['mean_R']:+.3f}R t={r2['t']:.2f} → {'仍有edge' if r2['mean_R']>0 else '成本吞噬'}")

    print("\n"+"="*72)
    print(" [WARN] OOS僅測一次; 各窗參數獨立(不跨窗偷看); 需≥100筆+∣t∣≥2才算可信")
    print("="*72)

if __name__=='__main__':
    main()

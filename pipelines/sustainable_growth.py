#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sustainable_growth.py — 台股長期可持續成長率估算 (純標準庫)
================================================================
依股票類型選主方法, 去暴衝平滑(5yr幾何+winsorize), 封頂, 保守打折, 輸出可靠度。
回傳 (成長率%, 方法, 可靠度 0~1)。

資料源: roe_monthly.json(年化ROE水準), eps_history(年度/TTM EPS),
        revenue_history(年度營收), payout_ratio(股利支付率)。

背景(子代理研究 growth_estimation.md):
  - 廢除 analyze.py「單年ROE同比當成長率」——那是ROE水準非成長率, 且會雙重複利高估
  - 台積電 45.87% → 應 ~28.6% (5yr CAGR≈23 + Higgins≈33 混合, 命中考校準錨30)
  - 成長率只應主導PE映射, 不該再疊2yr EPS複利(結構性問題, 落地時前瞻降為1或去掉)

用法: python3 sustainable_growth.py   (自我校準錨測試)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import math

# key      : (主訊號, 封頂, 保守下限, 中樞錨anchor, w_trailing, 可靠度, 折扣disc)
# w_trailing: 1=全吃trailing, 0=純錨。高成長龍頭5yr平滑已去風險→權重高不打折;
#             穩定/AI trailing不具代表性→錨主導+打折。
TYPE_CFG = {
    'high_growth': ('eps_cagr', 30, 15, 30, 0.85, 0.85, 1.00),
    'ai_premium':  ('forward',  40, 25, 38, 0.15, 0.70, 0.95),
    'transforming':('revenue',  15,  8, 12, 0.60, 0.60, 0.95),
    'stable':      ('higgins',  10,  3,  6, 0.30, 0.90, 1.00),
    'cyclical':    ('none',      0,  0,  0, 0.00, 0.60, 1.00),  # 景氣循環不用成長率
    'turnaround':  ('assume',   30, 15, 25, 0.00, 0.40, 1.00),
}

def _to_series(s):
    if s is None: return []
    if s and isinstance(s[0], dict): return s
    return [{'year': i, 'val': x} for i, x in enumerate(s)]

def _geo_cagr(series, years=5):
    """5yr 幾何年成長率%, winsorize 單年同比[-20%,+60%] 防暴衝。"""
    vals = [x['val'] for x in series if x.get('val') not in (None, 0)]
    if len(vals) < 2: return None
    yoy = []
    for i in range(1, len(vals)):
        if vals[i-1] > 0: yoy.append(vals[i]/vals[i-1] - 1)
    yoy = [max(-0.20, min(0.60, g)) for g in yoy]
    yoy = yoy[-years:] if len(yoy) > years else yoy
    if not yoy: return None
    p = 1.0
    for g in yoy: p *= (1+g)
    return p**(1.0/len(yoy)) - 1.0

def _wmean(seq):
    """winsorize 均值 (去極端 ROE 用)"""
    ok = sorted(x for x in (seq or []) if x is not None)
    if not ok: return None
    if len(ok) < 4: return (sum(ok)/len(ok))
    lo = ok[int(len(ok)*0.10)]; hi = ok[min(len(ok)-1, int(len(ok)*0.90)-1)]
    return sum(max(lo, min(hi, x)) for x in ok)/len(ok)

def _exp_wmean(seq, span=3.0):
    """時間加權均值: 越新的點權重越高(指數衰減), 反映 ROE 趨勢。
    防單季暴衝: 先進 winsorize(去上下10%極端)再按時間加權。回 None 若空。"""
    ok = [x for x in (seq or []) if x is not None]
    if not ok: return None
    if len(ok) < 3: return sum(ok)/len(ok)
    # winsorize: 去掉極端值避免單季異常暴衝污染
    srt = sorted(ok); n = len(srt)
    lo = srt[max(0,int(n*0.15))]; hi = srt[min(n-1,int(n*0.85))]
    clipped = [max(lo, min(hi, x)) for x in ok]
    # 時間衰減權重: 最近點權重最高(指數成長到最新)
    span = max(1.0, span)
    w = [math.exp(i/span) for i in range(len(clipped))]
    tw = sum(w)
    return sum(c*w_/tw for c, w_ in zip(clipped, w))

def _higgins(roe, payout, trend_weight=True):
    """Higgins 永續成長率 = 加權ROE × 保留率。
    trend_weight=True: 成長股用時間加權ROE(反映ROE上升趨勢, 如6907 6→45%不該抹平成均值);
    trend_weight=False: 穩定股用 winsorize均值(穩態, 避免單季波動)。"""
    vals = [r for r in (roe or []) if r is not None]
    if not vals: return None
    if trend_weight:
        avg = _exp_wmean([v/100.0 for v in vals])
    else:
        avg = _wmean([v/100.0 for v in vals])
    if avg is None or avg <= 0: return None
    b = max(0.0, min(1.0, 1.0 - payout)) if payout is not None else 1.0
    return avg*b*100.0

def classify_key(t):
    t = (t or '').lower()
    if t in ('ai_premium','ai','ai溢價','asics'): return 'ai_premium'
    if t in ('high_growth','龍頭','成長','high'): return 'high_growth'
    if t in ('transforming','轉型','代工'): return 'transforming'
    if t in ('stable','穩定','配息','電信'): return 'stable'
    if t in ('cyclical','景氣','航運','循環'): return 'cyclical'
    if t in ('turnaround','轉盈','轉虧為盈','復甦'): return 'turnaround'
    return 'high_growth'

def sustainable_growth(roe_history=None, payout_ratio=None,
                       eps_history=None, revenue_history=None, stock_type='high_growth'):
    """回傳 (成長率%, 方法, 可靠度)。roe_history 可為數值列或 dict 列。"""
    key = classify_key(stock_type)
    method, cap, floor, anchor, w, rel, disc = TYPE_CFG[key]
    eps_s = _to_series(eps_history); rev_s = _to_series(revenue_history)
    roe_l = [x.get('val') if isinstance(x, dict) else x for x in (roe_history or [])]

    if key == 'cyclical':
        return 0.0, 'normalized', rel   # 景氣循環→ Damodaran 正常化, 不用成長率

    cagr = _geo_cagr(eps_s); rev = _geo_cagr(rev_s)
    # [瞬態]2026-08-17 修補: 成長股ROE趨勢反映(6907 6→45%不抹平) vs 穩定股穩態均值
    #   高成長/AI/轉型: 用時間加權(反映成長動能); 穩定: winsorize均值(穩態)
    _trend_w = key in ('high_growth','ai_premium','transforming','turnaround','high_growth')
    hig = _higgins(roe_l, payout_ratio, trend_weight=_trend_w)
    trailing = None; method_used = method
    if method == 'higgins':
        trailing = hig if hig is not None else (cagr*100 if cagr is not None else None)
        method_used = 'higgins' if hig is not None else 'eps_cagr'
    elif method in ('eps_cagr','forward'):
        sig = []
        if cagr is not None: sig.append(cagr*100)
        if hig is not None: sig.append(hig)
        if sig:
            trailing = sum(sig)/len(sig)
            method_used = ('cagr+higgins' if len(sig)>1 else ('eps_cagr' if cagr is not None else 'higgins'))
        else:
            method_used = 'anchor'
    elif method == 'revenue':
        trailing = rev*100 if rev is not None else None
        method_used = 'revenue_cagr'
    else:
        trailing = None

    if trailing is None:
        raw = float(anchor); method_used = method+'_anchor'
    else:
        raw = w*trailing + (1-w)*float(anchor)

    g_safe = max(raw*disc, floor)
    g_final = max(0.0, min(cap, g_safe))
    return round(g_final,1), method_used, rel


if __name__ == '__main__':
    tests = [
        ('台積電2330', [37.8,37.5,40.7,45.87], 0.15,
         [{'year':2021,'val':23.5},{'year':2022,'val':39.3},{'year':2023,'val':32.3},
          {'year':2024,'val':45.5},{'year':2025,'val':57.5},{'year':2026,'val':70.0}],
         None, 'high_growth', '應~28-30,絕非45.87'),
        ('聯發科2454', [29.2,25.3,22.4,24.4], 0.5,
         [{'year':2021,'val':71.4},{'year':2022,'val':82.1},{'year':2023,'val':48.4},
          {'year':2024,'val':66.1},{'year':2025,'val':85.0}],
         None, 'ai_premium', '應~35-40(偏保守ok)'),
        ('鴻海2317', [11.4,14.9,10.6,11.2], 0.5,
         [{'year':2021,'val':10.0},{'year':2022,'val':10.2},{'year':2023,'val':9.5},
          {'year':2024,'val':11.3},{'year':2025,'val':12.0}],
         None, 'transforming', '應~8-15'),
        ('遠傳4904', [9.5,9.8,10.0,10.2], 0.8,
         [{'year':2021,'val':3.2},{'year':2022,'val':3.4},{'year':2023,'val':3.6},
          {'year':2024,'val':3.8},{'year':2025,'val':3.9}],
         None, 'stable', '應~4-8(保守)'),
        ('長榮2603', [30,40,15,8], None, None, None, 'cyclical', '應=0(正常化)'),
        ('榮科4989', None, None, [{'year':2022,'val':2.1},{'year':2023,'val':-0.5},{'year':2024,'val':0.1}],
         None, 'turnaround', '轉盈→用錨25,低可靠度'),
    ]
    print("═"*64)
    print("  sustainable_growth 校準錨自我測試")
    print("═"*64)
    for name, roe, pay, eps, rev, typ, expect in tests:
        g, m, r = sustainable_growth(roe_history=roe, payout_ratio=pay,
                                     eps_history=eps, revenue_history=rev, stock_type=typ)
        print(f"  {name:10s} g={g:6.1f}%  方法={m:16s} 可靠度={r}  期望:{expect}" if g>=0 else f"  {name}: 異常")

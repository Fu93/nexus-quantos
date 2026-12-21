#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
均線扣抵 (MA Offset / Deduction) — 獨立研究模組 (量化規範 2026-08-21)
================================================================
理論(量化規範哲學第三支柱之一): 
  均線扣抵可提前預判均線轉向。給定 MA(如20日), 
  未來某天要「扣掉」的是 D 根之前的那根價格; 
  若「新進來的價格」>「要被扣掉的老價」→ 均線上彎, 反之下彎。

數學(無未來函數:
  MA(t) = (P_{t-D+1}+...+P_t)/D
  MA(t+1) = MA(t) + (P_{t+1} - P_{t-D+1})/D
  所以: 新價 P_{t+1} > P_{t-D+1}(被扣掉價) → MA 上升; 反之下降。
  均線「是否上彎」只取決於「新價 vs 被扣掉的老價」, 提前已知(只要預估新價)。

本模組實作:
  [1] ma_series:              純算任意週期SMA(含填充初期)
  [2] offset_at(i):           第 i 根「要扣掉哪根」「要進來哪根」→ 扣抵價/新進價
  [3] ma_direction_known:     在時點 t 用「直到t的已知價格」算 D 天內均線方向(實際/已知)
  [4] ma_pending_reversal:    在時點 t 預測「未來 D 天內哪一天均線會轉向」且還未轉(給已發生的舊價扣抵推算)
  [5] ma_future_bends:        以當前新價 extrapolate, 推估未來 D 天均線將上/下彎(離線研究輔助)

[WARN] 純公式, 不碰主流程。研究只在「asof切片」上呼叫, 確保無未來函數。

用法(程式內):
  from ma_offset import ma_series, offset_at, ma_direction_known, ma_pending_reversal, ma_future_bends
"""

import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
def ma_series(prices, period):
    """SMA(period) 序列, 回傳與 prices 同長 list(前 period-1 個 None)。"""
    n=len(prices)
    out=[None]*n
    for i in range(period-1,n):
        out[i]=sum(prices[i-period+1:i+1])/period
    return out

def offset_at(prices, period, t):
    """
    在「已滿period根」的前提, 均線在時間 t(+1) 要扣掉的價。
    對 MA(period), 下一根 MA 是 (P[t-period+2..t+1])/period,
    即「被扣掉 P[t-period+1]」, 「新進 P[t+1]」。
    回傳 dict: {drop_idx, drop_price, next_idx, next_price(若已知)}
    - drop_idx: t來臨時「要被丟出去」的根 index(那根價格是決定變向的關鍵)
    - 若 next_idx 的價格未知(> 資料尾), next_price=None
    """
    drop_idx = t-period+1
    next_idx = t+1
    drop_price = prices[drop_idx] if 0<=drop_idx<len(prices) else None
    next_price = prices[next_idx] if 0<=next_idx<len(prices) else None
    return {'drop_idx':drop_idx,'drop_price':drop_price,
            'next_idx':next_idx,'next_price':next_price}

def ma_direction_known(prices, period, t):
    """
    時點 t(full切片已給到底), 已知 t+1 價格, 判斷:
      均線在 t→t+1 是上彎/下彎/走平; 並標出「是扣抵(新vs老) 決定的還是價格本身」
    - 前面需至少 period 根以便 offset_at 有意義(否則回 None)
    - 用「新價 vs 老價」+「實際 MA 差異」雙重驗證
    回傳 dict:
      {ma_t, ma_next, delta(MA差), dirn('上彎'/'下彎'/'走平'),
       drop_price, next_price, decide_new_gt_drop(bool)}
    """
    if t+1>=len(prices) or t-period+1<0: return None
    ma=ma_series(prices,period)
    ma_t=ma[t]; ma_next=ma[t+1]
    if ma_t is None or ma_next is None: return None
    o=offset_at(prices,period,t)
    delta=ma_next-ma_t
    dirn='上彎' if delta>1e-12 else ('下彎' if delta< -1e-12 else '走平')
    return {'ma_t':ma_t,'ma_next':ma_next,'delta':delta,'dirn':dirn,
            'drop_price':o['drop_price'],'next_price':o['next_price'],
            'decide_new_gt_drop': o['next_price'] is not None and o['drop_price'] is not None
                                 and o['next_price']>o['drop_price']}

def ma_pending_reversal(prices, period, t, horizon=5):
    """
    在時點 t, 用「已發生的老價」推斷: 若不考慮未來未知新價,
    用「最近收盤價當作未來D天的新進價」做外插, 找出未來 rate 天內均線「將轉向/轉向日」。
    這用於研究判讀:「均線扣抵能不能提前幾天預判轉向」。
    回傳 dict:
      {bends_down_on, bends_up_on, flat_until, drop_dates:[...]}
      - bends_down_on: 未來最可能下彎的第幾天(1-based, 尚未轉), None=未來D天內不預期下彎
      - note: 純外插(以 t 收盤價為未來D天價), 是「可能性時間窗」不是確定值
    """
    if t-period+1<0 or t>=len(prices): return None
    last_price=prices[t]
    # 未來 D 天, 每天的新進價假設 = 現在收盤(外插)
    res={'bends_down_on':None,'bends_up_on':None,'flat_until':0,'drops':[]}
    for d in range(1,horizon+1):
        drop_idx=t+d-period+1
        if drop_idx<0 or drop_idx>=t:  # 只扣「已發生」的根
            continue
        drop_price=prices[drop_idx]
        res['drops'].append((drop_idx,drop_price,last_price))
        # 新進價(last_price, 外插) vs 被扣老價
        if last_price<drop_price and res['bends_down_on'] is None:
            res['bends_down_on']=d
        if last_price>drop_price and res['bends_up_on'] is None:
            res['bends_up_on']=d
    return res

def ma_future_bends(prices, period, t, horizon=5):
    """
    同 ma_pending_reversal 但回傳「每天已確定方向的扣抵」表格供研究分析。
    回傳 list[ {d, drop_price, held_price(外插=現收), decide_up(新>老?) } ]。
    """
    if t-period+1<0 or t>=len(prices): return []
    out=[]
    last_price=prices[t]
    for d in range(1,horizon+1):
        drop_idx=t+d-period+1
        if drop_idx<0 or drop_idx>t: continue
        if drop_idx>=len(prices): continue
        drop_price=prices[drop_idx]
        out.append({'d':d,'drop_idx':drop_idx,'drop_price':drop_price,
                    'extrap_price':last_price,'decide_up':last_price>drop_price})
    return out

# ── 研究輔助: 驗證 MA 方向與「扣抵預測」是否一致(無未來: 只用 asof 前資料) ──
def get_ma_dir_forecast(prices, period, t, horizon=5):
    """全包: 在時點 t 輸出「扣抵對未來 D 天均線方向的預測」+「實際(有真值時)」。
    回傳 dict:
      {forecast: list[{d, drop_price, will_bend(以現收外插)}],
       actual: list[{d, real_dirn}] (若未來真值不足則短)}
    供研究: 對比 forecast 的「預期下彎日」 vs 實際下彎日 是否提早且對。
    """
    fc=ma_future_bends(prices,period,t,horizon)
    actual=[]
    # 預算 MA 序列避免 O(N²) 重複計算(ma_direction_known 每次都重算 ma_series)
    _ma_cache = ma_series(prices, period)
    for i in range(t+1,min(t+1+horizon,len(prices))):
        if i < len(_ma_cache) and i-1 >= 0 and _ma_cache[i] is not None and _ma_cache[i-1] is not None:
            delta = _ma_cache[i] - _ma_cache[i-1]
            dirn = '上彎' if delta > 1e-12 else ('下彎' if delta < -1e-12 else '走平')
            actual.append({'d':i-t,'real_dirn':dirn})
    return {'forecast':fc,'actual':actual}

if __name__=="__main__":
    print("=== ma_offset 自測 ===")
    prices=[10,10.5,10.2,10.8,11.0,11.5,11.2,11.8,12.0,12.3,12.5,12.4,12.9,11.6,10.8,10.5,10.2,10.6,11.0,11.4,
            11.8,12.1,12.4,12.7,12.9,13.0,12.8,12.5,12.8,13.1]
    ma=ma_series(prices,5)
    print("MA5 最後5:", [round(x,2) if x else None for x in ma[-5:]])
    print("offset_at(最後一根):", offset_at(prices,5,len(prices)-1))
    m=ma_direction_known(prices,5,len(prices)-2)
    print("direction_known:", m)
    f=get_ma_dir_forecast(prices,5,len(prices)-3,horizon=4)
    print("forcast:", f['forecast'])
    print("actual :", f['actual'])

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / volume_momentum.py
量能動態指標 (外部研究 A: 量Z-score + CVD)
================================================================
補系統「量能只有VPVR靜態、無方向動態」缺口。純Python公式。

1. 量 Z-score: 客觀偵測異常量
   z = (vol - mean) / std (近N根)
   z≥2 = 異常放量(突破確認/竭盡), z≤-2 = 異常縮量

2. CVD 累積成交量差值 (Cumulative Volume Delta)
   看買賣力道: 每根 delta = 收漲? +vol : 收跌? -vol
   價漲 CVD升 = 多頭確認; 價與CVD背離 = 反轉警訊
   無tick時用OHLC合成近似(close>open為買壓)

3. 量價確認: 突破/跌破是否配量(提高真突破辨識)
用法(模組, 純函式):
  from volume_momentum import volume_zscore, cvd, volume_confirm
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import statistics

def volume_zscore(vol, period=20):
    """量Z-score序列(近period根)。回傳 z 列表(與vol同長, 前period個None)。"""
    out = [None]*len(vol)
    for i in range(period, len(vol)):
        window = vol[i-period:i]
        m = statistics.mean(window)
        s = statistics.stdev(window) if len(window)>1 else 0
        out[i] = (vol[i]-m)/s if s>0 else 0.0
    return out

def cvd(o, h, l, c, v):
    """累積成交量差值。回傳 (cvd_list, delta_list)。
    delta: 收漲+vol/收跌-vol(用close vs open); 十字(close==open)用close vs 前收。"""
    cvd_list = []; delta_list = []; acc = 0.0
    prev_close = None
    for i in range(len(c)):
        oi, ci, vi = o[i], c[i], (v[i] if v[i] else 0)
        if ci is None: cvd_list.append(None); delta_list.append(0.0); continue
        sign = 0
        if oi is not None and ci > oi: sign = 1
        elif oi is not None and ci < oi: sign = -1
        elif prev_close is not None:
            sign = 1 if ci > prev_close else (-1 if ci < prev_close else 0)
        acc += sign * vi
        cvd_list.append(acc); delta_list.append(sign*vi)
        if ci is not None: prev_close = ci
    return cvd_list, delta_list

def volume_confirm(h, l, c, vol, period=20, z_threshold=1.5):
    """
    量價確認: 最後一根是否「突破配量」或「跌破配量」。
    回傳 dict:
      {z, breakout_vol(突破配量?bool), breakdown_vol(跌破配量?), 
       vol_surge(異常放量?), direction(多/空/盤整)}
    用於提升真突破辨識(避免假突破)。
    """
    zs = volume_zscore(vol, period)
    z = zs[-1] if zs and zs[-1] is not None else 0
    vol_surge = abs(z) >= z_threshold
    # 近1根收 vs 前收
    if len(c) < 2 or c[-2] is None or c[-1] is None:
        return {"z":z,"vol_surge":vol_surge,"breakout_vol":False,"breakdown_vol":False,"direction":"盤整"}
    prev = c[-2]; last = c[-1]
    direction = "多" if last>prev else ("空" if last<prev else "盤整")
    breakout_vol = (direction=="多" and vol_surge and z>0)
    breakdown_vol = (direction=="空" and vol_surge and z>0)  # 跌破也需放量確認(z>0)
    return {"z":z,"vol_surge":vol_surge,"breakout_vol":breakout_vol,
            "breakdown_vol":breakdown_vol,"direction":direction}

def interpret(o,h,l,c,v, period=20):
    """整合解讀: 回傳一行摘要文字(供analyze顯示)"""
    zs = volume_zscore(v, period)
    z = zs[-1] if zs and zs[-1] is not None else 0
    cvd_l, _ = cvd(o,h,l,c,v)
    res = volume_confirm(h,l,c,v, period)
    parts = [f"量Z {z:+.1f}", f"CVD方向 {'多' if cvd_l and cvd_l[-1] is not None and cvd_l[-1]>0 else ('空' if cvd_l and cvd_l[-1] is not None and cvd_l[-1]<0 else '平')}"]
    if res['vol_surge']:
        parts.append("異常量" + ("↑突破" if res['breakout_vol'] else ("↓跌破" if res['breakdown_vol'] else "")))
    else:
        parts.append("量能正常")
    return " | ".join(parts)

if __name__ == "__main__":
    # 測試
    o=[10,10.5,10.2,10.8,10.3,11.0]
    h=[10.7,10.9,10.5,11.2,10.9,11.4]
    l=[9.9,10.3,10.0,10.5,10.1,10.8]
    c=[10.4,10.7,10.3,11.0,10.5,11.2]
    v=[100,200,80,300,120,250]
    print("量Z:", [round(x,1) if x else None for x in volume_zscore(v,3)])
    cl,dl = cvd(o,h,l,c,v)
    print("CVD:", [round(x,1) if x is not None else None for x in cl])
    print("確認:", volume_confirm(h,l,c,v,3))
    print("摘要:", interpret(o,h,l,c,v,3))

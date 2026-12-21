#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / vwap_regime.py
VWAP regimen 濾波 (外部研究 A: VWAP regime, 最高ROI零成本)
================================================================
用 VWAP(成交量加權平均價) 判斷多空傾向, 作為既有指標(RSI/MACD/追蹤止損)的
方向濾波: 價>VWAP 只考慮做多信號, 價<VWAP 只考慮做空/觀望。
提升勝率(過濾逆勢假信號), 零新增資料。

核心: VWAP = Σ(典型價×量) / Σ(量), 可用全日累積或近N日。
另提供區間判斷: 價位在VWAP上方/下方% + 動態支撐阻力。
純Python。用法(模組):
  from vwap_regime import vwap_series, vwap_regime, vwap_signal_filter
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import statistics

def vwap_series(h, l, c, v, period=None):
    """
    VWAP 序列。period=None=累積型(從頭到尾), 否則滾動N根。
    典型價=(H+L+C)/3。回傳 vwap 列表(與c同長)。
    """
    n = len(c)
    vwap = [None]*n
    if period is None:
        cum_tp = 0.0; cum_v = 0.0
        for i in range(n):
            ci, hi, li, vi = c[i], h[i], l[i], v[i]
            if ci is None or hi is None or li is None: continue
            tp = (hi+li+ci)/3
            vol = vi if vi else 0
            cum_tp += tp*vol; cum_v += vol
            vwap[i] = (cum_tp/cum_v) if cum_v>0 else None
    else:
        # O(N) 滾動加總(取代原 O(N×period) 切片+sum), 用 deque 維護窗口
        from collections import deque
        _buf = deque()  # 每個元素: (tp*vol, vol)
        _stp = 0.0; _sv = 0.0
        for i in range(n):
            ci, hi, li, vi = c[i], h[i], l[i], v[i]
            if ci is None or hi is None or li is None:
                # 缺值: 推入佔位符(None)讓 deque 長度與索引同步
                _buf.append(None)
                if len(_buf) > period and _buf[0] is not None:
                    _stp -= _buf[0][0]; _sv -= _buf[0][1]
                if len(_buf) > period:
                    _buf.popleft()
                continue
            tp = (hi+li+ci)/3; vol = vi if vi else 0
            entry = (tp*vol, vol)
            _buf.append(entry); _stp += tp*vol; _sv += vol
            if len(_buf) > period:
                old = _buf.popleft()
                if old is not None:
                    _stp -= old[0]; _sv -= old[1]
            if i >= period - 1:
                vwap[i] = (_stp/_sv) if _sv > 0 else None
    return vwap

def vwap_regime(h, l, c, v, period=20):
    """
    當前 VWAP 狀態。回傳 dict:
      {vwap, price, position(上/下), dist_pct(距%), bias(多/空/盤整)}
    bias: 多=價>VWAP, 空=價<VWAP, 盤整=距離<0.5%
    """
    vs = vwap_series(h, l, c, v, period)
    vwap = vs[-1] if vs else None
    price = c[-1] if c else None
    if not vwap or not price or vwap<=0:
        return {"vwap":vwap,"price":price,"position":"未知","dist_pct":0,"bias":"盤整"}
    dist = (price/vwap - 1)*100
    if price > vwap: position = "上方"
    elif price < vwap: position = "下方"
    else: position = "等價"
    if abs(dist) < 0.5: bias = "盤整"
    elif price > vwap: bias = "多"
    else: bias = "空"
    return {"vwap":vwap,"price":price,"position":position,"dist_pct":dist,"bias":bias}

def vwap_signal_filter(signal, h, l, c, v, period=20):
    """
    用 VWAP 濾波既有信號。signal = 既有技術信號('多'/'空'/'盤整'/'買'/'賣')。
    規則: 多頭信號需價>VWAP才保留; 空頭信號需價<VWAP才保留; 否則降級為觀望。
    回傳 dict: {filtered, original, reason, vwap}
    """
    rg = vwap_regime(h, l, c, v, period)
    sig = (signal or "").strip()
    sig_tone = None
    if sig in ("多","買","做多","看漲"): sig_tone = "多"
    elif sig in ("空","賣","做空","看跌"): sig_tone = "空"
    else: sig_tone = "中性"
    reason = ""
    if rg['bias'] == "盤整" or sig_tone == "中性":
        # 盤整或中性信號: 不強過濾, 原樣
        return {"filtered":signal,"original":signal,"reason":"盤整/中性,不濾波","vwap":rg}
    if sig_tone == "多":
        if rg['bias'] == "多":
            return {"filtered":signal,"original":signal,"reason":"多頭+價>VWAP(順勢,保留)","vwap":rg}
        else:
            return {"filtered":"觀望","original":signal,"reason":f"多頭但價<VWAP(逆勢,降級)","vwap":rg}
    if sig_tone == "空":
        if rg['bias'] == "空":
            return {"filtered":signal,"original":signal,"reason":"空頭+價<VWAP(順勢,保留)","vwap":rg}
        else:
            return {"filtered":"觀望","original":signal,"reason":"空頭但價>VWAP(逆勢,降級)","vwap":rg}
    return {"filtered":signal,"original":signal,"reason":"","vwap":rg}

if __name__ == "__main__":
    # 測試
    import random
    random.seed(1)
    h=[10+i*0.2 for i in range(30)]
    l=[9.5+i*0.2 for i in range(30)]
    c=[9.8+i*0.25 for i in range(30)]
    v=[100+i*5 for i in range(30)]
    print("VWAP狀態:", vwap_regime(h,l,c,v,20))
    print("濾波(多):", vwap_signal_filter("多", h,l,c,v,20))
    print("濾波(空):", vwap_signal_filter("空", h,l,c,v,20))

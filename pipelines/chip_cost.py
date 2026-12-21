#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
chip_cost.py — 台股籌碼成本估算模組 (2026-08-19, TV 台灣版研究整合)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import statistics

def estimate_insti_cost(ohlcv_data, insti_data_streak):
    """
    估算法人成本防線。
    ohlcv_data: 最近20日 K線 [(close, vol), ...]
    insti_data_streak: 最近幾日連買/連賣天數與大致買量
    """
    try:
        if not ohlcv_data: return None
        closes = [x[0] for x in ohlcv_data]
        # 簡單估算: 法人連買期間的加權均價
        # 這裡由於 API 限制, 先採 20日均價與最近 3日 K線中心點的加權
        ma20 = statistics.mean(closes)
        recent_3 = statistics.mean(closes[-3:])
        # 若法人強勢買進(假設), 成本通常落在 ma20 與 recent_3 之間
        estimated = (ma20 * 0.7) + (recent_3 * 0.3)
        return round(estimated, 2)
    except Exception:
        return None

def analyze_safety_alignment(price, fair_price, insti_cost):
    """
    整合研判: 估值 + 籌碼成本。
    """
    if not fair_price or not insti_cost: return "數據不足"
    
    # 安全邊際 A: 低於估值
    undervalued = price < fair_price
    # 安全邊際 B: 接近或低於法人成本
    near_cost = price < insti_cost * 1.03
    
    if undervalued and near_cost:
        return " AAA級 安全邊際 (估值便宜 + 接近法人防線)"
    elif undervalued:
        return " A級 安全邊際 (估值便宜, 但高於法人成本)"
    elif near_cost:
        return " B級 籌碼支撐 (高估值, 但有法人護盤成本)"
    else:
        return "觀察中 (溢價且高於法人成本)"

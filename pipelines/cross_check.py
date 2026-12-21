#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cross_check.py - 估值×技術交叉檢核 (雙模式, 經歷史驗證修正)
================================================================
 關鍵修正(2026-08-15 驗證發現):
  一刀切 RED(現價>合理價就拒買) 在牛市會誤殺強勢股
  (實測: 台達電被判RED後60日仍漲52%) → 改雙模式分情境

雙模式:
  [價值/穩定股] 估值閘門嚴格: 折價才買, 溢價RED拒買, 配合技術支撐
  [成長/強勢股] 估值閘門寬容: 不因高於合理價就拒買, 只警示極端(>1.5~2x), 
                 進場看技術趨勢+突破(跟動能)

判定輸出: BUY / ACCUM(允許但需技術確認) / RED(拒買)  + 買價區間
用法: from cross_check import cross_check; r=cross_check(price, fair, tech_zone, growth_type)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys

# 依股票類型定「估值容忍度」
# tol = 允許現價超出合理價多少倍仍不算RED
TOL = {
    'value':    1.0,   # 價值股: >合理價即RED(嚴格)
    'stable':   1.0,   # 穩定股: 同上
    'growth':   1.5,   # 成長股: 可容忍1.5x(跟趨勢, 只警示過度)
    'momentum': 2.0,   # 強勢動能股: 容2x
}

def cross_check(price, fair, tech_low=None, tech_high=None,
                growth_type='value', warn_extreme=True):
    """
    price: 現價
    fair: 基本面合理價中樞
    tech_low/tech_high: 技術面進場區
    growth_type: value/stable/growth/momentum
    回傳 dict: decision, buy_low, buy_high, moS, msgs
    """
    tol = TOL.get(growth_type, 1.0)
    ratio = price / fair if fair and fair > 0 else 1.0
    msgs = []
    # ── 估值閘門 ──
    # 穩定/價值股微溢價(±5%)先處理: 現價≈合理價 → ACCUM 等回踩
    if growth_type in ('value','stable') and 0.95 <= ratio <= 1.05:
        decision = 'ACCUM'
        msgs.append(f"價值股現價≈合理價({ratio:.2f}x) → 等回踩至折價區再進")
    elif ratio > tol:
        decision = 'RED'
        msgs.append(f"估值溢價{ratio:.2f}x超過{growth_type}容忍度{tol:.1f}x → 拒買")
    elif growth_type in ('value','stable') and ratio > 1.05:
        decision = 'RED'
        msgs.append(f"價值股溢價{ratio:.2f}x → 拒買(等折價)")
    else:
        decision = 'ACCUM'
        if ratio > 1.0:
            msgs.append(f"成長股溢價{ratio:.2f}x但未超容忍值 → 允許跟趨勢, 需技術確認")
        else:
            msgs.append(f"現價折價{(1-ratio)*100:.0f}% → 具估值安全邊際")
    # ── 技術進場 ──
    buy_low = buy_high = None
    if tech_low and tech_high:
        if price <= tech_high:
            # 現價在技術進場區內或之下 → 可進
            buy_low, buy_high = tech_low, min(price, tech_high)
            if decision != 'RED':
                decision = 'BUY'
                msgs.append(f"現價在技術進場區[{tech_low:.1f}~{tech_high:.1f}] → BUY")
        elif decision == 'ACCUM':
            # 成長股: 現價未回踩到進場區 → 掛單等 + 保留趨勢
            buy_low, buy_high = tech_low, tech_high
            msgs.append(f"現價未回踩到進場區[{tech_low:.1f}~{tech_high:.1f}] → 掛單等回踩")
    # ── 極端警示 ──
    if warn_extreme and ratio > 2.0:
        msgs.append(f"[WARN] 極端溢價{ratio:.2f}x → 即使成長股也列泡沫警戒")
    return {'decision': decision, 'buy_low': buy_low, 'buy_high': buy_high,
            'ratio': round(ratio,2), 'growth_type': growth_type, 'msgs': msgs}

def cross_check_line(r, price):
    """格式化輸出一行摘要"""
    d = r['decision']
    icon = {'BUY':'[多]','ACCUM':'[中立]','RED':'[空]'}.get(d,'[中立]')
    z = f"[{r['buy_low']:.0f}~{r['buy_high']:.0f}]" if r['buy_low'] else "無"
    return f"{icon} {d} | 估溢{int((r['ratio']-1)*100):+d}% | 技術區{z}"

if __name__ == "__main__":
    # 自測
    tests = [
        ("遠傳(價值,折價)", dict(price=95, fair=100, tech_low=92, tech_high=98, growth_type='value')),
        ("台達電(成長,溢價未過)", dict(price=410, fair=300, tech_low=400, tech_high=415, growth_type='growth')),
        ("台達電(成長,極端溢價)", dict(price=800, fair=300, tech_low=500, tech_high=600, growth_type='growth')),
        ("兆豐金(穩定,折價)", dict(price=45, fair=50, tech_low=43, tech_high=47, growth_type='stable')),
    ]
    for name, kw in tests:
        r = cross_check(**kw)
        print(f"{name}: " + cross_check_line(r, kw['price']))
        for m in r['msgs']: print(f"    · {m}")

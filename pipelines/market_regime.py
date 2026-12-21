#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / market_regime.py
「大盤狀態過濾」— 抓 ^TWII 日/週線判趨勢，給順/逆勢標籤。

量化規範(14:03)。用大台加權指數抓趨勢:
  - 日線: 站上/跌破 MA20 + MA20 方向
  - 週線: 站上/跌破 MA20(週)
  判定:
    - 多頭: 日站上MA20 且 MA20向上
    - 空頭: 日跌破MA20 且 MA20向下 (+ 週線亦弱)
    - 盤整: 其他

用法:
  python3 market_regime.py            # 印出大盤狀態
  from market_regime import market_regime, label
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tw_technical as ta

def _ma(vals,p):
    vals=ta.clean(vals)
    if len(vals)<p: return None
    return sum(vals[-p:])/p

def market_regime():
    """回傳 dict: {regime, day_trend, week_trend, ma20, ma20_prev, index_close}"""
    try:
        d,o,h,l,c,v=ta.fetch_ohlcv('^TWII')
        c=ta.clean(c)
        ma20=_ma(c,20); ma20_prev=_ma(c[:-1],20)
        if ma20 is None: return {"regime":"unknown"}
        # 日線
        above20 = c[-1]>=ma20
        ma20_up = ma20_prev is not None and ma20>ma20_prev
        if above20 and ma20_up: day="多頭"
        elif not above20 and not ma20_up: day="空頭"
        else: day="盤整"
        # 週線 (以日期分組成週K) — 依 ISO 週分組, 避免假日導致5根分組錯位
        week_c = []
        if d and len(d) == len(c):
            from datetime import datetime as _dt
            _groups = {}
            for i, date_str in enumerate(d):
                try:
                    _d = _dt.strptime(str(date_str)[:10], "%Y-%m-%d")
                    _wk = _d.isocalendar()[:2]  # (year, week)
                except Exception:
                    _wk = (0, i // 5)  # 日期解析失敗時回退
                _groups.setdefault(_wk, []).append(c[i])
            week_c = [bars[-1] for bars in _groups.values()]  # 每週最後一根收盤
        else:
            # 無日期時回退為 5 根分組 (legacy)
            i = 0
            while i < len(c):
                week_c.append(c[min(i+4, len(c)-1)]); i += 5
        wma20=_ma(week_c,20)
        week="多頭" if (wma20 and week_c[-1]>=wma20) else ("空頭" if (wma20 and week_c[-1]<wma20) else "盤整")
        # 綜合
        if day=="空頭" and week=="空頭": regime="空頭"
        elif day=="多頭" and week!="空頭": regime="多頭"
        else: regime="盤整"
        return {"regime":regime,"day_trend":day,"week_trend":week,
                "ma20":round(ma20,0),"index_close":round(c[-1],0)}
    except Exception as e:
        return {"regime":"unknown","error":str(e)}

def label(code_rs):
    """順/逆勢標籤: 傳入個股RS(近5日相對大盤), 回傳字串"""
    regime=market_regime().get("regime")
    if regime=="空頭":
        return "逆勢" if (code_rs is not None and code_rs>90) else "[WARN]逆勢弱"
    return "順勢"

if __name__=="__main__":
    r=market_regime()
    print(f"大盤狀態: {r.get('regime','?')} (日:{r.get('day_trend')} 週:{r.get('week_trend')} MA20:{r.get('ma20')} 收:{r.get('index_close')})")

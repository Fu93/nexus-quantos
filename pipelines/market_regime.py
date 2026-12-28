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

def market_regime(as_of_date=None, *, bars=None):
    """Use only observed closes through the requested session, including its week to date."""
    import math
    from datetime import date

    try:
        dates, _, _, _, closes, _ = bars if bars is not None else ta.fetch_ohlcv("^TWII")
        cutoff = date.fromisoformat(str(as_of_date)) if as_of_date is not None else None
        if len(dates) != len(closes):
            raise ValueError("TWII 日期與收盤序列長度不符")
        weeks = {}
        prices = []
        previous = None
        for raw_day, price in zip(dates, closes):
            day = date.fromisoformat(str(raw_day))
            if cutoff is not None and day > cutoff:
                continue
            if previous is not None and day <= previous:
                raise ValueError("TWII 日期重複或未排序")
            if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
                raise ValueError("TWII 收盤價缺失或無效")
            previous = day
            prices.append(price)
            weeks[day.isocalendar()[:2]] = price
        if cutoff is not None and previous != cutoff:
            raise ValueError("缺少評估日的 TWII 收盤價")
        if len(prices) < 21 or len(weeks) < 20:
            raise ValueError("TWII 未滿 21 個日收盤與 20 個週收盤")
        ma20, prior = _ma(prices, 20), _ma(prices[:-1], 20)
        above, rising = prices[-1] >= ma20, ma20 > prior
        day_trend = "多頭" if above and rising else ("空頭" if not above and not rising else "盤整")
        week_trend = "多頭" if prices[-1] >= _ma(list(weeks.values()), 20) else "空頭"
        regime = day_trend if day_trend == week_trend else "盤整"
        return {"regime": regime, "day_trend": day_trend, "week_trend": week_trend,
                "as_of_date": previous.isoformat(), "ma20": round(ma20, 0),
                "ma20_prev": round(prior, 0), "index_close": round(prices[-1], 0)}
    except Exception as exc:
        return {"regime": "unknown", "error": str(exc)}


def label(code_rs):
    """順/逆勢標籤: 傳入個股RS(近5日相對大盤), 回傳字串"""
    regime=market_regime().get("regime")
    if regime=="空頭":
        return "逆勢" if (code_rs is not None and code_rs>90) else "[WARN]逆勢弱"
    return "順勢"

if __name__=="__main__":
    r=market_regime()
    print(f"大盤狀態: {r.get('regime','?')} (日:{r.get('day_trend')} 週:{r.get('week_trend')} MA20:{r.get('ma20')} 收:{r.get('index_close')})")

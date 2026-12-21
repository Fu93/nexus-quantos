#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / trend_tools.py — 趨勢工具集 (萃取 trend-tools skill / 墨菲《期貨市場技術分析》)

補齊 patterns.py 尚未程式化的趨勢知識 (純 Python 標準庫, 零外部相依):
  1. 趨勢線繪製 & 有效性判定     (兩點連線 + 至少第3次觸及 + 斜率方向)
  2. 管道線 (平行於趨勢線)       (上/下軌, 常作價格目標)
  3. 速度線 / 扇形               (2/3、1/3 折返線, 第三條被破→反轉訊號)
  4. 跳空分類                    (突破/中繼/衰竭/普通)
  5. 反轉日                      (創新高低 + 收市回落/升破前收 → 單根 K 線預警)

與 patterns.py 共用 find_pivots 邏輯 (自行內建, 不依賴 import 避免循環)。
整合入口: analyze_reversal() 或獨立呼叫 trend_summary()。
"""
from __future__ import annotations
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import math

# ─────────── 峰值/谷值掃描 (與 patterns.find_pivots 同邏輯, 內建避免循環) ───────────
def _find_pivots(highs, lows, window=5, span=None):
    n = len(highs)
    if span is None: span = n
    start = max(0, n - span)
    peaks, troughs = [], []
    for i in range(start, n):
        lo = max(0, i - window); hi = min(n - 1, i + window)
        if highs[i] == max(highs[lo:hi+1]) and lows[i] == min(lows[lo:hi+1]):
            continue  # 同時是高低點(十字)跳過
        if highs[i] >= max(highs[lo:hi+1]) - 1e-9 and highs[i] > highs[i-1] if i > 0 else True:
            pass
        if all(highs[i] >= highs[j] for j in range(lo, hi+1)):
            peaks.append(i)
        if all(lows[i] <= lows[j] for j in range(lo, hi+1)):
            troughs.append(i)
    return peaks, troughs


# ─────────── 1. 趨勢線 ───────────
def trendlines(highs, lows, window=5, lookback=80, min_touches=3):
    """
    偵測最近的上升/下降趨勢線。
    算法: 找 pivot 高點(下降趨勢線)與 pivot 低點(上升趨勢線),
    用<最小二乘>擬合通過多個 pivot 的直線, 統計觸及數(≥min_touches 才算成立),
    並檢查斜率方向與近期走勢一致。
    回傳 list of {type: '上升'/'下降', slope, intercept, touches, anchor, note}
    """
    n = len(highs)
    lookback = min(lookback, n)
    peaks, troughs = _find_pivots(highs, lows, window, span=lookback)
    out = []
    # 僅取 recent 段 pivot (從後段開始找)
    seg_start = n - lookback

    def _fit(pivs, kind):
        if len(pivs) < 2:
            return None
        xs = [i for i in pivs if i >= seg_start]
        ys = [highs[i] if kind == 'down' else lows[i] for i in xs]
        if len(xs) < 2:
            return None
        # 最小二乘
        mx = sum(xs)/len(xs); my = sum(ys)/len(ys)
        num = sum((x-mx)*(y-my) for x, y in zip(xs, ys))
        den = sum((x-mx)**2 for x in xs)
        if den == 0:
            return None
        slope = num/den
        intercept = my - slope*mx
        # 計算線上觸及數 (所有 pivot 對應的價格 vs 線)
        touches = 0
        for i, x in enumerate(xs):
            line_v = slope*x + intercept
            if kind == 'down' and highs[x] <= line_v + 1e-9:
                touches += 1
            elif kind == 'up' and lows[x] >= line_v - 1e-9:
                touches += 1
        # 用 touched pivot 的決定係數當「貼合度」
        return {"slope": slope, "intercept": intercept, "touches": touches, "npiv": len(xs), "pivs": xs}

    # 下降趨勢線: 連接較高點 (peaks)
    d = _fit(peaks, 'down')
    if d and d['touches'] >= min_touches and d['slope'] < 0:
        out.append({"type": "下降", "slope": d['slope'], "intercept": d['intercept'],
                    "touches": d['touches'], "npiv": d['npiv'], "valid": d['slope'] < 0,
                    "note": f"下降趨勢線, {d['touches']}次觸及"})
    # 上升趨勢線: 連接較低點 (troughs)
    u = _fit(troughs, 'up')
    if u and u['touches'] >= min_touches and u['slope'] > 0:
        out.append({"type": "上升", "slope": u['slope'], "intercept": u['intercept'],
                    "touches": u['touches'], "npiv": u['npiv'], "valid": u['slope'] > 0,
                    "note": f"上升趨勢線, {u['touches']}次觸及"})
    return out


# ─────────── 2. 管道線 ───────────
def channel_lines(highs, lows, window=5, lookback=80):
    """
    管道線: 以趨勢線為基準, 平行畫出對側極值線。
    上升管道: 連接低點(下軌)向上偏移到高點極值(上軌)
    回傳 dict: {type, mid_slope, upper, lower, width}
    upper/lower 為 {slope, intercept} 可直接在圖上延伸。
    """
    lookback = min(lookback, len(highs))
    seg_h = highs[-lookback:]; seg_l = lows[-lookback:]
    seg_start = len(highs) - lookback
    peaks, troughs = _find_pivots(highs, lows, window, span=lookback)
    out = []
    # 上升管道: 用 troughs 擬合下軌, peaks 擬合上軌
    lt = [i for i in troughs if i >= seg_start]
    pk = [i for i in peaks if i >= seg_start]
    if len(lt) >= 2 and len(pk) >= 1:
        xs = lt; ys = [lows[i] for i in lt]
        mx = sum(xs)/len(xs); my = sum(ys)/len(ys)
        num = sum((x-mx)*(y-my) for x, y in zip(xs, ys))
        den = sum((x-mx)**2 for x in xs)
        if den:
            slope = num/den
            intercept = my - slope*mx
            up_off = max(highs[i] - (slope*i + intercept) for i in pk)
            out.append({"type": "上升管道", "mid_slope": slope,
                        "lower": {"slope": slope, "intercept": intercept},
                        "upper": {"slope": slope, "intercept": intercept + up_off},
                        "width": round(up_off, 2)})
    return out


# ─────────── 3. 速度線 / 扇形 ───────────
def speed_lines(start_price, end_price, n_bars, fracs=(2/3, 1/3)):
    """
    速度線 (扇形): 從趨勢起點到終點, 在縱向按分數(2/3, 1/3)切割, 得 3 條放射線。
    價格跌破第2條(2/3) → 警訊; 跌破第3條(1/3) → 趨勢可能反轉。
    回傳 list of {frac, slope, level_at_current}
    slope = (end_price - start_price) * frac / n_bars  (每根K線的變化量)
    """
    if n_bars <= 0 or end_price == start_price:
        return []
    out = []
    total = end_price - start_price
    for f in fracs:
        slope = total * f / n_bars
        # 目前價位對應的第 f 條速度線高度
        level = start_price + slope * n_bars
        out.append({"frac": f, "slope": slope, "level": round(level, 2)})
    return out


# ─────────── 4. 跳空分類 ───────────
def gap_classify(o, h, l, c, window_before=60, vol_thresh=1.5):
    """
    分辨跳空缺口類型 (墨菲分類):
      - 突破缺口: 伴隨放量 + 突破前期區間/關鍵位
      - 中繼缺口: 上升/下降趨勢途中, 未放量特別大, 趨勢中段
      - 衰竭缺口: 趨勢末端, 放巨量但後續無法維持, 常預警反轉
      - 普通缺口: 無特別意義
    判斷最新一根 vs 前一晚的缺口。回傳 dict。
    """
    if len(c) < 3:
        return {"type": "資料不足", "gap": None}
    i = len(c) - 1
    prev_close = c[i-1] if i >= 1 else None
    if prev_close is None or c[i] is None or o[i] is None:
        return {"type": "資料不足", "gap": None}
    gap_up = l[i] > prev_close if l[i] is not None and prev_close else False
    gap_dn = h[i] < prev_close if h[i] is not None and prev_close else False
    if not gap_up and not gap_dn:
        return {"type": "無缺口", "gap": 0, "dir": 0}
    # 缺口大小
    gap = (l[i] - prev_close) if gap_up else (prev_close - h[i])
    # 近期波動
    seg = c[max(0, i-window_before):i]
    seg = [x for x in seg if x is not None]
    if not seg:
        return {"type": "普通", "gap": round(gap, 2), "dir": 1 if gap_up else -1}
    avg_range = sum(abs(c[j+1]-c[j]) for j in range(len(seg)-1))/(len(seg)-1) if len(seg) > 1 else 1
    vol_ratio = c[i]/prev_close if prev_close else 1
    gap_ratio = gap/avg_range if avg_range else 0
    # 判斷位置: 近期高低位置(末端 vs 起點)
    seg_high = max(h[max(0, i-window_before):i]) if window_before > 0 else None
    seg_low = min(l[max(0, i-window_before):i+1]) if window_before > 0 else None
    pos = None
    if seg_high and seg_low:
        pos = "breakout" if (gap_up and c[i] > seg_high*0.995) or (gap_dn and c[i] < seg_low*1.005) else "mid"
    # 放量?
    v = (vol_ratio if vol_ratio else 1)
    if gap_ratio >= 2.0 and v >= vol_thresh:
        gtype = "突破" if pos == "breakout" else "衰竭"
        return {"type": gtype, "gap": round(gap,2), "dir": 1 if gap_up else -1, "gap_ratio": round(gap_ratio,1), "vol_ratio": round(v,1)}
    elif gap_ratio >= 0.5:
        return {"type": "中繼" if pos != "breakout" else "突破", "gap": round(gap,2), "dir": 1 if gap_up else -1, "gap_ratio": round(gap_ratio,1)}
    else:
        return {"type": "普通", "gap": round(gap,2), "dir": 1 if gap_up else -1}


# ─────────── 5. 反轉日 ───────────
def reversal_day(o, h, l, c, lookback=10):
    """
    反轉日 (單根 K 線預警, 需後續確認):
      - 頂部反轉日: 當日創新高, 但收盤價 < 前收盤 (長上影/收低)
      - 底部反轉日: 當日創新低, 但收盤價 > 前收盤 (長下影/收高)
    回傳 dict: {type, signal, note}
    """
    if len(c) < 2:
        return {"type": "none", "signal": 0}
    i = len(c) - 1
    prev_close = c[i-1]
    seg_h = [x for x in h[max(0, i-lookback):i] if x is not None]
    seg_l = [x for x in l[max(0, i-lookback):i] if x is not None]
    cur_c = c[i]; cur_h = h[i]; cur_l = l[i]; cur_o = o[i]
    if cur_c is None or cur_h is None or cur_l is None or prev_close is None:
        return {"type": "none", "signal": 0}
    made_high = cur_h > max(seg_h) if seg_h else False
    made_low = cur_l < min(seg_l) if seg_l else False
    if made_high and cur_c < prev_close:
        # 頂部反轉日
        upper_wick = (cur_h - max(cur_c, cur_o))
        body = abs(cur_c - cur_o)
        strength = "強" if (body > 0 and upper_wick/body > 0.7) else "中"
        return {"type": "頂部反轉日", "signal": -1, "strength": strength,
                "note": f"創新高但收低於昨收, {strength}預警, 需跌破前收確認"}
    if made_low and cur_c > prev_close:
        lower_wick = (min(cur_c, cur_o) - cur_l)
        body = abs(cur_c - cur_o)
        strength = "強" if (body > 0 and lower_wick/body > 0.7) else "中"
        return {"type": "底部反轉日", "signal": 1, "strength": strength,
                "note": f"創新低但收高於昨收, {strength}預警, 需站上前收確認"}
    return {"type": "none", "signal": 0}


# ─────────── 總入口 ───────────
def trend_summary(highs, lows, closes, opens=None):
    """
    統整趨勢工具分析, 回傳結構化 dict (供分析報告顯示)。
    """
    lows_f = [x if x is not None else (closes[i] if i < len(closes) else None) for i, x in enumerate(lows)]
    highs_f = [x if x is not None else (closes[i] if i < len(closes) else None) for i, x in enumerate(highs)]
    closes_f = [x for x in closes if x is not None]
    highs_f = [x or (closes_f[min(i, len(closes_f)-1)] if i < len(closes_f) else x) for i, x in enumerate(highs_f)]
    lows_f = [x or (closes_f[min(i, len(closes_f)-1)] if i < len(closes_f) else x) for i, x in enumerate(lows_f)]
    ret = {
        "trendlines": trendlines(highs_f, lows_f),
        "channel": channel_lines(highs_f, lows_f),
        "reversal_day": reversal_day(opens or highs_f, highs_f, lows_f, closes_f),
        "gap": gap_classify(opens or highs_f, highs_f, lows_f, closes_f),
        "speed": [],
    }
    # 速度線: 用近40根高低點當趨勢起終點
    if len(closes_f) >= 5:
        s = max(0, len(closes_f)-60); e = len(closes_f)-1
        low0 = min(lows_f[s:e+1]); high0 = max(highs_f[s:e+1])
        spd = speed_lines(low0, high0, e-s)
        # 判定目前價位與 2/3 速度線的關係
        cur = closes_f[-1]
        levels = {f"{round(f*100)}%": v['level'] for f, v in zip((2/3, 1/3), spd)}
        ret["speed"] = {"levels": levels, "current": round(cur, 2),
                        "below_2_3": bool(spd) and cur < spd[0]['level'] if spd else None,
                        "below_1_3": bool(spd) and len(spd) > 1 and cur < spd[1]['level'] if spd else None}
    return ret

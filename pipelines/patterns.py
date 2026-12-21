#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / patterns.py
萃取自 《期貨市場技術分析》(約翰·墨菲) 主要反轉形態 + 趨勢工具 的可執行判斷邏輯。

核心紀律:
  1. 反轉形態「完成條件」: 先有趨勢 + 頸線/關鍵位突破 + 量能驗證, 缺一不算數
  2. 前高/前低天然是阻擋, 但「阻擋 ≠ 反轉」, 須等有效突破
  3. 沒有百發百中的形態, 流產形態要果斷止損
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import statistics

try:
    import advanced_indicators as _adv
except Exception:
    _adv=None


def _atr14(h, l, c):
    """近14根 ATR(真實波幅)。供三角收斂量幅測距/觸點容忍用。
    依 advanced_indicators.ATR; 缺料/失敗回價格比例保守值。"""
    try:
        if _adv is not None and len(c)>=15:
            a=_adv.ATR(h, l, c, 14)
            v=a[-1] if a else None
            if v and v>0:
                return v
    except Exception:
        pass
    # fallback: 近14根真實波幅平均
    try:
        trs=[]
        for i in range(max(1,len(c)-14), len(c)):
            rng=max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) if i>0 else h[i]-l[i]
            trs.append(rng)
        if trs and sum(trs)>0:
            return sum(trs)/len(trs)
    except Exception:
        pass
    return (c[-1] if c else 1)*0.02


def _touch_count(pairs, a, b, tol):
    """統計有多少 pivot 點落在線 price~a*idx+b 的 ±tol 範圍內。
    pairs: [(idx, price), ...]"""
    cnt=0
    for i_, y in pairs:
        line=a*i_+b
        if abs(y-line)<=tol:
            cnt+=1
    return cnt


def _trend_position(highs, lows, closes, up, lookback=60):
    """P2(墨菲/Bulkowski): 估算該整理在趨勢中的位置(第幾個)。
    原則: 三角/旗形在第 1、2 個最可靠, 越往後越低。
    以近 lookback 根內『同方向推進波』數目近似(創高/創低分段計數,
    不依賴 ADX, 避免盤整端 ADX 天然低而濾光三角)。
    回傳 (位置數, 是否第3個以降/衰竭風險)。"""
    n=len(closes)
    seg=n-lookback if n>lookback else 0
    hh_slice=highs[seg:]; ll_slice=lows[seg:]; cc_slice=closes[seg:]
    waves=0
    extreme=cc_slice[0] if cc_slice else 0
    for i in range(1, len(cc_slice)):
        if up:
            if cc_slice[i]>extreme:
                # 進入新推進高——若比前一己知高一段距, 形同新一段
                if cc_slice[i] > extreme*1.005:  # 須實質創新高
                    waves+=1; extreme=cc_slice[i]
                else:
                    extreme=cc_slice[i]
        else:
            if cc_slice[i]<extreme:
                if cc_slice[i] < extreme*0.995:
                    waves+=1; extreme=cc_slice[i]
                else:
                    extreme=cc_slice[i]
    position_num = max(1, waves+1)  # 首推推進算第1個
    exhausted = position_num>=3  # 墨菲: 第3個以降衰竭風險
    return position_num, exhausted

# ─────────── 峰值/谷值掃描 ───────────
def find_pivots(highs, lows, window=5, span=None):
    """找區域高點(peak)與低點(trough)。span=只在此區間末端掃描(避免跨期誤連)。
    回到 (peak_idx, trough_idx)。"""
    peaks=[]; troughs=[]
    n=len(highs)
    start = 0 if span is None else max(0, n-span)
    # C-1 fix: 確保掃描 index i 的右側 window 根 K 線完全在已結算/已知範圍內
    end = n - window
    for i in range(max(start, window), end):
        hi=highs[i]
        if all(hi>=highs[j] for j in range(i-window,i)) and \
           all(hi>=highs[j] for j in range(i+1,i+window+1)):
            peaks.append(i)
        lo=lows[i]
        if all(lo<=lows[j] for j in range(i-window,i)) and \
           all(lo<=lows[j] for j in range(i+1,i+window+1)):
            troughs.append(i)
    return peaks, troughs

# ─────────── 頭肩頂/底 ───────────
def detect_hs(highs, lows, closes, volumes, window=5, min_trend=0.15, span=50,
              break_pct=0.005, requires_2_bars=False, return_details=False):
    """
    頭肩頂: 左肩→頭→右肩(頭最高), 頸線=左右肩之間的低點連線, 跌破頸線+量能確認=完成
    頭肩底: 反向(頭最低)
    min_trend: 事前需有明顯趨勢(頸線到頭部的高度需達此比例), 否則不算數 (墨菲: 先有趨勢)
    break_pct: 有效突破過濾(墨菲 trend-tools 3%/2天): 收盤須在頸線另一側 >= break_pct(預設0.5%), 防短暫刺穿
    requires_2_bars: True 時需連續2根收盤在頸線外側才算 effective breakout
    量能驗證 (墨菲: 反轉需放量佐證) = **突破/跌破當日放量**(vs 近5日均量)
    回傳 (型態名稱或None, 頸線價位, 目標位, 完成與否, 說明)
    """
    peaks, troughs = find_pivots(highs, lows, window, span=span)
    n = len(closes)

    # 頭肩頂 (從最新 pivot 往前掃描，確保形態時效性)
    for a in range(len(peaks)-3, -1, -1):
        li, hi, ri = peaks[a], peaks[a+1], peaks[a+2]
        if n - 1 - ri > 30:
            continue  # 右肩已超過30根K線，非當前有效形態
        lv, hv, rv = highs[li], highs[hi], highs[ri]
        if not (hv > lv and hv > rv): continue
        if abs(lv - rv) / hv > 0.15: continue
        g1 = min(range(li, hi), key=lambda i: lows[i])
        g2 = min(range(hi, ri), key=lambda i: lows[i])
        # W-3 fix: 頸線連線斜率 (若兩谷底時間有跨度則以直線延伸至當前 K 棒)
        x1, y1 = g1, lows[g1]
        x2, y2 = g2, lows[g2]
        slope = (y2 - y1) / max(1, x2 - x1)
        # 以右肩當下的頸線位置或當前 K 棒位置為動態頸線
        neck = (y1 + y2) / 2 if abs(slope) < 1e-4 else (y2 + slope * (ri - x2))
        if neck <= 0 or (hv - neck) / hv < min_trend: continue
        head_h = hv
        target = neck - (head_h - neck)

        # 尋找自右肩形成後，價格首次有效跌破頸線的位置
        break_i = None
        for k in range(ri, n):
            if closes[k] < neck * (1 - break_pct):
                if not requires_2_bars or (k > 0 and closes[k-1] < neck * (1 - break_pct)):
                    break_i = k
                    break

        if break_i is None:
            completed = False
            vol_ok = False
            status_desc = "形成中(未有效跌破頸線)"
        else:
            bars_since = n - 1 - break_i
            if bars_since > 25:
                continue  # 跌破發生在25根K線以前，已屬過期形態
            v_break = volumes[break_i] if volumes and len(volumes) > break_i else 0
            v_start = max(0, break_i - 5)
            avg5 = sum(volumes[v_start:break_i] or [0]) / max(1, break_i - v_start) if volumes else 0
            vol_ok = (avg5 > 0 and v_break > avg5 * 1.2) if volumes else True
            completed = True

            if closes[-1] > neck:
                status_desc = "假跌破(反彈站回頸線之上[WARN])"
                completed = False
            elif abs(closes[-1] - neck) / neck < 0.02:
                status_desc = "已跌破·當前反彈回抽測試頸線(Pullback)"
            elif target > 0 and closes[-1] <= target:
                status_desc = "量幅測距已全額達成"
            else:
                status_desc = "跌破→完成" if vol_ok else "跌破待量能"

        health = ""
        if volumes and len(volumes) > ri and len(volumes) > li and volumes[ri] and volumes[li]:
            if volumes[ri] < volumes[li] * 0.9:
                health = " (右肩縮量·結構健康)"
            elif volumes[ri] > volumes[li] * 1.3:
                health = " (右肩異常放量[WARN]·可能失敗)"
        details = {
            "pivots": [(li, lv, "左肩"), (g1, lows[g1], "頸點1"), (hi, hv, "頭部"), (g2, lows[g2], "頸點2"), (ri, rv, "右肩")],
            "neckline": [(g1, y1), (n - 1, y2 + slope * (n - 1 - x2))],
            "neck": round(neck, 2), "target": round(target, 2), "completed": completed and vol_ok
        }
        return ("頭肩頂", round(neck, 2), round(target, 2), completed and vol_ok, status_desc + health, details) if return_details else ("頭肩頂", round(neck, 2), round(target, 2), completed and vol_ok, status_desc + health)

    # 頭肩底 (反向，同樣支持連線斜率頸線)
    for a in range(len(troughs)-3, -1, -1):
        li, hi, ri = troughs[a], troughs[a+1], troughs[a+2]
        if n - 1 - ri > 30:
            continue
        lv, hv, rv = lows[li], lows[hi], lows[ri]
        if not (hv < lv and hv < rv): continue
        if abs(lv - rv) / max(lv, 1) > 0.15: continue
        g1 = max(range(li, hi), key=lambda i: highs[i])
        g2 = max(range(hi, ri), key=lambda i: highs[i])
        x1, y1 = g1, highs[g1]
        x2, y2 = g2, highs[g2]
        slope = (y2 - y1) / max(1, x2 - x1)
        neck = (y1 + y2) / 2 if abs(slope) < 1e-4 else (y2 + slope * (ri - x2))
        if neck <= 0 or (neck - hv) / max(neck, 1) < min_trend: continue
        head_l = hv
        target = neck + (neck - head_l)

        break_i = None
        for k in range(ri, n):
            if closes[k] > neck * (1 + break_pct):
                if not requires_2_bars or (k > 0 and closes[k-1] > neck * (1 + break_pct)):
                    break_i = k
                    break

        if break_i is None:
            completed = False
            vol_ok = False
            status_desc = "形成中(未有效突破頸線)"
        else:
            bars_since = n - 1 - break_i
            if bars_since > 25:
                continue
            v_break = volumes[break_i] if volumes and len(volumes) > break_i else 0
            v_start = max(0, break_i - 5)
            avg5 = sum(volumes[v_start:break_i] or [0]) / max(1, break_i - v_start) if volumes else 0
            vol_ok = (avg5 > 0 and v_break > avg5 * 1.2) if volumes else True
            completed = True

            if closes[-1] < neck:
                status_desc = "假突破(拉回跌破頸線之下[WARN])"
                completed = False
            elif abs(closes[-1] - neck) / neck < 0.02:
                status_desc = "已突破·當前拉回回抽測試頸線(Pullback)"
            elif closes[-1] >= target:
                status_desc = "量幅測距已全額達成"
            else:
                status_desc = "突破→完成" if vol_ok else "突破待量能"

        health = ""
        if volumes and len(volumes) > ri and len(volumes) > li and volumes[ri] and volumes[li]:
            if volumes[ri] > volumes[li] * 1.1:
                health = " (右肩溫和增量·結構健康)"
            elif volumes[ri] < volumes[li] * 0.7:
                health = " (右肩量能不足[WARN]·動能疑慮)"
        details = {
            "pivots": [(li, lv, "左肩"), (g1, highs[g1], "頸點1"), (hi, hv, "頭部"), (g2, highs[g2], "頸點2"), (ri, rv, "右肩")],
            "neckline": [(g1, y1), (n - 1, y2 + slope * (n - 1 - x2))],
            "neck": round(neck, 2), "target": round(target, 2), "completed": completed and vol_ok
        }
        return ("頭肩底", round(neck, 2), round(target, 2), completed and vol_ok, status_desc + health, details) if return_details else ("頭肩底", round(neck, 2), round(target, 2), completed and vol_ok, status_desc + health)

    return (None, None, None, False, "無顯著頭肩形態", None) if return_details else (None, None, None, False, "無顯著頭肩形態")

# ─────────── 雙重頂/底 (M頭/W底) ───────────
def detect_double(highs, lows, closes, volumes, window=5, span=50, break_pct=0.005, return_details=False):
    """雙重頂/底: 兩峰值近平, 中間有明顯谷/峰(頸線), 跌破/突破頸線=確認
    volumes: 提供時做量能驗證 (墨菲: 反轉需量能佐證 — 雙頂跌破放量 / 雙底突破放量) """
    peaks, troughs = find_pivots(highs, lows, window, span=span)
    n = len(closes)

    # 雙頂 (從最新 pivot 往前掃描)
    for a in range(len(peaks)-2, -1, -1):
        i, j = peaks[a], peaks[a+1]
        if n - 1 - j > 30:
            continue
        if abs(highs[i] - highs[j]) / highs[i] > 0.03: continue
        if j - i < window * 2: continue
        trough = min(range(i, j), key=lambda k: lows[k])
        neck = lows[trough]
        h = max(highs[i], highs[j])
        target = neck - (h - neck)

        break_i = None
        for k in range(j, n):
            # W-5 fix: 加入 break_pct 容差防假跌破刺穿
            if closes[k] < neck * (1 - break_pct):
                break_i = k
                break

        if break_i is None:
            completed = False
            vol_ok = False
            desc = f"雙峰~{h:.1f} 頸線{neck:.1f} 形成中(未跌破頸線)"
        else:
            bars_since = n - 1 - break_i
            if bars_since > 25:
                continue
            v_break = volumes[break_i] if volumes and len(volumes) > break_i else 0
            v_start = max(0, break_i - 5)
            avg5 = sum(volumes[v_start:break_i] or [0]) / max(1, break_i - v_start) if volumes else 0
            vol_ok = (avg5 > 0 and v_break > avg5 * 1.2) if volumes else True
            completed = True

            if closes[-1] > neck:
                desc = f"雙峰~{h:.1f} 頸線{neck:.1f} 假跌破(反彈站回頸線之上[WARN])"
                completed = False
            elif abs(closes[-1] - neck) / neck < 0.02:
                desc = f"雙峰~{h:.1f} 頸線{neck:.1f} 已跌破·當前反彈回抽測試頸線"
            elif target > 0 and closes[-1] <= target:
                desc = f"雙峰~{h:.1f} 頸線{neck:.1f} 量幅測距已全額達成"
            else:
                desc = f"雙峰~{h:.1f} 頸線{neck:.1f} 已跌破量能{'確認' if vol_ok else '未確認'}"

        details = {
            "pivots": [(i, highs[i], "頂1"), (trough, neck, "頸線"), (j, highs[j], "頂2")],
            "neckline": [(trough, neck), (n - 1, neck)],
            "neck": round(neck, 2), "target": round(target, 2), "completed": completed and vol_ok
        }
        return ("雙重頂", round(neck, 2), round(target, 2), completed and vol_ok, desc, details) if return_details else ("雙重頂", round(neck, 2), round(target, 2), completed and vol_ok, desc)

    # 雙底 (從最新 pivot 往前掃描)
    for a in range(len(troughs)-2, -1, -1):
        i, j = troughs[a], troughs[a+1]
        if n - 1 - j > 30:
            continue
        if abs(lows[i] - lows[j]) / max(lows[i], 1) > 0.03: continue
        if j - i < window * 2: continue
        peak = max(range(i, j), key=lambda k: highs[k])
        neck = highs[peak]
        lo = min(lows[i], lows[j])
        target = neck + (neck - lo)

        break_i = None
        for k in range(j, n):
            # W-5 fix: 加入 break_pct 容差防假突破刺穿
            if closes[k] > neck * (1 + break_pct):
                break_i = k
                break

        if break_i is None:
            completed = False
            vol_ok = False
            desc = f"雙底~{lo:.1f} 頸線{neck:.1f} 形成中(未突破頸線)"
        else:
            bars_since = n - 1 - break_i
            if bars_since > 25:
                continue
            v_break = volumes[break_i] if volumes and len(volumes) > break_i else 0
            v_start = max(0, break_i - 5)
            avg5 = sum(volumes[v_start:break_i] or [0]) / max(1, break_i - v_start) if volumes else 0
            vol_ok = (avg5 > 0 and v_break > avg5 * 1.2) if volumes else True
            completed = True

            if closes[-1] < neck:
                desc = f"雙底~{lo:.1f} 頸線{neck:.1f} 假突破(回落頸線之下[WARN])"
                completed = False
            elif abs(closes[-1] - neck) / neck < 0.02:
                desc = f"雙底~{lo:.1f} 頸線{neck:.1f} 已突破·當前拉回回踩測試頸線"
            elif closes[-1] >= target:
                desc = f"雙底~{lo:.1f} 頸線{neck:.1f} 量幅測距已全額達成"
            else:
                desc = f"雙底~{lo:.1f} 頸線{neck:.1f} 已突破量能{'確認' if vol_ok else '未確認'}"

        details = {
            "pivots": [(i, lows[i], "底1"), (peak, neck, "頸線"), (j, lows[j], "底2")],
            "neckline": [(peak, neck), (n - 1, neck)],
            "neck": round(neck, 2), "target": round(target, 2), "completed": completed and vol_ok
        }
        return ("雙重底", round(neck, 2), round(target, 2), completed and vol_ok, desc, details) if return_details else ("雙重底", round(neck, 2), round(target, 2), completed and vol_ok, desc)

    return (None, None, None, False, "", None) if return_details else (None, None, None, False, "")

# ─────────── 趨勢線/50%回撤/支撐壓力 (trend-tools 精華) ───────────
def percent_retracement(high, low, levels=(0.382,0.5,0.618)):
    """給一段高點到低點的漲跌幅, 算出費波納奇回撤價位"""
    rng = high-low
    out={}
    for lv in levels:
        out[lv]=high - rng*lv   # 回檔價(從高點往下)
    return out

def support_resistance_advanced(highs, lows, closes, window=5, span=60):
    """進階支撐壓力: pivot 高低點 + 角色互換 + 布林/均線 (span=只取近期pivot, 避免遠古低點)
    角色互換 (墨菲 trend-tools 核心):
      - 曾被觸及的 pivot 支撐若現價已跌破 → 翻轉為「現役阻力」
      - 曾被觸及的 pivot 阻力若現價已突破 → 翻轉為「現役支撐」
    回傳新增欄位 former_support_acts_resistance / former_resistance_acts_support
    """
    peaks, troughs = find_pivots(highs, lows, window, span=span)
    cur = closes[-1]
    # pivot 支撐/阻力原始清單
    raw_res = sorted(set(round(highs[i],2) for i in peaks[-6:]))
    raw_sup = sorted(set(round(lows[i],2) for i in troughs[-6:]))
    # 角色互換偵測(墨菲 trend-tools): 僅標示, 不污染主陣營(主陣營維持現價上/下分工)
    former_sup_res = sorted(x for x in raw_sup if x > cur)   # 跌破的舊支撐(現價在其下方) → 未來阻力
    former_res_sup = sorted(x for x in raw_res if x < cur)   # 突破的舊阻力(現價在其上方) → 未來支撐
    # 現役分工: 高於現價的壓力 / 低於現價的支撐 (以 0.35×ATR 聚類微幅鄰近價位帶)
    _atr_sr = _atr14(highs, lows, closes)
    _tol_sr = max(cur * 0.005, _atr_sr * 0.35)
    def _cluster_sr(vals):
        if not vals: return []
        res_list = []
        for v in sorted(vals):
            if not res_list or abs(v - res_list[-1]) > _tol_sr:
                res_list.append(v)
            else:
                res_list[-1] = round((res_list[-1] + v) / 2.0, 2)
        return res_list

    supports = _cluster_sr([x for x in raw_sup if x < cur])
    resistances = _cluster_sr([x for x in raw_res if x > cur])
    nearest_sup = max([s for s in supports if s<cur], default=None)
    nearest_res = min([r for r in resistances if r>cur], default=None)
    return {"supports": supports[-4:], "resistances": resistances[-4:],
            "nearest_support": nearest_sup, "nearest_resistance": nearest_res,
            "former_support_acts_resistance": _cluster_sr(former_sup_res)[-4:],
            "former_resistance_acts_support": _cluster_sr(former_res_sup)[-4:],
            "current": round(cur,2)}

def _line_two_pts(idx_list, vals, line_pct):
    """繪圖輔助: 擬合上下軌「最小二乘線」的兩個端點(全序列index, 價格)。"""
    if not idx_list or len(idx_list) < 1:
        return None
    if len(idx_list) >= 2:
        xs = idx_list; ys = vals
        mx = sum(xs)/len(xs); my = sum(ys)/len(ys)
        num = sum((xs[j]-mx)*(ys[j]-my) for j in range(len(xs)))
        den = sum((xs[j]-mx)**2 for j in range(len(xs)))
        if abs(den) < 1e-9:
            a = 0.0
        else:
            a = num/den
        b = my - a*mx
    else:
        ref = max(vals[-1], 1e-9)
        a = line_pct * ref if line_pct is not None else 0.0
        b = vals[0] - a*idx_list[0]
    lo_i = min(idx_list); hi_i = max(idx_list)
    span = max(6, hi_i - lo_i)
    iL = lo_i - 1; iR = lo_i + span
    return [(iL, a*iL + b), (iR, a*iR + b)]

def _detect_flags_and_wedges(highs, lows, closes, volumes, seg_h, seg_l, seg_c, seg_n, n, atr_fw):
    """旗形/楔形持續形態偵測模組"""
    res = []
    _pole = None
    _pole_start = None
    _pole_dir = 0
    _flag_face_start = None
    _face_hi = _face_lo = None
    _c1_flag_ok = True
    _c3_flag_ok = True
    _win = 0
    try:
        from consol_sel import select_face as _sel_face
        _fc_sel = _sel_face(seg_h, seg_l, seg_c, pole_ret=0.08)
        if _fc_sel is not None:
            _flag_face_start = _fc_sel['s']
            _face_hi, _face_lo = _fc_sel['top'], _fc_sel['bot']
            _win = _fc_sel['W']
    except Exception:
        _fc_sel = None

    if _flag_face_start is not None and _flag_face_start >= 4:
        _face_start_price = seg_c[_flag_face_start]
        _dyn_thr = 0.08
        for _p2 in range(_flag_face_start-1, max(0, _flag_face_start-30)-1, -1):
            _move_pct = abs(seg_c[_p2] - _face_start_price) / (_face_start_price or 1e-9)
            if _move_pct >= _dyn_thr:
                _pole_start = _p2
                _pole_dir = 1 if seg_c[_p2] < _face_start_price else -1
                break
        if _pole_start is not None:
            _pole_h_tmp = abs(seg_c[_pole_start] - _face_start_price)
            _flag_width = (_face_hi - _face_lo)
            _c1_flag_ok = _flag_width <= _pole_h_tmp * 1.00
            _fc_end = seg_c[_flag_face_start + min(_win, seg_n-1-_flag_face_start)]
            _fclen = seg_n - _flag_face_start
            if _fclen > 3:
                _fc_end = seg_c[_flag_face_start + min(_win-3, _fclen-3)]
            _prop_move = abs(_fc_end - _face_start_price)
            _c3_flag_ok = (_prop_move <= _flag_width * 0.30) or (_flag_width >= _prop_move)
            _fh = seg_h[_pole_start:_flag_face_start+1]; _fl = seg_l[_pole_start:_flag_face_start+1]
            if _fh and _fl:
                if _pole_dir > 0 and seg_h[_flag_face_start] < max(_fh):
                    _flag_face_start = _fh.index(max(_fh)) + _pole_start
                elif _pole_dir < 0 and seg_l[_flag_face_start] > min(_fl):
                    _flag_face_start = _fl.index(min(_fl)) + _pole_start
            _pole = _flag_face_start

    _pole_h = 0.0
    if _pole is not None and _pole_start is not None:
        _ref0 = seg_c[_pole_start]
        _ref1 = seg_c[_pole]
        _pole_h = abs(_ref1 - _ref0)
    elif _pole is not None and _pole_start is None:
        _pole_h = 0.0

    if _pole is not None and _pole_h > 0:
        _fw_sl = seg_h[_pole:]; _fw_fl = seg_l[_pole:]; _fw_fc = seg_c[_pole:]
        _fw_n = len(_fw_fc)
        def _fw_line(_val):
            _N = len(_val)
            if _N < 2: return None
            _xs = [float(i_) for i_ in range(_N)]; _ys = [float(_val[i_]) for i_ in range(_N)]
            _mx = sum(_xs)/_N; _my = sum(_ys)/_N
            _num = sum((_xs[j]-_mx)*(_ys[j]-_my) for j in range(_N))
            _den = sum((_xs[j]-_mx)**2 for j in range(_N))
            if abs(_den) < 1e-9: return None
            return (_num/_den)/max(_fw_fc[-1], 1e-9)

        _fw_fit_n = max(0, _fw_n - 2)
        _fw_half = max(3, _fw_fit_n // 2)
        _fit_hi = _fw_sl[:_fw_fit_n][-_fw_half:]
        _fit_lo = _fw_fl[:_fw_fit_n][-_fw_half:]
        _r_hi = _fw_line(_fit_hi)
        _r_lo = _fw_line(_fit_lo)
        if (_r_hi is None or _r_lo is None) and _fw_n >= 3:
            _fw_half = max(3, _fw_n // 2)
            _r_hi = _fw_line(_fw_sl[-_fw_half:])
            _r_lo = _fw_line(_fw_fl[-_fw_half:])
        _fw_pk, _fw_tr = find_pivots(_fw_sl, _fw_fl, 3, span=_fw_n)
        _fw_diff = abs((_r_hi or 0) - (_r_lo or 0))

        if _r_hi is not None and _r_lo is not None:
            _same_sign_up = _r_hi > 0 and _r_lo > 0
            _same_sign_dn = _r_hi < 0 and _r_lo < 0
            _slope_avg = ((_r_hi or 0) + (_r_lo or 0)) / 2.0
            _slope_abs_max = 0.010
            _too_steep = abs(_slope_avg) > _slope_abs_max
            _par_abs_tol = 0.0012
            _par_tol = 0.10
            _par_ok = (_fw_diff < _par_abs_tol) or (_fw_diff <= _par_tol * max(abs(_r_hi), abs(_r_lo), 1e-9))
            _fw_converge_close = abs(_r_hi) > abs(_r_lo)
            _fw_converge_open = abs(_r_hi) < abs(_r_lo)

            if (not _too_steep) and _par_ok:
                _up_flag = _pole_dir > 0
                _fw_ref0 = seg_c[_pole] if _pole is not None else seg_c[-1]
                _price_above_pole = seg_c[-1] > _fw_ref0
                _flag_ok = not ((not _up_flag) and _price_above_pole)
                if _flag_ok and _fw_fc is not None and len(_fw_fc) >= 3:
                    _fs_hi = max(_fw_sl); _fs_lo = min(_fw_fl)
                    _fs_start = _fw_fc[0]
                    _fs_end = _fw_fc[-1]
                    _fs_amp = _fs_hi - _fs_lo
                    _fs_move = abs(_fs_end - _fs_start)
                    _fs_drawdown = 0.0
                    _fs_run_hi = _fw_sl[0]
                    for _k, _vv in enumerate(_fw_sl):
                        _fs_run_hi = max(_fs_run_hi, _vv)
                        _fs_drawdown = max(_fs_drawdown, _fs_run_hi - _fw_fc[_k])
                    _dd_thresh = max(_pole_h * 0.03, atr_fw * 0.5)
                    _had_drawdown = _fs_drawdown >= _dd_thresh
                    _amp_gt_move = _fs_amp > _fs_move
                    if not (_had_drawdown or _amp_gt_move):
                        _flag_ok = False
                if _flag_ok and _c1_flag_ok and _c3_flag_ok:
                    _f_up = max(_fw_sl[:-1]) if len(_fw_sl) >= 2 else max(_fw_sl)
                    _f_dn = min(_fw_fl[:-1]) if len(_fw_fl) >= 2 else min(_fw_fl)
                    _bk = _f_up if _up_flag else _f_dn
                    _tg = _bk + _pole_h if _up_flag else _bk - _pole_h
                    _tg2 = _bk + 1.5*_pole_h if _up_flag else _bk - 1.5*_pole_h
                    _st = _bk - atr_fw*1.0 if _up_flag else _bk + atr_fw*1.0
                    _rr_f = abs(_tg - _bk) / (abs(_bk - _st) + 1e-9)
                    _trend_txt = "上漲中繼" if _up_flag else "下跌中繼"
                    _des = "上漲旗形" if _up_flag else "下跌旗形"
                    _pn_f = min(len(_fw_pk), len(_fw_tr)) + 1
                    _ex_f = _pn_f >= 4
                    _pos_f = "衰竭[WARN]第%d段整理"%_pn_f if _ex_f else "趨勢內第%d段整理"%_pn_f
                    _done_f = None
                    if volumes and len(volumes) >= 6:
                        _avg5 = sum(volumes[-6:-1] or [0])/5
                        _bk_dist = (seg_c[-1]-_bk) if _up_flag else (_bk-seg_c[-1])
                        _done_f = (_avg5 > 0 and volumes[-1] > _avg5*1.5 and
                                   _bk_dist > atr_fw*0.5)
                    _off = n - seg_n
                    _up_pts = [(i_+_off, seg_h[i_]) for i_ in _fw_pk] if _fw_pk else []
                    _dn_pts = [(i_+_off, seg_l[i_]) for i_ in _fw_tr] if _fw_tr else []
                    _up_idx = [i_+_off for i_ in _fw_pk]; _up_val = [seg_h[i_] for i_ in _fw_pk]
                    _dn_idx = [i_+_off for i_ in _fw_tr]; _dn_val = [seg_l[i_] for i_ in _fw_tr]
                    _fit_upper = _line_two_pts(_up_idx, _up_val, _r_hi)
                    _fit_lower = _line_two_pts(_dn_idx, _dn_val, _r_lo)
                    res.append({"type": _des, "dir": _trend_txt,
                                "note": f"旗杆{_pole_h/seg_c[-1]*100:.0f}%, 旗面平行(上{_r_hi*100:+.2f}/下{_r_lo*100:+.2f}%/根), 量幅→{_tg:.0f} [{_pos_f}]",
                                "breakout": round(_bk, 2),
                                "measured_move": round(_pole_h, 2),
                                "target": round(_tg, 2), "target2": round(_tg2, 2),
                                "stop": round(_st, 2), "rr": round(_rr_f, 2),
                                "touches_hi": len(_fw_pk), "touches_lo": len(_fw_tr),
                                "upper_touch_points": _up_pts,
                                "lower_touch_points": _dn_pts,
                                "upper_line": _fit_upper,
                                "lower_line": _fit_lower,
                                "done": _done_f,
                                "confirm": "1bar" if _done_f else ("pending" if _ex_f else "pending"),
                                "position": _pn_f, "exhausted": _ex_f,
                                "status": "收斂中"})
            elif (_same_sign_up or _same_sign_dn):
                _rise_w = _same_sign_up and _fw_converge_close
                _fall_w = _same_sign_dn and _fw_converge_open
                if _rise_w or _fall_w:
                    _H_chan = max(seg_h[_pole:]) - min(seg_l[_pole:])
                    _off = n - seg_n
                    _pw = 3
                    _wbase = max(0, _pole - _pw)
                    _wpk, _wtr = find_pivots(seg_h[_wbase:], seg_l[_wbase:], _pw,
                                              span=max(6, len(seg_h[_wbase:])))
                    _wup = [(i_+_wbase+_off, seg_h[i_+_wbase]) for i_ in _wpk] if _wpk else []
                    _wdn = [(i_+_wbase+_off, seg_l[i_+_wbase]) for i_ in _wtr] if _wtr else []
                    _up_idx = [i_+_wbase+_off for i_ in _wpk]; _up_val = [seg_h[i_+_wbase] for i_ in _wpk]
                    _dn_idx = [i_+_wbase+_off for i_ in _wtr]; _dn_val = [seg_l[i_+_wbase] for i_ in _wtr]
                    _fit_upper = _line_two_pts(_up_idx, _up_val, _r_hi)
                    _fit_lower = _line_two_pts(_dn_idx, _dn_val, _r_lo)
                    last_w_idx = len(seg_c) - 1 + _off
                    def _eval_line(line_pts, cur_x):
                        if not line_pts or len(line_pts) < 2: return None
                        x0, y0 = line_pts[0]; x1, y1 = line_pts[1]
                        dx = x1 - x0
                        if abs(dx) < 1e-9: return y0
                        return y0 + (y1 - y0) / dx * (cur_x - x0)

                    _u_curr = _eval_line(_fit_upper, last_w_idx)
                    _l_curr = _eval_line(_fit_lower, last_w_idx)

                    _chan_min = min(seg_l[_pole:]) if len(seg_l[_pole:]) > 0 else min(seg_l)
                    _chan_max = max(seg_h[_pole:]) if len(seg_h[_pole:]) > 0 else max(seg_h)
                    if _u_curr is not None:
                        if _u_curr < _chan_min or _u_curr > _chan_max * 1.15:
                            _u_curr = max(_fw_sl[-2:]) if len(_fw_sl) >= 2 else _fw_sl[-1]
                    if _l_curr is not None:
                        if _l_curr > _chan_max or _l_curr < _chan_min * 0.85:
                            _l_curr = min(_fw_fl[-2:]) if len(_fw_fl) >= 2 else _fw_fl[-1]

                    if _rise_w:
                        _wt, _wd = "上升楔形", "看跌(下跌可能)"
                        _bk = _l_curr if _l_curr is not None else _fw_fl[-1] * (1 - 0.03)
                        _tg = max(1.0, _bk - _H_chan); _tg2 = max(1.0, _bk - 1.5*_H_chan); _st = _bk + atr_fw
                    else:
                        _wt, _wd = "下降楔形", "看漲(反彈可能)"
                        _bk = _u_curr if _u_curr is not None else _fw_sl[-1] * (1 + 0.03)
                        _tg = _bk + _H_chan; _tg2 = _bk + 1.5*_H_chan; _st = max(1.0, _bk - atr_fw)
                    _rr_w = abs(_tg - _bk)/(abs(_bk - _st) + 1e-9)
                    _done_w = None
                    if volumes and len(volumes) >= 6:
                        _avg5 = sum(volumes[-6:-1] or [0])/5
                        if _rise_w:
                            _wk_dist = _bk - seg_c[-1]
                        else:
                            _wk_dist = seg_c[-1] - _bk
                        _done_w = (_avg5 > 0 and volumes[-1] > _avg5*1.5 and
                                   _wk_dist > atr_fw*0.5)
                    res.append({"type": _wt, "dir": _wd,
                                "note": f"上下線皆{('上傾' if _rise_w else '下傾')}但{('上>下' if _rise_w else '下>上')}收斂末段→反轉, 通道寬{_H_chan:.0f} 量幅→{_tg:.0f}爆量確認",
                                "breakout": round(_bk, 2),
                                "measured_move": round(_H_chan, 2),
                                "target": round(_tg, 2), "target2": round(_tg2, 2),
                                "stop": round(_st, 2), "rr": round(_rr_w, 2),
                                "upper_touch_points": _wup,
                                "lower_touch_points": _wdn,
                                "upper_line": _fit_upper,
                                "lower_line": _fit_lower,
                                "done": _done_w, "confirm": "1bar" if _done_w else "pending",
                                "status": "收斂中"})
    return res

def _detect_rectangles(highs, lows, closes, seg_h, seg_l, seg_c, seg_n, n, uptrend, atr_mult):
    """矩形/箱體持續形態偵測模組"""
    res = []
    if seg_n < 20:
        return res
    _rwin = 3
    _rpk, _rtr = find_pivots(seg_h, seg_l, _rwin, span=len(seg_h))
    _rpk = [i_ for i_ in _rpk if i_ < len(seg_h)-3]
    _rtr = [i_ for i_ in _rtr if i_ < len(seg_h)-3]
    _ph = [seg_h[i] for i in _rpk]; _pl = [seg_l[i] for i in _rtr]
    if len(_ph) >= 2 and len(_pl) >= 2:
        _sph = sorted(_ph); _spl = sorted(_pl)
        _k = min(3, len(_sph)); _box_top = sum(_sph[-_k:])/_k
        _k2 = min(3, len(_spl)); _box_bot = sum(_spl[:_k2])/_k2
        _box_mid = (_box_top + _box_bot) / 2
        H_ = _box_top - _box_bot
        _atr_b = _atr14(highs, lows, closes)
        tol = max(_atr_b * 0.5, _box_mid * 0.003)
        th_hi = sum(1 for i_ in _rpk if abs(seg_h[i_]-_box_top) <= tol)
        th_lo = sum(1 for i_ in _rtr if abs(seg_l[i_]-_box_bot) <= tol)

        def _level_r(_idx, _val, _box):
            _xy = [(i_, _val[i_]) for i_ in _idx if abs(_val[i_]-_box) <= tol*2]
            if len(_xy) < 2: return 0.0
            _xs = [a for a, _ in _xy]; _ys = [b for _, b in _xy]
            _mx = sum(_xs)/len(_xs); _my = sum(_ys)/len(_ys)
            _num = sum((_xs[j]-_mx)*(_ys[j]-_my) for j in range(len(_xs)))
            _den = sum((_xs[j]-_mx)**2 for j in range(len(_xs)))
            if abs(_den) < 1e-9: return 0.0
            _a = _num / _den
            return _a / _box

        r_hi = _level_r(_rpk, seg_h, _box_top)
        r_lo = _level_r(_rtr, seg_l, _box_bot)
        _horizontal = abs(r_hi) < 0.004 and abs(r_lo) < 0.004
        _touch_ok = (th_hi >= 3 and th_lo >= 2) or (th_hi >= 2 and th_lo >= 3)
        if _touch_ok and _horizontal and H_/_box_mid > 0.04:
            _all_touch_idx = [i_ for i_ in _rpk if abs(seg_h[i_]-_box_top) <= tol]
            _all_touch_idx += [i_ for i_ in _rtr if abs(seg_l[i_]-_box_bot) <= tol]
            _entered_from_bottom = None
            _full_c = closes
            _inbox_end = None
            for _j in range(len(_full_c)-1, -1, -1):
                if _full_c[_j] <= _box_top and _full_c[_j] >= _box_bot:
                    _inbox_end = _j
                    break
            if _inbox_end is not None:
                for _j in range(_inbox_end, -1, -1):
                    if _full_c[_j] > _box_top:
                        _entered_from_bottom = False
                        break
                    if _full_c[_j] < _box_bot:
                        _entered_from_bottom = True
                        break
            if _entered_from_bottom is None:
                _entered_from_bottom = uptrend
            _ttype = "矩形頂(Top)" if _entered_from_bottom else "矩形底(Bottom)"
            _reversal = True

            _bias = "unknown"
            _partial_note = ""
            if _rtr and _rpk:
                _last_lo_i = _rtr[-1]; _last_hi_i = _rpk[-1]
                _last_lo = seg_l[_last_lo_i]; _last_hi = seg_h[_last_hi_i]
                if _last_lo > _box_bot + tol and _last_lo_i > _last_hi_i:
                    _bias = "up"; _partial_note = "部分下降→上破率高"
                elif _last_hi < _box_top - tol and _last_hi_i > _last_lo_i:
                    _bias = "down"; _partial_note = "部分上升→下破率高"
            if _bias == "unknown":
                _thr = atr_mult * _atr_b
                if seg_c[-1] > _box_top + _thr:
                    _bias = "up"; _partial_note = "已突破上緣"
                elif seg_c[-1] < _box_bot - _thr:
                    _bias = "down"; _partial_note = "已跌破下緣"

            _up = (_bias == "up")
            if _bias == "unknown":
                _bk = None; _tg = None; _tg2 = None; _st = None; _rr = None
                _dir_txt = "方向未定(等突破確認)"
            else:
                if _up:
                    _bk = _box_top; _tg = _bk + H_; _tg2 = _bk + 1.5*H_; _st = _bk - 0.5*H_
                else:
                    _bk = _box_bot; _tg = _bk - H_; _tg2 = _bk - 1.5*H_; _st = _bk + 0.5*H_
                _rr = (abs(_tg - _bk)) / (abs(_bk - _st) + 1e-9)
                _dir_txt = "往上突破機率高" if _up else "往下突破機率高"

            _box_region_start = len(_full_c) - 1
            for _j in range(len(_full_c)-1, -1, -1):
                if _full_c[_j] <= _box_top and _full_c[_j] >= _box_bot:
                    _box_region_start = _j
                else:
                    break
            if _box_region_start > 10:
                _pre_h = highs[:_box_region_start]; _pre_l = lows[:_box_region_start]; _pre_c = closes[:_box_region_start]
                _pn, _ex = _trend_position(_pre_h, _pre_l, _pre_c, up=_up) if _bias != "unknown" else (1, False)
            else:
                _pn, _ex = 1, False
            _pt = "衰竭風險(第%d個箱)"%_pn if _ex else "趨勢內第%d個箱"%_pn
            _bb = "" if _bk is None else f"/突破{_bk:.2f}/量幅→{_tg:.0f}"

            _off_r = n - seg_n
            _rup_pts = [(i_+_off_r, seg_h[i_]) for i_ in _rpk] if _rpk else []
            _rdn_pts = [(i_+_off_r, seg_l[i_]) for i_ in _rtr] if _rtr else []
            elem = {"type": "矩形整理", "dir": _dir_txt,
                    "note": f"箱體 {_box_bot:.1f}~{_box_top:.1f}, 高{H_/_box_mid*100:.1f}% {_partial_note} 觸點{th_hi}↑/{th_lo}↓ 水平({r_hi*100:+.2f}/{r_lo*100:+.2f}%/根) {_pt}{_bb}",
                    "box_top": round(_box_top, 2), "box_bottom": round(_box_bot, 2),
                    "bias_dir": _bias, "ttype": _ttype, "reversal": _reversal,
                    "horizontal": _horizontal, "r_hi": round(r_hi, 5), "r_lo": round(r_lo, 5),
                    "touches_hi": th_hi, "touches_lo": th_lo, "position": _pn, "exhausted": _ex,
                    "upper_touch_points": _rup_pts,
                    "lower_touch_points": _rdn_pts,
                    "breakout": (None if _bk is None else round(_bk, 2)),
                    "_dir_up": _up, "_bias": _bias}
            if _bk is not None:
                elem["measured_move"] = round(H_, 2)
                elem["target"] = round(_tg, 2); elem["target2"] = round(_tg2, 2)
                elem["stop"] = round(_st, 2); elem["rr"] = round(_rr, 2)
                elem["confirm"] = "pending"
            res.append(elem)
    return res

def _detect_triangles_and_broadening(highs, lows, closes, seg_h, seg_l, seg_c, seg_n, n, uptrend):
    """三角形與喇叭形(擴大三角)持續/反轉形態偵測模組"""
    res = []
    if seg_n < 24:
        return res
    win = 3
    peaks, troughs = find_pivots(seg_h, seg_l, win, span=len(seg_h))
    pts = list(zip(peaks, [seg_h[i] for i in peaks]))
    trs = list(zip(troughs, [seg_l[i] for i in troughs]))

    def slope_line(pairs):
        if len(pairs) < 2: return None
        xs = [i for i, _ in pairs]; ys = [y for _, y in pairs]
        mx = sum(xs)/len(xs); my = sum(ys)/len(ys)
        num = sum((xs[i]-mx)*(ys[i]-my) for i in range(len(xs)))
        den = sum((xs[i]-mx)**2 for i in range(len(xs)))
        if abs(den) < 1e-9: return None
        a = num / den; b = my - a * mx
        _atr = _atr14(highs, lows, closes)
        tol = _atr * 0.75
        touches = _touch_count(pairs, a, b, tol)
        return (a, b, touches)

    sl_hi = slope_line(pts)
    sl_lo = slope_line(trs)
    if sl_hi and sl_lo:
        a_hi, b_hi, th_hi = sl_hi; a_lo, b_lo, th_lo = sl_lo
        ref = max(seg_c[-1], 1e-9)
        r_hi = a_hi / ref; r_lo = a_lo / ref
        _slope_ratio = abs(r_hi) / max(abs(r_lo), 1e-9)
        sym = (r_hi < -0.0008) and (r_lo > 0.0008) and (0.25 <= _slope_ratio <= 4.0)
        asc = (r_lo > 0.002) and (abs(r_hi) <= 0.0025)
        desc = (r_hi < -0.002) and (abs(r_lo) <= 0.0025)
        too_steep = abs(r_hi) > 0.025 or abs(r_lo) > 0.025
        touch_ok = (th_hi >= 3 and th_lo >= 3) or (th_hi >= 2 and th_lo >= 2 and (th_hi + th_lo) >= 4)

        if (sym or asc or desc) and not too_steep and touch_ok:
            x_first = min(pts[0][0], trs[0][0]) if (pts and trs) else 0
            U_left = a_hi * x_first + b_hi
            L_left = a_lo * x_first + b_lo
            H = max(abs(U_left - L_left), ref * 0.01)
            last_i = len(seg_c) - 1
            U_curr = a_hi * last_i + b_hi
            L_curr = a_lo * last_i + b_lo

            if sym:
                ttype = "對稱三角形"
                trend_txt = "沿原方向突破機率高"
                if uptrend:
                    bk = U_curr
                    up = True
                else:
                    if seg_c[-1] >= U_curr:
                        bk = U_curr
                        up = True
                    elif seg_c[-1] <= L_curr:
                        bk = L_curr
                        up = False
                    else:
                        bk = U_curr
                        up = True
            elif desc:
                ttype = "下降三角形"; trend_txt = "跌破風險高"
                bk = L_curr
                up = False
            elif asc:
                ttype = "上升三角形"; trend_txt = "沿原方向突破機率高"
                bk = U_curr
                up = True
            else:
                ttype = "對稱三角形"
                trend_txt = "沿原方向突破機率高"
                bk = U_curr if uptrend else L_curr
                up = uptrend

            measured_move = H
            if up:
                target = bk + H; target2 = bk + 1.5 * H; stop = bk - 0.5 * H
            else:
                target = bk - H; target2 = bk - 1.5 * H; stop = bk + 0.5 * H
            rr = (abs(target - bk)) / (abs(bk - stop) + 1e-9)
            base_note = (f"上線下傾阻力({r_hi*100:+.2f}%/根), 水平支撐, 收斂中" if desc else
                       f"{ttype}, 上{slope_read(r_hi)}/下{slope_read(r_lo)}, 收斂")
            pos_num, exhausted = _trend_position(highs, lows, closes, up=not desc)
            pos_txt = "衰竭風險(第%d個整理)" % (pos_num) if exhausted else "趨勢內第%d個整理" % (pos_num)
            already_past = (seg_c[-1] > bk) if up else (seg_c[-1] < bk)
            status = "已突破(收斂結束)" if already_past else "收斂中"
            _off_t = n - seg_n
            _denom = a_hi - a_lo
            if abs(_denom) > 1e-9:
                x_apex_local = (b_lo - b_hi) / _denom
                y_apex = a_hi * x_apex_local + b_hi
                x_apex_global = x_apex_local + _off_t
            else:
                x_apex_global = None
                y_apex = None

            _tp_up = [(i_+_off_t, seg_h[i_]) for i_ in peaks] if peaks else []
            _tp_dn = [(i_+_off_t, seg_l[i_]) for i_ in troughs] if troughs else []
            res.append({"type": ttype, "dir": trend_txt,
                        "note": f"{base_note}→{trend_txt}, 觸點{th_hi}↑/{th_lo}↓, 量幅目標→{target:.0f}"+(f" [[WARN]{pos_txt}]" if exhausted else f" [{pos_txt}]"),
                        "breakout": round(bk, 2),
                        "measured_move": round(measured_move, 2),
                        "target": round(target, 2), "target2": round(target2, 2),
                        "stop": round(stop, 2), "rr": round(rr, 2),
                        "touches_hi": th_hi, "touches_lo": th_lo,
                        "upper_touch_points": _tp_up,
                        "lower_touch_points": _tp_dn,
                        "apex_idx": (round(x_apex_global, 1) if x_apex_global is not None else None),
                        "apex_price": (round(y_apex, 2) if y_apex is not None else None),
                        "upper_slope": round(r_hi, 5),
                        "lower_slope": round(r_lo, 5),
                        "confirm": "1bar", "_dir_up": up,
                        "position": pos_num, "exhausted": exhausted, "status": status})

        diverge = r_hi > 0.003 and r_lo < -0.003
        not_steep = abs(r_hi) < 0.012 and abs(r_lo) < 0.012
        if diverge and not_steep:
            res.append({"type": "喇叭形(擴大三角)", "dir": "反轉預警[WARN](機械突破易受挫)",
                        "note": f"上線向上({r_hi*100:+.2f}%/根) 下線向下({r_lo*100:+.2f}%/根), 波幅放大→高波動變盤前奏, 勿追突破",
                        "breakout": round(seg_c[-1], 2)})
    return res

def _apply_continuation_confirmation(res, highs, lows, closes, volumes, seg_h, seg_l, seg_c, atr_mult, vol_mult):
    """放量突破確認與假突破識別"""
    def _surge():
        if not volumes or len(volumes) < 6: return None
        v = volumes[-1] or 0
        avg5 = sum(volumes[-6:-1] or [0]) / 5
        return (avg5 > 0 and v > avg5 * vol_mult)

    surge = _surge()
    _atr_all = _atr14(highs, lows, closes)
    for e in res:
        bk = e.get('breakout')
        _t_ = e.get('type', '')
        if ('measured_move' in e and bk is not None and seg_c
                and '旗形' not in _t_ and '楔形' not in _t_):
            up = e.get('_dir_up', True)
            thr = atr_mult * _atr_all
            is_rect = (e.get('type') == '矩形整理')
            dist = (seg_c[-1] - bk) if up else (bk - seg_c[-1])
            strong = dist >= thr
            crossed = seg_c[-1] > bk if up else seg_c[-1] < bk
            prev_out = (seg_c[-2] > bk) if (up and len(seg_c) >= 2) else (seg_c[-2] < bk if (not up and len(seg_c) >= 2) else False)
            confirm = '2bar' if (crossed and prev_out) else ('1bar' if crossed else 'pending')
            abort = 0
            _h_, _l_, _c_ = seg_h[-1], seg_l[-1], seg_c[-1]
            weak_close = (_c_ <= (_h_+_l_)/2) if e.get('_dir_up', True) else (_c_ >= (_h_+_l_)/2)
            if weak_close and crossed:
                abort += 1
            if surge is True:
                move_pct = abs(seg_c[-1]-seg_c[-2])/seg_c[-2]*100 if len(seg_c) >= 2 else 0
                if move_pct < 1.0:
                    abort += 1
            if crossed and not strong:
                abort += 1
            if is_rect:
                _bt = e.get('box_top'); _bb = e.get('box_bottom')
                if _bt and _bb:
                    _in_box = (_c_ >= _bb and _c_ <= _bt)
                    if crossed and _in_box:
                        abort += 1
                _bias = e.get('_bias')
                if _bias in ('up', 'down'):
                    if (_bias == 'up') == up:
                        abort = max(0, abort - 1)
                    else:
                        abort += 1
                e['retest_ok'] = None
            e['abort_score'] = abort
            e['confirm'] = confirm
            e['break_ok'] = strong and (confirm in ('1bar', '2bar'))
            e['_atr14'] = round(_atr_all, 3)
            e['done'] = strong and (surge is not False) and (abort < 2)
            e['done_vol'] = surge
            if e['done']:
                _tgt = e.get('target')
                _target_met = False
                if _tgt is not None:
                    _target_met = (seg_c[-1] >= _tgt) if up else (seg_c[-1] <= _tgt)
                e['target_met'] = _target_met
                if _target_met:
                    e['status'] = "量幅目標已達成(防出貨/不宜追高)"
                else:
                    e['status'] = "已突破·放量確認"
            elif crossed:
                if abort >= 2:
                    e['status'] = "穿越未確認([WARN]假突破風險)"
                else:
                    e['status'] = "試圖突破(待量能/穿越確認)"
            else:
                e['status'] = "收斂中"
            if e.get('_bias') == 'unknown' and crossed and strong:
                e['bias_dir'] = up and 'up' or 'down'
                e['dir'] = ('往上突破機率高' if up else '往下突破機率高') + '(突破確認)'
            if abort >= 2:
                e['note'] += ' [WARN]假突破預警(信心降)'
            continue

        crossed = False
        if bk and seg_c:
            _d = e.get('dir', '')
            if '看跌' in _d or '跌破' in _d or '下跌' in _d:
                crossed = seg_c[-1] < bk
            else:
                crossed = seg_c[-1] > bk
        e['done'] = crossed and (surge is not False)
        e['done_vol'] = surge
        if '旗形' in _t_ or '楔形' in _t_:
            e['status'] = "已突破·放量確認" if e['done'] else ("試圖突破(待放量)" if crossed else "收斂中")

def _apply_fractal_exhaustion_and_position(res, closes):
    """分形衰竭與位置語意後處理"""
    import statistics as _st
    _med50 = _st.median(closes[-50:]) if len(closes) >= 50 else _st.median(closes)
    _p80 = sorted(closes[-50:])[int(len(closes[-50:])*0.8)] if len(closes) >= 50 else max(closes)
    for _e in res:
        _ex_f = (_e.get('exhausted') is True) or ('衰竭' in _e.get('note', '')) or (_e.get('position', 0) >= 4)
        _e['fractal_exhaustion'] = bool(_ex_f)
        _bk_val = _e.get('breakout')
        _cur = closes[-1] if len(closes) else _bk_val
        _low_pole = _e.get('box_bottom') if _e.get('box_bottom') else (_bk_val*0.9 if _bk_val else _cur*0.9)
        if _bk_val is not None and _low_pole is not None:
            _pole_hi = (_low_pole >= _med50)
            _cur_top = (_cur >= _p80)
            if _pole_hi and _cur_top:
                _e['position_semantics'] = 'high_consolidation'
            elif not _pole_hi and _cur >= _med50:
                _e['position_semantics'] = 'low_start'
            else:
                _e['position_semantics'] = 'normal'
        else:
            _e['position_semantics'] = 'normal'
        _pen = 0
        if _e['fractal_exhaustion']:
            _pen += 1
        if _e.get('position_semantics') == 'high_consolidation':
            _pen += 1
        _e['grade_penalty'] = _pen

# ─────────── 持續形態 (萃取墨菲第六章: 三角/旗形/矩形/楔形) ───────────
def detect_continuation(highs, lows, closes, volumes=None, window=5, lookback=40,
                        params=None):
    """
    偵測持續形態: 旗形/三角旗形、矩形、三角形(對稱/上升/下降)、楔形
    核心: 形態發生在主趨勢中段, 完成後沿原方向放量突破
    volumes: 可選, 提供時對每個形態補 `done`(收盤穿越breakout且突破日放量>近5日均量×1.2)
    無 volumes 時 done 僅依收盤穿越(放量語法為 None, 消費者自行謹慎)
    params: 可選 dict, 依行情切換確認門檻(研究 rectangle_continuation_upgrade.md 議題8)
        {"atr_mult": 0.5|0.75,   # 突破距離門檻(ATR倍率); 台股日線0.5, 加密4h建議0.75
         "vol_mult": 1.2|1.3,   # 放量門檻(近5日均量倍率)
         "tf": "daily"|"4h",}   # 供結構過濾標註
    回傳 list of {type, dir, note, breakout, done?, done_vol?}
    矩形(2026-08-25 升級, research/rectangle_continuation_upgrade.md):
        bias_dir/ttype/reversal/box_top/box_bottom/measured_move(target 系列)/touches/r/horizontal
    """
    _p = params or {}
    _atr_mult = _p.get("atr_mult", 0.5)
    _vol_mult = _p.get("vol_mult", 1.2)
    n = len(closes)
    if n < lookback: lookback = n
    seg_h = highs[-lookback:]; seg_l = lows[-lookback:]; seg_c = closes[-lookback:]
    seg_n = len(seg_c)
    
    half = max(5, seg_n // 3)
    first_ret = (seg_c[half-1] - seg_c[0]) / seg_c[0] if seg_c[0] else 0
    uptrend = first_ret > 0
    _atr_fw = _atr14(highs, lows, closes)

    res = []
    # 1. 旗形與楔形
    res.extend(_detect_flags_and_wedges(highs, lows, closes, volumes, seg_h, seg_l, seg_c, seg_n, n, _atr_fw))
    # 2. 矩形整理
    res.extend(_detect_rectangles(highs, lows, closes, seg_h, seg_l, seg_c, seg_n, n, uptrend, _atr_mult))
    # 3. 三角形與擴大形態
    res.extend(_detect_triangles_and_broadening(highs, lows, closes, seg_h, seg_l, seg_c, seg_n, n, uptrend))
    # 4. 放量突破與假突破語義
    _apply_continuation_confirmation(res, highs, lows, closes, volumes, seg_h, seg_l, seg_c, _atr_mult, _vol_mult)
    # 5. 分形衰竭與位置語義
    _apply_fractal_exhaustion_and_position(res, closes)
    return res

def slope_read(a):
    """把斜率翻譯成文字(供 note 用)"""
    if a is None: return "N/A"
    if a>0.005: return "上傾"
    if a<-0.005: return "下傾"
    return "近平"

# ─────────── 反轉確認總入口 ───────────
def analyze_reversal(highs, lows, closes, volumes):
    """整合所有反轉形態偵測, 回傳最有信心的結果"""
    results=[]
    hs=detect_hs(highs,lows,closes,volumes,return_details=True)
    if hs[0]: results.append({"type":hs[0],"neck":hs[1],"target":hs[2],"done":hs[3],"note":hs[4],"details":hs[5]})
    db=detect_double(highs,lows,closes,volumes,return_details=True)
    if db[0]: results.append({"type":db[0],"neck":db[1],"target":db[2],"done":db[3],"note":db[4],"details":db[5]})
    return results

# ─────────── Kelly 倉位管理 + 風控 (萃取 ai-trading-agent 精華) ───────────
def kelly_position(winrate, avg_win, avg_loss):
    """
    Kelly 公式: f* = (p*b - q) / b  其中 b=勝損比(avg_win/avg_loss), p=勝率, q=1-p
    回傳 Kelly 比例 + 建議倉位(半 Kelly 保守法)
    """
    if avg_win<=0 or avg_loss<=0 or not (0<winrate<1):
        return {"kelly":None,"half_kelly":None,"note":"資訊不足"}
    b = avg_win/avg_loss
    q = 1-winrate
    kelly = (winrate*b - q)/b
    # 半 Kelly 是常見的風險保守做法, 控制在 0-20%
    half_kelly = max(0.0, min(kelly/2, 0.20))
    return {"kelly": round(kelly,4), "half_kelly": round(half_kelly,4),
            "note": "建議以半Kelly的百分比分配單一標的倉位(上限20%)"}

def risk_reward(stop_loss_pct, target_pct):
    """風險報酬比: 用停損%與目標%衡量這筆交易值不值得"""
    if stop_loss_pct<=0: return None
    return round(target_pct/stop_loss_pct, 2)

def position_sizing(capital, entry, stop, target, risk_pct=0.02):
    """
    固定風險比例倉位: 每筆只承受 capital*risk_pct 的損失
    回傳 股數/投入金額/潛在報酬/風險報酬比
    """
    risk_amount = capital*risk_pct
    if entry<=stop: return {"error":"停損位需低於進場價(做多)"}
    per_share_risk = entry-stop
    shares = int(risk_amount/per_share_risk)
    invest = shares*entry
    if target and target>entry:
        potential = (target-entry)*shares
        rr = (target-entry)/per_share_risk
    else:
        potential=None; rr=None
    return {"shares":shares,"invest":round(invest,0),
            "risk_amount":round(risk_amount,0),
            "potential_profit":round(potential,0) if potential else None,
            "risk_reward":rr, "risk_pct":risk_pct}

if __name__=="__main__":
    # 快速測試
    highs=[100,105,110,108,112,115,118,116,114,117,119,122,125,128,132,135,138,140,142,145,143,141,139,137,135]
    lows =[99,104,109,107,111,114,113,115,113,116,118,121,124,127,131,134,137,139,141,144,142,140,138,136,134]
    closes=[100.5,104.5,109.5,107.5,111.5,114.5,113.5,115.5,113.5,116.5,118.5,121.5,124.5,127.5,131.5,134.5,137.5,139.5,141.5,144.5,142.5,140.5,138.5,136.5,134.5]
    vols=[1000]*25
    print("反轉形態測試:", analyze_reversal(highs,lows,closes,vols))
    print("進階支撐壓力:", support_resistance_advanced(highs,lows,closes))


# 向後相容別名導出
detect_continuation_patterns = detect_continuation
detect_reversal_patterns = analyze_reversal

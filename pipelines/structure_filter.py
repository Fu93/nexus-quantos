#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / structure_filter.py
「結構學確認」模組 — 流水線階段3

職責: 對「已通過多週期方向共振」的候選, 做完整 K 線結構確認:
  [OK] 健康結構加分: 上升旗形/三角突破 / 突破後回踩 / 多頭吞沒
  [FAIL] 危險結構剔除或扣分: 頭肩頂 / 雙重頂 / 頂部十字星/射擊之星 / 跌破關鍵支撐

硬性排除規則(流水線階段1也用, 但這裡對候選做完整版):
  - 爆量長黑 (跌>3% 且 量>1.5x5日均量)
  - 跳空跌破平台
  - 跌破季線且3天站不回
  - 週KD死叉 (中期趨勢濾網)

純標準庫, 整合 patterns.py 的形態偵測。
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import patterns as pt


def fvg_zone(h, l, c, lookback=200, min_gap_pct=None, need_active=True):
    """偵測失衡缺口(Fair Value Gap, TV台灣版研究#4)。
    3根K線失衡: 看漲FVG = 第3根low > 第1根high(跳空上漲); 看跌FVG = 第3根high < 第1根low。
    價格傾向回填這些缺口(高品質進場/目標帶)。
    回傳 list of dict: {side, top, bottom, formed_idx, filled} 由新到舊。
    filled: 後續K是否已填補(Wick模式: 後續K影線探入FVG範圍即算填補, 反應快)。
    need_active=True(預設): 只回傳未填補(活性)缺口, 供進場強化。
    min_gap_pct: 最小缺口寬度(現價% )過濾雜訊, None則取 0.2*ATR近似或0.1%。"""
    try:
        if len(h) < 6 or len(l) < 6 or len(c) < 6:
            return []
        n = min(lookback, len(h))
        hh, ll, cc = h[-n:], l[-n:], c[-n:]
        # ATR近似當缺口下限(filter過窄雜訊)
        try:
            _atr = sum(max(hh[i], ll[i-1]) - min(hh[i-1], ll[i-1]) for i in range(2, min(15, len(hh)))) / max(1, (min(15, len(hh))-2))
        except Exception:
            _atr = 0
        thr = (min_gap_pct or 0.2) * (cc[-1] / 100.0) if min_gap_pct else max(_atr * 0.25, cc[-1]*0.001)
        zones = []
        for i in range(2, len(hh)):
            # 看漲FVG: 當根low > 前前根high
            if ll[i] > hh[i-2] and (ll[i] - hh[i-2]) >= thr:
                _top, _bot = ll[i], hh[i-2]
                # 填補判定(Wick): 形成後任一根K影線探入缺口範圍
                _is_mitigated = False
                _max_fill_pct = 0.0
                for j in range(i+1, min(len(hh), i+60)):
                    # 計算回填深度
                    if hh[j] > _bot and ll[j] < _top:
                        _fill = (min(_top, hh[j]) - max(_bot, ll[j])) / (_top - _bot)
                        _max_fill_pct = max(_max_fill_pct, _fill)
                    if _max_fill_pct >= 0.95: # 視為完全填補
                        _is_mitigated = True; break
                
                if not (need_active and _is_mitigated):
                    zones.append({
                        'side': 'bull', 'top': _top, 'bottom': _bot, 
                        'formed_idx': i, 'mitigated': _is_mitigated,
                        'fill_pct': round(_max_fill_pct * 100, 1)
                    })
            # 看跌FVG: 當根high < 前前根low
            elif hh[i] < ll[i-2] and (ll[i-2] - hh[i]) >= thr:
                _top, _bot = ll[i-2], hh[i]
                _is_mitigated = False
                _max_fill_pct = 0.0
                for j in range(i+1, min(len(hh), i+60)):
                    if hh[j] > _bot and ll[j] < _top:
                        _fill = (min(_top, hh[j]) - max(_bot, ll[j])) / (_top - _bot)
                        _max_fill_pct = max(_max_fill_pct, _fill)
                    if _max_fill_pct >= 0.95:
                        _is_mitigated = True; break
                        
                if not (need_active and _is_mitigated):
                    zones.append({
                        'side': 'bear', 'top': _top, 'bottom': _bot, 
                        'formed_idx': i, 'mitigated': _is_mitigated,
                        'fill_pct': round(_max_fill_pct * 100, 1)
                    })
        # 由新到舊
        zones.sort(key=lambda z: -z['formed_idx'])
        return zones
    except Exception:
        return []


def hard_exclude(o,h,l,c,v, ma60=None, market='stock'):
    """
    階段1 快速危險排除(一票否決). 回傳 (被否決與否, 理由 or None)
    規則: 爆量長黑 / 跌破季線3天站不回 / 跳空跌破
    market='crypto' 時放寬規則: 加密4h波動大, 跳空跌破前收過度觸發,
    改判「爆量長黑」門檻(跌>5%) 且剔除基準改為日內跌穿前收且收在低位。
    """
    if len(c)<6: return False, None
    reasons=[]
    # 1. 爆量長黑: 跌>3% 且 量>1.5x5日均量 (加密4h放大到5%)
    drop_th=0.05 if market=='crypto' else 0.03
    if v[-1] and v[-1]>0:
        _vw=[x for x in v[-6:-1] if x]
        avg5=sum(_vw)/len(_vw) if _vw else 0
        if avg5>0 and v[-1]>1.5*avg5 and c[-1]<c[-2]*(1-drop_th):
            reasons.append(f"爆量長黑(跌{(c[-2]-c[-1])/c[-2]*100:.1f}%,量{v[-1]/avg5:.1f}x)")
    # 2. 跌破季線且3天站不回 (若提供ma60)
    if ma60 is not None and len(c)>=4:
        if c[-1]<ma60 and c[-2]<ma60 and c[-3]<ma60 and c[-4]>=ma60:
            reasons.append("跌破季線3天站不回")
    # 3. 跳空跌破: 今低低於昨低且今開低於昨低 (向下跳空)
    #    股票日線適用; 加密4h波動大跳空頻繁, 改判「跳空+收在當根低位」才算真跌破
    if market=='crypto':
        rng=h[-1]-l[-1]
        if o[-1]<c[-2] and c[-1]<=l[-1]+(rng*0.3) and c[-1]<c[-2]:
            reasons.append("跳空並收在低位")
    else:
        if o[-1]<c[-2] and h[-1]<c[-2]:
            reasons.append("跳空跌破前收")
    return (True, ",".join(reasons)) if reasons else (False, None)

def _atr_simple(h, l, c, period=14):
    """簡易 ATR(標準庫, 供結構狀態機用，計算最新 period 根)。"""
    try:
        if len(c) < period+1: return None
        trs=[]
        # W-7 fix: 計算最新 period 根真實波幅，而非序列開頭的 1~14 根
        for i in range(len(c)-period, len(c)):
            prev = c[i-1] if i > 0 else c[i]
            trs.append(max(h[i]-l[i], abs(h[i]-prev), abs(l[i]-prev)))
        return sum(trs)/len(trs)
    except Exception:
        return None


def detect_sweep(h, l, c, window=20, threshold_atr=0.15):
    """
    偵測流動性掃除 (Liquidity Sweep, TV研究 2026-08-19)。
    規則:
      - 價格刺穿過去 window 根 K 線的最低點(看漲)或最高點(看跌)。
      - 刺穿深度 > threshold_atr * ATR。
      - 2 根 K 線內收回該水平 (Rejection)。
    回傳: dict {bull_sweep: bool, bear_sweep: bool, price_level: float}
    """
    try:
        if len(c) < window + 2: return {"bull_sweep": False, "bear_sweep": False}
        atr = _atr_simple(h, l, c) or (c[-1] * 0.01)
        
        # 最近的掃視窗口 (不含當前根)
        prev_h = h[-(window+1):-1]
        prev_l = l[-(window+1):-1]
        range_hi = max(prev_h)
        range_lo = min(prev_l)
        
        px_low = l[-1]
        px_high = h[-1]
        px_close = c[-1]
        
        res = {"bull_sweep": False, "bear_sweep": False, "level": None, "price_level": None}
        
        # 看漲 Sweep (掃除下方流動性)
        if px_low < range_lo - threshold_atr * atr and px_close > range_lo:
            res["bull_sweep"] = True
            res["level"] = range_lo
            res["price_level"] = range_lo
        
        # 看跌 Sweep (掃除上方流動性)
        if px_high > range_hi + threshold_atr * atr and px_close < range_hi:
            res["bear_sweep"] = True
            res["level"] = range_hi
            res["price_level"] = range_hi
            
        return res
    except Exception:
        return {"bull_sweep": False, "bear_sweep": False, "level": None, "price_level": None}


def structure_state_machine(h, l, c, window=5, min_disp=0.5, span=90):
    """結構有序狀態機(TV腳本庫P0-2, 借鑒 Pineify Confirmed Structure Transition Map)。
    取代「見高點降低即扣分/現價>前高即翻多」的粗判斷。核心規則:
      1. Rails 單次使用: 高/低 pivot 一被突破就失效, 不重複標
      2. BOS 維持 bias / 首次反向合格突破只是「潛在CHoCH」不立刻翻轉
      3. 二次突破才確認轉變(SHIFT)
      4. ATR displacement 過濾: 突破超出部分需 > min_disp×ATR(插針不構成)
    回傳 (state, desc): state ∈ uptrend/downtrend/potential_reversal/range
    """
    try:
        if len(c) < 20: return "range", "資料不足"
        peaks, troughs = pt.find_pivots(h, l, window, span=min(span, len(c)))
        if len(peaks) < 3 or len(troughs) < 3:
            return "range", "pivot不足"
        atr = _atr_simple(h, l, c) or (c[-1]*0.01)
        px = c[-1]
        # 近期高/低 pivot 值
        ph = [h[i] for i in peaks[-4:]]
        pl = [l[i] for i in troughs[-4:]]
        # 目前趨勢(近2組高低)
        hi_up = len(ph)>=2 and ph[-1]>ph[-2]
        lo_up = len(pl)>=2 and pl[-1]>pl[-2]
        prev_bias = 'up' if (hi_up and lo_up) else ('down' if (not hi_up and not lo_up) else None)
        # 突破檢查(ATR displacement)
        recent_hi = max(ph) if ph else None
        recent_lo = min(pl) if pl else None
        disp = min_disp*atr
        broke_hi = recent_hi is not None and px > recent_hi + disp   # 真突破前高(二次確認門檻)
        broke_lo = recent_lo is not None and px < recent_lo - disp   # 真跌破前低
        # 狀態判定
        if prev_bias == 'down' and broke_hi:
            # W-4 fix: 空→多，若僅當下突破僅為 CHoCH (潛在反轉)；需同時具備前期已有低點抬高(HL)且突破站穩才視為二次結構翻多 (BOS)
            lo_bottom_rising = len(pl)>=2 and pl[-1] > pl[-2] and len(c) >= 3 and min(c[-2:]) > recent_hi
            if lo_bottom_rising:
                return "uptrend", f"二次確認翻多(BOS突破前高{recent_hi:.0f}+回踩確認+低點墊高)"
            return "potential_reversal", f"首次破前高{recent_hi:.0f}(潛在CHoCH,待回踩二次確認)"
        elif prev_bias == 'up' and broke_lo:
            hi_top_falling = len(ph)>=2 and ph[-1] < ph[-2] and len(c) >= 3 and max(c[-2:]) < recent_lo
            if hi_top_falling:
                return "downtrend", f"二次確認翻空(BOS跌破前低{recent_lo:.0f}+回抽受阻+高點降低)"
            return "potential_reversal", f"首次跌前低{recent_lo:.0f}(潛在CHoCH,待回抽二次確認)"
        elif prev_bias == 'up':
            return "uptrend", f"HH+HL多頭排列(維持bias)"
        elif prev_bias == 'down':
            return "downtrend", f"LH+LL空頭排列(維持bias)"
        # 混合: 依突破判斷
        if broke_hi: return "potential_reversal", f"突破前高{recent_hi:.0f}(潛在翻多)"
        if broke_lo: return "potential_reversal", f"跌破前低{recent_lo:.0f}(潛在翻空)"
        return "range", "高低互現無明確bias"
    except Exception:
        return "range", "計算失敗"


def structure_class(h, l, c, window=5):
    """結構強弱分類(TV框架: Market Structure HH/HL/LH/LL + CHoCH)。
    回傳 (class_str, desc) class: 'trend_up'/'trend_down'/'range'/'reversal_up'。
    - trend_up: HH+HL(多頭排列)
    - trend_down: LH+LL(空頭排列)
    - range: 無明確
    - reversal_up: 先前下降但現價突破顯著前高(跌轉漲的CHoCH, 初見轉強)
    誠實: 依 2026-08-18 歷史驗證,「站回MA20第一根反彈」長期無 edge, 故 reversal_up 僅標示不給重加分。"""
    try:
        peaks, troughs = pt.find_pivots(h, l, window, span=min(60, len(c)))
        if len(peaks)<2 or len(troughs)<2:
            return "range", "pivot不足"
        # 最近兩組高點/低點
        p1,p2 = h[peaks[-2]], h[peaks[-1]]
        t1,t2 = l[troughs[-2]], l[troughs[-1]]
        px = c[-1]
        # 判斷趨勢
        up = (p2>p1 and t2>t1)         # HH+HL
        dn = (p2<p1 and t2<t1)         # LH+LL
        if up: return "trend_up", f"HH+HL多頭排列(近高{p2:.0f}>{p1:.0f})"
        if dn: return "trend_down", f"LH+LL空頭排列(近高{p2:.0f}<{p1:.0f})"
        # 混合: 可能反轉。檢測現價是否突破最近顯著前高(CHoCH 翻多)
        # 找近8個peak中近期最大高點, 現價若站上它且過去是下降則為反轉
        recent_hi = max([h[i] for i in peaks[-4:]])
        if px > recent_hi and not up:
            return "reversal_up", f"突破前高{recent_hi:.0f}→結構翻多(CHoCH初見轉強)"
        return "range", f"高{p2:.0f}/{p1:.0f} 低{t2:.0f}/{t1:.0f} 無明確趨勢"
    except Exception:
        return "range", "計算失敗"


def structure_score(o,h,l,c,v):
    """
    階段3 完整結構評分(0-100). 回傳 (score, desc)
    加分: 健康上漲結構(高點墊高/低點墊高/回踩均線不破) / 健康中繼(旗形/三角突破) / 多頭吞沒
    扣分: 頭肩頂 / 雙重頂 / 頂部十字/射擊之星 / 空頭吞噬
    """
    score=50  # 中性起點
    parts=[]
    try:
        # ── 健康上漲結構: 高點墊高 + 低點墊高 (借鑑: HH/HL 價格結構) ──
        window=5
        n=len(c)
        peaks,troughs=pt.find_pivots(h,l,window, span=min(60,n))
        # 取最近3個peak / trough 判斷是否墊高
        if len(peaks)>=3:
            p1,p2,p3=h[peaks[-3]],h[peaks[-2]],h[peaks[-1]]
            if p3>p2>p1: score+=15; parts.append(f"[OK]高點墊高({p3:.0f}>{p2:.0f})+15")
            elif p3<p2: score-=8; parts.append(f"[WARN]高點降低-8")
        if len(troughs)>=3:
            t1,t2,t3=l[troughs[-3]],l[troughs[-2]],l[troughs[-1]]
            if t3>t2>t1: score+=15; parts.append(f"[OK]低點墊高+15")
            elif t3<t2: score-=8; parts.append(f"[WARN]低點破前低-8")
        # 回踩均線不破: 近10日內有回踩MA20且又站回 (健康回踩)
        ma20s=sma_series(c,20)
        if ma20s and len(c)>=25:
            pulled=False
            for i in range(max(0,len(c)-10), len(c)-1):
                if ma20s[i] and l[i]<=ma20s[i]*1.01 and c[i]>=ma20s[i]:
                    pulled=True
            if pulled: score+=10; parts.append("[OK]回踩MA20守住+10")
        # ── 反轉形態(頭肩/雙重頂) — 危險結構 ──
        rev=pt.analyze_reversal(h,l,c,v)
        if rev:
            for rv in rev:
                if rv["done"] and "頂" in rv["type"]:
                    score-=30; parts.append(f"[WARN]{rv['type']}已完成-30")
                elif "頂" in rv["type"]:
                    score-=15; parts.append(f"[WARN]{rv['type']}未完成-15")
        # ── 持續形態(旗形/三角/楔形) — 依型態多空加分/扣分 ──
        cont=pt.detect_continuation(h,l,c)
        if cont:
            _bear_markers=("下降三角","上升楔形","下破","下跌中繼","跌破風險","看跌")
            _bull_markers=("上升三角","下降楔形","上破","沿原方向","看漲","上漲中繼","上漲旗形")
            for ct in cont:
                _t=ct.get("type",""); _d=ct.get("dir","")
                if any(m in _t or m in _d for m in _bear_markers):
                    score-=10; parts.append(f"[WARN]{_t}({_d})-10")
                elif ct.get("dir")=="上" or any(m in _t or m in _d for m in _bull_markers):
                    score+=20; parts.append(f"[OK]{_t}({_d})+20")
                elif _t=="矩形整理":
                    # 2026-08-25: 依 bias_dir+ttype 加扣分(研究 rectangle_continuation_upgrade.md §6)
                    #   方向未定→0(誠實); Bottom+up→+20; Bottom+down→-10; Top+down→-20; Top+up→+10
                    _bias=ct.get("bias_dir","unknown"); _tt=ct.get("ttype","")
                    if _bias=="up":
                        _s = 20 if "底" in _tt else 10
                        score+=_s; parts.append(f"[OK]{_t}({_tt} 上破)+{_s}")
                    elif _bias=="down":
                        _s = -20 if "頂" in _tt else -10
                        score+=_s; parts.append(f"[WARN]{_t}({_tt} 下破){_s}")
                    else:
                        pass  # 方向未定: 中性 0(誠實, 不硬湊)
                else:
                    score-=10; parts.append(f"[WARN]{_t}({_d})-10")
        # ── K線: 最近一根多頭/空頭吞噬 ──
        if len(c)>=2:
            body=c[-1]-o[-1]; prev_body=c[-2]-o[-2]
            if body>0 and prev_body<0 and abs(body)>abs(prev_body) and c[-1]>=o[-2] and o[-1]<=c[-2]:
                score+=15; parts.append("[OK]多頭吞噬+15")
            if body<0 and prev_body>0 and abs(body)>abs(prev_body) and c[-1]<=o[-2] and o[-1]>=c[-2]:
                score-=15; parts.append("[WARN]空頭吞噬-15")
        # 頂部十字/射擊之星
        rng=h[-1]-l[-1]
        if rng>0 and abs(c[-1]-o[-1])<=rng*0.1 and c[-1]<c[-2]:
            score-=10; parts.append("[WARN]頂部十字-10")
        # ── TV框架: 結構強弱分類(MSS/CHoCH, 實盤校準 2026-08-18) + 有序狀態機(TV腳本P0-2) ──
        # 狀態機精準區分: 維持bias / 首次破(潛在CHoCH待二次) / 二次確認翻轉, 修正粗判斷
        _cls, _clsd = structure_state_machine(h, l, c)
        if _cls == "uptrend":
            score += 5
            parts.append(f"[OK]結構多頭({_clsd})+5")
        elif _cls == "downtrend":
            score -= 5
            parts.append(f"[WARN]結構空頭({_clsd})-5")
        elif _cls == "potential_reversal":
            # 首次破(潛在CHoCH): 輕加分待二次確認, 歷史驗證追第一根反彈無 edge
            score += 3
            parts.append(f"潛在翻轉({_clsd})+3(待二次確認)")
        # 其餘 range 不調整
    except Exception as e:
        # 狀態機降級失敗 → 結構分不加不減，屬保守路徑，但不可無聲 (結構層壞掉會誤判市況)
        parts.append(f"[WARN] 結構狀態機異常({type(e).__name__})")
    score=max(0,min(100,score))
    return score, " | ".join(parts) if parts else "結構中性"

def sma_series(vals,p):
    out=[None]*len(vals); s=0
    for i in range(len(vals)):
        s+=vals[i]
        if i>=p: s-=vals[i-p]
        if i>=p-1: out[i]=s/p
    return out

if __name__=="__main__":
    import sys, tw_technical as ta
    if len(sys.argv)<2: print("用法: python3 structure_filter.py 6907.TWO"); sys.exit(1)
    sym=sys.argv[1]
    dates,o,h,l,c,v=ta.fetch_ohlcv(sym)
    o=ta.clean(o);h=ta.clean(h);l=ta.clean(l);c=ta.clean(c)
    ma60=ta.sma(c,60)[-1] if len(c)>=60 else None
    exc,reason=hard_exclude(o,h,l,c,v,ma60)
    sc,desc=structure_score(o,h,l,c,v)
    print(f"{sym} 結構分析")
    print(f"[硬性排除] {'[WARN] '+reason if exc else '[OK] 通過'}")
    print(f"[結構評分] {sc}/100  {desc}")

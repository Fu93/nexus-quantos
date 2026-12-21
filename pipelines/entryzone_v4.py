#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / entryzone_v4.py
「進場區 v4：支撐交匯區 + ATR 動態寬度」

量化規範(13:48)，解決舊版「取最近單一支撐」的缺陷：
  1. 多支撐聚類成交匯區(Confluence Zone) — 不只單一支撐
  2. ATR 動態寬度取代固定 4%/2%
  3. 風險報酬比 ≥1.5 檢核

演算法:
  [1] 收集現價下方所有支撐候選(費波60/120日 + MA20/60/120 + pivot + 布林下 + VWAP)
  [2] 各支撐給強度權重(型別/聚合度/距離合理區間)
  [3] 以 AT 寬度聚類成支撐區, 每區算總強度
  [4] 選「總強度最高 + 距離合理(3%~30%)」的交匯區
  [5] ATR 動態寬度定進場區上下緣
  [6] 止損(支撐下-0.5ATR) + 目標(近高/2ATR) + RR檢核

回傳 dict: price/entry_low/entry_high/stop/target1/rr/support_strength/support_types
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import math
import os
import tw_technical as ta
import patterns as pt
import advanced_indicators as adv

# ── 2026-09-27 regime 自適應 TP cap(環境變數可覆寫, 寫法對齊 crypto_futures.py:2365-2385 的 os.getenv 模式) ──
# 趨勢行情放寬硬上限讓結構目標有空間(4R→6R); 盤整維持 4R 防「盤整追高」; 2R 保底不變。
TP_CAP_TREND_R=6.0    # 趨勢 regime: TP 硬上限 6R
TP_CAP_RANGE_R=4.0    # 盤整 regime: TP 硬上限 4R(原值)
TP_FLOOR_R=2.0        # RR 下限保底 2R(不變)

def _env_float(name, default):
    try: return float(os.environ.get(name, default))
    except (ValueError, TypeError): return default

def _candle_reversal(o,h,l,c):
    """K 線看漲反轉(落地1/2, 2026-08-25)。
    回傳 dict 或 None。實證(validate_candlestick_reversal):
      - K 線反轉單獨=無 edge; 只有『下跌末段(trend_end)』+ 反轉才有真實超額勝率(+9~14pp)。
      - 因此本函式只做『位置』判斷: trend_end 才給加分, 其餘位置降為 0(不當獨立訊號)。
    惰性 import 避免循環相依。"""
    try:
        import candlestick_reversal as cr
        r = cr.detect_reversal(o, h, l, c)
        if not r:
            return None
        # 實證核心: 只有下跌末段才有 edge; 其餘位置(即使在上升趨勢回檔)edge 不成立
        if r.get('position') == 'trend_end':
            return {
                'candle_reversal': '下跌末段反轉',
                'pattern': r.get('pattern'),
                'strength': r.get('strength'),
                'position': 'trend_end',
                'trend_filter': True,
                'edge': True,
            }
        # 非下跌末段: 降低為觀察標記, 不加分(呼應實證: 無 edge)
        return {
            'candle_reversal': r.get('position', 'noise') + '反轉',
            'pattern': r.get('pattern'),
            'strength': r.get('strength'),
            'position': r.get('position'),
            'trend_filter': bool(r.get('trend_filter')),
            'edge': False,
        }
    except Exception:
        return None

def _r(x, mode="round"):
    """依台股法定跳動單位階梯咬合 (若失敗則回退依價格量級自適應)"""
    if x is None:
        return None
    try:
        from core.tick_mesh import round_to_tick, floor_to_tick, ceil_to_tick
        if mode == "floor":
            return floor_to_tick(float(x))
        elif mode == "ceil":
            return ceil_to_tick(float(x))
        else:
            return round_to_tick(float(x))
    except Exception:
        a = abs(x)
        if a >= 1000: return round(x, 0)
        if a >= 100: return round(x, 1)
        if a >= 10: return round(x, 2)
        if a >= 1: return round(x, 3)
        return round(x, 4)

def _atr(h,l,c, p=14):
    try:
        ad=adv.all_advanced(h,l,c,[None]*len(c),[None]*len(c))
        return ad['ATR']
    except Exception:
        try:
            n=len(c); tr=[0]
            for i in range(1,n):
                tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
            return sum(tr[-p:])/p
        except Exception:
            return None

def adr_awr(h, l, c, period=14, granularity='day'):
    """平均振幅 ADR/AWR(2026-08-18, TV腳本庫P1, 借鑒 D4A Average Ranges)。
    用過去 period 根實體振幅(高-低)算術平均, 預估後續合理波動區間。
    - period: 平均根數
    - granularity: 'day'單根振幅(ADR) / 註: 多根累計由caller用period天數
    回傳 dict: {adr(價格振幅絕對值), adr_pct(現價%), high_est/lower_est(現價±ADR)} 或 None。
    用途: 止盈目標 = 現價+ADR×(倍) / 確認「當日該波」波動幅度。"""
    try:
        if not h or not l or not c or len(h) < period+1: return None
        px = c[-1]
        if px <= 0: return None
        ranges = [ (h[i]-l[i]) for i in range(len(h)-period, len(h)) ]
        ranges = [x for x in ranges if x and x>0]
        if not ranges: return None
        adr = sum(ranges)/len(ranges)
        return {
            "adr": round(adr,4), "adr_pct": round(adr/px*100,2),
            "hi": round(px+adr,4), "lo": round(px-adr,4),
            "hi_1pct": round(adr/px*100,2)  # ±1ADR 即合理波動帶
        }
    except Exception:
        return None

def _atr_percentile(h,l,c, p=14, lookback=30):
    """當前 ATR(p) 在過去 lookback 根中的百分位(0~1)。依此動態調整進場區寬度。"""
    try:
        cur=_atr(h,l,c,p)
        if not cur: return None
        hist=[]
        for i in range(len(c)-lookback, len(c)):
            s=max(0,i-p-1)
            a=_atr(h[s:i],l[s:i],c[s:i],p)
            if a: hist.append(a)
        if not hist: return None
        above=sum(1 for a in hist if a<cur)
        return above/len(hist)
    except Exception:
        return None

def _vwap(h,l,c,v):
    try:
        ad=adv.all_advanced(h,l,c,o=[None]*len(c),v=v)
        return ad['VWAP']
    except Exception:
        return None

def entry_zone_v4(o,h,l,c,v, price=None, use_120=True, dyn_atr=False, atr_p=14, regime=None):
    """進場區 v4(質疑1: TP/SL隨 regime 調整). regime=None 讀模組全域 CURRENT_REGIME"""
    if regime is None:
        import crypto_futures as _cf
        regime=getattr(_cf, 'CURRENT_REGIME', '趨勢')
    """
    進場區 v4。傳入已 clean 的 o/h/l/c/v。回傳 dict 或 None。
    dyn_atr=True 時(加密用): 依 ATR 百分位動態調整寬度係數,
    高波動(80%分位)→×1.5 避免被插針掃損, 低波動(20%分位)→×0.8 提高盈虧比。
    """
    try:
        if price is None: price=c[-1]
        # ── [1] 收集現價下方支撐候選(標記型別) ──
        supports=[]  # (price, type, strength_base)
        def add(p, typ, base):
            if p and p<price and p>price*0.30:  # 合理範圍: 現價下方但不過遠
                supports.append((p,typ,base))
        # 費波 60日
        hi60=max(h[-60:]); lo60=min(l[-60:])
        fib60=pt.percent_retracement(hi60,lo60)
        for lv in (0.382,0.5,0.618):
            add(fib60[lv], f"FP60.{lv}", 0.7)
        # 費波 120日(選用)
        if use_120 and len(c)>=120:
            hi120=max(h[-120:]); lo120=min(l[-120:])
            fib120=pt.percent_retracement(hi120,lo120)
            for lv in (0.382,0.5,0.618):
                add(fib120[lv], f"FP120.{lv}", 0.6)
        # 均線 MA20/60/120
        for p,note in ((20,'MA20'),(60,'MA60'),(120,'MA120')):
            if len(c)>=p:
                m=ta.sma(c,p)[-1]
                if m: add(m, note, 0.9 if note=='MA60' else (0.8 if note=='MA120' else 0.5))
        # pivot 支撐(近4個波段低)
        peaks,troughs=pt.find_pivots(h,l,5,span=min(60,len(c)))
        for idx in troughs[-5:]:
            add(l[idx], "PIVOT", 1.0)
        # 布林下軌
        _,up,lo=ta.bollinger(c)
        if lo[-1]: add(lo[-1], "BOLL", 0.4)
        # VWAP(成本密集區)
        vwap=_vwap(h,l,c,v)
        if vwap and vwap<price: add(vwap, "VWAP", 0.8)
        # ── 成本分佈 Volume Profile: POC + 高量區(HVN) 是市場真正的籌碼核心 ──
        _vpc=None
        try:
            import importlib.util
            _sp=importlib.util.spec_from_file_location("volume_profile", os.path.join(__file__ and os.path.dirname(os.path.abspath(__file__)),'volume_profile.py'))
            _vp=importlib.util.module_from_spec(_sp)
            if _sp.loader: _sp.loader.exec_module(_vp)
            _vpr=_vp.volume_profile(h,l,c,v, lookback=120)
            if _vpr:
                _vpc=_vpr
                # POC: 籌碼核心價, 強支撐/阻力
                add(_vpr['poc'], "POC", 1.2)
                # 高量區 HVN: 現價下方的高量區當支撐(籌碼重壓/套牢帶)
                for _p,_vol in _vpr['hvn']:
                    if _p < price and _p > price*0.30:
                        add(_p, "HVN", 0.9)
        except Exception:
            pass  # 成本分佈失敗不影響其他支撐
        if not supports: return None
        # ── [2] 距離合理區間獎勵(3%~15%最理想) ──
        weighted=[]
        for sp,typ,base in supports:
            dist=(price-sp)/price*100  # 距離%
            d_bonus = 1.5 if 3<=dist<=15 else (1.0 if dist<3 else (0.7 if dist<=30 else 0.3))
            weighted.append((sp,typ,base*d_bonus))
        weighted.sort(key=lambda x:x[0])  # 由低到高
        # ── [3] ATR 聚類成支撐區 ──
        atr=_atr(h,l,c)
        if not atr or atr<=0: atr=price*0.03
        cluster_width=atr*0.8  # 聚類窗口
        zones=[]  # {low, high, strength, members}
        for sp,typ,w in weighted:
            placed=False
            for zn in zones:
                if abs(sp-zn['low'])<=cluster_width:
                    # 併入
                    zn['low']=min(zn['low'],sp); zn['high']=max(zn['high'],sp)
                    zn['strength']+=w; zn['members'].append(typ)
                    placed=True; break
            if not placed:
                zones.append({'low':sp,'high':sp,'strength':w,'members':[typ]})
        # ── [4] 選最優交匯區: 強度高 + 距離合理 ──
        best=None
        for zn in zones:
            dist=(price-zn['low'])/price*100
            # 越近現價的強支撐越好; 加距離獎勵
            score=zn['strength'] + (1.5 if 3<=dist<=15 else (0.5 if dist<3 else 0.0))
            if best is None or score>best['score']:
                best={'zone':zn,'score':score,'dist':dist}
        zn=best['zone']
        # ── [5] ATR 動態寬度 ──
        entry_low=zn['low']
        # 動態寬度係數(加密: 依 ATR 百分位調整)
        w_mult=1.0
        if dyn_atr:
            pct=_atr_percentile(h,l,c,atr_p)
            if pct is not None:
                w_mult=1.5 if pct>0.80 else (0.8 if pct<0.20 else 1.0)
        # 上緣: 支撐區上緣 + 0.5ATR×係數, 但不超過現價
        entry_high=min(zn['high']+0.5*atr*w_mult, price)
        if entry_high < entry_low: entry_high=entry_low
        # ── [6] 止損/目標/RR(受 regime 影響, 質疑1: 不再用固定倍數) ──
        if regime=='盤整':
            # 量化規範23:10保守版: SL中間值1.8X(不賭2X/4X), 盤整TP封頂1.5X
            sl_mult, tp_mult = 2.25, 1.5
            t1=max(h[-40:]) if len(h)>=40 else price*1.05
        else:
            # 趨勢: SL 2.25X(2026-08-21 研究: 4-7年樣本做多/做空SL過緊, 1.5→2.25勝率49→57%, RR仍守1.5)
            sl_mult, tp_mult = 2.25, 2.5
            t1=max(h[-60:]) if len(h)>=60 else price*1.1
        stop=zn['low'] - sl_mult*atr*w_mult   # 支撐下 SL倍×ATR×係數
        t1=min(max(t1, price+atr), price+tp_mult*atr)   # 結構目標: TP至少1ATR, 至多tp_mult ATR(盤整封頂防追)
        # [量化反作弊升級 2026-10-12]: 杜絕無償中點成交作弊 (Free Midpoint Fill Cheat)。
        # 若價格自上方回踩，限價單碰觸到 entry_high 即會成交；
        # 故保守實體風險基準取 entry_ref = entry_high (若已跌入區間內則取現價 price)。
        # 同時保留 entry_mid 供相容性參考。
        _entry_mid = (entry_low + entry_high) / 2 if entry_high > entry_low else entry_low
        _entry_conservative = min(price, entry_high) if price > entry_low else _entry_mid
        risk = _entry_conservative - stop
        if risk > 0:
            # [瞬態]2026-09-27 regime 自適應 TP cap: 趨勢 6R / 盤整 4R(原統一 4R), 2R 保底不變。
            _floor_r = _env_float('TP_FLOOR_R', TP_FLOOR_R)
            _cap_r = _env_float('TP_CAP_RANGE_R', TP_CAP_RANGE_R) if regime == '盤整' else _env_float('TP_CAP_TREND_R', TP_CAP_TREND_R)
            t1 = max(t1, _entry_conservative + _floor_r * risk)
            t1 = min(t1, _entry_conservative + _cap_r * risk)
        reward = t1 - _entry_conservative
        rr = (reward / risk) if risk > 0 else None
        strength_score = min(100, int(zn['strength'] * 30))  # 0-100 支撐強度
        # ── [瞬態]2026-08-25 落地6: 影線錨點(自然停損/目標參考, Nison) ──
        # 研究建議: 用『關鍵影線極值』作為停損/目標的自然參考, 與 ATR 停損對照, 取較嚴格者。
        # 只是參考欄位, 預設不改實際 stop(避免破壞已驗證風控); caller 可自行取 min(stop, stop_anchor)。
        # 若同偵測到下跌末段反轉(edge=True), stop_anchor 取『影線低點』(反轉支撐)。
        _stop_anchor=zn['low'] - atr       # 保守: 近期影線低點下游離 1ATR(自然失效位)
        _candle_r=_candle_reversal(o,h,l,c)
        if _candle_r and _candle_r.get('edge') and _candle_r.get('ztl'):
            # 下跌末段反轉: 影線錨點 = 反轉K線下影極值(更低=更保守自然止損)
            _stop_anchor=min(_stop_anchor, _candle_r.get('ztl'))
        # 對照現有 ATR stop, 顯示兩者(取較嚴格=較低者)
        _anchor_stricter = bool(stop and _stop_anchor and _stop_anchor < stop)
        # ── TV框架7: 進場區折價/溢價品質(量化規範吃开 2026-08-18) ──
        # 多單: 現價在進場區下方/貼近 = 折價(好), 現價遠在上方 = 追高等
        zone_quality, position_note = "—", ""
        if entry_low and entry_high and entry_low>0:
            _mid=(entry_low+entry_high)/2
            if price <= entry_high:
                zone_quality = "折價區(現價在進場區內, 可進)"
                position_note = f"現價在進場區{['下','中'][0 if price<entry_low else 1]}, 屬折價"
            else:
                _dist=(price-entry_high)/price*100
                if _dist <= 3:
                    zone_quality = "接近進場區(距上緣<3%)"
                elif _dist <= 8:
                    zone_quality = "溢價區(現價在上方, 等回撤)"
                else:
                    zone_quality = "高溢價(現價遠在進場區上方, 追高風險高)"
                position_note = f"距進場區上緣{_dist:.1f}%"
        return {"price":_r(price, "round"),"entry_low":_r(entry_low, "ceil"),
                "entry_high":_r(min(entry_high,price), "floor"),"stop":_r(stop, "floor"),
                "target1":_r(t1, "round"),"rr":round(rr,2) if rr else None,
                "support_strength":strength_score,
                "support_types":sorted(set(zn['members'])),
                "cluster_count":len(zn['members']),
                "atr14":round(atr,4),
                "atr_mult":round(w_mult,2),
                "zone_quality":zone_quality,
                "zone_position":position_note,
                "vp_poc":(_r(_vpc['poc']) if _vpc and _vpc.get('poc') else None),
                "vp_val":(_r(_vpc['val']) if _vpc and _vpc.get('val') else None),
                "vp_vah":(_r(_vpc['vah']) if _vpc and _vpc.get('vah') else None),
                "candle_reversal":_candle_reversal(o,h,l,c),
                "stop_anchor":_r(_stop_anchor) if _stop_anchor else None,
                "stop_anchor_stricter":bool(_anchor_stricter)}
    except Exception as e:
        return None

if __name__=="__main__":
    import sys
    if len(sys.argv)<2: print("用法: python3 entryzone_v4.py 3231.TW"); sys.exit(1)
    sym=sys.argv[1]
    dates,o,h,l,c,v=ta.fetch_ohlcv(sym)
    # 同步清洗: 避免各欄位獨立清洗後索引錯位
    _synced = [(oi,hi,li,ci,vi) for oi,hi,li,ci,vi in zip(o,h,l,c,v)
               if ci is not None and hi is not None and li is not None]
    if _synced:
        o,h,l,c,v = [list(col) for col in zip(*_synced)]
    else:
        print(f"{sym}: 無有效資料"); sys.exit(1)
    z=entry_zone_v4(o,h,l,c,v)
    if z:
        print(f"{sym} 進場區v4: 現價{z['price']} 進場[{z['entry_low']}~{z['entry_high']}] 止損{z['stop']} 目標{z['target1']} RR={z['rr']}")
        print(f"  支撐強度{z['support_strength']} 支撐類型{z['support_types']} 聚合{z['cluster_count']}個 ATR={z['atr14']}")
    else:
        print(f"{sym}: 無有效進場區")

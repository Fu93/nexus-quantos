#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / volume_profile.py
「成本密集區」(Volume Profile) 純 Python 標準庫實作
==================================================
把歷史成交量按「價格桶」分配(非時間軸), 找出市場真正的籌碼成本中心:

  - POC  (Point of Control)     : 最大成交量價位 = 買賣共識最強的「磁吸價」
  - VAH / VAL                   : 價值區(含總量70%)上/下界, 市場認為「合理」的波動範圍
  - HVN  (High Volume Node)     : 高量區 = 重要支撐/阻力(籌碼重壓帶)
  - LVN  (Low Volume Node)      : 低量區 = 價格真空帶(會快速穿越)

用途
  - 進場區(entry_zone_v4) 多加一個「市場共識價」來源, 與費波/MA/pivot 交匯
  - analyze.py 新增 [成本分佈] 段, 讓用戶知道真正的成本核心在哪

用法(程式內):
  import volume_profile as vp
  r = vp.volume_profile(highs, lows, closes, volumes, bins=60)
  # r['poc'], r['vah'], r['val'], r['hvn'], r['lvn'], r['bins'], r['profile']

設計取捨(誠實)
  - 只用 OHLCV(無 tick 量), 每根K線成交量按價格在 [low,high] 內的權重分配(近似真實 VP)
  - 純 Python 標準庫, 符合系統 PEP668 不能 pip
  - bins 可調: 股票約 50~80 根較平滑; 加密(價差大)用更多或依價格自適應
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import math
from typing import List, Dict, Any, Optional, Tuple


def _weighted_volume(o, h, l, c, vol, lo, hi):
    """把單根K線成交量, 依價格在 [lo,hi] 內的區間權重分配到價格桶。
    若整根在桶內則全給該桶; 否則按桶上下限與K線 high/low 重疊比例分攤。
    """
    # 桶的高度
    span = hi - lo
    if span <= 0:
        return None
    # K線在桶內的區間
    ol = max(l, lo)
    oh = min(h, hi)
    if oh <= ol:
        return None
    # 用「桶內區間 / 整根K線範圍」當權重(近似: 價格均勻分布在high-low間)
    krange = max(h - l, 1e-9)
    frac = (oh - ol) / krange
    return vol * frac


def volume_profile(highs, lows, closes, volumes, bins=None, lookback=120):
    """
    計算成本密集區。
    highs/lows/closes/volumes: 同長度序列(最新在最後)
    bins: 價格桶數量(預設 None → 依價格範圍自適應: 範圍大→多桶, 保證桶寬不太粗)
    lookback: 只取最近 N 根(預設120, 短期成本比較有意義; 傳 None 用全量)
    回傳 dict: 同上
    """
    if not highs or len(highs) != len(lows):
        return None
    closes = closes or highs
    n = len(highs)
    if lookback:
        n = min(n, lookback)
    hs = highs[-n:]; ls = lows[-n:]; cs = closes[-n:]; vs = volumes[-n:]
    vs = [v if v is not None else 0 for v in vs]

    lo_ = min(ls)
    hi_ = max(hs)
    if hi_ <= lo_:
        return None
    # 自適應桶數: 桶寬 ≈ 價格範圍的 0.8~1.5%, 至少 25 桶
    if bins is None:
        rng = hi_ - lo_
        bins = max(25, min(120, int(rng / (rng * 0.012))))  # ≈ 每桶 ~1.2% 範圍
    if bins < 3:
        bins = 3

    step = (hi_ - lo_) / bins
    # 桶中心與累積量
    centers = [lo_ + step * (i + 0.5) for i in range(bins)]
    edges = [lo_ + step * i for i in range(bins + 1)]
    prof = [0.0] * bins

    for i in range(n):
        o = cs[i]  # 用收盤近似開盤分配(無 tick); 純 OHLCV 的限制
        h, l, c, v = hs[i], ls[i], cs[i], vs[i]
        # 該根K線覆蓋的桶索引範圍
        i0 = max(0, int((l - lo_) / step))
        i1 = min(bins - 1, int((h - lo_) / step))
        for b in range(i0, i1 + 1):
            w = _weighted_volume(o, h, l, c, v, edges[b], edges[b + 1])
            if w is not None:
                prof[b] += w

    total = sum(prof)
    if total <= 0:
        return None

    # POC = 最大量桶
    max_vol = max(prof)
    poc_idx = prof.index(max_vol)
    poc = centers[poc_idx]
    # 多個高點: 取量≥80%max的桶中心, 依量排序前3
    pocs = sorted(
        [centers[i] for i in range(bins) if prof[i] >= 0.8 * max_vol],
        key=lambda c_: -prof[centers.index(c_)],
    )[:3]

    # 價值區 VA: 從 POC 往兩側累積到 70%
    va = total * 0.70
    acc = prof[poc_idx]
    lidx = ridx = poc_idx
    while acc < va and (lidx > 0 or ridx < bins - 1):
        take_l = prof[lidx - 1] if lidx > 0 else -1
        take_r = prof[ridx + 1] if ridx < bins - 1 else -1
        if take_l >= take_r:
            lidx -= 1
            acc += take_l
        else:
            ridx += 1
            acc += take_r
    vah = edges[ridx + 1]
    val = edges[lidx]

    # HVN / LVN: 高量區 = 量 > 1.8 × 平均(非零桶); 低量區 = 量 < 0.3 × 平均
    nz = [prof[i] for i in range(bins) if prof[i] > 0]
    avg = (sum(nz) / len(nz)) if nz else max_vol
    hvn = [(round(centers[i], 4), prof[i]) for i in range(bins) if prof[i] > 1.8 * avg and prof[i] > 0]
    lvn = [(round(centers[i], 4), prof[i]) for i in range(bins) if 0 < prof[i] < 0.3 * avg]

    return {
        "poc": poc, "pocs": pocs,
        "vah": vah, "val": val,
        "hvn": hvn, "lvn": lvn,
        "bins": centers, "edges": edges, "profile": prof,
        "max_vol": max_vol, "total": total,
    }


def track_virgin_pocs(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    dates: Optional[List[str]] = None,
    lookback_bars: int = 60,
    session_size: int = 5,
    max_active_pocs: int = 6
) -> Dict[str, Any]:
    """
    追蹤未測試處女 POC (Virgin / Naked POCs, nPOCs) 與目標磁吸分析。
    
    原理：
    1. 將歷史 lookback_bars 劃分為若干非重疊時間區間 (例如每 5 根 K 棒代表一週 session)。
    2. 計算各 session 的 Volume Profile 與其最大成交量價位 (Session POC)。
    3. 遍歷該 session 結束後至當前最新 K 線的所有 [Low, High] 區間。
       若後續行情從未觸碰/貫穿該 POC，則判定為有效之「處女 POC (Virgin POC)」。
    4. 依據現價位置拆解為上方磁吸目標 (TP1/阻力) 與下方強支撐 (防守鐵底)。
    """
    n = len(closes)
    curr_price = closes[-1] if n > 0 else 0.0
    if n < max(session_size * 2, 10):
        return {
            "active_virgin_pocs": [],
            "nearest_above_poc": None,
            "nearest_below_poc": None,
            "magnet_target": None,
            "distance_pct": 0.0,
            "summary": "數據序列過短，無足夠歷史計算處女 POC"
        }

    start_idx = max(0, n - lookback_bars)
    effective_h = highs[start_idx:]
    effective_l = lows[start_idx:]
    effective_c = closes[start_idx:]
    effective_v = volumes[start_idx:]
    m = len(effective_c)
    
    session_pocs = []
    # 遍歷各 session (保留最近一個正在形成的 session 不作為完成的歷史)
    num_sessions = m // session_size
    for s in range(num_sessions - 1):
        s_start = s * session_size
        s_end = s_start + session_size
        sub_h = effective_h[s_start:s_end]
        sub_l = effective_l[s_start:s_end]
        sub_c = effective_c[s_start:s_end]
        sub_v = effective_v[s_start:s_end]
        
        vp_res = volume_profile(sub_h, sub_l, sub_c, sub_v, bins=25, lookback=session_size)
        if not vp_res or "poc" not in vp_res:
            continue
        poc_val = round(vp_res["poc"], 2)
        
        # 檢驗從 s_end 到最新的所有 K 線是否曾觸碰 poc_val
        is_virgin = True
        for k in range(s_end, m):
            if effective_l[k] <= poc_val <= effective_h[k]:
                is_virgin = False
                break
                
        if is_virgin:
            dist_pct = round(((poc_val - curr_price) / curr_price) * 100.0, 2)
            session_pocs.append({
                "poc_price": poc_val,
                "session_index": s,
                "bars_ago": m - s_end,
                "dist_pct": dist_pct,
                "is_above": poc_val > curr_price
            })

    # 分類上方與下方
    above_pocs = sorted([p for p in session_pocs if p["is_above"]], key=lambda x: x["poc_price"])
    below_pocs = sorted([p for p in session_pocs if not p["is_above"]], key=lambda x: -x["poc_price"])
    
    nearest_above = above_pocs[0] if above_pocs else None
    nearest_below = below_pocs[0] if below_pocs else None
    
    # 決定主力磁吸靶點
    if nearest_above and (not nearest_below or abs(nearest_above["dist_pct"]) <= abs(nearest_below["dist_pct"])):
        magnet_target = nearest_above["poc_price"]
        dist_pct = nearest_above["dist_pct"]
        summary = f"[目標] 上方處女 POC (nPOC) 磁吸靶點 ${magnet_target:.2f} (距離現價 {dist_pct:+.1f}%)，為未平滑回補之高量真空區！"
    elif nearest_below:
        magnet_target = nearest_below["poc_price"]
        dist_pct = nearest_below["dist_pct"]
        summary = f"[防守][警告] 下方處女 POC (nPOC) 強力支撐 ${magnet_target:.2f} (距離現價 {dist_pct:+.1f}%)，具備 80% 均值回歸與買盤共識！"
    else:
        magnet_target = None
        dist_pct = 0.0
        summary = "近期高成交量 POC 皆已被行情回踩測試，無遺留處女量價缺口。"

    # 限制返回最多 active 數
    all_actives = (above_pocs + below_pocs)[:max_active_pocs]

    return {
        "active_virgin_pocs": all_actives,
        "nearest_above_poc": nearest_above["poc_price"] if nearest_above else None,
        "nearest_below_poc": nearest_below["poc_price"] if nearest_below else None,
        "magnet_target": magnet_target,
        "distance_pct": dist_pct,
        "total_virgin_count": len(session_pocs),
        "summary": summary
    }


def detect_unfinished_auctions(
    h: List[float],
    l: List[float],
    c: List[float],
    o: List[float],
    v: List[float],
    dates: Optional[List[str]] = None,
    lookback: int = 40
) -> Dict[str, Any]:
    """
    拍賣市場理論 (AMT) 訂單流未完成拍賣 (Unfinished Auction / Poor High & Poor Low) 檢測。
    
    機理：
    當價格創下局部極端（高點或低點），但該極限處成交量顯著放大且幾乎無影線（光頭/光腳收盤），
    代表該處拍賣過程尚未完成（未見到反向流動性衰竭與邊界拒絕），後續極大概率會被價格重新回補測試。
    """
    n = len(c)
    if n < 5:
        return {
            "unfinished_highs": [],
            "unfinished_lows": [],
            "nearest_unfinished_high": None,
            "nearest_unfinished_low": None,
            "summary": "數據不足"
        }

    start_idx = max(0, n - lookback)
    curr_price = c[-1]

    # 計算 20MA 量能
    vol_ma = []
    for i in range(n):
        w = v[max(0, i - 19): i + 1]
        vol_ma.append(sum(w) / len(w) if w else v[i])

    unfinished_highs = []
    unfinished_lows = []

    for i in range(start_idx, n - 1):
        rng = max(1e-4, h[i] - l[i])
        vol_ratio = v[i] / (vol_ma[i] + 1e-9)

        # 頂部未完成拍賣 (Poor High): 創近 5 日新高 + 上影線極短 (< 5% rng) + 量能顯著 (vol_ratio >= 1.25)
        local_h = max(h[max(0, i - 4): i + 1])
        if h[i] >= local_h and (h[i] - max(o[i], c[i])) <= 0.05 * rng and vol_ratio >= 1.25:
            # 檢查後續是否已經實質穿透 (突破超過 0.2%)
            is_tested = any(h[k] > h[i] * 1.002 for k in range(i + 1, n))
            if not is_tested:
                dist = (h[i] - curr_price) / curr_price * 100.0
                d_str = dates[i] if (dates and i < len(dates)) else f"T-{n-1-i}"
                unfinished_highs.append({
                    "price": round(h[i], 2),
                    "idx": i,
                    "date": d_str,
                    "distance_pct": round(dist, 2),
                    "volume_ratio": round(vol_ratio, 2)
                })

        # 底部未完成拍賣 (Poor Low): 創近 5 日新低 + 下影線極短 (< 5% rng) + 量能顯著
        local_l = min(l[max(0, i - 4): i + 1])
        if l[i] <= local_l and (min(o[i], c[i]) - l[i]) <= 0.05 * rng and vol_ratio >= 1.25:
            is_tested = any(l[k] < l[i] * 0.998 for k in range(i + 1, n))
            if not is_tested:
                dist = (curr_price - l[i]) / curr_price * 100.0
                d_str = dates[i] if (dates and i < len(dates)) else f"T-{n-1-i}"
                unfinished_lows.append({
                    "price": round(l[i], 2),
                    "idx": i,
                    "date": d_str,
                    "distance_pct": round(dist, 2),
                    "volume_ratio": round(vol_ratio, 2)
                })

    nearest_high = min(unfinished_highs, key=lambda x: abs(x["distance_pct"])) if unfinished_highs else None
    nearest_low = min(unfinished_lows, key=lambda x: abs(x["distance_pct"])) if unfinished_lows else None

    summary_parts = []
    if nearest_high:
        summary_parts.append(f"上檔未完成拍賣: {nearest_high['price']} (+{nearest_high['distance_pct']}%)")
    if nearest_low:
        summary_parts.append(f"下檔未完成拍賣: {nearest_low['price']} (-{nearest_low['distance_pct']}%)")
    summary = " ｜ ".join(summary_parts) if summary_parts else "未檢測到殘留未完成拍賣"

    return {
        "unfinished_highs": unfinished_highs,
        "unfinished_lows": unfinished_lows,
        "nearest_unfinished_high": nearest_high["price"] if nearest_high else None,
        "nearest_unfinished_low": nearest_low["price"] if nearest_low else None,
        "summary": summary
    }


# ---------------------------------------------------------------- 自測
if __name__ == "__main__":
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import tw_technical as ta

    sym = sys.argv[1] if len(sys.argv) > 1 else "2330.TW"
    dates, o, h, l, c, v = ta.fetch_ohlcv(sym, "1y")
    c = ta.clean(c); h = ta.clean(h); l = ta.clean(l)
    # 台股成交量是「張」, 對成本分佈不影響(都用同單位)
    r = volume_profile(h, l, c, v, bins=60, lookback=240)
    if not r:
        print("計算失敗"); sys.exit(1)
    print(f"=== {sym} 成本密集區 (最近240根) ===")
    print(f"POC={r['poc']:.2f} (主力成交價)")
    print(f"價值區 VA: {r['val']:.2f} ~ {r['vah']:.2f}  (含70%成交量)")
    print(f"主要成交價(前3): {[round(x,2) for x in r['pocs']]}")
    print(f"高量區 HVN(阻力/支撐): {[(round(p,2),int(v_)) for p,v_ in r['hvn'][:5]]}")
    print(f"低量區 LVN(價格真空): {[(round(p,2),int(v_)) for p,v_ in r['lvn'][:5]]}")
    print(f"現價 {c[-1]:.2f} → {'在價值區內' if r['val']<=c[-1]<=r['vah'] else ('在價值區上方' if c[-1]>r['vah'] else '在價值區下方')}")

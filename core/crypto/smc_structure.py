# -*- coding: utf-8 -*-
"""
core.crypto.smc_structure
~~~~~~~~~~~~~~~~~~~~~~~~~
加密貨幣 SMC (Smart Money Concepts) 結構分析、多週期突破確認與清算引力模型。
包含:
  - 波動率與 ATR 計算
  - 觸發機率與流動性帶 (Liquidation Magnet & Volume Profile)
  - SMC 結構學評分 (structure_crypto, structure_crypto_split)
  - 做空進場區、B位最小化突破與破位回踩做空邏輯 (broke_reversal, entry_zone_short)
"""

import math
import os
import re
from typing import Optional, Tuple, Dict, Any, List

import numpy as np
import structure_filter as sf
import harmonic
import patterns as pt
import tw_technical as ta
import trailing_stop as _ts

from .fetcher import _log_warn
from .constants import (
    CURRENT_REGIME,
    COST_TAKER,
    COST_MAKER,
    COST_SLIP,
    FUNDING_PER_8H,
    _TRIG_PROB_EMPIRICAL,
)


def _atr(h, l, c, p=7):
    """計算 Average True Range (ATR)"""
    n = len(c)
    if n <= p:
        return None
    tr = [0]
    for i in range(1, n):
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    return sum(tr[-p:]) / p


def _empirical_trig_rate(dist_pct):
    """依距離(%, 進場區中心距現價)查實證 24h 內觸發率(分段線性近似)。"""
    d = abs(dist_pct)
    prev_d, prev_p = 0.0, 72.0  # 距離0 → 約72%(略高於1.5%級, 已在區內給高)
    for max_d, p in _TRIG_PROB_EMPIRICAL:
        if d <= max_d:
            # 線性插值 prev(d,prev_p) -> (max_d,p)
            if max_d == float('inf'):
                frac = min(d / 10.0, 2.0)
                return max(prev_p * (1 - frac), 1.0)
            t = (d - prev_d) / (max_d - prev_d)
            return prev_p * (1 - t) + p * t
        prev_d, prev_p = max_d, p
    return 1.0


def trig_prob(price, entry_low, entry_high, h60=None, l60=None):
    """觸發機率估算(v2實證版): 依「現價距進場區中心距離」查實證 24h 內觸及率。
    回傳 (prob_pct, note)。prob 為 0~100。"""
    if not entry_low or not entry_high:
        return None, ""
    mid = (entry_low + entry_high) / 2
    if price < entry_low:  # 進場區在上方(做空等反彈)
        dist_pct = (entry_low - price) / price * 100
        prob = _empirical_trig_rate(dist_pct)
        note = f"需反彈{dist_pct:.1f}%|24h觸及率約{prob:.0f}%"
    elif price > entry_high:  # 進場區在下方(做多等回檔)
        dist_pct = (price - entry_high) / price * 100
        prob = _empirical_trig_rate(dist_pct)
        note = f"需回檔{dist_pct:.1f}%|24h觸及率約{prob:.0f}%"
    else:
        prob = 100.0
        note = "已在區內"
    return round(prob), note


def liq_band_target(h, l, v, price, direction='long', bins=20, lookback=60):
    """流動性帶 TP: 近 lookback 根內，以 Volume Profile 近似成交量最集中的帶。
    回傳 dict 或 None: {band_low, band_high, density_ratio, note}。"""
    try:
        hh = [x for x in h[-lookback:] if x]
        ll = [x for x in l[-lookback:] if x]
        vv = [x for x in v[-lookback:] if x]
        if not hh or not ll or not vv or len(hh) < 20:
            return None
        hi, lo = max(hh), min(ll)
        if hi <= lo or (hi - lo) <= 0:
            return None
        step = (hi - lo) / bins
        cum = [0.0] * bins
        n = len(hh)
        for i in range(n):
            _h, _l, _v = hh[i], ll[i], vv[i]
            b0 = max(0, int((_l - lo) // step))
            b1 = min(bins - 1, int((_h - lo) // step))
            span = max(1, b1 - b0 + 1)
            for b in range(b0, b1 + 1):
                cum[b] += _v / span
        avg = sum(cum) / len(cum) if cum else 0
        if avg <= 0:
            return None
        cur_bin = int((price - lo) // step)
        cur_bin = max(0, min(bins - 1, cur_bin))
        rng = range(cur_bin + 1, bins) if direction == 'long' else range(0, cur_bin)
        best = None
        best_ratio = 0
        for b in rng:
            if cum[b] > avg * 1.5 and cum[b] > best_ratio:
                best_ratio = cum[b]
                best = b
        if best is None:
            return None
        ratio = cum[best] / avg
        band_low = lo + best * step
        band_high = lo + (best + 1) * step
        note = f"流動性帶{band_low:.0f}~{band_high:.0f}(密度{ratio:.1f}x) {'上方' if direction=='long' else '下方'}清算池"
        return {
            "band_low": round(band_low, 4),
            "band_high": round(band_high, 4),
            "density_ratio": round(ratio, 1),
            "note": note
        }
    except Exception as e:
        _log_warn(f"liq_band_target failed: {type(e).__name__}: {e}")
        return None


def calculate_liquidation_clusters(price, h, l, v=None, funding_rate=None, ls_ratio=None):
    """高槓桿清算/爆倉磁吸點位預估模型 (Liquidation Magnet & Clusters)"""
    try:
        p = float(price)
        lookback = min(len(h), 42)  # 約 7 天 (4h 週期)
        hh = [x for x in h[-lookback:] if x is not None]
        ll = [x for x in l[-lookback:] if x is not None]
        hi_7d = max(hh) if hh else p * 1.05
        lo_7d = min(ll) if ll else p * 0.95

        mmr = 0.005
        long_100x = round(p * (1.0 - 0.010 + mmr), 2)
        long_50x  = round(p * (1.0 - 0.020 + mmr), 2)
        long_25x  = round(p * (1.0 - 0.040 + mmr), 2)
        long_10x  = round(p * (1.0 - 0.100 + mmr), 2)

        short_100x = round(p * (1.0 + 0.010 - mmr), 2)
        short_50x  = round(p * (1.0 + 0.020 - mmr), 2)
        short_25x  = round(p * (1.0 + 0.040 - mmr), 2)
        short_10x = round(p * (1.0 + 0.100 - mmr), 2)

        long_cluster_low = min(long_25x, lo_7d)
        long_cluster_high = max(long_50x, long_cluster_low)
        short_cluster_high = max(short_25x, hi_7d)
        short_cluster_low = min(short_50x, short_cluster_high)

        magnet_direction = "雙向清算"
        magnet_intensity = "中度震盪"
        risk_warning = ""

        if (ls_ratio is not None and ls_ratio >= 1.3) or (funding_rate is not None and funding_rate >= 0.015):
            magnet_direction = "向下多頭爆倉磁吸 (Long Flush)"
            magnet_intensity = "強烈磁吸"
            risk_warning = f"多單部位過度擁擠 (多空比 {ls_ratio if ls_ratio else 'N/A'})，向下獵殺 50x/25x 多單停損流動性磁引力極高，嚴防下插針獵殺 ({min(long_25x, long_50x):.1f} ~ {max(long_25x, long_50x):.1f})"
        elif (ls_ratio is not None and ls_ratio <= 0.85) or (funding_rate is not None and funding_rate <= -0.01):
            magnet_direction = "向上空頭軋空磁吸 (Short Squeeze)"
            magnet_intensity = "強烈磁吸"
            risk_warning = f"空單部位嚴重堆積 (多空比 {ls_ratio if ls_ratio else 'N/A'})，上方具極強空頭強平軋空引力，易產生連環爆倉暴衝 ({min(short_50x, short_25x):.1f} ~ {max(short_50x, short_25x):.1f})"
        else:
            magnet_direction = "多空雙向插針洗盤"
            magnet_intensity = "常態分佈"
            risk_warning = "多空槓桿分佈均衡，注意 100x 超高槓桿在現價 ±1% 範圍內的短線雙向掃蕩"

        return {
            "price": p,
            "long_100x": long_100x,
            "long_50x": long_50x,
            "long_25x": long_25x,
            "long_10x": long_10x,
            "short_100x": short_100x,
            "short_50x": short_50x,
            "short_25x": short_25x,
            "short_10x": short_10x,
            "long_cluster": (long_cluster_low, long_cluster_high),
            "short_cluster": (short_cluster_low, short_cluster_high),
            "hi_7d": round(hi_7d, 2),
            "lo_7d": round(lo_7d, 2),
            "magnet_direction": magnet_direction,
            "magnet_intensity": magnet_intensity,
            "risk_warning": risk_warning
        }
    except Exception as e:
        _log_warn(f"calculate_liquidation_clusters failed: {type(e).__name__}: {e}")
        return None


def tiered_targets(price, direction, t1, h, l, liq_band=None):
    """三階止盈: TP1近結構 → TP2延伸層 → TP3流動性帶/費波強引力位。"""
    try:
        if t1 is None:
            return None, None, None, ""
        tp1 = t1
        _has_list = isinstance(h, (list, tuple)) and len(h) >= 20 and isinstance(l, (list, tuple)) and len(l) >= 20
        if direction == 'long':
            _far = max(h[-60:]) if _has_list else None
            tp2 = _far if (_far is not None and _far > tp1) else None
        else:
            _far = min(l[-60:]) if _has_list else None
            tp2 = _far if (_far is not None and _far < tp1) else None
        _lb_band = None
        if liq_band and isinstance(liq_band, dict):
            _lb_band = liq_band.get('band_low') if direction == 'long' else liq_band.get('band_high')
        if _lb_band is not None:
            tp3 = _lb_band
        else:
            _ext = abs(tp1 - price) * 1.5
            tp3 = price + _ext if direction == 'long' else price - _ext
        if direction == 'long':
            if tp3 and tp3 <= tp1:
                tp3 = None
            if tp2 and tp3 and tp3 <= tp2:
                tp3 = None
            if tp2 and tp2 <= tp1:
                tp2 = None
        else:
            if tp3 and tp3 >= tp1:
                tp3 = None
            if tp2 and tp3 and tp3 >= tp2:
                tp3 = None
            if tp2 and tp2 >= tp1:
                tp2 = None
        _parts = [f"TP1(50%) {tp1:.4g}"]
        if tp2:
            _parts.append(f"TP2(30%) {tp2:.4g}")
        _parts.append("Runner(20%) 追蹤止損")
        return tp1, tp2, tp3, "階梯止盈(5-3-2): " + " → ".join(_parts) + " (TP1後SL移保本)"
    except Exception:
        return t1, None, None, ""


def tri_state(price, entry_low, entry_high):
    """三態標記: 門檻收緊至 3%"""
    if not entry_low or not entry_high or not price:
        return ""
    try:
        el = float(entry_low)
        eh = float(entry_high)
        pr = float(price)
    except Exception as e:
        _log_warn(f"tri_state parse failed: {type(e).__name__}: {e}")
        return ""
    if el <= pr <= eh:
        return "[已在進場區]"
    if pr > eh:
        dist = (pr - eh) / pr * 100
    else:
        dist = (el - pr) / pr * 100
    if dist < 1.5:
        return "[高成交預期]"
    elif dist <= 3.0:
        return "[中成交預期]"
    else:
        return "[溢價過高(等不到)]"


def trigger_info(price, entry_low, entry_high):
    """進場區距離現價% + 方向。回傳 (dist_pct, dir_, None)"""
    if not entry_low or not entry_high:
        return None, None, None
    if price > entry_high:
        dist = price - entry_high
        dir_ = 'down'
    elif price < entry_low:
        dist = entry_low - price
        dir_ = 'up'
    else:
        return 0.0, 100.0, True
    dist_pct = dist / price * 100
    return dist_pct, dir_, None


def net_rr(entry, stop, target, kind, funding, maker=True, hold_days=None):
    """扣除成本後的淨 RR。kind='long'/'short'。回傳 (net_rr, cost_pct)"""
    if not entry or not stop or not target or entry == stop:
        return None, None
    if hold_days is None:
        hold_days = 2.5 if CURRENT_REGIME == '盤整' else 1.0
    fee = COST_MAKER if maker else COST_TAKER
    if funding is not None:
        fund = funding / 100.0
    else:
        fund = FUNDING_PER_8H
    if kind == 'long':
        fund_cost = fund * hold_days * 3
    else:
        fund_cost = -fund * hold_days * 3
    cost_pct = fee * 2 + COST_SLIP + fund_cost
    if kind == 'long':
        risk = entry - stop
        reward = max(target - entry - cost_pct * entry, 0)
        net = reward / risk if risk > 0 else None
    else:
        risk = stop - entry
        reward = max(entry - target - cost_pct * entry, 0)
        net = reward / risk if risk > 0 else None
    return net, cost_pct * 100


def structure_crypto(o, h, l, c, v, o1=None, h1=None, l1=None, c1=None, v1=None, atr_p=7, window=50):
    """加密適配結構學(主框架 4h + 細部 1h)。回傳 (score, desc)"""
    score, desc_sf = sf.structure_score(o, h, l, c, v)
    parts = desc_sf.split(" | ") if desc_sf and desc_sf != "結構中性" else []
    score = float(score)
    try:
        atr = _atr(h, l, c, atr_p)
        long_thresh = 0.5 * atr
        short_thresh = 0.5 * atr * 1.5
        if atr and len(c) > atr_p + 5:
            n = min(window, len(c))
            recent_high = max(h[-n:-2])
            if c[-2] > recent_high + long_thresh:
                score += 10
                parts.append(f"[OK]有效突破(收>前高+{long_thresh/atr:.1f}ATR)+10")
            elif h[-2] > recent_high and c[-2] < recent_high:
                score -= 12
                parts.append("假突破[警示](插針過高收不回)-12")

            recent_low = min(l[-n:-2])
            if c[-2] < recent_low - short_thresh:
                score -= 10
                parts.append(f"[OK]向下真跌破(收<前低-{short_thresh/atr:.2f}ATR)-10")
            elif l[-2] < recent_low and c[-2] > recent_low:
                score += 12
                parts.append("假跌破[看漲](插針過低收回)+12")

        if len(c) > window + 5:
            for i in range(len(c) - window, len(c) - 1):
                prev_h = max(h[max(0, i - n):i - 1]) if i >= n + 1 else None
                if prev_h and h[i - 1] > prev_h and c[i] < prev_h:
                    score -= 8
                    parts.append("假突破未守[警示](3根回跌)-8")
                    break
    except Exception:
        pass

    if c1 and len(c1) >= 30:
        try:
            atr1 = _atr(h1, l1, c1, 7)
            if atr1 and len(c1) >= 3:
                recent_high1 = max(h1[-40:-3])
                wick_fail = False
                for k in (1, 2):
                    if h1[-k] > recent_high1 and c1[-k] < recent_high1:
                        wick_fail = True
                        break
                if wick_fail and c1[-1] < recent_high1:
                    score -= 5
                    parts.append("1h假突破[警示](連續2根確認)-5")
            if len(c1) >= 60:
                lo_last = min(l1[-6:])
                lo_prev = min(l1[-60:-20])
                if lo_last < lo_prev * 0.99 and c1[-1] < c1[-2]:
                    score -= 4
                    parts.append("1h破前低[警示](短線弱)-4")
        except Exception:
            pass

    try:
        hps = harmonic.detect_harmonic(h, l, c, tolerance=0.03, window=5, span=200)
        if hps:
            bulls = [p for p in hps if p['direction'] == 'bullish']
            bears = [p for p in hps if p['direction'] == 'bearish']
            if bulls and bears:
                parts.append(f"和諧矛盾[警示](看漲{len(bulls)}+看跌{len(bears)}互斥,忽略)")
            else:
                picks = []
                if bulls:
                    picks.append(max(bulls, key=lambda p: p['D']))
                if bears:
                    picks.append(max(bears, key=lambda p: p['D']))
                for hp in picks:
                    tag = "看漲D點參考" if hp['direction'] == 'bullish' else "看跌D點參考"
                    parts.append(f"[WARN]VISUAL_REF_ONLY|UNVERIFIED_EDGE {hp['note']}({tag})")
    except Exception:
        pass

    score = max(0, min(100, score))
    return round(score, 1), (" | ".join(parts) if parts else "結構中性")


def structure_crypto_split(*args, **kwargs):
    """structure_crypto 的拆分量版。回傳 (score, desc, confirm, reversal)"""
    CONFIRM_KW = ('高點墊高', '低點墊高', '回踩MA20守住', '結構多頭')
    REVERSAL_KW = ('假突破', '有效突破', '向下真跌破', '假跌破', '和諧', '頭肩', '雙重', '吞噬', '十字', '旗形', '三角', '楔形')
    score, desc = structure_crypto(*args, **kwargs)
    confirm = 0.0
    reversal = 0.0
    if desc and desc != "結構中性":
        for part in desc.split(' | '):
            m = re.search(r'([+-]\d+(?:\.\d+)?)\s*$', part)
            if not m:
                continue
            try:
                val = float(m.group(1))
            except Exception:
                continue
            if any(k in part for k in CONFIRM_KW):
                confirm += val
            elif any(k in part for k in REVERSAL_KW):
                reversal += val
    return score, desc, confirm, reversal


def _rnd_price(x):
    """價位感知捨入"""
    try:
        a = abs(float(x))
        if a >= 1000:
            return round(x, 0)
        if a >= 100:
            return round(x, 1)
        if a >= 10:
            return round(x, 2)
        if a >= 1:
            return round(x, 3)
        return round(x, 4)
    except Exception:
        return x


def entry_zone_short(o, h, l, c, v, price=None, atr_p=7, regime=None):
    """做空進場區。收集阻力交匯點位並 ATR 聚類。"""
    if regime is None:
        regime = CURRENT_REGIME
    try:
        if price is None:
            price = c[-1]
        res = []

        def add(p, typ, base):
            if p and p > price and p < price * 3:
                res.append((p, typ, base))

        hi60 = max(h[-60:])
        lo60 = min(l[-60:])
        rng = hi60 - lo60
        for lv in (0.382, 0.5, 0.618):
            add(hi60 - rng * lv, f"FP60.{lv}", 0.6)

        for p, note, base in ((20, 'MA20', 0.8), (60, 'MA60', 0.6)):
            if len(c) >= p:
                m = ta.sma(c, p)[-1]
                if m:
                    add(m, note, base)

        peaks, troughs = pt.find_pivots(h, l, 5, span=min(60, len(c)))
        for idx in peaks[-5:]:
            add(h[idx], "PIVOT高", 1.0)

        if len(h) >= 5:
            add(max(h[-15:]), "近期高", 0.9)

        rev = pt.analyze_reversal(h, l, c, v)
        for rv in rev:
            if "頂" in rv["type"] and rv.get('neck') and rv['neck'] > price:
                add(rv['neck'], "雙頂頸線", 1.2)

        if not res:
            return None

        weighted = []
        for sp, typ, base in res:
            dist = (sp - price) / price * 100
            d_bonus = 1.5 if 2 <= dist <= 12 else (1.0 if dist < 2 else (0.7 if dist <= 25 else 0.3))
            weighted.append((sp, typ, base * d_bonus))
        weighted.sort(key=lambda x: x[0])

        atr = _atr(h, l, c, atr_p)
        if not atr or atr <= 0:
            atr = price * 0.02
        cw = atr * 0.8
        zones = []
        for sp, typ, w in weighted:
            placed = False
            for zn in zones:
                if abs(sp - zn['low']) <= cw:
                    zn['low'] = min(zn['low'], sp)
                    zn['high'] = max(zn['high'], sp)
                    zn['strength'] += w
                    zn['members'].append(typ)
                    placed = True
                    break
            if not placed:
                zones.append({'low': sp, 'high': sp, 'strength': w, 'members': [typ]})

        best = None
        for zn in zones:
            dist = (zn['low'] - price) / price * 100
            sc = zn['strength'] + (1.5 if 2 <= dist <= 12 else (0.5 if dist < 2 else 0.0))
            if best is None or sc > best['score']:
                best = {'zone': zn, 'score': sc, 'dist': dist}
        zn = best['zone']
        entry_low = zn['low']
        entry_high = zn['high']

        if regime == '盤整':
            sl_mult, tp_mult = 2.25, 1.5
            t1 = max(l[-40:]) if len(l) >= 40 else price * 0.95
        else:
            sl_mult, tp_mult = 2.25, 2.5
            t1 = min(l[-60:]) if len(l) >= 60 else price * 0.90

        stop = entry_high + sl_mult * atr
        t1 = max(min(t1, price - atr), price - tp_mult * atr)

        _entry_mid = (entry_low + entry_high) / 2 if entry_high > entry_low else entry_low
        risk = stop - _entry_mid
        if risk > 0:
            t1 = min(t1, _entry_mid - 2.0 * risk)
            t1 = max(t1, _entry_mid - 4.0 * risk)
        reward = _entry_mid - t1
        rr = (reward / risk) if risk > 0 else None

        _lev = float(os.environ.get('DEFAULT_LEV', '10'))
        if _lev > 1 and _entry_mid > 0:
            _liq_short = _entry_mid * (1 + 1 / _lev)
            _safe_cap = _entry_mid + (_liq_short - _entry_mid) * 0.90
            if stop >= _safe_cap:
                if _safe_cap <= _entry_mid:
                    return None
                stop = round(_safe_cap, 8)
                risk = stop - _entry_mid
                if risk > 0:
                    rr = (reward / risk)

        return {
            "price": _rnd_price(price),
            "entry_low": _rnd_price(entry_low),
            "entry_high": _rnd_price(entry_high),
            "stop": _rnd_price(stop),
            "target1": _rnd_price(t1),
            "rr": round(rr, 2) if rr else None,
            "support_types": sorted(set(zn['members']))
        }
    except Exception as e:
        _log_warn(f"entry_zone_short failed: {type(e).__name__}: {e}")
        return None


def adx_breakauth_ok(h, l, c, thr=20, p=14):
    """4h ADX 趨勢確認: >thr 才允許做多 B 位突破。回傳 (ok:bool, adx:float|None)"""
    try:
        adx, _, _ = ta.adx(h[-40:], l[-40:], c[-40:], p)
        v = adx[-1]
        if v is None:
            return False, None
        return v > thr, float(v)
    except Exception:
        return False, None


def magnet_proof_stop(recent_high, stop, atr, funding, label=""):
    """高費率時調整做空SL避開磁吸區。"""
    try:
        if funding is None or funding <= 0.05 or recent_high is None:
            return stop, ""
        if abs(stop - recent_high) <= 1.0 * atr:
            new = recent_high + 1.0 * atr
            return new, f"費率{funding:.2f}%高→SL抬離高點{label}避磁吸"
        return stop, ""
    except Exception:
        return stop, ""


def _struct_tp(h, l, c, price, kind, atr, regime):
    """結構TP: 用「下一結構支撐/阻力」當TP，受 1.5~3ATR 約束。"""
    try:
        n = len(c)
        peaks, troughs = pt.find_pivots(h, l, 5, span=min(80, n))
        base = 2.5 * atr if regime == '趨勢' else 1.5 * atr
        if kind == 'short':
            cand = [l[i] for i in troughs if l[i] < price * 0.999]
            lo = min(l[-60:]) if len(l) >= 60 else price * 0.90
            cand.append(lo)
            target = max(cand)
            lo_b = price - 3.0 * atr
            hi_b = price - 1.5 * atr
            if target < lo_b:
                target = lo_b
                src = 'atr'
            elif target > hi_b:
                target = hi_b
                src = 'atr'
            else:
                src = 'struct'
        else:
            cand = [h[i] for i in peaks if h[i] > price * 1.001]
            hi = max(h[-60:]) if len(h) >= 60 else price * 1.10
            cand.append(hi)
            target = min(cand)
            lo_b = price + 1.5 * atr
            hi_b = price + 3.0 * atr
            if target > hi_b:
                target = hi_b
                src = 'atr'
            elif target < lo_b:
                target = lo_b
                src = 'atr'
            else:
                src = 'struct'
        return round(target, 4), src
    except Exception:
        return (
            round(price - (2.5 * atr if kind == 'short' and regime == '趨勢' else 1.5 * atr), 4)
            if kind == 'short'
            else round(price + (2.5 * atr if regime == '趨勢' else 1.5 * atr), 4)
        ), 'atr'


def _trail_after_tp(h, l, c, target1, direction='long', mult=2.5, atr_p=7):
    """target1後接 Chandelier 追蹤止損。"""
    try:
        if h is None or l is None or len(h) < 30:
            return None
        cur = c[-1]
        hh = list(h)[-80:]
        ll = list(l)[-80:]
        cc = list(c)[-80:]
        _, ce_now, _ = _ts.chandelier(hh, ll, cc, n=22, mult=mult, direction=direction)
        atr = _ts._atr(hh, ll, cc, atr_p)
        if atr is None or atr <= 0:
            atr = (max(hh) - min(ll)) * 0.05
        if ce_now is None:
            return None
        trail = ce_now
        if direction == 'long' and trail > cur:
            return None
        if direction == 'short' and trail < cur:
            return None
        if target1:
            if direction == 'long' and trail > target1:
                trail = target1
            elif direction == 'short' and trail < target1:
                trail = target1
        dist = abs(cur - trail) / cur * 100 if cur else None
        return {
            "trail": round(trail, 6),
            "dist_pct": round(dist, 2) if dist is not None else None,
            "mult": mult,
            "atr": round(atr, 8)
        }
    except Exception as e:
        _log_warn(f"_trail_after_tp failed: {type(e).__name__}: {e}")
        return None


def _p(x):
    """自適應精度"""
    x = float(x)
    if abs(x) >= 1000:
        return round(x, 0)
    if abs(x) >= 100:
        return round(x, 1)
    if abs(x) >= 10:
        return round(x, 2)
    return round(x, 4)


def bentry_zone(o, h, l, c, v, price=None, kind='long', atr_p=7, regime='趨勢'):
    """B位(積極, 破位追): 解決A位「等不到」的焦慮。"""
    try:
        if price is None:
            price = c[-1]
        atr = _atr(h, l, c, atr_p)
        if not atr or atr <= 0:
            atr = price * 0.02
        n = min(60, len(c))
        hi = max(h[-n:-3]) if len(h) >= 5 else max(h)
        lo = min(l[-n:-3]) if len(l) >= 5 else min(l)
        if kind == 'long':
            entry = hi + 0.1 * atr
            stop = hi - 1.0 * atr
            t1, tsrc = _struct_tp(h, l, c, price, 'long', atr, regime)
            risk = entry - stop
            reward = max(t1 - entry, 0)
            trigger = f"破前高{_p(hi)}"
        else:
            peaks, troughs = pt.find_pivots(h, l, 5, span=min(60, n))
            support = min(l[-25:]) if len(l) >= 25 else lo
            if troughs:
                support = l[troughs[-1]] if l[troughs[-1]] < lo else lo
            brk = None
            for i in range(len(c) - 2, max(len(c) - 7, -1), -1):
                if c[i] < support:
                    brk = i
                    break
            if brk is None:
                return None
            bounce = None
            for i in range(brk + 1, min(brk + 4, len(c))):
                if h[i] >= support - 0.5 * atr:
                    if c[i] < support + 1.0 * atr:
                        bounce = i
                        break
            if bounce is None:
                return None
            entry = min(price, h[bounce] - 0.1 * atr)
            stop = h[bounce] + 0.5 * atr
            if (stop - entry) < 0.8 * atr:
                stop = entry + 0.8 * atr
            t1, tsrc = _struct_tp(h, l, c, price, 'short', atr, regime)
            if entry - t1 < 0:
                t1 = entry - 1.5 * atr
            risk = stop - entry
            reward = max(entry - t1, 0)
            trigger = f"破位{_p(support)}積極回踩"
        rr = (reward / risk) if risk > 0 else None
        if rr is None or rr < 1.5:
            return None
        return {
            "entry": round(entry, 4),
            "stop": round(stop, 4),
            "target1": round(t1, 4),
            "rr": round(rr, 2) if rr else None,
            "trigger": trigger,
            "atr": round(atr, 4)
        }
    except Exception as e:
        _log_warn(f"bentry_zone failed: {type(e).__name__}: {e}")
        return None


def broke_reversal(o, h, l, c, v, price=None, atr_p=7, regime='盤整', rsi=None):
    """破位回踩做空。回傳 dict 或 None: {entry, stop, target1, rr, trigger, mode='broke_reversal'}"""
    try:
        if price is None:
            price = c[-1]
        n = len(c)
        if n < 80:
            return None
        if rsi is not None and rsi >= 50:
            return None
        atr = _atr(h, l, c, atr_p)
        if not atr or atr <= 0:
            atr = price * 0.02
        peaks, troughs = pt.find_pivots(h, l, 5, span=min(80, n))
        support = None
        if len(troughs) >= 2:
            support = troughs[-2]
        if support is None:
            lo20 = min(l[-25:])
            support = lo20
        s_price = l[support] if isinstance(support, int) else support

        sweep = False
        sweep_idx = None
        sweep_low = None
        for i in range(len(c) - 2, max(len(c) - 8, -1), -1):
            if l[i] < s_price:
                if c[i] >= s_price:
                    sweep = True
                    sweep_idx = i
                    sweep_low = l[i]
                    break

        broken = False
        break_idx = None
        for i in range(len(c) - 2, max(len(c) - 6, -1), -1):
            if c[i] < s_price:
                broken = True
                break_idx = i
                break

        if not broken and not sweep:
            return None

        q_idx = break_idx if break_idx is not None else sweep_idx
        if q_idx is not None and 0 <= q_idx < len(c):
            amp = h[q_idx] - l[q_idx]
            if amp < 0.3 * atr:
                return None

        is_sweep = sweep
        ref_s = s_price
        base_idx = break_idx if break_idx is not None else (sweep_idx if sweep_idx is not None else len(c) - 1)
        break_low = ref_s

        retest_ok = False
        retest_high = None
        retest_low = None
        retest_idx = None
        n_retest_window = min(base_idx + 9, len(c))
        for i in range(base_idx + 1, n_retest_window):
            if h[i] >= break_low - 0.5 * atr:
                retest_ok = True
                retest_high = h[i]
                retest_low = l[i]
                retest_idx = i
                break
            if c[i] >= ref_s + 1.0 * atr:
                return None
        if not retest_ok:
            return None

        confirm_ok = False
        for i in range(retest_idx, min(retest_idx + 3, len(c))):
            body = abs(c[i] - o[i])
            rng = h[i] - l[i]
            up_shadow = h[i] - max(c[i], o[i])
            if (rng > 0 and up_shadow > 1.2 * body and up_shadow > 0.3 * rng) or (i > retest_idx and c[i] < retest_low):
                confirm_ok = True
                break
        if not confirm_ok:
            return None

        entry = min(price, retest_high * 0.999)
        stop_candidate = retest_high + 0.5 * atr
        if (stop_candidate - entry) < 0.8 * atr:
            stop_candidate = entry + 0.8 * atr
        stop = stop_candidate

        t1, tsrc = _struct_tp(h, l, c, price, 'short', atr, regime)
        if entry - t1 < 0:
            t1 = entry - 1.5 * atr
        risk = stop - entry
        reward = max(entry - t1, 0)
        rr = (reward / risk) if risk > 0 else None
        if rr is None or rr < 1.8:
            return None

        mode_note = f"Sweep掃{ref_s:.4f}" if is_sweep else f"破位{ref_s:.4f}"
        mode_note += f"回踩確認空(TP:{tsrc})"
        return {
            "entry": round(entry, 4),
            "stop": round(stop, 4),
            "target1": round(t1, 4),
            "rr": round(rr, 2) if rr else None,
            "trigger": mode_note,
            "support": round(ref_s, 4),
            "sweep": bool(is_sweep),
            "tp_src": tsrc,
            "retest_high": round(retest_high, 4),
            "mode": "broke_reversal"
        }
    except Exception:
        return None


def sweep_rebound_long(o, h, l, c, v, price=None, atr_p=7, regime='盤整', rsi=None):
    """假跌破→重新站回→反彈做多。回傳 dict 或 None: {entry, stop, target1, rr, trigger, mode='sweep_rebound_long'}"""
    try:
        if price is None:
            price = c[-1]
        n = len(c)
        if n < 80:
            return None
        if rsi is not None and rsi <= 50:
            return None
        atr = _atr(h, l, c, atr_p)
        if not atr or atr <= 0:
            atr = price * 0.02
        peaks, troughs = pt.find_pivots(h, l, 5, span=min(80, n))
        support = None
        if len(troughs) >= 2:
            support = troughs[-2]
        if support is None or not isinstance(support, int):
            lo25 = min(l[-25:])
            support = lo25
        s_price = l[support] if isinstance(support, int) else support

        sweep = False
        sweep_idx = None
        sweep_low = None
        for i in range(len(c) - 1, max(len(c) - 8, -1), -1):
            if l[i] < s_price and c[i] >= s_price:
                sweep = True
                sweep_idx = i
                sweep_low = l[i]
                break
        if not sweep:
            return None

        if sweep_idx is not None:
            amp = h[sweep_idx] - l[sweep_idx]
            if amp < 0.3 * atr:
                return None

        recovered = False
        rec_idx = None
        for i in range(sweep_idx + 1, min(sweep_idx + 6, n)):
            if c[i] > s_price:
                recovered = True
                rec_idx = i
                break
            if l[i] < sweep_low - 0.5 * atr:
                return None
        if not recovered:
            return None

        entry = max(price, s_price) if rec_idx is not None else price
        stop_candidate = sweep_low - 0.8 * atr
        stop = stop_candidate
        if (entry - stop) < 0.8 * atr:
            stop = entry - 0.8 * atr

        t1, tsrc = _struct_tp(h, l, c, price, 'long', atr, regime)
        if t1 <= entry:
            t1 = entry + 1.5 * atr
        risk = entry - stop
        reward = max(t1 - entry, 0)
        rr = (reward / risk) if risk > 0 else None
        if rr is None or rr < 1.8:
            return None
        return {
            "entry": round(entry, 4),
            "stop": round(stop, 4),
            "target1": round(t1, 4),
            "rr": round(rr, 2) if rr else None,
            "trigger": f"向下sweep掃{s_price:.4f}→站回確認彈升(TP:{tsrc})",
            "support": round(s_price, 4),
            "sweep": True,
            "tp_src": tsrc,
            "sweep_low": round(sweep_low, 6),
            "mode": "sweep_rebound_long"
        }
    except Exception:
        return None

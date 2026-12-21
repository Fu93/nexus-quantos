#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
consol_sel.py — 自動鎖定「窄帶橫盤整理區」範圍 (flags/consolidation face locator)

研究目標 (research/consolidation_zone_locate_20260825.md):
  用純程式鎖定「一段窄帶橫盤整理區」的起始點與範圍,
  解決 3231(該鎖定) vs 2357(該排除) 的分界。

核心想法 (多窗口掃描 + 震盪門檻):
  整理區 = 尾部一段「來回窄帶震盪」, 特徵:
    (1) 有足夠長度 (W≥7)
    (2) 上緣/下緣各有 ≥3 次獨立觸及 (Bulkowski 5-touch 精神)
        → 不是單向噴出, 是「來回」
    (3) 振幅 >> 淨位移 (bounce=振幅/漂移 ≥1.5)
        → 橫向震盪, 非斜向推進
    (4) 寬度 ≤ 價格 25%
        → 窄帶
  選法: 在合格窗口中取「min(上緣觸點,下緣觸點) × W」最大者
        = 觸點最多 + 區間夠長 + 區間最小(寬度上限內)。

回傳 (face_start_idx_in_seg, face_top, face_bot, face_width, window_W, stats)
  face_start_idx_in_seg 為相對於傳入陣列末端的索引 (seg_n - W)。
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
def _median(x):
    s = sorted(x); m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def select_face(h, l, c, min_w=7, max_w=24, width_cap_pct=25.0,
                bounce_min=1.5, touch_min=3, top_zone=0.22,
                pole_ret=0.0, pole_lookback=30):
    """
    掃描窗口長度 W in [min_w, max_w], 回傳最佳合格整理區或 None。
    h/l/c 為尾巴段的 high/low/close (相對於偵測器 lookback 窗)。

    pole_ret>0 時: 加「旗桿約束」— 只接受「窗口前方存在 ≥pole_ret 單向移動(旗桿)」的窗口,
      並在滿足者中取 s 最大(最靠右的旗面, 避免吞入旗桿)。
      2026-08-26 加入(修: 乾淨窄帶會讓所有窗口同分 → 選到 s=0 吞整個序列 → 旗桿追溯失效)。
      純窄帶 scan(楔形等不需旗桿)可傳 pole_ret=0(預設)不啟用。
    """
    seg_n = len(c)
    if seg_n < min_w:
        return None
    def _has_pole(_s):
        if _s < 1:
            return False
        _fsp = c[_s]
        for _q in range(_s-1, max(0, _s-pole_lookback)-1, -1):
            if abs(c[_q]-_fsp)/(_fsp or 1e-9) >= pole_ret:
                return True
        return False
    cands = []
    for W in range(min_w, max_w + 1):
        if W > seg_n:
            break
        s = seg_n - W
        fh = h[s:]; fl = l[s:]; fc = c[s:]
        # 帶勿被「剛冒出的突破K」污染: 帶的高低用「去尾2根」定義
        #   (突破K常把 top 頂高 / 把 bot 戳低, 卻非整理區來回的一部分)
        _bd_h = fh[:-2] if len(fh) > 3 else fh
        _bd_l = fl[:-2] if len(fl) > 3 else fl
        top = max(_bd_h); bot = min(_bd_l); rng = top - bot
        if rng <= 0:
            continue
        ref = max(c[-1], 1e-9)
        z = rng * top_zone
        tHi = sum(1 for v in _bd_h if v >= top - z)
        tLo = sum(1 for v in _bd_l if v <= bot + z)
        amp = rng
        # 漂移量避免被「突破K」污染: face 終點取去尾2根的收盤 (同帶的定義)
        _fc_end = fc[-3] if len(fc) > 3 else fc[-1]
        drift = abs(_fc_end - fc[0])
        bounce = amp / max(drift, 1e-9)
        width = rng / ref * 100
        # 中位數穿越次數(參考, 輔助動態語義; 不當硬門檻)
        med = _median(fc); above = fc[0] >= med; xc = 0
        for v in fc[1:]:
            na = v >= med
            if na != above:
                xc += 1
            above = na
        ok = (W >= min_w and tHi >= touch_min and tLo >= touch_min
              and bounce >= bounce_min and width <= width_cap_pct)
        cands.append(dict(W=W, s=s, top=top, bot=bot, rng=rng, tHi=tHi,
                          tLo=tLo, bounce=bounce, width=width, xc=xc, ok=ok))
    elig = [c for c in cands if c['ok']]
    if not elig:
        return None
    # 旗桿約束(pole_ret>0): 過濾出「窗口前方有旗桿」者, 取 s 最大(最靠右旗面,含旗桿不得吞)。
    if pole_ret > 0:
        _pool = [e for e in elig if _has_pole(e['s'])]
        if _pool:
            best = max(_pool, key=lambda e: (e['s'], -e['width']))
            return best
        # 無任何窗口前方有旗桿 → 退回「最靠右的合格窗口」, 讓偵測器自行決定是否無旗桿
        best = max(elig, key=lambda e: (e['s'], -e['width']))
        return best
    # 選: min(tH,tL)*W 最大 (長且雙面震盪), tiebreak 寬度較小
    best = max(elig, key=lambda c: (min(c['tHi'], c['tLo']) * c['W'], -c['width']))
    return best

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / synth_decision.py
「單檔綜合研判」— 把八個分析維度合成一個最終決策
================================================================
analyze.py 目前輸出 8 大段(技術/多週期/法人/結構/成本/追蹤/形態/交易計畫),
但「各自獨立, 沒合成一個結論」。這個模組把關鍵維度統一轉成分數,
加權合成「綜合信心分(0-100) + 一句話結論 + 建議動作」。

六維評分(權重依量化規範「技術50/結構20/基本面15/法人15」精神調整為單檔版):
  - 方向共振  25% : 三維投票 三層共振方向
  - 結構健康  20% : structure_score (頭肩/三角/楔形/旗形等)
  - 趨勢結構  15% : trend_tools 趨勢線/反轉日/缺口
  - 成本位置  12% : 現價相對 Volume Profile 價值區 (POC/VA)
  - 追蹤止損  13% : 現價距 Chandelier 追蹤位 / SuperTrend 方向
  - 盈虧比    15% : entry_zone RR (風險報酬)

輸出: {score, verdict(一句話), action(建議動作), detail[(維度,分,說明)], levels}

純 Python 標準庫。用法:
  程式內:  import synth_decision as sd; r=sd.synthesize(o,h,l,c,v, code)
  命令列:  python3 synth_decision.py 2330.TW --multi
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _clean(vals):
    return [x if x is not None else (vals[i-1] if i > 0 and vals[i-1] is not None else 0)
            for i, x in enumerate(vals)]


def synthesize(o, h, l, c, v, code="", do_multi=False, inst_flow=None, pe=None, yield_pct=None):
    """把 OHLCV(fundamental/法人可選) 合成單檔綜合研判.
    inst_flow: 三大法人買賣超股數(正=買超偏多/負=賣超偏空), 提供時加成.
    pe: 本益比(低=便宜偏多/高=貴偏空), yield_pct: 殖利率(高偏多/低偏空). 提供時加成.
    回傳 dict
    """
    import tw_technical as ta
    import patterns as pt
    import structure_filter as sf
    import trailing_stop as ts
    import volume_profile as vp
    import entryzone_v4 as ez
    import trend_tools as tt
    import discipline as dc

    h = _clean(h); l = _clean(l); c = _clean(c)
    detail = []
    unavailable = []
    warnings = []
    score = 0.0
    price = c[-1] if c else 0

    def _mark_unavailable(name, reason):
        """Record a dimension as unavailable instead of assigning a neutral score."""
        unavailable.append(name)
        detail.append((name, None, f"UNAVAILABLE:{reason}"))

    _BASE_DIMS = ("方向共振", "結構健康", "追蹤止損", "成本位置", "盈虧比", "趨勢結構")
    if len(c) < 20:
        # 八個引擎都至少需要一段歷史才能形成有意義的判斷；不要在資料不足時
        # 讓 structure/trend 等函式回傳的 50 分看起來像真的評估。
        for _name in _BASE_DIMS:
            _mark_unavailable(_name, f"INSUFFICIENT_OHLCV:{len(c)}")
        return {
            "code": code, "price": round(price, 2),
            "score": None, "score_available": False, "is_complete": False,
            "coverage_pct": 0.0, "unavailable": list(unavailable), "warnings": [],
            "verdict": "資料不足，無法形成綜合判斷",
            "action": "等待資料補齊；不以中性分數代替缺失維度",
            "bias_period": "長線資料不足", "action_period": "— (資料不足)",
            "detail": detail, "levels": {"trailing_stop": None},
        }

    # ── 1. 方向共振 25% ──
    dir_s = None
    vtot = None
    try:
        dif, dea, hist = ta.macd(c)
        vote = ta.vote_system(c, h, l, [x or 0 for x in v], dif, dea, hist)
        vtot = vote['total']
        # 合計 -15~+15 之間, 映射到 0-100
        dir_s = max(0, min(100, 50 + vtot * 6))
        # 三層共振加成(選用多週期時)
        if do_multi:
            try:
                import multiframe as mf
                mfr = mf.mtf_confluence(c, h, l, market='stock')
                if mfr and mfr.get('共振'):
                    if '三層' in mfr['共振'] and '同向' in mfr['共振']:
                        dir_s = min(100, dir_s + 15)
                        dir_s = 100 if '多頭' in mfr['共振'] else 30
                    elif '兩層' in mfr['共振']:
                        # 兩層同向: 加權但標示不完整
                        dir_s = min(95, dir_s + 8)
            except Exception as e:
                # 多週期共振為可選加成層，失敗不影響基礎三維投票，但需留痕。
                # 不把降級寫成 detail 分數，否則會多算一個 0 分維度。
                warnings.append(f"多週期共振層降級:{str(e)[:40]}")
        _lab = "多頭" if vtot > 2 else ("空頭" if vtot < -2 else "盤整/觀望")
        detail.append(("方向共振", round(dir_s), f"{_lab}(三維投票{vtot:+d}) 權重25%"))
    except Exception as e:
        _mark_unavailable("方向共振", f"DIRECTION_ENGINE_FAILED:{str(e)[:40]}")

    # ── 2. 結構健康 20% ──
    struct_s = None
    struct_desc = ""
    try:
        struct_s, struct_desc = sf.structure_score(o, h, l, c, [x or 0 for x in v])
        if struct_s is None:
            raise ValueError("STRUCTURE_SCORE_EMPTY")
        detail.append(("結構健康", struct_s, f"{struct_desc[:45]} 權重20%"))
    except Exception as e:
        _mark_unavailable("結構健康", f"STRUCTURE_ENGINE_FAILED:{str(e)[:40]}")

    # ── 3. 追蹤止損 13% ──
    trail_s = None
    try:
        tr = ts.trailing_stop(h, l, c, direction="long")
        st_dir = tr.get('supertrend_dir')
        ce = tr.get('chandelier')
        if st_dir not in ('多頭', '空頭'):
            raise ValueError("SUPERTREND_UNAVAILABLE")
        if not ce or not price:
            raise ValueError("TRAILING_STOP_UNAVAILABLE")
        if st_dir == '多頭' and price > ce:
            dist = (price - ce) / price * 100
            # 鐘型曲線: 距追蹤位 1-3% 最佳(85分), 過遠(>5%)遞減(追高風險)
            if dist <= 3.0:
                trail_s = min(90, 55 + dist * 10)   # 0%→55, 3%→85
            else:
                trail_s = max(40, 85 - (dist - 3) * 8)  # 3%→85, 8%→45
            _trail_d = f"追蹤位{ce:.1f}下方{dist:.1f}% 趨勢多頭"
        elif st_dir == '多頭' and price <= ce:
            trail_s = 30  # 已跌破追蹤位
            _trail_d = f"跌破追蹤位{ce:.1f} 轉弱"
        else:
            trail_s = 25
            _trail_d = f"SuperTrend {st_dir}, 多頭追蹤位失效"
        detail.append(("追蹤止損", trail_s, _trail_d + " 權重13%"))
    except Exception as e:
        _mark_unavailable("追蹤止損", f"TRAILING_ENGINE_FAILED:{str(e)[:40]}")

    # ── 4. 成本位置 12% (Volume Profile 價值區) ──
    cost_s = None
    try:
        vpr = vp.volume_profile(h, l, c, [x or 0 for x in v], lookback=120)
        if not (vpr and vpr.get('val') and vpr.get('vah')):
            raise ValueError("VOLUME_PROFILE_UNAVAILABLE")
        val, vah = vpr['val'], vpr['vah']
        if val <= price <= vah:
            # 在價值區內: 貼近 POC 最強, 貼上緣次之
            poc = vpr.get('poc', (val + vah) / 2)
            dist_poc = abs(price - poc) / max((vah - val) / 2, 1e-9)
            cost_s = 60 + max(0, (1 - dist_poc)) * 30  # 貼近POC→90
            _c = f"現價{price:.1f}在價值區[{val:.1f}~{vah:.1f}] POC={poc:.1f}"
        elif price > vah:
            cost_s = 40  # 在價值區上方(追高)
            _c = f"現價{price:.1f}在價值區上方[{vah:.1f}](追高)"
        else:
            cost_s = 60  # 在價值區下方(超跌)
            _c = f"現價{price:.1f}在價值區下方[{val:.1f}](超跌)"
        detail.append(("成本位置", round(cost_s), _c + " 權重12%"))
    except Exception as e:
        _mark_unavailable("成本位置", f"COST_ENGINE_FAILED:{str(e)[:40]}")

    # ── 5. 盈虧比 15% (entry_zone RR) ──
    rr_s = None
    try:
        z = ez.entry_zone_v4(o, h, l, c, [x or 0 for x in v], use_120=False)
        if not (z and z.get('rr') is not None):
            raise ValueError("ENTRY_ZONE_UNAVAILABLE")
        rr = z['rr']
        # RR<0(追高) → 低分; RR≥1.5 → 高分
        if rr < 0:
            rr_s = max(5, 20 + rr * 20)
        else:
            rr_s = min(95, 30 + rr * 30)
        detail.append(("盈虧比", round(rr_s),
                      f"RR={rr:.2f} 進場[{z.get('entry_low')}~{z.get('entry_high')}] 權重15%"))
    except Exception as e:
        _mark_unavailable("盈虧比", f"RR_ENGINE_FAILED:{str(e)[:40]}")

    # ── 6. 趨勢結構 15% ──
    trend_s = None
    try:
        tsk = tt.trend_summary(h, l, c, o)
        if not tsk:
            raise ValueError("TREND_STRUCTURE_UNAVAILABLE")
        tl = tsk.get('trendlines') or []
        ch = tsk.get('channel') or []
        rd = tsk.get('reversal_day') or {}
        gap = tsk.get('gap') or {}
        if not (tl or ch or rd or gap):
            raise ValueError("TREND_STRUCTURE_UNAVAILABLE")
        trend_s = 50.0
        # 基礎: 趨勢線多空
        if tl:
            last = tl[-1]
            lv = last['slope'] * (len(c) - 1) + last['intercept']
            if last['type'] == '下降' and c[-1] < lv:
                trend_s -= 15
            elif last['type'] == '上升' and c[-1] > lv:
                trend_s += 15
        # 管道: 價格在管道內偏多
        if ch:
            trend_s += 5
        # 反轉日: 頂反轉扣分
        if rd.get('type') and '頂' in str(rd.get('type')):
            trend_s -= 10
        # 缺口: 中繼向上加分, 衰竭向下扣分
        gtype = gap.get('type', '')
        if '中繼' in gtype and gap.get('dir', 0) > 0:
            trend_s += 5
        trend_s = max(5, min(95, trend_s))
        _tr = f"趨勢線{'有' if tl else '無'} 管道{'有' if ch else '無'} 反轉{'頂' if rd.get('type') and '頂' in str(rd.get('type')) else '無'}"
        detail.append(("趨勢結構", round(trend_s), _tr + " 權重15%"))
    except Exception as e:
        _mark_unavailable("趨勢結構", f"TREND_ENGINE_FAILED:{str(e)[:40]}")

    # ── 加權合成 ──
    base_w = {"方向共振": 0.25, "結構健康": 0.20, "追蹤止損": 0.13,
              "成本位置": 0.12, "盈虧比": 0.15, "趨勢結構": 0.15}
    w = dict(base_w)
    # ── 基本面/法人 (可選, 提供時納入並重新歸一權重, 對應量化規範四因子 基本面15/法人15) ──
    optional_mode = pe is not None or inst_flow is not None
    if optional_mode:
        # 法人: 買超偏多
        if inst_flow is not None:
            # 法人股數分母需夠大, 否則幾張就滿分, 喪失鑑別力
            # 5000 股 ≈ 台股中型股單日法人基本量, 滿分需 ~200,000 股
            _flow_score = 50 + (1 if inst_flow > 0 else -1) * min(40, abs(inst_flow) // 5000)
            _flow_score = max(20, min(85, _flow_score))
            detail.append(("法人動向", int(_flow_score),
                          f"{ '買超' if inst_flow>0 else '賣超' } {abs(inst_flow):,}股 權重(重置)"))
        # 基本面: 本益比低/殖利率高偏多
        if pe is None:
            pass
        elif pe > 0:
            _pe_score = max(20, min(85, 70 - (pe - 10) * 1.2))  # PE10→58, PE40→34
            detail.append(("基本面", int(_pe_score), f"PE={pe:.1f} 權重(重置)"))
        else:
            _mark_unavailable("基本面", "INVALID_PE")
        # 重新歸一: 只對真正有分數的維度等重，不可用維度不參與
        _available_dims = [d[0] for d in detail if d[1] is not None]
        if _available_dims:
            _each = 1.0 / len(_available_dims)
            w = {name: _each for name in _available_dims}
        else:
            w = {}
    else:
        _available_dims = [d[0] for d in detail if d[1] is not None]
        _weight_total = sum(base_w.get(name, 0.0) for name in _available_dims)
        w = ({name: base_w[name] / _weight_total for name in _available_dims}
             if _weight_total > 0 else {})

    _coverage = (len(_available_dims) / len(detail)) if detail else 0.0
    if w and len(_available_dims) >= 2 and _coverage >= 0.5:
        score = sum(d[1] * w[d[0]] for d in detail if d[1] is not None)
        score = max(0, min(100, score))
    else:
        score = None

    # ── 逆勢覆蓋 (關鍵: 方向+追蹤都偏空時, 高RR不是買訊而是「等反轉」訊號) ──
    _d_lookup = {d[0]: d[1] for d in detail}
    _dir_sc = _d_lookup.get("方向共振")
    _trail_sc = _d_lookup.get("追蹤止損")
    _struct_sc = _d_lookup.get("結構健康")
    _bear_override = False
    if score is not None and _dir_sc is not None and _trail_sc is not None and _dir_sc <= 45 and _trail_sc <= 40:
        # 方向轉空 + 追蹤位失效 → 強烈逆勢, 綜合分上限壓低, 不因盈虧比漂亮而給買
        score = min(score, 45)
        _bear_override = True
        detail.append(("[WARN]逆勢覆蓋", 30,
                      "方向+追蹤同步偏空, 高盈虧比視為『等反轉』非買訊"))
    elif score is not None and _struct_sc is not None and _struct_sc <= 35:
        # 結構破敗但方向未整個翻空: 略降
        score = min(score, 58)
        detail.append(("[WARN]結構弱", _struct_sc, "結構分偏低, 信心打折"))

    # ── 結論與建議動作 ──
    if score is None:
        verdict = "資料不足，無法形成綜合判斷"
        action = "等待資料補齊；不以中性分數代替缺失維度"
    elif _bear_override:
        verdict = "方向+追蹤偏空, 逆勢勿做多"
        action = "勿只因進場區/盈虧比看似OK就做多; 等站回追蹤位或多方共振再評估"
    elif score >= 70:
        verdict = "偏多強勢, 條件共振良好"
        action = "回撤至進場區中下緣可分批進場; 站穩MA20+放量確認則積極"
    elif score >= 55:
        verdict = "多方但未達強共振, 需挑時機"
        action = "等回撤至支撐區或突破壓力後回踩確認再進; 不宜追高"
    elif score >= 40:
        verdict = "多空膠著/結構待確認"
        action = "觀望為主; 等方向明確(三層共振或結構改善)再動作"
    else:
        verdict = "偏空/結構破敗, 逆勢風險高"
        action = "避免做多; 若持倉則依追蹤止損離場, 空手觀望"
    if score is not None and unavailable:
        verdict += f"（{len(unavailable)} 個維度不可用）"
        action += "；不可用維度未納入評分"

    # ── TV框架7: 標明「偏見週期 vs 操作週期」(實盤校準 2026-08-18) ──
    # 偏見週期 = 長線(週/日MA60)定大方向; 操作週期 = 當前三維投票方向(進出執行層級)
    bias_period = "—"
    try:
        if len(c) >= 60:
            _ma60 = sum(c[-60:])/60
            if price > _ma60: bias_period = "長線多頭(偏見偏多)"
            else: bias_period = "長線空頭(偏見偏空)"
        else:
            bias_period = "長線資料不足"
    except Exception:
        bias_period = "—"
    try:
        if vtot is None:
            action_period = "— (資料不足)"
        elif vtot > 2: action_period = "操作偏多(短中線) 可做多"
        elif vtot < -2: action_period = "操作偏空(短中線) 觀望/避多"
        else: action_period = "操作盤整 觀望"
    except Exception:
        action_period = "—"
    return {
        "code": code, "price": round(price, 2),
        "score": round(score) if score is not None else None,
        "score_available": score is not None,
        "is_complete": not unavailable,
        "coverage_pct": round(_coverage * 100.0, 1),
        "unavailable": list(unavailable),
        "warnings": list(warnings),
        "verdict": verdict, "action": action,
        "bias_period": bias_period, "action_period": action_period,
        "detail": detail,
        "levels": {
            "trailing_stop": detail[2] if len(detail) > 2 else None,
        },
    }


def print_synth(r):
    """印出綜合研判卡片；不可用維度顯示 N/A，不偽裝成 50 分。"""
    print(f"\n{'═'*56}")
    _score = r.get('score')
    _score_txt = f"{_score}/100" if _score is not None else "N/A (資料不足)"
    print(f"  {r.get('code','')} 綜合研判 | 現價 {r.get('price')} | 綜合信心 {_score_txt}")
    print(f"{'═'*56}")
    for name, sc, note in r.get('detail', []):
        if sc is None:
            print(f"  {name:6s} N/A       {note}")
            continue
        sc = int(round(sc))
        bar = "█" * int(sc / 10)
        bar = f"{bar:<10}"
        print(f"  {name:6s} {sc:3d} {bar} {note}")
    print(f"{'─'*56}")
    print(f"  [統計] 結論: {r.get('verdict')}")
    print(f"  [目標] 建議: {r.get('action')}")
    if r.get('bias_period') or r.get('action_period'):
        print(f"   偏見週期: {r.get('bias_period')} | 操作週期: {r.get('action_period')}")
    print(f"{'═'*56}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python3 synth_decision.py 2330.TW [--multi]"); sys.exit(1)
    sym = sys.argv[1].strip()
    do_multi = '--multi' in sys.argv
    import tw_technical as ta
    d, o, h, l, c, v = ta.fetch_ohlcv(sym)
    o = _clean(o); h = _clean(h); l = _clean(l); c = _clean(c)
    r = synthesize(o, h, l, c, v, code=sym, do_multi=do_multi)
    print_synth(r)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / trailing_stop.py
「ATR 追蹤止損」(Chandelier Exit + SuperTrend) 純 Python 標準庫
================================================================
把「固定 % 止損」升級成「波動率自適應的追蹤止損」, 幫你:
  - 趨勢中抱住利潤(止損隨價格高點上移)
  - 盤整時不會被太緊的止損掃出(緩衝隨 ATR 放大縮小)

核心概念
  - Chandelier Exit: 錨「最高高/最低低」往回扣 ATR×mult, 是追蹤止損線
     做多: CE = HighestHigh(n) - ATR(n) × mult
     做空: CE = LowestLow(n)  + ATR(n) × mult
  - SuperTrend:     以 hl2 ± ATR×mult 棘輪(只能貼近不能遠離)翻轉判多空
                    價格收破線 → 翻向. 單線視覺, 較容易 wipsaw 但停損較緊
  - Escape Signal:  價格收破追蹤線 → 出場信號

設計取捨(誠實)
  - 純 Python 標準庫 (PEP668)
  - Chandelier 給「追蹤止損價位」(較緩衝, 趨勢單愛用)
  - SuperTrend 給「多空方向狀態」(盤整易翻, 僅參考)
  - mult 依市場調整: ATR 大(高波動)→ 用較大 mult 防掃損
用法:
  import trailing_stop as ts
  r = ts.trailing_stop(highs, lows, closes, direction="long")
  # r['chandelier'], r['supertrend'], r['supertrend_dir'], r['atr']
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import math

# [SSOT 門面整合] 導出策略權威出場模組之 simulate_trailing_exit，消除雙軌維護與時態漂移
try:
    from taiwan_strategy.strategy.exit import simulate_trailing_exit
except ImportError:
    simulate_trailing_exit = None


def _atr_series(h, l, c, p=14):
    """計算滾動 Average True Range 序列 (Wilder smoothing)."""
    trs = []
    for i in range(len(h)):
        if i == 0:
            trs.append(h[i] - l[i])
        else:
            trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    if len(trs) < p:
        return [None] * len(h)
    
    atr_res = [None] * len(h)
    atr = sum(trs[:p]) / p
    atr_res[p - 1] = atr
    for i in range(p, len(trs)):
        atr = (atr * (p - 1) + trs[i]) / p
        atr_res[i] = atr
    return atr_res


def _atr(h, l, c, p=14):
    """Average True Range 最終標量."""
    s = _atr_series(h, l, c, p)
    return s[-1] if s else None


def chandelier(highs, lows, closes, n=22, mult=3.0, direction="long"):
    """
    Chandelier Exit 追蹤止損線系列。
    回傳: (stop_series, current_stop, atr)
      stop_series[i] = 第 i 根的追蹤止損位(最新在最後)
    """
    h, l, c = list(highs), list(lows), list(closes)
    stops = [None] * len(h)
    # T-1 fix: 使用滾動 ATR 序列，而非單一末端 ATR 污染全歷史
    atr_s = _atr_series(h, l, c, p=14)
    if not any(v is not None for v in atr_s):
        return stops, None, None
    for i in range(len(h)):
        cur_atr = atr_s[i]
        if cur_atr is None:
            continue
        j0 = max(0, i - n + 1)
        if direction == "long":
            hi = max(h[j0:i + 1])
            stops[i] = hi - mult * cur_atr
        else:
            lo = min(l[j0:i + 1])
            stops[i] = lo + mult * cur_atr
    return stops, stops[-1], atr_s[-1]


def supertrend(highs, lows, closes, n=10, mult=3.0):
    """
    SuperTrend: 棘輪帶翻轉.
    回傳: (line_series, direction_series, dir_str, current_line)
      dir_str: '多頭'/'空頭' (最新)
    """
    h, l, c = list(highs), list(lows), list(closes)
    hl2 = [(h[i] + l[i]) / 2.0 for i in range(len(h))]
    # 2026-09-29 修復(debug-deep9): 改用滾動 ATR 序列 — 舊碼單一「末端 ATR」套全程,
    #   方向棘輪路徑整段失真(與 chandelier 的 T-1 fix 同族問題, 自相矛盾)。
    atr_series = _atr_series(h, l, c, p=n)
    atr = atr_series[-1] if atr_series else None
    if atr is None or atr <= 0:
        return [None] * len(h), ["-"] * len(h), "未知", None
    # 前視偏差修正: 用第一個有效 ATR 回填初始窗口, 而非 atr_series[-1](未來值)
    _first_valid_atr = next((x for x in atr_series if x is not None and x > 0), atr)
    # 初步帶
    upper = [hl2[i] + mult * (atr_series[i] if atr_series[i] is not None else _first_valid_atr) for i in range(len(h))]
    lower = [hl2[i] - mult * (atr_series[i] if atr_series[i] is not None else _first_valid_atr) for i in range(len(h))]
    fub = [None] * len(h)  # final upper/lower band
    flb = [None] * len(h)
    st = [None] * len(h)
    direction = ["-"] * len(h)
    for i in range(len(h)):
        if i == 0:
            fub[i] = upper[i]
            flb[i] = lower[i]
            st[i] = fub[i]
            direction[i] = "空頭"  # 初始假設
        else:
            # 棘輪: 帶只能貼近不能遠離
            fub[i] = upper[i] if (upper[i] < fub[i - 1] or c[i - 1] > fub[i - 1]) else fub[i - 1]
            flb[i] = lower[i] if (lower[i] > flb[i - 1] or c[i - 1] < flb[i - 1]) else flb[i - 1]
            # 翻轉判斷 (收盤穿越)
            if st[i - 1] == fub[i - 1]:  # 上ㄧ態是空頭(線在上方)
                direction[i] = "空頭" if c[i] <= fub[i] else "多頭"
            else:
                direction[i] = "多頭" if c[i] >= flb[i] else "空頭"
            st[i] = flb[i] if direction[i] == "多頭" else fub[i]
    return st, direction, direction[-1], st[-1]


def trailing_stop(highs, lows, closes, direction="long", atr_mult_long=3.0,
                  atr_mult_short=3.0, atr_p=14):
    """
    整合入口: 一次給出 Chandelier 追蹤止損 + SuperTrend 狀態 + ATR.
    direction: 'long'/'short'
    回傳 dict:
      chandelier / supertrend / supertrend_dir / atr / atr_pct / html_tip
    """
    atr = _atr(highs, lows, closes, p=atr_p)
    c_dir = "空頭" if direction == "short" else "多頭"
    # Chandelier: n 用 22, 多空 mult 分開
    _, ce, _ = chandelier(highs, lows, closes, n=22,
                          mult=atr_mult_long if direction == "long" else atr_mult_short,
                          direction=direction)
    # SuperTrend: 較輕靈, n=10
    _, _, st_dir, st_line = supertrend(highs, lows, closes, n=10, mult=3.0)

    tip = None
    if ce is not None and closes and closes[-1] is not None:
        if direction == "long":
            tip = "多頭追蹤止損位, 收盤跌破即出場"
        else:
            tip = "空頭追蹤止損位, 收盤站上即出場"
    return {
        "chandelier": ce,
        "supertrend": st_line,
        "supertrend_dir": st_dir,
        "atr": atr,
        "atr_pct": (atr / closes[-1] * 100) if atr and closes and closes[-1] else None,
        "direction": c_dir,
        "tip": tip,
    }


def breakeven_trailing_engine(entry_price, initial_stop, current_price,
                              favorable_extreme=None, direction="long",
                              r_mult=1.5, friction_pct=0.60, chandelier_stop=None,
                              atr=None):
    """
    自適應 4 階段保本與追蹤止損棘輪引擎 (4-Phase Adaptive Breakeven & Ratchet Engine).
    
    階段 0: 初始結構防守 (R < 1.0) - 嚴守初始技術止損
    階段 1: 單筆風險減半 (1.0 <= R < 1.5) - 止損推升至 Entry - 0.5*R (多) / Entry + 0.5*R (空)
    階段 2: 法定保本鎖定 (1.5 <= R < 2.0) - 鎖定 Entry * (1 +/- friction_pct)
    階段 3: 動態收斂吊燈棘輪 (R >= 2.0) - 隨浮盈擴大動態收縮 ATR 倍數: mult(R) = max(1.5, 3.0 - 0.3*(R-2.0))
    """
    if not entry_price or not initial_stop or entry_price == initial_stop:
        return {
            "effective_stop": initial_stop,
            "phase": 0,
            "is_breakeven_active": False,
            "is_chandelier_active": False,
            "r_value": 0.0,
            "max_r_multiple": 0.0,
            "state_label": "初始狀態"
        }

    r_val = abs(entry_price - initial_stop)
    effective_stop = initial_stop
    be_active = False
    ch_active = False
    phase = 0

    if direction == "long":
        be_price = entry_price * (1.0 + friction_pct / 100.0)
        max_favorable = max(entry_price, favorable_extreme or current_price)
        cur_r = (max_favorable - entry_price) / r_val if r_val > 0 else 0.0

        if cur_r >= 2.0:
            phase = 3
            be_active = True
            ch_active = True
            # 動態收縮 ATR 倍數
            dynamic_mult = max(1.5, 3.0 - 0.3 * (cur_r - 2.0))
            candidate_stop = be_price
            if atr and atr > 0:
                dyn_ch = max_favorable - dynamic_mult * atr
                candidate_stop = max(candidate_stop, dyn_ch)
            if chandelier_stop is not None and chandelier_stop > candidate_stop:
                candidate_stop = chandelier_stop
            effective_stop = max(effective_stop, candidate_stop)
            label = f"[階段3: 動態吊燈棘輪] 浮盈 {cur_r:.1f}R (ATR倍數收斂至 {dynamic_mult:.2f}x, 鎖定 {effective_stop:.2f})"
        elif cur_r >= r_mult:
            phase = 2
            be_active = True
            effective_stop = max(effective_stop, be_price)
            label = f"[階段2: 法定保本鎖定] 浮盈 {cur_r:.1f}R (保本位 {effective_stop:.2f})"
        elif cur_r >= 1.0:
            phase = 1
            risk_cut_stop = entry_price - 0.5 * r_val
            effective_stop = max(effective_stop, risk_cut_stop)
            label = f"[階段1: 單筆風險減半] 浮盈 {cur_r:.1f}R (止損上推至 {effective_stop:.2f}, 風險降至 0.5R)"
        else:
            phase = 0
            label = f"[階段0: 初始結構防守] 走勢 {cur_r:.1f}R (維持初始止損 {effective_stop:.2f})"
    else:
        be_price = entry_price * (1.0 - friction_pct / 100.0)
        min_favorable = min(entry_price, favorable_extreme or current_price)
        cur_r = (entry_price - min_favorable) / r_val if r_val > 0 else 0.0

        if cur_r >= 2.0:
            phase = 3
            be_active = True
            ch_active = True
            dynamic_mult = max(1.5, 3.0 - 0.3 * (cur_r - 2.0))
            candidate_stop = be_price
            if atr and atr > 0:
                dyn_ch = min_favorable + dynamic_mult * atr
                candidate_stop = min(candidate_stop, dyn_ch)
            if chandelier_stop is not None and chandelier_stop < candidate_stop:
                candidate_stop = chandelier_stop
            effective_stop = min(effective_stop, candidate_stop)
            label = f"[階段3: 動態吊燈棘輪] 浮盈 {cur_r:.1f}R (ATR倍數收斂至 {dynamic_mult:.2f}x, 鎖定 {effective_stop:.2f})"
        elif cur_r >= r_mult:
            phase = 2
            be_active = True
            effective_stop = min(effective_stop, be_price)
            label = f"[階段2: 法定保本鎖定] 浮盈 {cur_r:.1f}R (保本位 {effective_stop:.2f})"
        elif cur_r >= 1.0:
            phase = 1
            risk_cut_stop = entry_price + 0.5 * r_val
            effective_stop = min(effective_stop, risk_cut_stop)
            label = f"[階段1: 單筆風險減半] 浮盈 {cur_r:.1f}R (止損下壓至 {effective_stop:.2f}, 風險降至 0.5R)"
        else:
            phase = 0
            label = f"[階段0: 初始結構防守] 走勢 {cur_r:.1f}R (維持初始止損 {effective_stop:.2f})"

    return {
        "effective_stop": round(effective_stop, 4),
        "phase": phase,
        "is_breakeven_active": be_active,
        "is_chandelier_active": ch_active,
        "r_value": round(r_val, 4),
        "max_r_multiple": round(cur_r, 2),
        "state_label": label
    }


# ---------------------------------------------------------------- 自測
if __name__ == "__main__":
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import tw_technical as ta

    sym = sys.argv[1] if len(sys.argv) > 1 else "2330.TW"
    direction = sys.argv[2] if len(sys.argv) > 2 else "long"
    dates, o, h, l, c, v = ta.fetch_ohlcv(sym, "1y")
    # 同步清洗: 任一欄位為 None 時三者同步移除, 避免索引錯位
    _synced = [(hi, lo, cl) for hi, lo, cl in zip(h, l, c)
               if hi is not None and lo is not None and cl is not None]
    if not _synced:
        print(f"  {sym}: 清洗後無有效資料"); sys.exit(1)
    h, l, c = [list(col) for col in zip(*_synced)]
    r = trailing_stop(h, l, c, direction=direction)
    print(f"=== {sym} 追蹤止損 ({'做多' if direction=='long' else '做空'}) 現價 {c[-1]:.2f} ===")
    print(f"ATR={r['atr']:.2f} ({r['atr_pct']:.1f}% 現價) | Chandelier 追蹤位={r['chandelier']:.2f}")
    print(f"SuperTrend: {r['supertrend_dir']} (線 {r['supertrend']:.2f})")
    if direction == "long":
        if r['chandelier'] and c[-1] < r['chandelier']:
            print(f" 現價已跌破多頭追蹤位({r['chandelier']:.2f}) → 趨勢轉空, 做多追蹤位失效")
        else:
            dist = (c[-1] - r['chandelier']) / c[-1] * 100
            print(f"距離追蹤止損 {dist:.1f}% | {'[WARN] 接近追蹤位, 隨時可能出場' if dist < 3 else '尚有一段空間'}")
    else:
        if r['chandelier'] and c[-1] > r['chandelier']:
            print(f" 現價已站上空頭追蹤位({r['chandelier']:.2f}) → 趨勢轉多, 做空追蹤位失效")
        else:
            dist = (r['chandelier'] - c[-1]) / c[-1] * 100
            print(f"距離追蹤止損 {dist:.1f}% | {'[WARN] 接近追蹤位' if dist < 3 else '尚有一段空間'}")
    print(f"提示: {r['tip']}")

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / coin_streak_guard.py
「單幣連虧禁空」— 執行層微觀風控 (量化規範 2026-08-22, 方案B config化)
=====================================================================
動機: 組合層 streak_breaker 管「全做空」連虧; 這個管「單一幣種」連虧 —
同一幣做空連續虧損 N 筆後, 禁止該幣做空冷凍 T 天, 與組合層互補。

[WARN] 狀態: 純執行邏輯骨架, 參數全 config / TODO(待敏感性分析), 非最終數值。
    不碰 crypto_futures.py 凍結區, 不 auto-trade, 可獨立單元測試。

紀律(量化規範, 方案B):
- 連虧計數只以「已平倉結算」(SL/TP/時間止損) 為準, 持有中浮虧不計 → 防前視
- 參數(樣本窗/虧損閾值/冷凍天數)全部 config 化, 不寫死
- 狀態機需覆蓋: 0筆/1筆/等於閾值/超過閾值/冷凍期內再觸發/冷凍期後恢復

設計:
  for each symbol: 維護近 N 筆已結算做空結果
  若「窗口內已結算樣本 ≥ min_sample」且「虧損率 ≥ loss_ratio」→ 禁空該幣 N 天(從最後一筆結算起算)
  冷凍期內即使再出現虧損也不延長(除非重新計算後仍超閾值), 冷凍期過自動恢復
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json
from datetime import datetime, timedelta

# ─────────────────────────── 參數(全部 config / TODO, 非最終值) ─────────────
CFG = {
    "win_size":    10,   # TODO(待敏感性): 滾動樣本窗(近 N 筆已結算做空)
    "loss_ratio":  0.70, # TODO(待敏感性): 虧損率 ≥ 此值 → 觸發禁空 (70%)
    "min_sample":  5,    # TODO(待敏感性): 至少需 N 筆已結算樣本才判定 (避免薄樣本誤殺)
    "freeze_days": 7,    # TODO(待敏感性): 禁空冷凍天數
    "settled_reasons": ("SL", "TP", "時間止損"),  # 只認「已結算」, 持有中不計
}

# ─────────────────────────── 核心判定 ───────────────────────────
def is_settled(result):
    """判定一筆是否為「已結算」(計入連虧統計). result: dict{exit_reason,...} 或 str.
    [WARN] 持有中 / 時窗外 不計入 → 防前視."""
    if isinstance(result, dict):
        return result.get('exit_reason') in CFG['settled_reasons']
    return result in CFG['settled_reasons']

def _dir_is_short(d, default=False):
    """方向欄位正規化(2026-09-29 debug-deep7): 'SHORT'/-1 不再因大小寫/型別被當成做多 —
    舊碼空單損益正負顛倒會把虧損算成獲利(guard fail open)。"""
    if d is None:
        return default
    if isinstance(d, (int, float)):
        return float(d) < 0
    return str(d).strip().lower() in ('short', 's', '做空', '空')

def _loss_pct(result):
    """取一筆 is_settled 交易的 ret%。result 可為 dict{'ret':...} 或 dict{'exit_price','entry_price','direction'} 或 純數值."""
    if isinstance(result, dict):
        if 'ret' in result:
            return float(result['ret'])
        ep = result.get('entry_price'); xp = result.get('exit_price')
        if ep and xp:
            # 做空: 價格跌才賺 → (ep - xp)/ep; 做多: (xp - ep)/ep
            if _dir_is_short(result.get('direction'), default=False):
                return (float(ep) - float(xp)) / float(ep) * 100.0
            return (float(xp) - float(ep)) / float(ep) * 100.0
        return 0.0
    return float(result)

def _is_short(result):
    """方向判定(2026-09-29 修復 debug-deep7): 本模組規格是「已結算『做空』連虧」—
    舊碼多空混計: 多單虧損會誤觸禁空、空單連虧被多單獲利稀釋(双向皆錯)。
    dict 有 direction 欄位時正規化比對; 缺欄位的舊式紀錄(純字串/只帶 exit_reason)
    沿用規格預設視為 short。"""
    if isinstance(result, dict):
        return _dir_is_short(result.get('direction'), default=True)
    return True

def evaluate_symbol_history(results, asof=None):
    """對單一幣種的近 N 筆「已結算做空」歷史做判定.
    results: list[dict 或 str], 依時間序(最新在後), 只取 is_settled 者計入.
    asof: datetime, 判定當下時間(預設 now)。冷凍期從「最後一筆結算時間」起算。
    回傳 dict{in_freeze, frozen_until, triggered_loss_pct, recent_n, freeze_reason}"""
    now = asof or datetime.now()
    # 只保留已結算(防前視); 2026-09-29: 並限定做空方向(見 _is_short)
    settled = []
    for r in results:
        if is_settled(r) and _is_short(r):
            settled.append(r)
    recent = settled[-CFG['win_size']:]
    n = len(recent)
    if n < CFG['min_sample']:
        return {"in_freeze": False, "frozen_until": None,
                "triggered_loss_pct": None, "recent_n": n,
                "freeze_reason": f"樣本不足({n}<{CFG['min_sample']}), 不判定"}
    # 2026-10-09 deep-audit M4a: 保本單(ret==0, 扣費後剛好打平)不計為虧損 → 用 <0 而非 <=0
    losses = [1 for r in recent if _loss_pct(r) < 0]
    loss_pct = sum(losses) / n
    if loss_pct >= CFG['loss_ratio']:
        # 冷凍期: 從最後一筆結算時間 + freeze_days
        last_ts = None
        # 從最新一筆的結算時間(若 dict 有 exit_time/ts)
        for r in reversed(settled):
            if isinstance(r, dict) and (r.get('exit_time') or r.get('ts')):
                last_ts = r.get('exit_time') or r.get('ts')
                break
        if last_ts is None:
            # 無時間戳 → 以 now 為起算(保守)
            base = now
        else:
            # 2026-10-09 deep-audit M4b: exit_time 可能是 epoch 秒/毫秒(int/float), fromisoformat
            #   解析必失敗 → 舊碼 except 用 now 重算 7 天, 使標的從「每次評估」滾動無限期鎖死。
            #   支援 datetime / ISO 字串 / epoch 秒·毫秒; 三者皆敗才退回 now。
            base = None
            if isinstance(last_ts, datetime):
                base = last_ts
            else:
                try:
                    base = datetime.fromisoformat(str(last_ts).replace(' ', 'T'))
                except Exception:
                    try:
                        _ts = float(last_ts)
                        if _ts > 1e12:      # 毫秒 epoch
                            _ts /= 1000.0
                        base = datetime.fromtimestamp(_ts)
                    except Exception:
                        base = None
            if base is None:
                base = now
        frozen_until = base + timedelta(days=CFG['freeze_days'])
        return {"in_freeze": now < frozen_until, "frozen_until": frozen_until,
                "triggered_loss_pct": round(loss_pct, 3), "recent_n": n,
                "freeze_reason": f"近{n}筆做空虧損率{loss_pct:.0%} ≥ {CFG['loss_ratio']:.0%}, 禁空{CFG['freeze_days']}天(至{frozen_until.strftime('%Y-%m-%d %H:%M')})"}
    return {"in_freeze": False, "frozen_until": None,
            "triggered_loss_pct": round(loss_pct, 3), "recent_n": n,
            "freeze_reason": f"虧損率{loss_pct:.0%} < {CFG['loss_ratio']:.0%}, 正常"}

def evaluate_all(symbol_history_map, asof=None):
    """對多幣種 map {symbol: results} 一次判定. 回傳 {symbol: 判定 dict}."""
    return {sym: evaluate_symbol_history(hist, asof) for sym, hist in symbol_history_map.items()}

# ─────────────────────────── 單元測試 ───────────────────────────
def _test():
    import tempfile, traceback
    ok = 0; fail = 0
    def check(name, cond):
        nonlocal ok, fail
        if cond: ok += 1; print(f"  [OK] {name}")
        else: fail += 1; print(f"  [FAIL] {name}")

    def r(pct, reason="SL", exit_time=None):
        return {"entry_price": 100, "exit_price": 100 * (1 - pct/100 if pct<0 else 1 - pct/100),
                "direction": "short", "ret": pct, "exit_reason": reason,
                "exit_time": exit_time or "2026-08-22 10:00"}

    print("單幣連虧禁空 單元測試 (方案B config化):")
    # 1. 0筆 → 樣本不足
    check("0筆 → 不判定", evaluate_symbol_history([])['recent_n'] == 0 and not evaluate_symbol_history([])['in_freeze'])
    # 2. 1筆 < min_sample → 不判定
    check("1筆(<5) → 樣本不足", not evaluate_symbol_history([r(-5)])['in_freeze'])
    # 3. 恰好 5 筆全虧 → 觸發禁空 (loss_ratio 0.7, 5/5=1.0)
    hist5 = [r(-2), r(-3), r(-1), r(-4), r(-5)]
    e5 = evaluate_symbol_history(hist5)
    check("5筆全虧 → 觸發禁空", e5['in_freeze'] and e5['triggered_loss_pct'] == 1.0)
    # 4. 5 筆中 4 虧(0.8≥0.7) → 觸發
    e4 = evaluate_symbol_history([r(-2), r(-3), r(-1), r(+4), r(-5)])
    check("5筆4虧(0.8) → 觸發", e4['in_freeze'] and e4['triggered_loss_pct'] >= 0.7)
    # 5. 5 筆中 3 虧(0.6<0.7) → 不觸發
    e3 = evaluate_symbol_history([r(-2), r(+3), r(-1), r(+4), r(-5)])
    check("5筆3虧(0.6) → 不觸發", not e3['in_freeze'] and e3['triggered_loss_pct'] < 0.7)
    # 6. 剛好等於閾值(0.7) → 觸發
    e_eq = evaluate_symbol_history([r(-2), r(-3), r(-1), r(+4), r(-5)] + [r(-6), r(+1)])
    # 7筆4虧=0.571... 用剛好0.7: 10筆7虧
    hist_eq = [r(-2), r(-3), r(-1), r(-4), r(-5), r(-6), r(-7), r(+8), r(+9), r(+10)]
    # 7虧/10=0.7 → 觸發
    e_eq = evaluate_symbol_history(hist_eq)
    check("10筆7虧(0.7=閾值) → 觸發", e_eq['in_freeze'] and e_eq['triggered_loss_pct'] >= 0.7)
    # 7. 超過閾值(10筆8虧=0.8) → 觸發
    e_over = evaluate_symbol_history([r(-i) for i in range(1,9)] + [r(+9), r(+10)])
    check("10筆8虧(0.8) → 觸發", e_over['in_freeze'])
    # 8. 持有中不計入: 全部持有中 → 樣本不足不觸發
    e_hold = evaluate_symbol_history([r(-5, reason="持有中"), r(-5, reason="持有中")])
    check("全持有中 → 不計入, 樣本不足", not e_hold['in_freeze'] and e_hold['recent_n'] == 0)
    # 9. 冷凍期內再觸發: asof 在 frozen_until 之前 → 仍 in_freeze
    import datetime as dt
    asof_in = dt.datetime(2026, 8, 22, 18)  # 最後一筆結算 10:00 + 7天 = 8/29 10:00
    e_frz = evaluate_symbol_history(hist5, asof=asof_in)
    check("冷凍期內(asof<8/29) → 仍禁空", e_frz['in_freeze'])
    # 10. 冷凍期後恢復: asof 在 frozen_until 之後 → 恢復
    asof_out = dt.datetime(2026, 9, 5, 12)  # 8/29 10:00 之後
    e_rec = evaluate_symbol_history([r(-2), r(-3), r(-1), r(-4), r(-5)], asof=asof_out)
    check("冷凍期後(asof 8/29後) → 恢復", not e_rec['in_freeze'] and e_rec['frozen_until'] is not None)
    # 11. 冷凍期後, 用新樣本(recent 仍超閾值) → 重新判定再禁(冷凍過仍算 loss)
    e_re2 = evaluate_symbol_history([r(-1, exit_time="2026-09-01 10:00"), r(-2, exit_time="2026-09-02 10:00"),
                                     r(-3, exit_time="2026-09-03 10:00"), r(-4, exit_time="2026-09-04 10:00"),
                                     r(-5, exit_time="2026-09-05 10:00")], asof=dt.datetime(2026, 9, 6, 12))
    check("冷凍後新連虧 → 重新禁空(至9/12)", e_re2['in_freeze'])
    # 12. 滑動窗口: 只計最近 win_size(10)筆; 10筆9虧1盈 → 觸發禁空
    # 最後一筆結算 = 8/10, 冷凍期 = 8/10+7天 = 8/17到期
    # asof=8/15(在凍結期內) → 應 in_freeze=True
    hist_win = [r(+30, exit_time="2026-08-01 10:00")] + [r(-i, exit_time=f"2026-08-{2+j:02d} 10:00") for j, i in enumerate(range(1, 10))]
    e_win = evaluate_symbol_history(hist_win, asof=dt.datetime(2026, 8, 15, 12))
    check("滑動窗口(10筆9虧, asof在凍結期內) → 觸發禁空", e_win['in_freeze'] and e_win['triggered_loss_pct'] == 0.9)
    # 12b. 冷凍期後(asof>8/17) → 恢復
    e_win2 = evaluate_symbol_history(hist_win, asof=dt.datetime(2026, 8, 25, 12))
    check("同窗口 冷凍期後(asof 8/25) → 恢復", not e_win2['in_freeze'])

    print(f"\n結果: {ok} 通過 / {fail} 失敗")
    return fail == 0

if __name__ == "__main__":
    import sys
    _test()

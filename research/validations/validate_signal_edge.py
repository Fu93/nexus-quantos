#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / validate_signal_edge.py
「進場前驗證閘門」- 把 strategy-validate-then-deploy skill 的防偽紅旗 + 確認閘門程式化。

設計(2026-08-18, 量化規範體系, 整合報告#03):
  - 層1 規則層(rule): 新規則/信號族上線前, 過 WFO 樣本外驗證 edge (Phase 2 再做)
  - 層2 信號前結構確認(signal): 每個候選進榜前, 檢查 過期/假成交/結構RR/觸發機率
  - 層3 事後前向驗證(post-hoc): 現有 forward_validate/signal_log(保留原樣)

本檔實作「層2」, 只讀不寫、不改任何算價/進場邏輯。
閘門失敗 → 預設放行原行為 + 標示(不硬性停機), 避免拖垮主流程。
被 crypto_futures.py / pipeline.py 共用, 延遲 import 避免循環相依。
回傳 dict:
  {"pass": bool, "level": "green|yellow|red",
   "checks": {...逐項結果...},
   "block_reason": str(red 時說明),
   "evidence": str(證據摘要)}
"""
import os, sys, statistics

def _trig_prob(price, entry_low, entry_high, h60, l60):
    """觸發機率(v2實證版, 對齊 crypto_futures.trig_prob 語義, 避免循環相依才內建)。
    依「現價距進場區距離」查實證 24h 觸及率(見 research/trig_prob_rework_research_20260827.md)。
    回傳 0~100 或 None。"""
    try:
        if not entry_low or not entry_high:
            return None
        if price < entry_low:  # 進場區在上方(做空等反彈)
            dist = (entry_low - price) / price * 100
        elif price > entry_high:  # 進場區在下方(做多等回檔)
            dist = (price - entry_high) / price * 100
        else:
            return 100  # 現價已在進場區內
        # 分段線性查表(與 crypto_futures._TRIG_PROB_EMPIRICAL 一致)
        tbl = [(1.5, 70.0), (3.0, 33.0), (6.0, 13.0), (10.0, 2.0), (float('inf'), 1.0)]
        prev_p = 72.0; prev_d = 0.0
        for max_d, p in tbl:
            if dist <= max_d:
                if max_d == float('inf'):
                    return max(prev_p * (1 - min(dist / 10.0, 2.0)), 1.0)
                t = (dist - prev_d) / (max_d - prev_d)
                return prev_p * (1 - t) + p * t
            prev_d, prev_p = max_d, p
        return 1.0
    except Exception:
        return None


def validate_signal_edge(candidate, stage='signal', market='crypto',
                         min_rr=1.5, low_trigger=30, now_price=None,
                         h60=None, l60=None):
    """
    統一閘門入口(層2 進場前確認)。
    candidate: dict, 需含 (依 market 不同)：
        - crypto: {price, zone_invalid, zz/sz? 或 zone, entry_low, entry_high, rr}
        - twse:   {price, entry_range, risk_reward, ...}
    若缺少必要欄位 → 標「未提供」而非硬擋(防幻覺), level 回 yellow。
    回傳 {"pass","level","checks","block_reason","evidence"}。
    """
    checks = {}
    reasons = []
    level = "green"
    p = candidate.get('price') if now_price is None else now_price
    if p is None:
        p = candidate.get('price')
    entry_low = candidate.get('entry_low') or (candidate.get('zone') or {}).get('entry_low')
    entry_high = candidate.get('entry_high') or (candidate.get('zone') or {}).get('entry_high')
    rr = candidate.get('rr')
    if rr is None:
        z = candidate.get('zone') or {}
        rr = z.get('rr') if isinstance(z, dict) else None
    trig = candidate.get('trig_prob')

    # ── 檢查1: 進場區過窄(滑點風險) ──
    zi = candidate.get('zone_invalid')
    if zi:
        checks['narrow_zone'] = "fail"
        reasons.append("進場區過窄/退化(滑點風險)")
        level = "red"
    else:
        # 動態判寬度(>0.5%現價才合格)
        if p and entry_low and entry_high:
            width = (entry_high - entry_low)
            if width <= 0 or width < p * 0.005:
                checks['narrow_zone'] = "warn"
                reasons.append("進場區偏窄(<0.5%現價)")
                if level == "green": level = "yellow"

    # ── 檢查2: 假成交(觸發機率過低) ──
    if trig is None and (entry_low or entry_high) and p:
        trig = _trig_prob(p, entry_low, entry_high, h60, l60)
    if trig is not None:
        checks['trigger'] = f"{trig:.0f}%"
        if trig < low_trigger:
            checks['trigger_status'] = "warn"
            reasons.append(f"觸發機率低({trig:.0f}%<{low_trigger}%)")
            if level == "green": level = "yellow"
        elif trig == 0:
            checks['trigger_status'] = "fail"
            reasons.append("假成交: 進場區不可達(觸發機率0)")
            level = "red"
        else:
            checks['trigger_status'] = "ok"
    else:
        checks['trigger'] = "未提供"
        reasons.append("觸發機率未提供→人工確認")

    # ── 檢查3: 結構盈虧比(RR)閘門 ──
    if rr is not None:
        checks['rr'] = f"{rr:.2f}"
        if rr < min_rr:
            checks['rr_status'] = "fail"
            reasons.append(f"結構RR {rr:.2f} < min_rr {min_rr}")
            level = "red"
        else:
            checks['rr_status'] = "ok"
    else:
        checks['rr_status'] = "未提供"
        reasons.append("RR未提供→人工確認")

    # ── 檢查4: 過期訊號(現價 vs 進場區, 距離過遠) ──
    if p and entry_high and entry_low:
        if p < entry_low:
            gap = (entry_low - p) / p * 100
        elif p > entry_high:
            gap = (p - entry_high) / p * 100
        else:
            gap = 0
        checks['gap_pct'] = f"{gap:.1f}%"
        if gap > 10:
            checks['stale'] = "warn"
            reasons.append(f"距進場區{gap:.1f}%(過遠, 恐等不到→留意)")
            if level == "green": level = "yellow"
        else:
            checks['stale'] = "ok"
    else:
        checks['stale'] = "未提供"

    # ── 判定 ──
    if level == "red":
        _pass = False
    elif level == "yellow":
        _pass = True  # downgrade 成提示, 不硬擋(報告風險對策: 預設 downgrade + 用戶可選語調)
    else:
        _pass = True
    evidence = " | ".join(reasons) if reasons else "閘門全數通過(green)"
    return {"pass": _pass, "level": level, "checks": checks,
            "block_reason": "; ".join(reasons) if level == "red" else "",
            "evidence": evidence}


def validate_rule_edge(symbols, cost=0.001, is_len=1800, oos_len=450, verbose=False):
    """
    層1 規則層閘門：新規則/信號族上線前, 用 WFO 前推樣本外驗證 edge。
    （整合報告#03 Phase2; 對應 skill Step3 WFO + 判定閘門）
    對每個 symbol 跑 wfo_validate.wfo, 匯總 OOS t/PF/E。
    判定: [多]t>=2 & E>0 & PF>1.3 可上線 | [中立] t>1 觀察 | [空] 汰除。
    回傳 {"level", "t", "pf", "mean_R", "n", "per_symbol", "evidence"}。
    WFO 結論永遠是參考(非硬擋): 退化→標示, 不硬性停機(報告風險對策)。
    """
    import os, sys
    from concurrent.futures import ThreadPoolExecutor
    pwd = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.path.insert(0, pwd)
    try:
        import wfo_validate as wv
    except Exception as e:
        return {"level": "unknown", "evidence": f"WFO 模組載入失敗: {e}", "per_symbol": {}}
    per = {}
    def _run(sym):
        try:
            res = wv.wfo(*wv.get_4h(sym), cost=cost, is_len=is_len, oos_len=oos_len)
            return sym, res
        except Exception as e:
            return sym, {"error": str(e)}
    try:
        with ThreadPoolExecutor(max_workers=min(4, len(symbols) or 1)) as ex:
            for sym, res in ex.map(_run, symbols):
                per[sym] = res
    except Exception:
        for sym in symbols:
            sym_, res = _run(sym); per[sym_] = res
    # 匯總 (只取有有效數據的)
    valid = [r for r in per.values() if isinstance(r, dict) and r.get('n')]
    if not valid:
        return {"level": "unknown", "t": None, "pf": None, "mean_R": None,
                "n": 0, "per_symbol": per, "evidence": "樣本不足, 無法判定 edge"}
    t_vals = [r['t'] for r in valid if r.get('t') is not None]
    pf_vals = [r['pf'] for r in valid if r.get('pf') is not None]
    mean_Rs = [r['mean_R'] for r in valid if r.get('mean_R') is not None]
    n_total = sum(r['n'] for r in valid)
    med_t = statistics.median(t_vals) if t_vals else None
    avg_pf = sum(pf_vals)/len(pf_vals) if pf_vals else None
    avg_R = sum(mean_Rs)/len(mean_Rs) if mean_Rs else None
    if med_t is None or avg_pf is None:
        level = "unknown"
    elif med_t >= 2 and avg_R > 0 and (avg_pf or 0) > 1.3:
        level = "green"
    elif med_t > 1:
        level = "yellow"
    else:
        level = "red"
    evid = (f"WFO前推 OOS: 中位t={med_t} 平均PF={avg_pf} 平均R={avg_R} 總樣本{n_total} → {level}"
            if med_t is not None else "WFO 樣本不足(unknown)")
    return {"level": level, "t": med_t, "pf": avg_pf, "mean_R": avg_R,
            "n": n_total, "per_symbol": per, "evidence": evid}


def filter_for_top(results, market='crypto', min_rr=1.5, low_trigger=30, verbose=False):
    """
    (便捷) 對整批 results 跑閘門, 回傳 {kept: [...], blocked: [...], notes: {...}}。
    kept = pass 或 yellow(提示不硬擋); blocked = red(不進主榜)。
    """
    kept, blocked = [], []
    notes = {}
    for r in results:
        if r.get('hard_excl'):
            blocked.append(r); continue
        g = validate_signal_edge(r, stage='signal', market=market, min_rr=min_rr)
        r['edge_gate'] = g
        if g['level'] == 'red':
            blocked.append(r)
        else:
            kept.append(r)
        if verbose and g['level'] != 'green':
            notes[r.get('symbol', '?')] = g['evidence']
    return {"kept": kept, "blocked": blocked, "notes": notes}


if __name__ == "__main__":
    # 自測
    demo = {"price": 100, "entry_low": 96, "entry_high": 98, "rr": 2.0,
            "zone_invalid": False, "trig_prob": 65}
    g = validate_signal_edge(demo, h60=110, l60=90)
    print("demo green:", g['level'], g['evidence'])
    bad = {"price": 100, "entry_low": 96, "entry_high": 98, "rr": 1.0,
           "zone_invalid": True, "trig_prob": 0}
    g2 = validate_signal_edge(bad, h60=110, l60=90)
    print("demo red:", g2['level'], g2['block_reason'])

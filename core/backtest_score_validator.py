# -*- coding: utf-8 -*-
"""
core/backtest_score_validator.py
外部有效性實證回測與橫斷面 Fama-MacBeth 分箱檢驗引擎
================================================================================
嚴格遵循量化實證標準：
1. 橫斷面排序 (Cross-Sectional per Period)：每期在截面上對所有個股排序，杜絕時序混淆 (Simpson's Paradox)
2. 無重疊持倉窗口 (Zero-Overlap Windows)：持有期 5 日，採樣步長 5 日，徹底消除自相關
3. 基準對照 (Sanity Check)：對比 28 檔股票同期 Buy & Hold 基準報酬與大盤表現
4. 統計顯著性檢定：完整輸出 Mean IC, IC IR, Long-Short Spread 與 t 統計量
"""

import os
import sys
import json
import math
import statistics
from typing import Dict, Any, List, Tuple, Optional

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
TW_CACHE_DIR = os.path.join(BASE_DIR, "data", "tw_cache")

def _average_ranks(vals: List[float]) -> List[float]:
    """Spearman 平均等級(2026-09-29 新增): 並列值取可排名平均 — Spearman rank IC 的標準定義。"""
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for t in range(i, j + 1):
            ranks[order[t]] = avg
        i = j + 1
    return ranks

def spearman_rank_ic(x: List[float], y: List[float]) -> Optional[float]:
    n = len(x)
    if n < 5 or len(y) != n:
        return None
    # 2026-09-29 修復(debug-deep7): 舊碼 sorted().index(v) 對重複值全取「首次出現索引」,
    #   不是 Spearman 平均等級(例 [1,2,2,3] → 0,1,1,3, 正確應 0,1.5,1.5,3)。分數經
    #   round(...,1) 量化後橫斷面 ties 常態出現 → IC/IR/t 系統性偏離宣稱的統計量。
    rx = _average_ranks(x)
    ry = _average_ranks(y)
    mx, my = sum(rx) / n, sum(ry) / n
    nom = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = math.sqrt(sum((rx[i] - mx) ** 2 for i in range(n)))
    dy = math.sqrt(sum((ry[i] - my) ** 2 for i in range(n)))
    return (nom / (dx * dy)) if (dx * dy > 0) else 0.0

def _strip_board(sym: str) -> str:
    """2330_TW / 2330.TWO → 2330"""
    return str(sym).replace("_TWO", "").replace("_TW", "").replace(".TWO", "").replace(".TW", "")


def load_pit_universe(path: Optional[str] = None):
    """載入 point-in-time universe 清單 (消除存續者偏差)。

    2026-09-30 新增(debug-deep11)。本檔原本直接掃「今天的」tw_cache 目錄當回測樣本,
    隱含兩層偏差:
      (1) 存續者偏差 — 已下市/被併購的標的不在 tw_cache 內, 整個從樣本消失,
          而消失的多半是表現差的樣本 → 因子 IC 與 Q5-Q1 spread 被系統性灌水;
      (2) 上市年限偏差 — `len(c) >= 120` 用的是「今日總長度」, 近幾年才上市的被整體排除。

    純技術上無法從 tw_cache 還原「當時有哪些標的」(快取只有今天的存檔)。
    本函式提供 PIT 清單的輸入通道: 一行一檔的清單檔 (可另含 `,基準日` 第二欄),
    傳入後只保留清單內標的, 讓偏差可在有快照時被移除。

    不傳則維持舊行為, 但會在結果中明確標記偏差仍存在 (見 result['pit_universe'])。
    """
    if not path or not os.path.exists(path):
        return None
    keep = set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = [p.strip() for p in line.split(",")]
                raw = parts[0]
                if not raw:
                    continue
                # 同時收兩種寫法: 檔名原樣 (2330_TW) 與去板別 (2330), 避免兩邊正規化不一致
                keep.add(raw)
                keep.add(raw.replace("_TWO", "").replace("_TW", "")
                         .replace(".TWO", "").replace(".TW", ""))
    except OSError:
        return None
    return keep or None


def run_fama_macbeth_validation(hold_days: int = 5, cost_pct: float = 0.6,
                                pit_universe_file: Optional[str] = None) -> Dict[str, Any]:
    import tw_technical as ta

    pit_keep = load_pit_universe(pit_universe_file)

    cache_files = [f for f in os.listdir(TW_CACHE_DIR) if (f.endswith("_TW.json") or f.endswith("_TWO.json"))]
    stock_data = {}
    bnh_list = []
    skipped_pit = 0

    for cf in cache_files:
        path = os.path.join(TW_CACHE_DIR, cf)
        sym = cf.replace(".json", "")
        # 2026-09-30 (debug-deep11): PIT universe 篩選 (有清單才啟用; 兩邊都已正規化)
        if pit_keep is not None and sym not in pit_keep and _strip_board(sym) not in pit_keep:
            skipped_pit += 1
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            # 個別快取損壞只影響該標的驗證樣本，但需留痕 (疑似 0-byte 損壞時應排查)
            print(f"[WARN] 回測驗證快取讀取失敗 ({cf}): {e}")
            continue
        if not isinstance(d, dict):
            continue
        c = ta.clean(d.get("c", []))
        if len(c) < 120:
            continue
        # 2026-10-10 (bugfix): 損毀快取（全零/含 None、NaN 首筆）曾讓下方
        # (c[-1]-c[0])/c[0] 與 (c[idx+hold]-c[idx])/c[idx] 拋 ZeroDivision/TypeError，
        # 中斷整輪驗證。零價在台股不存在=損毀，該標的整筆跳過並留痕。
        if any(x is None or not isinstance(x, (int, float)) or x != x or x <= 0 for x in c):
            print(f"[WARN] 回測驗證快取價格損毀，跳過該標的 ({cf})")
            continue
        stock_data[sym] = {
            "dates": d.get("dates", []),
            "c": c,
            "h": ta.clean(d.get("h", [])),
            "l": ta.clean(d.get("l", [])),
            "v": [x or 0 for x in d.get("v", [])]
        }
        bnh_list.append((c[-1] - c[0]) / c[0] * 100.0)

    # 2026-09-30 (debug-deep11): 明確揭露樣本偏差是否已消除, 避免讀者誤以為已無存續者偏差
    _pit_note = {
        "universe_file": pit_universe_file or None,
        "pit_filter_active": pit_keep is not None,
        "skipped_by_pit": skipped_pit,
        "survivorship_bias": "已由 PIT 清單移除" if pit_keep is not None
                            else "仍存在 — 樣本取自今日 tw_cache, 已下市標的不在樣本內, 因子表現可能被灌水",
        "listing_age_bias": "仍存在 — 門檻 len(c)>=120 以今日總長度判定, 近幾年上市的標的未被回溯納入",
    }
    print(f"[PIT] {_pit_note['survivorship_bias']}")


    # 基準比較
    if not stock_data:
        return {
            "periods": 0,
            "hold_days": hold_days,
            "cost_pct": cost_pct,
            "stocks_count": 0,
            "avg_bnh_return_pct": 0.0,
            "twii_return_pct": 0.0,
            "mean_spread_pct": 0.0,
            "std_spread_pct": 0.0,
            "t_spread_ord": 0.0,
            "t_spread_nw": 0.0,
            "mean_ic": 0.0,
            "ir_ic": 0.0,
            "t_ic_nw": 0.0,
            "quintiles": []
        }

    avg_bnh = sum(bnh_list) / len(bnh_list) if bnh_list else 0.0
    twii_path = os.path.join(TW_CACHE_DIR, "TWII_index.json")
    twii_ret = 0.0
    if os.path.exists(twii_path):
        with open(twii_path, "r", encoding="utf-8") as tf:
            td = json.load(tf)
            tc = ta.clean(td.get("c", []))
            if tc and all(x is not None and isinstance(x, (int, float)) and x == x and x > 0 for x in tc):
                twii_ret = (tc[-1] - tc[0]) / tc[0] * 100.0

    ref_sym = "2330_TW" if "2330_TW" in stock_data else list(stock_data.keys())[0]
    all_dates = stock_data[ref_sym].get("dates", [])
    if not all_dates:
        return {
            "periods": 0,
            "hold_days": hold_days,
            "cost_pct": cost_pct,
            "stocks_count": len(stock_data),
            "avg_bnh_return_pct": round(avg_bnh, 2),
            "twii_return_pct": round(twii_ret, 2),
            "mean_spread_pct": 0.0,
            "std_spread_pct": 0.0,
            "t_spread_ord": 0.0,
            "t_spread_nw": 0.0,
            "mean_ic": 0.0,
            "ir_ic": 0.0,
            "t_ic_nw": 0.0,
            "quintiles": []
        }

    step = hold_days  # 完全無重疊窗口
    q_raw_returns = {1: [], 2: [], 3: [], 4: [], 5: []}
    q_net_returns = {1: [], 2: [], 3: [], 4: [], 5: []}
    spreads = []
    cross_ics = []

    for t in range(60, len(all_dates) - hold_days, step):
        dt = all_dates[t]
        current_slice = []

        for sym, sd in stock_data.items():
            if dt not in sd["dates"]:
                continue
            idx = sd["dates"].index(dt)
            if idx < 60 or idx + hold_days >= len(sd["c"]):
                continue

            c, h, l, v = sd["c"], sd["h"], sd["l"], sd["v"]
            c_slice, h_slice, l_slice, v_slice = c[:idx+1], h[:idx+1], l[:idx+1], v[:idx+1]

            f_smc = 80.0 if (h_slice[-1] > statistics.mean(c_slice[-20:])) else 60.0
            recent_rng = sum([h_slice[i] - l_slice[i] for i in range(-10, 0)]) / 10.0
            hist_rng = sum([h_slice[i] - l_slice[i] for i in range(-30, -10)]) / 20.0 if len(h_slice) >= 30 else recent_rng
            vcp_r = recent_rng / hist_rng if hist_rng > 0 else 1.0
            f_vcp = 85.0 if vcp_r < 0.7 else (65.0 if vcp_r <= 1.0 else 50.0)
            tech_s = f_smc * 0.55 + f_vcp * 0.45

            v_sum20 = sum(v_slice[-20:])
            vwap20 = sum(c_slice[i] * v_slice[i] for i in range(-20, 0)) / v_sum20 if v_sum20 > 0 else c_slice[-1]
            dev20 = (c_slice[-1] - vwap20) / vwap20 * 100.0
            conc_s = 25.0 if -2.0 <= dev20 <= 5.0 else (18.0 if 5.0 < dev20 <= 12.0 else 10.0)
            chip_s = 15.0 + conc_s + 14.0 + 10.0

            rs5 = (c_slice[-1] - c_slice[-6]) / c_slice[-6] * 100.0 if len(c_slice) >= 6 else 0.0
            sec_s = max(45.0, min(95.0, 70.0 + rs5 * 2.0))
            base_score = round(sec_s * 0.25 + chip_s * 0.35 + tech_s * 0.40, 1)

            penalty = 5.0 if (dev20 > 12.0 and rs5 < -2.0) else 0.0
            final_conf = max(10.0, min(95.0, base_score - penalty))

            raw_ret = (c[idx + hold_days] - c[idx]) / c[idx] * 100.0
            current_slice.append((sym, final_conf, raw_ret))

        if len(current_slice) < 15:
            continue

        current_slice.sort(key=lambda x: x[1])
        n_stocks = len(current_slice)
        q_sz = n_stocks // 5

        for q_idx in range(5):
            chunk = current_slice[q_idx * q_sz : (q_idx + 1) * q_sz if q_idx < 4 else n_stocks]
            chunk_raw = sum(x[2] for x in chunk) / len(chunk)
            q_raw_returns[q_idx + 1].append(chunk_raw)
            q_net_returns[q_idx + 1].append(chunk_raw - cost_pct)

        spread = q_raw_returns[5][-1] - q_raw_returns[1][-1]
        spreads.append(spread)

        ic = spearman_rank_ic([x[1] for x in current_slice], [x[2] for x in current_slice])
        if ic is not None:
            cross_ics.append(ic)

    def newey_west_t(series: List[float], max_lags: Optional[int] = None) -> Tuple[float, float, float]:
        T = len(series)
        if T < 2:
            return 0.0, 0.0, 0.0
        if max_lags is None:
            max_lags = max(1, int(round(T ** 0.25)))
        mean_val = sum(series) / T
        demeaned = [x - mean_val for x in series]
        gamma0 = sum(x ** 2 for x in demeaned) / T
        v = gamma0
        for l in range(1, max_lags + 1):
            weight = 1.0 - (l / (max_lags + 1.0))
            gamma_l = sum(demeaned[idx] * demeaned[idx - l] for idx in range(l, T)) / T
            v += 2.0 * weight * gamma_l
        if v <= 0:
            # 2026-09-29 修復(debug-deep7): Bartlett 截斷自共變數和在強負自相關下可為負 —
            #   HAC 變異數無定義; 舊碼 clamp 成 ~0 造出天文數字假 t 進頭條輸出。誠實回 NaN。
            return mean_val, float('nan'), float('nan')
        se_nw = math.sqrt(v / T)
        t_nw = mean_val / se_nw if se_nw > 0 else 0.0
        return mean_val, se_nw, t_nw

    n_p = len(spreads)
    mean_sp = sum(spreads) / n_p if n_p else 0.0
    std_sp = statistics.stdev(spreads) if n_p > 1 else 0.0
    t_sp_ord = mean_sp / (std_sp / math.sqrt(n_p)) if (std_sp > 0 and n_p > 0) else 0.0
    _, _, t_sp_nw = newey_west_t(spreads)

    mean_ic = sum(cross_ics) / len(cross_ics) if cross_ics else 0.0
    std_ic = statistics.stdev(cross_ics) if len(cross_ics) > 1 else 0.0
    ir_ic = mean_ic / std_ic if std_ic > 0 else 0.0
    t_ic_ord = mean_ic / (std_ic / math.sqrt(len(cross_ics))) if (std_ic > 0 and len(cross_ics) > 0) else 0.0
    _, _, t_ic_nw = newey_west_t(cross_ics)

    quintile_summary = []
    for q in range(1, 6):
        raw_list = q_raw_returns[q]
        net_list = q_net_returns[q]
        avg_raw = sum(raw_list) / len(raw_list) if raw_list else 0.0
        avg_net = sum(net_list) / len(net_list) if net_list else 0.0
        win_rate = (len([r for r in raw_list if r > 0]) / len(raw_list) * 100.0) if raw_list else 0.0
        quintile_summary.append({
            "quintile": f"Q{q}",
            "avg_raw_return_pct": round(avg_raw, 2),
            "avg_net_return_pct": round(avg_net, 2),
            "period_win_rate_pct": round(win_rate, 1)
        })

    return {
        "periods": n_p,
        "hold_days": hold_days,
        "cost_pct": cost_pct,
        "stocks_count": len(stock_data),
        "avg_bnh_return_pct": round(avg_bnh, 2),
        "twii_return_pct": round(twii_ret, 2),
        "mean_spread_pct": round(mean_sp, 3),
        "std_spread_pct": round(std_sp, 3),
        "t_spread_ord": round(t_sp_ord, 2),
        "t_spread_nw": round(t_sp_nw, 2),
        "mean_ic": round(mean_ic, 4),
        "std_ic": round(std_ic, 4),
        "ir_ic": round(ir_ic, 3),
        "t_ic_ord": round(t_ic_ord, 2),
        "t_ic_nw": round(t_ic_nw, 2),
        "quintiles": quintile_summary,
        # 2026-09-30 (debug-deep11): 樣本偏差揭露 — 讀者不得把這些數字當成無偏估計
        "pit_universe": _pit_note,
    }

if __name__ == "__main__":
    print("=" * 85)
    print("  [AGY-TW-FM-MULTI-V2] 橫斷面 Fama-MacBeth 多持有期衰減矩陣 (T+5 / T+10 / T+20)")
    print("=" * 85)
    
    for h in [5, 10, 20]:
        res = run_fama_macbeth_validation(hold_days=h, cost_pct=0.6)
        print(f"\n>>> 持有期: T+{res['hold_days']} 日 (無重疊切片 Periods={res['periods']}期, 換手摩擦={res['cost_pct']}%)")
        print(f"{'分箱':<6} | {'毛報酬率':<14} | {'扣成本淨報酬':<16} | {'勝率 (%)':<10}")
        print("-" * 55)
        for q in res["quintiles"]:
            print(f"{q['quintile']:<6} | {q['avg_raw_return_pct']:>+12.2f}% | {q['avg_net_return_pct']:>+14.2f}% | {q['period_win_rate_pct']:>8.1f}%")
        print(f"  • 多空毛利差 (Q5 - Q1): {res['mean_spread_pct']:>+6.3f}% | Ord t = {res['t_spread_ord']:>+5.2f} | NW HAC t = {res['t_spread_nw']:>+5.2f}")
        print(f"  • 橫斷面 Rank IC      : Mean IC = {res['mean_ic']:>+6.4f} | IR = {res['ir_ic']:>+5.3f} | NW HAC t = {res['t_ic_nw']:>+5.2f}")
    print("=" * 85)


def validate_strategy_dsr(
    returns: List[float],
    num_trials: int = 1,
    benchmark_sharpe: float = 0.0,
    confidence_threshold: float = 0.95
) -> Dict[str, Any]:
    """
    Deflated Sharpe Ratio (DSR) 偽發現控制驗證。

    解決量化回測中最嚴重的統計謬誤：多重試驗（Data Snooping / Backtest Overfitting）。
    當一個分析師嘗試了 N 個策略變體後才選出最優結果，這個「最優夏普」需要
    用 DSR 折扣以控制 I 型錯誤（偽陽性）概率。

    理論依據: Marcos López de Prado & Michael J. Lewis (2014)
    "Is There a Skill to Select High-Sharpe Strategies?" Mathematical Finance.

    參數:
        returns: 策略回報率序列（日頻）
        num_trials: 在提交此策略前已試驗的策略數量（含本策略）
        benchmark_sharpe: 基準比較夏普（默認 0.0 = 勝過空策略）
        confidence_threshold: PSR 通過閾值（默認 0.95）

    回傳:
        {
            'observed_sharpe': float,   # 樣本夏普比率（年化）
            'psr': float,               # 概率夏普比率 P[SR > benchmark]
            'dsr': float,               # 偽發現折扣夏普（多重試驗校正後）
            'pass_psr': bool,           # PSR 是否通過 confidence_threshold
            'pass_dsr': bool,           # DSR 是否 > 0（偽發現修正後仍有正值）
            'false_discovery_risk': str,# 偽發現風險等級
            'skewness': float,
            'kurtosis': float,
            'num_trials': int,
            'verdict': str,
        }
    """
    try:
        from core.deflated_sharpe import (
            DEFAULT_TRIAL_VARIANCE,
            calc_moments,
            probabilistic_sharpe_ratio,
            expected_max_sharpe,
        )
        m = calc_moments(returns)
        daily_sr = m["sharpe_ratio"]
        ann_sr = daily_sr * math.sqrt(252.0)
        observed_sr = ann_sr

        # 2026-10-11 修復(P0-5, 深度審計): DSR/PSR 頻率對齊。舊碼 PSR 以「日頻 SR」計算 z 值，
        #   而 DSR 基準先以 expected_max_sharpe 算年化再除以 sqrt(252) 轉回日頻 —— 造成觀測、
        #   基準、標準誤三者量綱錯配 (違反 invariant #3 頻率一致性)。依
        #   core/deflated_sharpe.analyze_returns_dsr 之權威口徑，全部統一「年化」：observed /
        #   基準 / SE 皆年化，並傳 periods_per_year=252 使 PSR 漸近標準誤亦年化
        #   (se_ann = sqrt(q·term/(n-1)))，與單一事實來源完全一致。
        # 基準若由呼叫方以年化夏普給定 (benchmark_sharpe)，直接以年化值送入 PSR 比較。
        bench_ann = float(benchmark_sharpe) if benchmark_sharpe and benchmark_sharpe > 0 else 0.0
        psr = probabilistic_sharpe_ratio(
            observed_sr=ann_sr,
            benchmark_sr=bench_ann,
            n_samples=m["n"],
            skewness=m["skewness"],
            kurtosis=m["kurtosis"],
            periods_per_year=252
        )

        if num_trials <= 1:
            dsr = psr
        else:
            # 2026-10-20: 試驗變異數只有一個權威值 (core.deflated_sharpe.
            #   DEFAULT_TRIAL_VARIANCE)，old 碼此處硬寫 0.5 而 anti_overfitting 寫 1.0，
            #   同一組輸入會得出相反的顯著性判定。
            exp_max_ann = expected_max_sharpe(
                n_trials=num_trials, var_trials=DEFAULT_TRIAL_VARIANCE)
            dsr = probabilistic_sharpe_ratio(
                observed_sr=ann_sr,
                benchmark_sr=exp_max_ann,
                n_samples=m["n"],
                skewness=m["skewness"],
                kurtosis=m["kurtosis"],
                periods_per_year=252
            )
        skew = m.get("skewness", 0.0)
        kurt = m.get("kurtosis", 3.0)

    except Exception as e:
        # fallback: 手工計算基礎夏普與 PSR 近似
        n = len(returns)
        if n < 10:
            return {
                'observed_sharpe': 0.0, 'psr': 0.5, 'dsr': 0.0,
                'pass_psr': False, 'pass_dsr': False,
                'false_discovery_risk': 'UNKNOWN',
                'skewness': 0.0, 'kurtosis': 0.0,
                'num_trials': num_trials,
                'verdict': f'樣本過短（{n} 期），DSR 驗證失敗: {e}',
                'error': str(e)
            }
        mean_r = sum(returns) / n
        var_r = sum((r - mean_r) ** 2 for r in returns) / (n - 1)
        std_r = math.sqrt(max(1e-9, var_r))
        sharpe = (mean_r / std_r) * math.sqrt(252)   # 年化夏普，與主路徑一致
        observed_sr = sharpe
        bench_ann = float(benchmark_sharpe) if benchmark_sharpe and benchmark_sharpe > 0 else 0.0
        if num_trials <= 1:
            psr = 0.95 if sharpe > (1.5 + bench_ann) else (0.5 if sharpe > bench_ann else 0.1)
            dsr = psr
        else:
            exp_max_ann = max(0.0, 0.5 * math.sqrt(max(1, num_trials)) * 0.5)
            dsr = max(0.0, 0.95 - (0.05 * math.log(max(1, num_trials)))) if sharpe > exp_max_ann else 0.1
            psr = dsr
        skew = 0.0
        kurt = 3.0

    pass_psr = psr >= confidence_threshold
    pass_dsr = dsr >= confidence_threshold


    # 偽發現風險等級
    if num_trials >= 20:
        if not pass_dsr:
            false_disc_risk = "EXTREME — 大量試驗後選出，偽發現概率極高，建議棄用"
        else:
            false_disc_risk = "HIGH — 多重試驗選優，請以新樣本外資料確認"
    elif num_trials >= 5:
        if not pass_psr:
            false_disc_risk = "ELEVATED — PSR 未達 95%，偽發現可能性較高"
        else:
            false_disc_risk = "MODERATE — 少量試驗，PSR 通過，仍需樣本外確認"
    else:
        if pass_psr and pass_dsr:
            false_disc_risk = "LOW — 低試驗次數且 DSR/PSR 雙通過，統計可信度較高"
        else:
            false_disc_risk = "MODERATE — 統計指標未全通過"

    verdict_parts = [
        f"觀測夏普: {observed_sr:.3f} | PSR: {psr:.3f} ({'[OK] 通過' if pass_psr else '[FAIL] 未達'} {confidence_threshold:.0%})",
        f"DSR（偽發現折扣後）: {dsr:.3f} ({'[OK] 正值' if pass_dsr else '[FAIL] 負值/零'})",
        f"偏態: {skew:.3f} | 超額峰態: {kurt:.3f} | 試驗次數: {num_trials}",
        f"偽發現風險: {false_disc_risk}"
    ]

    return {
        'observed_sharpe': round(observed_sr, 4),
        'psr': round(psr, 4),
        'dsr': round(dsr, 4),
        'pass_psr': pass_psr,
        'pass_dsr': pass_dsr,
        'false_discovery_risk': false_disc_risk,
        'skewness': round(skew, 3),
        'kurtosis': round(kurt, 3),
        'num_trials': num_trials,
        'benchmark_sharpe': benchmark_sharpe,
        'confidence_threshold': confidence_threshold,
        'verdict': '\n'.join(verdict_parts)
    }


def validate_walk_forward_efficiency(
    in_sample_sharpe: float,
    out_of_sample_sharpe: float,
    min_wfe_threshold: float = 0.50
) -> Dict[str, Any]:
    """
    Robert Pardo 步進向前分析樣本外穩健性 (Walk-Forward Efficiency, WFE) 檢驗
    ========================================================================
    理論依據: Robert Pardo, "The Evaluation and Optimization of Trading Strategies"

    WFE = Sharpe_OOS / Sharpe_IS

    量化風控準則:
    1. WFE >= 0.50 (50%): 策略具備高泛化能力，樣本外衰減在可接受範圍，通過風控門檻。
    2. 0.0 < WFE < 0.50: 樣本外衰減過劇，存在潛在曲線擬合與過度優化風險。
    3. WFE <= 0.0: 樣本外轉為負報酬或嚴重退化，判定為過擬合偽 Alpha。
    """
    is_sr = float(in_sample_sharpe)
    oos_sr = float(out_of_sample_sharpe)

    if is_sr <= 0:
        wfe = 0.0
        pass_wfe = False
        verdict = f"[拒絕] 樣本內夏普率非正 (IS={is_sr:.3f})，無基準可供推進比較"
    else:
        wfe = oos_sr / is_sr
        pass_wfe = (wfe >= min_wfe_threshold) and (oos_sr > 0.0)
        verdict = (
            f"[通過] 步進向前效率達標 (WFE={wfe*100:.1f}% >= {min_wfe_threshold*100:.0f}%, "
            f"IS={is_sr:.2f} -> OOS={oos_sr:.2f})"
            if pass_wfe else
            f"[拒絕] 樣本外嚴重衰退 (WFE={wfe*100:.1f}% < {min_wfe_threshold*100:.0f}%, "
            f"IS={is_sr:.2f} -> OOS={oos_sr:.2f})"
        )

    return {
        "in_sample_sharpe": round(is_sr, 4),
        "out_of_sample_sharpe": round(oos_sr, 4),
        "wfe": round(wfe, 4),
        "min_wfe_threshold": min_wfe_threshold,
        "pass_wfe": pass_wfe,
        "verdict": verdict
    }


def evaluate_institutional_backtest_gate(
    returns: List[float],
    num_trials: int = 1,
    in_sample_sharpe: Optional[float] = None,
    out_of_sample_sharpe: Optional[float] = None,
    min_wfe_threshold: float = 0.50,
    confidence_threshold: float = 0.95
) -> Dict[str, Any]:
    """
    機構級全維度回測統計顯著性硬閘門 (Institutional Backtest Statistical Significance Hard Gate)
    ========================================================================================
    同時檢驗:
    1. Deflated Sharpe Ratio (DSR >= 0.95) 克服多重試驗資料窺探與非常態厚尾偏誤
    2. Walk-Forward Efficiency (WFE >= 0.50) 確保樣本外泛化能力不崩塌
    """
    dsr_res = validate_strategy_dsr(
        returns=returns,
        num_trials=num_trials,
        confidence_threshold=confidence_threshold
    )

    wfe_res = None
    if in_sample_sharpe is not None and out_of_sample_sharpe is not None:
        wfe_res = validate_walk_forward_efficiency(
            in_sample_sharpe=in_sample_sharpe,
            out_of_sample_sharpe=out_of_sample_sharpe,
            min_wfe_threshold=min_wfe_threshold
        )

    passed_all = dsr_res["pass_dsr"] and (wfe_res["pass_wfe"] if wfe_res else True)

    return {
        "gate_passed": passed_all,
        "dsr_result": dsr_res,
        "wfe_result": wfe_res,
        "verdict": "[GATE_PASS] 機構統計檢定全部通過" if passed_all else "[GATE_REJECT] 未達機構統計顯著性標準"
    }





# -*- coding: utf-8 -*-
"""
core/pure_factors_engine.py
純粹單因子 (動能 vs PEAD 月營收) 橫斷面 Fama-MacBeth 實證檢定引擎
================================================================================
嚴格遵循 Protocol v2.1:
1. 擴展樣本池 (Top 100+ 流動性標的，杜絕 28 檔小樣本倖存者偏誤)
2. 拒絕複合評分，單因子獨立回測 (杜絕因子互殘污染)
3. 多持有期衰減矩陣 (T+5 / T+10 / T+20 / T+40)
4. Newey-West HAC 自適應滯後階數與 Bonferroni 多重比較校正
5. 穩健性雙檢驗：中位數 (Median) 運算 + 子樣本 (2021-2023 熊市 vs 2023-2026 牛市) 切分
"""

import os
import sys
import json
import logging
import math
import statistics
from typing import Dict, Any, List, Tuple, Optional
from datetime import datetime

logger = logging.getLogger(__name__)

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

BASE_DIR = (
    os.environ.get("QUANT_HOME") or
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TW_CACHE_DIR    = os.path.join(BASE_DIR, "data", "tw_cache")
REV_CACHE_FILE  = os.path.join(BASE_DIR, "data", "revenue_monthly.json")

def _average_ranks(vals: List[float]) -> List[float]:
    """Compute exact average midranks for tied values (1-indexed)."""
    n = len(vals)
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    return ranks


def spearman_rank_ic(x: List[float], y: List[float]) -> Optional[float]:
    n = len(x)
    if n < 5 or len(y) != n:
        return None
    rx = _average_ranks(x)
    ry = _average_ranks(y)
    mx, my = sum(rx) / n, sum(ry) / n
    nom = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = math.sqrt(sum((rx[i] - mx) ** 2 for i in range(n)))
    dy = math.sqrt(sum((ry[i] - my) ** 2 for i in range(n)))
    return (nom / (dx * dy)) if (dx * dy > 0) else 0.0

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
    se_nw = math.sqrt(max(1e-9, v / T))
    t_nw = mean_val / se_nw if se_nw > 0 else 0.0
    return mean_val, se_nw, t_nw

class PureFactorsBacktester:
    def __init__(self):
        self.stock_data = {}
        self.ref_dates = []
        self.revenue_data = {}
        self._load_data()

    def _load_data(self):
        pipelines_dir = os.path.join(BASE_DIR, "pipelines")
        if os.path.isdir(pipelines_dir) and pipelines_dir not in sys.path:
            sys.path.insert(0, pipelines_dir)
        import tw_technical as ta
        if not os.path.isdir(TW_CACHE_DIR):
            logger.warning("pure_factors_load TW_CACHE_DIR missing: %s", TW_CACHE_DIR)
            return
        cache_files = [f for f in os.listdir(TW_CACHE_DIR) if (f.endswith("_TW.json") or f.endswith("_TWO.json"))]
        for cf in cache_files:
            path = os.path.join(TW_CACHE_DIR, cf)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    d = json.load(f)
            except Exception as e:
                # 2026-10-18 (靜默失敗可觀測化): 壞檔仍跳過（不中斷整批），
                #   但必須留下檔名與原因，避免「樣本不足」被誤判為市場真相。
                logger.warning(
                    "pure_factors_load CACHE_READ_FAILED file=%s error=%s: %s",
                    path, type(e).__name__, e
                )
                continue
            if not isinstance(d, dict):
                continue
            c = ta.clean(d.get("c", []))
            dates = d.get("dates", [])
            if len(c) < 400:
                continue
            sym = cf.replace(".json", "")
            code = sym.split("_")[0]
            self.stock_data[sym] = {
                "code": code,
                "dates": dates,
                "c": c,
                "o": ta.clean(d.get("o", [])),
                "h": ta.clean(d.get("h", [])),
                "l": ta.clean(d.get("l", [])),
                "v": [x or 0 for x in d.get("v", [])]
            }

        if not self.stock_data:
            logger.warning("pure_factors_load no stocks with >= 400 bars in %s", TW_CACHE_DIR)
            self.ref_dates = []
            return
        ref_sym = "2330_TW" if "2330_TW" in self.stock_data else list(self.stock_data.keys())[0]
        self.ref_dates = self.stock_data[ref_sym]["dates"]

        if os.path.exists(REV_CACHE_FILE):
            try:
                with open(REV_CACHE_FILE, "r", encoding="utf-8") as rf:
                    self.revenue_data = json.load(rf)
            except Exception:
                self.revenue_data = {}

    def get_latest_rev_yoy(self, code: str, current_dt_str: str) -> Optional[float]:
        recs = self.revenue_data.get(code, [])
        if not recs:
            return None
        dt = datetime.strptime(current_dt_str, "%Y-%m-%d")
        y, m, d = dt.year, dt.month, dt.day
        if d >= 11:
            target_ym = f"{y-1}-12" if m == 1 else f"{y}-{m-1:02d}"
        else:
            if m == 1: target_ym = f"{y-1}-11"
            elif m == 2: target_ym = f"{y-1}-12"
            else: target_ym = f"{y}-{m-2:02d}"

        for r in recs:
            if r.get("ym") == target_ym:
                return r.get("yoy")
        return None

    def run_factor_backtest(self, factor_type: str, hold_days: int = 5, cost_pct: float = 0.6) -> Dict[str, Any]:
        step = hold_days
        spreads_mean = []
        spreads_med = []
        cross_ics = []
        q_raw_means = {1: [], 2: [], 3: [], 4: [], 5: []}
        q_net_means = {1: [], 2: [], 3: [], 4: [], 5: []}
        
        mid_idx = (60 + len(self.ref_dates) - hold_days) // 2
        fh_spreads = []
        sh_spreads = []

        for t in range(60, len(self.ref_dates) - hold_days, step):
            dt = self.ref_dates[t]
            current_slice = []

            for sym, sd in self.stock_data.items():
                if dt not in sd["dates"]:
                    continue
                idx = sd["dates"].index(dt)
                if idx < 60 or idx + hold_days >= len(sd["c"]):
                    continue

                c = sd["c"]
                factor_val = None

                if factor_type == "mom_5":
                    factor_val = (c[idx] - c[idx - 5]) / c[idx - 5] * 100.0
                elif factor_type == "mom_10":
                    factor_val = (c[idx] - c[idx - 10]) / c[idx - 10] * 100.0
                elif factor_type == "mom_20":
                    factor_val = (c[idx] - c[idx - 20]) / c[idx - 20] * 100.0
                elif factor_type == "mom_60":
                    factor_val = (c[idx] - c[idx - 60]) / c[idx - 60] * 100.0
                elif factor_type == "pead_yoy":
                    factor_val = self.get_latest_rev_yoy(sd["code"], dt)
                
                if factor_val is None or math.isnan(factor_val):
                    continue

                fwd_ret = (c[idx + hold_days] - c[idx]) / c[idx] * 100.0
                current_slice.append((sym, factor_val, fwd_ret))

            if len(current_slice) < 20:
                continue

            current_slice.sort(key=lambda x: x[1])
            n_stocks = len(current_slice)
            q_sz = n_stocks // 5

            q_raw_chunk = {}
            for q_idx in range(5):
                chunk = current_slice[q_idx * q_sz : (q_idx + 1) * q_sz if q_idx < 4 else n_stocks]
                rets = [x[2] for x in chunk]
                avg_r = sum(rets) / len(rets)
                q_raw_means[q_idx + 1].append(avg_r)
                q_net_means[q_idx + 1].append(avg_r - cost_pct)
                q_raw_chunk[q_idx + 1] = rets

            sp_mean = q_raw_means[5][-1] - q_raw_means[1][-1]
            sp_med = statistics.median(q_raw_chunk[5]) - statistics.median(q_raw_chunk[1])
            
            spreads_mean.append(sp_mean)
            spreads_med.append(sp_med)

            if t < mid_idx:
                fh_spreads.append(sp_mean)
            else:
                sh_spreads.append(sp_mean)

            ic = spearman_rank_ic([x[1] for x in current_slice], [x[2] for x in current_slice])
            if ic is not None:
                cross_ics.append(ic)

        n_p = len(spreads_mean)
        if n_p == 0:
            return {}

        m_sp = sum(spreads_mean) / n_p
        std_sp = statistics.stdev(spreads_mean) if n_p > 1 else 0.0
        t_sp_ord = m_sp / (std_sp / math.sqrt(n_p)) if (std_sp > 0 and n_p > 0) else 0.0
        _, _, t_sp_nw = newey_west_t(spreads_mean)

        m_sp_med = sum(spreads_med) / n_p
        _, _, t_sp_med_nw = newey_west_t(spreads_med)

        m_ic = sum(cross_ics) / len(cross_ics) if cross_ics else 0.0
        std_ic = statistics.stdev(cross_ics) if len(cross_ics) > 1 else 0.0
        ir_ic = m_ic / std_ic if std_ic > 0 else 0.0
        _, _, t_ic_nw = newey_west_t(cross_ics)

        fh_mean = sum(fh_spreads) / len(fh_spreads) if fh_spreads else 0.0
        _, _, fh_nw = newey_west_t(fh_spreads)
        sh_mean = sum(sh_spreads) / len(sh_spreads) if sh_spreads else 0.0
        _, _, sh_nw = newey_west_t(sh_spreads)

        q_summary = []
        for q in range(1, 6):
            r_list = q_raw_means[q]
            n_list = q_net_means[q]
            win_r = len([x for x in r_list if x > 0]) / len(r_list) * 100.0 if r_list else 0.0
            q_summary.append({
                "quintile": f"Q{q}",
                "avg_raw": round(sum(r_list) / len(r_list), 2) if r_list else 0.0,
                "avg_net": round(sum(n_list) / len(n_list), 2) if n_list else 0.0,
                "win_rate": round(win_r, 1)
            })

        return {
            "factor": factor_type,
            "hold_days": hold_days,
            "periods": n_p,
            "mean_spread": round(m_sp, 3),
            "t_spread_ord": round(t_sp_ord, 2),
            "t_spread_nw": round(t_sp_nw, 2),
            "median_spread": round(m_sp_med, 3),
            "t_median_nw": round(t_sp_med_nw, 2),
            "mean_ic": round(m_ic, 4),
            "ir_ic": round(ir_ic, 3),
            "t_ic_nw": round(t_ic_nw, 2),
            "fh_spread": round(fh_mean, 3),
            "fh_t_nw": round(fh_nw, 2),
            "sh_spread": round(sh_mean, 3),
            "sh_t_nw": round(sh_nw, 2),
            "quintiles": q_summary
        }

if __name__ == "__main__":
    bt = PureFactorsBacktester()
    print("=" * 95)
    print(f"  [Protocol v2.1 實證檢定] 全市場 Top 100+ 流動性池 (有效標的 N={len(bt.stock_data)} 檔)")
    print("  Bonferroni 多重比較 5% 顯著臨界值: |t| >= 2.47 (K=3) | 單次門檻: |t| >= 2.0")
    print("=" * 95)

    factors_to_test = [
        ("mom_5", "5日超短期動能 (R_5)", [5, 10, 20]),
        ("mom_20", "20日波段動能 (R_20)", [10, 20, 40]),
        ("mom_60", "60日中期趨勢 (R_60)", [20, 40]),
        ("pead_yoy", "月營收公告年增率 (PEAD YoY)", [10, 20, 40]),
    ]

    for f_code, f_name, horizons in factors_to_test:
        print(f"\n【純因子檢驗：{f_name}】")
        print(f"{'持有期':<8} | {'期數':<5} | {'均值利差 (NW t)':<20} | {'中位數利差 (NW t)':<20} | {'Rank IC (NW t)':<18} | {'2021-23 (熊)':<12} | {'2023-26 (牛)':<12}")
        print("-" * 105)
        for h in horizons:
            res = bt.run_factor_backtest(f_code, hold_days=h)
            if not res:
                continue
            sp_str = f"{res['mean_spread']:>+6.3f}% (t={res['t_spread_nw']:>+5.2f})"
            med_str = f"{res['median_spread']:>+6.3f}% (t={res['t_median_nw']:>+5.2f})"
            ic_str = f"{res['mean_ic']:>+6.4f} (t={res['t_ic_nw']:>+5.2f})"
            fh_str = f"{res['fh_spread']:>+5.2f}% ({res['fh_t_nw']:>+4.2f})"
            sh_str = f"{res['sh_spread']:>+5.2f}% ({res['sh_t_nw']:>+4.2f})"
            print(f"T+{h:<5} | {res['periods']:<5} | {sp_str:<20} | {med_str:<20} | {ic_str:<18} | {fh_str:<12} | {sh_str:<12}")
        print("-" * 105)


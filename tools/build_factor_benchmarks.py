# -*- coding: utf-8 -*-
"""
tools/build_factor_benchmarks.py
離線批次產出純因子橫斷面實證檢定 (Fama-MacBeth / Spearman Rank IC / Newey-West) 基準報告。
落盤至 data/pure_factor_benchmarks.json，供生產端 API 毫秒級讀取。
100% Zero-Emoji Compliance.
"""
import os
import sys
import json
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.pure_factors_engine import PureFactorsBacktester

OUTPUT_PATH = REPO_ROOT / "data" / "pure_factor_benchmarks.json"

def main():
    print("[Factor Benchmark] 初始化 PureFactorsBacktester 資料集...")
    t0 = time.time()
    tester = PureFactorsBacktester()
    print(f"[Factor Benchmark] 資料集載入完成 ({time.time() - t0:.2f}s), 標的數: {len(tester.stock_data)}")

    factors = ["mom_5", "mom_10", "mom_20", "mom_60"]
    benchmarks = {}

    for f in factors:
        print(f"[Factor Benchmark] 正在運算橫斷面檢定: {f} ...")
        t_start = time.time()
        res = tester.run_factor_backtest(factor_type=f, hold_days=5, cost_pct=0.6)
        elapsed = round(time.time() - t_start, 2)
        benchmarks[f] = {
            "factor_name": f,
            "mean_spread_pct": round(res.get("mean_spread", 0.0), 3),
            "median_spread_pct": round(res.get("median_spread", 0.0), 3),
            "t_stat_ordinary": round(res.get("t_spread_ord", 0.0), 2),
            "t_stat_newey_west": round(res.get("t_spread_nw", 0.0), 2),
            "mean_rank_ic": round(res.get("mean_ic", 0.0), 4),
            "ic_ir": round(res.get("ir_ic", 0.0), 3),
            "ic_t_stat_nw": round(res.get("t_ic_nw", 0.0), 2),
            "first_half_mean_spread": round(res.get("fh_spread", 0.0), 3),
            "first_half_t_nw": round(res.get("fh_t_nw", 0.0), 2),
            "second_half_mean_spread": round(res.get("sh_spread", 0.0), 3),
            "second_half_t_nw": round(res.get("sh_t_nw", 0.0), 2),
            "q5_q1_monotonicity": res.get("quintiles", []),
            "elapsed_seconds": elapsed
        }
        print(f"  -> {f}: Mean IC={benchmarks[f]['mean_rank_ic']}, NW t={benchmarks[f]['ic_t_stat_nw']} ({elapsed}s)")

    output_payload = {
        "status": "success",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stock_universe_count": len(tester.stock_data),
        "protocol_version": "2.1",
        "factors": benchmarks
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as out_f:
        json.dump(output_payload, out_f, ensure_ascii=False, indent=2)

    print(f"[Factor Benchmark] 基準報告已成功落盤: {OUTPUT_PATH}")

if __name__ == "__main__":
    main()

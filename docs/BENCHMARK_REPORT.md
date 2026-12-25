# Nexus QuantOS — Reproducible Quantitative Benchmark Report

> **Generated**: `2026-12-25` via `python scripts/generate_benchmark_report.py`  
> **Data Basis**: 100% real frozen historical TWSE daily bars bundled in `examples/demo_snapshot/price_cache/` (`2330`, `2454`, `2317`, `2382`, `2603`, `0050`). Zero synthetic market series.

---

## 1. T+1 Backtest Accounting Reconciliation & Statutory Friction Waterfall

Baseline MA(5/20) momentum stress sample (`entry_mode=T1_open`, `intrabar_policy=sl_first`, statutory TWSE commission + `0.30%` stock sell tax + tick-mesh alignment):

| Metric | Measured Value | Invariant / Audit Status |
|---|---:|---|
| Initial Capital | TWD 10,000,000.00 | Baseline |
| Closed Trades | 84 | T+1 Open, SL-First |
| Win Rate / Profit Factor | 60.7% / 1.08 | Authentic OOS sample |
| Gross PnL (Before Statutory Costs) | TWD +414,747.54 | Pre-friction |
| Statutory Costs (Tax + Commission + Slippage) | TWD -335,218.85 | TWSE SSOT friction |
| **Realized Net PnL (`sum(pnl_net)`)** | **TWD +79,528.69** | Net of all costs |
| **Final Equity Change (`Δequity`)** | **TWD +79,528.68** | `Final = TWD 10,079,528.68` |
| **Accounting Conservation Error** | **TWD 0.0100** | `PASS (|sum(pnl_net) - Δequity| < 1.0)` |

---

## 2. Almgren–Chriss HJB Optimal Execution Sweep (`2330` TSMC · SELL Leg)

Calibrated to real `2330` reference price `TWD 2,195.0`, 20-day ADV `34,328,989` shares, and 60-day realized daily volatility `2.67%` (including statutory `0.30%` TWSE sell tax):

| Order Size (% ADV) | Shares | Optimal Slices | Est. Implementation Shortfall (bps) | Statutory Sell Tax (TWD) | Commission (TWD) | Hamilton Sum Conserved |
|---:|---:|---:|---:|---:|---:|---|
| 0.5% | 172,000 | 12 | 13.80 bps | 1,130,040 | 322,061 | PASS |
| 1.0% | 343,000 | 12 | 22.70 bps | 2,250,685 | 641,445 | PASS |
| 2.5% | 858,000 | 12 | 43.51 bps | 5,617,897 | 1,601,101 | PASS |
| 5.0% | 1,716,000 | 12 | 70.38 bps | 11,197,971 | 3,191,433 | PASS |
| 10.0% | 3,433,000 | 12 | 112.64 bps | 22,316,059 | 6,360,108 | PASS |

---

## 3. Bailey & López de Prado (2014) Deflated Sharpe Ratio Sensitivity

Evaluating the T+1 equity return stream across multiple-testing trial counts `K` (non-normal skewness/kurtosis adjusted, `var_trials=0.35`, `periods_per_year=252`):

| Trial Count (`K`) | Observed Ann. SR | Null `E[max SR]` | Skewness | Kurtosis | DSR Probability |
|---:|---:|---:|---:|---:|---:|
| 1 | +0.202 | 0.000 | -0.825 | 10.261 | 57.33% |
| 5 | +0.202 | 0.706 | -0.825 | 10.261 | 32.21% |
| 10 | +0.202 | 0.931 | -0.825 | 10.261 | 25.17% |
| 25 | +0.202 | 1.181 | -0.825 | 10.261 | 18.45% |
| 50 | +0.202 | 1.347 | -0.825 | 10.261 | 14.70% |
| 100 | +0.202 | 1.497 | -0.825 | 10.261 | 11.75% |

---

## 4. Black–Litterman + Condat KKT Bounded Simplex (`max_w <= 30.0%`)

100% date-intersected common trading window: **`2026-03-03` to `2026-10-22`** (`160` aligned trading days, zero date skew). Solver: `scipy_slsqp`.

| Symbol | Market-Cap Weighting Prior | Optimal Weight | Bound Check (`<= 30.0%`) |
|---|---:|---:|---|
| `2330` | 88.7% | **30.00%** | PASS |
| `2454` | 3.8% | **8.66%** | PASS |
| `2317` | 4.9% | **28.21%** | PASS |
| `2382` | 1.9% | **14.28%** | PASS |
| `2603` | 0.8% | **18.86%** | PASS |

- **Simplex Sum**: `sum(w) = 1.000000` (`PASS`)  
- **Max Single Weight**: `max(w) = 0.300000 <= 0.300000` (`PASS`)  
- **Expected Annual Return / Vol / Sharpe**: `16.56%` / `29.58%` / `0.51`

---

## 5. OMS Pre-Trade Risk Gate Micro-Benchmark (500 Sequential Evaluations)

Pure-Python `PreTradeRiskGate.evaluate()` covering tick-mesh snap, 2% trade risk cap, naked-sell & cash sufficiency checks:

| Percentile | Latency (microseconds / order) |
|---|---:|
| **p50 (Median)** | `13.90 us` |
| **p95** | `16.91 us` |
| **p99** | `33.26 us` |

---

## Reproduce Locally

```bash
python scripts/generate_benchmark_report.py
```

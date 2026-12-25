# Nexus QuantOS — Reproducible Quantitative Benchmark Report

> **Generated**: `2026-12-25` via `python scripts/generate_benchmark_report.py`  
> **Data Basis**: 100% real frozen historical TWSE daily bars bundled in `examples/demo_snapshot/price_cache/` (`2330`, `2454`, `2317`, `2382`, `2603`, `0050`). Zero synthetic market series.

---

## 1. T+1 Backtest Accounting Reconciliation & Statutory Friction Waterfall

Baseline MA(5/20) momentum stress sample (`entry_mode=T1_open`, `intrabar_policy=sl_first`, statutory TWSE commission + `0.30%` stock sell tax + tick-mesh alignment):

![T+1 Backtest Equity & Drawdown](assets/benchmark_equity_drawdown.png)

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

![Almgren-Chriss HJB Execution Sweep](assets/benchmark_almgren_chriss.png)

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

## 4. Portfolio Optimization: Black–Litterman vs Hierarchical Risk Parity (HRP) vs 1/N

100% date-intersected common trading window: **`2026-03-03` to `2026-10-22`** (`160` aligned trading days, zero date skew; `max_single_weight <= 30.0%`).

![Black-Litterman vs HRP vs 1/N](assets/benchmark_bl_vs_hrp.png)

| Symbol | Market-Cap Prior | Black–Litterman (`MAX_SHARPE`) | HRP (López de Prado 2016) | Equal-Weight (`1/N`) | Bound (`<= 30%`) |
|---|---:|---:|---:|---:|---|
| `2330` | 88.7% | **30.00%** | **21.56%** | 20.00% | PASS |
| `2454` | 3.8% | **8.66%** | **11.12%** | 20.00% | PASS |
| `2317` | 4.9% | **28.21%** | **16.28%** | 20.00% | PASS |
| `2382` | 1.9% | **14.28%** | **21.04%** | 20.00% | PASS |
| `2603` | 0.8% | **18.86%** | **30.00%** | 20.00% | PASS |

| Allocator | Solver | Annual Volatility | Diversification Ratio | HHI | Effective N (`1/HHI`) | Simplex Sum |
|---|---|---:|---:|---:|---:|---:|
| **Black–Litterman (`MAX_SHARPE`)** | `scipy_slsqp` | `29.58%` | `1.388` | `0.2330` | `4.29` | `1.000000` |
| **Hierarchical Risk Parity (`HRP`)** | `hrp_scipy_single` | `28.93%` | `1.462` | `0.2196` | `4.55` | `1.000000` |
| **Equal-Weight (`1/N`)** | `naive_1_over_n` | `32.38%` | `1.404` | `0.2000` | `5.00` | `1.000000` |

- **HRP Quasi-Diagonalized Cluster Order**: `2603 -> 2454 -> 2382 -> 2330 -> 2317`
- **Black–Litterman Expected Annual Return / Sharpe**: `16.56%` / `0.51`

---

## 5. OMS Pre-Trade Risk Gate Latency, SHA-256 Audit & Global MarketSpec Friction

![OMS Latency & Global MarketSpec Friction](assets/benchmark_oms_latency.png)

Pure-Python `PreTradeRiskGate.evaluate_order()` covering tick-mesh snap, 2% trade risk cap, naked-sell & cash sufficiency checks (500 sequential evaluations):

| Percentile | Latency (microseconds / order) |
|---|---:|
| **p50 (Median)** | `17.60 us` |
| **p95** | `21.11 us` |
| **p99** | `63.94 us` |

Deterministic SHA-256 Hash-Chained OMS Audit Journal (`core/oms/event_log.py`) live verification:

| Check | Result | Detail |
|---|---|---|
| Hash Chain Verification | `PASS` | `3` linked events (`head=add0b61d297cb43e...`) |
| 0.01 TWD Tamper-Detection Probe | `PASS` | Immediate `HASH_MISMATCH` detected on historical cash mutation |
| 2,000-Step Property Fuzzer | `PASS` (`pytest tests/test_oms_property_fuzzing.py`) | 8 seeds x 250 randomized equity/futures/odd-lot/margin transitions |

---

## 6. Pluggable Global MarketSpec Statutory Friction Matrix (`core/market_spec.py`)

Unified exchange microstructure registry decoupling statutory taxes, regulatory levies, and tick ladders across four global venues:

| Venue | Symbol | Side | Notional | Commission | Statutory Tax / Levy | Total Drag (bps) | Tick Size |
|---|---|---|---:|---:|---:|---:|---:|
| `TWSE` | `2330` | `BUY` | TWD 1,000,000.00 | 855.00 | 0.00 | **8.55 bps** | `5.0` |
| `TWSE` | `2330` | `SELL` | TWD 1,000,000.00 | 855.00 | 3,000.00 | **38.55 bps** | `5.0` |
| `TWSE` | `0050` | `SELL` | TWD 180,000.00 | 153.90 | 180.00 | **18.55 bps** | `0.5` |
| `LSE` | `SHEL.L` | `BUY` | GBP 100,000.00 | 50.00 | 501.00 | **55.10 bps** | `0.01` |
| `LSE` | `SHEL.L` | `SELL` | GBP 100,000.00 | 50.00 | 1.00 | **5.10 bps** | `0.01` |
| `US` | `AAPL` | `BUY` | USD 100,000.00 | 20.00 | 0.00 | **2.00 bps** | `0.01` |
| `US` | `AAPL` | `SELL` | USD 100,000.00 | 20.00 | 2.86 | **2.29 bps** | `0.01` |
| `BINANCE_PERP` | `BTCUSDT` | `SELL` | USDT 100,000.00 | 50.00 | 0.00 | **5.00 bps** | `0.1` |

---

## Reproduce Locally

```bash
python scripts/generate_benchmark_report.py
python examples/quickstart_flagship_tour.py
python -m pytest tests/test_oms_property_fuzzing.py -v
python tools/train_alpha_model.py --use-demo-snapshot --dry-run
```

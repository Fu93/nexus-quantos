# QuantOS research and execution benchmarks

**Five-stock stress test**  ·  2026-01-23 to 2026-12-21  ·  **-1.98%** after costs.

Run `python scripts/generate_benchmark_report.py` to reproduce this report. The command-line tour uses the same experiment. The [dashboard](../README.md) runs a separate 12-symbol scan with risk controls.

## 1. What changed the balance?

The rule samples every fourth session. A stock qualifies above its 21-session EMA with a 20-session return over 2%. Entry is at the next quoted open with modeled impact. A stop takes priority over a profit target on the same bar.

The sample uses unadjusted traded bars for `2330`, `2454`, `2317`, `2382` and `2603` plus `0050` for the calendar. The signal score is fixed at 78. The circuit breaker is disabled for this stress test. There is no held-out period or corporate-action adjustment.

The default skips buys at the estimated upper limit because an opening print cannot establish queue priority. This excluded the signal for `2454` on 2026-05-04. Allowing auction priority and replaying later orders gave TWD -143,549.73.

![T+1 Backtest Equity & Drawdown](assets/benchmark_equity_drawdown.png)

| Metric | Measured Value | Invariant / Audit Status |
|---|---:|---|
| Initial Capital | TWD 10,000,000.00 | Baseline |
| Exit fills | 80 | T+1 Open, SL-First |
| Completed positions | 65 | 25 wins, 40 losses, 0 flat |
| Win rate / profit factor | 38.5% / 0.84 | Partial exits grouped by entry |
| P&L at simulated fill prices | TWD +116,749.50 | Price impact already embedded |
| Cash charges | TWD -315,101.83 | Tax, commission and any fixed slippage billed separately |
| **Realized Net PnL (`sum(pnl_net)`)** | **TWD -198,352.33** | Net of all costs |
| **Final Equity Change (`Δequity`)** | **TWD -198,352.33** | `Final = TWD 9,801,647.67` |
| **Accounting Conservation Error** | **TWD 0.0000** | `PASS` to the cent |

---

## 2. Estimated cost of selling 2330

TSMC closed at TWD 2,195.0. TWSE full-day volume over the last 20 sessions averaged 38,707,317 shares, and 60-session daily volatility was 2.67%. Market impact excludes the separately listed sell tax and commission.

![Almgren-Chriss HJB Execution Sweep](assets/benchmark_almgren_chriss.png)

| Order Size (% ADV) | Shares | Optimal Slices | Est. Market impact (bps) | Statutory Sell Tax (TWD) | Commission (TWD) | Hamilton Sum Conserved |
|---:|---:|---:|---:|---:|---:|---|
| 0.5% | 194,000 | 12 | 14.55 bps | 1,274,580 | 363,255 | PASS |
| 1.0% | 387,000 | 12 | 23.89 bps | 2,539,283 | 723,696 | PASS |
| 2.5% | 968,000 | 12 | 45.59 bps | 6,340,941 | 1,807,171 | PASS |
| 5.0% | 1,935,000 | 12 | 73.43 bps | 12,625,042 | 3,598,158 | PASS |
| 10.0% | 3,871,000 | 12 | 116.98 bps | 25,157,505 | 7,169,928 | PASS |

---

## 3. Bailey & López de Prado (2014) Deflated Sharpe Ratio Sensitivity

The trial count and variance are assumptions. This sensitivity analysis uses the same daily net returns throughout, with `var_trials=0.35` and 252 sessions per year.

| Trial Count (`K`) | Observed Ann. SR | Null `E[max SR]` | Skewness | Kurtosis | DSR Probability |
|---:|---:|---:|---:|---:|---:|
| 1 | -0.436 | 0.000 | -0.009 | 6.564 | 34.28% |
| 5 | -0.436 | 0.706 | -0.009 | 6.564 | 14.47% |
| 10 | -0.436 | 0.931 | -0.009 | 6.564 | 10.22% |
| 25 | -0.436 | 1.181 | -0.009 | 6.564 | 6.67% |
| 50 | -0.436 | 1.347 | -0.009 | 6.564 | 4.91% |
| 100 | -0.436 | 1.497 | -0.009 | 6.564 | 3.64% |

---

## 4. Black–Litterman, hierarchical risk parity and equal weights

Intersect closing dates before calculating returns. The 161 shared closes from 2026-03-02 to 2026-10-22 yield 160 returns, with a 30% cap per stock. Market caps and Black–Litterman scores are illustrative inputs from [benchmark_fixture.py](../scripts/benchmark_fixture.py). All three portfolios use the same sample covariance for evaluation.

![Black-Litterman vs HRP vs 1/N](assets/benchmark_bl_vs_hrp.png)

| Symbol | Market-Cap Prior | Black–Litterman (`MAX_SHARPE`) | HRP (López de Prado 2016) | Equal-Weight (`1/N`) | Bound (`<= 30%`) |
|---|---:|---:|---:|---:|---|
| `2330` | 88.7% | **30.00%** | **21.56%** | 20.00% | PASS |
| `2454` | 3.8% | **4.71%** | **11.12%** | 20.00% | PASS |
| `2317` | 4.9% | **11.25%** | **16.28%** | 20.00% | PASS |
| `2382` | 1.9% | **26.93%** | **21.04%** | 20.00% | PASS |
| `2603` | 0.8% | **27.11%** | **30.00%** | 20.00% | PASS |

| Portfolio | Sample volatility (annualized) | Diversification ratio | HHI | Effective N |
|---|---:|---:|---:|---:|
| Black–Litterman | 27.96% | 1.434 | 0.2509 | 3.99 |
| HRP | 28.93% | 1.462 | 0.2196 | 4.55 |
| Equal weight | 32.38% | 1.404 | 0.2000 | 5.00 |

HRP cluster order is `2603 -> 2454 -> 2382 -> 2330 -> 2317`. This comparison measures historical portfolio risk on the estimation window.

## 5. Local order risk and audit checks

![OMS Latency & Global MarketSpec Friction](assets/benchmark_oms_latency.png)

The timing sample used Python 3.12.14 on Linux (x86_64). It covers 500 sequential buy checks in process. Machine load affects these numbers. Broker and network latency are excluded.

| Percentile | Latency (microseconds / order) |
|---|---:|
| **p50 (Median)** | `13.38 us` |
| **p95** | `99.01 us` |
| **p99** | `157.54 us` |

The audit checks use an isolated paper journal.

| Check | Result | Detail |
|---|---|---|
| Journal verification | `PASS` | 3 linked events |
| Cash record changed by TWD 0.01 | `PASS` | Detection reported by the journal verifier |
| Property tests | Separate check | Run `python -m pytest tests/test_oms_property_fuzzing.py -q` |

## 6. Market fee examples

Fixed order sizes and prices illustrate the configured fee schedules for four venues. These examples are independent of the historical stress test.

| Venue | Symbol | Side | Notional | Commission | Statutory Tax / Levy | Total Drag (bps) | Tick Size |
|---|---|---|---:|---:|---:|---:|---:|
| `TWSE` | `2330` | `BUY` | TWD 1,000,000.00 | 855.00 | 0.00 | **8.55 bps** | `5.0` |
| `TWSE` | `2330` | `SELL` | TWD 1,000,000.00 | 855.00 | 3,000.00 | **38.55 bps** | `5.0` |
| `TWSE` | `0050` | `SELL` | TWD 180,000.00 | 153.90 | 180.00 | **18.55 bps** | `0.05` |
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
```

<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>A Taiwan equity research platform for market analysis, backtesting, portfolio optimization and paper trading.</strong></p>

<p align="center"><a href="README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=en#surfaces">Workspaces</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=en#replay">Interactive replay</a> &nbsp;·&nbsp; <a href="#chart-studio">2K charts</a> &nbsp;·&nbsp; <a href="#quick-start">Quick start</a> &nbsp;·&nbsp; <a href="docs/README.md">Project map</a></p>

<a name="four-panel-terminal"></a>

## Nexus Trading Terminal

[![TSMC price chart, market flows, financials and portfolio weights in the desktop terminal](docs/showcase/terminal-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=terminal#surfaces)

Enter `2330 FA` to compare TSMC’s price chart, trading flows, financials and portfolio weight across four linked panels.

[Soft palette](https://fu93.github.io/nexus-quantos/?lang=en&view=soft#surfaces) · [Mobile terminal](https://fu93.github.io/nexus-quantos/?lang=en&view=phone#surfaces) · [Paper ticket](https://fu93.github.io/nexus-quantos/?lang=en&view=ticket#surfaces)

## Taiwan market

The December 24, 2026 snapshot covers **2,800 securities** across TWSE, TPEx and the emerging market. Follow sector turnover to individual stocks, broker branches and issuer filings. [250-session reconciliation](docs/MARKET_WORKSPACE.md#market-reconciliation-on-december-24-2026)

| [Market overview](https://fu93.github.io/nexus-quantos/?lang=en&view=market#surfaces) | [Data Center · sessions and filings](https://fu93.github.io/nexus-quantos/?lang=en&view=data#surfaces) |
|---|---|
| [![Taiwan market with turnover rankings, 20-session trends and Delta Electronics daily prices](docs/showcase/market-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=market#surfaces) | [![Daily sessions, branch reports and filing counts by exchange](docs/showcase/data-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=data#surfaces) |

<a name="control-center"></a>

## Command Center

[![Command Center with strategy and TAIEX returns, daily invested weights, exposure limits and closing positions](docs/showcase/command-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=center#surfaces)

Compare 30, 60 or 120 common closes against TAIEX. Daily stock weights show how much capital the strategy deployed within its risk limits.

[Compare returns](https://fu93.github.io/nexus-quantos/?lang=en#benchmarks) · [Decision history](https://fu93.github.io/nexus-quantos/?lang=en&view=decisions#surfaces) · [Replay a paper order](https://fu93.github.io/nexus-quantos/?lang=en#paper)

<a name="chart-studio"></a>

## Technical analysis · 2K Chart Studio

[![TSMC daily candles, volume profile, trading flows and MACD, exported by Chart Studio](docs/site/2330.en.png)](https://fu93.github.io/nexus-quantos/?lang=en&symbol=2330#charts)

Run `2330 2K` to export a 120-session PNG or an interactive chart with moving averages, MACD, RSI and anchored VWAP. Switch to weekly candles or export the current view at 3840 × 2160.

The [Evergreen chart](https://fu93.github.io/nexus-quantos/?lang=en&symbol=2603#charts) distinguishes the October 16 Butterfly pivot from its confirmation five trading sessions later on October 27.

[Chart Studio workspace](https://fu93.github.io/nexus-quantos/?lang=en&view=studio#surfaces) · [2330 PNG](docs/site/2330.en.png) · [2603 PNG](docs/site/2603.en.png) · [Chart logic](docs/ARCHITECTURE.md#5-technical-analysis-charts)

<a name="research-data"></a>

## Research and risk controls

| [Strategy health](https://fu93.github.io/nexus-quantos/?lang=en&view=research#surfaces) | [Evergreen · signal review](https://fu93.github.io/nexus-quantos/?lang=en#decision) |
|---|---|
| [![Rolling win rate, trade Sharpe and closing equity](docs/showcase/research-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=research#surfaces) | [![QuantOS decision for Evergreen showing the risk check, 333 candidates and the full ledger](docs/assets/case_en.png)](https://fu93.github.io/nexus-quantos/?lang=en#decision) |

Why did the strategy skip Evergreen on December 14, 2026? Seven of the last 20 exits were profitable, meeting the 35% threshold. Trade Sharpe was −3.35. [Replay the decision](https://fu93.github.io/nexus-quantos/?lang=en#decision) using the information available that day.

<a name="results"></a>

### Experiments and accounts

| Run | Starting capital | Scope |
|---|---:|---|
| [Historical replay](https://fu93.github.io/nexus-quantos/?lang=en#replay) | NT$1M | 12 symbols, 74 scans, 219 sessions |
| [EMA study](https://fu93.github.io/nexus-quantos/?lang=en#study) | NT$10M per period | 2015–Nov 2025, 100 stocks selected annually, 379 unique stocks, 2,660 sessions |
| [Execution stress test](docs/BENCHMARK_REPORT.md) | NT$10M | Five stocks, two opening auction assumptions |
| [Paper account](https://fu93.github.io/nexus-quantos/?lang=en#paper) | NT$10M | Limit orders matched at a fixed close |

<details>
<summary>Replay returns, exposure and 11-period validation</summary>

**12-symbol replay · TWSE full-day share counts** · January 23–December 21, 2026. The scanner produced 333 candidates and opened 79 positions. Net P&L was NT$8,346.70 after NT$32,866.88 in charges, excluding dividends.

| Period | Strategy | TAIEX | Maximum strategy drawdown |
|---|---:|---:|---:|
| 120 shared closes · 2026-06-29 to 2026-12-21 | −1.63% | −12.18% | −4.20% |

Stock exposure averaged 5.30%, with the portfolio fully in cash on 88 closes. The strategy led TAIEX by 10.55 pp and trailed the exposure-matched index (−0.46%) by 1.16 pp. [Benchmark calculation](docs/REPLAY_CHECKS.md#how-much-of-the-comparison-depends-on-exposure)

[333 decisions](docs/site/case-decisions.csv) · [131 exits](docs/site/case-exits.csv) · [219 daily balances](docs/site/case-daily.csv) · [12 stock exclusions](docs/site/case-universe.csv)

**Opening-order study** · The fixed EMA rule lost money in all 11 periods from 2015 through November 2025. Each period starts with NT$10m. At the close, momentum ranks determine which orders receive capital, and past volume limits order size. The strategy opened 2,593 positions from 25,154 signals. The ten lowest ticker codes on each roster accounted for 7.83% of entries, down from 75.38% in the split-adjusted baseline.

| Mean per period | Net return |
|---|---:|
| **Fixed EMA · corporate actions and volume limits** | **−11.47%** |
| Rolling fit · preceding 120 sessions | −6.21% |
| TAIEX at prior-close portfolio exposure | +1.40% |
| TAIEX | +11.78% |

Portfolio returns include gross dividends and marked holdings. The benchmarks use the TAIEX price index.

**[Closing depth](docs/VALIDATION_RESULTS.md#how-deep-are-the-displayed-books)** · Across eligible stocks, 55.27% of bid or ask sides displayed fewer than 50 lots across five levels on 29 December 2026. The share rose to 57.06% on 30 December.

[Compare 24 scenarios](https://fu93.github.io/nexus-quantos/?lang=en#study) · [Methods and results](docs/VALIDATION_RESULTS.md) · [2,970 TWSE events](docs/site/auction/action_terms.csv) · [Order decisions](docs/site/auction/orders.csv) · [Daily accounts](docs/site/auction/daily.csv)

</details>

[Stock exclusions](https://fu93.github.io/nexus-quantos/?lang=en#universe-audit) · [Execution assumptions](docs/DEMO_DATA.md#replay-inputs-and-execution-assumptions) · [Stops and breaker reviews](docs/EXECUTION_REVIEW.md) · [Replay preview](docs/showcase/replay-en.png)

## System architecture

| Layer | What it does |
|---|---|
| [Market data](core/data_provider.py) | Aligns exchange sessions, prices and share units. The [financial data service](core/pit_engine.py) selects reports available on the signal date. |
| [Research](taiwan_strategy/) | Screens stocks, checks risk rules and simulates next-session fills. The [ledger](core/replay_attribution.py) reconciles cash, positions, costs and exits. |
| [Workspaces](frontend/app/) | FastAPI serves the React and TypeScript dashboard and the [trading terminal](frontend/terminal.html). The [exporter](scripts/export_demo_case.py) turns the same replay into an offline HTML case and CSV files. |

[Architecture](docs/ARCHITECTURE.md) · [Portfolio optimization](core/hrp_optimizer.py) · [Order management](core/oms/) · [Trading rules](docs/INVARIANTS.md)

## Quick start

Python 3.12 or 3.13 and Node.js 22.12+ with npm. The 12-symbol demo runs offline after installation.

**macOS / Linux**

```bash
git clone https://github.com/Fu93/nexus-quantos.git
cd nexus-quantos
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[web]"
(cd frontend/app && npm ci && npm run build)
quantos demo
```

<details>
<summary>Windows PowerShell</summary>

```powershell
git clone https://github.com/Fu93/nexus-quantos.git
Set-Location nexus-quantos
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web]"
npm --prefix frontend/app ci
npm --prefix frontend/app run build
.\.venv\Scripts\quantos.exe demo
```

</details>

Open the [dashboard](http://127.0.0.1:8501/?lang=en) or [terminal](http://127.0.0.1:8501/terminal?lang=en). Closing the demo clears its paper orders. For exchange data, run `quantos serve` and [set up the market workspace](docs/MARKET_WORKSPACE.md).

## Documentation

[Project map](docs/README.md) · [Offline demo and verification](docs/DEMO_GUIDE.md#english) · [Deployment](docs/OPERATIONS.md) · [Research notebook](examples/nexus_quantos_tour.ipynb)

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Cite this project](CITATION.cff) · [Changelog](CHANGELOG.md)

<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>Explore Taiwan’s stock market, test strategies, optimize portfolios and track paper orders.</strong></p>

<p align="center"><a href="README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=en#surfaces">Workspaces</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=en#decision">Interactive replay</a> &nbsp;·&nbsp; <a href="#chart-studio">2K charts</a> &nbsp;·&nbsp; <a href="#quick-start">Quick start</a> &nbsp;·&nbsp; <a href="docs/README.md">Project map</a></p>

<a name="four-panel-terminal"></a>

## Nexus Trading Terminal

[![TSMC price chart, market flows, financials and portfolio weights in the desktop terminal](docs/showcase/terminal-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=terminal#surfaces)

Enter `2330 FA` to see TSMC’s price history, trading flows and financial statements alongside portfolio weights. Toggle **Soft** (default) and **Classic** (shown) to change palettes while keeping the same ticker, indicators and panels. The terminal remembers the setting. Use **•••** to open more functions.

[Soft palette](https://fu93.github.io/nexus-quantos/?lang=en&view=soft#surfaces) · [Mobile terminal](https://fu93.github.io/nexus-quantos/?lang=en&view=phone#surfaces) · [Paper ticket](https://fu93.github.io/nexus-quantos/?lang=en&view=ticket#surfaces)

<details>
<summary>Taiwan market · 2,800 securities and branch activity</summary>

[![Taiwan market with turnover rankings, 20-session trends and Delta Electronics daily prices](docs/showcase/market-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=market#surfaces)

The December 24, 2026 snapshot covers 2,800 TWSE, TPEx and emerging securities. Press `/` to find a symbol, press Enter, then choose **Branches** to inspect daily buying and selling.

</details>

<a name="control-center"></a>

## Command Center

[![Command Center with strategy and TAIEX returns, daily invested weights, exposure limits and closing positions](docs/showcase/command-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=center#surfaces)

In the demo, choose **30D**, **60D** or **120D** to compare the strategy and TAIEX over the same closing dates. Hover over the chart to read each day’s returns and invested weight. The right column separates the risk limit from actual holdings. Press **Ctrl+K** (Mac **⌘K**) to find a ticker or switch workspaces.

[Compare returns](https://fu93.github.io/nexus-quantos/?lang=en#benchmarks) · [Inspect decisions](https://fu93.github.io/nexus-quantos/?lang=en&view=decisions#surfaces) · [Verify the ledger](docs/REPLAY_CHECKS.md)

<a name="chart-studio"></a>

## Technical analysis · 2K Chart Studio

[![TSMC daily candles, volume profile, trading flows and MACD, exported by Chart Studio](docs/site/2330.en.png)](https://fu93.github.io/nexus-quantos/?lang=en&symbol=2330#charts)

Enter `2330 2K` in the terminal or open **2K Chart Studio** in Command Center. Both use the same daily history. The 120-session examples end on December 21, 2026.

| Output | What to inspect |
|---|---|
| **2K PNG** | Price, volume and momentum panels. Compare TAIEX on shared closes and read foreign and investment trust flows where reports are available. |
| **Interactive HTML** | Inspect MA20/60/120, MACD and RSI on daily bars. Switch to weekly candles, re-anchor AVWAP or export the current view at 3840 × 2160. |

In the [Evergreen 2603 chart](https://fu93.github.io/nexus-quantos/?lang=en&symbol=2603#charts), the Butterfly pattern ends on October 16. The five subsequent sessions needed to confirm that pivot end on October 27. The overlay describes historical prices and has no effect on the order ledger.

[Chart Studio workspace](https://fu93.github.io/nexus-quantos/?lang=en&view=studio#surfaces) · [2330 PNG](docs/site/2330.en.png) · [2603 PNG](docs/site/2603.en.png) · [Chart logic](docs/ARCHITECTURE.md#5-technical-analysis-charts)

<a name="research-data"></a>

## Research and data coverage

| [Research · Strategy Health](https://fu93.github.io/nexus-quantos/?lang=en&view=research#surfaces) | [Data Center · Market coverage](https://fu93.github.io/nexus-quantos/?lang=en&view=data#surfaces) |
|---|---|
| [![Rolling win rate, trade Sharpe and closing equity](docs/showcase/research-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=research#surfaces) | [![Daily sessions, branch reports and filing counts by exchange](docs/showcase/data-en.png)](https://fu93.github.io/nexus-quantos/?lang=en&view=data#surfaces) |
| Follow the rolling win rate, trade Sharpe and closing equity of the 12-symbol replay. | Check indexed trading days, broker branch reports and filings by venue in the December 24, 2026 market snapshot. |
| [Compare the separate 11-period study](https://fu93.github.io/nexus-quantos/?lang=en#study) | [Market data guide](docs/MARKET_WORKSPACE.md) |

## Quick start

The offline demo includes a read-only Data Center with 12 symbols. Select a ticker to open the terminal or follow its 2K link. For exchange-wide history, [set up a market workspace](docs/MARKET_WORKSPACE.md).

Use Python 3.12 or 3.13. The full dashboard also uses Node.js 22.12+ with npm. Installation downloads dependencies. The historical demo can then run offline with the [bundled data](examples/demo_snapshot/).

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

With the full build, open [the dashboard in English](http://127.0.0.1:8501/?lang=en). Follow **Review risk checks → Check prices → Open paper ticket**. The [four-panel terminal](http://127.0.0.1:8501/terminal?lang=en) also has an English / 繁體中文 switch. Issuer names, broker branches and source documents retain their original wording.

`quantos demo` builds a private workspace and starts a separate NT$10 million paper account. Press Ctrl+C to end the session. A normal shutdown discards its orders. See [Docker, optional caching and data paths](docs/OPERATIONS.md) for details.

For your own market data, start `quantos serve` and open [Data Center](http://127.0.0.1:8501/market?lang=en#data). [Set up daily prices, financial statements, intraday feeds and branch history](docs/MARKET_WORKSPACE.md).

<details>
<summary>Direct links for a running local server</summary>

| Task | Open |
|---|---|
| Build a watchlist | [Taiwan market](http://127.0.0.1:8501/market?lang=en) · Compare sectors, trading value and valuations. Star symbols or export a CSV. |
| Check a company | [TSMC 2330](http://127.0.0.1:8501/market?symbol=2330&lang=en) · Switch between daily prices and financials. Inspect monthly sales, all three statements and filing sources. |
| Compare strategies | [Command Center](http://127.0.0.1:8501/?lang=en) · Scan signals, compare risk parity with equal weights and inspect backtests and the paper ledger. |
| Export a chart | [2K Chart Studio](http://127.0.0.1:8501/charts?symbol=2330&lang=en) · Compare daily indicators or export PNG and HTML. |
| Review a trade | [Terminal](http://127.0.0.1:8501/terminal?lang=en) · Inspect charts, size a position, review risk controls and enter a paper order. |
| Check data coverage | [Data Center](http://127.0.0.1:8501/market?lang=en#data) · Inspect feed latency, missing dates, issuer counts by quarter and download progress. |

</details>

**Offline demo** · Run `python -I -S scripts/build_offline_case.py`. Open `reports/QuantOS-demo.html` in a browser. This one file includes both languages, eleven downloadable CSVs, four original PNG charts, four interactive charts and the portfolio risk report. No dependencies are needed. [Local viewing options](docs/OPERATIONS.md#share-the-interactive-case)

## Evergreen Marine · Signal and risk review

On December 14, 2026, Evergreen Marine (`2603`) closed at NT$251.50 and triggered a medium-term buy signal. The risk engine paused long entries after a negative trade Sharpe of −3.36 over the last 20 medium-term exits, including partial sales. The 35% win rate met its threshold. [Inspect the decision](https://fu93.github.io/nexus-quantos/?lang=en#decision) before revealing subsequent prices.

[Paper order](https://fu93.github.io/nexus-quantos/?lang=en#paper) · [Replay preview](docs/showcase/replay-en.png) · [Three timed tasks](https://fu93.github.io/nexus-quantos/?lang=en#trial)

<details>
<summary>Inspect the decision and compare three order limits</summary>

[![QuantOS decision for Evergreen showing the risk check, 330 candidates and the full ledger](docs/assets/case_en.png)](https://fu93.github.io/nexus-quantos/?lang=en#decision)

[Try a paper order](https://fu93.github.io/nexus-quantos/?lang=en#paper) at the December 21 close. The simulator checks the daily price band before matching at NT$262.

| Buy one lot of 1,000 shares | Result in the historical simulator |
|---|---|
| Limit NT$260 | Within the NT$226.50–276.50 band. The limit is below the closing price, so the order stays unfilled. |
| Limit NT$270 | Fills at NT$262. Selling at the same price costs NT$1,234.02 round trip. |
| Limit NT$300 | Outside the daily band. Cash and shares stay unchanged. |

</details>

<a name="results"></a>

## Replay results

[Execution audit and changes to the results](docs/EXECUTION_REVIEW.md)

The 12-symbol scanner evaluated **330 candidates in 74 scans**. Risk controls blocked 149, the account already held 98, and four short signals lacked confirmed borrow quantities. The other 79 became positions. Partial exits produced 131 fills.

| Period | Strategy | TAIEX | Maximum strategy drawdown |
|---|---:|---:|---:|
| 120 shared closes · 2026-06-29 to 2026-12-21 | −1.64% | −12.18% | −4.21% |

Stock holdings averaged **5.30%** of equity over this window. The portfolio was entirely in cash on 88 closes. Compounding each TAIEX move at the previous close’s invested weight gives **−0.46%**. The strategy finished **10.54 pp ahead** of fully invested TAIEX and **1.17 pp behind** the exposure-matched index. The comparison assumes zero cash yield and zero index costs. Selection, execution timing and trading costs all affect the gap.

Across **219 sessions** from January 23 to December 21, 2026, the account earned **NT$7,544.44** on NT$1 million after NT$32,855.14 in charges. The replay uses closing market values and excludes dividends.

[330 decisions](docs/site/case-decisions.csv) · [131 exits](docs/site/case-exits.csv) · [219 daily balances](docs/site/case-daily.csv) · [12 stock exclusions](docs/site/case-universe.csv)

[Trace the signal count and order retries](docs/REPLAY_CHECKS.md)

### Out-of-sample validation

A separate EMA study reselected 100 stocks each year across 11 periods from 2015 through November 2025. It covers 379 distinct stocks and 2,660 sessions. Replaying the same entry and risk rules under two price conventions isolates the effect of five stock splits.

| Mean return per period | Original series | Split-adjusted series | TAIEX |
|---|---:|---:|---:|
| 11 periods · dividends excluded | −15.21% | −15.05% | +11.78% |

[Compare rules and benchmarks](https://fu93.github.io/nexus-quantos/?lang=en#study) · [Methods and results](docs/VALIDATION_RESULTS.md) · [Audit the daily accounts](docs/site/split/holdout_daily.csv)

<details>
<summary>Trade execution, costs and sensitivity tests</summary>

- **Concentration** · TSMC contributed NT$13,778.02. Removing its trades leaves −NT$6,233.58. [Rescanning the other 11 symbols](docs/DEMO_DATA.md#what-if-one-symbol-is-left-out) gives −NT$4,956.61 as the shortlist and sizing change.
- **Prices and fills** · The archived inputs give NT$7,152.54. Adjusting 0052 for its split gives NT$8,100.08. Adding the extended history and filings gives NT$7,544.44. Using exchange volumes on the archive gives NT$8,909.42. Valuing favorable gaps at the open in the published run gives NT$20,746.53. [Compare inputs](docs/DEMO_DATA.md).
- **Opening priority** · The separate [five-stock stress test](docs/BENCHMARK_REPORT.md) returns −NT$198,352.33 under day-order assumptions and −NT$143,549.73 with priority at the opening limit.
- **Execution** · The research backtest enters at the next open and prioritizes the stop when both thresholds are hit. The [paper ticket](docs/assets/replay_ticket_en.png) matches at a single close.

</details>

## Reproduce and verify

<details>
<summary>Reproduce the replay, portfolio and research reports</summary>

Run these commands from the repository root. The tour exports charts and the portfolio command generates an HTML risk report.

```bash
python scripts/export_demo_case.py --check
quantos tour --output-dir reports
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos crossover 2603 --source demo
```

Run `python -I -S scripts/verify_holdout.py` to reconcile both versions of the 11-period study. The [operations guide](docs/OPERATIONS.md) covers portfolio risk, sizing, paper accounts and deployment.

</details>

<details>
<summary>Focused verification for contributors</summary>

```bash
python -m pip install -e ".[web,dev]"
python -m pytest tests/test_quant_oms_invariants.py tests/test_demo_workspace.py tests/test_paper_ticket.py tests/test_published_case.py tests/test_portfolio_report.py -q -m "not live_data"
npm --prefix frontend/app test
```

See the [CI workflow](.github/workflows/ci.yml) for the offline suite, browser build, container checks and static audits. Tests marked `live_data` require separate market databases.

</details>

<details>
<summary>How the system works</summary>

| Layer | What it does |
|---|---|
| [Market data](core/data_provider.py) | Aligns exchange sessions, prices and share units. The [financial data service](core/pit_engine.py) selects reports available on the signal date. |
| [Research](taiwan_strategy/) | Screens stocks, checks risk rules and simulates next-session fills. The [ledger](core/replay_attribution.py) reconciles cash, positions, costs and exits. |
| [Workspaces](frontend/app/) | FastAPI serves the React and TypeScript dashboard and the [trading terminal](frontend/terminal.html). The [exporter](scripts/export_demo_case.py) turns the same replay into an offline HTML case and CSV files. |

</details>

## Explore the code

[Project map](docs/README.md) · [Benchmarks](docs/BENCHMARK_REPORT.md)

| Area | Starting points |
|---|---|
| Python research and allocation | [Strategy](taiwan_strategy/) · [Portfolio history](core/portfolio_history.py) · [HRP](core/hrp_optimizer.py) · [Notebook](examples/nexus_quantos_tour.ipynb) |
| FastAPI and React | [API](api/) · [Dashboard](frontend/app/) · [Chart export](core/chart_engine.py) · [Static case generator](scripts/export_demo_case.py) |
| Execution and accounting | [Order management](core/oms/) · [Fees](core/trading_constants.py) · [Invariants](docs/INVARIANTS.md) |
| Project | [Architecture](docs/ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [References](CITATION.cff) |

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Cite this project](CITATION.cff) · [Changelog](CHANGELOG.md)

<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>Explore Taiwan’s stock market, test strategies, optimize portfolios and track paper orders.</strong></p>

<p align="center"><a href="README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=en">Explore the demo</a> &nbsp;·&nbsp; <a href="#quick-start">Quick start</a> &nbsp;·&nbsp; <a href="docs/BENCHMARK_REPORT.md">Benchmarks</a></p>

**Interactive walkthrough** · [Review the risk decision](https://fu93.github.io/nexus-quantos/?lang=en#decision) → [Try a paper order](https://fu93.github.io/nexus-quantos/?lang=en#paper) → [Compare the research results](https://fu93.github.io/nexus-quantos/?lang=en#study) · [Preview the case](docs/showcase/replay-en.png)

[Why did 329 signals become 330? Can a retry debit cash twice?](docs/REPLAY_CHECKS.md) · [Try three timed tasks](https://fu93.github.io/nexus-quantos/?lang=en#trial)

![Taiwan market with turnover rankings, 20-session trends and Delta Electronics daily prices](docs/showcase/market-en.png)

The December 24, 2026 snapshot covers 2,800 TWSE, TPEx and emerging securities. Press `/` to find a symbol, press Enter, then choose **Branches** to inspect daily buying and selling.

<a name="four-panel-terminal"></a>

## Nexus Trading Terminal

![TSMC price chart, market flows, financials and portfolio weights in the desktop terminal](docs/showcase/terminal-en.png)

Enter `2330 FA` to see TSMC’s price history, trading flows and financial statements alongside portfolio weights. Toggle **Soft** (default) and **Classic** (shown) to change palettes while keeping the same ticker, indicators and panels. The terminal remembers the setting. Use **•••** to open more functions.

[Compare Soft](docs/showcase/terminal-soft-en.png) · [Mobile layout](docs/showcase/phone-en.png)

## Command Center

![Command Center with strategy and TAIEX returns, daily invested weights, exposure limits and closing positions](docs/showcase/command-en.png)

In the demo, choose **30D**, **60D** or **120D** to compare the strategy and TAIEX over the same closing dates. Hover over the chart to read each day’s returns and invested weight. The right column separates the risk limit from actual holdings. Press **Ctrl+K** (Mac **⌘K**) to find a ticker or switch workspaces.

## How the system works

| Layer | What it does |
|---|---|
| [Market data](core/data_provider.py) | Aligns exchange sessions, prices and share units. The [financial data service](core/pit_engine.py) selects reports available on the signal date. |
| [Research](taiwan_strategy/) | Screens stocks, checks risk rules and simulates next-session fills. The [ledger](core/replay_attribution.py) reconciles cash, positions, costs and exits. |
| [Workspaces](frontend/app/) | FastAPI serves the React and TypeScript dashboard and the [trading terminal](frontend/terminal.html). The [exporter](scripts/export_demo_case.py) turns the same replay into an offline HTML case and CSV files. |

## Quick start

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
| Review a trade | [Terminal](http://127.0.0.1:8501/terminal?lang=en) · Inspect charts, size a position, review risk controls and enter a paper order. |
| Check data coverage | [Data Center](http://127.0.0.1:8501/market?lang=en#data) · Inspect feed latency, missing dates, issuer counts by quarter and download progress. |

</details>

## Evergreen Marine · Signal and risk review

On December 14, 2026, Evergreen Marine (`2603`) closed at NT$251.50 and triggered a medium-term buy signal. The risk engine paused long entries after a 20% win rate and a trade Sharpe of −3.52 over the last 20 exits. [Inspect the decision](https://fu93.github.io/nexus-quantos/?lang=en#decision) before revealing subsequent prices.

[![QuantOS decision for Evergreen showing the risk check, 330 candidates and the full ledger](docs/assets/case_en.png)](https://fu93.github.io/nexus-quantos/?lang=en#decision)

[Try a paper order](https://fu93.github.io/nexus-quantos/?lang=en#paper) at the December 21 close. The simulator checks the daily price band before matching at NT$262.

| Buy one lot of 1,000 shares | Result in the historical simulator |
|---|---|
| Limit NT$260 | Within the NT$226.50–276.50 band. The limit is below the closing price, so the order stays unfilled. |
| Limit NT$270 | Fills at NT$262. Selling at the same price costs NT$1,234.02 round trip. |
| Limit NT$300 | Outside the daily band. Cash and shares stay unchanged. |

**Take the case offline.** From the checkout, run `python -I -S scripts/build_offline_case.py`. Open `reports/QuantOS-demo.html` in a browser. This one file includes both languages, eleven downloadable CSVs, the price charts and the portfolio risk report. No dependencies are needed. [Local viewing options](docs/OPERATIONS.md#share-the-interactive-case)

## Replay results

The 12-symbol scanner evaluated **330 candidates in 74 scans**. Risk controls blocked 149, the account already held 98, and four short signals lacked confirmed borrow quantities. The other 79 became positions. Partial exits produced 132 fills.

| Period | Strategy | TAIEX | Maximum strategy drawdown |
|---|---:|---:|---:|
| 120 shared closes · 2026-06-29 to 2026-12-21 | −1.64% | −12.18% | −4.21% |

Stock holdings averaged **5.30%** of equity over this window. The portfolio was entirely in cash on 88 closes. Compounding each TAIEX move at the previous close’s invested weight gives **−0.46%**. The strategy finished **10.54 pp ahead** of fully invested TAIEX and **1.18 pp behind** the exposure-matched index. The comparison assumes zero cash yield and zero index costs. Selection, execution timing and trading costs all affect the gap.

Across **219 sessions** from January 23 to December 21, 2026, the account earned **NT$1,999.63** on NT$1 million after NT$32,858.76 in charges. The replay uses closing market values and excludes dividends.

[330 decisions](docs/site/case-decisions.csv) · [132 exits](docs/site/case-exits.csv) · [219 daily balances](docs/site/case-daily.csv) · [12 stock exclusions](docs/site/case-universe.csv)

### Out-of-sample validation

A separate EMA study reselected 100 stocks each year across 11 periods from 2015 through November 2025. It covers 379 distinct stocks and 2,660 sessions. Replaying the same entry and risk rules under two price conventions isolates the effect of five stock splits.

| Mean return per period | Original series | Split-adjusted series | TAIEX |
|---|---:|---:|---:|
| 11 periods · dividends excluded | −15.30% | −15.14% | +11.78% |

[Compare rules and benchmarks](https://fu93.github.io/nexus-quantos/?lang=en#study) · [Methods and results](docs/VALIDATION_RESULTS.md) · [Audit the daily accounts](docs/site/split/holdout_daily.csv)

<details>
<summary>Trade execution, costs and sensitivity tests</summary>

- **Concentration** · TSMC contributed NT$13,778.02. Removing its trades leaves −NT$11,778.39. [Rescanning the other 11 symbols](docs/DEMO_DATA.md#what-if-one-symbol-is-left-out) gives −NT$5,581.46 as the shortlist and sizing change.
- **Prices and fills** · The archived inputs give NT$1,007.90. Adjusting 0052 for its split gives NT$1,999.63. Using exchange volumes on the archive gives NT$2,762.97. Valuing favorable gaps at the open in the published run gives NT$15,135.29. [Compare inputs](docs/DEMO_DATA.md).
- **Opening priority** · The separate [five-stock stress test](docs/BENCHMARK_REPORT.md) returns −NT$200,603.58 under day-order assumptions and −NT$146,213.11 with priority at the opening limit.
- **Execution** · The research backtest enters at the next open and prioritizes the stop when both thresholds are hit. The [paper ticket](docs/assets/replay_ticket_en.png) matches at a single close.

</details>

## Reproduce it from the command line

Run these commands from the repository root. The tour exports charts and the portfolio command generates an HTML risk report.

```bash
python scripts/export_demo_case.py --check
quantos tour --output-dir reports
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos crossover 2603 --source demo
```

Run `python -I -S scripts/verify_holdout.py` to reconcile both versions of the 11-period study. The [operations guide](docs/OPERATIONS.md) covers portfolio risk, sizing, paper accounts and deployment.

<details>
<summary>Focused verification for contributors</summary>

```bash
python -m pip install -e ".[web,dev]"
python -m pytest tests/test_quant_oms_invariants.py tests/test_demo_workspace.py tests/test_paper_ticket.py tests/test_published_case.py tests/test_portfolio_report.py -q -m "not live_data"
npm --prefix frontend/app test
```

See the [CI workflow](.github/workflows/ci.yml) for the offline suite, browser build, container checks and static audits. Tests marked `live_data` require separate market databases.

</details>

## Explore the code

| Area | Starting points |
|---|---|
| Python research and allocation | [Strategy](taiwan_strategy/) · [Portfolio history](core/portfolio_history.py) · [HRP](core/hrp_optimizer.py) · [Notebook](examples/nexus_quantos_tour.ipynb) |
| FastAPI and React | [API](api/) · [Dashboard](frontend/app/) · [Chart export](core/chart_engine.py) · [Static case generator](scripts/export_demo_case.py) |
| Execution and accounting | [Order management](core/oms/) · [Fees](core/trading_constants.py) · [Invariants](docs/INVARIANTS.md) |
| Project | [Architecture](docs/ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [References](CITATION.cff) |

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Cite this project](CITATION.cff) · [Changelog](CHANGELOG.md)

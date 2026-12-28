<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>Explore Taiwan’s stock market, test strategies, optimize portfolios and track paper orders.</strong></p>

<p align="center"><a href="README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=en">Explore the demo</a> &nbsp;·&nbsp; <a href="#quick-start">Quick start</a> &nbsp;·&nbsp; <a href="docs/BENCHMARK_REPORT.md">Benchmarks</a></p>

![Taiwan market with turnover rankings, 20-session trends and Delta Electronics daily prices](docs/showcase/market-en.png)

The December 24, 2026 snapshot covers 2,800 TWSE, TPEx and emerging securities. Press `/` to find a symbol, press Enter, then choose **Branches** to inspect daily buying and selling.

**Workspaces** · [Command Center](docs/showcase/command-en.png) · [Desktop terminal](docs/showcase/terminal-en.png) · [Mobile terminal](docs/showcase/phone-en.png)

<a name="four-panel-terminal"></a>

### Nexus Trading Terminal

![TSMC price chart, market flows, financials and portfolio weights in the desktop terminal](docs/showcase/terminal-en.png)

The terminal opens in **Soft**. Choose **Classic** at the top right for the bright function keys and red panel headers shown above. The browser remembers your choice. Switch while viewing `2330 FA` to compare the same candles, moving averages and financials. Use **•••** for additional functions on narrow panels.

[Compare Soft](docs/showcase/terminal-soft-en.png) · [Mobile layout](docs/showcase/phone-en.png)

### Command Center

![Command Center with strategy and TAIEX returns, daily invested weights, exposure limits and closing positions](docs/showcase/command-en.png)

In the demo, choose **30D**, **60D** or **120D** to compare the strategy and TAIEX over the same closing dates. Hover over the chart to read each day’s returns and invested weight. The right column separates the risk limit from actual holdings. Press **Ctrl+K** (Mac **⌘K**) to find a ticker or switch workspaces.

The screenshot covers June 29 through December 21, 2026. The published replay below ends one session earlier, on December 18, so its 120-day returns differ.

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

## Quick start

Use Python 3.12 or 3.13. The full dashboard also uses Node.js 22.12+ with npm. Installation downloads dependencies. The historical demo can then run offline with the [bundled data](examples/demo_snapshot/).

```bash
git clone https://github.com/Fu93/nexus-quantos.git
cd nexus-quantos
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[web]"
(cd frontend/app && npm ci && npm run build)
quantos serve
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
.\.venv\Scripts\quantos.exe serve
```

</details>

### First visit to Taiwan market

1. Open [Data Center](http://127.0.0.1:8501/market?lang=en#data). Choose **Load 21 days** for a quick start or **Load 250 days** for a full trading year. Initial downloads can take over an hour. Keep the server running when closing the panel. Restarting a stopped download reuses verified daily reports.
2. Choose **Update filings & sales** after the first job finishes. Counts include issuers with income, balance sheet and cash flow statements for the same venue and quarter. Emerging companies often report twice a year. Monthly sales have a separate date. Income and cash flows are year to date.
3. Search for 2330 and move the chart cursor across 21, 60, 120 or 250 sessions. TWSE and TPEx prices are unadjusted. Emerging stocks show last trades and daily averages. Open **Previous venue** for a dated table of verified pre-transfer prices. The cursor distinguishes a missing daily report, an absent symbol and a listed row with no published price. Indicators use the continuous series on the current venue.
4. In Data Center, choose **All markets · Latest day** or **All markets · Five days**. Each session uses its own TWSE, TPEx and ESB roster. The coverage table shows verified symbols against symbols with a published price. For a smaller download choose the selected listed or OTC symbol, or **ESB · Five days** for the entire emerging board.
5. For new ESB listings, check the listing date and first month to track. **Update filings & sales** looks for an exact issuer match across markets. The latest cumulative revenue stays labelled with its reporting period.

To download prices and statements from the command line, use the commands below. Run them in sequence. Use `quantos serve --offline` to browse saved data.

```bash
quantos sync --type market --limit 250
quantos sync --type statements --limit 8
```

<details>
<summary>Intraday feeds, trade subscriptions and branch history</summary>

**Intraday quotes** · With the board open, TWSE MIS and [cnYES](https://www.cnyes.com/twstock/2330) poll and retry independently. Selected and watched symbols take priority as the rest rotate through batches. MIS supplies trade times and depth. cnYES supplies timestamped snapshots. The board compares times and cumulative volumes per symbol. Quotes up to 30 seconds old appear in Recent. Earlier quotes expire after five minutes, revealing dated closes or ESB statistics. See each provider's latency in Data Center and select a row to check its actual time and source. Set `QUANTOS_CNYES=0` to disable cnYES or set `QUANTOS_FUGLE_API_KEY` for [Fugle snapshots](https://developer.fugle.tw/docs/data/http-api/snapshot/quotes/), then restart.

**Streaming** · On localhost, the board opens an SSE connection at `/api/market/taiwan/stream`. A baseline is followed by changes and expirations. cnYES batches cover up to 300 symbols and shrink on failure. Data Center separates snapshot coverage from trade subscriptions. Several trades may occur between public snapshots.

For an existing [Fugle trades entitlement](https://developer.fugle.tw/docs/data/websocket-api/market-data-channels/trades/), set the server-side API key above and `QUANTOS_FUGLE_TRADES_PER_CONNECTION` to enable regular-session prints. Set `QUANTOS_FUGLE_TRADE_CONNECTIONS` (default 1) within your account limits. Tabs share subscriptions, prioritizing the first selection. The tape checks channel acknowledgements, deduplicates serials and flags gaps in cumulative volume.

**Branch history** · TWSE and TPEx rankings from SinoPac and Yuanta show up to 15 branches per side in board lots. When the published order differs from sorted net lots by one lot, the chart shows the original sequence only if both sites match row by row. For ESB, both bought and sold shares in the [TPEx daily report](https://www.tpex.org.tw/zh-tw/esb/trading/info/historical/day.html) must match that session’s on-system volume. Pre-transfer ESB records appear separately. Choose the 250-session chart and browse the branch calendar by date to see published reports and gaps on priced days. Share reports are available on localhost.

Use `quantos sync --type branches --limit 1` for one session or set a range of 1–250 sessions. Add `--codes 2330,6488,1260` to narrow the selection or `--date YYYY-MM-DD` to set the last session. Data Center offers 250-session jobs for one symbol, ESB or all markets. Use `quantos sync --type branch-esb --limit 250` for ESB alone. Listed and OTC rankings require a request per symbol per session, so a full year can take weeks. Reruns reuse verified records. To import a licensed [FinMind](https://finmind.github.io/tutor/TaiwanMarket/Chip/) TaiwanStockTradingDailyReport, first load the daily market reports for that date. Run `quantos sync --type branch-shares --date YYYY-MM-DD --branch-file report.parquet`. Omit the file to use a server-side `QUANTOS_FINMIND_TOKEN` with a subscription covering the full-market file.

**Browse by symbol** · Press `/` to search and Enter to open the first result. The small charts show 20 sessions with gaps for missing closes. Select **Branches** for daily buy, sell and net lots. The live bar counts symbols with quotes aged 0–30 seconds and distinct symbols seen within that age range since this connection opened. A reconnect resets the second count. Trade subscriptions and prints have separate counters.

**Backfill by date** · Run `quantos sync --type market --limit 250`, then `quantos sync --type branch-archive`. The second command verifies a pinned [public archive](https://github.com/sky721001-afk/srar01/tree/1833ecd18423f0a1c85d2485cb6fab62cbfa2fe9/data/branch) by SHA-256 (about 544 MiB, ending 2026-12-24). Add `--branch-file path/to/archive.zip` to reuse the download. Run `quantos sync --type branch-gaps --limit 250` to request only missing priced sessions.

The local archive view matches the symbol, date, venue and indexed volume. It shows rounded lots by published name. Branch IDs, full share totals and original ranks are unavailable in this source. Direct reports take precedence. Name-only records stay out of signals and backtests. Check source terms before redistribution.

</details>

### Build a research workspace

The dashboard and terminal candles can read indexed exchange reports directly. When the entire basket lacks research histories, terminal allocation uses continuous unadjusted closes from those reports. The revenue panel can display downloaded filings. Detailed charts, screens and paper orders validate their own inputs separately.

**First run with public quotes** · Run `quantos sync --type history --codes 2330,0050` before `quantos serve --offline`. To allow online quote requests, use `quantos serve`. Both bind to the loopback interface by default. Compare the closing dates, prices and share counts with [the terminal](http://127.0.0.1:8501/terminal?symbol=2330&lang=en). See [Load chart history](docs/OPERATIONS.md#load-chart-history) for OTC stocks, TAIEX and historical cutoffs.

**Screen a stock** in your own workspace. The first command downloads public data. The second checks nine inputs locally. Both preserve your saved list.

```bash
quantos sync --type screen --codes 2317
quantos scan --check --codes 2317
```

After the required checks pass, run `quantos scan --offline --codes 2317` to replace the saved list. On Overview, choose **Check data before screening** to distinguish required inputs, optional points and risk checks. Read the [scan results](http://127.0.0.1:8501/decision?summary=1&lang=en) to see why a symbol dropped out. All nine checks can pass and the strategy can still set the paper allocation to 0%. [Multiple symbols and retries](docs/OPERATIONS.md#screen-ordinary-shares)

For a closer look, run `quantos sync --type quality --codes 2317` and `quantos sync --type sectors` before the scan. For shortlisted stocks, open **Inputs** and expand the rows under **Score breakdown** to check the financial comparisons and count how many industry peers traded above their 20-day average. See [quarterly results and industry breadth](docs/OPERATIONS.md#check-quarterly-results-and-industry-breadth) for sources, timing and limits.

## Evergreen Marine · Signal and risk review

On December 14, 2026, Evergreen Marine (`2603`) closed at NT$251.50 and qualified for a medium-term buy. Four of the last 20 exits for that horizon were profitable. The 20% win rate and −3.52 trade Sharpe each triggered a pause on new longs. A separate bear-market rule also blocked the trade.

[![QuantOS decision for Evergreen showing the risk check, 329 candidates and the full ledger](docs/assets/case_en.png)](https://fu93.github.io/nexus-quantos/?lang=en#decision)

[Start at the signal date](https://fu93.github.io/nexus-quantos/?lang=en#decision) and reveal the next closes when you're ready. Then [try a paper buy](https://fu93.github.io/nexus-quantos/?lang=en#paper) on **December 21**. The prior close was again NT$251.50. The new close was NT$262.

| Buy one lot of 1,000 shares | Result in the historical simulator |
|---|---|
| Limit NT$260 | Within the NT$226.50–276.50 band. No fill at the close. |
| Limit NT$270 | Fills at NT$262. Selling at the same price costs NT$1,234.02 round trip. |
| Limit NT$300 | Outside the daily band. Cash and shares stay unchanged. |

The [static case](docs/site/index.html) works offline from a checkout. It plays back 15 recorded outcomes from the paper broker. The local app accepts your own prices and sizes, checks your available balance and positions, and records the result. Both use historical data. Neither demo places a live order.

**Take the case offline.** From the checkout, run `python -I -S scripts/build_offline_case.py`. Open `reports/QuantOS-demo.html` in a browser. This one file includes both languages, eleven downloadable CSVs, the price charts and the portfolio risk report. No dependencies are needed. [Local viewing options](docs/OPERATIONS.md#share-the-interactive-case)

### Replay the historical case locally

Stop the server and run `quantos demo` to load the bundled case.

**Python only** · Skip the npm lines. `quantos demo` opens the [closing report](http://127.0.0.1:8501/?lang=en) with charts, CSV export and an independent paper ticket. Run `quantos tour` for a command-line walkthrough. In your own workspace, `quantos serve --offline` opens a compact home page that reads up to four imported instruments. Use **Check local files** after an import.

With the full build, open [the dashboard in English](http://127.0.0.1:8501/?lang=en). Follow **Review risk checks → Check prices → Open paper ticket**. The [four-panel terminal](http://127.0.0.1:8501/terminal?lang=en) also has an English / 繁體中文 switch. Issuer names, broker branches and source documents retain their original wording.

Open the [closing report for 2603](http://127.0.0.1:8501/decision?lang=en#2603) to see the nine ordinary shares with matching closing dates. Compare daily and weekly bars, inspect missing inputs, or take the report offline with **Export**. The demo keeps every name on watch. Select **Terminal** to carry the symbol into the workspace.

In the terminal, enter [`2603 CB`](docs/OPERATIONS.md#compare-convertible-exposures) and choose **Try at par · 365d**. Change the holding from ten bonds to one to see how board lots affect residual exposure. The example uses a dated stock close and hypothetical bond terms.

`quantos demo` builds a private workspace and starts a separate NT$10 million paper account. Press Ctrl+C to end the session. A normal shutdown discards its orders. Use `quantos serve` for your own workspace. See [Docker, optional caching and data paths](docs/OPERATIONS.md) for details.

## Read the results

[![Closing equity and TAIEX over the same 120 trading dates, with the flat period highlighted](docs/assets/replay_overview_en.png)](docs/assets/replay_overview_en.png)

| Experiment | Starting point | Result after costs |
|---|---|---|
| Dashboard scanner · 12 symbols | NT$1 million, Jan 23–Dec 21, 2026 | **+NT$1,999.63** across 219 sessions, including NT$32,858.76 in charges |
| Same strategy · last 120 shared closes | Both series rebased on June 26, ending Dec 18 | **−1.50%** vs **−13.76%** for TAIEX. Maximum strategy drawdown **−4.21%** |
| [Five-stock EMA stress test](docs/BENCHMARK_REPORT.md) · circuit breaker disabled | NT$10 million, Jan 23–Dec 21, 2026 | **−NT$200,603.58** after NT$315,012.58 in charges. Assuming opening priority gave −NT$146,213.11 |

**Win rate, payoff ratio and net return** · The strategy won 67.09% of closed positions and returned 0.20% after costs. Enter `ATTR` in the terminal or run `quantos bport --source demo`. The 132 exits closed 79 positions. Of those, 53 were profitable. The average gain was about half the average loss. Fees, taxes and fixed slippage accounted for 94.26% of gross profit after modeled price impact. TSMC (`2330`) contributed NT$13,778.02. The other securities lost NT$11,778.39 combined. Enter `RISK` to [inspect the full 219 closes](docs/OPERATIONS.md#reconcile-a-replay). The deepest decline was 8.78% from June 3 to August 21.

**Stock contributions and sensitivity analysis** · Subtracting TSMC's trades leaves a loss of NT$11,778.39. [Rescanning the other 11 symbols](docs/DEMO_DATA.md#what-if-one-symbol-is-left-out) lost **NT$5,581.46**. Three new candidates entered the shortlist and nine shared candidates had different decision reasons. [Try each exclusion](https://fu93.github.io/nexus-quantos/?lang=en#universe-audit) or [download all 12 runs](docs/site/case-universe.csv).

**Average equity exposure was 5.65%**, measured as the daily share of account equity invested in stocks. The portfolio held cash only on **87 of 120 shared closes**, including every close from October 13 onward. Low exposure limited losses as the index fell, so relative performance reflects both allocation and stock selection. Both samples exclude dividends. Historical returns do not predict future performance.

**What changed the result?** Putting ETF `0052` on a consistent 7-for-1 split basis raised net profit from NT$1,007.90 to **NT$1,999.63**. Using full-day TWSE volumes gave NT$2,762.97. Crediting favorable overnight gaps at the open instead of capping them at the target, with the original volumes, gave NT$15,139.88. That last change alone dwarfs the reported profit. [Reproduce the five runs and audit the fills](docs/DEMO_DATA.md).

### Would the EMA rule have worked on a different universe?

**It lost money in all 11 periods.** From 2015 through November 2025, the prior year's last trading day determined the next 100-stock roster. Across 379 distinct stocks and 2,660 sessions, the fixed rule averaged **−15.30%** net per block. TAIEX averaged **+11.78%**, or **+2.64%** with the same lagged exposure. Fitting each year's parameters on the preceding 120 sessions still lost **6.16%** on average.

**After five stock splits are accounted for**, the fixed rule averaged **−15.14%** per period and lost money in all 11 periods. The same input histories and rosters produced both accounts. [Inspect the split adjustments](docs/VALIDATION_RESULTS.md#split-adjusted-replay) · [Compare daily balances](docs/site/split/holdout_daily.csv) · [Reconcile execution costs](docs/site/split/holdout_fills.csv)

[Compare rules, years and benchmarks](https://fu93.github.io/nexus-quantos/?lang=en#study) · [Read the protocol and results](docs/VALIDATION_RESULTS.md) · [Inspect all daily balances](docs/site/holdout_daily.csv)

Run `python -I -S scripts/verify_holdout.py` from a source checkout to audit the published numbers without installing dependencies. Both versions start each period with fresh capital and end in a partial year. Only the second applies the five documented splits. Both exclude dividends.

### Verify a claim

- **Trace the 329 decisions.** The [scanner](scripts/seed_demo_snapshot.py) ran 74 times. Risk checks blocked 148 candidates, 98 already had positions and 4 short signals lacked dated borrow quantities. The [backtest](taiwan_strategy/backtest/engine.py) opened 79 positions and recorded 132 exits, including partial sales. Export decisions, daily sessions and fills from the [local app](http://127.0.0.1:8501/signals?symbol=2603&lang=en) and check their run IDs. Match exits to decisions by symbol and signal date within the same run.
- **Data updates and date alignment** · The bundle is dated December 22. The original published case had 7 of 12 symbols on December 21 and TAIEX through December 18. The installed demo now includes all 12 closes and TAIEX through December 21. The final scan still returned zero signals. The index sample has closes only, so index ATR is unavailable. The [equity service](api/services/equity_service.py) compares only shared dates using cash plus marked holdings.
- **Inspect a fill.** The research backtest enters at the next open with modeled impact. A same-bar stop takes priority over a target. The separate [paper ticket](docs/assets/replay_ticket_en.png) matches at one observed close. It models no intraday queue. The [risk gate](core/oms/risk_gate.py) and [broker](core/oms/router.py) recheck each submission.

## Reproduce it from the command line

The following commands run from the repo root in the Python environment above. The tour and portfolio example need no Node.js build.

```bash
python scripts/export_demo_case.py --check
quantos tour --output-dir reports
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos crossover 2603 --source demo
```

The first command replays the published data in a temporary directory. The tour runs the separate stress test and writes PNG and interactive HTML charts. The HRP example allocates over 120 returns calculated after aligning closing dates. Add `--source demo` to force the bundled sample if you already have a local cache.

The final command [traces two moving-average trades](docs/OPERATIONS.md#trace-a-moving-average-crossover). Each buys one lot at the next open. Add `--json` to inspect the fees and marked equity for every session.

To see how a setup becomes a position, run `quantos macd 2603 --source demo --as-of 2026-05-06`. Advance to May 7 and [trace the opening fill](docs/OPERATIONS.md#audit-a-macd-setup).

[Inspect the portfolio report](https://fu93.github.io/nexus-quantos/portfolio.html?lang=en) or open `reports/portfolio.html` offline. This separate example rebalances daily to 30% TSMC, 30% Evergreen and 40% cash. From September 18 to December 18, 2026 it lost 2.33% with 22.41% annualized volatility. The TAIEX price index lost 18.53%. Both exclude dividends, fees and taxes.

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

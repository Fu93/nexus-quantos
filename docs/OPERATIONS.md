# Nexus QuantOS operations

## 1. Pick the right entry point

| Goal | Command or file | Where state lives |
|---|---|---|
| Inspect the case without dependencies | [GitHub Pages](https://fu93.github.io/nexus-quantos/) or open `docs/site/index.html` in a checkout | Static observations and recorded paper outcomes in `docs/site/case.js` |
| Try the dashboard and paper broker | `quantos demo` | A private temporary session with its own database and in-memory paper account |
| Reproduce the five-stock stress test | `quantos tour --output-dir reports` | Temporary input workspace. PNG and HTML go to the chosen output directory. |
| Run with your own input data | `quantos serve` | Your configured workspace. Defaults to `127.0.0.1:8501` and can request market data. |
| Inspect only downloaded quotes | `quantos serve --offline` | Same local workspace. Blocks outgoing Python socket connections and disables web-triggered background jobs. |

The [quick start](../README.md#quick-start) covers a fresh clone on macOS, Linux and Windows. Run the commands below from the repository root in the same Python environment. To change the dashboard, rebuild the React app and restart the demo so its temporary copy includes the new frontend.

```bash
npm --prefix frontend/app ci
npm --prefix frontend/app test
npm --prefix frontend/app run build
quantos demo --host 127.0.0.1 --port 8501
```

For the Python-only demo, skip npm. With the web extras installed, `quantos demo` opens the closing report at the site root when a dashboard build is absent. Choose **Open paper ticket** to practice with the selected stock. The link back retains the original symbol. An exported HTML file is read-only.

After building the dashboard, open [Overview](http://127.0.0.1:8501/?lang=en). Press Ctrl+C to stop. Everyone using the same demo server shares one simulated account. Start separate local instances on different ports for independent trials. A hard kill or power loss can leave a directory named `quantos-demo-*` under the system temporary directory. A new launch creates its own directory and does not reuse the old paper account.

On first launch, a regular server initializes the missing default `strategy.db` with empty tables. No positions or fills are imported. Keep a backup of an existing workspace. A custom database path must point to a provisioned database. Use `--host` only if you intend to change the bind address. A non-loopback address requires `QUANTOS_API_TOKEN`.

The offline switch applies to this server process, including development reload workers. Other commands in a separate shell such as `quantos sync` still use the network. It does not provide an operating system sandbox. An installed wheel, an offline server and a historical demo skip the local pytest probe. CI results are in GitHub Actions.

The market overview refreshes on request. Concurrent requests share one result per server process for 15 seconds. A first request after expiry waits for the data provider. Importing the router or leaving the server idle does not poll for quotes.

In a regular workspace the TWSE Market Information System (MIS) quote has its own 60-second cache. The screen shows the exchange date, which can precede today's date. The price comes from `z` and the percentage requires a valid previous close in `y`. The MIS turnover label uses `staticObj.tz` from the matching session of [the TSE summary](https://mis.twse.com.tw/stock/data/mis_ohlc_TSE.txt). It can differ from [TWSE's after-trading total](https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date=20261224&response=json). Timestamps and share counts never supply monetary turnover.

If the index feed fails, the overview can show a dated TAIEX close. A market regime inferred from the 0050 ETF is labelled separately. The ETF price cannot supply index points. Missing quotes, percentages and exposure limits are left blank. The demo keeps the bundled closing observations and does not call MIS.

### Load chart history

For a first run with public data, use a regular workspace with network access. Run the import commands before starting the server. Open [the 2330 chart](http://127.0.0.1:8501/terminal?symbol=2330&lang=en) and compare the date and price with the command output.

```bash
quantos sync --type history --codes 2330,0050
quantos sync --type index --months 3
quantos serve
```

Use `--date 2026-12-24` for a specific completed trading day. The default is the latest eligible session after 14:00 Taipei time. The date limits the import, leaving any newer cached sessions in place. To inspect a historical cutoff in isolation, use a separate clean workspace.

- `history` takes one or more NT dollar securities. Listed stocks use TWSE [STOCK_DAY](https://www.twse.com.tw/zh/trading/historical/stock-day.html) by month. For OTC stocks, batch codes in one call, for example `quantos sync --type history --codes 6488,8299 --months 2`. The [TPEx monthly report](https://www.tpex.org.tw/zh-tw/mainboard/trading/info/stock-pricing.html) rounds to lots. QuantOS reads one daily report per session and checks the share and trade totals. Allow several minutes. The counter tracks reports. If a connection drops, repeat the command on the same Taipei date. QuantOS checks compressed reports in `data/tw_cache/.history-pending/` against the same dates, units and totals before reuse. After publication it discards these checkpoints. A later run fetches revisions from the exchanges.
- `--months` includes the target month through the selected date. Stocks default to 3 months and accept 1–14. The index defaults to 14 months and accepts 1–60. Charts require 20 traded bars. A halt, a recent listing or a change of venue can leave an incomplete window. Try a shorter period that starts after the change.
- A listing with `K` or `C` as the sixth ETF code character settles in foreign currency and trades in 100-unit lots. It remains searchable. The TWD chart, allocation and paper ticket decline these quotes with `UNSUPPORTED_QUOTE_CURRENCY`. An ETF with overseas constituents can still trade locally in TWD.
- Prices are raw and volume is in shares. Review corporate actions before computing returns. A missing report, an unverified currency or a calendar gap stops publication. The importer preserves other verified sessions and refuses to mix adjusted or provider volumes with exchange records. Use a separate workspace if you already have a different series. Publication is atomic per file. A disk error identifies the symbols written so far.
- `quantos sync --type quote` imports a single market session and extends compatible caches. A single report can supply a closing observation. It cannot initialize a verified price history, authorize a simulated fill or establish a scan result by itself.

If the server is already running, choose **Reload chart** after the import. Cached histories may take up to a minute to refresh. The demo remains isolated. Neither offline nor demo mode downloads reports.

### Screen ordinary shares

Use a normal research workspace. The fixed historical demo stays separate. Begin with one local-currency common stock, or pass comma-separated TWSE and TPEx codes such as `2330,2317,6488`. ETFs are supported in `history`.

```bash
quantos sync --type screen --codes 2317
quantos scan --check --codes 2317
```

Only the first command goes online. It requests the latest completed session, five calendar months of TAIEX and share prices, cumulative EPS, three months of revenue, five sessions of institutional trades and both exchanges’ attention and disposition notices. Run after 14:30 Taipei time and allow several minutes for OTC stocks. Exchanges can publish individual reports later. Each verified source is saved independently. If a step fails, use the printed retry command, then repeat `--check`. Neither command replaces the saved list.

When `screen` needs TPEx prices it checks any paired exchange reports already imported for those dates. It reuses a session only if the venue, share units, row counts and all five price and volume fields match for every requested OTC stock. Older reports that certify only the close and volume require a new download. After an interruption, `quantos sync --type history --codes 6488 --months 5 --reuse-reports` checks both these reports and the same-day checkpoints before fetching the remaining dates. Omit `--reuse-reports` to request the stock history directly from the exchange.

**Read the checklist** on the Overview page under **Check data before screening** or in the shell. Both show the same nine checks.

| Group | What is verified | Meaning of a gap |
|---|---|---|
| Required | 60 consecutive sessions, the closing quote and trading units, matching price and share count, and the expected EPS period | `--check` exits with a nonzero status. A reported loss or zero EPS counts as an observation and can fail the profitability screen later. |
| Optional points | Six TAIEX closes for a five-session return, year-over-year revenue growth and five sessions of net institutional trades | A missing factor adds no points. The report distinguishes missing observations from zero values. |
| Risk inputs | 65 consecutive TAIEX sessions for market risk and four exchange lists for the latest close | Review data gaps before interpreting any paper allocation. A complete set can still trigger a risk limit. |

Once the inputs are ready, run the screen. A completed run replaces the saved list, even if no stock qualifies. `--offline` prevents automatic downloads.

```bash
quantos scan --offline --codes 2317 --view pro
quantos serve --offline
```

If the server is already running, skip the last command. Open [scan results](http://127.0.0.1:8501/decision?summary=1&lang=en) for stage counts and exclusions. Open the [decision report](http://127.0.0.1:8501/decision?lang=en) for retained symbols with matching chart data. A high research score can coexist with a 0% allocation. The screen never submits an order.

### Share the interactive case

From a source checkout, build a single HTML file in a dedicated directory. The builder uses only Python's standard library and the published case files. It reads no account state or credentials.

```bash
python -I -S scripts/build_offline_case.py --out reports/walkthrough/index.html
```

Open `reports/walkthrough/index.html` in a browser. It includes eleven CSV tables, four original PNG charts and their interactive HTML counterparts, the portfolio report and both languages. The paper controls replay recorded outcomes. GitHub links and the installation commands require a network connection.

If the browser blocks local files, run `python -m http.server 8503 --bind 127.0.0.1 --directory reports/walkthrough`, open [the local case](http://127.0.0.1:8503/) and stop the server with Ctrl+C. Serving this directory keeps unrelated files outside the web root.

### Check quarterly results and industry breadth

To add the optional evidence shown under **Additional research**, run these commands before screening. Skip the first two if the values are already shown. Each download is independent. The last two commands read local files and leave the saved selection intact.

```bash
quantos sync --type quality --codes 2317
quantos sync --type sectors
quantos scan --check --codes 2317
quantos sector 2317 --offline
```

**Quarterly results.** The import retrieves three or four sets of [MOPS](https://mops.twse.com.tw/) statements per issuer, including the prior cumulative amounts needed to isolate three quarters. Expect 9 to 12 requests per stock. All amounts in the extract under `data/quality_filings/<code>/` are NT$ thousands. The import keeps prior observations. If a value conflicts, compare the two filings and their units before replacing any local copy.

Annualized ROE uses four times quarterly profit divided by average opening and closing equity. When parent equity is reported, use profit attributable to the same owners. The nine checks are a quarterly variant. They use period-end assets, long-term borrowings and ordinary share capital. The report shows each comparison only when the issuer, scope, periods, both ROEs and the total reconcile. The check count is a financial result. Zero can be a complete observation.

**Industry breadth.** The import reads monthly revenue classifications and up to 21 consecutive sessions of daily exchange reports for both markets. Allow several minutes on the first run. Run it again to resume at any missing or inconsistent date. The denominator for breadth includes only firms with all 20 closes. The five- and twenty-session comparisons use their own matched stock and TAIEX samples. Returns use unadjusted closes and omit distributions. Reported turnover is independent of closing price times shares.

Both imports accept `--date YYYY-MM-DD`. The calendar uses filing deadlines as a proxy for availability and the archives may contain later revisions. The optional data can change the research score and its coverage. A successful import does not imply the company will be shortlisted.

**Read the results.** Run `quantos scan --offline --codes 2317 --view pro` to replace the saved screen. For a retained company, open **Inputs** and under **Score breakdown** expand the quarterly and industry rows. **Points earned** shows the separate momentum calculation, which always uses 110 possible points. In a 2026-12-24 check for 2317, 59.52 points rounded to 54.1 out of 100 even with all 110 points covered. A dash and a measured zero earn the same credit but have different coverage.

### Check filing coverage and resume an import

Use **Operations → System, ML & Data Health** to compare ROE coverage with quarterly score coverage. The denominator comes from the demo price list, the tracked issuer directory or local price files. The counts use the latest filing window available at the cutoff. Zero is valid. An older quarter, a later quarter or a score outside 0–9 cannot fill a gap.

From a source checkout, `python -m core.fundamentals_backfill --status --dry-run` reports local coverage without writing files. A provider run with `--dry-run` may still make network requests. The resumable MOPS and FinMind importers recheck both series before skipping an issuer and reread both files under a shared lock before writing. Conflicting source values are counted in `kept_existing` and leave the original observations in place.

If the process stops between file replacements, rerun the same command to complete any missing series. A damaged or disputed cache needs a verified copy or a source reconciliation before resuming. The importer leaves the damaged file in place.

### Trace a valuation to the market close

In a regular workspace with closing prices, run the following commands after both exchanges have published their latest reports. The first command is optional. It lets the importer match institutional trades to the same session.

```bash
quantos sync --type chip
quantos sync --type valuation
quantos sync --type quality --codes 2317
quantos serve --offline
```

Open the [terminal](http://127.0.0.1:8501/terminal?symbol=2317&lang=en), enter `2317 DES` and check the closing window, multiples date, industry classification and filing month. A zero cash yield is a reported value. Dashes mark an unavailable measure, including an unquoted P/E. Expand **Financial checks** to inspect all nine comparisons and reproduce annualized ROE from the reported amounts in NT$ thousands. This panel requires three consecutive statements that reconcile to the stored ROEs and score.

`valuation` accepts only the latest closed session. A missing board or a report for the wrong day stops the update. Company lists carry separate publication dates, which may be later than the trading session. A later classification cannot establish an issuer's earlier industry. Institutional net shares remain empty without a matching verified daily row. Run `valuation` again after importing `chip` if you need that column.

### Reconcile market breadth

Run `quantos sync --type breadth` in a research workspace to download one closed session from TWSE and TPEx. Omit the date to use the latest eligible session after 14:00 in Taipei. Use `quantos sync --type breadth --date 2026-12-23` to check a specific date. Open **MAP** in the terminal to see the latest stored session, which can be later than a historical import. The terminal lists advances, declines, unchanged closes and exclusions for each board.

For 23 December 2026 the exchange reports give these counts.

| Board | Advances | Declines | Flat | Excluded |
| --- | ---: | ---: | ---: | ---: |
| TWSE | 187 | 830 | 56 | 18 |
| TPEx | 218 | 591 | 50 | 41 |

The advancing share was **405 ÷ 1,826 = 22.18%**. TWSE supplies the stock column and limit counts. TPEx uses four-digit ordinary shares including 7xxx. No trade, no comparable quote and TPEx corporate actions without a numeric change are excluded. Both files must pass the [paired market checks](INVARIANTS.md#closing-prices-volumes-and-the-index).

A missing board or a wrong session returns an error and leaves the previous dated observation intact. Older rows that dropped 7xxx stocks require a fresh import. A blank large-cap comparison means the original import lacked a complete same-session comparison. Load eligible custody and closing records first, then import breadth again to update it. The breadth and derivatives factors can each reduce the decision card’s risk budget. A strong reading cannot raise the previous cap.

### Check monthly revenue

`quantos sync --type revenue` imports the latest OpenAPI reports. Use `quantos sync --type revenue --months 3` to fetch dated [MOPS T21](https://mops.twse.com.tw/) CSVs for both markets. The screen uses this second form. Up to 24 months are available. Add `--date 2026-12-24` to evaluate the filing calendar at an earlier close. A report for November is eligible from December 10 under the cutoff model. The archive can include later revisions.

Each row is checked against its reporting period and comparison amounts before the batch is written. MOPS publishes NT$ thousands. The revenue panel (`2317 REV`) shows NT$ millions. A zero comparison amount leaves the growth rate empty. Negative bases use the absolute value of the earlier amount.

The screen can score the latest year-over-year change on its own. The decision card’s revenue score also requires the previous month’s annual growth and the latest monthly change. Check the dates in the panel if the two coverage figures differ. The score is descriptive and depends on the available history.

### Test a wheel from a clean source checkout

Run the npm build first if the wheel should include the Command Center. Build in a fresh checkout to avoid stale files under `build/`. The commands below assume Bash, Python 3.12 or 3.13 and an empty `dist/`. The client is a new virtual environment.

```bash
python -m pip wheel --no-deps -w dist .
python -m venv .wheel-client
wheel=(dist/nexus_quantos-*.whl)
.wheel-client/bin/python -m pip install "${wheel[0]}[web]"
.wheel-client/bin/python -I scripts/check_installed_demo.py --full
```

Omit `--full` for the Python-only build. This check runs the installed CLI from a temporary directory. It exercises risk, allocation, the tour, the local server and the paper account without relying on the checkout. The coverage gate for the full offline test suite is 55%.

### Closing report and interactive paper account

Open the [closing report](http://127.0.0.1:8501/decision?lang=en#2603) after starting the server. In a regular workspace the report follows the latest completed scan. A scan with no candidates clears the previous list. In a disposable demo with no scan the server can build a read-only watchlist from the bundled archive. The report includes only ordinary shares matching the latest observed close. Download the interactive HTML to keep the entire watchlist, or download CSV for the selected stock. Review the contents before sharing a report built from your own inputs.

The [order ticket](http://127.0.0.1:8501/terminal?view=ems&lang=en&symbol=2603) uses a simulated account. In a regular workspace, refresh the stock's raw daily bars through the latest settled session. A bar becomes eligible at 14:00 Taipei time. A stale chart can still be useful for research. It cannot price an order. The demo replays the last available pair of traded closes for each security.

- `GET /api/terminal/paper-quote/{code}` reads the two consecutive closes on the resolved board, checks ticks and returns an account-specific purchase limit. This read creates no orders. MAX uses the limit, including fees and position restrictions.
- `POST /api/terminal/order` reads the closes again. The browser sends `quote_date`, `prev_close` and `observed_close` so the server can detect revisions. The server chooses the reference and fill price. If a date or price has changed, reload the security and review your draft.
- A market order or a limit that crosses the close simulates an immediate fill at that close, subject to risk checks. A lower buy limit or higher sell limit is rejected. The ordinary-share band uses the preceding close as a proxy for the opening reference. Special reference prices, opening auctions, odd-lot books and intraday queues are outside this model.
- The demo shows a round-trip cost at the selected close until the first fill. It then reconciles the current server session from opening cash through every receipt, including orders in other tabs. Commissions and taxes are rounded to cents on each side, with half cents rounded up. A purchase exchanges cash for a position, so use account equity to assess performance. If the cash statement is unverified, use **Refresh** under **Paper orders** to fetch both sides again.
- The account counts a result when the entire position closes, including commissions and taxes on all fills. Two consecutive net losses cut entry limits to 60%. Three consecutive losses start a 24-hour pause on new exposure. Each additional consecutive loss starts a new 24-hour pause. Check the ticket for the expiry in Taipei time. You can still reduce or close existing positions. When the pause ends, the reduced limit remains until a trade breaks the loss streak.
- If the browser misses a reply, check **Paper orders** before sending another instruction. The same tab retains a pending `request_id` for an identical draft in the same `paper_session`. Reload recovery requires session storage. A confirmed receipt clears the key. A changed quantity, limit, symbol or quote creates a separate instruction. Another tab can create a separate order.
- For API retries, keep the original ticket, the account's `paper_session` and a unique `request_id` of 8 to 96 ASCII letters, digits, hyphens or underscores, starting with a letter or digit. The endpoint returns the original receipt for a matching retry and rejects a changed instruction under that key. After a server restart, review the new account. Never resend an unresolved instruction with a new identifier until you reconcile it.
- Use the order ID to inspect the limit, verified close, fill and cash movement. **Export all CSV** includes all pages of the current history. For staged orders the cash columns describe submission. Check the current status for a later cancellation. Keep your export before stopping the server. The terminal's order history and retry keys live in one server process, separate from the scheduled strategy ledger.
- In a regular workspace, TWAP, VWAP and iceberg orders reserve resources at the limit. The terminal does not run an intraday matching engine. Use the separate cost estimator to study a possible schedule.

## 2. Optional preparation for repeated demos

On a fresh clone, `quantos demo` runs the scanner and backtest before opening the HTTP port. You can precompute them once. Stop the running demo before switching inputs.

```bash
python scripts/seed_demo_snapshot.py --dry-run
python scripts/seed_demo_snapshot.py
quantos demo
```

The seeder writes under `data/quantos-demo/`. Each launch verifies the manifest and copies the prepared bundle into a new session. A prepared bundle retains its original run ID. Regenerate it after changing the scanner, cost model or fixtures. Run `python scripts/seed_demo_snapshot.py --clean --dry-run` to inspect the exact managed paths. Remove a verified bundle only when intended with `python scripts/seed_demo_snapshot.py --clean`. A missing ownership record, unexpected file, modified hash or symbolic link stops cleanup. Inspect and preserve any unknown files before trying again. A `--bars-only` bundle is insufficient to serve the dashboard.

The demo uses a private `QUANT_HOME`, strategy DB and paper journal settings. It disables Python network lookups and outbound socket connections for the replay and blocks pipeline jobs. These controls are application-level checks. Use container isolation if you require an operating system boundary. The browser talks to the local HTTP service.

### Publishing the static case

1. Run `python scripts/export_demo_case.py --check` to compare a fresh replay with the published tables and verify each chart’s instrument, resolution, bar count and closing date.
2. To refresh the case, run `python scripts/export_demo_case.py`. This replaces the case and ledgers in [site/](site/) and generates the 120-session [TSMC](site/2330.en.png) and [Evergreen](site/2603.en.png) charts in both languages. Keep each PNG with its matching interactive HTML. The original Chinese TSMC URL remains `2330_interactive.html`.
3. Review both READMEs and the [workspace screenshots](showcase/). Run `python -m pytest -q tests/test_published_case.py tests/test_offline_case.py tests/test_published_charts.py` and [build the offline file](#share-the-interactive-case).
4. The [Pages workflow](../.github/workflows/pages.yml) publishes the contents of `docs/site/` and stages the workspace images from `docs/showcase/` and replay details from `docs/assets/` after a matching change lands on `main`.

## 3. Docker Compose

Set `QUANTOS_API_TOKEN` to a fresh secret in the shell running Compose. The container binds internally to `0.0.0.0` and the published port is restricted to the local machine. Choose one profile at a time because both use host port 8501.

```bash
docker compose --profile demo up --build quantos-demo
```

Open [the dashboard](http://127.0.0.1:8501/) and enter the token in the authentication dialog. It is stored in this browser's local storage for the origin. Keep tokens out of links and screenshots. On a shared computer, clear the site's storage after use. The regular service starts with `docker compose up --build quantos-web` and keeps `strategy.db` in the `quantos-data` volume. The demo starts from its bundled inputs.

- `/health` is an unauthenticated liveness probe. `/api/health` requires `X-API-Token` when the token is set.
- The image uses `tini` and runs the service as UID `10001`. Code lives under `/app` and dependencies under `/opt/venv`.
- Inspect the CLI with `docker run --rm nexus-quantos:local quantos --help`. The separate `cron` profile operates on regular data.

## 4. Environment Variables

Copy `.env.example` to `.env`. Key runtime controls:

| Variable | Required | Purpose |
|---|---|---|
| `QUANTOS_API_TOKEN` | Required if binding non-loopback (`0.0.0.0`) | Bearer / `X-API-Token` authentication for `/api/*`, `/decision`, `/media/charts/*`, `/reports/*`, `/docs`, and WebSocket endpoints |
| `QUANTOS_STRATEGY_DB_PATH` | Optional (set to `/app/data/strategy.db` in Docker Compose) | Overrides SQLite `strategy.db` (and sibling `strategy_factor.duckdb`) path for persistent container volume storage |
| `QUANTOS_OMS_JOURNAL_PATH` | Optional | Overrides the append-only SHA-256 OMS audit journal JSONL path (`data/oms_audit_journal.jsonl` by default) |
| `QUANTOS_CORS_ORIGINS` | Optional | Comma-separated explicit CORS origin allowlist (default: localhost loopback origins; also enforces WebSocket Origin CSWSH check) |
| `TZ` | Recommended (`Asia/Taipei`) | Aligns scheduled logs & terminal clock with TWSE/TAIFEX trading hours |
| `LINE_CHANNEL_ID` / `LINE_CHANNEL_SECRET` / `LINE_USER_ID` | Optional | LINE push notifications via `cron_runner.py` |

---

## 5. Scheduled paper account and backups

### Review a portfolio without placing orders

```bash
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos risk --portfolio 2330,2603 --source demo --days 60 --as-of 2026-12-18 --json
quantos risk 2330,2603 --prices-dir ./price_cache --capital 500000
```

The first example holds 30% in each stock and 40% in cash. Bare codes share the budget equally. Use positive decimal fractions or percentages, with a total up to 100%. Duplicate names, mixed formats, negative weights and an empty list are invalid. The default NT$1 million is a scenario amount. No account lookup or trading authorization is involved.

- Local input is the default. Provide one CSV per code and `TAIEX.csv` or `^TWII.csv`. Columns are `date` in YYYY-MM-DD form and `close` in TWD or index points. Optional `volume` is in shares. Use strictly increasing dates. A zero-volume stock row is skipped. Without a directory argument the command checks the project price cache first, then the local price provider only when no requested CSV exists. A partial panel cannot borrow another source.
- The panel ends at the earliest final observation across all series. A specified `--as-of` must itself be a settled trading session with every close available. Sixty daily returns require 61 consecutive common closes. The analysis exposes each source's last date. Current industry labels include a snapshot date and do not affect the measurements. Dated requests suppress later classifications.
- The historical path resets weights daily. Cash earns zero. Dividends, corporate-action adjustments, taxes and trading costs are excluded. Price discontinuities can distort the estimates. The five-factor illustration requires measured volatility, beta, 20-session momentum and average volume, and a prior publication month for ROE. Its fixed factor covariance and single-index residuals are assumptions.
- Contract alternatives use the TAIEX spot close as a proxy and round down to avoid exceeding positive measured beta exposure. Consider one alternative at a time. The scenarios exclude basis, fees, tax, margin and financing.
- Open `reports/portfolio.html` in a browser with JavaScript enabled. It runs offline. Select **Go to trough** and step through the drawdown with the arrow keys. The CSV includes a starting row with empty returns. Expand the methods to download the complete JSON. The report contains the entered holdings and capital. Share it only if those can be disclosed.
- `--html` accepts a new file or a previous QuantOS portfolio export. It refuses symlinks and unrelated files. Check the path and permissions if the status is `EXPORT_FAILED` (exit 1).
- `--json` includes every return interval. A missing measurement has a reason or a null value. Exit code 2 signals invalid input. Exit code 1 means the requested review could not be produced.

### Check a simulated loss budget

In the crypto research cards, `ACCOUNT_EQUITY` sets the scenario balance in USDT. `RISK_PCT` is a fraction of equity, while `SYMBOL_MAX_EXPOSURE_PCT` is a percentage of equity. The unlevered sizing calculation accepts positive values up to 1 and 100 respectively. Setting either budget to zero suppresses sizing. Missing settings use the project's paper defaults. Malformed overrides, an invalid stop direction or an unreadable drawdown record disable sizing.

The displayed quantity rounds down to six decimals after applying the notional cap and the loss budget. The latter includes both taker fees, the round-trip slippage assumption and a reserve for adverse funding at the selected horizon. A missing funding rate uses the [documented scenario allowance](../core/crypto/constants.py). An expected rebate never increases the quantity. A maker-entry comparison can show a different reward-to-risk ratio. Both paths charge for the exit.

A stop gap can exceed the estimate. Venue quantity steps, liquidation tiers, queue position and future funding are unknown. The card cannot authorize a trade.

### Audit a limit with closed candles

The scheduled crypto paper log and the simulated loss card answer different questions. The log tests one historical signal against a simplified limit and ATR rule. It does not aggregate overlapping positions or model leverage, funding, tick size or the size shown on the card. Its account change is a fixed-risk estimate. Use a portfolio ledger for capital and drawdown studies.

For offline checks, call [`replay_bars`](../pipelines/paper_logger.py) with a signal and two lists of bars. Each bar has an integer UTC opening time `ts_ms` and positive numeric `o`, `h`, `l` and `c` fields. `as_of_ms` limits what the replay can see. Only the eight most recent completed four-hour bars through the signal set the seven-range ATR. Gaps in the required window, inconsistent prices or an ambiguous London signal minute yield `None`. No fetch, write or account lookup occurs.

The `v3_settled_hours` assumptions are as follows.

- A signal has minute resolution. Wait for the first full hour that opens strictly after that minute. A quote in the zone does not establish a fill. With defaults, the buy limit at the upper edge or the sell limit at the lower edge has 16 completed hours to trade. A better open receives price improvement. Each filled trade gets a separate 16-hour holding window including the fill hour.
- Use the raw fill to set the barriers. A stop can execute during the fill hour. Profit taking starts in the next hour. Later conflicts use stop first, with an adverse opening gap filled at the open. Time exits use the last eligible close. The outcome timestamp indicates the bar close when the outcome could be known.
- The model charges 0.075% per leg. The historical field `actual_slippage` holds this assumption in percentage points. Entry and settled exit prices include their costs. While held, the latest close is only a mark. A stop at the threshold costs one risk budget after both charges. A gap can cost more.

Waiting and held rows can advance on the next run. Closed trades and expired orders remain final, including older logs. A missing evidence window cannot close an order. Only an executed exit can update the breaker. New rows append the close in epoch milliseconds and the risk fraction used at settlement. On backfill, a loss counts in the original Taiwan day and Monday-based week, up to the current instant. The risk display isolates the simulated crypto ledger from Taiwan shares. The reader preserves legacy 14- and 19-column rows. Their original risk fraction is unknown, so historical estimates for those rows use the configured rate. Existing breaker timestamps are left as recorded.

The [offline regressions](../tests/test_paper_hourly_replay.py) cover both directions, legacy files, retries and concurrent writers.

### Trace a moving-average crossover

```bash
quantos crossover 2603 --source demo
quantos crossover 2603 --source demo --json
quantos crossover 2603 --source demo --average ema --days 90 --hold 5
```

The default study starts with NT$10 million, inspects 60 sessions after the 20-close warmup and uses a 5/20 simple moving average. A cross at the close queues one lot of 1,000 shares for the next open. Entry day counts as day one. A scheduled sale takes place at the fifth close. The engine uses the regular prior-close price band as a conservative filter, skipping buys at the upper bound and deferring sales at the lower bound. This cannot reconstruct a queue, corporate action or official adjusted reference. Avoid periods with unadjusted splits or exceptional limits.

The sample for 2603 opened at 260 on October 14 and at 252.5 on December 1. After a 60% commission multiplier, the NT$20 minimum on each side, sell tax and half a tick of slippage per side, the two positions lost NT$2,222.67 and earned NT$5,781.81. Their combined net gain of NT$3,559.14 represents 0.0356% of starting cash. Returns exclude dividends and interest.

The JSON includes each leg's charges and daily marked equity. Final-day signals await an observable open. Open lots retain their last mark separately from realized P&L. Only fully closed positions enter the win rate. Missing required sessions, incorrect exchange suffixes or insufficient history invalidate the calculation. Without `--source demo` this command uses only the local cache.

### Audit a MACD setup

The existing [Taiwan cash simulator](../core/macd_strategy_engine.py) can replay the same symbol through successive closes. Run it from the command line or redirect its JSON output to a new file.

```bash
quantos macd 2603 --source demo --as-of 2026-05-05
quantos macd 2603 --source demo --as-of 2026-05-06
quantos macd 2603 --source demo --as-of 2026-05-07
quantos macd 2603 --source demo --json
```

Look for the pending setup, its confirmation at the next close and a subsequent simulated purchase. The first two snapshots hold no shares. In JSON, follow `setup_events` by `key_date`. A confirmation can lead to a rejected opening order. Match `confirmation_time` to `trades`, `open_position` or `rejections`. A final `pending_order` has no fill yet. Each sale appears in `exit_fills`. Open shares stay in marked equity and only fully closed positions contribute to `closed_net_twd`, win rate and profit factor. A missing denominator yields `null`.

Choose one existing rule with `--rule`. The letters a through e select pullback, zero cross, divergence, KD reversal and Bollinger respectively. This study follows one rule through the available history. The dashboard watches multiple rules over a recent window without opening a position. Their state can differ. Neither uses the paper account.

Without `--source demo` the command reads only the local cache. Supply at least 60 consecutive settled Taiwan sessions, including 50 warmup bars. An unavailable `--as-of` date fails rather than moving to a different session. An older cache stays dated. The 0052 archive has a verified split in its warmup. Check local inputs for splits, dividends and exceptional price limits before interpreting returns.

`--capital` sets starting TWD cash. The `assumptions` object reports the exposure limit, planned stop risk, fees, tax and adverse slippage. This research model uses proportional commissions, ordinary sale tax for the instrument, no minimum commission and no day-trade rebate. Costs and tick rounding can move an effective price outside a bar. Gaps or a locked market can produce a larger loss than the stop budget. The three comparators can use all cash, so their exposures differ from the strategy.

### Compare dated allocations

In the full dashboard, open [Execution](http://127.0.0.1:8501/execution?lang=en) and scroll below **Allocation lab**. Choose **Mixed sectors**, a 60-session fit and a 40% cap. The fixed basket contains 2330, 2603, 2881 and 2412.

- **Closing weights and risk** estimates hierarchical risk parity (HRP) from the last 60 matched daily returns. The weight limit leaves excess funds in cash. Risk share is each holding's covariance with the portfolio times its weight, divided by portfolio variance. The worst three days at constant closing weights averaged a loss of 3.20%.
- **20-session hold** fits a separate set of weights through November 19, starts at the November 20 close and holds until December 18. HRP returned 4.36%, equal weights 3.62% and the fully invested price index 6.67%. Both portfolios start with the same cash, which earns zero. Taiwan returns omit dividends and trading costs. The roster was selected for illustration. This comparison cannot establish future performance.
- Use **Weights CSV** for both weight dates and **Curve CSV** for the starting level and 20 later closes. Try the technology basket too. Its common history ends on October 22. Both portfolios lost money over those 20 sessions.

`GET /api/portfolio/unified?symbols=2330,2603&days=60&cap_pct=20` leaves 60% in cash. Supply 2 to 24 distinct names including a Taiwan security. A fixed basket requires the requested return window plus 22 consecutive closes for the starting level, next-close delay and evaluation. The demo uses only its staged prices. A normal workspace uses local data through the latest completed session. Omitting `symbols` in a normal workspace requires at least two verified active scan cards. Those weights respect each card's cap and have no retrospective holding comparison.

**Optional perpetual sleeve** · Supply an already valued, fully collateralized TWD series. For example, `2330,CRYPTO:BTCUSDT:SHORT` reads `price_cache/BTCUSDT_SHORT_TWD.csv` with the following header.

```csv
close_time,symbol,side,nav_twd
```

Each row needs a Taipei close such as `2026-12-18T13:30:00+08:00`, the exact symbol and side, and a positive TWD net asset value. Include the position direction, exchange rates and funding in that value. QuantOS cannot verify those upstream inputs. It checks identities, dates and values, and never inverts the short return again. It does not infer exposure from a recorded signal. The optional **Perpetual signal archive** shows recorded rates in percentage points with Taipei timestamps. The demo never reads that archive.

### Reconcile a replay

In `quantos demo`, open the terminal and enter `ATTR` or `BPORT`. The 311 candidates produced 74 closed positions and 123 exits. The replay starts with NT$1 million. Orders in the separate NT$10 million paper account never enter this report.

1. Select **0050**. Expand the April 13 entry. Its two exits earned NT$1,694.95 and NT$1,590.90 after costs. Together they count as one winning position.
2. Choose **2603** and export **Exits CSV**. The six rows sum to a net loss of NT$11,548.93. Choose **All symbols** and **All horizons** to export every fill. Sum `net_twd` across exits. The `position_quantity` column repeats the original size, while `quantity` counts only shares in that exit.
3. Enter `RISK`, jump to **Trough** and step through sessions with the arrow keys. The June 3 peak remained unrecovered at the final close on December 21. **Daily CSV** includes all 219 sessions. The first daily return is blank. The 11 worst of the 218 returns define the historical 95% tail. The loss threshold is 0.6654% and the mean loss is 1.0302%.

```bash
quantos bport --source demo --json
quantos bport --ledger ./my-predictions.json
quantos bport --sectors ./sectors.csv --json
```

The demo command rebuilds the replay offline in a temporary directory. With a local prediction ledger, the report describes settled Taiwan forecasts from fill to T+5. These observations may overlap. Their average and loss tail cannot establish portfolio drawdown or one-day risk. Excess returns require a benchmark covering the same interval.

For single-period Brinson–Fachler attribution, supply a UTF-8 CSV with the following header. Both weight columns use fractions and must each sum to one. Include cash when applicable. Report sector returns in percent, so `2.5` means a 2.5% gain. Use the same two completed trading dates in every row and include each sector once.

```csv
start_date,end_date,sector,portfolio_weight,benchmark_weight,portfolio_return_pct,benchmark_return_pct
```

### Compare convertible exposures

Enter `2603 CB` in the terminal. The demo's daily market report records NT$259.50 on 2026-12-22 and has no local bond quote. The separate bar series stops at NT$262.00 on 2026-12-21. The panel discloses both dates when they differ. The chart and paper ticket keep the bar series price. Choose **Try at par · 365d** to set an illustrative conversion price equal to the close and a 365-day term. The price and premium stay blank unless you enter a hypothetical bond price. The scenario never becomes a quote.

With ten bonds, 30% annual volatility, a 1.6% risk-free rate, a 2% dividend yield and a 1.5% spread, the model has 2,093.93 shares of exposure. Two board lots cover 95.51%, leaving 93.93 share equivalents. Change the holding to one bond and recalculate. The model delta per share is unchanged, while board-lot coverage falls to zero. Open the cost breakdown or export JSON to check both legs at each stock shock.

To import public quotes in a research workspace, use the same completed trading day for both steps. This optional import is separate from the demo and from `sync --type all`.

```sh
quantos sync --type quote --date 2026-12-24
quantos sync --type cb --date 2026-12-24
```

Open `CB` and search **Local pairs** by issuer or issue. The [TPEx convertible board and transaction reports](https://www.tpex.org.tw/zh-tw/bond/info/statistics-cb/day.html) are dated. The [issue register](https://www.tpex.org.tw/openapi/v1/bond_ISSBD5_data) is a current cross-check on identity and maturity. Availability changes over time. The matched set can omit older issues, so it is unsuitable as a point-in-time universe. An issuer may post a future conversion price or amend terms. Check notices for redemption, suspension and conversion rights. The simple sensitivity model ignores these constraints, including shortened life after a call.

Each `data/convertible_quotes/YYYY-MM-DD.json` records source URLs, SHA-256 digests, counts and reasons for exclusions. The latest eligible snapshot feeds the terminal. Scheduled synchronization does not update these files. A missing stock history calls for `sync --type quote` first. If a date fails validation, the existing file is retained.

An existing `data/taiwan_convertible_bonds.json` takes precedence over imports and may supply a list with one object per issue. Each needs `cb_code`, `underlying_code`, `quote_date`, `maturity_date`, `conversion_price` effective on that day and `cb_market_price` per 100 face. Codes are strings, dates use YYYY-MM-DD and prices are positive numbers. The stock close must exist on the same date. Choose the issue explicitly if more than one matches. A discount on a dated close establishes neither conversion rights nor borrow availability.

### Audit the opening gap

In a research workspace with network access, import TAIEX history and daily equity closes, then request the eight global series. The last command reads the same observations without contacting a provider.

```bash
quantos sync --type index
quantos sync --type quote
quantos macro --refresh
quantos macro --offline --json
quantos macro --offline --html reports/opening-gaps.html
```

Open `reports/opening-gaps.html` locally. The chart selects the largest error first. Switch between gaps and absolute errors, use the arrow keys on the date slider, or filter the table for observations where the baseline was closer. The CSV button includes all 60 dates. The bilingual HTML includes the completed checks only. It contains no current forecast or account information.

The global report uses two years of daily close fields from Yahoo Finance. Each quote carries its own trading date and previous observation date. The report checks symbol, instrument, currency and market time zone and waits until 18:00 in the source market for US closes, or 23:00 London time for USD/TWD. A partial pull cannot replace the previous complete file. The risk label is descriptive. Its inputs are SOXX, QQQ and VIX over one return window. The ADR conversion requires TSM and USD/TWD on the same date, and the premium also requires a matching 2330 close.

The [gap review](../core/taiex_gap.py) fits a linear model with an intercept to the daily percentage changes in TSM, SOXX and QQQ. The target is the next TAIEX open relative to the prior close, in basis points. One basis point is 0.01%. Each US series must cover the same dates as the two Taiwan sessions leading into that open. Additional US sessions during a Taiwan closure exclude that observation.

For each of the last 60 eligible openings, fit only the preceding 120 matched observations. Compare the mean absolute error with forecasting zero change. `gap_audit.observations` lists training cutoffs, predictions, opening values and errors. A weak comparison, an invalid or extrapolated input, an incomplete session or an already open market withholds the estimate. The displayed range uses the 80th percentile of the absolute errors as a symmetric radius. It makes no guarantee about future coverage. Exchange revisions and provider corrections can change this retrospective check. This report cannot trigger a simulated or live order.

### Compare TX delivery months

Enter `TXF`. Each row represents a [TAIFEX index futures contract](https://www.taifex.com.tw/cht/2/tX). Pick a delivery month to see the expiry, regular-session volume and prior night session on the same report. Switch between **Settle** and **Last trade**. The bars show the selected price minus the same-day TAIEX close, in index points. A missing outright trading range withholds the last price. CSV exports retain both spread columns.

In the [frozen 2026-12-24 example](../examples/tx_session_reference.json), the January 2027 TX settled at 38,287 and last traded at 38,306. Subtract the TWSE close of 38,040.02 to get +246.98 and +265.98 points respectively. The reported after-hours close of 38,162 belongs to the preceding night. These are observations at different times. No dividend, financing, execution or hedging estimate is inferred.

A research workspace can import the latest [daily report](https://openapi.taifex.com.tw/v1/DailyMarketReportFut) with `quantos sync --type tx` and the spot close separately with `quantos sync --type quote`. A missing spot close on the report date leaves the spread blank. Both imports are independent of the fixed demo and of any manual price scenario. A failed synchronization preserves the previously saved report.

### Inspect a TXO expiry

Open the terminal and enter `DERIV`. The selector lists unexpired series by volume. In the demo, the most active contract on 2026-12-22 is `202612W4`, expiring on 2026-12-23. Click **Call peak** to jump to 42,900, **Near ATM** to go back to 38,700, then **CSV** to export all 169 strikes. The 77,220 open calls and 42,904 open puts imply a put/call ratio of 55.56%. The lowest aggregate intrinsic payout is at 38,000. Open interest alone cannot establish dealer positioning or forecast settlement.

**IV smile** compares individual observations with a single-expiry fit. **Greeks** uses the same fitted curve. In this sample, 31 traded out-of-the-money settlements produce a fitted ATM volatility near 40.3%. The assumed annual rate is 1.60% with continuous compounding. The [TAIEX reference](../examples/txo_index_reference.json) records the [TWSE daily row](https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?date=20261201&response=json) for this chain only. The portfolio and hedge examples retain their own earlier cutoffs.

Select `202706` while viewing Greeks. The sample lacks enough pairs to estimate a forward for that series. You can still inspect the open interest and export the settlements. Missing estimates stay blank. To reproduce a selection through the API, pass the same `as_of_date=2026-12-22&expiry=202612W4` to `/api/terminal/derivatives_surface` and `/api/terminal/derivatives/svi_surface`.

### Update the TXO chain in a research workspace

Use these commands from a checkout with the web dependencies installed. The demo stays on its bundled dates.

```sh
quantos sync --type quote
quantos sync --type macro
quantos sync --type options
quantos serve
```

The first command supplies the same-day TAIEX close. The second supplies the **all-expiry** P/C ratios under `ARB`. The third imports [TXO daily settlements](https://openapi.taifex.com.tw/v1/DailyMarketReportOpt) for `DERIV`. It is opt-in. `sync --type all` does not request the options book.

For each contract, strike and side, add regular and after-hours volume, then take open interest and settlement from the regular session. Validate both volume totals and both open interest totals against the [TAIFEX P/C report](https://openapi.taifex.com.tw/v1/PutCallRatio) before saving. The API omits expiry dates. We apply the [exchange rules](https://www.taifex.com.tw/cht/2/tXO) to the local trading calendar. Holidays roll to the next open day. On 2026-12-24 the most active series `202612F4` had 36,273 open puts and 49,125 open calls, or 73.84%. The market-wide ratio was 59.95% across nine expiries. The Friday contract expired on Monday 2026-12-28.

Run after 15:00 Taipei time and allow time for both reports to be published. A date mismatch, a malformed row or an unavailable source stops the import. Retry after publication. With an older `--date YYYY-MM-DD` the command requires the exact dated 20-column regular-session report from TAIFEX. That source may be unavailable. It reports expiry dates and combined volume directly and lacks independent cross-checks. CSV exports identify the source. When switching expiry, compare the date in the selector with the trade date above it.

### Try a historical hedge scenario

Enter `HEDGE` in the terminal command bar. Supply portfolio capital in TWD and a beta measured against the TAIEX, including any uninvested cash. No values are prefilled. The result uses the displayed TAIEX close as an index proxy and TAIFEX positioning from that same day. It estimates a short hedge and cannot submit an order. The display uses the paper engine's margin assumptions. Actual contract prices, basis, fees and margin requirements can differ.

In the bundled sample, enter `500000` and `1`. At 38,437.38 index points on 2026-12-18, a single MTX represents NT$1,921,869. Zero contracts are closest to a target of NT$500,000. The full market exposure remains. Try `10000000` and `1.15` to see the opposite effect. One TXF and two MTX overshoot the target by NT$31,214 and turn net beta slightly negative.

### Restore a simulated rebalance account

The Omni rebalance cycle uses `data/paper_omni_ledger.json` for settled balances and holdings. The interactive terminal and the strategy ledger below each have their own account. Do not exchange their files.

- `OmniMasterOrchestrator.run_cycle(dry_run=True)` runs on an isolated copy of the simulated account. It returns projected margin actions without recording them in the account journal or replacing the saved cycle. Passing `symbols=[]` requests no names. Omitting the list ranks the most recent eligible session on or before the requested date.
- The cycle needs a current mark for every holding, including symbols outside the proposed universe. Unpriced holdings and working orders block the cash-equity rebalance. Check `execution_status`, `account_notes`, `ledger_saved` and `report_saved` before consuming results. A failed ledger write can leave simulated fills in memory. Reconcile against the saved file before continuing.
- Load before saving to an existing path. Saving a version 1 or 2 account upgrades it to version 3, which stores the market, revision, Taipei timestamp, opening costs and loss controls. Positions carried over without opening fills can be closed normally. Those exits do not count toward a streak. The next complete round trip for the symbol counts. Keep your original backup. The loader checks actual marks, share and lot counts, contract units, collateral and finite totals. A missing mark needs reconciliation from the original account history.
- Settle or cancel working orders before a checkpoint. A successful restore starts a new terminal session and clears in-memory orders and retry keys. An invalid file leaves the running account alone.
- Two writers cannot commit over the same revision. On `PAPER_LEDGER_CONFLICT`, keep the existing file, check the latest cash and holdings, and recalculate the plan before the next run. The lock file next to the ledger can remain between runs. Use local storage with file locking and atomic rename support.

### Open and check a Taiwan equity ledger

The scheduled account lives in `strategy.db`. Set `QUANTOS_STRATEGY_DB_PATH` to a new file for a separate experiment. Its capital and positions are independent of the web demo and the interactive paper ticket. These commands operate locally without any brokerage credentials.

```bash
quantos paper-ledger status
quantos paper-ledger open --cash 500000
quantos dashboard --codes 2330,2603 --no-paper
quantos paper-ledger settle
quantos paper-ledger status
```

The first command is read-only. Use `open` once with your choice of simulated TWD. It refuses to overwrite existing balances or trades. `unfunded` means the account has no opening balance. `legacy` indicates pre-existing records without verified starting capital. Leave those intact and choose a fresh file for a new account. A historical ledger with documented initial cash can be replayed separately with [the accounting function](../taiwan_strategy/risk/portfolio_accounting.py).

- Run the dashboard after 14:30 Taipei time with your own current market and filing data. The example above only produces research. Omit `--no-paper` to reserve simulated orders against an up-to-date funded account. `--force` bypasses the CLI clock check only.
- Each completed dashboard run replaces the pending list for that close. This includes a targeted scan or an empty result. The paper model admits long entries at the next observed session open inside the approved interval. A gap outside it produces no fill. A missing open or a revised underlying close remains unresolved.
- Size using the smaller of 0.5% of account equity and the approved risk budget. Check available cash, allocation limits and net reward/risk at the actual quantity. Model a single fixed stop and the final target. The holding limit comes from the card or the configured long horizon. Staged alternatives on a research card are separate scenarios. Quoted prices are historical observations and do not establish execution priority, liquidity or a guaranteed stop.
- `settle` reads local prices through the latest closed trading session. It records partial exits individually when the underlying strategy uses them. A missing mark prevents a new daily balance. Inspect `as_of`, the date on `balance`, `reserved_cash` and `unresolved_orders` together. The command returns a nonzero exit code if the ledger cannot close cleanly.

### Check forward forecasts

```bash
quantos audit
quantos audit --preview --json
quantos audit --ledger ./my-predictions.json --settle
```

The first command reads the saved forecast history without making market requests. The second calculates proposed outcomes. It leaves both the forecast file and all trading accounts alone. Its main statistics still describe the saved history. Look under `preview.results` for the proposed changes and `preview.pending_reasons` for gaps. Both preview and settlement can request market data. Set `QUANTOS_OFFLINE=1` for local prices only.

The last command updates a specified existing ledger. Use a spare copy to review a migration. Omitting `--ledger` selects `data/prediction_ledger.json`. An unreadable file blocks publication. If you see `PREDICTION_LEDGER_CONFLICT`, the file changed while prices were loading. Reopen it and preview the new version. Previously settled rows are preserved. The newer records include `settlement_version=2` with the instrument, cost basis and fixed horizon.

- A Taiwan plan has five trading sessions to enter. An unfilled plan contributes no return. Positions are marked at the close five sessions **after** the fill day. Each leg uses its own notional and statutory rate, excluding discounts, minimum commissions, financing and slippage.
- A crypto plan has six complete four-hour intervals to enter. Its holding period spans 30 intervals starting with the fill bar. Fees use the configured taker rate on each side. Funding, spread, slippage, leverage and liquidation are excluded. Crypto estimates only use timestamped public candles and a separate calendar.
- Stops and targets describe observations during the horizon. They do not close a forecast. An intrabar entry cannot earn a favorable extreme that may have preceded the fill. Stops have priority on an ambiguous bar. A forecast never writes a synthetic profit or loss into account controls.

### Scheduled tasks (`cron_runner.py`)

The scheduled commands below may send notifications when configured. Use the direct research commands above for a private trial.

```bash
python cron_runner.py twse       # Post-market TW equity pipeline (trading days 14:35 TST)
python cron_runner.py intraday   # Intraday entry-zone alerts (09:55 / 12:25 TST)
python cron_runner.py crypto     # Crypto futures pipeline (08:30 / 14:30 / 22:30 TST)
python cron_runner.py paper      # Crypto paper log and backup (01:00 Taipei)
python cron_runner.py weekly     # Forward-validation weekly report (Fri 18:00 TST)
python cron_runner.py backup     # WAL-safe SQLite Online Backup API snapshot
```

`cron_runner.py` writes atomic per-task heartbeats (`data/health/heartbeat_<task>.json`) and backs up irreplaceable SQLite databases using the SQLite Online Backup API (WAL-safe, 14-day rotation; weekly rotation for large `institutional.db`).

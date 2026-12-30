# Taiwan market workspace

[Quick start](../README.md#quick-start) · [繁體中文](MARKET_WORKSPACE.zh-TW.md)

Run `quantos serve` in your own workspace. The market board reads local daily reports and subscribes to public quote snapshots.

If you started with `quantos demo`, Data Center lists the 12 replay symbols, their latest closes and the number of traded sessions. Each row links to the terminal and a 2K technical chart. Stop the demo with Ctrl+C before starting the market workspace.

## First visit to Taiwan market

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

## Intraday quotes and branch history

**Intraday quotes** · With the board open, TWSE MIS and [cnYES](https://www.cnyes.com/twstock/2330) poll and retry independently. Selected and watched symbols take priority as the rest rotate through batches. MIS supplies trade times and depth. cnYES supplies timestamped snapshots. The board compares times and cumulative volumes per symbol. Quotes up to 30 seconds old appear in Recent. Earlier quotes expire after five minutes, revealing dated closes or ESB statistics. See each provider's latency in Data Center and select a row to check its actual time and source. Set `QUANTOS_CNYES=0` to disable cnYES or set `QUANTOS_FUGLE_API_KEY` for [Fugle snapshots](https://developer.fugle.tw/docs/data/http-api/snapshot/quotes/), then restart.

**Streaming** · On localhost, the board opens an SSE connection at `/api/market/taiwan/stream`. A baseline is followed by changes and expirations. cnYES batches cover up to 300 symbols and shrink on failure. Data Center separates snapshot coverage from trade subscriptions. Several trades may occur between public snapshots.

For an existing [Fugle trades entitlement](https://developer.fugle.tw/docs/data/websocket-api/market-data-channels/trades/), set the server-side API key above and `QUANTOS_FUGLE_TRADES_PER_CONNECTION` to enable regular-session prints. Set `QUANTOS_FUGLE_TRADE_CONNECTIONS` (default 1) within your account limits. Tabs share subscriptions, prioritizing the first selection. The tape checks channel acknowledgements, deduplicates serials and flags gaps in cumulative volume.

**Time and sales** · Select a listed or OTC instrument on a local online board and expand **Time & sales · MIS / MoneyLink**. The [source page](https://ww2.money-link.com.tw/TWStock/StockTick.aspx?SymId=2330) contains up to 300 rows. The panel refreshes every 15 seconds during trading, preserves identical rows and excludes the 14:30 fixed-price session. Compare the latest MIS match alongside the window. Values can differ within the same second. Each refresh replaces the window because the publisher supplies no serial numbers. Trade-stream counters stay separate.

**Closing check** · With the exchange daily pair loaded, run `python -m scripts.audit_mis_matches --through YYYY-MM-DD --output matches.csv` after the close and before the next opening. The check compares the last MIS trade with the closing price and confirms that regular lots converted to shares fit within daily volume. On 2026-12-28, 2,363 of 2,425 listed and OTC instruments matched the close. The other 62 had no regular board-lot match, including 30 with positive daily share volume. This check measures the final state only.

**Branch history** · TWSE and TPEx rankings from SinoPac and Yuanta show up to 15 branches per side in board lots. When the published order differs from sorted net lots by one lot, the chart shows the original sequence only if both sites match row by row. For ESB, both bought and sold shares in the [TPEx daily report](https://www.tpex.org.tw/zh-tw/esb/trading/info/historical/day.html) must match that session’s on-system volume. Pre-transfer ESB records appear separately. Choose the 250-session chart and browse the branch calendar by date to see published reports and gaps on priced days. Share reports are available on localhost.

Use `quantos sync --type branches --limit 1` for one session or set a range of 1–250 sessions. Add `--codes 2330,6488,1260` to narrow the selection or `--date YYYY-MM-DD` to set the last session. Data Center offers 250-session jobs for one symbol, ESB or all markets. Use `quantos sync --type branch-esb --limit 250` for ESB alone. Listed and OTC rankings require a request per symbol per session, so a full year can take weeks. Reruns reuse verified records. To import a licensed [FinMind](https://finmind.github.io/tutor/TaiwanMarket/Chip/) TaiwanStockTradingDailyReport, first load the daily market reports for that date. Run `quantos sync --type branch-shares --date YYYY-MM-DD --branch-file report.parquet`. Omit the file to use a server-side `QUANTOS_FINMIND_TOKEN` with a subscription covering the full-market file.

**Browse by symbol** · Press `/` to search and Enter to open the first result. The small charts show 20 sessions with gaps for missing closes. Select **Branches** for daily buy, sell and net lots. The live bar counts symbols with quotes aged 0–30 seconds and distinct symbols seen within that age range since this connection opened. A reconnect resets the second count. Trade subscriptions and prints have separate counters.

**Backfill by date** · Run `quantos sync --type market --limit 250`, then `quantos sync --type branch-archive`. The second command verifies a pinned [public archive](https://github.com/sky721001-afk/srar01/tree/1833ecd18423f0a1c85d2485cb6fab62cbfa2fe9/data/branch) by SHA-256 (about 544 MiB, ending 2026-12-24). Add `--branch-file path/to/archive.zip` to reuse the download.

Run `quantos sync --type branch-supplement` to load ETF and ETN reports from SinoPac, Yuanta and [tw-broker-data](https://github.com/goodinfo3583/tw-broker-data/tree/30d56ab30b249e69b4219016021bd00685d0b127). Each report must match its pinned digest, symbol, date, venue and daily volume before local storage. Reruns skip verified reports. Run `quantos sync --type branch-gaps --limit 250` to request only missing priced sessions.

The local archive view matches the symbol, date, venue and indexed volume. It shows rounded lots by published name. Branch IDs, full share totals and original ranks are unavailable in this source. Direct reports take precedence. Name-only records stay out of signals and backtests. Check source terms before redistribution.

## Build a research workspace

The dashboard and terminal candles can read indexed exchange reports directly. When the entire basket lacks research histories, terminal allocation uses continuous unadjusted closes from those reports. The revenue panel can display downloaded filings. Detailed charts, screens and paper orders validate their own inputs separately.

**First run with public quotes** · Run `quantos sync --type history --codes 2330,0050` before `quantos serve --offline`. To allow online quote requests, use `quantos serve`. Both bind to the loopback interface by default. Compare the closing dates, prices and share counts with [the terminal](http://127.0.0.1:8501/terminal?symbol=2330&lang=en). See [Load chart history](OPERATIONS.md#load-chart-history) for OTC stocks, TAIEX and historical cutoffs.

**Screen a stock** in your own workspace. The first command downloads public data. The second checks nine inputs locally. Both preserve your saved list.

```bash
quantos sync --type screen --codes 2317
quantos scan --check --codes 2317
```

After the required checks pass, run `quantos scan --offline --codes 2317` to replace the saved list. On Overview, choose **Check data before screening** to distinguish required inputs, optional points and risk checks. Read the [scan results](http://127.0.0.1:8501/decision?summary=1&lang=en) to see why a symbol dropped out. All nine checks can pass and the strategy can still set the paper allocation to 0%. [Multiple symbols and retries](OPERATIONS.md#screen-ordinary-shares)

For a closer look, run `quantos sync --type quality --codes 2317` and `quantos sync --type sectors` before the scan. For shortlisted stocks, open **Inputs** and expand the rows under **Score breakdown** to check the financial comparisons and count how many industry peers traded above their 20-day average. See [quarterly results and industry breadth](OPERATIONS.md#check-quarterly-results-and-industry-breadth) for sources, timing and limits.

## More terminal examples

In the terminal, enter [`2603 CB`](OPERATIONS.md#compare-convertible-exposures) and choose **Try at par · 365d**. Change the holding from ten bonds to one to see how board lots affect residual exposure. The example uses a dated stock close and hypothetical bond terms.

## Market reconciliation on December 24, 2026

[Audit totals by venue and instrument](market-audit.json) · [Offline verifier](../scripts/audit_market_evidence.py)

Across 250 sessions, 670,615 priced observations matched the TWSE and TPEx daily reports, including emerging stocks. Matching historical issuer and venue to the closing roster leaves 664,759 priced security-days for 2,800 securities.

The four sources cover 571,932 priced security-days (86.04%). Display-only disclosures cover 49 securities. A balanced report reconciles buys and sells to the exchange's share count.

| Closing roster | Priced days | Rankings | Display only | Named lots | Balanced ESB shares | Missing |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| TWSE and TPEx ordinary stocks | 491,681 | 5,663 | 112 | 477,614 | 8,292 | 0 |
| Emerging stocks | 76,021 | 0 | 0 | 0 | 76,021 | 0 |
| Other instruments | 97,057 | 2,130 | 103 | 1,997 | 0 | 92,827 |
| **Total** | **664,759** | **7,793** | **215** | **479,611** | **84,313** | **92,827** |

Each priced day counts once. Board transfers can contribute ESB days to a currently listed stock. Named lots pass date, venue and minimum volume checks. Rounding limits how closely those rows can be reconciled. The largest gap is ETFs at 80,214 days.

Reparsing 72 MOPS tables produced 51,837 company rows matching the cache. The eight-quarter window contains 17,248 issuer-periods with three forms, including the separately identified draft prospectus for 7986. November sales matched for 2,364 of 2,367 issuers. The other three registered in December. The report preserves both short names for 15 same-code, same-market differences.

For trade streams, read the subscription count alongside **Symbols with prints**. For a selected symbol, the first unobserved volume plus accepted sizes and subsequent gaps must equal the latest trade counter in feed units. A quote update carries no trade evidence.

### Repeat with retained source reports

Use the matching local cache, rankings database, pinned ZIP, MOPS source HTML (for example `115-3-sii-04.html`), raw monthly JSON files (`TSE`, `OTC`, `ESB`, `PUB` and `reg`) and the prospectus PDF. The verifier writes a new directory containing `audit.json` and a per-symbol `branches.csv` with missing dates.

```sh
python -m scripts.audit_market_evidence --through 2026-12-24 \
  --market "$MARKET_DIR" --rankings "$RANKINGS_DB" --archive "$BRANCH_ZIP" \
  --mops "$MOPS_HTML" --monthly "$MONTHLY_JSON" --prospectus "$PROSPECTUS_PDF" \
  --output ./market-review
```

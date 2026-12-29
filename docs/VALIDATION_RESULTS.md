# A turnover-selected Taiwan momentum replay

## Opening orders · protocol 3

**The fixed EMA rule lost money in all 11 periods.** From 2015 through 28 November 2025 its mean net return was **−12.66%** per period (annual-block bootstrap interval −16.08% to −9.69%). The price index averaged +11.78%, or +1.58% at the portfolio's previous-close exposure. The rule trailed both in every period. Each period starts with NT$10m. These are arithmetic means, including the shorter last period. Dividends are excluded.

[Interactive comparisons](https://fu93.github.io/nexus-quantos/?lang=en#study) · [Study design](EMA_AUCTION_PROTOCOL.md) · [24,225 decisions](site/auction/orders.csv) · [Annual controls](site/auction/controls.csv) · [Daily accounts](site/auction/daily.csv) · [Exit legs](site/auction/fills.csv)

The [design](https://github.com/Fu93/nexus-quantos/commit/eb06287) was recorded after seeing protocols 1 and 2, before this replay. All 23 scenarios use the same 2,660 sessions, five split adjustments, annual rosters and signals. There are 379 unique stocks. The shared 30% allocation limit makes order priority consequential. It is a single risk budget, without historical sector classifications.

| Change from preceding row | Mean net return | Entries in the ten lowest codes of each annual roster |
|---|---:|---:|
| Split-adjusted baseline | −15.05% | 882 / 1,170 (75.38%) |
| Rank by trailing momentum | −15.40% | 84 / 1,267 (6.63%) |
| Reserve whole lots and enforce one opening attempt, retain earlier costs | −15.64% | 185 / 2,573 (7.19%) |
| Apply the two-sided impact model | −12.66% | 190 / 2,594 (7.32%) |

**Priority.** Equal-confidence signals compete on their split-adjusted 20-bar price return, then trailing mean turnover. Unresolved ties receive no capital. Changing priority alone reduced code concentration and lowered return. With the new opening and cost rules, ascending codes returned −10.84%, descending codes −12.54%, and ten seeded random rankings ranged from −13.70% to −11.39%. Momentum has no demonstrated advantage here. Random priorities hash the seed, signal date and code. Each scenario funds its own account from scratch.

**Execution.** After the decision close, the simulation reserves 1,000-share lots against a 10% price increase plus the 5% maximum modeled friction, adverse tick rounding and fees. Next-session opening prices determine effective cost, never quantity. Unused reservations expire. The primary run skipped ten upper-limit openings and one missing quote, with no delayed entries. The historical panel requires valid daily OHLCV for settlement. Daily data cannot establish actual queue position. An unavailable final quote left six random-run positions open (4733 in 2016, 2311 in 2018, 2456 in 2021). After observing those gaps, we added last-mark and zero-recovery columns to keep all comparisons. The fixed, rolling and double-slip portfolios closed in full.

**Costs.** On each side, add 10 bp to Y × sample volatility of 19 split-comparable log returns × √(order value / mean daily turnover). Turnover is close × shares traded. Use 20 completed observations through the signal close for entry, strictly before the sale day for exits. Bound combined slippage at 5%, round against the trader and charge commission and tax separately. Partial and final exits follow the same model. The controls reconcile market P&L less gap, fixed slip, impact plus ticks, commission and tax to realized P&L in cents. Marked positions contribute separately to ending NAV.

| Sensitivity | Mean net return, in listed order |
|---|---|
| Y = 0 / 0.5 / 1 / 2 | −11.46% / −11.79% / −12.66% / −14.20% |
| Starting NT$5m / 10m / 20m / 50m | −12.67% / −12.66% / −13.13% / −14.65% |
| Double fixed slip to 20 bp | −13.87% |
| Rolling fit, 16 settings on the preceding 120 sessions | −8.28% |

**Separate depth check.** A [TWSE MIS snapshot](site/auction/depth.json) dated 29 December 2026 covered 1,091 stocks. Of these, 54 lacked usable trailing history through 24 December and 51 lacked usable books. We swept displayed depth on either side for 1, 5, 10, 20 and 50 lots, measuring incremental VWAP concession from the same-side best quote. We excluded 1,714 incomplete sweeps. An issuer hash separated 737 fitting stocks from 249 held-out stocks. Across 2,072 held-out sweeps, mean absolute error was 13.02 bp at zero impact, 28.86 bp at Y = 1 and 11.70 bp at the fitted Y = 0.370. These observations share books and cover one snapshot. They measure displayed liquidity, not realized auction impact. The later fit never enters the historical replay. Y = 1 remains a stress assumption.

Run `python -m scripts.run_auction_study ../quantos-private-cache --check` after the acquisition step below. For a new diagnostic supply dated local TWSE market snapshots and a separate folder of MIS batches to `python -m scripts.audit_auction_depth MARKET BATCHES --through YYYY-MM-DD --session YYYY-MM-DD`. Add `--capture` only for a new current session. The public artifact retains aggregate diagnostic results, without raw order books.

## Original replay · protocol 1

**The EMA rule lost money in every test period.** Over 2,660 sessions it averaged **−15.21%** net per block. TAIEX averaged **+11.78%**. Even after scaling the index by the prior close's stock exposure, the rule trailed by **17.70 percentage points** on average. The evidence argues against using this rule for trading.

[Compare years interactively](https://fu93.github.io/nexus-quantos/?lang=en#study) · [Frozen protocol](VALIDATION_PROTOCOL.md) · [Daily ledger](site/holdout_daily.csv) · [Exit fills](site/holdout_fills.csv) · [Constituents](site/holdout_inputs.csv) · [Rejected observations](site/holdout_exclusions.csv)

The [protocol was committed before the run](https://github.com/Fu93/nexus-quantos/commit/c213e8c05430e5d3d375b84f68c616b8354e4d48). This is a retrospective out-of-sample test of the tour's [fixed EMA rule](../scripts/benchmark_fixture.py). The 12-stock scanner, paper ticket and fitted ML model are separate experiments. None of their results enter these numbers.

## Split-adjusted replay

The [second account](site/split/holdout.js) uses the same 379 input histories, annual membership, starting cash and training windows. The original protocol and all original ledgers remain available. This is a retrospective correction. The five events below are the full scope of the adjustment.

| First day in new units | Symbol and evidence | New shares per old share |
| --- | --- | ---: |
| 2021-10-18 | [6531 · AP Memory](https://www.apmemory.com/tw/news/%E8%AE%8A%E6%9B%B4%E9%9D%A2%E9%A1%8D?cate=all) | 2 |
| 2022-07-13 | [6415 · TWSE 1110013169](https://www.twse.com.tw/zh/announcement/announcement/detail.html?ECAB8243FDD611ECB2DA005056BE380E=) | 4 |
| 2025-06-30 | [4763 · TWSE 1140010257](https://www.twse.com.tw/zh/announcement/announcement/detail.html?EC22AE98429D11F0AC832D9568472C08=) | 10 |
| 2025-07-21 | [6919 · TWSE 1140012018](https://wwwc.twse.com.tw/zh/announcement/announcement/detail.html?C0BD2493555611F0AC832D9568472C08=) | 10 |
| 2025-08-25 | [2327 · TWSE 1140014444](https://wwwc.twse.com.tw/zh/announcement/announcement/detail.html?802A52346DF311F0AC832D9568472C08=) | 4 |

Prices remain in their traded units. The replay computes EMA, ATR and 20-session momentum on a comparable share basis, converts the indicators back at each observation, and rebases outstanding orders and open inventory on the first new quote. Share counts change while cash and total cost basis stay fixed. No generic price-gap rule infers a split. Dividends, rights and capital reductions remain outside this adjustment.

On July 21, 2025 the pending 6919 order used an ATR of NT$6.137 per new share, down from NT$61.37 per old share. Sizing hit the portfolio cap in all three arms. The original fixed rule bought 819 shares. Replaying the whole account changed the 2025 fixed result from −11.79% to −10.06%. The difference includes later position and cash decisions.

| Mean net return across 11 blocks | Original | Split-adjusted |
| --- | ---: | ---: |
| Fixed | −15.2109% | −15.0542% |
| Double base slippage | −16.4674% | −16.4683% |
| Rolling fit | −7.1872% | −7.1872% |

The corrected fixed rule still lost money in every period. [Daily balances](site/split/holdout_daily.csv) · [Exit legs](site/split/holdout_fills.csv). In integer cents, subtract gap haircut, fixed slippage, impact including ticks, commission and tax from market gross to obtain net. Cash slippage is a subset of fixed slippage. The original reference and drag fields provide an alternative bridge to the same net amount.

## What changed under stress?

Each block starts flat with NT$10 million. All averages weight the 11 blocks equally, including the shorter 2025 period. Treat them as separate experiments. Compounding the reported means or adding the balances would imply an account that never existed.

| Rule | Mean net | 95% interval | Positive blocks | Ahead of TAIEX | Mean exposure | Worst drawdown |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fixed 2 ATR, 5-session limit | −15.21% | −17.40 to −13.28% | 0 / 11 | 0 / 11 | 14.18% | −23.15% |
| Base slippage doubled | −16.47% | −18.81 to −14.34% | 0 / 11 | 0 / 11 | 14.20% | −24.76% |
| Rolling fit | −7.19% | −9.50 to −4.62% | 2 / 11 | 2 / 11 | 21.23% | −15.23% |

- Increasing base slippage from 10 to 20 basis points reduced mean return by 1.26 percentage points. The paired 95% interval was −1.67 to −0.70 points. Entry prices, quantities and later fills can all change.
- Each rolling fit scored 16 stop and holding-period combinations over the preceding 120 sessions. The mean return improved by 8.02 points (6.30 to 9.79). Two blocks were profitable. All eleven trailed the exposure-scaled index.
- The fixed rule trailed full TAIEX by 26.99 points (−34.41 to −18.32) and exposure-scaled TAIEX by 17.70 points (−18.72 to −16.53). The latter earns each daily index return times the previous close's stock weight. It ignores intraday exposure, costs and tracking error. Cash earns zero.

- The intervals resample whole blocks in pairs, with 10,000 draws and seed `20261226`. Eleven observations, differing horizons and possible dependence limit how much they tell us about future markets.

## All periods

All returns below are percentages. The index starts at the selection close. The scaled index, drawdown and exposure columns use the fixed rule's book. 2025 ends on November 28, before the demo period.

| Year | Sessions | Fixed | TAIEX | Scaled | Drawdown | Exposure | 2× slippage | Rolling | Fitted ATR / days |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2015 | 244 | −17.48 | −10.41 | +1.92 | −18.23 | 14.35 | −18.47 | −12.61 | 2.5 / 30 |
| 2016 | 244 | −13.82 | +10.98 | +2.74 | −14.08 | 14.57 | −15.06 | −7.65 | 2.5 / 20 |
| 2017 | 246 | −16.50 | +15.01 | +2.23 | −16.50 | 14.22 | −17.65 | −8.07 | 2 / 30 |
| 2018 | 247 | −19.21 | −8.60 | +1.14 | −19.47 | 14.28 | −21.10 | −8.58 | 3 / 20 |
| 2019 | 242 | −14.04 | +23.33 | +4.70 | −14.04 | 14.38 | −15.07 | −4.08 | 3 / 20 |
| 2020 | 245 | −14.67 | +22.80 | +4.16 | −15.36 | 13.14 | −16.07 | −9.80 | 2 / 30 |
| 2021 | 244 | −13.86 | +23.66 | +4.20 | −14.04 | 14.17 | −15.46 | −9.97 | 3 / 30 |
| 2022 | 246 | −23.15 | −22.40 | −4.70 | −23.15 | 14.16 | −24.76 | −12.00 | 3 / 40 |
| 2023 | 239 | −10.43 | +26.83 | +5.57 | −10.43 | 14.92 | −12.31 | +0.09 | 3 / 40 |
| 2024 | 242 | −12.37 | +28.47 | +3.69 | −17.25 | 14.21 | −14.50 | +0.35 | 3 / 40 |
| 2025 | 221 | −11.79 | +19.93 | +1.67 | −12.22 | 13.65 | −10.68 | −6.73 | 3 / 10 |

## Decisions, costs and data limits

The primary rule generated 24,203 candidates. Position limits rejected 22,301, current holdings blocked 658 and 73 had no later bar in the test. That left 1,171 entries and 1,382 exit fills, including partial sales. The portfolio ended 350 sessions entirely in cash. Three entries occurred after the next index session because an individual stock had no eligible bar. No block required stale final settlement.

Across blocks the average price P&L at modeled fills was **−10.55%** of starting capital. Cash charges (commission, sale tax and fixed slippage where charged in cash) took another **4.66 percentage points**. The fill prices already incorporate modeled market impact and adverse tick rounding. Adding the same slippage twice would overstate costs. `closed_cost_cents` allocates charges to the corresponding exit leg. The daily cash balance recognizes purchase fees on entry.

### Execution attribution

I added this accounting check after the [initial replay](https://github.com/Fu93/nexus-quantos/commit/f60b0046cc7003efd21c5dd2677ae1555d7a1ab6). The [3,733 exit legs](site/holdout_fills.csv) link each partial sale to its symbol, signal session and opening session. The entry reference is the observed open. The exit reference is the engine's trigger before impact and adverse tick alignment. The table reports mean contributions as a percentage of starting capital. Rounding may affect the last decimal.

| Rule | P&L at references | Entry impact & ticks | Exit impact & ticks | Cash charges | Net |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | −0.107 | −5.556 | −4.892 | −4.656 | −15.211 |
| Base slippage doubled | +0.133 | −6.349 | −5.560 | −4.691 | −16.467 |
| Rolling fit | +1.307 | −3.201 | −2.402 | −2.891 | −7.187 |

This calculation keeps fill times, quantities and exit triggers fixed. The first column cannot predict what a new run without trading costs would have earned. The fixed rule actually entered only 131 of the 379 eligible stocks. Equal-confidence ranking and the portfolio caps make results sensitive to which candidates get scarce slots. Five-session time limits accounted for 710 of its 1,382 exits. Actual trading costs would need independent calibration.

### Does an opening print guarantee a fill?

The original study assumes that a marketable order can trade at the open before impact. Its [separate queue sensitivity](site/holdout_opening.csv) keeps the roster and primary rule fixed but rejects buys at the estimated upper daily limit. The test uses yesterday's close as a proxy for the auction reference. Corporate actions and trading resumptions can make that proxy inaccurate. A volume report cannot establish order priority.

The stricter check rejected 27 candidates at the queue stage. The 2021 book took one fewer entry. Recomputing subsequent orders narrowed its loss by NT$76,803.94. The eleven-block mean changed from −15.21% to −15.14%. Every block still lost money.

### What if the next opening quote is missing?

The frozen protocol waits for the next eligible stock bar. By default, the daily engine now expires a day order when its next market session lacks a quote. A missing price alone cannot tell us whether the stock was suspended or the source lost a row. I replayed all four combinations from cash with the same signals and capital. The [yearly comparison](site/holdout_opening.csv) records the results separately from the original study.

| Assumed auction priority | Missing next open | CSV prefix | Entries | Delayed | Mean net per block |
| --- | --- | --- | ---: | ---: | ---: |
| Yes | Wait | `original` | 1,171 | 3 | −15.21% |
| No | Wait | `no_priority` | 1,170 | 3 | −15.14% |
| Yes | Expire | `expiry_only` | 1,168 | 0 | −15.27% |
| No | Expire | `day_order` | 1,167 | 0 | −15.20% |

Six proposals expired. Three would have become positions under the original rule. The February 21, 2022 signal in `3037` entered two sessions later. In 2025, `6919` waited six sessions after July 11 and `2317` waited two after July 29. Replaying with expiry reduced net P&L by NT$29,461.97 in 2022 and NT$33,270.50 in 2025. Other orders could use the freed cash and position slots. Every block still lost money under all four assumptions.

### Correction to the 2025 rolling result

On July 11, 2025, the last unadjusted close of `6919` was NT$1,215 and its 14-session ATR was NT$61.37. [TWSE notice 1140012018](https://wwwc.twse.com.tw/zh/announcement/announcement/detail.html?C0BD2493555611F0AC832D9568472C08=) suspended trading from July 14 through 20 for a [ten-for-one split](https://www.caliwaybiopharma.com/news-detail/2025-stock-split/). Trading resumed on July 21 at NT$133.50. The old share unit and the new one cannot be compared directly.

The rerun selected a three-ATR stop and a 10-session limit using only the training window. The raw-series order implies a stop of `133.50 − 3 × 61.37 = −50.61`. The engine rejected the order. The rolling book lost NT$672,825.87 (6.73%) in 2025. See the [execution review](EXECUTION_REVIEW.md) for how changes to stop handling also affect rolling parameter selection.

The protocol still uses unadjusted quotes. Two ATR gave a positive stop of NT$10.76, so the original fixed study still includes this delayed entry with mismatched units. This is a limitation of the original result. The day-order comparison expires the order on July 14. Neither calculation estimates split-adjusted performance.

### Which positions crossed an ex-date?

I checked the price-only result against [TWSE's ex-right and ex-dividend tables](https://www.twse.com.tw/zh/announcement/ex-right/twt49u.html). This check came after the original study. The rules, order dates, cash and returns above are unchanged. The [118 matches](holdout_distributions.csv) span 60 distinct stock and date pairs. The same event can affect several simulations.

| Rule | Held at the previous close | Cash only | Rights or mixed | Entered on ex-date | Gross cash-only estimate, TWD |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | 27 | 21 | 6 | 9 | 489,177.91 |
| Double slippage | 27 | 20 | 7 | 10 | 458,363.60 |
| Rolling fit | 39 | 35 | 4 | 6 | 861,581.56 |

Each row combines eleven separately funded books. The last column multiplies each cash-only rate by the shares remaining at the previous close. For example, the fixed book bought 9,604 shares of `1303` and sold half before July 18, 2017. At NT$4.50 a share the remaining 4,802 shares imply NT$21,609. A purchase on the ex-date earns zero.

The largest held gap warrants a closer look. The fixed book held 3,455 shares of `1773` on June 28, 2022. On June 29 the [official reference](https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate=20220629&endDate=20220629&response=json) was NT$164, down from NT$208 after [a cash and stock distribution](https://news.cnyes.com/news/id/4891469). The NT$160.50 close was 22.84% below the old close and 2.13% below the new reference. The difference between the old close and the reference cannot be booked as cash. The exit on June 30 still uses the original unadjusted price history.

These figures show the size of an omission. Adding the estimates to the reported returns would ignore payment dates, taxes, rounding, share issuance, changed stop levels and subsequent orders. Rights or mixed distributions have blank cash amounts. Splits such as `6919` are outside this check.

The [annual coverage record](holdout_distributions.json) identifies 8,998 four-digit share records through November 28, 2025, including 1,126 on those years' rosters. Thirteen roster events have dates outside the index calendar. We kept those dates as published. One overlapped a holding. The rolling account carried 2,319 shares of 1503 from July 23 across the announced July 24, 2024 ex-date. The next index session was July 26. The estimate of NT$6,957 uses the previous close’s shares. The ledger adds no session or payment. The hashes cover eligible codes, dates, event types and cash-only rates. The raw exchange files stay in the local cache.

From the repository root, check the published events offline. The verifier recomputes quantities and estimated claims across all three rules. Completeness requires the source tables.

```sh
python -m scripts.audit_distributions
```

After installing the project, fetch the eleven public tables explicitly and compare all eligible records. Omit `--fetch` to use a populated directory offline. If a source has changed, add `--output ../new-comparison` to write a separate reconstruction to a new directory.

```sh
python -m scripts.audit_distributions --cache ../twse-ex-dates --fetch
```

### Scope of the original replay

- **Membership.** Each prior year-end's 100 highest-turnover eligible TWSE codes produced 379 distinct stocks. All 1,100 selection closes matched FinMind to the cent. Every selected stock had at least one eligible observation in its test year. One-day turnover selection can concentrate unusual events.
- **Missing observations.** Between 2014 and the cutoff, 1,031,114 stock rows yielded 1,021,878 usable observations. The excluded rows had inconsistent OHLC ranges (7,260), no positive volume (1,469) or nonpositive prices (507). During the actual test, 630 of 266,000 stock-session pairs lacked eligible bars. The [exclusion file](site/holdout_exclusions.csv) covers rejected rows. Provider omissions have no row to reject.
- **Corporate actions.** Prices exclude dividends, rights, splits and conversions. There were 58 opening gaps larger than 11% in absolute terms. The fixed and doubled-slippage portfolios each held `1773` over the gap on June 29, 2022. The rolling portfolio held none of these gaps. Price discontinuities can distort indicators and exits even without a position on that date.
- **Execution.** The study uses the existing T+1 opening model with the breaker disabled. With no historical sector feed, the engine places all names under one 30% industry cap. Equal-confidence candidates compete in code order. With no market regime series it uses the engine's default `bull` parameters. The model permits individual shares, approximates price limits and uses daily bars. Actual queues, historical odd-lot rules, commission discounts and execution capacity are unverified.
- **Data vintages.** The public feeds can revise history. The filters and ledger checks cannot reconstruct original vintages. The rule was designed with knowledge of historical markets. No parameter was chosen using this replay's test results.

## Reproduce the checks

A source checkout and Python's standard library suffice for the first check.

```sh
python -I -S scripts/verify_holdout.py
```

The [verifier](../scripts/verify_holdout.py) checks the protocol and file digests, membership sizes, exclusions, dates, cash plus securities, lagged weights, drawdowns, per-fill costs, entry timing, daily inventory, final settlement and paired means. The [tests](../tests/test_holdout_published.py) also recompute the bootstrap intervals and verify that changes as small as one cent fail reconciliation.

To regenerate orders, install the project per the [quick start](../README.md#quick-start). Choose an empty, private directory outside the checkout. Only the first command below downloads public data. Respect the provider's terms and quotas. The acquisition takes roughly two hours with default spacing and resumes from validated responses.

```sh
python -m scripts.holdout_sources ../quantos-private-cache
python -m scripts.run_holdout ../quantos-private-cache --check
python -m scripts.run_holdout ../quantos-private-cache --frozen --check
python -m scripts.run_holdout ../quantos-private-cache --frozen --opening-sensitivity --check
```

[Acquisition](../scripts/holdout_sources.py) reads public TWSE and FinMind data. [Replay](../scripts/run_holdout.py) runs offline and compares normalized input fingerprints, exclusions, daily balances and the [report](site/holdout.js) byte for byte. Use `--output ../my-replay` instead of `--check` to inspect a different vintage separately. Raw provider responses remain outside the repository. The default command checks the split-adjusted account. Use `--frozen` for the original files, which previously matched on Python 3.12 and 3.13.

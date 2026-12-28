# A turnover-selected Taiwan momentum replay

**The EMA rule lost money in every test period.** Over 2,660 sessions it averaged **−15.30%** net per block. TAIEX averaged **+11.78%**. Even after scaling the index by the prior close's stock exposure, the rule trailed by **17.94 percentage points** on average. The evidence argues against using this rule for trading.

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

On July 21, 2025 the pending 6919 order used an ATR of NT$6.137 per new share, down from NT$61.37 per old share. Sizing hit the portfolio cap in all three arms. The original fixed rule bought 818 shares. Replaying the whole account changed the 2025 fixed result from −11.88% to −10.18%. The difference includes later position and cash decisions.

| Mean net return across 11 blocks | Original | Split-adjusted |
| --- | ---: | ---: |
| Fixed | −15.2989% | −15.1444% |
| Double base slippage | −16.5598% | −16.5607% |
| Rolling fit | −6.1557% | −6.1557% |

The corrected fixed rule still lost money in every period. [Daily balances](site/split/holdout_daily.csv) · [Exit legs](site/split/holdout_fills.csv). In integer cents, subtract gap haircut, fixed slippage, impact including ticks, commission and tax from market gross to obtain net. Cash slippage is a subset of fixed slippage. The original reference and drag fields provide an alternative bridge to the same net amount.

## What changed under stress?

Each block starts flat with NT$10 million. All averages weight the 11 blocks equally, including the shorter 2025 period. Treat them as separate experiments. Compounding the reported means or adding the balances would imply an account that never existed.

| Rule | Mean net | 95% interval | Positive blocks | Ahead of TAIEX | Mean exposure | Worst drawdown |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fixed 2 ATR, 5-session limit | −15.30% | −17.57 to −13.32% | 0 / 11 | 0 / 11 | 14.22% | −23.65% |
| Base slippage doubled | −16.56% | −19.00 to −14.39% | 0 / 11 | 0 / 11 | 14.24% | −25.44% |
| Rolling fit | −6.16% | −9.06 to −2.99% | 1 / 11 | 2 / 11 | 20.98% | −14.52% |

- Raising the base slippage input from 10 to 20 basis points reduced mean return by 1.26 points. The paired 95% interval was −1.67 to −0.71 points. Entry prices, quantities and later fills can change along with costs.
- Each rolling fit used only the preceding 120 sessions. The engine selected from the frozen 16 pairs of stop distance and holding limit. It scored all 11 fits. This improved mean return by 9.14 points (6.82 to 11.49) but still trailed the exposure-scaled index in every block. Its only profitable block was 2024.
- The primary rule trailed full TAIEX by 27.08 points (−34.45 to −18.53) and exposure-scaled TAIEX by 17.94 points (−18.90 to −16.90). The latter benchmark earns each daily index return times the previous close's stock weight. It ignores intraday exposure, costs and tracking error. Cash earns zero.
- The intervals resample whole blocks in pairs, with 10,000 draws and seed `20261226`. Eleven observations, differing horizons and possible dependence limit how much they tell us about future markets.

## All periods

All returns below are percentages. The index starts at the selection close. The scaled index, drawdown and exposure columns use the fixed rule's book. 2025 ends on November 28, before the demo period.

| Year | Sessions | Fixed | TAIEX | Scaled | Drawdown | Exposure | 2× slippage | Rolling | Fitted ATR / days |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2015 | 244 | −17.69 | −10.41 | +2.20 | −18.43 | 14.38 | −18.67 | −13.27 | 2.5 / 30 |
| 2016 | 244 | −13.95 | +10.98 | +2.66 | −14.21 | 14.58 | −15.19 | −7.25 | 2 / 20 |
| 2017 | 246 | −16.58 | +15.01 | +2.23 | −16.58 | 14.22 | −17.72 | −8.30 | 2 / 30 |
| 2018 | 247 | −19.27 | −8.60 | +1.14 | −19.54 | 14.28 | −21.04 | −7.95 | 3 / 20 |
| 2019 | 242 | −13.79 | +23.33 | +4.70 | −13.79 | 14.37 | −14.81 | −0.01 | 3 / 40 |
| 2020 | 245 | −14.80 | +22.80 | +4.60 | −15.48 | 13.24 | −16.18 | −9.05 | 2 / 30 |
| 2021 | 244 | −13.89 | +23.66 | +4.20 | −14.08 | 14.17 | −15.50 | −11.40 | 2.5 / 20 |
| 2022 | 246 | −23.65 | −22.40 | −4.94 | −23.65 | 14.21 | −25.44 | −10.57 | 3 / 40 |
| 2023 | 239 | −10.82 | +26.83 | +5.38 | −10.82 | 14.97 | −12.71 | −0.26 | 3 / 40 |
| 2024 | 242 | −11.97 | +28.47 | +3.35 | −17.10 | 14.21 | −14.11 | +3.95 | 3 / 20 |
| 2025* | 221 | −11.88 | +19.93 | +3.49 | −12.31 | 13.79 | −10.78 | −3.58 | 3 / 20 |

## Decisions, costs and data limits

The primary rule generated 24,203 candidates. Position limits rejected 22,301, current holdings blocked 658 and 73 had no later bar in the test. That left 1,171 entries and 1,386 exit fills, including partial sales. The portfolio ended 343 sessions entirely in cash. Three entries occurred after the next index session because an individual stock had no eligible bar. No block required stale final settlement.

Across blocks the average price P&L at modeled fills was **−10.64%** of starting capital. Cash charges (commission, sale tax and fixed slippage where charged in cash) took another **4.66 percentage points**. The fill prices already incorporate modeled market impact and adverse tick rounding. Adding the same slippage twice would overstate costs. `closed_cost_cents` allocates charges to the corresponding exit leg. The daily cash balance recognizes purchase fees on entry.

### Execution attribution

I added this accounting check after the [initial replay](https://github.com/Fu93/nexus-quantos/commit/f60b0046cc7003efd21c5dd2677ae1555d7a1ab6). The [3,758 exit legs](site/holdout_fills.csv) link each partial sale to its symbol, signal session and opening session. The entry reference is the observed open. The exit reference is the engine's trigger before impact and adverse tick alignment. The table reports mean contributions as a percentage of starting capital. Rounding may affect the last decimal.

| Rule | P&L at references | Entry impact & ticks | Exit impact & ticks | Cash charges | Net |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | −0.205 | −5.552 | −4.886 | −4.656 | −15.299 |
| Base slippage doubled | +0.022 | −6.345 | −5.543 | −4.694 | −16.560 |
| Rolling fit | +2.459 | −3.281 | −2.394 | −2.940 | −6.156 |

This calculation keeps fill times, quantities and exit triggers fixed. The first column cannot predict what a new run without trading costs would have earned. The fixed rule actually entered only 131 of the 379 eligible stocks. Equal-confidence ranking and the portfolio caps make results sensitive to which candidates get scarce slots. Five-session time limits accounted for 710 of its 1,386 exits. Actual trading costs would need independent calibration.

### Does an opening print guarantee a fill?

The original study assumes that a marketable order can trade at the open before impact. Its [separate queue sensitivity](site/holdout_opening.csv) keeps the roster and primary rule fixed but rejects buys at the estimated upper daily limit. The test uses yesterday's close as a proxy for the auction reference. Corporate actions and trading resumptions can make that proxy inaccurate. A volume report cannot establish order priority.

The stricter check rejected 27 candidates at the queue stage. Most would also have failed later checks. Only one original entry disappeared, `9103` on May 18, 2021. That opening print of NT$37.00 was the estimated ceiling after a NT$33.65 close. The original position lost NT$82,834.55. Recomputing subsequent orders, the year's loss shrank by NT$76,716.86, from 13.89% to 13.13%. The mean of all eleven blocks moved from −15.30% to −15.23%. Every block still lost money.

One correction affects training only. On October 13, 2014, `2408` traded at a single price of NT$50.40, consistent with the then-current 7% lower band on NT$54.10. The simulator carries the position instead of assuming an immediate sale. The first training Sharpe changed from −1.70867946 to −1.78652616. The chosen 2.5 ATR stop and 30-session cap did not change. All out-of-sample fills, daily balances and block returns were identical on replay.

### What if the next opening quote is missing?

The frozen protocol waits for the next eligible stock bar. By default, the daily engine now expires a day order when its next market session lacks a quote. A missing price alone cannot tell us whether the stock was suspended or the source lost a row. I replayed all four combinations from cash with the same signals and capital. The [yearly comparison](site/holdout_opening.csv) records the results separately from the original study.

| Assumed auction priority | Missing next open | CSV prefix | Entries | Delayed | Mean net per block |
| --- | --- | --- | ---: | ---: | ---: |
| Yes | Wait | `original` | 1,171 | 3 | −15.30% |
| No | Wait | `no_priority` | 1,170 | 3 | −15.23% |
| Yes | Expire | `expiry_only` | 1,168 | 0 | −15.36% |
| No | Expire | `day_order` | 1,167 | 0 | −15.29% |

Six proposals expired. Three would have become positions under the original rule. The February 21, 2022 signal in `3037` entered two sessions later. In 2025, `6919` waited six sessions after July 11 and `2317` waited two after July 29. Together those positions earned NT$78,670.88. Replaying the account with expiry reduced net profit by NT$29,294.27 in 2022 and NT$33,244.42 in 2025. Other orders could use the freed cash and position slots. Every block still lost money under all four assumptions.

### Correction to the 2025 rolling result

On July 11, 2025, the last unadjusted close of `6919` was NT$1,215 and its 14-session ATR was NT$61.37. [TWSE notice 1140012018](https://wwwc.twse.com.tw/zh/announcement/announcement/detail.html?C0BD2493555611F0AC832D9568472C08=) suspended trading from July 14 through 20 for a [ten-for-one split](https://www.caliwaybiopharma.com/news-detail/2025-stock-split/). Trading resumed on July 21 at NT$133.50. The old share unit and the new one cannot be compared directly.

The rolling run had selected a three-ATR stop and a 20-session limit before 2025. The previous engine bought 560 shares even though the implied stop of `133.50 − 3 × 61.37` was **−NT$50.61**. The corrected engine rejects any order with a nonpositive stop. This changed 91 daily balances, starting on July 21. The 2025 rolling loss fell from 4.33% to 3.58%, and the mean loss from 6.22% to 6.16%. The [earlier results](https://github.com/Fu93/nexus-quantos/blob/3827dd7d68975ddcb7fcfebdb1a3cf207a9a3411/docs/VALIDATION_RESULTS.md) and [earlier fills](https://github.com/Fu93/nexus-quantos/blob/3827dd7d68975ddcb7fcfebdb1a3cf207a9a3411/docs/site/holdout_fills.csv) remain available for comparison. All 11 fits, the rosters, the primary and doubled-slippage ledgers and the first ten rolling blocks are unchanged.

The protocol still uses unadjusted quotes. Two ATR gave a positive stop of NT$10.76, so the original fixed study still includes this delayed entry with mismatched units. This is a limitation of the original result. The day-order comparison expires the order on July 14. Neither calculation estimates split-adjusted performance.

### Which positions crossed an ex-date?

I checked the price-only result against [TWSE's ex-right and ex-dividend tables](https://www.twse.com.tw/zh/announcement/ex-right/twt49u.html). This check came after the original study. The rules, order dates, cash and returns above are unchanged. The [112 matches](holdout_distributions.csv) span 52 distinct stock and date pairs. The same event can affect several simulations.

| Rule | Held at the previous close | Cash only | Rights or mixed | Entered on ex-date | Gross cash-only estimate, TWD |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | 27 | 21 | 6 | 9 | 489,197.20 |
| Double slippage | 27 | 20 | 7 | 10 | 458,457.75 |
| Rolling fit | 34 | 29 | 5 | 5 | 769,613.51 |

Each row combines eleven separately funded books. The last column multiplies each published cash-only rate by the shares that remained at the prior close, before any sale on the ex-date. For example, the fixed book bought 9,598 shares of `1303` and sold half before July 18, 2017. At NT$4.50 per share, only 4,799 shares count, giving NT$21,595.50. A purchase on the ex-date earns zero. Crediting the eight cash-only purchases on that date would have overstated this estimate by NT$255,186.60.

The largest held gap warrants a closer look. The fixed book held 3,435 shares of `1773` on June 28, 2022. On June 29 the [official reference](https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate=20220629&endDate=20220629&response=json) was NT$164, down from NT$208 after [a cash and stock distribution](https://news.cnyes.com/news/id/4891469). The NT$160.50 close was 22.84% below the old close and 2.13% below the new reference. The difference between the old close and the reference cannot be booked as cash. The exit on June 30 still uses the original unadjusted price history.

These figures show the size of an omission. Adding the estimates to the reported returns would ignore payment dates, taxes, rounding, share issuance, changed stop levels and subsequent orders. Rights or mixed distributions have blank cash amounts. Splits such as `6919` are outside this check.

The [annual coverage record](holdout_distributions.json) identifies 8,998 four-digit share records through November 28, 2025, including 1,126 on those years' rosters. Thirteen roster events have dates outside the index calendar. We kept those dates as published. None overlapped an order or holding. The hashes cover eligible codes, dates, event types and cash-only rates. The raw exchange files stay in the local cache.

From the repository root, check the published events offline. The verifier recomputes quantities and estimated claims across all three rules. Completeness requires the source tables.

```sh
python -m scripts.audit_distributions
```

After installing the project, fetch the eleven public tables explicitly and compare all eligible records. Omit `--fetch` to use a populated directory offline. If a source has changed, add `--output ../new-comparison` to write a separate reconstruction to a new directory.

```sh
python -m scripts.audit_distributions --cache ../twse-ex-dates --fetch
```

### What the inputs cannot establish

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

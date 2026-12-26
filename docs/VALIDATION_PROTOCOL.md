# Taiwan equity replay protocol · version 1

Frozen before running the extended panel. The question is whether the repository's
[EMA stress rule](../scripts/benchmark_fixture.py) survives trading frictions
over a much longer period and a changing universe. The dashboard scanner is a
different strategy. Results for this rule cannot validate the scanner, a fitted
ML model, a broker connection or future profitability.

## Universe known at the decision date

- Test 2015 through 2025 in eleven separate calendar blocks. End the final
  block on 2025-11-28, before the bundled demo begins. Use 2014 for warm-up.
- Take the 100 highest traded values on the **last exchange session of the
  previous year** from TWSE's [MI_INDEX](https://www.twse.com.tw/zh/trading/historical/mi-index.html)
  table, type `ALLBUT0999`. Restrict to four-digit codes starting with 1–9,
  positive value and a traded close. Break ties by ascending code. Keep the
  membership unchanged through the block, including names that later disappear.
  A single day's turnover can overweight event-driven stocks.
- Use public [FinMind](https://finmindtrade.com/) `TaiwanStockPrice` bars
  for the roster and TAIEX. Use TAIEX sessions as the clock. Check the
  year-end closes against TWSE and record gaps. Never replace missing names
  with today's listings, interpolate quotes or use a paid endpoint.
- Evaluate traded, unadjusted OHLCV only. Report price returns in TWD. The
  study excludes cash distributions, rights, conversions and split adjustments.
  Count absolute overnight gaps above 11% and positions spanning them. Keep
  these observations visible. They can distort both stops and returns.
  No point-in-time industry file is assumed. All names share the engine's
  single unclassified industry bucket and its 30% entry cap.

## Frozen decisions

1. Start each test with TWD 10 million cash. Evaluate the first session and
   every fourth session thereafter. Require at least 65 traded observations
   through the current close and a trade that day. Enter long candidates with
   close above EMA21, close above 1.02 times the close 20 observations ago
   and positive ATR. Use the existing short-horizon rule, confidence 78,
   two ATR stop and the engine's preset holding period. Retain the stress
   test's disabled circuit breaker. Do not optimize the primary rule.
2. Use QuantOS T+1 opening execution, stop first on ambiguous bars, statutory
   commissions and stock sale tax, volume-dependent impact, the engine's
   default risk budget and position caps. Force settlement at each block end.
   Report any settlement that relies on a stale quote. Include cash days and
   no-trade blocks. The independent blocks do not form one funded account.
3. Run two separate checks without choosing a winner after the fact.
   Double the base slippage input for the cost stress. For a rolling
   alternative, select the highest finite daily-return Sharpe among the
   existing 16 pairs of ATR multipliers (1.5, 2, 2.5, 3) and holding limits
   (10, 20, 30, 40 sessions) on the preceding 120 sessions only. Break ties
   in listed order. The selection-date roster is known at this fit date.
   Start the test flat, freeze the pair and report any unscorable fit.
4. Compare net returns with TAIEX from the preceding close through the last
   close, zero-interest cash, and a diagnostic TAIEX return scaled by the
   portfolio's previous closing exposure. This diagnostic ignores timing
   within a session, costs and tracking error. It is no investable hedge.
   Show all blocks, entries, exits, flat days, costs, drawdowns and the
   arithmetic mean across blocks. Report dispersion with a paired 95%
   bootstrap interval resampling entire blocks (10,000 draws, seed 20261226).
   Eleven partially dependent market regimes give limited precision.

## Interpretation and audit

This is a retrospective out-of-sample exercise. The rules were developed with
knowledge of historical markets, and data providers can revise old records.
The original quote vintages, trade queues and adjustments are unavailable.
The results cannot certify a tradable edge. Report losses and discrepancies
alongside positive outcomes. Record any deviation from this document,
preserve a digest of the actual inputs and publish derived evidence only.
Verify the cash ledger in cents, strict signal-before-entry ordering,
window isolation, and invariance to appending future observations.

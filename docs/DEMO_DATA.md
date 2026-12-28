# Reproducing the 12-symbol research case

The 12-symbol replay earned **NT$8,346.70** on NT$1 million over 219 sessions from January 23 to December 21, 2026. This result is small compared with the cost of trading and the effect of a single change in execution assumptions. The [decision card](site/index.html#decision) blocks the December 14 signal for 2603. The last 20 medium-term exits had a 35% win rate and a trade Sharpe of −3.35. Only the Sharpe failed its threshold.

## What changed

[TWSE notice 1140019287](https://wwwc.twse.com.tw/zh/announcement/announcement/detail.html?A694003BA9A111F0AC832D9568472C08=) announced a 7-for-1 split of ETF `0052`. Trading was suspended from November 19 to 25, 2025 and resumed on November 26. The archived CSV had already converted November 17 and 18. It left the preceding 16 prices and volumes in old units. That made the November 17 open of 35.76 appear 85.61% below the prior close of 248.50.

In a new, private [demo workspace](../scripts/seed_demo_snapshot.py), the first 16 prices are divided by seven and all 18 pre-split exchange share counts are multiplied by seven. The prior close is now 35.50 in the same units. The next two days retain their original rounded values. All five sessions without trading stay empty. The conversion is specific to the fingerprint of that archived file. This early history initializes indicators. All decisions and fills in the replay occur after the split. We never simulate an order at one of these converted prices. The source files remain unchanged.

## What the split means for portfolio allocation

```bash
quantos hrp --symbols 0052,0051,1104 --source demo --max-weight 1
```

The portfolio commands use the [same verified conversion](../core/frozen_prices.py) in memory. With mixed units, the November 17 close implied a one-session loss of 85.69%. The adjusted change was a gain of 0.20%. Across 236 common return intervals, the weight assigned to 0052 changes from 2.25% to 13.26%. The interval across the suspension spans multiple trading days. HRP reports the correction under `split_adjustments` when the sample includes converted prices. Local inputs must already use consistent units.

## Replay inputs and execution assumptions

Each run uses a separate process and a fresh workspace. Starting cash, the calendar, fee rates and 74 scan dates stay fixed. The opening-price sensitivity changes only how the strategy values favorable overnight gaps at profit targets. The other variants change the historical inputs. Net P&L already includes charges.

| Data and profit target policy | Candidates | Entries | Exit fills | Charges (NT$) | Net P&L (NT$) |
|---|---:|---:|---:|---:|---:|
| Archived prices and volumes with mixed split units | 324 | 75 | 125 | 31,751.81 | 7,152.54 |
| Split adjustment on the original archive | 329 | 79 | 131 | 32,856.30 | 8,100.08 |
| **Published demo** with TWSE closing prices, full-day volumes and quarterly filings | 333 | 79 | 131 | 32,866.88 | 8,346.70 |
| Published data with favorable gaps valued at the open | 333 | 79 | 131 | 33,179.21 | 21,837.76 |
| Consistent units and TWSE full-day share counts | 332 | 79 | 131 | 32,867.01 | 8,909.42 |
| TWSE counts with 0052 indicator history starting at resumption | 326 | 76 | 127 | 32,495.71 | 15,910.09 |

The volume experiments use the original archive dates. The final variant discards the 18 observations before resumption, changing when 0052 first qualifies for screening. The published and opening-price runs share the complete bars and filings. All six runs exclude cash dividends.

### Shared closing dates and decision history

The Command Center, [static case](site/index.html), and [exclusion runs](../scripts/audit_demo_universe.py) use the same [staging function](../scripts/seed_demo_snapshot.py). The 120 common closes run from June 29 through December 21, 2026. The portfolio returned −1.63% and TAIEX returned −12.18%. Positions averaged 5.30% of equity, with 88 closes entirely in cash.

With the original dates, substituting official full-day volume raised the signal count from 329 to 332. The complete calendar and filings produced 333 candidates, 79 entries and 131 exits. Use the [execution review](EXECUTION_REVIEW.md) to distinguish this input comparison from the rerun with corrected stops.

## What if one symbol is left out?

TSMC contributed NT$13,778.02. The remaining trades sum to −NT$5,431.32. Rescanning the other eleven stocks gives −NT$4,255.46. The NT$1,175.86 difference measures how reselecting and resizing positions affects this account.

[Explore the 12 exclusions](https://fu93.github.io/nexus-quantos/?lang=en#universe-audit) · [Download the comparison](site/case-universe.csv) · [Inspect the runner](../scripts/audit_demo_universe.py)

| Symbol left out | Remaining original P&L | New positions | Rerun P&L | Shared candidates with a different decision reason |
|---|---:|---:|---:|---:|
| 0050 | −5,020.59 | 73 | −10,030.20 | 18 |
| 0051 | +12,167.86 | 71 | +19,849.94 | 10 |
| 0052 | +7,265.60 | 71 | +3,394.64 | 17 |
| 1104 | +15,821.84 | 79 | +22,622.91 | 11 |
| 2308 | +22,384.81 | 75 | +16,528.09 | 17 |
| 2317 | +7,608.96 | 75 | +15,253.77 | 11 |
| 2330 | −5,431.32 | 74 | −4,255.46 | 22 |
| 2382 | +14,711.12 | 74 | +21,431.19 | 13 |
| 2412 | +8,346.70 | 79 | +8,346.70 | 0 |
| 2454 | −5,313.90 | 72 | +1,581.84 | 14 |
| 2603 | +15,324.64 | 77 | +9,519.43 | 16 |
| 2881 | +3,947.98 | 73 | +23,511.34 | 18 |

Only the runs excluding 0050 or 2330 lost money. Removing 2454 changes the sign of the result depending on whether the other trades are held fixed or recalculated. We chose the exclusions after observing the original result. Any selection based on this table needs an independent evaluation.

### Follow a replacement

The [scanner](../taiwan_strategy/facade.py) keeps up to ten long candidates per date and applies industry limits. Excluding 2330 added three candidates. The May 7 and May 12 signals for 2881 and the June 5 signal for 2603 all led to entries. The decision reason also changed for 22 candidates shared by the two runs.

A candidate is identified by symbol and signal date. Added, removed and changed counts compare the other eleven symbols only. A changed reason includes switches between two different rejections. This count does not measure changes in quantities or fill prices.

### Rerun the comparison

From a checkout with the application dependencies installed, use either command. The first compares one exclusion with the baseline. The second runs all exclusions and retains the decisions, exit fills and daily balances for each run in a new directory. Both commands work offline.

```bash
python -m scripts.audit_demo_universe --omit 2330
python -m scripts.audit_demo_universe --jobs 2 --output-dir reports/exclusions
```

Each process starts with the same NT$1 million, historical bars, market references, 74 scan dates and 219 measured sessions. The script fixes the calendar before changing the investable list. Only 2317 has prices on the first two warm-up dates. Dropping those dates would move the first scan from January 23 to January 27. If an exclusion would remove a measured trading date, the comparison stops.

The runner compares the three baseline ledgers byte for byte with the published CSVs, reconciles each rerun and checks the selected rows against the public table. Preserve leading zeroes by importing symbol columns as text. The `ALL` directory is the baseline. Each other directory is named for the excluded symbol.

## What the modeled prices mean

The public files contain all [333 decisions](site/case-decisions.csv), [131 exits](site/case-exits.csv) and [219 daily balances](site/case-daily.csv). Import `stock_id` as text. Join decisions and exits by `stock_id` and `signal_date`. Blank scan fields indicate a day without a scheduled scan. The first daily return is blank because there is no prior close in this run.

Run `quantos demo`, open `ATTR` in the terminal and expand **From reference prices to net P&L**. The positions tab exports every leg to CSV. The daily file under `RISK` contains the same run ID. Recombine the fills for each symbol and signal date before computing the win rate. Use the actual exit quantities to apportion each entry price difference. The calculation below uses the published sizes throughout.

| Step | Change (NT$) | Running P&L (NT$) |
|---|---:|---:|
| Next open to exit reference, crediting better opens on overnight targets | | 86,335.80 |
| Cap 23 favorable opening gaps at the profit target | −14,020.90 | 72,314.90 |
| Entry price impact and adverse tick rounding | −19,110.71 | 53,204.19 |
| Exit price impact and adverse tick rounding | −11,990.61 | 41,213.58 |
| Entry charges | −8,626.79 | 32,586.79 |
| Exit charges, including any fixed slippage charged in cash | −24,240.09 | **8,346.70** |

The execution CSV now separates simulated fills from their effective accounting values. For the same 131 exit legs, a second reconciliation by cost category gives the following amounts.

| Component | NT$ |
| --- | ---: |
| Simulated fill P&L before deductions | 86,335.80 |
| Target cap on favorable gaps | −14,020.90 |
| Base slippage | −12,141.99 |
| Additional impact and adverse tick rounding | −23,125.53 |
| Commission | −17,312.26 |
| Tax | −13,471.52 |
| Net | **8,346.70** |

Use `entry_fill` and `exit_fill` for the simulated prices. All are inside the observed daily ranges. The daily bar cannot establish queue position. The older `entry_price` and `exit_price` fields preserve the effective values used for sizing, charges and settlement. Each exit leg carries its share of the entry costs. Base slippage is allocated up to the actual price drag, then the balance goes to impact and tick rounding. Cash-only slippage (`cash_slippage_twd`, NT$2,081.99) is already part of `fixed_slippage_twd`. Jointly settled fee and tax rounding goes to commission. The two tables reconcile the same account, so use one calculation at a time.

The adjusted prices for **15 entries and 22 exits** are outside their daily ranges. On 10 of those exits even the capped target was below the low. For example, 2330 opened at NT$2,280 on April 27 and traded between NT$2,265 and NT$2,330. The model capped the second target at NT$2,200 and credited NT$2,195 after impact. These effective prices model a cost. The daily bar cannot prove an order would have traded there. The replay never uses the eventual high or low to improve an earlier fill.

Replaying the whole account with the opening rule raises net P&L by NT$13,491.06. Adding NT$14,020.90 to the published result would miss changes in cash, later position sizes and charges. The main case retains the original conservative cap. Neither rule measures queue priority.

The archive lacks dated stock-loan inventory. All four short candidates remain in the decision file with `short_inventory_unavailable` and none creates a simulated fill. The scanner omits missing fundamental observations from cross-sectional calculations. ETF prices follow their own tick ladder. Historical reports generated before these checks used different assumptions and cannot be compared as strategy improvements.

## What the exchange comparison can establish

- Across 156 [TWSE STOCK_DAY](https://www.twse.com.tw/zh/trading/historical/stock-day.html) reports, all 2,894 traded rows in the 12 archived files have a corresponding date. Only the two already converted observations differed in price by more than NT$0.005. Both agree within that tolerance in new units. Three zero-volume placeholders do not enter the replay.
- Archived share counts differ from exchange totals on **2,889 rows**. On 678 rows the absolute difference exceeds 10% of the exchange count. For example, on December 21, 2026, 2330 has 17,854,161 shares in the archive and 28,841,692 in the exchange report. The archive does not document enough about trade coverage to attribute the difference to a specific type of trade. Do not apply a constant multiplier.
- The bundled daily series and the December 22 cross-sectional `daily_quotes` snapshot serve different purposes. The [snapshot](INVARIANTS.md#restoring-comparable-volumes-in-the-december-22-snapshot) uses exchange shares on both boards. The published replay uses the [3,055 official observations](../examples/demo_twse_shares.csv) matched by date and symbol. Each raw count remains in the units traded that day. For 0052 indicators only, all 18 pre-split counts are multiplied by seven, including November 17 and 18. The comparison runs retain the historical provider inputs.
- The archive contains 265 TAIEX closes through December 18, 2026. The completed replay adds the December 21 close of 39,520.69. The separate [11-period study](VALIDATION_RESULTS.md) uses its own universe and calendar.

## Quarterly disclosures

The 12-symbol replay includes nine ordinary shares and three ETFs. As of the November 2026 reporting window, all nine companies have ROE. The quarterly nine-item score applies to the eight industrial companies. Financial holding company 2881 uses its reported EPS and ROE.

| Measures | Equity codes |
|---|---|
| ROE and quarterly score | 1104, 2308, 2317, 2330, 2382, 2412, 2454, 2603 |
| ROE and financial holding EPS | 2881 |

The [filing loader](../scripts/demo_filings.py) stages quarterly statements in the isolated workspace. The [point-in-time service](../core/pit_engine.py) selects eligible observations for each signal date.

## Reproduce the comparison

Use a [source installation](../README.md#quick-start). The first two commands need no network. The first recomputes the archived, split-only, published and opening-price cases. The second checks the published walkthrough against the generated case file.

```sh
python -m scripts.audit_demo_bars --replay
python scripts/export_demo_case.py --check
```

The optional comparison needs public historical reports. Use a private folder outside the checkout and respect the exchange's terms and quotas. Only `--fetch` downloads data. The collector spaces requests by at least 3.5 seconds, normally taking more than ten minutes. It stops on errors and reuses validated responses. Keep the raw reports private.

```sh
python -m scripts.audit_demo_bars --cache ../quantos-bars --fetch
python -m scripts.audit_demo_bars --cache ../quantos-bars --replay
```

The second command reads the cache offline and runs all six variants. The [auditor](../scripts/audit_demo_bars.py) checks the normalized symbol, date, price and share count digest before replay. A later data revision should be investigated separately. Existing workspaces from format 3 remain intact. `quantos demo` rebuilds the current case in a temporary directory when needed.

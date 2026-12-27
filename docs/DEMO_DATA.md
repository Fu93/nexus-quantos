# How one split changed the walkthrough

The 12-symbol replay earned **NT$6,616.55** after costs on NT$1 million from January 23 to December 21, 2026. Correcting the units of a single ETF cut the previously reported profit by NT$6,298. The historical [decision card](site/index.html#decision) still blocks the December 14 entry for 2603. Its last 20 medium-term exits now have a 40% win rate and a trade Sharpe of −1.64.

## What changed

[TWSE notice 1140019287](https://wwwc.twse.com.tw/zh/announcement/announcement/detail.html?A694003BA9A111F0AC832D9568472C08=) announced a 7-for-1 split of ETF `0052`. Trading was suspended from November 19 to 25, 2025 and resumed on November 26. The archived CSV had already converted November 17 and 18. It left the preceding 16 prices and volumes in old units. That made the November 17 open of 35.76 appear 85.61% below the prior close of 248.50.

In a new, private [demo workspace](../scripts/seed_demo_snapshot.py), the first 16 prices are divided by seven and the corresponding share counts are multiplied by seven. The prior close is now 35.50 in the same units. The next two days retain their original rounded values. All five sessions without trading stay empty. The conversion is specific to the fingerprint of that archived file. This early history initializes indicators. All decisions and fills in the replay occur after the split. We never simulate an order at one of these converted prices. The source files remain unchanged.

## What the split means for portfolio allocation

```bash
quantos hrp --symbols 0052,0051,1104 --source demo --max-weight 1
```

The portfolio commands use the [same verified conversion](../core/frozen_prices.py) in memory. With mixed units, the November 17 close implied a one-session loss of 85.69%. The adjusted change was a gain of 0.20%. Across 236 common return intervals, the weight assigned to 0052 changes from 2.25% to 13.26%. The interval across the suspension spans multiple trading days. HRP reports the correction under `split_adjustments` when the sample includes converted prices. Local inputs must already use consistent units.

## The same strategy with four inputs

The strategy, calendar, starting cash and costs were held constant for all four runs. Each run uses a separate process and a fresh workspace. Net P&L already includes charges. There were 219 sessions and 74 scan dates.

| Daily bar source | Candidates | Entries | Exit fills | Charges (NT$) | Net P&L (NT$) |
|---|---:|---:|---:|---:|---:|
| Archived prices and volumes with mixed split units | 300 | 71 | 119 | 29,076.55 | 12,914.55 |
| **Published demo** with consistent units and archived volumes | **311** | **74** | **123** | **29,724.00** | **6,616.55** |
| Consistent units and TWSE full-day share counts | 314 | 74 | 123 | 29,735.57 | 7,384.53 |
| TWSE counts with 0052 indicator history starting at resumption | 308 | 71 | 119 | 29,305.90 | 14,294.60 |

The last variant discards the 18 observations before resumption. This shortens the indicator history and changes when 0052 first qualifies for screening. We retain that history in the published case. Comparing these results measures sensitivity to inputs. The highest result was not a selection criterion. None of these runs includes cash dividends or establishes future profitability.

## What the exchange comparison can establish

- Across 156 [TWSE STOCK_DAY](https://www.twse.com.tw/zh/trading/historical/stock-day.html) reports, all 2,894 traded rows in the 12 archived files have a corresponding date. Only the two already converted observations differed in price by more than NT$0.005. Both agree within that tolerance in new units. Three zero-volume placeholders do not enter the replay.
- Archived share counts differ from exchange totals on **2,889 rows**. On 678 rows the absolute difference exceeds 10% of the exchange count. For example, on December 21, 2026, 2330 has 17,854,161 shares in the archive and 28,841,692 in the exchange report. The archive does not document enough about trade coverage to attribute the difference to a specific type of trade. Do not apply a constant multiplier.
- The bundled daily series and the December 22 cross-sectional `daily_quotes` snapshot serve different purposes. The [snapshot](INVARIANTS.md#restoring-comparable-volumes-in-the-december-22-snapshot) uses exchange shares on both boards. Historical indicators and simulated fills retain provider volumes in the published replay. Never splice new exchange bars onto a cache labelled `archived_provider`.
- The index file contains 265 closes from November 17, 2025 through December 18, 2026. They matched TWSE `FMTQIK` at the displayed precision. It contains no daily ranges. The [independent 11-period study](VALIDATION_RESULTS.md) uses a different data set, rule and calendar window. It is unaffected by this fixture repair.

## Reproduce the comparison

Use a [source installation](../README.md#quick-start). The first two commands need no network. The first recomputes both archived and published results. The second checks the published walkthrough against the generated case file.

```sh
python -m scripts.audit_demo_bars --replay
python scripts/export_demo_case.py --check
```

The optional comparison needs public historical reports. Use a private folder outside the checkout and respect the exchange's terms and quotas. Only `--fetch` downloads data. The collector spaces requests by at least 3.5 seconds, normally taking more than ten minutes. It stops on errors and reuses validated responses. Keep the raw reports private.

```sh
python -m scripts.audit_demo_bars --cache ../quantos-bars --fetch
python -m scripts.audit_demo_bars --cache ../quantos-bars --replay
```

The second command reads the cache offline and runs all four variants. The [auditor](../scripts/audit_demo_bars.py) checks the normalized symbol, date, price and share count digest before replay. A later data revision should be investigated separately. Existing workspaces from format 3 remain intact. `quantos demo` rebuilds the current case in a temporary directory when needed.

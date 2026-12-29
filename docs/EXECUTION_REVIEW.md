# How the exit correction changed the evidence

Historical comparison using the earlier volume series. The [current replay](DEMO_DATA.md) uses TWSE full-day share counts and is evaluated separately.

本頁保留原成交量版本的執行規則對照。[最新回放](DEMO_DATA.md) 已採證交所全日成交股數。

[繁體中文](#繁體中文) · [Previous snapshot](https://github.com/Fu93/nexus-quantos/tree/7cd672e) · [Execution tests](../tests/test_exit_health_regressions.py)

The earlier engine could ignore a stop after a large closing move, even when the market had traded through the stop earlier. It could also use a looser fixed stop before an active trailing stop. The rerun starts from the same histories. It recalculates fills, costs, subsequent decisions and rolling training windows. No discretionary restart was used.

| Experiment | Previous | Recomputed |
|---|---:|---:|
| 12 symbols, 219 sessions, NT$1 million, net P&L | +1,999.63 | +7,544.44 |
| Exit fills including partial sales | 132 | 131 |
| Five-stock EMA stress test, NT$10 million, net P&L | −200,603.58 | −198,352.33 |
| Fixed EMA, mean of 11 independent blocks | −15.30% | −15.21% |
| Same rule with five splits accounted for | −15.14% | −15.05% |
| Rolling fit, unadjusted prices | −6.16% | −7.19% |

**Order timing.** The more protective stop already active at the start of the bar applies to longs and shorts. An adverse gap uses the opening price before impact. The default resolves an ambiguous intraday stop and target in favor of the stop. A single-price session at the adverse limit can defer an exit. Daily bars provide no queue priority. The [six input and pricing variants](DEMO_DATA.md#replay-inputs-and-execution-assumptions) are a separate comparison within the revised engine.

**Why 2603 stayed paused.** The medium-term rule first showed a pause on July 2, 2026. The last exit was July 20. On December 14 the last 20 exit legs included seven winners. The 35% rate met the threshold, while trade Sharpe was −3.36. The bear regime independently blocked new long positions. With no further exits, waiting alone cannot change the sample.

**Recovery.** A later scan rechecks the two thresholds as new exits arrive. For a separate simulation, a researcher can declare a dated review before running the engine. A review records the reason and prior sample in `result.metrics["breaker_reviews"]`. It starts a new observation window for that scope only. It preserves earlier fills, cash and all other gates. An invalid date, blank reason, duplicate or inactive pause rejects the review. The health score separately treats zero wins as data and reports an insufficient sample below five exits.

```python
from taiwan_strategy.backtest.engine import BacktestConfig

config = BacktestConfig(
    "2026-01-23", "2026-12-21",
    breaker_reviews=(("2026-08-03", "mid", "Reviewed July exit ledger"),),
)
```

[Replay ledgers](DEMO_DATA.md) · [Fixed protocol and annual results](VALIDATION_RESULTS.md) · [Cost report](BENCHMARK_REPORT.md)

## 繁體中文

舊版可能因收盤跌幅或漲幅過大，忽略盤中已觸及的停損。固定停損也可能先於已生效、保護較強的追蹤停損執行。修正後，多空都採用開盤前已生效且保護較強的價位。遇到不利跳空時，以開盤價為基礎計入衝擊。日線無法判斷停利與停損的先後時，預設先處理停損。若整天只有不利的漲跌停價，可能延後出場。

用同一批行情重算後，12 檔、219 個交易日的模擬淨利從 1,999.63 元變為 7,544.44 元，分批出場從 132 筆變為 131 筆。另一項固定均線研究按 11 期等權平均，計入五次分割後由 −15.14% 變為 −15.05%。滾動訓練也重新選參，原始價格組從 −6.16% 變為 −7.19%。上表各列分屬不同實驗。

長榮 2603 在 2026 年 12 月 14 日出現中期買訊。最近 20 筆出場有 7 筆獲利，勝率 35% 已達門檻，交易夏普值 −3.36 仍未達標。當天空頭條件也會擋下多單。中期策略從 7 月 2 日起暫停，最後一筆出場在 7 月 20 日。時間經過不會改變樣本。

新增出場後，下一次掃描會複查兩項門檻。若要另做複核情境，可在回測前指定日期、範圍及原因。引擎只對仍在暫停的範圍重新累積樣本，保留帳本、其他風控和複核紀錄。以上公開數字都未使用人工重啟。健康評分另行計算，勝率為零會納入評分，少於五筆出場則顯示樣本不足。

# Three checks on a Taiwan equity replay

[繁體中文](#繁體中文) · [Interactive case](https://fu93.github.io/nexus-quantos/?lang=en) · [Reproduce the checks](#reproduce-the-checks)

## Why did 329 candidates become 333?

With split-adjusted prices and the original dates, the archived provider volumes give 329 signals and TWSE full-day volumes give 332. Adding the extended histories and quarterly filings gives 333 signals. All three runs record 79 entries and 131 exits.

The demo and the public page [stage the same inputs](../scripts/seed_demo_snapshot.py). Check the [333 decisions](site/case-decisions.csv), [131 exit fills](site/case-exits.csv) and [219 daily balances](site/case-daily.csv). Compare the NT$8,346.70 result against the [controlled reruns](DEMO_DATA.md#shared-closing-dates-and-decision-history).

## How much of the comparison depends on exposure?

Run `python scripts/compare_replay.py` from the repository root with Python 3.10 or newer. This [read-only calculation](../scripts/compare_replay.py) uses only the standard library. It checks the [published chart](site/case.js) against the [daily ledger](site/case-daily.csv) before computing the table. The last 120 dates, cash, marked positions and account equity must agree. Short proceeds and locked margin would invalidate this long-only comparison. Both files come from the same replay, so agreement checks consistency, not the original market feed.

Select 120D and download the chart CSV. June 29 through December 21, 2026 gives 120 closes and 119 intervals. The portfolio returned −1.63% and TAIEX returned −12.18%. The portfolio held only cash at 88 closes.

For each interval, divide the **previous** close’s market value by its equity. Multiply by the following TAIEX price return. Compound from one with zero cash yield and zero index costs. Using the ending weight would let the end of the interval influence its own benchmark.

| Shared closes | Portfolio | TAIEX | Exposure-matched TAIEX | Portfolio minus matched |
|---:|---:|---:|---:|---:|
| 30 | 0.00% | −7.47% | 0.00% | 0.00 pp |
| 60 | +0.92% | −17.32% | +0.45% | +0.47 pp |
| 120 | −1.63% | −12.18% | −0.46% | −1.16 pp |

The 120-close lead over a fully invested index disappears. This comparison controls the closing allocation. The gap still includes trading costs, timing within the day and security selection. Each window starts at its own first close. The [calculation](../frontend/app/src/api/equity.ts) uses unrounded observations.

## Can retrying a paper order debit cash twice?

The [paper router](../core/oms/router.py) reserves the request ID under a lock before changing the balance. Its replay protection covers one account session in one process.

| Failure injected | Expected outcome |
|---|---|
| 16 simultaneous submissions of one ticket | One fill, one debit, 15 replays with the original order ID |
| Same ID, different quantity | Conflict, no second order |
| Committed fill, receipt creation interrupted | Retry returns HTTP 409. Inspect the ledger before acting |
| Confirmed receipt, damaged browser response | Reload reuses the ID and retrieves the original fill |
| Old ticket sent to a new session | Refused by the session check |

The [ledger tests](../tests/test_paper_receipts.py) check cash and share counts. The [browser test](../tests/test_receipt_browser.py) damages the response after the server has accepted the order. A restart opens a new receipt window. Cross-process recovery would require durable order identity and atomic settlement.

## 繁體中文

**為什麼候選訊號從 329 筆變成 333 筆？** 固定原始日期與分割調整，改用證交所全日成交股數後，訊號從 329 筆增加至 332 筆。補齊日線與季報後得到 333 筆，三組均有 79 筆進場與 131 筆出場。展示頁和控制中心現在共用資料準備流程。可從[決策](site/case-decisions.csv)、[出場](site/case-exits.csv)和[逐日餘額](site/case-daily.csv)核對 79 筆進場、131 筆分批出場及全期淨損益 8,346.70 元。

在專案根目錄以 Python 3.10 以上執行 `python scripts/compare_replay.py`，即可離線重算 30、60 及 120 個共同收盤日。程式先核對圖表與逐日帳本，若日期、持倉或金額不一致便會停止。兩份輸出來自同一次回放，無法獨立證實行情來源。

**領先大盤 10.55 個百分點，代表策略有優勢嗎？** 在[展示頁](https://fu93.github.io/nexus-quantos/?lang=zh#benchmarks)選 120D，下載 CSV。120 個共同收盤日中有 88 天全數持有現金。用前一日持股市值除以權益，乘上次日加權指數報酬，連乘 119 個區間。現金收益與指數成本設為零，得到 −0.46%。策略報酬 −1.63%，落後同曝險基準 1.16 個百分點。差額仍包含成本、盤中時點與選股的影響。

**重送會扣兩次錢嗎？** 同一程序與帳戶工作階段內，16 次同時送出相同模擬單，只成交一次。若交易已記帳、回執尚未確認，重送會回傳 409，需先查帳。若伺服器已保存回執，只有瀏覽器收到的內容損壞，重新整理後沿用原請求識別碼即可取回結果。重啟程序會開啟新的回執紀錄區間。

## Reproduce the checks

Follow the [development setup](../CONTRIBUTING.md), then run these commands at the repository root.

```sh
python -m pytest -q tests/test_published_case.py tests/test_offline_case.py
python -m pytest -q tests/test_paper_receipts.py tests/test_receipt_browser.py
(cd frontend/app && npm test)
```

## Observe a first attempt

[Guided replay](https://fu93.github.io/nexus-quantos/?lang=en#trial) · [互動練習](https://fu93.github.io/nexus-quantos/?lang=zh#trial)

Use the same build for every participant. Ask for consent before collecting results. Let each person work without hints. The page records an outcome and elapsed seconds per task, including reading and navigation. The local JSON contains a random run ID, task outcomes, timing and a format version. The participant chooses whether to share it.

Keep exports outside the repository. Select one first attempt per participant, record abandoned sessions separately, and keep rehearsals and automated runs out of the sample. The summarizer rejects duplicate run IDs. A new ID alone cannot establish a new participant.

```sh
python scripts/summarize_usability.py /path/to/first-attempts/quantos-trial-*.json
```

Report the number who started, completed and abandoned, plus correct, incorrect and skipped counts per task. Use the median time for correct answers only. Ask where people first hesitated before proposing a design change.

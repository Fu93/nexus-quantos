<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>在同一個工作站追蹤台股行情、回測策略、最佳化投資組合與模擬下單。</strong></p>

<p align="center"><a href="README.md">English</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=zh">互動展示</a> &nbsp;·&nbsp; <a href="#在本機執行">本機安裝</a> &nbsp;·&nbsp; <a href="docs/BENCHMARK_REPORT.md">回測報告</a></p>

![全台股行情的成交額排名、近二十日走勢與台達電日線](docs/showcase/market-zh.png)

圖為 2026 年 12 月 24 日的收盤快照，涵蓋 2,800 檔上市、上櫃與興櫃證券。按 `/` 搜尋代號，按 Enter 開啟個股，再選「分點日曆」查當天的買賣張數。

**工作站畫面**　[控制中心](docs/showcase/command-zh.png) · [桌機終端](docs/showcase/terminal-zh.png) · [手機終端](docs/showcase/phone-zh.png)

<a name="台股四分割終端"></a>

### Nexus Trading Terminal · 台股四分割終端

![台股終端同時顯示台積電走勢、籌碼、財報與投資組合權重](docs/showcase/terminal-zh.png)

終端預設使用「**柔和**」配色。右上角切到「**經典**」，就會看到上圖的亮色功能鍵與紅色面板標題。瀏覽器會記住上次選擇。輸入 `2330 FA` 後切換配色，圖表、均線設定與財報頁籤都會保留。面板較窄時，按「**•••**」展開其他功能。

[對照柔和模式](docs/showcase/terminal-soft-zh.png) · [手機版](docs/showcase/phone-zh.png)

### Command Center · 控制中心

![控制中心並列策略與加權指數報酬、每日持股比重、曝險上限及收盤部位](docs/showcase/command-zh.png)

在示範工作區選擇 **30D、60D 或 120D**，用相同的收盤日比較策略與大盤。移動游標可同時查看當天的累積報酬與持股比重。右欄分開列出風控允許的曝險上限與回測實際部位。按 **Ctrl+K**（Mac 用 **⌘K**）即可查股票或切換工作區。

圖中的 120 個交易日從 2026 年 6 月 29 日到 12 月 21 日。下方發表的回放研究截至 12 月 18 日，前後相差一個交易日，因此兩組 120 日報酬不同。

<details>
<summary>啟動本機服務後，直接前往指定功能</summary>

| 想做什麼 | 從這裡開始 |
|---|---|
| 找出今天值得追蹤的股票 | [全台股行情](http://127.0.0.1:8501/market?lang=zh-TW)　比較產業漲跌、成交額和估值，收藏自選股或匯出 CSV。 |
| 核對個股與申報資料 | [台積電 2330](http://127.0.0.1:8501/market?symbol=2330&lang=zh-TW)　切換日線和財報，追到月營收、三大報表與原始出處。 |
| 比較策略與資金配置 | [控制中心](http://127.0.0.1:8501/?lang=zh-TW)　掃描訊號，比較風險平價與等權配置，檢視回測和模擬帳本。 |
| 檢查一筆交易 | [台股終端](http://127.0.0.1:8501/terminal?lang=zh-TW)　查圖表、試算部位、檢查風控與模擬委託。 |
| 查行情狀態或補資料 | [資料中心](http://127.0.0.1:8501/market?lang=zh-TW#data)　查看來源延遲、缺少日期、各季申報家數與同步進度。 |

</details>

## 在本機執行

請先安裝 Python 3.12 或 3.13。完整工作台另需附帶 npm 的 Node.js 22.12 以上版本。首次安裝需要連網，之後可用[內附資料](examples/demo_snapshot/)離線示範。

**macOS / Linux**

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

### 第一次開啟全台股行情

1. 開啟[資料中心](http://127.0.0.1:8501/market?lang=zh-TW#data)，選「補最近 21 日」快速開始，或選「補 250 日行情」建立完整年度索引。首次下載可能超過一小時，關閉面板後請讓伺服器繼續執行。停止後重跑會沿用已驗證的日報。
2. 完成後選「更新八季財報與月營收」。按季核對同一家公司在同一市場的損益、資產負債和現金流量三表。興櫃多採半年報和年報。月營收各自標示月份，損益與現金流量採年初至今累計值。
3. 回到行情頁搜尋 2330，切換 21、60、120 或 250 日，拖曳圖表核對成交日期。上市櫃使用未還原日線，興櫃列最後成交與日均價。展開「轉板前行情」可逐日核對原市場和價格。游標分別標示缺日報、當天未列此代號和有列名但無成交價。技術指標沿用目前市場的連續資料。
4. 在資料中心選「全市場分點 · 最近一日」或「全市場分點 · 最近五日」。同步按各交易日的上市、上櫃、興櫃名單執行，可隨時停止再續抓。每個市場列出已核對檔數與當日有成交價檔數。只看一檔時，可用「補五日分點」查上市櫃個股，或用「興櫃分點 · 最近五日」一次查整個興櫃市場。
5. 新登錄興櫃公司會顯示登錄日期及月營收追蹤起始月。「更新八季財報與月營收」會跨市場查找同代號、同名公司的申報紀錄。累計營收另外列出財報期間。

也可在同一個工作區依序執行下列指令。下載完成後用 `quantos serve --offline` 瀏覽已存資料。

```bash
quantos sync --type market --limit 250
quantos sync --type statements --limit 8
```

<details>
<summary>盤中行情、逐筆權限與分點補檔</summary>

**盤中行情**　開啟行情頁後，證交所 MIS 和[鉅亨網](https://www.cnyes.com/twstock/2330)各自輪詢、重試。選取和自選股票優先，其餘股票分批更新。MIS 提供撮合時間與五檔，鉅亨網提供報價時間。畫面逐檔比較時間與累計量，保留 30 秒內行情，較早報價最長保留 5 分鐘，接著顯示有日期的收盤或興櫃統計。資料中心分列來源與耗時，點選個股可查看該筆來源及時間。可設定 `QUANTOS_CNYES=0` 關閉鉅亨網，或以 `QUANTOS_FUGLE_API_KEY` 啟用 [Fugle 授權快照](https://developer.fugle.tw/docs/data/http-api/snapshot/quotes/)，變更後重新啟動。

**串流**　本機開啟行情頁時，`/api/market/taiwan/stream` 以 SSE 先送出報價基準，再推送變動與到期代號。鉅亨網每批最多 300 檔，失敗時縮小批次重試。資料中心分開顯示公開快照與逐筆成交。公開快照之間可能發生多筆成交。

若已有 [Fugle 逐筆行情](https://developer.fugle.tw/docs/data/websocket-api/market-data-channels/trades/) 權限，在伺服器設定上述金鑰與每條連線可訂閱的檔數 `QUANTOS_FUGLE_TRADES_PER_CONNECTION`，才會啟用一般交易逐筆串流。`QUANTOS_FUGLE_TRADE_CONNECTIONS` 預設為 1，請依帳戶額度設定。多個頁籤共用訂閱，首次選取的代號優先。逐筆區只列出已確認訂閱的成交，依成交序號去重，累計量有缺口時標示量差。

**分點資料**　上市櫃使用永豐金及元大公開排行，每側最多 15 家，以張計。若原表順序和淨張數排序最多相差一張，兩個網站逐列一致才會另行顯示，保留原表順序。興櫃採[櫃買中心日統計](https://www.tpex.org.tw/zh-tw/esb/trading/info/historical/day.html)的買賣日報表，分別加總買、賣股數，兩側都要與同日點選成交量相符。轉板前的興櫃紀錄另列。切換至 250 日走勢，在分點日曆按日期查看已核對的原表與有價日缺口。逐股明細在本機檢視。

`quantos sync --type branches --limit 1` 按當日名單補齊最近一日，支援 1 至 250 個交易日。加上 `--codes 2330,6488,1260` 限定代號，或加 `--date YYYY-MM-DD` 指定截止交易日。資料中心可選擇所選股、興櫃或全市場的 250 日分點。只補興櫃可執行 `quantos sync --type branch-esb --limit 250`。上市櫃按個股逐日查詢，全市場一年可能需要數週，重跑會沿用已核對資料。若有授權的 [FinMind](https://finmind.github.io/tutor/TaiwanMarket/Chip/) TaiwanStockTradingDailyReport 檔，可先下載當日日報，再用 `quantos sync --type branch-shares --date YYYY-MM-DD --branch-file report.parquet` 核對股數。省略檔名時使用伺服器端的 `QUANTOS_FINMIND_TOKEN` 讀取訂閱方案涵蓋的全市場檔案。

**按代號查詢**　按 `/` 搜尋，按 Enter 開啟第一筆結果。小圖顯示 20 個交易日的走勢，缺收盤價時中斷。點「分點」可按日查看買進、賣出與淨張數。盤中狀態列顯示近 30 秒有報價的檔數，以及本次連線曾符合此條件的不同代號數。重新連線後重新累計。逐筆訂閱與實收成交另行計數。

**按日補缺**　先執行 `quantos sync --type market --limit 250`，再執行 `quantos sync --type branch-archive`。後者以 SHA-256 驗證[公開封存檔](https://github.com/sky721001-afk/srar01/tree/1833ecd18423f0a1c85d2485cb6fab62cbfa2fe9/data/branch)的固定版本，約 544 MiB，資料截至 2026-12-24。已有檔案可加上 `--branch-file path/to/archive.zip`。接著以 `quantos sync --type branch-gaps --limit 250` 只請求仍缺分點資料的有價日。

本機查詢依代號、日期、市場與日線索引的成交量配對。封存表按分點名稱列出取整後的買賣張數，沒有唯一分點代碼、完整股數與原始名次。原表優先，僅有名稱的紀錄不參與訊號或回測。重新散布前請確認來源授權。

</details>

### 建立研究工作區

建立行情索引後，控制中心和終端日 K 可直接讀取交易所日報。若整組標的都沒有個股研究資料，終端配置會採用同一來源的未還原連續收盤價。月營收面板可直接查已下載的財報。個股研究、2K 圖表、選股和模擬委託各自核對需要的資料。

**第一次使用自己的工作區**，可先執行 `quantos sync --type history --codes 2330,0050`，再執行 `quantos serve --offline`，只使用已下載的資料。若需要請求網路行情，使用 `quantos serve`。兩者預設只在本機監聽。在[研究終端](http://127.0.0.1:8501/terminal?symbol=2330&lang=zh-TW)核對日期、收盤價和股數。[日線匯入說明](docs/OPERATIONS.md#load-chart-history)涵蓋上櫃股票、加權指數及歷史截止日。

**第一次選股**，在一般工作區執行以下兩步。第一步連網下載交易所公開資料，第二步在本機核對九個項目。兩步都會保留現有研究清單。

```bash
quantos sync --type screen --codes 2317
quantos scan --check --codes 2317
```

通過必要檢查後，執行 `quantos scan --offline --codes 2317` 更新清單。在首頁開啟「選股前檢查資料」可查看必要資料、加分項目和風控資料。在[掃描結果](http://127.0.0.1:8501/decision?summary=1&lang=zh-TW)可查落選原因。即使九項都已核對，策略仍可能將新增模擬部位上限設為 0%。[多檔選股與補檔說明](docs/OPERATIONS.md#screen-ordinary-shares)

想追查分數，可在掃描前執行 `quantos sync --type quality --codes 2317` 和 `quantos sync --type sectors`。前者核對三季財報，後者下載兩市場 21 個交易日的行情。入選後到「評分依據」的「分數怎麼來」展開財務檢查，確認哪些項目通過，以及產業有幾家公司站上 20 日均線。[計算方法與資料限制](docs/OPERATIONS.md#check-quarterly-results-and-industry-breadth)

## 長榮交易訊號與風控決策回放

2026 年 12 月 14 日，長榮（`2603`）收在 251.50 元，符合中期做多條件。中期策略最近 20 筆平倉有 4 筆獲利。勝率 20% 與交易夏普值 −3.52 分別觸發暫停做多的規則。當天的空頭風控也限制新多單，策略維持空倉。

[![長榮歷史決策卡，包含當日風控依據、329 筆候選訊號與全期對帳](docs/assets/case_zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh#decision)

先[回到訊號日](https://fu93.github.io/nexus-quantos/?lang=zh#decision)，看完當時的資訊再揭開後續行情。接著用 **12 月 21 日**的快照[試下模擬單](https://fu93.github.io/nexus-quantos/?lang=zh#paper)。這一天的前收也恰好是 251.50 元，收盤價為 262 元。

| 限價買進一張（1,000 股） | 模擬券商的處理結果 |
|---|---|
| 260 元 | 位於 226.50 至 276.50 元的漲跌停範圍內，但限價低於收盤價，無法成交。 |
| 270 元 | 按 262 元成交。若以相同價格賣出，來回手續費與證交稅共 1,234.02 元。 |
| 300 元 | 高於漲停價，券商拒單，現金和持股都不變。 |

下載原始碼後，可直接用瀏覽器開啟 [docs/site/index.html](docs/site/index.html)，離線回放模擬券商實際跑過的 15 組委託。若要自行輸入價格、張數，查看持股限制和委託紀錄，請啟動本機版。兩種示範都使用歷史行情，不會送出實盤委託。

**打包成單一離線檔**。在專案根目錄執行 `python -I -S scripts/build_offline_case.py`，再用瀏覽器開啟 `reports/QuantOS-demo.html`。檔案包含中英文展示、十一份可下載的 CSV、個股互動圖與持倉風險報告。只需要 Python 標準函式庫。[本機開啟方式](docs/OPERATIONS.md#share-the-interactive-case)

### 在本機重播歷史案例

停止工作站後執行 `quantos demo`，即可載入內附案例。

**只有 Python 也能試用**。略過 npm 指令，執行 `quantos demo` 後開啟[收盤研究](http://127.0.0.1:8501/)。可以看圖、匯出 CSV 和試下模擬單。偏好命令列可直接執行 `quantos tour`。在自己的工作區執行 `quantos serve --offline` 會開啟精簡首頁，匯入後按「讀取本機資料」可查看最多四檔的收盤價與日期。

建置完整工作台後，開啟[收盤檢視](http://127.0.0.1:8501/?lang=zh)，依序點選 **檢視風控紀錄 → 核對價格 → 開啟模擬委託**。[完整四格終端](http://127.0.0.1:8501/terminal?lang=zh-TW)也能切換繁體中文和英文。公司名、券商分點名和公告保留原文。

[長榮收盤研究報告](http://127.0.0.1:8501/decision?lang=zh-TW#2603)列出示範中收盤日相同的 9 檔普通股。可以切換日線和週線、查看缺少的資料，或按「匯出」下載離線互動報告。示範中所有標的都只供觀察。選擇「研究終端」即可帶入目前的股票代號。

在終端輸入 [`2603 CB`](docs/OPERATIONS.md#compare-convertible-exposures)，按 **試算平價 · 365 天**。將持有張數從十張改為一張，觀察整張限制會留下多少曝險。此例使用有日期的股價，自訂轉債條款只供試算。

`quantos demo` 會建立獨立暫存目錄和本金 1,000 萬元的模擬帳戶。按 Ctrl+C 正常關閉後，這次的模擬委託會清除。若要使用自己的工作目錄，請改用 `quantos serve`。[操作指南](docs/OPERATIONS.md)另有 Docker 啟動方式、加速重跑和資料路徑說明。

## 如何解讀績效

[![相同 120 個交易日的策略淨值與加權指數，底色標記連續空倉期間](docs/assets/replay_overview_zh.png)](docs/assets/replay_overview_zh.png)

| 實驗 | 起點與期間 | 扣除成本後的結果 |
|---|---|---|
| 收盤檢視的 12 檔選股回測 | 本金 100 萬元，2026 年 1 月 23 日至 12 月 21 日 | 219 個交易日淨賺 **1,999.63 元**，已扣費用 32,858.76 元 |
| 同一策略最近 120 個共同收盤日 | 6 月 26 日同時歸零，計算至 12 月 18 日 | 策略 **−1.50%**，加權指數 **−13.76%**，策略最大回撤 **−4.21%** |
| [五檔均線壓力測試](docs/BENCHMARK_REPORT.md) | 本金 1,000 萬元，同年 1 月 23 日至 12 月 21 日，停用熔斷 | 已扣費用 315,012.58 元，淨虧 **200,603.58 元**。若假設漲停開盤能排到買單，淨虧 146,213.11 元 |

**勝率、盈虧比與淨報酬分析**　這段回測的勝率為 67.09%，扣除成本後的淨報酬為 0.20%。 在終端輸入 `ATTR` 或執行 `quantos bport --source demo`。將 132 次出場合併為 79 筆完整部位後，53 筆獲利。平均獲利約為平均虧損的一半。計入模擬價格衝擊後，費稅與固定滑價占毛利的 94.26%。台積電（`2330`）貢獻 13,778.02 元，其餘標的合計虧損 11,778.39 元。輸入 `RISK` 可[檢視完整 219 天的回撤](docs/OPERATIONS.md#reconcile-a-replay)，最大跌幅為 8.78%，從 6 月 3 日高點跌到 8 月 21 日。

**個股貢獻度與敏感度分析**　從原帳本扣除台積電的損益，其餘交易合計虧損 11,778.39 元。若[用其餘 11 檔重新掃描](docs/DEMO_DATA.md#what-if-one-symbol-is-left-out)，回測虧損為 **5,581.46 元**。清單多了 3 筆候選，另有 9 筆共同候選的處理理由改變。[逐檔試算](https://fu93.github.io/nexus-quantos/?lang=zh#universe-audit)或[下載 12 組對照表](docs/site/case-universe.csv)。

**平均資金曝險為 5.65%**，按每日收盤持股市值占淨值的比例計算。策略與加權指數共有 120 個可比較的收盤日，其中 **87 天空倉**，包括 10 月 13 日起的每個收盤日。大盤下跌時，低曝險有助於減少損失，因此相對績效同時反映持股比重與選股結果。兩組樣本均未計入股利，歷史結果不代表未來報酬。

**哪些假設改變了結果？** 將 ETF `0052` 的歷史價量統一按 1 拆 7 換算後，淨利從 1,007.90 元升至 **1,999.63 元**。若用證交所全日成交量，淨利為 2,762.97 元。保留原始成交量，僅讓隔夜跳過停利點的部位按開盤價計算，淨利就變成 15,139.88 元。光是這項假設的影響就遠超原本淨利。[查看五組重算步驟與逐筆驗證](docs/DEMO_DATA.md)。

### 換一批股票，均線規則還管用嗎？

**原始規則 11 期全虧。** 2015 年至 2025 年 11 月，每年按前一年最後交易日成交金額重選 100 檔，涵蓋 379 檔、2,660 個交易日。每期以 1,000 萬元現金獨立起算，平均淨報酬 **−15.30%**。同期加權指數平均 **+11.78%**，依前一日收盤持股比重調整後為 **+2.64%**。改用前 120 個交易日逐年選參，平均仍虧 **6.16%**。

**校正五次拆股後**，固定策略 11 期平均淨報酬為 **−15.14%**，各期仍為負報酬。兩版使用相同的行情與成分股。[查看拆股處理](docs/VALIDATION_RESULTS.md#split-adjusted-replay) · [校正後逐日帳本](docs/site/split/holdout_daily.csv) · [逐筆交易成本](docs/site/split/holdout_fills.csv)

這是命令列均線規則的回溯式樣本外測試。首頁的 12 檔掃描器採用另一套邏輯。11 期報酬採算術平均，最後一期只算到 11 月 28 日。兩版皆未計股息，原版保留分割前後的原始報價。下載原始碼後執行 `python -I -S scripts/verify_holdout.py`，只用 Python 標準函式庫就能核對逐日帳本。

[切換年份、規則與基準](https://fu93.github.io/nexus-quantos/?lang=zh#study) · [事先訂定的規則與完整報告](docs/VALIDATION_RESULTS.md) · [逐日帳本](docs/site/holdout_daily.csv)

### 三個可以自己驗算的地方

- **追蹤 329 筆候選訊號**　[選股程式](scripts/seed_demo_snapshot.py)共掃描 74 次，風控擋下 148 筆，98 筆已持有，另有 4 筆空方訊號缺少當日可借券股數。[回測引擎](taiwan_strategy/backtest/engine.py)實際開倉 79 筆。部分部位分批賣出，所以有 132 筆平倉。[本機決策頁](http://127.0.0.1:8501/signals?symbol=2603)可匯出決策和每日帳戶紀錄，再點「核對平倉明細」下載交易紀錄。先確認各表的 `run_id` 相同，再用代碼和訊號日期核對平倉紀錄。
- **資料更新週期與時間對齊**　資料包日期為 12 月 22 日，最後一次掃描是 12 月 21 日。原始案例當天有 7 檔具備行情，加權指數到 12 月 18 日。安裝版已補齊當日 12 檔和加權指數收盤價，符合條件的訊號仍為零。指數只有收盤價，無法計算指數的平均真實波幅（ATR）。[淨值服務](api/services/equity_service.py)以現金加持股市值計算每日淨值，與指數比較時只取雙方都有收盤資料的日期。
- **委託與成交規則**　歷史回測以次一交易日開盤價加上模擬市場衝擊進場。同一根 K 線同時觸發停損和停利，先計停損。獨立的[模擬委託頁](docs/assets/replay_ticket_zh.png)依快照收盤價撮合，不模擬盤中排隊。每筆委託都要重新通過[風控](core/oms/risk_gate.py)與[模擬券商](core/oms/router.py)檢查。

## 從命令列重現結果

在已啟用 Python 虛擬環境的專案根目錄執行以下指令。命令列導覽和投組範例不需要建置網頁前端。

```bash
python scripts/export_demo_case.py --check
quantos tour --output-dir reports
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos crossover 2603 --source demo
```

第一行在暫存目錄重跑展示案例並核對結果。第二行執行五檔均線壓力測試，產生 PNG 圖檔與離線互動圖。第三行以階層風險平價（HRP）配置四檔股票，先對齊收盤日期，再取 120 筆報酬。若已有本機行情，想固定使用範例資料，請在最後加上 `--source demo`。

最後一行會[重播長榮的兩筆均線交易](docs/OPERATIONS.md#trace-a-moving-average-crossover)，每次在訊號次日開盤買一張。加上 `--json` 可逐項核對費稅、滑價和每日帳戶淨值。

想查訊號何時真的變成持股，執行 `quantos macd 2603 --source demo --as-of 2026-05-06`，再將日期改成 5 月 7 日。[比較兩天的開盤成交和現金](docs/OPERATIONS.md#audit-a-macd-setup)。

[查看持倉風險報告](https://fu93.github.io/nexus-quantos/portfolio.html?lang=zh)或離線開啟 `reports/portfolio.html`。這是獨立的持倉試算，每天調整為台積電和長榮各 30%、現金 40%。2026 年 9 月 18 日至 12 月 18 日間，組合下跌 2.33%，年化波動率為 22.41%。同期加權指數下跌 18.53%。兩者均未計股利與費稅。

<details>
<summary>開發者可執行的重點驗收</summary>

```bash
python -m pip install -e ".[web,dev]"
python -m pytest tests/test_quant_oms_invariants.py tests/test_demo_workspace.py tests/test_paper_ticket.py tests/test_published_case.py tests/test_portfolio_report.py -q -m "not live_data"
npm --prefix frontend/app test
```

完整離線測試、前端建置、容器與靜態稽核可參考 [CI 設定](.github/workflows/ci.yml)。標記 `live_data` 的測試需要額外市場資料庫。

</details>

## 原始碼導覽

| 主題 | 入口 |
|---|---|
| 研究與配置 | [台股策略](taiwan_strategy/) · [報酬對齊](core/portfolio_history.py) · [HRP](core/hrp_optimizer.py) · [互動筆記本](examples/nexus_quantos_tour.ipynb) |
| FastAPI 與 React | [API](api/) · [收盤檢視](frontend/app/) · [圖表匯出](core/chart_engine.py) · [展示資料產生器](scripts/export_demo_case.py) |
| 交易與對帳 | [委託管理](core/oms/) · [交易費率](core/trading_constants.py) · [交易規則](docs/INVARIANTS.md) |
| 參與專案 | [架構](docs/ARCHITECTURE.md) · [貢獻指南](CONTRIBUTING.md) · [安全通報](SECURITY.md) · [引用與文獻](CITATION.cff) |

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [貢獻指南](CONTRIBUTING.md) · [安全回報](SECURITY.md) · [引用](CITATION.cff) · [更新紀錄](CHANGELOG.md)

# 台股行情與研究工作區

[本機安裝](../README.zh-TW.md#在本機執行) · [English](MARKET_WORKSPACE.md)

在自己的工作目錄執行 `quantos serve`。行情頁讀取本機日報，盤中透過公開來源取得報價快照。

執行 `quantos demo` 時，資料中心會列出 12 檔回放樣本的最近收盤價、日期與有成交的日線筆數。每列可直接開啟終端或 2K 技術圖。要切換到全市場工作區，請先按 Ctrl+C 結束回放。

## 第一次開啟全台股行情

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

## 盤中行情、逐筆權限與分點補檔

**盤中行情**　開啟行情頁後，證交所 MIS 和[鉅亨網](https://www.cnyes.com/twstock/2330)各自輪詢、重試。選取和自選股票優先，其餘股票分批更新。MIS 提供撮合時間與五檔，鉅亨網提供報價時間。畫面逐檔比較時間與累計量，保留 30 秒內行情，較早報價最長保留 5 分鐘，接著顯示有日期的收盤或興櫃統計。資料中心分列來源與耗時，點選個股可查看該筆來源及時間。可設定 `QUANTOS_CNYES=0` 關閉鉅亨網，或以 `QUANTOS_FUGLE_API_KEY` 啟用 [Fugle 授權快照](https://developer.fugle.tw/docs/data/http-api/snapshot/quotes/)，變更後重新啟動。

**串流**　本機開啟行情頁時，`/api/market/taiwan/stream` 以 SSE 先送出報價基準，再推送變動與到期代號。鉅亨網每批最多 300 檔，失敗時縮小批次重試。資料中心分開顯示公開快照與逐筆成交。公開快照之間可能發生多筆成交。

若已有 [Fugle 逐筆行情](https://developer.fugle.tw/docs/data/websocket-api/market-data-channels/trades/) 權限，在伺服器設定上述金鑰與每條連線可訂閱的檔數 `QUANTOS_FUGLE_TRADES_PER_CONNECTION`，才會啟用一般交易逐筆串流。`QUANTOS_FUGLE_TRADE_CONNECTIONS` 預設為 1，請依帳戶額度設定。多個頁籤共用訂閱，首次選取的代號優先。逐筆區只列出已確認訂閱的成交，依成交序號去重，累計量有缺口時標示量差。

**分點資料**　上市櫃使用永豐金及元大公開排行，每側最多 15 家，以張計。若原表順序和淨張數排序最多相差一張，兩個網站逐列一致才會另行顯示，保留原表順序。興櫃採[櫃買中心日統計](https://www.tpex.org.tw/zh-tw/esb/trading/info/historical/day.html)的買賣日報表，分別加總買、賣股數，兩側都要與同日點選成交量相符。轉板前的興櫃紀錄另列。切換至 250 日走勢，在分點日曆按日期查看已核對的原表與有價日缺口。逐股明細在本機檢視。

`quantos sync --type branches --limit 1` 按當日名單補齊最近一日，支援 1 至 250 個交易日。加上 `--codes 2330,6488,1260` 限定代號，或加 `--date YYYY-MM-DD` 指定截止交易日。資料中心可選擇所選股、興櫃或全市場的 250 日分點。只補興櫃可執行 `quantos sync --type branch-esb --limit 250`。上市櫃按個股逐日查詢，全市場一年可能需要數週，重跑會沿用已核對資料。若有授權的 [FinMind](https://finmind.github.io/tutor/TaiwanMarket/Chip/) TaiwanStockTradingDailyReport 檔，可先下載當日日報，再用 `quantos sync --type branch-shares --date YYYY-MM-DD --branch-file report.parquet` 核對股數。省略檔名時使用伺服器端的 `QUANTOS_FINMIND_TOKEN` 讀取訂閱方案涵蓋的全市場檔案。

**按代號查詢**　按 `/` 搜尋，按 Enter 開啟第一筆結果。小圖顯示 20 個交易日的走勢，缺收盤價時中斷。點「分點」可按日查看買進、賣出與淨張數。盤中狀態列顯示近 30 秒有報價的檔數，以及本次連線曾符合此條件的不同代號數。重新連線後重新累計。逐筆訂閱與實收成交另行計數。

**按日補缺**　先執行 `quantos sync --type market --limit 250`，再執行 `quantos sync --type branch-archive`。後者以 SHA-256 驗證[公開封存檔](https://github.com/sky721001-afk/srar01/tree/1833ecd18423f0a1c85d2485cb6fab62cbfa2fe9/data/branch)的固定版本，約 544 MiB，資料截至 2026-12-24。已有檔案可加上 `--branch-file path/to/archive.zip`。接著以 `quantos sync --type branch-gaps --limit 250` 只請求仍缺分點資料的有價日。

本機查詢依代號、日期、市場與日線索引的成交量配對。封存表按分點名稱列出取整後的買賣張數，沒有唯一分點代碼、完整股數與原始名次。原表優先，僅有名稱的紀錄不參與訊號或回測。重新散布前請確認來源授權。

## 建立研究工作區

建立行情索引後，控制中心和終端日 K 可直接讀取交易所日報。若整組標的都沒有個股研究資料，終端配置會採用同一來源的未還原連續收盤價。月營收面板可直接查已下載的財報。個股研究、2K 圖表、選股和模擬委託各自核對需要的資料。

**第一次使用自己的工作區**，可先執行 `quantos sync --type history --codes 2330,0050`，再執行 `quantos serve --offline`，只使用已下載的資料。若需要請求網路行情，使用 `quantos serve`。兩者預設只在本機監聽。在[研究終端](http://127.0.0.1:8501/terminal?symbol=2330&lang=zh-TW)核對日期、收盤價和股數。[日線匯入說明](OPERATIONS.md#load-chart-history)涵蓋上櫃股票、加權指數及歷史截止日。

**第一次選股**，在一般工作區執行以下兩步。第一步連網下載交易所公開資料，第二步在本機核對九個項目。兩步都會保留現有研究清單。

```bash
quantos sync --type screen --codes 2317
quantos scan --check --codes 2317
```

通過必要檢查後，執行 `quantos scan --offline --codes 2317` 更新清單。在首頁開啟「選股前檢查資料」可查看必要資料、加分項目和風控資料。在[掃描結果](http://127.0.0.1:8501/decision?summary=1&lang=zh-TW)可查落選原因。即使九項都已核對，策略仍可能將新增模擬部位上限設為 0%。[多檔選股與補檔說明](OPERATIONS.md#screen-ordinary-shares)

想追查分數，可在掃描前執行 `quantos sync --type quality --codes 2317` 和 `quantos sync --type sectors`。前者核對三季財報，後者下載兩市場 21 個交易日的行情。入選後到「評分依據」的「分數怎麼來」展開財務檢查，確認哪些項目通過，以及產業有幾家公司站上 20 日均線。[計算方法與資料限制](OPERATIONS.md#check-quarterly-results-and-industry-breadth)

## 終端操作範例

在終端輸入 [`2603 CB`](OPERATIONS.md#compare-convertible-exposures)，按 **試算平價 · 365 天**。將持有張數從十張改為一張，觀察整張限制會留下多少曝險。此例使用有日期的股價，自訂轉債條款只供試算。

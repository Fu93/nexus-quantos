# calibration_anchors.md — 估值方法校準偏差錨 (Valuation Method Calibration Anchors)

> **文件狀態：初始假設值（未經實證結算）**
> 本文件記錄各估值方法的校準偏差，為 `core/valuation.py` `METHOD_CALIB` 的權威來源。
> **目前所有數值均為初始假設值**，源自產業經驗與早期樣本判斷，**尚未**以
> `data/valuation_ledger.json` 的已結算樣本實證驗證。
> 待帳本累積足夠樣本後，須依下方「更新程序」以 `calibrate-valuation` 結算刷新。

---

## 一、校準偏差表（現行 METHOD_CALIB 對照）

| 方法鍵 (calib_key) | 校準偏差 | 可靠度等級 | 說明 |
|---|---|---|---|
| `forward_pe` | -0.04 | 高 | 前瞻PE（龍頭校準 -4%，假設值） |
| `forward_pe_foundry` | -0.03 | 高 | 晶圓代工龍頭前瞻PE（假設值） |
| `forward_pe_ai` | -0.02 | 高 | AI前瞻PE（前瞻2年EPS修正，假設值） |
| `rim` | -0.03 | 高 | 兩階段剩餘收益模型 EBO（假設值） |
| `growth_fade_peg` | -0.04 | 高 | 動態PEG成長衰退模型（假設值） |
| `ddm` | -0.043 | 高 | DDM 戈登模型（假設值） |
| `yield` | -0.043 | 高 | 殖利率法（同 DDM 校準，假設值） |
| `damodaran_normalized` | +0.065 | 中 | Damodaran 獲利正常化（+5~8%，假設值） |
| `ps` | -0.15 | 中 | PS法（代工轉型，假設值） |
| `turnaround_fwd` | -0.20 | 低 | 轉虧為盈前瞻PE（信仰成分高，假設值） |
| `turnaround_ps` | -0.25 | 低 | 轉虧為盈PS（信仰成分高，假設值） |

**符號語意**：偏差為正 = 該方法估值偏高（實際股價通常低於合理價）；偏差為負 = 估值偏低。
`|bias|` 越小越可靠，可靠度權重 = `1/(1+|bias|)`。

> **誠實性標註**：上表數值為「初始假設值」，非實測結果。
> 在 `calibrate-valuation` 產出實證偏差前，任何以本表為依據的估值輸出
> 均承載此假設不確定性，不得宣稱為實證校準。

---

## 二、可靠度分級（TYPE_RELIABLE 對照）

| 股票類型鍵 | 可靠度 | 說明 |
|---|---|---|
| `high_growth` | 0.90 | 前瞻PE校準好（假設） |
| `foundry_leader` | 0.92 | 晶圓代工龍頭先進製程高可靠（假設） |
| `ai_premium` | 0.85 | AI/ASIC 高溢價（假設） |
| `it_service` | 0.85 | 資訊服務系統整合（假設） |
| `market_median` | 0.80 | 市場中位數標準（假設） |
| `transforming` | 0.75 | 代工→AI 轉型（假設） |
| `stable` | 0.90 | DDM/殖利率穩定（假設） |
| `cyclical` | 0.60 | Damodaran 正常化需判斷（假設） |
| `turnaround` | 0.40 | 信仰成分高（假設） |

---

## 三、更新程序（校準刷新流程）

### 3.1 前置：累積結算樣本
每次 `python main.py analyze <code>`（或 `scan`）呼叫 `fair_value()` 時，
會自動將估值結果寫入 `data/valuation_ledger.json`（ValuationTracker），
並對已達 T+20/T+60/T+120 的舊記錄以實際收盤價結算。

### 3.2 計算實證偏差
```bash
python main.py calibrate-valuation
```
- 資料來源：`data/valuation_ledger.json`（僅統計 `accuracy_label != PENDING` 之已結算記錄）
- 窗口優先序：T+20 → T+60 → T+120（樣本不足時降級，報告標註所用窗口）
- 樣本數 < 30（可 `--min-samples` 調整）之方法標 `not_enough_samples`，**不給建議**
- 輸出：`data/valuation_calibration_report.json`（人工審閱）

### 3.3 審閱與套用
```bash
python main.py calibrate-valuation --apply
```
- 建議值 = `clamp(0.5 × 現有校準 + 0.5 × 實證偏差, -0.5, 0.5)`
- 套用前**自動備份**原 METHOD_CALIB 至報告內 `last_apply.backup_method_calib`
- 套用後**人工同步更新本文件**「校準偏差表」數值並移除「初始假設值」標註

### 3.4 帳本資料限制（如實標註）
- 帳本僅存「加權合成後」的 fair（`fair_base`），未逐方法存個別合理價；
  故同一記錄對其 `methods_used` 內每個方法共用該記錄的 fair 作為合理價近似。
- 實證偏差為此近似下之統計結果，非各方法逐筆真實合理價之比對。

---

## 四、其他錨點參考
- 無風險利率 / ERP / 全市場 PE 水位：見 `core/macro_params.py`（權威單源）
  - 台灣 10Y 公債基準 1.6%、長期 ERP 5.5%（Damodaran 校準）、市場 PE 錨點 15.5x
  - PE 水位可經 `python main.py refresh-macro` 依本地快取池半自動刷新
- 帳本結算邏輯：`core/valuation_tracker.py`
- 校準工具實作：`core/valuation_calibration.py`

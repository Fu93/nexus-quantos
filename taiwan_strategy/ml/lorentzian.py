import numpy as np
import pandas as pd

LORENTZIAN_PREDICTION_HORIZON = 4
LORENTZIAN_SUBSAMPLE_STRIDE = 4
MIN_WARMUP_BARS = 50
EXPANDING_MIN_PERIODS = 20

def calculate_lorentzian_prediction(
    df: pd.DataFrame, 
    neighbors_count: int = 8, 
    max_bars_back: int = 2000, 
    last_row_only: bool = False
) -> pd.Series:
    """
    計算每根 K 線的 Lorentzian Classification 預測得分。
    
    Args:
        df: 帶有技術指標的 DataFrame，需含 close, rsi, adx, cci, ema_bias
        neighbors_count: 最近鄰個數 (K)
        max_bars_back: 最大歷史回溯長度
        last_row_only: 是否僅計算最後一根 K 線的預測（實盤掃描時開啟此項可提升數百倍效能）
        
    Returns:
        pd.Series: 與輸入 df 長度一致的預測得分 Series (正數偏多，負數偏空)
    """
    required = ["rsi", "adx", "cci", "ema_bias"]
    for col in required:
        if col not in df.columns:
            return pd.Series(0.0, index=df.index)
            
    # 提取收盤價與標籤
    close = df["close"].values
    n_samples = len(df)
    if n_samples < MIN_WARMUP_BARS:
        return pd.Series(0.0, index=df.index)
        
    # 計算未來 4 日的報酬標籤 (1: 上漲, -1: 下跌, 0: 持平)
    fwd_4d = pd.Series(close).shift(-LORENTZIAN_PREDICTION_HORIZON).values
    labels = np.where(fwd_4d > close, 1, np.where(fwd_4d < close, -1, 0))
    
    # 提取並填補特徵值。
    #
    # 2026-09-30 修正: 原碼是 `.ffill().bfill().fillna(0.0)`。
    #
    # 準確的問題定性 (經實測驗證, 見下方說明): bfill() **不是**嚴格意義的
    # 前視偏差, 但它會系統性扭曲暖機期特徵。
    #   實測定義性測試 (preds_full[t] vs preds_trunc[t]):
    #     對 t = 80/120/160/200/240, 舊碼與新碼的預測值**完全一致**。
    #   原因: eval_range 從 bar 50 開始, 歷史窗是 [0, t-4]。對任何 t >= 50,
    #         bar 46 已在歷史窗內, 所以 bar 0..45 借用的統計量在 bar t 時刻
    #         屬於「過去」而非「未來」。前視測試通過。
    #
    #   但 bfill 造成的實際危害是另一件事: 實測 expanding(min_periods=EXPANDING_MIN_PERIODS) 的
    #   首個有效位置為 ema_bias bar 19 / rsi bar 32 / cci bar 38 / adx bar 46。
    #   bfill 讓 bar 0..45 的標準化特徵**全部變成同一個樣貌**(等於 bar 46 的
    #   z-score 量級), 而非各自的真實偏離程度。這使 KNN 在暖機期附近的距離
    #   計算失真 —— 那些 bar 彼此「看起來很像」, 近鄰組合被扭曲。
    #   實測 |pred|>3 的硬過濾訊號數: 修復前 53 根 (21.7%) -> 修復後 80 根 (32.8%)。
    #
    # 指示器暖機期的 NaN 沒有「正確值」可用。序列開頭尚無前值可 ffill,
    # 填 0 (中性) —— 寧可少資訊, 也不引入非因果的填補。
    X = df[required].values.astype(float)
    X = pd.DataFrame(X).ffill().fillna(0.0).values

    # 特徵標準化: 因果 expanding 滾動統計量。
    #
    # 原註解宣稱「徹底杜絕全序列統計量前視洩漏」, 但實作的 `.ffill().bfill()`
    # 與該宣稱不符 —— bfill 讓暖機期借用後續統計量。實測修正後與原實作的
    # 標準化特徵差異 135/976 格 (13.8%), 影響範圍 bar 0..45 (佔總 bar 數 18.9%)。
    #
    # 這條路徑在生產中是生效的:
    #   core/indicators.py 寫入 df["lorentzian_pred"]
    #     -> taiwan_strategy/scoring/signal.py 以 use_lorentzian_filter 抑制多空訊號
    #     -> taiwan_strategy/backtest/bridge.py 對 |lz_pred|>3 直接丟棄訊號
    # 故特徵失真會同時影響實盤訊號與回測績效。
    df_X = pd.DataFrame(X)
    # 暖機期填 0 (均值) / 1 (標準差) = 標準化後為 0 = 中性特徵
    X_mean = df_X.expanding(min_periods=EXPANDING_MIN_PERIODS).mean().ffill().fillna(0.0).values
    X_std = (df_X.expanding(min_periods=EXPANDING_MIN_PERIODS).std()
             .replace(0.0, 1.0).ffill().fillna(1.0).values)
    X_scaled = (X - X_mean) / X_std
    # 最後防線：標準化後若仍有 NaN/inf（例如整欄全為同一值），一律歸 0
    X_scaled = np.nan_to_num(X_scaled, nan=0.0, posinf=0.0, neginf=0.0)

    
    preds = np.zeros(n_samples)
    global_indices = np.arange(n_samples)
    valid_hist_mask = (global_indices % LORENTZIAN_SUBSAMPLE_STRIDE == 0)
    
    # 決定計算範圍
    eval_range = range(n_samples - 1, n_samples) if last_row_only else range(MIN_WARMUP_BARS, n_samples)
    
    for t in eval_range:
        curr_feat = X_scaled[t]
        
        # 歷史資料截止 index。
        #
        # 2026-09-30 釐清(debug-deep12): 原註解寫「最多只能用到 t-4 的資料與標籤」,
        # 這是錯的描述。labels[i] 由 close[i] 與 close[i+4] 比較而得,
        # 因此 labels[i] 要在 i+4 根 K 棒收盤後才可知。切片 labels[:hist_end]
        # 實際取到 labels[0 .. hist_end-1], 其中 labels[hist_end-1] 需要
        # close[hist_end+3] 才算得出來 —— 代入 hist_end = t-4 得 close[t-1],
        # 恰好是「昨天」, 在 t 時刻已知。
        #
        # 結論: 邏輯本身安全 (刻意保守 1 天), 但註解的「t-4」指的是切片邊界而非
        # 資訊可用時點, 容易被誤讀成「用了未來的資料」。改寫為明確描述。
        hist_end = t - LORENTZIAN_PREDICTION_HORIZON
        if hist_end <= 0:
            continue
            
        # 限制回溯長度
        start_idx = max(0, hist_end - max_bars_back)
        
        hist_feats = X_scaled[start_idx:hist_end]
        hist_labels = labels[start_idx:hist_end]
        mask = valid_hist_mask[start_idx:hist_end]
        
        # 過濾符合間隔限制的歷史採樣點，減少後面矩陣計算開銷
        hist_feats_filtered = hist_feats[mask]
        hist_labels_filtered = hist_labels[mask]
        
        if len(hist_feats_filtered) >= neighbors_count:
            # 羅倫茲距離: sum(log1p(|u - v|))
            dists = np.sum(np.log1p(np.abs(hist_feats_filtered - curr_feat)), axis=1)
            nearest_k = np.argsort(dists)[:neighbors_count]
            preds[t] = np.sum(hist_labels_filtered[nearest_k])
            
    return pd.Series(preds, index=df.index)

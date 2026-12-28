import pandas as pd
import numpy as np
from typing import List, Dict, Tuple
from core.logger import logger

def build_features_for_date(stock_id: str, as_of_date: str, price_data: pd.DataFrame, factor_snapshot: Dict) -> Dict:
    """
    從歷史快照與價格資料中抽取機器學習特徵 (Features)
    """
    features = {}
    
    # 1. 價格衍生特徵
    try:
        if not price_data.empty:
            df = price_data.copy()
            df['date'] = pd.to_datetime(df['date'])
            df = df[df['date'] <= pd.to_datetime(as_of_date)].sort_values('date')
            
            if len(df) >= 20:
                closes = df['close'].values
                # [BUG FIX] price_cache 欄位結構不一致：部分檔案同時有 volume(常全 NaN) 與
                # Trading_Volume(真實數據)。必須優先選取「有實際有效數據」的成交量欄位，
                # 避免取到全 NaN 的 volume，導致 vol_ratio_5d 失真。
                vol_col = None
                for cand in ["Trading_Volume", "volume", "Volume"]:
                    if cand in df.columns and df[cand].notna().sum() > 0:
                        vol_col = cand
                        break
                volumes = pd.to_numeric(df[vol_col], errors="coerce").to_numpy(dtype=float) if vol_col else None
                
                # 動能（安全除法：基準價格為 0 或 NaN 時回傳 np.nan，由 XGBoost native missing 處理）
                def _safe_ret(new_p, old_p):
                    try:
                        old_f = float(old_p)
                        new_f = float(new_p)
                        if not (np.isfinite([old_f, new_f]).all() and min(old_f, new_f) > 0):
                            return np.nan
                        return new_f / old_f - 1
                    except (TypeError, ValueError, ZeroDivisionError):
                        return np.nan

                # 5 日報酬 = C_t / C_{t-5} - 1（需至少 6 根 K 棒）；20 日報酬 = C_t / C_{t-20} - 1（需至少 21 根）
                features['ret_5d']  = _safe_ret(closes[-1], closes[-6])  if len(closes) >= 6  else np.nan
                features['ret_20d'] = _safe_ret(closes[-1], closes[-21]) if len(closes) >= 21 else np.nan
                
                # 20 日報酬標準差（pct_change 首項為 NaN，需至少 21 根 K 棒才有完整 20 個報酬點）
                features['vol_20d'] = (
                    float(pd.Series(closes).pct_change(fill_method=None).rolling(20).std().iloc[-1])
                    if len(closes) >= 21
                    else np.nan
                )
                
                # 成交量
                features['vol_ratio_5d'] = np.nan
                if volumes is not None and np.isfinite(volumes[-20:]).all() and np.min(volumes[-20:]) >= 0:
                    average = volumes[-20:].mean()
                    if average > 0:
                        features['vol_ratio_5d'] = float(volumes[-5:].mean() / average)
                
                # An unavailable classifier is distinct from an observed neutral prediction.
                prediction = pd.to_numeric(df.iloc[-1].get("lorentzian_pred"), errors="coerce")
                features['lorentzian_pred'] = float(prediction) if pd.notna(prediction) and np.isfinite(prediction) else np.nan
    except Exception as e:
        logger.warning(f"Error building price features for {stock_id}: {e}")

    # 2. 基本面/籌碼面特徵 (來自真實 factor_snapshot, PIT-safe)
    #    一律讀取真實值；缺漏時回 NaN（交由模型自行填補），不再注入寫死預設值。
    if factor_snapshot:
        def _pick(*keys, default=np.nan):
            for k in keys:
                v = factor_snapshot.get(k)
                if v is None:
                    continue
                try:
                    if isinstance(v, float) and np.isnan(v):
                        continue
                except (TypeError, ValueError):
                    pass
                return v
            return default

        # 複合分數：真實快照有值才用
        features['fin_score'] = _pick('fundamental_score', 'fundamental')
        features['tech_score'] = _pick('confidence', 'technical')
        features['chip_score'] = _pick('chip')

        # 估值：優先使用真實百分位，其次原始 PE/PB
        features['pe_ratio'] = _pick('pe_percentile', 'pe')
        features['pb_ratio'] = _pick('pb_percentile', 'pb')

        # 外資/投信籌碼
        _fgn = _pick('foreign_net_positive')
        if isinstance(_fgn, bool):
            features['foreign_buy_ratio'] = 1.0 if _fgn else 0.0
        elif _fgn is not None and not (isinstance(_fgn, float) and np.isnan(_fgn)):
            features['foreign_buy_ratio'] = float(_fgn > 0)
        else:
            features['foreign_buy_ratio'] = np.nan
        features['trust_buy_ratio'] = _pick('trust_buy_ratio')

    return features

def calculate_forward_target(price_data: pd.DataFrame, as_of_date: str, horizon_days: int = 10) -> float:
    """
    計算未來價格報酬 (Target Y)
    連續報酬率 (regression / ranking)：close[t + horizon] / close[t] - 1。

    2026-10-10 修復（資料正確性）：
      舊碼把 pandas index 的「標籤」當成「位置」用 ——
          current_idx = past_df.index[-1]          # 這是標籤，不是位置
          if current_idx + horizon_days < len(df)  # 拿標籤和長度比，量綱錯置
              df.loc[current_idx + horizon_days]   # 標籤 + horizon，取到錯的一列
      呼叫端是 `generate_training_dataset`，其 `price_cache` 的每一檔往往是
      `df[df['date'] <= as_of]` 切片後**未 reset_index** 的結果。只要 index
      不是 0..n-1 連續（切片／dropna 後常見），標籤運算就會取到錯誤的一根 K 棒
      或直接 KeyError —— 訓練標籤 Y 被默默算錯，模型學到的是噪聲。
      修法：一律先依日期排序並重建 0..n-1 位置索引，之後只用位置運算 (iloc)。
    """
    if type(horizon_days) is not int or horizon_days <= 0:
        raise ValueError("horizon_days must be a positive integer")
    if price_data is None or price_data.empty:
        return np.nan
    if 'date' not in price_data.columns or 'close' not in price_data.columns:
        return np.nan

    df = price_data.copy()
    df['date'] = pd.to_datetime(df['date'])
    # 排序 + 重建位置索引，消滅「標籤當位置」的量綱錯置
    df = df.sort_values('date').reset_index(drop=True)

    as_of_dt = pd.to_datetime(as_of_date)
    exact = df.index[df['date'] == as_of_dt]
    if len(exact) > 0:
        current_idx = int(exact[0])
    else:
        # 若當天不是交易日，取 <= as_of 的最後一個交易日
        past = df.index[df['date'] <= as_of_dt]
        if len(past) == 0:
            return np.nan
        current_idx = int(past[-1])

    future_idx = current_idx + horizon_days
    if future_idx >= len(df):
        return np.nan  # 未來視窗尚未走完 → 標籤不可得 (不得用不完整資料硬算)

    prices = pd.to_numeric(df.iloc[[current_idx, future_idx]]["close"], errors="coerce")
    current_price, future_price = prices.to_numpy(dtype=float, na_value=np.nan)
    if not np.isfinite([current_price, future_price]).all() or min(current_price, future_price) <= 0:
        return np.nan
    return (future_price / current_price) - 1

def generate_training_dataset(
    universe: List[str], 
    dates: List[str], 
    price_cache: Dict[str, pd.DataFrame], 
    factor_cache: Dict[str, Dict]
) -> pd.DataFrame:
    """
    將多檔股票、多個時間點的特徵與標籤組合為訓練集
    """
    records = []
    
    for dt in dates:
        for sid in universe:
            prices = price_cache.get(sid, pd.DataFrame())
            factors = factor_cache.get(sid, {}).get(dt, {})
            
            features = build_features_for_date(sid, dt, prices, factors)
            if not features:
                continue
                
            target = calculate_forward_target(prices, dt, horizon_days=10)
            
            if pd.isna(target):
                continue
                
            row = {'stock_id': sid, 'date': dt, 'target': target}
            row.update(features)
            records.append(row)
            
    return pd.DataFrame(records)

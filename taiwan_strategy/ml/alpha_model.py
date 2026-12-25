import os
import numpy as np
import pandas as pd
try:
    import xgboost as xgb
except Exception:
    xgb = None
from pathlib import Path
from typing import Optional
from core.logger import logger

MODEL_DIR = Path(__file__).parent.parent.parent / "models"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
MODEL_PATH = MODEL_DIR / "alpha_xgboost_v1.json"

class XGBoostAlphaModel:
    def __init__(self):
        self.model = None
        # 與 train_alpha_model.py 的 FEATURES 一致，對應實際訓練模型的特徵集。
        # 基本面/籌碼面特徵 (fin_score…trust_buy_ratio) 在 factor_snapshots 資料不足期間會是 NaN，
        # 由 XGBoost 以 missing 原生處理、權重為 0；待資料累積後重訓即可獲得真實權重。
        self.features = [
            'ret_5d', 'ret_20d', 'vol_20d', 'vol_ratio_5d',
            'fin_score', 'tech_score', 'chip_score',
            'pe_ratio', 'pb_ratio', 'foreign_buy_ratio', 'trust_buy_ratio',
            'lorentzian_pred',   # Lorentzian KNN 分類預測分數（正：偏多，負：偏空）
        ]
        
    def load(self) -> bool:
        if xgb is not None and MODEL_PATH.exists():
            try:
                self.model = xgb.XGBRegressor()
                self.model.load_model(str(MODEL_PATH))
                logger.info(f"[ML] Loaded XGBoost model from {MODEL_PATH}")
                return True
            except Exception as e:
                logger.warning(f"[ML] Failed to load XGBoost model: {e}")
                return False
        return False
        
    def save(self):
        if self.model:
            self.model.save_model(str(MODEL_PATH))
            logger.info(f"[ML] Saved XGBoost model to {MODEL_PATH}")
            
    def train(self, df: pd.DataFrame):
        """
        使用特徵訓練 XGBoost 模型。
        df 必須包含 self.features 與 'target'
        """
        logger.info("[ML] Training Alpha Model...")
        # [B5 hygiene] 特徵退化修復：僅要求 target 有值，特徵缺失保留 NaN。
        #   舊行為：`dropna(subset=self.features + ['target'])` 會把任何一個特徵為 NaN 的
        #   樣本整筆剔除，導致模型永遠看不到 missing 分支；推論時卻把 NaN 偽造成 0（見 predict），
        #   使 missing 特徵在推論時被釘死在「訓練從未見過」的假值，資訊完全退化。
        #   新契約：XGBoost native missing 原生處理 NaN，重訓後才能學到「資料缺失」分支，
        #   與 predict() 保留 NaN 穿透一致。
        df = df.dropna(subset=['target'])
        
        if len(df) < 100:
            logger.warning("[ML] Not enough data to train. Need at least 100 samples.")
            return False
            
        X = df[self.features]
        y = df['target']
        
        self.model = xgb.XGBRegressor(
            n_estimators=100,
            learning_rate=0.05,
            max_depth=4,
            subsample=0.8,
            colsample_bytree=0.8,
            random_state=42
        )
        
        self.model.fit(X, y)
        logger.info(f"[ML] Training completed on {len(df)} samples.")
        
        # 顯示特徵重要性
        importance = self.model.feature_importances_
        feature_importance = pd.DataFrame({'feature': self.features, 'importance': importance})
        feature_importance = feature_importance.sort_values('importance', ascending=False)
        logger.info(f"\n[ML] Feature Importances:\n{feature_importance}")
        
        self.save()
        return True

    def predict(self, features_dict: dict) -> Optional[float]:
        """
        給定單檔股票的特徵字典，預測其未來表現分數 (機率或預期超額報酬)
        然後將其縮放成 0-100 的信心分數。

        2026-10-19 (AUDIT): 模型無法載入時回 None。舊碼回 50.0，讓「沒有預測」
        與「真實中性預測」在數值上無法區分，且會直接混入信心值融合。
        """
        if self.model is None:
            if not self.load():
                logger.warning("[ML] predict() 無可用模型，回傳 None（不偽造中性 50）")
                return None
                
        # 構建 DataFrame
        df = pd.DataFrame([features_dict])
        
        # [B5 hygiene] 特徵退化修復：缺失特徵欄位「不存在」→ 補 0.0「佔位」
        # （僅針對欄位根本不存在的情形，不作為數值語意）；已存在但值為 NaN 的欄位
        # 一律保留 NaN 交由 XGBoost native missing 處理。
        #   舊行為：`X.fillna(0)` 會在推論時把「缺少基本面資料」偽造成「數值為 0」，
        #   這等於虛構經濟語意（如營收 0、盈餘 0），且與訓練端 `train()` dropna 剔除
        #   NaN 一致 → 模型永遠看不到 missing 分支，missing 特徵被釘死在假 0，完全退化。
        #   新契約（與 build_features_for_date 回傳 NaN、train() 保留 NaN 同步）：
        #   NaN 一路穿透由 XGB 原生 missing 處理，才可能在重訓後學到「資料缺失」分支。
        for f in self.features:
            if f not in df.columns:
                df[f] = np.nan
                
        # 確保順序
        X = df[self.features]
        
        pred = self.model.predict(X)[0]
        
        # XGBoost 的 pred 是預期連續報酬，例如 0.02 (2%)
        # 為了跟系統的 confidence (0-100) 結合，我們進行一個簡單的轉換
        # 假設預期報酬在 -5% 到 +5% 之間
        base_score = 50.0
        scaled_score = base_score + (pred * 1000)  # 2% -> 20 -> 70 分
        
        return max(0.0, min(100.0, scaled_score))


_CAPABILITY_CACHE = {"key": None, "result": None}


def model_capability() -> dict:
    """回報 ML 模型是否真的可載入，而非只檢查檔案存在。

    2026-10-19 (AUDIT): health 舊碼只看 models/alpha_xgboost_v1.json 是否存在
    就回報 Loaded，即使 xgboost 根本無法 import；signals 舊碼則直接把
    ml_enhanced 寫成 True。兩者都會讓不存在的推論能力看起來可用。
    """
    path_exists = MODEL_PATH.exists()
    if xgb is None:
        return {
            "available": False,
            "status": "Unavailable (xgboost not installed)",
            "reason": "XGBOOST_IMPORT_FAILED",
            "model_path": str(MODEL_PATH),
            "model_file_present": path_exists,
        }
    if not path_exists:
        return {
            "available": False,
            "status": "Unavailable (model file missing)",
            "reason": "MODEL_FILE_MISSING",
            "model_path": str(MODEL_PATH),
            "model_file_present": False,
        }
    # 檔案存在也不代表載得進去（版本不相容／檔案損毀）。實際載入一次並快取，
    # 才不會把「有檔案」誤報成「推論可用」。
    try:
        cache_key = (str(MODEL_PATH), MODEL_PATH.stat().st_mtime_ns)
    except OSError:
        cache_key = None
    if cache_key is not None and _CAPABILITY_CACHE["key"] == cache_key:
        return dict(_CAPABILITY_CACHE["result"])
    loaded = XGBoostAlphaModel().load()
    result = {
        "available": bool(loaded),
        "status": "Loaded" if loaded else "Unavailable (model load failed)",
        "reason": None if loaded else "MODEL_LOAD_FAILED",
        "model_path": str(MODEL_PATH),
        "model_file_present": True,
    }
    _CAPABILITY_CACHE["key"] = cache_key
    _CAPABILITY_CACHE["result"] = dict(result)
    return result

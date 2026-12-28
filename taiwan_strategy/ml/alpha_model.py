import hashlib
import json
import os
from datetime import date, datetime, timezone
import numpy as np
import pandas as pd
try:
    import xgboost as xgb
except Exception:
    xgb = None
from pathlib import Path
from typing import Any, Dict, Optional
from core.logger import logger
from core.market_time import market_now

MODEL_DIR = Path(__file__).parent.parent.parent / "models"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
MODEL_PATH = MODEL_DIR / "alpha_xgboost_v1.json"
MODEL_META_PATH = MODEL_DIR / "alpha_xgboost_v1.meta.json"
DEFAULT_MODEL_STALE_DAYS = 180

class XGBoostAlphaModel:
    def __init__(self):
        self.model = None
        self.provenance = {}
        # 與 train_alpha_model.py 的 FEATURES 一致，對應實際訓練模型的特徵集。
        # 基本面/籌碼面特徵 (fin_score…trust_buy_ratio) 在 factor_snapshots 資料不足期間會是 NaN，
        # 由 XGBoost 以 missing 原生處理、權重為 0；待資料累積後重訓即可獲得真實權重。
        self.features = [
            'ret_5d', 'ret_20d', 'vol_20d', 'vol_ratio_5d',
            'fin_score', 'tech_score', 'chip_score',
            'pe_ratio', 'pb_ratio', 'foreign_buy_ratio', 'trust_buy_ratio',
            'lorentzian_pred',   # Lorentzian KNN 分類預測分數（正：偏多，負：偏空）
        ]
        
    def available_for_session(self, day: str) -> bool:
        """A historical replay may only use a fitted artifact available before that session."""
        if self.model is None or self.provenance.get("integrity_ok") is not True:
            return False
        try:
            cutoff = date.fromisoformat(day)
            label_end = date.fromisoformat(self.provenance["label_end"])
            fitted = datetime.fromisoformat(self.provenance["trained_at_utc"])
            if fitted.tzinfo is None:
                return False
            fitted_day = fitted.astimezone(market_now().tzinfo).date()
        except (KeyError, TypeError, ValueError):
            return False
        return label_end <= fitted_day < cutoff

    def load(self) -> bool:
        self.model = None
        self.provenance = {}
        if xgb is not None and MODEL_PATH.is_file():
            try:
                metadata = _read_model_provenance()
                if metadata.get("integrity_ok") is False:
                    logger.warning("[ML] Model does not match its provenance")
                    return False
                candidate = xgb.XGBRegressor()
                candidate.load_model(str(MODEL_PATH))
                self.model = candidate
                self.provenance = metadata
                logger.info(f"[ML] Loaded XGBoost model from {MODEL_PATH}")
                return True
            except Exception as e:
                logger.warning(f"[ML] Failed to load XGBoost model: {e}")
                return False
        return False
        
    def save(self, metadata: Optional[Dict[str, Any]] = None):
        if self.model:
            self.model.save_model(str(MODEL_PATH))
            logger.info(f"[ML] Saved XGBoost model to {MODEL_PATH}")
            if metadata is not None:
                try:
                    MODEL_META_PATH.write_text(
                        json.dumps(metadata, indent=2, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    logger.info(f"[ML] Saved model provenance metadata to {MODEL_META_PATH}")
                except OSError as exc:
                    logger.warning(f"[ML] Failed to persist model metadata: {exc}")
            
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
                
        if not features_dict:
            return None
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
                
        # 確保順序並強制數值化（將 None / 非數值字串轉為 float NaN，避免 pandas object dtype 令 XGBoost 拋 ValueError）
        X = df[self.features].apply(pd.to_numeric, errors="coerce").astype(float)
        
        X = X.replace([np.inf, -np.inf], np.nan)
        if X.isna().all(axis=None):
            return None
        pred = float(self.model.predict(X)[0])
        if not np.isfinite(pred):
            return None
        
        # XGBoost 的 pred 是預期連續報酬，例如 0.02 (2%)
        # 為了跟系統的 confidence (0-100) 結合，我們進行一個簡單的轉換
        # 假設預期報酬在 -5% 到 +5% 之間
        base_score = 50.0
        scaled_score = base_score + (pred * 1000.0)  # 2% -> 20 -> 70 分
        
        return float(max(0.0, min(100.0, scaled_score)))


_CAPABILITY_CACHE = {"key": None, "result": None}


def _read_model_provenance(stale_threshold_days: int = DEFAULT_MODEL_STALE_DAYS) -> Dict[str, Any]:
    """Read optional sidecar provenance metadata for drift and staleness auditing."""
    if not MODEL_META_PATH.is_file():
        return {
            "meta_present": False,
            "meta_path": str(MODEL_META_PATH),
            "cv_method": None,
            "train_start": None,
            "train_end": None,
            "trained_at_utc": None,
            "oos_rank_ic_mean": None,
            "age_days": None,
            "stale_warning": True,
            "warning": "PROVENANCE_METADATA_MISSING: Run tools/train_alpha_model.py to record Purged-CV lineage",
        }
    try:
        meta = json.loads(MODEL_META_PATH.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("Metadata JSON root must be an object")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning(f"[ML] Corrupt provenance metadata {MODEL_META_PATH}: {exc}")
        return {
            "meta_present": False,
            "meta_path": str(MODEL_META_PATH),
            "cv_method": None,
            "train_start": None,
            "train_end": None,
            "trained_at_utc": None,
            "oos_rank_ic_mean": None,
            "age_days": None,
            "stale_warning": True,
            "warning": f"PROVENANCE_METADATA_UNREADABLE: {exc}",
        }

    age_days: Optional[int] = None
    ref_ts = meta.get("trained_at_utc") or meta.get("train_end")
    if isinstance(ref_ts, str) and ref_ts.strip():
        try:
            iso = ref_ts.strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_days = max(0, int((datetime.now(timezone.utc) - dt).total_seconds() // 86400))
        except ValueError:
            age_days = None

    expected_sha = meta.get("model_sha256")
    integrity_ok: Optional[bool] = None
    integrity_warning: Optional[str] = None
    if isinstance(expected_sha, str) and expected_sha.strip() and MODEL_PATH.is_file():
        try:
            actual_sha = hashlib.sha256(MODEL_PATH.read_bytes()).hexdigest()
            integrity_ok = (actual_sha.lower() == expected_sha.strip().lower())
            if not integrity_ok:
                integrity_warning = "MODEL_SHA256_MISMATCH: model artifact modified without refreshing provenance metadata"
        except OSError as exc:
            integrity_ok = False
            integrity_warning = f"MODEL_SHA256_READ_ERROR: {exc}"

    stale = bool((age_days is not None and age_days > stale_threshold_days) or (integrity_ok is False))
    warning_msg = integrity_warning or (
        f"MODEL_STALE_DRIFT_RISK: trained {age_days}d ago (threshold {stale_threshold_days}d)"
        if (age_days is not None and age_days > stale_threshold_days)
        else None
    )
    return {
        "meta_present": True,
        "meta_path": str(MODEL_META_PATH),
        "cv_method": meta.get("cv_method"),
        "train_start": meta.get("train_start"),
        "train_end": meta.get("train_end"),
        "label_end": meta.get("label_end"),
        "trained_at_utc": meta.get("trained_at_utc"),
        "n_samples": meta.get("n_samples"),
        "oos_rank_ic_mean": meta.get("oos_rank_ic_mean"),
        "oos_rank_ic_std": meta.get("oos_rank_ic_std"),
        "feature_schema_count": len(meta.get("feature_schema") or []),
        "model_sha256": expected_sha,
        "integrity_ok": integrity_ok,
        "age_days": age_days,
        "stale_warning": stale,
        "warning": warning_msg,
    }


def model_capability() -> dict:
    """回報 ML 模型是否真的可載入，而非只檢查檔案存在。

    2026-10-19 (AUDIT): health 舊碼只看 models/alpha_xgboost_v1.json 是否存在
    就回報 Loaded，即使 xgboost 根本無法 import；signals 舊碼則直接把
    ml_enhanced 寫成 True。兩者都會讓不存在的推論能力看起來可用。
    """
    path_exists = MODEL_PATH.exists()
    provenance = _read_model_provenance()
    if xgb is None:
        return {
            "available": False,
            "status": "Unavailable (xgboost not installed)",
            "reason": "XGBOOST_IMPORT_FAILED",
            "model_path": str(MODEL_PATH),
            "model_file_present": path_exists,
            "provenance": provenance,
        }
    if not path_exists:
        return {
            "available": False,
            "status": "Unavailable (model file missing)",
            "reason": "MODEL_FILE_MISSING",
            "model_path": str(MODEL_PATH),
            "model_file_present": False,
            "provenance": provenance,
        }
    # 已有檔案仍需驗證版本與內容。快取同時考慮完整性與
    # 模型檔案 mtime，provenance 每次動態計算（確保 age_days 不會在長駐進程內凍結過期）。
    try:
        cache_key = (str(MODEL_PATH), MODEL_PATH.stat().st_mtime_ns, provenance.get("integrity_ok"))
    except OSError:
        cache_key = None
    if cache_key is not None and _CAPABILITY_CACHE["key"] == cache_key and isinstance(_CAPABILITY_CACHE["result"], dict):
        cached = dict(_CAPABILITY_CACHE["result"])
        cached["provenance"] = provenance
        return cached
    loaded = XGBoostAlphaModel().load()
    result = {
        "available": bool(loaded),
        "status": "Loaded" if loaded else "Unavailable (model load failed)",
        "reason": None if loaded else "MODEL_LOAD_FAILED",
        "model_path": str(MODEL_PATH),
        "model_file_present": True,
        "provenance": provenance,
    }
    _CAPABILITY_CACHE["key"] = cache_key
    _CAPABILITY_CACHE["result"] = {k: v for k, v in result.items() if k != "provenance"}
    return result

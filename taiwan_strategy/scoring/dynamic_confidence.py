"""
ML 動態信心值 (Dynamic Confidence via ML)
==========================================
v5.0 長期天花板：用 LightGBM 預測訊號最終盈利機率，取代固定信心值。

架構：
    1. 特徵工程：從 FactorSnapshot 提取 12 維特徵
    2. 模型預測：LightGBM 二分類 → probability * 100
    3. 回退機制：無模型時使用加權信心值
    4. 模型更新：每日 pipeline 用近期交易紀錄重新訓練

特徵清單：
    - fund_score (基本面評分 0-100)
    - technical_score (技術趨勢評分)
    - rs_score (相對強度)
    - valuation_score (估值評分)
    - institutional_score (籌碼評分)
    - regime_score (市場環境分)
    - momentum_20d (20日動量)
    - volatility_20d (20日波動率)
    - rsi_14 (RSI)
    - bollinger_pos (布林通道位置)
    - per_rank (PER 百分位)
    - foreign_net (外資買超 boolean)
"""

import numpy as np
import pandas as pd
from typing import Optional, Dict, Tuple, List
from dataclasses import dataclass
from pathlib import Path
import json

from .confidence import compute_confidence, FIXED_CONFIDENCE_MAP

MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "lgbm_confidence.pkl"
FEATURE_NAMES = [
    "fundamental_score",
    "rsi",
    "adx",
    "atr_percentile",
    "rev_yoy",
    "gross_margin",
    "pe_percentile",
    "pb_percentile",
    "foreign_net_positive",
    "regime_score",
    "rs_20d",
    "rs_60d",
    "lorentzian_pred",
]

MIN_TRADES_FOR_TRAIN = 20
CALIBRATION_NEUTRAL = 50.0

MIN_DYNAMIC_CONFIDENCE = 30.0
MAX_DYNAMIC_CONFIDENCE = 95.0
REGIME_SCORE_BULL = 60.0
REGIME_SCORE_BEAR = 50.0
REGIME_SCORE_SIDEWAY = 55.0


@dataclass
class ConfidenceInput:
    """動態信心值輸入"""
    regime: str = "sideway"
    fundamental_score: float = 50.0
    rsi: float = 50.0
    adx: float = 20.0
    atr_percentile: float = 50.0
    rev_yoy: float = 0.0
    gross_margin: float = 0.0
    pe_percentile: float = 50.0
    pb_percentile: float = 50.0
    foreign_net_positive: float = 0.0
    rs_20d: float = 0.0
    rs_60d: float = 0.0
    lorentzian_pred: float = 0.0


def _safe_import_lightgbm():
    """安全匯入 LightGBM，失敗則回傳 None"""
    try:
        import lightgbm as lgb
        return lgb
    except ImportError:
        return None


class DynamicConfidenceModel:
    """
    LightGBM 動態信心值模型。

    使用方式：
        model = DynamicConfidenceModel()
        model.load()  # 載入已訓練模型

        confidence = model.predict(ConfidenceInput(
            regime="bull", fund_score=65, ...
        ))

        # 每日 pipeline 重新訓練
        model.train(trades_df)
        model.save()
    """

    def __init__(self, model_path: Optional[Path] = None):
        self.model_path = model_path or MODEL_PATH
        self._lgb = _safe_import_lightgbm()
        self._model = None
        self._is_loaded = False
        self._feature_importance: Dict[str, float] = {}
        self._train_samples = 0
        self._train_accuracy = 0.0

    @property
    def is_available(self) -> bool:
        """模型是否可用（已載入且 LightGBM 存在）"""
        return self._lgb is not None and self._model is not None

    def load(self) -> bool:
        """從磁碟載入 LightGBM 原生模型與 JSON 中繼資料（不使用不安全的 pickle）"""
        if self._lgb is None:
            return False
        model_txt = self.model_path.with_suffix(".lgb.txt")
        meta_json = self.model_path.with_suffix(".meta.json")
        if not model_txt.exists():
            return False
        try:
            self._model = self._lgb.Booster(model_file=str(model_txt))
            if meta_json.exists():
                meta = json.loads(meta_json.read_text(encoding="utf-8"))
                self._feature_importance = meta.get("feature_importance", {})
                self._train_samples = int(meta.get("train_samples", 0))
                self._train_accuracy = float(meta.get("train_accuracy", 0.0))
            self._is_loaded = True
            return True
        except Exception:
            return False

    def save(self) -> bool:
        """儲存 LightGBM 原生模型 (.lgb.txt) 與 JSON 中繼資料（不使用 pickle）"""
        if self._model is None:
            return False
        try:
            self.model_path.parent.mkdir(parents=True, exist_ok=True)
            model_txt = self.model_path.with_suffix(".lgb.txt")
            meta_json = self.model_path.with_suffix(".meta.json")
            booster = getattr(self._model, "booster_", self._model)
            booster.save_model(str(model_txt))
            meta_json.write_text(
                json.dumps(
                    {
                        "feature_importance": self._feature_importance,
                        "train_samples": self._train_samples,
                        "train_accuracy": self._train_accuracy,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            return True
        except Exception:
            return False

    def _extract_features(self, inp: ConfidenceInput) -> np.ndarray:
        """從 ConfidenceInput 提取特徵向量"""
        regime_score = REGIME_SCORE_BULL if inp.regime == "bull" else REGIME_SCORE_BEAR if inp.regime == "bear" else REGIME_SCORE_SIDEWAY
        foreign_net_val = 1.0 if inp.foreign_net_positive > 0 else (0.0 if inp.foreign_net_positive < 0 else 0.5)
        return np.array([[
            inp.fundamental_score,
            inp.rsi,
            inp.adx,
            inp.atr_percentile,
            inp.rev_yoy,
            inp.gross_margin,
            inp.pe_percentile,
            inp.pb_percentile,
            foreign_net_val,
            regime_score,
            inp.rs_20d,
            inp.rs_60d,
            inp.lorentzian_pred,
        ]], dtype=float)

    def predict(self, inp: ConfidenceInput) -> float:
        """
        預測信心值。

        Returns:
            信心值 (0-100)
        """
        if not self.is_available:
            return compute_confidence(
                regime=inp.regime,
                use_dynamic=False,
            )

        features = self._extract_features(inp)
        proba = self._model.predict_proba(features)[0][1]
        confidence = round(proba * 100, 1)

        # 限制範圍
        return max(MIN_DYNAMIC_CONFIDENCE, min(MAX_DYNAMIC_CONFIDENCE, confidence))

    def train(
        self,
        trades_df: pd.DataFrame,
        min_samples: int = MIN_TRADES_FOR_TRAIN,
    ) -> Dict:
        """
        用歷史交易紀錄訓練模型。

        Args:
            trades_df: 需有 pnl_pct 欄位及特徵欄位
            min_samples: 最少樣本數

        Returns:
            訓練結果摘要
        """
        if self._lgb is None:
            return {"status": "skipped", "reason": "LightGBM not installed"}

        if len(trades_df) < min_samples:
            return {"status": "skipped", "reason": f"Insufficient samples: {len(trades_df)} < {min_samples}"}

        # Check if features are in trades_df. If not, try to join with factor_snapshots from SQLite
        feature_cols = [c for c in FEATURE_NAMES if c in trades_df.columns]
        if len(feature_cols) < 6:
            try:
                from taiwan_strategy.db.store import get_connection
                with get_connection() as conn:
                    snaps_df = pd.read_sql_query("SELECT * FROM factor_snapshots", conn)
                if not snaps_df.empty:
                    # Align types
                    trades_df = trades_df.copy()
                    trades_df["stock_id"] = trades_df["stock_id"].astype(str)
                    trades_df["date"] = trades_df["date"].astype(str)
                    snaps_df["stock_id"] = snaps_df["stock_id"].astype(str)
                    snaps_df["date"] = snaps_df["date"].astype(str)
                    
                    # Convert T+1 entry date to T signal date
                    from core.trading_calendar import previous_trading_day
                    from datetime import datetime
                    def get_sig_date(d_str):
                        try:
                            dt = datetime.strptime(d_str, "%Y-%m-%d").date()
                            return previous_trading_day(dt).strftime("%Y-%m-%d")
                        except Exception:
                            return d_str
                    trades_df["signal_date"] = trades_df["date"].apply(get_sig_date)
                    
                    merged_df = pd.merge(
                        trades_df, snaps_df,
                        left_on=["stock_id", "signal_date"],
                        right_on=["stock_id", "date"],
                        how="inner",
                        suffixes=('', '_snap')
                    )
                    
                    # Align common column names
                    if "fundamental_score" not in merged_df.columns and "fund_score" in merged_df.columns:
                        merged_df["fundamental_score"] = merged_df["fund_score"]
                    if "rsi" not in merged_df.columns and "rsi_14" in merged_df.columns:
                        merged_df["rsi"] = merged_df["rsi_14"]
                    
                    trades_df = merged_df
                    # Ensure all FEATURE_NAMES are present in trades_df
                    for c in FEATURE_NAMES:
                        if c not in trades_df.columns:
                            trades_df[c] = np.nan
                    feature_cols = FEATURE_NAMES
            except Exception as e:
                import logging
                logging.getLogger("DynamicConfidenceModel").error(f"[ML Train] Failed to join with factor_snapshots: {e}")

        # Only drop rows where the target (pnl_pct) is missing. LightGBM handles feature NaNs natively.
        df = trades_df.dropna(subset=["pnl_pct"]).copy()
        if len(df) < min_samples:
            return {"status": "skipped", "reason": f"Insufficient valid trades: only {len(df)} trades with PnL"}

        df["label"] = (df["pnl_pct"] > 0).astype(int)

        X = df[feature_cols].values
        y = df["label"].values

        if len(np.unique(y)) < 2:
            return {"status": "skipped", "reason": "Only one class in labels"}

        try:
            model = self._lgb.LGBMClassifier(
                n_estimators=100,
                max_depth=5,
                learning_rate=0.1,
                subsample=0.8,
                colsample_bytree=0.8,
                min_child_samples=5,
                verbose=-1,
                force_col_wise=True,
            )
            model.fit(X, y)

            self._model = model
            self._train_samples = len(df)
            self._train_accuracy = float(model.score(X, y))

            importance = model.feature_importances_
            self._feature_importance = {
                name: float(imp) for name, imp in zip(feature_cols, importance)
            }

            self.save()
            return {
                "status": "success",
                "train_samples": self._train_samples,
                "train_accuracy": round(self._train_accuracy, 4),
                "feature_importance": self._feature_importance,
            }
        except Exception as e:
            return {"status": "error", "reason": str(e)}

    def get_feature_importance(self) -> Dict[str, float]:
        """取得特徵重要性"""
        return dict(sorted(self._feature_importance.items(), key=lambda x: -x[1]))

    def get_model_info(self) -> Dict:
        """取得模型資訊"""
        return {
            "available": self.is_available,
            "train_samples": self._train_samples,
            "train_accuracy": round(self._train_accuracy, 4),
            "feature_importance": self.get_feature_importance(),
            "model_path": str(self.model_path),
        }


def compute_dynamic_confidence(
    inp: ConfidenceInput,
    model: Optional[DynamicConfidenceModel] = None,
    health_penalty: int = 0,
) -> float:
    """
    高階 API：計算動態信心值。

    Args:
        inp: 信心值輸入
        model: 已載入的模型（None 則嘗試載入）
        health_penalty: 健康度扣減（0-20）

    Returns:
        信心值 (0-100)
    """
    if model is None:
        model = DynamicConfidenceModel()
        model.load()

    confidence = model.predict(inp)
    confidence = max(30.0, confidence - health_penalty)
    return round(confidence, 1)


class ProbabilityCalibrator:
    """
    勝率機率校準器 (Reliability Calibrator using Isotonic Regression)
    將原始得分 (0~100) 對齊真實歷史勝率，避免過度自信下注。
    """
    def __init__(self):
        self.is_calibrated = False
        self._iso_reg = None

    def fit(self, raw_scores: np.ndarray, actual_wins: np.ndarray):
        """
        對齊原始分數與歷史獲利結果 (1=Win, 0=Loss)
        """
        if len(raw_scores) < 30:
            return False

        try:
            from sklearn.isotonic import IsotonicRegression
            iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
            iso.fit(raw_scores, actual_wins)
            self._iso_reg = iso
            self.is_calibrated = True
            return True
        except ImportError:
            return False

    def calibrate(self, raw_score: float) -> float:
        """
        輸入原始分數 (0~100)，回傳校準後的預期勝率 (0.0 ~ 1.0)
        """
        if not self.is_calibrated or self._iso_reg is None:
            # 預設線性簡單校準
            return min(0.85, max(0.30, raw_score / 100.0))

        cal_win_rate = float(self._iso_reg.predict([raw_score])[0])
        return round(cal_win_rate, 4)


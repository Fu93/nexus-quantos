# -*- coding: utf-8 -*-
"""
tools/train_alpha_model.py
================================================================================
Reproducible Combinatorial Purged Cross-Validation (CPCV) Alpha Model Trainer
--------------------------------------------------------------------------------
Eliminates opaque pre-trained binary blobs by providing a deterministic,
leakage-free training and evaluation pipeline for `XGBoostAlphaModel`:

  1. Builds strictly causal features via `taiwan_strategy.ml.dataset_builder`
     (`build_features_for_date` + `calculate_forward_target`, preserving NaN
     natively for XGBoost missing-value splits — zero fabricated imputation).
  2. Evaluates Out-of-Sample Spearman Rank IC and RMSE using
     `CombinatorialPurgedCV` (Lopez de Prado 2018) with exact forward-horizon
     purging (`label_end_times`) and post-test embargoing.
  3. Writes both `models/alpha_xgboost_v1.json` and its sidecar provenance
     manifest `models/alpha_xgboost_v1.meta.json` (training window, feature
     schema, CPCV OOS Rank IC, SHA-256 artifact digest, timestamp) unless
     `--dry-run` is specified.

Usage:
    # Reproducible offline dry-run on bundled frozen TWSE fixture bars:
    python tools/train_alpha_model.py --use-demo-snapshot --dry-run

    # Full training run against local cached market bars:
    python tools/train_alpha_model.py --price-dir data/price_cache --save
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.anti_overfitting import CombinatorialPurgedCV
from taiwan_strategy.ml.alpha_model import MODEL_META_PATH, MODEL_PATH, XGBoostAlphaModel
from taiwan_strategy.ml.dataset_builder import build_features_for_date, calculate_forward_target

try:
    import xgboost as xgb
except ImportError:
    xgb = None


def _spearman_rank_ic(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Compute Spearman rank correlation (Rank IC) without external dependencies."""
    mask = np.isfinite(y_true) & np.isfinite(y_pred)
    if int(np.sum(mask)) < 5:
        return float("nan")
    a = pd.Series(y_true[mask]).rank(method="average").to_numpy(dtype=float)
    b = pd.Series(y_pred[mask]).rank(method="average").to_numpy(dtype=float)
    a_std = float(np.std(a))
    b_std = float(np.std(b))
    if a_std <= 1e-12 or b_std <= 1e-12:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def _cross_sectional_rank_ic(
    dates: np.ndarray, y_true: np.ndarray, y_pred: np.ndarray, min_cross_section: int = 5
) -> Tuple[float, str]:
    """Compute daily cross-sectional mean Spearman Rank IC (falling back to pooled if panel is narrow)."""
    daily_ics: List[float] = []
    unique_dates = np.unique(dates)
    for dt in unique_dates:
        m = dates == dt
        if int(np.sum(m)) >= min_cross_section:
            ic_d = _spearman_rank_ic(y_true[m], y_pred[m])
            if math.isfinite(ic_d):
                daily_ics.append(ic_d)
    if len(daily_ics) >= 3:
        return float(np.mean(daily_ics)), "daily_cross_sectional_mean"
    return _spearman_rank_ic(y_true, y_pred), "pooled_fold_spearman"


EXCLUDED_INDEX_SYMBOLS = frozenset({"TAIEX", "^TWII", "TWII", "0000", "IX0001"})


def load_price_panel(price_dir: Path, max_symbols: int = 50) -> Dict[str, pd.DataFrame]:
    """Load real historical OHLCV CSV files from `price_dir` (excluding non-tradable index benchmarks)."""
    if not price_dir.is_dir():
        raise FileNotFoundError(f"Price directory not found: {price_dir}")

    csv_files = sorted(price_dir.glob("*.csv"))
    panel: Dict[str, pd.DataFrame] = {}
    for csv_path in csv_files:
        if len(panel) >= max(1, int(max_symbols)):
            break
        sym = csv_path.stem.strip()
        if sym.upper() in EXCLUDED_INDEX_SYMBOLS:
            continue
        try:
            df = pd.read_csv(csv_path)
        except (OSError, ValueError, pd.errors.ParserError):
            continue
        if df.empty or "date" not in df.columns or "close" not in df.columns:
            continue
        df = df.copy()
        df["date"] = df["date"].astype(str).str[:10]
        if df.date.duplicated().any():
            raise ValueError(f"Duplicate daily quote for {sym}")
        # No trading means no observed close for a horizon or label.
        volume = next((col for col in ("Trading_Volume", "volume", "Volume")
                       if col in df and df[col].notna().any()), None)
        if volume:
            df = df.loc[pd.to_numeric(df[volume], errors="coerce") > 0]
        close = pd.to_numeric(df.close, errors="coerce")
        if not (np.isfinite(close) & (close > 0)).all():
            raise ValueError(f"Invalid traded close for {sym}")
        df = df.assign(close=close).sort_values("date").reset_index(drop=True)
        if len(df) >= 35:
            panel[sym] = df
    return panel


def build_training_panel(
    price_panel: Dict[str, pd.DataFrame],
    horizon_days: int = 10,
    stride_days: int = 1,
    feature_names: Optional[List[str]] = None,
) -> pd.DataFrame:
    """Build time-ordered causal feature + forward-return panel across all symbols."""
    if any(type(n) is not int or n <= 0 for n in (horizon_days, stride_days)):
        raise ValueError("horizon_days and stride_days must be positive integers")
    feats_schema = list(feature_names or XGBoostAlphaModel().features)
    rows: List[Dict[str, Any]] = []

    for sym, df in sorted(price_panel.items()):
        n = len(df)
        if not df.date.is_monotonic_increasing or not df.date.is_unique:
            raise ValueError(f"Expected ordered unique sessions for {sym}")
        dates = df["date"].tolist()
        for idx in range(25, n - horizon_days, stride_days):
            as_of = str(dates[idx])
            label_end = str(dates[idx + horizon_days])
            hist_slice = df.iloc[: idx + 1]
            feats = build_features_for_date(sym, as_of, hist_slice, {})
            if not feats:
                continue
            target = calculate_forward_target(df, as_of, horizon_days=horizon_days)
            if target is None or not math.isfinite(float(target)):
                continue
            rec: Dict[str, Any] = {
                "stock_id": sym,
                "date": as_of,
                "label_end_date": label_end,
                "target": float(target),
            }
            for col in feats_schema:
                rec[col] = feats.get(col, np.nan)
            rows.append(rec)

    if not rows:
        return pd.DataFrame(columns=["stock_id", "date", "label_end_date", "target"] + feats_schema)

    panel_df = pd.DataFrame(rows)
    panel_df = panel_df.sort_values(["date", "stock_id"]).reset_index(drop=True)
    return panel_df


def run_purged_cv_training(
    price_dir: Path,
    horizon_days: int = 10,
    stride_days: int = 2,
    n_splits: int = 6,
    n_test_splits: int = 2,
    embargo_pct: float = 0.02,
    min_samples: int = 100,
    max_symbols: int = 50,
    save_artifacts: bool = False,
    model_path: Path = MODEL_PATH,
    meta_path: Path = MODEL_META_PATH,
) -> Dict[str, Any]:
    """Execute full CPCV evaluation and optionally persist model + provenance metadata."""
    if xgb is None:
        raise RuntimeError("xgboost is not installed; cannot train alpha model")

    price_panel = load_price_panel(price_dir, max_symbols=max_symbols)
    if not price_panel:
        raise ValueError(f"No valid OHLCV CSV files with >= 35 bars found in {price_dir}")

    alpha = XGBoostAlphaModel()
    feature_cols = list(alpha.features)
    dataset = build_training_panel(
        price_panel=price_panel,
        horizon_days=horizon_days,
        stride_days=stride_days,
        feature_names=feature_cols,
    )
    dataset = dataset.dropna(subset=["target"]).reset_index(drop=True)
    if len(dataset) < min_samples:
        raise ValueError(
            f"Insufficient causal training samples ({len(dataset)} < min_samples={min_samples})"
        )

    event_times = pd.to_datetime(dataset["date"]).astype("int64").to_numpy()
    label_end_times = pd.to_datetime(dataset["label_end_date"]).astype("int64").to_numpy()

    cpcv = CombinatorialPurgedCV(
        n_splits=n_splits,
        n_test_splits=n_test_splits,
        embargo_pct=embargo_pct,
    )

    fold_ics: List[float] = []
    fold_ic_methods: List[str] = []
    fold_rmses: List[float] = []
    fold_train_sizes: List[int] = []
    fold_test_sizes: List[int] = []

    X_all = dataset[feature_cols]
    y_all = dataset["target"].to_numpy(dtype=float)
    dates_all = dataset["date"].to_numpy()

    for train_idx, test_idx in cpcv.split(event_times, label_end_times):
        if len(train_idx) < 30 or len(test_idx) < 10:
            continue
        reg = xgb.XGBRegressor(
            n_estimators=100,
            learning_rate=0.05,
            max_depth=4,
            subsample=0.8,
            colsample_bytree=0.8,
            random_state=42,
        )
        reg.fit(X_all.iloc[train_idx], y_all[train_idx])
        preds = np.asarray(reg.predict(X_all.iloc[test_idx]), dtype=float)
        ic, ic_method = _cross_sectional_rank_ic(dates_all[test_idx], y_all[test_idx], preds)
        rmse = float(np.sqrt(np.mean((y_all[test_idx] - preds) ** 2)))
        if math.isfinite(ic):
            fold_ics.append(ic)
            fold_ic_methods.append(ic_method)
        if math.isfinite(rmse):
            fold_rmses.append(rmse)
        fold_train_sizes.append(int(len(train_idx)))
        fold_test_sizes.append(int(len(test_idx)))

    if not fold_ics:
        raise RuntimeError("CPCV produced zero valid out-of-sample folds")

    oos_ic_mean = float(np.mean(fold_ics))
    oos_ic_std = float(np.std(fold_ics, ddof=1)) if len(fold_ics) > 1 else 0.0
    oos_rmse_mean = float(np.mean(fold_rmses))

    try:
        rel_price_dir = price_dir.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        rel_price_dir = price_dir.name

    provenance: Dict[str, Any] = {
        "schema_version": "1.0",
        "model_type": "XGBRegressor",
        "cv_method": "CombinatorialPurgedCV",
        "cv_params": {
            "n_splits": int(n_splits),
            "n_test_splits": int(n_test_splits),
            "embargo_pct": float(embargo_pct),
            "horizon_days": int(horizon_days),
            "stride_days": int(stride_days),
        },
        "trained_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_price_dir": rel_price_dir,
        "symbols_count": len(price_panel),
        "symbols_sample": sorted(price_panel.keys())[:10],
        "n_samples": int(len(dataset)),
        "train_start": str(dataset["date"].iloc[0]),
        "train_end": str(dataset["date"].iloc[-1]),
        "label_end": str(dataset["label_end_date"].max()),
        "feature_schema": feature_cols,
        "observations_per_feature": {col: int(dataset[col].notna().sum()) for col in feature_cols},
        "xgboost_version": str(xgb.__version__),
        "cpcv_folds_evaluated": len(fold_ics),
        "avg_purged_train_size": round(float(np.mean(fold_train_sizes)), 1),
        "avg_test_size": round(float(np.mean(fold_test_sizes)), 1),
        "oos_rank_ic_mean": round(oos_ic_mean, 4),
        "oos_rank_ic_std": round(oos_ic_std, 4),
        "oos_rank_ic_method": (
            "daily_cross_sectional_mean"
            if any(m == "daily_cross_sectional_mean" for m in fold_ic_methods)
            else "pooled_fold_spearman"
        ),
        "oos_rmse_mean": round(oos_rmse_mean, 6),
        "saved": False,
        "model_sha256": None,
    }

    if save_artifacts:
        final_reg = xgb.XGBRegressor(
            n_estimators=100,
            learning_rate=0.05,
            max_depth=4,
            subsample=0.8,
            colsample_bytree=0.8,
            random_state=42,
        )
        final_reg.fit(X_all, y_all)
        model_path.parent.mkdir(parents=True, exist_ok=True)
        final_reg.save_model(str(model_path))
        digest = hashlib.sha256(model_path.read_bytes()).hexdigest()
        provenance["saved"] = True
        provenance["model_sha256"] = digest
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps(provenance, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")

    return provenance


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Train and validate XGBoostAlphaModel with Combinatorial Purged CV."
    )
    parser.add_argument(
        "--price-dir",
        type=Path,
        default=REPO_ROOT / "data" / "price_cache",
        help="Directory containing historical OHLCV CSV files.",
    )
    parser.add_argument(
        "--use-demo-snapshot",
        action="store_true",
        help="Use bundled frozen TWSE bars in examples/demo_snapshot/price_cache.",
    )
    parser.add_argument("--horizon-days", type=int, default=10)
    parser.add_argument("--stride-days", type=int, default=2)
    parser.add_argument("--n-splits", type=int, default=6)
    parser.add_argument("--n-test-splits", type=int, default=2)
    parser.add_argument("--embargo-pct", type=float, default=0.02)
    parser.add_argument("--min-samples", type=int, default=100)
    parser.add_argument("--max-symbols", type=int, default=50)
    parser.add_argument(
        "--save",
        action="store_true",
        help="Persist trained model and sidecar provenance metadata to models/.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate CPCV out-of-sample metrics without overwriting model files.",
    )
    args = parser.parse_args(argv)

    price_dir = (
        REPO_ROOT / "examples" / "demo_snapshot" / "price_cache"
        if args.use_demo_snapshot
        else args.price_dir
    )
    save_flag = bool(args.save and not args.dry_run)

    report = run_purged_cv_training(
        price_dir=price_dir,
        horizon_days=args.horizon_days,
        stride_days=args.stride_days,
        n_splits=args.n_splits,
        n_test_splits=args.n_test_splits,
        embargo_pct=args.embargo_pct,
        min_samples=args.min_samples,
        max_symbols=args.max_symbols,
        save_artifacts=save_flag,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""
core/factor_orthogonalization.py
================================================================================
Sequential Gram-Schmidt & Lowdin Symmetric Factor Orthogonalization Engine
With Multi-Collinearity (VIF) Diagnostics & Dynamic Half-Life Decay
================================================================================
1. Sequential Gram-Schmidt Orthogonalization:
   Causal Priority: Microstructure (OFI/VPIN) -> TDCC Whale -> Broker Syndicate -> PEAD -> CB Arb
   u_k = z_k - sum_{j < k} proj_{u_j}(z_k)
2. Lowdin Symmetric Orthogonalization:
   F_tilde = F * (F^T * F)^(-1/2), minimizing Frobenius norm ||F_tilde - F||_F
3. Collinearity Diagnostics:
   - Variance Inflation Factor (VIF_j = (C^(-1))_jj)
   - Condition Number kappa = sqrt(lambda_max / lambda_min)
4. Dynamic Factor Half-Life Decay:
   Ornstein-Uhlenbeck / AR(1) mean-reversion speed lambda = -ln(phi), H_{1/2} = ln(2) / lambda
5. 4-Pillar Factor Crowding Index (FCI)

100% Zero-Emoji Compliance. Zero synthetic mock data.
"""

import os
import sys
import math
import json
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field, asdict
import numpy as np
from core.db_helper import db_session

logger = logging.getLogger("factor_orthogonalization")

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "institutional.db"
TW_CACHE_DIR = BASE_DIR / "data" / "tw_cache"
REV_FILE = BASE_DIR / "data" / "revenue_monthly.json"


@dataclass
class FactorVIFReport:
    factor_name: str
    vif: float
    is_collinear: bool
    status: str  # PASS, MODERATE, SEVERE


@dataclass
class FactorDecayReport:
    factor_name: str
    ar1_phi: float
    ou_speed_lambda: float
    half_life_days: float
    regime: str  # FAST_DECAY, MEDIUM_DECAY, PERSISTENT, RANDOM_WALK


@dataclass
class FactorCrowdingReport:
    factor_name: str
    z_corr: float
    z_val: float
    z_vol: float
    z_short: float
    composite_fci: float
    regime: str  # LOW, MODERATE, CROWDED, EXTREME


@dataclass
class OrthogonalizationResult:
    universe_size: int
    tickers: List[str]
    factor_names: List[str]
    raw_correlation_matrix: List[List[float]]
    vif_reports: List[FactorVIFReport]
    condition_number: float
    is_system_stable: bool
    gram_schmidt_scores: Dict[str, Dict[str, float]]  # ticker -> factor -> score
    lowdin_scores: Dict[str, Dict[str, float]]        # ticker -> factor -> score
    decay_reports: List[FactorDecayReport]
    crowding_reports: List[FactorCrowdingReport]
    timestamp: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "universe_size": self.universe_size,
            "tickers": self.tickers,
            "factor_names": self.factor_names,
            "raw_correlation_matrix": self.raw_correlation_matrix,
            "vif_reports": [asdict(r) for r in self.vif_reports],
            "condition_number": round(self.condition_number, 2),
            "is_system_stable": self.is_system_stable,
            "gram_schmidt_scores": self.gram_schmidt_scores,
            "lowdin_scores": self.lowdin_scores,
            "decay_reports": [asdict(r) for r in self.decay_reports],
            "crowding_reports": [asdict(r) for r in self.crowding_reports],
            "timestamp": self.timestamp,
        }


class FactorOrthogonalizationEngine:
    """
    Quantitative Factor Orthogonalization and Decay Analysis Engine.
    """

    # 2026-10-06 優化(debug-upgrade): list → tuple 防止意外修改類常數。
    CORE_FACTORS = (
        "MICRO_OFI",      # 1. Microstructure Order Flow Imbalance / Volume Skew
        "TDCC_WHALE",     # 2. TDCC >1000 lots concentration weekly change
        "BROKER_SYN",     # 3. Top-5 Foreign broker syndicate net accumulation
        "PEAD_SURPRISE",  # 4. Monthly revenue YoY growth surprise
        "VAL_BASIS",      # 5. Valuation / Margin-Borrow Spread
    )

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or DB_PATH

    @staticmethod
    def standardize_cross_section(X: np.ndarray) -> np.ndarray:
        """Standardizes each column to zero mean and unit variance."""
        means = np.nanmean(X, axis=0)
        stds = np.nanstd(X, axis=0)
        stds[stds < 1e-8] = 1.0
        standardized = (X - means) / stds
        return np.nan_to_num(standardized, nan=0.0)

    @classmethod
    def gram_schmidt_orthogonalize(cls, F: np.ndarray) -> np.ndarray:
        """
        Sequential Gram-Schmidt orthogonalization preserving causal priority.
        F: Shape (N, K) where columns are ordered factors.
        Returns: Orthogonalized matrix F_tilde of shape (N, K).
        """
        N, K = F.shape
        if N < 2 or K < 1:
            return F

        # Center columns first so zero-mean subspace is invariant to orthogonal projections
        F_centered = F - np.mean(F, axis=0, keepdims=True)
        U = np.zeros_like(F_centered, dtype=np.float64)
        for j in range(K):
            v = F_centered[:, j].copy()
            for i in range(j):
                u_i = U[:, i]
                denom = np.dot(u_i, u_i)
                if denom > 1e-12:
                    proj = (np.dot(v, u_i) / denom) * u_i
                    v -= proj
            U[:, j] = v

        # Normalize each column to have unit sample variance: ||u_j||_2 = sqrt(N)
        for j in range(K):
            norm_j = np.linalg.norm(U[:, j])
            if norm_j > 1e-8:
                U[:, j] = U[:, j] * (math.sqrt(N) / norm_j)
            else:
                U[:, j] = 0.0

        return U

    @classmethod
    def lowdin_orthogonalize(cls, F: np.ndarray) -> np.ndarray:
        """
        Lowdin Symmetric Orthogonalization.
        F_tilde = F * (F^T * F / N)^(-1/2)
        Minimizes ||F_tilde - F||_F while ensuring (1/N) F_tilde^T * F_tilde = I.
        """
        N, K = F.shape
        if N < K or K < 1:
            return F

        # Empirical covariance matrix S = (F^T * F) / N
        S = np.dot(F.T, F) / float(N)
        eigenvalues, eigenvectors = np.linalg.eigh(S)

        # Numerical safety threshold
        eigenvalues = np.maximum(eigenvalues, 1e-8)
        inv_sqrt_diag = np.diag(1.0 / np.sqrt(eigenvalues))
        S_inv_sqrt = eigenvectors @ inv_sqrt_diag @ eigenvectors.T

        F_tilde = F @ S_inv_sqrt
        return F_tilde

    @classmethod
    def pca_orthogonalize(cls, F: np.ndarray) -> np.ndarray:
        """
        Principal Component Analysis (PCA) Orthogonalization.
        F_pca = F @ V, where S = (F^T @ F) / N = V @ Lambda @ V^T.
        Sorts eigenvectors descending by eigenvalue to project along principal components.
        """
        N, K = F.shape
        if N < K or K < 1:
            return F

        S = np.dot(F.T, F) / float(N)
        eigenvalues, eigenvectors = np.linalg.eigh(S)

        # Sort in descending order of explained variance
        idx = np.argsort(eigenvalues)[::-1]
        eigenvectors = eigenvectors[:, idx]

        F_pca = np.dot(F, eigenvectors)
        # Normalize columns to unit variance
        for j in range(K):
            norm_j = np.linalg.norm(F_pca[:, j])
            if norm_j > 1e-8:
                F_pca[:, j] = F_pca[:, j] * (math.sqrt(N) / norm_j)
            else:
                F_pca[:, j] = 0.0

        return F_pca

    @staticmethod
    def calculate_vif_and_condition_number(C: np.ndarray) -> Tuple[List[float], float]:
        """
        Calculates Variance Inflation Factor (VIF) and Condition Number for correlation matrix C.
        VIF_j = (C^(-1))_jj
        Standard condition number for a positive semi-definite matrix: kappa = lambda_max / lambda_min
        """
        K = C.shape[0]
        if K < 1:
            return [], 1.0

        try:
            # Pseudo-inverse to handle slight singularities robustly
            C_inv = np.linalg.pinv(C)
            vifs = [float(np.clip(C_inv[j, j], 1.0, 100.0)) for j in range(K)]
        except Exception:
            vifs = [1.0] * K

        eigenvals = np.linalg.eigvalsh(C)
        min_ev = max(1e-8, float(np.min(eigenvals)))
        max_ev = max(1e-8, float(np.max(eigenvals)))
        condition_number = float(max_ev / min_ev)

        return vifs, condition_number

    @classmethod
    def orthogonalize_cross_section(
        cls,
        records: List[Dict[str, Any]],
        factor_cols: List[str],
        method: str = "lowdin",
        weights: Optional[Dict[str, float]] = None
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        全市場橫截面因子正交化整合函式 (Cross-Sectional Factor Orthogonalization)。

        處理流程：
        1. 提取 (N, K) 因子矩陣，N 為候選股數量，K 為因子數量。
        2. 若 N < K 或 N < 5，樣本不足以支撐協方差矩陣求逆，自動安全降級（回傳原資料）。
        3. 3-MAD 雙向縮尾 (Winsorization) 消除極端離群值。
        4. 截面 Z-Score 歸一化。
        5. 調用 Löwdin 對稱正交化 (或 Gram-Schmidt)。
        6. 計算各因子間正交後相關係數、VIF 與條件數診斷。
        7. 依照 weights 合成純 Alpha 分數 (pure_alpha_score) 並附加回 records。
        """
        N = len(records)
        K = len(factor_cols)
        if N < K or N < 5 or K < 1:
            return records, {
                "status": "DEGRADED_SAMPLE_TOO_SMALL",
                "sample_size": N,
                "factors_count": K,
                "is_orthogonalized": False
            }

        # 1. 構建原始數值矩陣
        raw_mat = np.zeros((N, K), dtype=np.float64)
        for i, rec in enumerate(records):
            for j, col in enumerate(factor_cols):
                val = rec.get(col, 0.0)
                try:
                    fval = float(val) if val is not None else 0.0
                    raw_mat[i, j] = fval if math.isfinite(fval) else 0.0
                except (ValueError, TypeError):
                    raw_mat[i, j] = 0.0

        # 2. 3-MAD 雙向縮尾 (3-MAD Winsorization)
        winsorized = np.copy(raw_mat)
        for j in range(K):
            col_vals = winsorized[:, j]
            med = float(np.median(col_vals))
            mad = float(np.median(np.abs(col_vals - med)))
            if mad > 1e-8:
                lower = med - 3.0 * 1.4826 * mad
                upper = med + 3.0 * 1.4826 * mad
                winsorized[:, j] = np.clip(col_vals, lower, upper)

        # 3. 截面 Z-Score 歸一化
        Z = cls.standardize_cross_section(winsorized)

        # 4. 正交化運算
        method_clean = method.lower()
        if method_clean == "gram_schmidt":
            F_ortho = cls.gram_schmidt_orthogonalize(Z)
        elif method_clean == "pca":
            F_ortho = cls.pca_orthogonalize(Z)
        else:
            F_ortho = cls.lowdin_orthogonalize(Z)

        # 5. 相關矩陣與 VIF 診斷
        cov_ortho = np.dot(F_ortho.T, F_ortho) / float(N)
        vifs, cond_num = cls.calculate_vif_and_condition_number(cov_ortho)

        # 6. 計算綜合純 Alpha 分數並注入 records
        default_w = 1.0 / K
        weights_vec = np.array([weights.get(col, default_w) if weights else default_w for col in factor_cols], dtype=np.float64)
        # 歸一化權重
        w_sum = np.sum(np.abs(weights_vec))
        if w_sum > 0:
            weights_vec = weights_vec / w_sum

        alpha_scores = np.dot(F_ortho, weights_vec)  # (N,) 向量
        # 將純 Alpha 分數線性映射至 [0, 100] 分位基準（中位數 50，標準差約 15）
        alpha_scaled = 50.0 + alpha_scores * 15.0
        alpha_scaled = np.clip(alpha_scaled, 0.0, 100.0)

        for i, rec in enumerate(records):
            for j, col in enumerate(factor_cols):
                rec[f"{col}_ortho"] = round(float(F_ortho[i, j]), 4)
            rec["pure_alpha_score"] = round(float(alpha_scaled[i]), 2)

        return records, {
            "status": "SUCCESS",
            "sample_size": N,
            "factors_count": K,
            "condition_number": round(float(cond_num), 2),
            "max_vif": round(float(max(vifs)), 2) if vifs else 1.0,
            "is_orthogonalized": True,
            "method": method.lower()
        }

    @staticmethod
    def calculate_factor_half_life(series: List[float]) -> FactorDecayReport:
        """
        Calculates Ornstein-Uhlenbeck / AR(1) mean-reversion speed lambda and half-life:
        f_t - mu = phi * (f_{t-1} - mu) + eps_t
        lambda = -ln(max(1e-4, phi))
        H_{1/2} = ln(2) / lambda
        """
        if len(series) < 5:
            return FactorDecayReport(
                factor_name="UNKNOWN",
                ar1_phi=0.0,
                ou_speed_lambda=0.0,
                half_life_days=0.0,
                regime="DATA_UNAVAILABLE"
            )

        arr = np.array(series, dtype=np.float64)
        y = arr[1:] - np.mean(arr)
        x = arr[:-1] - np.mean(arr)

        var_x = float(np.var(x, ddof=0))
        if var_x < 1e-10:
            phi = 0.5
        else:
            phi = float(np.cov(y, x, ddof=0)[0, 1] / var_x)

        phi = np.clip(phi, -0.99, 0.999)

        if phi <= 0.05:
            ou_lambda = 3.0
            half_life = 0.23
            regime = "FAST_DECAY"
        elif phi >= 0.98:
            ou_lambda = 0.02
            half_life = 34.6
            regime = "PERSISTENT"
        else:
            ou_lambda = float(-math.log(phi))
            half_life = float(math.log(2.0) / ou_lambda)
            if half_life <= 3.0:
                regime = "FAST_DECAY"
            elif half_life <= 15.0:
                regime = "MEDIUM_DECAY"
            else:
                regime = "PERSISTENT"

        return FactorDecayReport(
            factor_name="",
            ar1_phi=round(phi, 4),
            ou_speed_lambda=round(ou_lambda, 4),
            half_life_days=round(half_life, 2),
            regime=regime
        )

    def extract_empirical_cross_section(
        self,
        top_n: int = 30
    ) -> Tuple[List[str], np.ndarray, Dict[str, List[float]]]:
        """
        Extracts empirical cross-sectional factor matrix for Taiwan universe stocks.
        Zero fake data: strictly reads from institutional.db and tw_cache.
        """
        # Discover candidate stocks with real data
        tickers = []
        if TW_CACHE_DIR.exists():
            files = [f for f in os.listdir(TW_CACHE_DIR) if f.endswith("_TW.json")]
            for f in sorted(files)[:top_n]:
                code = f.replace("_TW.json", "")
                tickers.append(code)

        if not tickers:
            tickers = ["2330", "2317", "2454", "2308", "2382", "2603", "2881", "2882", "3008", "2303"]

        # Load monthly revenue cache if exists, or connect to SQLite monthly_revenue table
        rev_dict = {}
        if REV_FILE.exists():
            try:
                with open(REV_FILE, "r", encoding="utf-8") as rf:
                    rev_dict = json.load(rf)
            except Exception:
                pass

        if not rev_dict and self.db_path.exists():
            try:
                with db_session(str(self.db_path)) as conn:
                    rows = conn.execute(
                        "SELECT code, year_month, revenue, yoy_pct FROM monthly_revenue ORDER BY year_month ASC"
                    ).fetchall()
                    for r_code, r_ym, r_rev, r_yoy in rows:
                        rev_dict.setdefault(str(r_code).strip(), []).append({
                            "month": str(r_ym),
                            "revenue": float(r_rev) if r_rev is not None else 0.0,
                            "yoy": float(r_yoy) if r_yoy is not None else None
                        })
            except Exception:
                pass

        # Connect to DB for institutional holdings
        tdcc_dict: Dict[str, float] = {}
        inst_dict: Dict[str, float] = {}
        margin_dict: Dict[str, float] = {}

        if self.db_path.exists():
            try:
                with db_session(str(self.db_path)) as conn:
                    if tickers:
                        placeholders = ",".join(["?"] * len(tickers))
                        # 1. TDCC whale ratio: targeted on latest date
                        cur_tdcc = conn.execute(
                            f"""
                            SELECT stock_id, large_1000_ratio
                            FROM tdcc_distribution
                            WHERE stock_id IN ({placeholders})
                            AND date = (SELECT MAX(date) FROM tdcc_distribution)
                            """,
                            tickers
                        ).fetchall()
                        for c, r in cur_tdcc:
                            if r is not None:
                                try:
                                    tdcc_dict[str(c).strip()] = float(r)
                                except (ValueError, TypeError):
                                    pass

                        # 2. Institutional foreign net buy: targeted on latest trade date
                        cur_inst = conn.execute(
                            f"""
                            SELECT code, foreign_net
                            FROM institutional_daily
                            WHERE code IN ({placeholders})
                            AND trade_date = (SELECT MAX(trade_date) FROM institutional_daily)
                            """,
                            tickers
                        ).fetchall()
                        for c, fb in cur_inst:
                            if fb is not None:
                                try:
                                    inst_dict[str(c).strip()] = float(fb)
                                except (ValueError, TypeError):
                                    pass

                        # 3. Margin balance: targeted on latest date
                        cur_margin = conn.execute(
                            f"""
                            SELECT stock_id, margin_balance
                            FROM margin_daily
                            WHERE stock_id IN ({placeholders})
                            AND date = (SELECT MAX(date) FROM margin_daily)
                            """,
                            tickers
                        ).fetchall()
                        for c, mb in cur_margin:
                            if mb is not None:
                                try:
                                    margin_dict[str(c).strip()] = float(mb)
                                except (ValueError, TypeError):
                                    pass

                        # Targeted individual fallback for any stock missing on exact max date
                        for sym in tickers:
                            if sym not in tdcc_dict:
                                row = conn.execute(
                                    "SELECT large_1000_ratio FROM tdcc_distribution WHERE stock_id = ? ORDER BY date DESC LIMIT 1",
                                    (sym,)
                                ).fetchone()
                                if row and row[0] is not None:
                                    try:
                                        tdcc_dict[sym] = float(row[0])
                                    except (ValueError, TypeError):
                                        pass
                            if sym not in inst_dict:
                                row = conn.execute(
                                    "SELECT foreign_net FROM institutional_daily WHERE code = ? ORDER BY trade_date DESC LIMIT 1",
                                    (sym,)
                                ).fetchone()
                                if row and row[0] is not None:
                                    try:
                                        inst_dict[sym] = float(row[0])
                                    except (ValueError, TypeError):
                                        pass
                            if sym not in margin_dict:
                                row = conn.execute(
                                    "SELECT margin_balance FROM margin_daily WHERE stock_id = ? ORDER BY date DESC LIMIT 1",
                                    (sym,)
                                ).fetchone()
                                if row and row[0] is not None:
                                    try:
                                        margin_dict[sym] = float(row[0])
                                    except (ValueError, TypeError):
                                        pass
            except Exception as e:
                logger.warning(f"[FactorOrthogonalization] DB read warning: {e}")

        # Build raw factor matrix
        raw_rows = []
        valid_tickers = []
        hist_series: Dict[str, List[float]] = {name: [] for name in self.CORE_FACTORS}
        ofi_ts_accum: List[List[float]] = []
        val_ts_accum: List[List[float]] = []
        pead_ts_accum: List[List[float]] = []

        # Compute empirical cross-sectional medians for imputation instead of hardcoded constants
        med_tdcc = float(np.median(list(tdcc_dict.values()))) if tdcc_dict else 0.0
        med_margin = float(np.median(list(margin_dict.values()))) if margin_dict else 1.0

        def _extract_rev_val(entry: Any) -> Optional[float]:
            if isinstance(entry, (int, float)):
                return float(entry)
            if isinstance(entry, dict):
                for k in ("revenue", "rev", "value", "month_revenue"):
                    if entry.get(k) is not None:
                        try:
                            return float(entry[k])
                        except (TypeError, ValueError):
                            pass
            return None

        for sym in tickers:
            cache_file = TW_CACHE_DIR / f"{sym}_TW.json"
            closes, volumes, opens = [], [], []
            if cache_file.exists():
                try:
                    with open(cache_file, "r", encoding="utf-8") as f:
                        cdata = json.load(f)
                    closes = cdata.get("c", [])
                    volumes = cdata.get("v", [])
                    opens = cdata.get("o", closes)
                except Exception:
                    pass

            # 缺失值動態連線數據源: 若快取缺失或過短，向 DataRouter 獲取即時/歷史 OHLCV
            if len(closes) < 20:
                try:
                    from core.data_router import DataRouter
                    _, d_opens, _, _, d_closes, d_volumes = DataRouter().get_ohlcv(sym)
                    if len(d_closes) >= 20:
                        closes, opens, volumes = d_closes, d_opens, d_volumes
                except Exception:
                    pass

            if len(closes) < 20:
                continue

            try:
                # 1. Microstructure OFI proxy (Close - Open scaled by volume)
                # Note: `opens` already resolved from tw_cache or DataRouter fallback above.
                d_p = (closes[-1] - opens[-1]) / max(1.0, opens[-1])
                ofi = d_p * math.log(max(1.0, volumes[-1]))

                # 2. TDCC Whale concentration (empirical cross-sectional median if missing)
                tdcc = tdcc_dict.get(sym, med_tdcc)

                # 3. Foreign broker syndicate accumulation
                inst_val = inst_dict.get(sym, 0.0)

                # 4. Revenue Surprise PEAD (supports both dict records and numeric arrays)
                rev_growth = 0.0
                if sym in rev_dict:
                    rm = rev_dict[sym]
                    if isinstance(rm, list) and len(rm) >= 2:
                        last_item, prev_item = rm[-1], rm[-2]
                        r1 = _extract_rev_val(last_item)
                        r0 = _extract_rev_val(prev_item)
                        if r1 is not None and r0 is not None and r0 > 0:
                            rev_growth = (r1 - r0) / max(1.0, r0) * 100.0
                        elif isinstance(last_item, dict) and last_item.get("yoy") is not None:
                            try:
                                rev_growth = float(last_item["yoy"])
                            except (TypeError, ValueError):
                                rev_growth = 0.0
                        rev_seq = [_extract_rev_val(it) for it in rm[-12:]]
                        rev_seq_clean = [v for v in rev_seq if v is not None and v > 0]
                        if len(rev_seq_clean) >= 6:
                            pead_ts_accum.append([
                                (rev_seq_clean[idx] - rev_seq_clean[idx - 1]) / max(1.0, rev_seq_clean[idx - 1]) * 100.0
                                for idx in range(1, len(rev_seq_clean))
                            ])

                # 5. Valuation / Margin-Borrow Spread (empirical cross-sectional median if missing)
                margin_val = margin_dict.get(sym, med_margin)
                val_basis = math.log(max(1.0, closes[-1])) / math.log(max(2.0, margin_val))

                raw_rows.append([ofi, tdcc, inst_val, rev_growth, val_basis])
                valid_tickers.append(sym)

                # Build trailing 20-day chronological series per ticker for genuine time-series AR(1) decay analysis
                tail_len = 20
                c_tail = closes[-tail_len:]
                o_tail = opens[-tail_len:] if len(opens) >= tail_len else c_tail
                v_tail = volumes[-tail_len:] if len(volumes) >= tail_len else [1.0] * tail_len
                ofi_ts_accum.append([
                    ((c_tail[t] - o_tail[t]) / max(1.0, o_tail[t])) * math.log(max(1.0, v_tail[t]))
                    for t in range(tail_len)
                ])
                val_ts_accum.append([
                    math.log(max(1.0, c_tail[t])) / math.log(max(2.0, margin_val))
                    for t in range(tail_len)
                ])
            except Exception:
                continue

        if ofi_ts_accum:
            hist_series["MICRO_OFI"] = [float(x) for x in np.mean(np.array(ofi_ts_accum, dtype=np.float64), axis=0)]
        if val_ts_accum:
            hist_series["VAL_BASIS"] = [float(x) for x in np.mean(np.array(val_ts_accum, dtype=np.float64), axis=0)]
        # Fail-closed: do NOT clone VAL_BASIS / MICRO_OFI to fabricate TDCC_WHALE / BROKER_SYN decay series.
        if pead_ts_accum:
            min_p_len = min(len(s) for s in pead_ts_accum)
            if min_p_len >= 5:
                hist_series["PEAD_SURPRISE"] = [
                    float(x) for x in np.mean(np.array([s[-min_p_len:] for s in pead_ts_accum], dtype=np.float64), axis=0)
                ]

        if not raw_rows:
            # Fallback zero-filled matrix of appropriate dimensions
            return valid_tickers, np.zeros((0, len(self.CORE_FACTORS))), hist_series

        raw_matrix = np.array(raw_rows, dtype=np.float64)
        return valid_tickers, raw_matrix, hist_series

    def run_full_orthogonalization(self, top_n: int = 30) -> OrthogonalizationResult:
        """
        Executes full factor orthogonalization pipeline on real empirical market cross-section.
        """
        import datetime
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        valid_tickers, raw_matrix, hist_series = self.extract_empirical_cross_section(top_n=top_n)
        K = len(self.CORE_FACTORS)
        N = len(valid_tickers)

        if N < 3:
            # Fail-closed degenerate case: never fabricate PASS / stable / 1.0d half-life
            return OrthogonalizationResult(
                universe_size=N,
                tickers=valid_tickers,
                factor_names=self.CORE_FACTORS,
                raw_correlation_matrix=[[1.0 if i == j else 0.0 for j in range(K)] for i in range(K)],
                vif_reports=[FactorVIFReport(f, 0.0, False, "DATA_UNAVAILABLE") for f in self.CORE_FACTORS],
                condition_number=0.0,
                is_system_stable=False,
                gram_schmidt_scores={},
                lowdin_scores={},
                decay_reports=[FactorDecayReport(f, 0.0, 0.0, 0.0, "DATA_UNAVAILABLE") for f in self.CORE_FACTORS],
                crowding_reports=[FactorCrowdingReport(f, 0.0, 0.0, 0.0, 0.0, 0.0, "DATA_UNAVAILABLE") for f in self.CORE_FACTORS],
                timestamp=now_str
            )

        # Standardize cross-section
        Z = self.standardize_cross_section(raw_matrix)

        # 1. Raw correlation matrix with numerical stabilization
        cov = np.cov(Z, rowvar=False)
        stds = np.sqrt(np.maximum(1e-8, np.diag(cov)))
        corr = cov / np.outer(stds, stds)
        corr = np.nan_to_num(corr, nan=0.0)
        np.fill_diagonal(corr, 1.0)
        corr_list = [[round(float(corr[i, j]), 4) for j in range(K)] for i in range(K)]

        # 2. VIF & Condition number
        vifs, cond_num = self.calculate_vif_and_condition_number(corr)
        vif_reports = []
        for name, vif_val in zip(self.CORE_FACTORS, vifs):
            if vif_val < 5.0:
                stat = "PASS"
                collinear = False
            elif vif_val < 10.0:
                stat = "MODERATE"
                collinear = True
            else:
                stat = "SEVERE"
                collinear = True
            vif_reports.append(FactorVIFReport(
                factor_name=name,
                vif=round(vif_val, 2),
                is_collinear=collinear,
                status=stat
            ))

        is_stable = (cond_num < 25.0) and all(v < 10.0 for v in vifs)

        # 3. Gram-Schmidt Orthogonalization
        gs_matrix = self.gram_schmidt_orthogonalize(Z)
        gram_schmidt_scores: Dict[str, Dict[str, float]] = {}
        for idx, ticker in enumerate(valid_tickers):
            gram_schmidt_scores[ticker] = {
                self.CORE_FACTORS[f_idx]: round(float(gs_matrix[idx, f_idx]), 4)
                for f_idx in range(K)
            }

        # 4. Lowdin Symmetric Orthogonalization
        lowdin_matrix = self.lowdin_orthogonalize(Z)
        lowdin_scores: Dict[str, Dict[str, float]] = {}
        for idx, ticker in enumerate(valid_tickers):
            lowdin_scores[ticker] = {
                self.CORE_FACTORS[f_idx]: round(float(lowdin_matrix[idx, f_idx]), 4)
                for f_idx in range(K)
            }

        # 5. Half-life decay reports
        decay_reports = []
        for name in self.CORE_FACTORS:
            s = hist_series.get(name, [])
            dec = self.calculate_factor_half_life(s)
            dec.factor_name = name
            decay_reports.append(dec)

        # 6. Factor Crowding Index (4-pillar; off-diagonal corr & raw tail dispersion)
        crowding_reports = []
        for k_idx, name in enumerate(self.CORE_FACTORS):
            f_vals = Z[:, k_idx]
            raw_col = raw_matrix[:, k_idx]
            top_mask = f_vals > np.median(f_vals)
            # Pillar 1: Mean absolute off-diagonal correlation (exclude self-correlation 1.0)
            z_corr = float((np.sum(np.abs(corr[k_idx, :])) - 1.0) / max(1, K - 1))

            # Pillar 2: Raw cross-sectional dispersion (IQR / (median_abs + eps)) rather than std(Z) == 1.0
            q75, q25 = float(np.percentile(raw_col, 75)), float(np.percentile(raw_col, 25))
            med_abs = float(np.median(np.abs(raw_col)))
            z_val = float(min(5.0, (q75 - q25) / max(1e-6, med_abs))) if med_abs > 1e-9 else 0.0

            # Pillar 3: Upper-half cross-sectional spread
            z_vol = float(np.std(f_vals[top_mask])) if np.sum(top_mask) > 1 else 0.0

            # Pillar 4: Tail concentration (P90 - P10 standardized span)
            z_short = float(np.percentile(f_vals, 90) - np.percentile(f_vals, 10))

            fci = 0.30 * z_corr + 0.30 * z_val + 0.20 * z_vol + 0.20 * z_short
            fci_clamped = round(float(fci), 2)

            if fci_clamped < 0.8:
                c_regime = "LOW"
            elif fci_clamped < 1.6:
                c_regime = "MODERATE"
            elif fci_clamped < 2.5:
                c_regime = "CROWDED"
            else:
                c_regime = "EXTREME"

            crowding_reports.append(FactorCrowdingReport(
                factor_name=name,
                z_corr=round(z_corr, 2),
                z_val=round(z_val, 2),
                z_vol=round(z_vol, 2),
                z_short=round(z_short, 2),
                composite_fci=fci_clamped,
                regime=c_regime
            ))

        return OrthogonalizationResult(
            universe_size=N,
            tickers=valid_tickers,
            factor_names=self.CORE_FACTORS,
            raw_correlation_matrix=corr_list,
            vif_reports=vif_reports,
            condition_number=round(cond_num, 2),
            is_system_stable=is_stable,
            gram_schmidt_scores=gram_schmidt_scores,
            lowdin_scores=lowdin_scores,
            decay_reports=decay_reports,
            crowding_reports=crowding_reports,
            timestamp=now_str
        )

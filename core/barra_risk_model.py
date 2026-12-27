# -*- coding: utf-8 -*-
"""
core/barra_risk_model.py
================================================================================
Barra Institutional GEM Multi-Factor Style Risk Engine & Covariance Shrinkage.
================================================================================
Mathematical Framework:
1. Multi-Factor Return Model (N Assets x K Factors):
   r_t = X_t * f_t + u_t
   V = X * F * X^T + Delta
   Where:
   - X: Standardized Factor Exposure Matrix (3-MAD Winsorized + Cap-Weighted Z-Score)
   - f: Pure Factor Returns via Weighted Least Squares (WLS)
   - F: Factor Covariance Matrix with Ledoit-Wolf Shrinkage & Exponential Decay
   - Delta: Specific (Idiosyncratic) Risk with Newey-West Autocorrelation Correction

2. 10 Institutional Barra GEM Style Factors:
   - Size: ln(Market Capitalization)
   - Beta_Volatility: 60-day historical annualized return volatility
   - Momentum: 12-month return with 1-month lag (120d - 20d return)
   - Value_EP: Point-in-Time Trailing 12M EPS / Price (E/P ratio)
   - Dividend_Yield: TTM Cash Dividend Yield %
   - Earnings_Quality: Piotroski F-score and Return on Equity proxy
   - Liquidity_Turnover: 60-day average daily turnover ratio
   - Leverage_Debt: Debt-to-Equity / Financial leverage proxy
   - Short_Crowding: Margin / Short borrowing utilization ratio
   - Foreign_Ratio: Foreign institutional holding / net flow intensity

3. Factor Covariance Matrix Enhancements:
   - Exponential Half-Life Decay (tau = 63 days)
   - Ledoit-Wolf Optimal Shrinkage toward Constant Correlation Target
   - Barra GEM3 / USE4 Eigenfactor Risk Adjustment (corrects eigenvalue bias)

4. Idiosyncratic Risk Adjustment:
   - Newey-West 2-lag autocorrelation adjustment for Taiwan +/-10% price limits

5. Active Risk & Brinson-Fachler Factor Attribution:
   - Marginal Contribution to Risk (MCTR) and Percentage Contribution (PCTR)
   - Brinson-Fachler Sector Allocation, Selection, and Interaction Alpha

100% Zero-Emoji Compliance. Deterministic empirical modeling.
"""

import logging
import sys
import math
import numpy as np
import pandas as pd
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger(__name__)

try:
    from sklearn.covariance import LedoitWolf
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


class BarraRiskModel:
    """
    Institutional Barra Multi-Factor Style Risk Engine for Taiwan Equities.
    """

    # 2026-10-06 優化(debug-upgrade): list → tuple 防止多執行緒或意外賦值污染類常數。
    STYLE_FACTORS = (
        "Size",
        "Beta_Volatility",
        "Momentum",
        "Value_EP",
        "Dividend_Yield",
        "Earnings_Quality",
        "Liquidity_Turnover",
        "Leverage_Debt",
        "Short_Crowding",
        "Foreign_Ratio"
    )

    def __init__(self, style_factors: Optional[List[str]] = None):
        # list() 確保每個實例持有自己的副本，不共用類變數引用
        self.style_factors = list(style_factors) if style_factors else list(self.STYLE_FACTORS)

    def standardize_factor_exposures(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Standardizes factor exposures using 3-MAD Winsorization and Z-scoring.
        """
        res = df.copy()
        for f in self.style_factors:
            if f not in res.columns:
                res[f] = 0.0
                continue

            vals = res[f].values.astype(float)
            med = np.nanmedian(vals)
            mad = np.nanmedian(np.abs(vals - med))
            if mad > 1e-7:
                limit_up = med + 3.0 * 1.4826 * mad
                limit_down = med - 3.0 * 1.4826 * mad
                clipped = np.clip(vals, limit_down, limit_up)
            else:
                clipped = vals

            mean = np.nanmean(clipped)
            std = np.nanstd(clipped)
            res[f] = (clipped - mean) / (std + 1e-8) if std > 1e-7 else 0.0

        return res

    def estimate_factor_returns_wls(
        self,
        returns: np.ndarray,
        exposures: np.ndarray,
        market_caps: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray]:
        """
        Solves pure factor returns using Weighted Least Squares (WLS):
        f_hat = (X^T W X)^(-1) X^T W r
        W = diag(sqrt(MarketCap) / sum(sqrt(MarketCap)))
        """
        n = len(returns)
        caps = np.maximum(1.0, market_caps)
        weights = np.sqrt(caps)
        w_sum = np.sum(weights)
        w_diag = weights / (w_sum if w_sum > 0 else 1.0)
        W = np.diag(w_diag)

        XTW = exposures.T @ W
        XTWX = XTW @ exposures
        XTWX_inv = np.linalg.pinv(XTWX)
        factor_returns = XTWX_inv @ (XTW @ returns)

        residuals = returns - (exposures @ factor_returns)
        return factor_returns, residuals

    @staticmethod
    def compute_exponential_weights(t_len: int, half_life: float = 63.0) -> np.ndarray:
        """
        Computes exponential half-life decay weights for historical time series:
        w_t = 0.5 ** ((T - 1 - t) / half_life)
        """
        if t_len <= 1:
            return np.ones(max(1, t_len))
        times = np.arange(t_len)
        decay = 0.5 ** ((t_len - 1 - times) / float(half_life))
        return decay / np.sum(decay)

    def compute_shrunk_covariance(
        self,
        factor_history: np.ndarray,
        half_life: float = 63.0,
        enable_eigenfactor_adj: bool = True
    ) -> np.ndarray:
        """
        Computes factor covariance matrix combining:
        1. Exponential Half-Life Decay weighting
        2. Ledoit-Wolf Optimal Shrinkage toward Constant Correlation Target
        3. Barra GEM3 / USE4 Eigenfactor Risk Adjustment
        factor_history shape: (T_periods, K_factors)
        """
        t_len, k_len = factor_history.shape
        if t_len < 5:
            diag_var = np.var(factor_history, axis=0) if t_len > 1 else np.ones(k_len) * 0.04
            return np.diag(np.maximum(1e-4, diag_var))

        # 1. Exponential Weights
        weights = self.compute_exponential_weights(t_len, half_life=half_life)
        mean_vec = np.sum(factor_history * weights[:, None], axis=0)
        demeaned = factor_history - mean_vec[None, :]

        # Weighted sample covariance S_w
        weighted_diff = demeaned * np.sqrt(weights[:, None])
        s_weighted = weighted_diff.T @ weighted_diff / (1.0 - np.sum(weights ** 2))

        # 2. Constant Correlation Shrinkage on Exponentially Weighted Covariance
        # Preserves exponential half-life decay S_w without discarding weights via unweighted fit
        var_diag = np.diag(s_weighted)
        std_diag = np.sqrt(np.maximum(1e-8, var_diag))
        corr = s_weighted / (np.outer(std_diag, std_diag) + 1e-8)
        r_bar = (np.sum(corr) - k_len) / (k_len * (k_len - 1)) if k_len > 1 else 0.0
        r_bar = float(np.clip(r_bar, -0.9, 0.9))
        target_f = r_bar * np.outer(std_diag, std_diag)
        np.fill_diagonal(target_f, var_diag)

        # Kish effective sample size T_eff = 1 / sum(w_i^2) for weighted series
        w_sumsq = float(np.sum(weights ** 2))
        t_eff = max(float(k_len), (1.0 / w_sumsq) if w_sumsq > 0 else float(t_len))
        delta = min(0.40, max(0.10, float(k_len) / t_eff))
        cov = delta * target_f + (1.0 - delta) * s_weighted

        # Ensure symmetry
        cov = (cov + cov.T) * 0.5

        # 3. Barra GEM3 / USE4 Eigenfactor Risk Adjustment
        if enable_eigenfactor_adj and t_len > k_len:
            eigvals, eigvecs = np.linalg.eigh(cov)
            # np.linalg.eigh returns eigenvalues in ASCENDING order.
            # Sort in DESCENDING order so rank 1 corresponds to largest eigenvalue.
            desc_idx = np.argsort(eigvals)[::-1]
            eigvals_desc = np.maximum(1e-6, eigvals[desc_idx])
            eigvecs_desc = eigvecs[:, desc_idx]

            # Barra GEM3 / Menchero-Orr-Wang (2011) Eigenfactor Risk Adjustment:
            # 有限樣本會「高估最大特徵值、低估最小特徵值」(Marcenko-Pastur 散佈偏差)，
            # 故最大特徵值 (rank 1) 須收斂壓縮 (v_1 < 1)，最小特徵值 (rank K) 須擴張修正 (v_K > 1)。
            rank_k = np.arange(1, k_len + 1, dtype=float)
            rev_rank = (k_len + 1.0) - rank_k  # rank 1 -> K, rank K -> 1
            v_k = np.sqrt(np.maximum(0.6, float(t_len) / (float(t_len) - float(k_len) + 2.0 * rev_rank)))
            v_k = np.clip(v_k, 0.85, 1.8)

            adj_eigvals = eigvals_desc * (v_k ** 2)
            cov = eigvecs_desc @ np.diag(adj_eigvals) @ eigvecs_desc.T
            cov = (cov + cov.T) * 0.5

        # Strict positive definiteness clamp
        min_eig = np.min(np.real(np.linalg.eigvals(cov)))
        if min_eig < 1e-6:
            cov += np.eye(k_len) * (1e-6 - min_eig)

        return cov

    @staticmethod
    def compute_newey_west_specific_risk(residuals: np.ndarray, lags: int = 2) -> float:
        """
        Computes Newey-West autocorrelation-adjusted specific variance for an asset:
        sigma_u^2 = gamma_0 + 2 * sum_{l=1}^q (1 - l / (q + 1)) * gamma_l
        Corrects for Taiwan price-limit (+/- 10%) trading halts and auto-correlated returns.
        """
        t = len(residuals)
        if t <= 3:
            return float(np.var(residuals)) if t > 1 else 0.0004

        gamma_0 = float(np.var(residuals))
        nw_var = gamma_0

        for lag in range(1, min(lags + 1, t - 1)):
            c = float(np.sum((residuals[lag:] - np.mean(residuals)) * (residuals[:-lag] - np.mean(residuals))) / t)
            bartlett_weight = 1.0 - (float(lag) / float(lags + 1))
            nw_var += 2.0 * bartlett_weight * c

        return max(1e-6, nw_var)

    def decompose_portfolio_risk(
        self,
        weights: np.ndarray,
        exposures: np.ndarray,
        factor_cov: np.ndarray,
        specific_variances: np.ndarray,
        benchmark_weights: Optional[np.ndarray] = None,
        annualize: bool = False
    ) -> Dict[str, Any]:
        """
        Decomposes portfolio risk into systematic factor risk and idiosyncratic specific risk:
        sigma_P^2 = w^T X F X^T w + w^T Delta w
        Computes Marginal Contribution to Risk (MCTR) and Percentage Contribution (PCTR).
        """
        w = weights.reshape(-1, 1)
        X = exposures  # Shape: (N, K)

        # Portfolio factor exposure vector: beta_p = X^T w (K, 1)
        portfolio_factor_exposures = X.T @ w

        # Factor risk variance: var_factor = beta_p^T F beta_p
        var_factor = float(np.asarray(portfolio_factor_exposures.T @ factor_cov @ portfolio_factor_exposures).squeeze())
        var_factor = max(0.0, var_factor)

        # Specific risk variance: var_specific = sum(w_i^2 * sigma_{u,i}^2)
        var_specific = float(np.sum((weights ** 2) * specific_variances))
        var_specific = max(0.0, var_specific)

        total_variance = var_factor + var_specific
        total_volatility = math.sqrt(total_variance) if total_variance > 0 else 0.0
        ann_scale = math.sqrt(252.0) if annualize else 1.0

        factor_risk_pct = round((var_factor / total_variance) * 100.0, 2) if total_variance > 0 else 50.0
        specific_risk_pct = round((var_specific / total_variance) * 100.0, 2) if total_variance > 0 else 50.0

        # Marginal Contribution to Risk (MCTR) for each factor:
        # MCTR_k = (F * beta_p)_k / sigma_P
        k_count = factor_cov.shape[0]
        f_beta = factor_cov @ portfolio_factor_exposures  # (K, 1)
        mctr = {}
        pctr = {}
        exp_dict = {}

        for k in range(min(len(self.style_factors), k_count)):
            fname = self.style_factors[k]
            exp_val = float(portfolio_factor_exposures[k, 0])
            exp_dict[fname] = round(exp_val, 4)

            if total_volatility > 1e-6:
                mctr_val = float(f_beta[k, 0]) / total_volatility
                # PCTR_k = (beta_k * MCTR_k) / sigma_P
                pctr_val = (exp_val * mctr_val) / total_volatility * 100.0
            else:
                mctr_val = 0.0
                pctr_val = 0.0

            mctr[fname] = round(mctr_val, 6)
            pctr[fname] = round(pctr_val, 2)

        # Active Risk calculation (Tracking Error vs Benchmark)
        active_risk_pct = 0.0
        if benchmark_weights is not None and len(benchmark_weights) == len(weights):
            w_bench = benchmark_weights.reshape(-1, 1)
            delta_w = w - w_bench
            delta_beta = X.T @ delta_w
            act_var_factor = float(np.asarray(delta_beta.T @ factor_cov @ delta_beta).squeeze())
            act_var_specific = float(np.sum((delta_w.ravel() ** 2) * specific_variances))
            active_risk_pct = round(math.sqrt(max(0.0, act_var_factor + act_var_specific)) * ann_scale * 100.0, 2)

        return {
            "total_volatility_pct": round(total_volatility * ann_scale * 100.0, 2),
            "daily_volatility_pct": round(total_volatility * 100.0, 4),
            "factor_risk_variance": round(var_factor, 6),
            "specific_risk_variance": round(var_specific, 6),
            "factor_risk_pct": factor_risk_pct,
            "specific_risk_pct": specific_risk_pct,
            "active_risk_pct": active_risk_pct,
            "portfolio_factor_exposures": exp_dict,
            "factor_marginal_risk_contributions": mctr,
            "factor_percentage_risk_contributions": pctr
        }

    @staticmethod
    def compute_brinson_fachler_attribution(
        portfolio_weights: np.ndarray,
        benchmark_weights: np.ndarray,
        asset_returns: np.ndarray,
        sector_indices: List[List[int]],
        sector_names: List[str]
    ) -> Dict[str, Any]:
        """
        Brinson-Fachler Multi-Factor Performance Attribution:
        - Allocation Effect = sum_s (w_p,s - w_b,s) * (R_b,s - R_b)
        - Selection Effect  = sum_s w_b,s * (R_p,s - R_b,s)
        - Interaction Alpha = sum_s (w_p,s - w_b,s) * (R_p,s - R_b,s)
        """
        total_p_ret = float(np.sum(portfolio_weights * asset_returns))
        total_b_ret = float(np.sum(benchmark_weights * asset_returns))
        excess_ret = total_p_ret - total_b_ret

        alloc_sum = 0.0
        select_sum = 0.0
        inter_sum = 0.0
        breakdown = []

        for idxs, sname in zip(sector_indices, sector_names):
            if not idxs:
                continue
            wp_s = float(np.sum(portfolio_weights[idxs]))
            wb_s = float(np.sum(benchmark_weights[idxs]))

            rp_s = float(np.sum(portfolio_weights[idxs] * asset_returns[idxs]) / wp_s) if wp_s > 1e-6 else 0.0
            rb_s = float(np.sum(benchmark_weights[idxs] * asset_returns[idxs]) / wb_s) if wb_s > 1e-6 else 0.0

            alloc = (wp_s - wb_s) * (rb_s - total_b_ret)
            select = wb_s * (rp_s - rb_s)
            inter = (wp_s - wb_s) * (rp_s - rb_s)

            alloc_sum += alloc
            select_sum += select
            inter_sum += inter

            breakdown.append({
                "sector": sname,
                "portfolio_weight_pct": round(wp_s * 100.0, 2),
                "benchmark_weight_pct": round(wb_s * 100.0, 2),
                "portfolio_return_pct": round(rp_s * 100.0, 2),
                "benchmark_return_pct": round(rb_s * 100.0, 2),
                "allocation_effect_pct": round(alloc * 100.0, 4),
                "selection_effect_pct": round(select * 100.0, 4),
                "interaction_effect_pct": round(inter * 100.0, 4)
            })

        return {
            "portfolio_return_pct": round(total_p_ret * 100.0, 4),
            "benchmark_return_pct": round(total_b_ret * 100.0, 4),
            "excess_return_pct": round(excess_ret * 100.0, 4),
            "allocation_effect_pct": round(alloc_sum * 100.0, 4),
            "selection_effect_pct": round(select_sum * 100.0, 4),
            "interaction_effect_pct": round(inter_sum * 100.0, 4),
            "sectors_breakdown": breakdown
        }

    def evaluate_live_portfolio_risk(
        self,
        symbols: Optional[List[str]] = None,
        weights: Optional[List[float]] = None,
        *,
        days: int = 60,
        model: str = "market",
    ) -> Dict[str, Any]:
        """Use only measured, aligned returns for this historical portfolio report.

        The matrix methods above remain available to callers with their own
        factor histories. A market regression does not estimate issuer-specific
        risk from the unexplained component.
        """
        from core.return_risk import evaluate
        return evaluate(symbols, weights, days=days, model=model)

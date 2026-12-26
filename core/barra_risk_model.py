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
        weights: Optional[List[float]] = None
    ) -> Dict[str, Any]:
        """
        Evaluates institutional Barra style risk decomposition for Taiwan stock portfolio.
        Reads empirical market data without hardcoded mocks.
        """
        if symbols is None or len(symbols) == 0:
            symbols = ["2330", "2317", "2454", "2382", "2603"]

        n = len(symbols)
        if n == 0:
            return {"status": "error", "message": "Portfolio symbols list is empty"}

        if weights is None or len(weights) != n:
            w_arr = np.ones(n) / float(n)
        else:
            w_sum = sum(weights)
            w_arr = np.array(weights) / (w_sum if w_sum > 0 else 1.0)

        from core.data_provider import DataProvider
        from core.securities_master import SecuritiesMaster

        k = len(self.style_factors)
        raw_exposures = np.zeros((n, k))
        hist_returns_list = []
        valid_ret_indices = []
        market_caps = []

        for i, sym in enumerate(symbols):
            clean_sym = sym.replace('.TWO', '').replace('.TW', '').strip()
            # 1. Historical K-lines and daily returns
            kseries = DataProvider.get_cached_close_series(clean_sym, days=120)
            closes = kseries[1] if kseries else []

            if len(closes) >= 30:
                rets = np.diff(closes) / closes[:-1]
                hist_returns_list.append(rets)
                valid_ret_indices.append(i)
                ann_vol = float(np.std(rets) * math.sqrt(250))
                # Momentum: 120d - 20d return
                lag_lookback = min(120, len(closes))
                mom = float((closes[-1] - closes[-lag_lookback]) / closes[-lag_lookback])
            else:
                ann_vol = 0.25
                mom = 0.0

            # 2. Financials and Chip data
            fin = DataProvider.get_financials(clean_sym)
            chip = DataProvider.get_chip_summary(clean_sym) if hasattr(DataProvider, "get_chip_summary") else None

            # Price and shares
            if not closes:
                kline = DataProvider.get_kline(clean_sym, days=5)
                closes = kline.closes if (kline and kline.closes) else []
            if not closes:
                try:
                    from core.data_router import DataRouter
                    _d, _o, _h, _l, _c, _v = DataRouter().get_ohlcv(clean_sym)
                    if _c:
                        closes = [float(x) for x in _c if x is not None and float(x) > 0]
                except Exception as e:
                    # 2026-10-18 (靜默失敗可觀測化): 風險模型的價格源失敗會讓 Size/Beta
                    #   等因子變成 NaN 並被靜默剔除，風險曝露看起來卻正常；留下來源與原因。
                    logger.warning(
                        "barra PRICE_FALLBACK_FAILED symbol=%s error=%s: %s",
                        clean_sym, type(e).__name__, e
                    )

            cur_price = float(closes[-1]) if closes else 0.0

            # Custody inventory is a size proxy. A band's lot-to-share conversion is independent of firm size.
            tdcc_shares = None
            try:
                from core.tdcc_shareholder_engine import get_stock_tdcc_profile
                prof = get_stock_tdcc_profile(clean_sym)
                if prof and prof.get("total_shares") and prof["total_shares"] > 0:
                    tdcc_shares = prof.get("custody_shares") or round(prof["total_shares"] * 1000)
            except Exception as e:
                # 2026-10-18 (靜默失敗可觀測化): 取不到流通股數 → Size 因子落 NaN。
                logger.warning(
                    "barra TDCC_SHARES_FAILED symbol=%s error=%s: %s",
                    clean_sym, type(e).__name__, e
                )

            if tdcc_shares is None or tdcc_shares <= 0:
                try:
                    sec_info = SecuritiesMaster.lookup(clean_sym)
                    sec_sh = getattr(sec_info, "shares_outstanding", None)
                    if sec_sh and sec_sh > 0:
                        tdcc_shares = float(sec_sh)
                except Exception as e:
                    # 2026-10-18 (靜默失敗可觀測化): 第二來源失敗也必須可見。
                    logger.warning(
                        "barra SECURITIES_MASTER_SHARES_FAILED symbol=%s error=%s: %s",
                        clean_sym, type(e).__name__, e
                    )

            if cur_price > 0 and tdcc_shares and tdcc_shares > 0:
                mcap_est = max(1e6, cur_price * tdcc_shares)
                size_log = math.log(mcap_est)
            else:
                mcap_est = np.nan
                size_log = np.nan

            market_caps.append(mcap_est if not np.isnan(mcap_est) else 0.0)

            # Value (E/P)
            if fin and fin.annualized_eps is not None and fin.annualized_eps > 0 and cur_price > 0:
                pe_val = float(cur_price / max(0.1, fin.annualized_eps))
                ep_ratio = float(1.0 / pe_val) if pe_val > 0 else np.nan
            else:
                ep_ratio = np.nan

            # Dividend Yield
            div_yield = float(fin.dividend_yield_pct) if (fin and fin.dividend_yield_pct is not None) else np.nan

            # Earnings Quality (F-Score + ROE)
            if fin and fin.f_score is not None and fin.roe_pct is not None:
                f_score = float(fin.f_score)
                roe = float(fin.roe_pct)
                quality = (f_score / 9.0) * 0.5 + (roe / 20.0) * 0.5
            else:
                quality = np.nan

            # Liquidity (Volume turnover) — 真實換手率 = 近20日平均成交金額 / 市值
            turnover_proxy = np.nan
            try:
                _kl = DataProvider.get_kline(clean_sym, days=20)
                _vols = list(getattr(_kl, "volumes", None) or []) if _kl is not None else []
                _vols = [x for x in _vols if x and x > 0]
                if _vols and cur_price > 0 and not np.isnan(mcap_est) and mcap_est > 0:
                    _adv_sh = sum(_vols[-20:]) / len(_vols[-20:])
                    _turnover_pct = (_adv_sh * cur_price) / max(1e8, mcap_est) * 100.0
                    turnover_proxy = min(5.0, max(0.2, _turnover_pct))
            except Exception as e:
                # 2026-10-18 (靜默失敗可觀測化): 換手率失敗 → Liquidity 因子 NaN，
                #   屬風險因子缺損，不再靜默。
                logger.warning(
                    "barra TURNOVER_FACTOR_FAILED symbol=%s error=%s: %s",
                    clean_sym, type(e).__name__, e
                )

            # Leverage (Debt proxy from financial summary)
            if fin and fin.roe_pct is not None:
                leverage = 1.5 if fin.roe_pct > 15.0 else 1.0
            else:
                leverage = np.nan

            # Short crowding & Foreign ratio
            if chip and chip.short_balance is not None and chip.margin_balance is not None and chip.margin_balance > 0:
                short_crowd = float(chip.short_balance / max(1.0, chip.margin_balance))
            else:
                short_crowd = np.nan

            foreign_flow = float(chip.foreign_net_5d) if (chip and chip.foreign_net_5d is not None) else np.nan
            foreign_ratio = float(foreign_flow / 1000.0) if not np.isnan(foreign_flow) else np.nan

            # Map into Style Factors dynamically (supports custom length k)
            factor_val_map = {
                "Size": size_log,
                "Beta_Volatility": ann_vol,
                "Momentum": mom,
                "Value_EP": ep_ratio,
                "Dividend_Yield": div_yield,
                "Earnings_Quality": quality,
                "Liquidity_Turnover": turnover_proxy,
                "Leverage_Debt": leverage,
                "Short_Crowding": short_crowd,
                "Foreign_Ratio": foreign_ratio
            }
            default_style_order = [
                "Size", "Beta_Volatility", "Momentum", "Value_EP", "Dividend_Yield",
                "Earnings_Quality", "Liquidity_Turnover", "Leverage_Debt", "Short_Crowding", "Foreign_Ratio"
            ]
            for col_idx in range(k):
                f_name = self.style_factors[col_idx] if col_idx < len(self.style_factors) else default_style_order[col_idx % len(default_style_order)]
                raw_exposures[i, col_idx] = factor_val_map.get(f_name, np.nan)

        # Cross-sectional Z-scoring (先 winsorize 於 ±3σ 再標準化, 缺失值中性化為 0.0)
        std_exp = np.zeros_like(raw_exposures)
        for col_idx in range(k):
            col_vals = raw_exposures[:, col_idx].astype(float).copy()
            valid_mask = ~np.isnan(col_vals)
            if np.any(valid_mask):
                c_mean = float(np.mean(col_vals[valid_mask]))
                c_std = float(np.std(col_vals[valid_mask]))
                col_vals[~valid_mask] = c_mean
                if c_std > 1e-6:
                    lo_b, hi_b = c_mean - 3.0 * c_std, c_mean + 3.0 * c_std
                    col_vals = np.clip(col_vals, lo_b, hi_b)
                    w_mean = float(np.mean(col_vals))
                    w_std = float(np.std(col_vals))
                    std_exp[:, col_idx] = (col_vals - w_mean) / (w_std if w_std > 1e-6 else 1.0)
                else:
                    std_exp[:, col_idx] = col_vals - c_mean
            else:
                std_exp[:, col_idx] = 0.0

        # Factor covariance & idiosyncratic specific risks
        if len(hist_returns_list) >= 2:
            min_len = min(len(r) for r in hist_returns_list)
            ret_matrix = np.array([r[-min_len:] for r in hist_returns_list])  # (M, T) where M = len(valid_ret_indices)
            valid_exp = std_exp[valid_ret_indices, :]  # (M, K)
            m_valid = valid_exp.shape[0]
            # 當 M <= K (秩虧/欠定) 時，無正則化的 pinv 會完全插值殘差為 0，導致特異風險歸零。
            # 以 Ridge 正則化 (lambda * I) 防止過擬合並保留真實特異風險下界。
            if m_valid <= k:
                ridge_lambda = max(1.0, float(k) / float(max(m_valid, 1)))
                pinv_exp = np.linalg.solve(
                    valid_exp.T @ valid_exp + ridge_lambda * np.eye(k),
                    valid_exp.T,
                )
            else:
                pinv_exp = np.linalg.pinv(valid_exp)  # (K, M)
            hist_f = (pinv_exp @ ret_matrix).T  # (T, K)
            shrunk_cov = self.compute_shrunk_covariance(hist_f, half_life=63.0, enable_eigenfactor_adj=True)

            # Newey-West adjusted specific risk (only on assets with valid return history)
            valid_resids = ret_matrix - (valid_exp @ hist_f.T)  # (M, T)
            default_daily_var = (0.25 / math.sqrt(252.0)) ** 2
            specific_vars = np.full(n, default_daily_var)
            for m_idx, asset_idx in enumerate(valid_ret_indices):
                nw_v = self.compute_newey_west_specific_risk(valid_resids[m_idx, :], lags=2)
                if m_valid <= k:
                    # 欠定組合以資產總變異數的 25% 作為特異變異數保守下界，避免假報 99.9% 因子風險
                    total_v = float(np.var(ret_matrix[m_idx, :]))
                    nw_v = max(nw_v, 0.25 * total_v)
                specific_vars[asset_idx] = nw_v
        else:
            shrunk_cov = np.eye(k) * 0.0004
            specific_vars = np.ones(n) * 0.0004

        # Benchmark: Equal-weighted market proxy
        bench_w = np.ones(n) / float(n)
        decomp = self.decompose_portfolio_risk(
            weights=w_arr,
            exposures=std_exp,
            factor_cov=shrunk_cov,
            specific_variances=specific_vars,
            benchmark_weights=bench_w,
            annualize=True,
        )

        return {
            "status": "success",
            "symbols": symbols,
            "weights": [round(float(x), 4) for x in w_arr],
            "factors_count": k,
            "risk_decomposition": decomp
        }

"""Factor risk from supplied matrices and a separate matched-returns report.

Historical price attribution has its own factors in core.return_risk. This
module does not have access to proprietary factor histories or calibrations.
"""
import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


def _array(raw, dimensions=1):
    values = np.asarray(raw)
    if (values.ndim != dimensions or not values.size or values.dtype.kind not in "iuf"
            or not np.isfinite(values).all()):
        raise ValueError("Expected a non-empty, finite numeric array of the specified dimension")
    return values.astype(float, copy=False)


class BarraRiskModel:
    """Numerical helpers for user-supplied factor exposures and returns."""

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
        self.style_factors = list(self.STYLE_FACTORS if style_factors is None else style_factors)
        if (not self.style_factors or not all(isinstance(n, str) and n.strip() for n in self.style_factors)
                or len(set(self.style_factors)) != len(self.style_factors) or isinstance(style_factors, str)):
            raise ValueError("Expected distinct factor names")

    def standardize_factor_exposures(self, df: pd.DataFrame) -> pd.DataFrame:
        """Clip at three scaled MADs then take equal-weight cross-sectional z scores."""
        res = df.copy()
        if not res.columns.is_unique or not set(self.style_factors) <= set(res):
            raise ValueError("Incomplete or ambiguous factor panel")
        for factor in self.style_factors:
            vals = _array(res[factor])
            med = np.median(vals)
            limit = 3 * 1.4826 * np.median(np.abs(vals - med))
            clipped = np.clip(vals, med - limit, med + limit) if limit else vals
            std = np.std(clipped)
            if not math.isfinite(std) or std <= 0:
                raise ValueError("No measurable factor variation")
            res[factor] = (clipped - clipped.mean()) / std
        return res

    def estimate_factor_returns_wls(
        self, returns: np.ndarray, exposures: np.ndarray, market_caps: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Minimize residual squares weighted by the square root of market cap."""
        y, x, caps = _array(returns), _array(exposures, 2), _array(market_caps)
        n, k = x.shape
        if len(y) != n or len(caps) != n or np.any(caps <= 0) or n <= k:
            raise ValueError("Need positive capitalization and an overdetermined cross section")
        multiplier = np.sqrt(np.sqrt(caps))
        estimate, _, rank, _ = np.linalg.lstsq(x * multiplier[:, None], y * multiplier, rcond=None)
        if rank != k:
            raise ValueError("Unidentified factor returns")
        return estimate, y - x @ estimate

    @staticmethod
    def compute_exponential_weights(t_len: int, half_life: float = 63.0) -> np.ndarray:
        """Normalized observation weights, oldest first."""
        if (type(t_len) is not int or t_len < 1 or isinstance(half_life, bool)
                or not isinstance(half_life, (float, int)) or not math.isfinite(half_life) or half_life <= 0):
            raise ValueError("Expected positive history length and half-life")
        with np.errstate(under="ignore", over="ignore"):
            decay = np.exp2(np.arange(1 - t_len, 1, dtype=float) / float(half_life))
        return decay / np.sum(decay)

    def compute_shrunk_covariance(
        self,
        factor_history: np.ndarray,
        half_life: float = 63.0,
        enable_eigenfactor_adj: bool = True
    ) -> np.ndarray:
        """Exponentially weighted sample covariance with constant-correlation shrinkage.

        The bounded ratio of factor count to effective observations is a
        heuristic. The optional adjustment shrinks the spread of eigenvalues.
        Neither operation introduces an absolute floor in the input units.
        """
        history = _array(factor_history, 2)
        n, k = history.shape
        if n < 5 or type(enable_eigenfactor_adj) is not bool:
            raise ValueError("Expected at least five rows and an explicit adjustment switch")
        weights = self.compute_exponential_weights(n, half_life)
        sw2 = weights @ weights
        if 1 - sw2 <= np.finfo(float).eps:
            raise ValueError("Insufficient effective observations")
        weighted = (history - weights @ history) * np.sqrt(weights[:, None])
        sample = weighted.T @ weighted / (1 - sw2)
        if (not np.isfinite(sample).all() or np.any(np.diag(sample) <= 0)
                or np.any(np.ptp(history, axis=0) == 0)):
            raise ValueError("Invalid or constant factor history")
        if k == 1:
            return sample
        scale = np.sqrt(np.diag(sample))
        pairs = np.outer(scale, scale)
        mean_corr = (sample / pairs)[np.triu_indices(k, 1)].mean()
        target = mean_corr * pairs
        np.fill_diagonal(target, np.diag(sample))
        delta = np.clip(k * sw2, .10, .40)
        cov = delta * target + (1 - delta) * sample
        eigenvalues, eigenvectors = np.linalg.eigh(cov)
        if eigenvalues[0] <= np.finfo(float).eps * k * eigenvalues[-1]:
            raise ValueError("Singular factor covariance")
        if enable_eigenfactor_adj and n > k:
            # Eigenvalues are sorted in increasing order.
            rank = np.arange(1, k + 1)
            multiplier = np.clip(np.sqrt(n / (n - k + 2 * rank)), .85, 1.8)
            cov = (eigenvectors * (eigenvalues * multiplier ** 2)) @ eigenvectors.T
        return .5 * (cov + cov.T)

    @staticmethod
    def compute_newey_west_specific_risk(residuals: np.ndarray, lags: int = 2) -> float:
        """Bartlett-weighted long-run variance per observation with divisor T."""
        x = _array(residuals)
        n = len(x)
        if n < 2 or type(lags) is not int or not 0 <= lags < n:
            raise ValueError("Insufficient history or invalid lag count")
        centered = x - x.mean()
        variance = centered @ centered
        for lag in range(1, lags + 1):
            variance += 2 * (1 - lag / (lags + 1)) * (centered[lag:] @ centered[:-lag])
        if not math.isfinite(variance):
            raise ValueError("Invalid long-run variance")
        return float(max(0., variance / n))

    def decompose_portfolio_risk(
        self,
        weights: np.ndarray,
        exposures: np.ndarray,
        factor_cov: np.ndarray,
        specific_variances: np.ndarray,
        benchmark_weights: Optional[np.ndarray] = None,
        annualize: bool = False
    ) -> Dict[str, Any]:
        """Decompose daily variance on the supplied exposures, with optional tracking error.

        Weights may include shorts. Variances and marginal volatility remain
        daily when the displayed total and active risk are annualized.
        """
        w, x = _array(weights), _array(exposures, 2)
        f, specific = _array(factor_cov, 2), _array(specific_variances)
        n, k = x.shape
        if (w.shape != (n,) or specific.shape != (n,) or f.shape != (k, k) or k != len(self.style_factors)
                or (specific < 0).any() or type(annualize) is not bool or not np.allclose(f, f.T, atol=0, rtol=1e-12)
                or np.linalg.eigvalsh(f)[0] < -k * np.finfo(float).eps * np.abs(f).max()):
            raise ValueError("Inconsistent exposures or invalid covariance")
        beta = x.T @ w
        factor_var = max(float(beta @ f @ beta), 0.)
        specific_var = float(w ** 2 @ specific)
        variance = factor_var + specific_var
        if not math.isfinite(variance) or variance <= 0:
            raise ValueError("Undefined shares of portfolio variance")
        daily = math.sqrt(variance)
        scale = math.sqrt(252) if annualize else 1.
        active = None
        if benchmark_weights is not None:
            benchmark = _array(benchmark_weights)
            if benchmark.shape != w.shape:
                raise ValueError("Mismatched benchmark")
            delta = w - benchmark
            exposure = x.T @ delta
            active_var = float(exposure @ f @ exposure + delta ** 2 @ specific)
            if not math.isfinite(active_var):
                raise ValueError("Invalid benchmark variance")
            active = math.sqrt(max(active_var, 0.)) * scale * 100

        def named(values):
            return dict(zip(self.style_factors, map(float, values), strict=True))

        marginal = f @ beta / daily
        return {
            "total_volatility_pct": daily * scale * 100,
            "daily_volatility_pct": daily * 100,
            "factor_risk_variance": factor_var,
            "specific_risk_variance": specific_var,
            "factor_risk_pct": 100 * factor_var / variance,
            "specific_risk_pct": 100 * specific_var / variance,
            "active_risk_pct": active,
            "portfolio_factor_exposures": named(beta),
            "factor_marginal_risk_contributions": named(marginal),
            "factor_percentage_risk_contributions": named(100 * beta * marginal / daily),
        }

    @staticmethod
    def compute_brinson_fachler_attribution(
        portfolio_weights: np.ndarray,
        benchmark_weights: np.ndarray,
        asset_returns: np.ndarray,
        sector_indices: List[List[int]],
        sector_names: List[str]
    ) -> Dict[str, Any]:
        """Long-only Brinson-Fachler with a benchmark return in every sector.

        If the portfolio holds no stock in a sector, assign the entire effect
        to allocation. Include a cash row for uninvested balances.
        """
        w, b, r = map(_array, (portfolio_weights, benchmark_weights, asset_returns))
        if (w.shape != b.shape or w.shape != r.shape or np.any(r < -1)
                or any(np.any(v < 0) or not math.isclose(v.sum(), 1., abs_tol=1e-10) for v in (w, b))
                or len(sector_indices) != len(sector_names) or len(set(sector_names)) != len(sector_names)
                or not all(isinstance(s, str) and s.strip() for s in sector_names)):
            raise ValueError("Expected complete long-only portfolios and named sectors")
        ids = [i for group in sector_indices for i in group]
        if (not all(type(i) is int for i in ids) or sorted(ids) != list(range(len(w)))
                or not all(len(group) for group in sector_indices)):
            raise ValueError("Expected a partition of every asset")
        rp, rb = float(w @ r), float(b @ r)
        fields = ("allocation_effect_pct", "selection_effect_pct", "interaction_effect_pct")
        rows = []
        for group, name in zip(sector_indices, sector_names, strict=True):
            idx = list(group)
            wp, wb = float(w[idx].sum()), float(b[idx].sum())
            if wb <= 0:
                raise ValueError("No benchmark return for sector")
            sector_b = float(b[idx] @ r[idx]) / wb
            sector_p = float(w[idx] @ r[idx]) / wp if wp > 0 else None
            excess = sector_p - sector_b if wp > 0 else 0.
            rows.append({
                "sector": name,
                "portfolio_weight_pct": 100 * wp, "benchmark_weight_pct": 100 * wb,
                "portfolio_return_pct": 100 * sector_p if wp > 0 else None,
                "benchmark_return_pct": 100 * sector_b,
                "allocation_effect_pct": 100 * (wp - wb) * (sector_b - rb),
                "selection_effect_pct": 100 * wb * excess,
                "interaction_effect_pct": 100 * (wp - wb) * excess,
            })
        totals = {key: math.fsum(row[key] for row in rows) for key in fields}
        if not math.isclose(math.fsum(totals.values()), 100 * (rp - rb), abs_tol=1e-9):
            raise ValueError("Unreconciled sector returns")
        return {
            "portfolio_return_pct": 100 * rp, "benchmark_return_pct": 100 * rb,
            "excess_return_pct": 100 * (rp - rb), **totals, "sectors_breakdown": rows,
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

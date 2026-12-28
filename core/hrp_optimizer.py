# -*- coding: utf-8 -*-
"""
core/hrp_optimizer.py
================================================================================
Hierarchical Risk Parity (HRP) Portfolio Optimizer
--------------------------------------------------------------------------------
Implements Marcos Lopez de Prado (2016), "Building Diversified Portfolios that
Outperform Out-of-Sample", Journal of Portfolio Management, 42(4), 59-69:

  1. Tree Clustering:
       Correlation-distance matrix d_{i,j} = sqrt(0.5 * (1 - rho_{i,j}))
       clustered via hierarchical linkage (default: single linkage; also
       supports ward, complete, average).
  2. Quasi-Diagonalization (Seriation):
       Reorders rows/columns of the covariance matrix by linkage tree leaf
       traversal so strongly correlated assets sit adjacently on the diagonal.
  3. Recursive Inverse-Variance Bisection:
       Allocates capital top-down across bisected clusters using each cluster's
       inverse-variance portfolio (IVP) variance — avoiding ill-conditioned
       covariance matrix inversion (Sigma^-1) entirely.

Fail-closed invariants:
  - Rejects empty/single-asset inputs or non-finite returns/covariance matrices.
  - Enforces sum(w) + cash_weight == 1.0 and box bounds via exact KKT bounded
    simplex projection (Condat 2016) whenever constraints bind.
  - Zero fabricated data; pure-Python fallback if SciPy is unavailable.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


@dataclass
class HRPResult:
    """Structured output of Hierarchical Risk Parity allocation."""

    symbols: List[str]
    weights: List[float]
    ordered_symbols: List[str]
    linkage_method: str
    expected_annual_volatility_pct: float
    diversification_ratio: float
    herfindahl_index: float
    effective_n: float
    max_weight: float
    min_weight: float
    cash_weight: float = 0.0
    solver_name: str = "hrp_scipy_linkage"
    diagnostics: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _validate_square_finite_matrix(mat: Sequence[Sequence[float]], n: int) -> List[List[float]]:
    if len(mat) != n:
        raise ValueError(f"Covariance matrix row count ({len(mat)}) != symbols count ({n})")
    out: List[List[float]] = []
    for i, row in enumerate(mat):
        if len(row) != n:
            raise ValueError(f"Covariance matrix row {i} length ({len(row)}) != {n}")
        clean_row: List[float] = []
        for j, val in enumerate(row):
            fv = float(val)
            if not math.isfinite(fv):
                raise ValueError(f"Non-finite covariance entry at ({i}, {j}): {val}")
            clean_row.append(fv)
        out.append(clean_row)
    return out


def _cov_to_corr_and_dist(cov: List[List[float]]) -> Tuple[List[List[float]], List[List[float]]]:
    """Convert covariance matrix to correlation matrix and Lopez de Prado distance matrix."""
    n = len(cov)
    stds = [math.sqrt(max(1e-18, cov[i][i])) for i in range(n)]
    corr = [[0.0] * n for _ in range(n)]
    dist = [[0.0] * n for _ in range(n)]
    for i in range(n):
        corr[i][i] = 1.0
        dist[i][i] = 0.0
        for j in range(i + 1, n):
            raw_rho = cov[i][j] / (stds[i] * stds[j])
            rho = max(-1.0, min(1.0, raw_rho))
            corr[i][j] = rho
            corr[j][i] = rho
            d_ij = math.sqrt(max(0.0, 0.5 * (1.0 - rho)))
            dist[i][j] = d_ij
            dist[j][i] = d_ij
    return corr, dist


def _pure_python_single_linkage_order(dist: List[List[float]]) -> List[int]:
    """Deterministic pure-Python single-linkage hierarchical seriation fallback."""
    n = len(dist)
    if n <= 2:
        return list(range(n))

    clusters: Dict[int, List[int]] = {i: [i] for i in range(n)}
    next_id = n

    while len(clusters) > 1:
        keys = sorted(clusters.keys())
        best_pair: Tuple[int, int] = (keys[0], keys[1])
        best_d = float("inf")
        for idx_a in range(len(keys)):
            ka = keys[idx_a]
            members_a = clusters[ka]
            for idx_b in range(idx_a + 1, len(keys)):
                kb = keys[idx_b]
                members_b = clusters[kb]
                d_ab = min(dist[i][j] for i in members_a for j in members_b)
                if d_ab < best_d:
                    best_d = d_ab
                    best_pair = (ka, kb)
        ka, kb = best_pair
        clusters[next_id] = clusters.pop(ka) + clusters.pop(kb)
        next_id += 1

    return next(iter(clusters.values()))


def _quasi_diag_from_linkage(link_matrix: Any, n: int) -> List[int]:
    """Iterative Lopez de Prado quasi-diagonalization leaf ordering from SciPy linkage."""
    if n <= 1:
        return list(range(n))
    sort_ix: List[int] = [int(link_matrix[-1, 0]), int(link_matrix[-1, 1])]
    while any(idx >= n for idx in sort_ix):
        expanded: List[int] = []
        for idx in sort_ix:
            if idx >= n:
                row = idx - n
                expanded.append(int(link_matrix[row, 0]))
                expanded.append(int(link_matrix[row, 1]))
            else:
                expanded.append(idx)
        sort_ix = expanded
    return sort_ix


def _cluster_ivp_variance(cov: List[List[float]], cluster_indices: List[int]) -> float:
    """Inverse-variance portfolio (IVP) variance for a subset of assets."""
    inv_vars = [1.0 / max(1e-18, cov[i][i]) for i in cluster_indices]
    denom = sum(inv_vars)
    ivp_w = [v / denom for v in inv_vars]
    # V_c = w^T * Sigma_c * w
    var_c = 0.0
    m = len(cluster_indices)
    for a in range(m):
        ia = cluster_indices[a]
        wa = ivp_w[a]
        row_sum = 0.0
        for b in range(m):
            row_sum += cov[ia][cluster_indices[b]] * ivp_w[b]
        var_c += wa * row_sum
    return max(1e-18, var_c)


def _recursive_bisection(cov: List[List[float]], sort_ix: List[int]) -> Dict[int, float]:
    """Top-down recursive bisection allocating weights inversely to cluster variance."""
    weights: Dict[int, float] = {i: 1.0 for i in sort_ix}
    cluster_items: List[List[int]] = [list(sort_ix)]

    while cluster_items:
        next_clusters: List[List[int]] = []
        for cluster in cluster_items:
            if len(cluster) <= 1:
                continue
            mid = len(cluster) // 2
            left = cluster[:mid]
            right = cluster[mid:]
            var_left = _cluster_ivp_variance(cov, left)
            var_right = _cluster_ivp_variance(cov, right)
            alpha = 1.0 - var_left / (var_left + var_right)
            for idx in left:
                weights[idx] *= alpha
            for idx in right:
                weights[idx] *= (1.0 - alpha)
            if len(left) > 1:
                next_clusters.append(left)
            if len(right) > 1:
                next_clusters.append(right)
        cluster_items = next_clusters

    return weights


class HierarchicalRiskParityOptimizer:
    """
    Hierarchical Risk Parity (HRP) Portfolio Allocator (Lopez de Prado 2016).

    Usage:
        hrp = HierarchicalRiskParityOptimizer.from_returns(
            symbols=["2330", "2317", "2454", "2881"],
            historical_returns=returns_matrix,
        )
        res = hrp.optimize(max_single_weight=0.40)
    """

    SUPPORTED_LINKAGES = ("single", "complete", "average", "ward")

    def __init__(
        self,
        symbols: Sequence[str],
        cov_matrix: Sequence[Sequence[float]],
        linkage_method: str = "single",
        periods_per_year: int = 252,
    ) -> None:
        self.symbols = [str(s) for s in symbols]
        self.n = len(self.symbols)
        if self.n < 2:
            raise ValueError(f"HRP requires at least 2 symbols (got {self.n})")
        if linkage_method not in self.SUPPORTED_LINKAGES:
            raise ValueError(
                f"Unsupported linkage_method '{linkage_method}'. "
                f"Supported: {self.SUPPORTED_LINKAGES}"
            )
        self.cov = _validate_square_finite_matrix(cov_matrix, self.n)
        self.linkage_method = linkage_method
        self.periods_per_year = max(1, int(periods_per_year))

    @classmethod
    def from_returns(
        cls,
        symbols: Sequence[str],
        historical_returns: Sequence[Sequence[float]],
        linkage_method: str = "single",
        periods_per_year: int = 252,
    ) -> "HierarchicalRiskParityOptimizer":
        sym_list = [str(s) for s in symbols]
        if len(sym_list) < 2:
            raise ValueError(f"HRP requires at least 2 symbols (got {len(sym_list)})")
        if len(historical_returns) != len(sym_list):
            raise ValueError("historical_returns length must match symbols length")
        min_obs = min(len(r) for r in historical_returns)
        if min_obs < 5:
            raise ValueError(f"HRP requires at least 5 common return observations (got {min_obs})")
        aligned: List[List[float]] = []
        for sym, seq in zip(sym_list, historical_returns):
            tail = [float(x) for x in seq[-min_obs:]]
            if any(not math.isfinite(x) for x in tail):
                raise ValueError(f"Non-finite return detected in symbol {sym}")
            aligned.append(tail)

        from core.portfolio_optimizer import _covariance_matrix

        cov = _covariance_matrix(aligned)
        return cls(
            symbols=sym_list,
            cov_matrix=cov,
            linkage_method=linkage_method,
            periods_per_year=periods_per_year,
        )

    def _compute_seriation(self, dist: List[List[float]]) -> Tuple[List[int], str, List[str]]:
        diagnostics: List[str] = []
        try:
            import numpy as np
            from scipy.cluster.hierarchy import linkage
            from scipy.spatial.distance import squareform

            dist_np = np.array(dist, dtype=float)
            np.fill_diagonal(dist_np, 0.0)
            dist_np = 0.5 * (dist_np + dist_np.T)
            condensed = squareform(dist_np, checks=False)
            link = linkage(condensed, method=self.linkage_method)
            order = _quasi_diag_from_linkage(link, self.n)
            return order, f"hrp_scipy_{self.linkage_method}", diagnostics
        except Exception as exc:
            diagnostics.append(
                f"SciPy linkage unavailable ({type(exc).__name__}: {exc}); using pure-Python single-linkage fallback"
            )
            order = _pure_python_single_linkage_order(dist)
            return order, "hrp_pure_python_single", diagnostics

    def optimize(
        self,
        max_single_weight: float = 1.0,
        asset_bounds: Optional[Sequence[Tuple[float, float]]] = None,
    ) -> HRPResult:
        if not 0 < max_single_weight <= 1:
            raise ValueError("max_single_weight must be in (0, 1]")
        _, dist = _cov_to_corr_and_dist(self.cov)
        sort_ix, solver_name, diagnostics = self._compute_seriation(dist)

        raw_map = _recursive_bisection(self.cov, sort_ix)
        raw_weights = [float(raw_map[i]) for i in range(self.n)]
        total_w = sum(raw_weights)
        if total_w <= 0 or not math.isfinite(total_w):
            raise ValueError("HRP bisection produced degenerate non-positive weight sum")
        weights = [w / total_w for w in raw_weights]

        # Enforce optional box constraints via exact KKT bounded simplex projection
        eff_bounds: Optional[List[Tuple[float, float]]] = None
        if asset_bounds is not None:
            if len(asset_bounds) != self.n:
                raise ValueError("asset_bounds length must match symbols length")
            eff_bounds = [
                (max(0.0, float(lo)), min(float(hi), float(max_single_weight)))
                for lo, hi in asset_bounds
            ]
        elif max_single_weight < 1.0:
            eff_bounds = [(0.0, float(max_single_weight)) for _ in range(self.n)]

        target_total = 1.0
        if eff_bounds is not None:
            violated = any(
                weights[i] < eff_bounds[i][0] - 1e-9 or weights[i] > eff_bounds[i][1] + 1e-9
                for i in range(self.n)
            )
            if violated:
                from core.portfolio_optimizer import _project_bounded_simplex

                max_cap = sum(b[1] for b in eff_bounds)
                if max_cap >= 1.0 - 1e-9:
                    weights = _project_bounded_simplex(weights, eff_bounds, target_sum=1.0, tol=1e-12)
                    diagnostics.append(
                        f"HRP weights projected onto bounded simplex (max_single_weight={max_single_weight:.2f})"
                    )
                else:
                    # Strictly enforce hard per-asset cap and park unallocated residual in risk-free cash
                    target_total = max(0.0, max_cap)
                    weights = _project_bounded_simplex(weights, eff_bounds, target_sum=target_total, tol=1e-12)
                    diagnostics.append(
                        f"HRP box cap sum ({max_cap:.4f}) < 1.0; hard cap enforced and "
                        f"{1.0 - target_total:.2%} held in risk-free cash buffer"
                    )

        # Normalize to exact target_total within floating precision without violating box bounds
        weights = [round(w, 12) for w in weights]
        residual = round(target_total - sum(weights), 12)
        if abs(residual) > 0:
            candidate_idx = None
            if eff_bounds is not None:
                for i in sorted(range(self.n), key=lambda k: weights[k], reverse=(residual < 0)):
                    lo_i, hi_i = eff_bounds[i]
                    new_w = round(weights[i] + residual, 12)
                    if lo_i - 1e-9 <= new_w <= hi_i + 1e-9:
                        candidate_idx = i
                        break
            if candidate_idx is None:
                candidate_idx = max(range(self.n), key=lambda i: weights[i])
            weights[candidate_idx] = round(weights[candidate_idx] + residual, 12)
        cash_weight = max(0.0, round(1.0 - sum(weights), 12))

        # Portfolio statistics
        port_var = 0.0
        for i in range(self.n):
            row_sum = 0.0
            for j in range(self.n):
                row_sum += self.cov[i][j] * weights[j]
            port_var += weights[i] * row_sum
        port_vol_ann = math.sqrt(max(1e-18, port_var) * self.periods_per_year)
        asset_vols_ann = [
            math.sqrt(max(1e-18, self.cov[i][i]) * self.periods_per_year) for i in range(self.n)
        ]
        weighted_vol = sum(weights[i] * asset_vols_ann[i] for i in range(self.n))
        div_ratio = weighted_vol / max(1e-12, port_vol_ann)
        # Cash is one holding. Omitting its square inflates effective N when
        # the box constraints prevent full investment.
        hhi = sum(w * w for w in weights) + cash_weight ** 2
        effective_n = (1.0 / hhi) if hhi > 1e-12 else 0.0

        return HRPResult(
            symbols=list(self.symbols),
            weights=weights,
            ordered_symbols=[self.symbols[i] for i in sort_ix],
            linkage_method=self.linkage_method,
            expected_annual_volatility_pct=round(port_vol_ann * 100.0, 4),
            diversification_ratio=round(div_ratio, 4),
            herfindahl_index=round(hhi, 4),
            effective_n=round(effective_n, 3),
            max_weight=round(max(weights), 6),
            min_weight=round(min(weights), 6),
            cash_weight=cash_weight,
            solver_name=solver_name,
            diagnostics=diagnostics,
        )

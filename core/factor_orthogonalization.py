"""Cross-sectional collinearity and orthogonalization on observed inputs.

The terminal describes a separate, dated universe of stocks. It does not
estimate hidden order flow, earnings surprises or factor persistence from
a single cross section. The strategy adapter accepts its own named factors.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from pathlib import Path
import re
import sqlite3

import numpy as np

from core import paths, sector_sessions
from core.db_helper import db_session
from core.decision_policy import last_closed_session
from core.forming_bar_fix import settled_session
from core.market_beta import finite
from core.risk_inputs import _csv


@dataclass
class FactorVIFReport:
    factor_name: str
    vif: float
    is_collinear: bool
    status: str


@dataclass
class FactorDecayReport:
    factor_name: str
    ar1_phi: float
    ou_speed_lambda: float
    half_life_days: float
    regime: str


@dataclass
class OrthogonalizationResult:
    universe_size: int
    eligible_count: int
    candidate_count: int
    requested_size: int
    tickers: list[str]
    factor_names: list[str]
    raw_correlation_matrix: list[list[float]]
    vif_reports: list[FactorVIFReport]
    condition_number: float
    is_system_stable: bool
    raw_values: dict
    gram_schmidt_scores: dict
    lowdin_scores: dict
    source: str
    dates: list[str]
    evidence: dict

    def to_dict(self):
        return {
            **asdict(self), "start": self.dates[0], "end": self.dates[-1],
            "selection": "MEAN_SHARES_20D_DESC_THEN_CODE",
            "condition_basis": "CORRELATION_MATRIX",
            "decay_reports": [], "crowding_reports": [],
        }


def _matrix(data):
    arr = np.asarray(data)
    if (arr.ndim != 2 or arr.shape[0] <= arr.shape[1] or not arr.size
            or arr.dtype.kind not in "iuf" or not np.isfinite(arr).all()):
        raise ValueError("INCOMPLETE_CROSS_SECTION")
    return arr.astype(float, copy=False)


def _center(matrix):
    raw = _matrix(matrix)
    centered = raw - raw.mean(axis=0)
    if np.any(np.ptp(raw, axis=0) == 0) or not np.isfinite(centered).all():
        raise ValueError("CONSTANT_EXPOSURE")
    return centered


def _orthogonal(scores):
    if not np.allclose(scores.T @ scores / len(scores), np.eye(scores.shape[1]), atol=1e-8, rtol=1e-8):
        raise ValueError("SINGULAR_FACTORS")
    return scores


def _prices(values, days, *, require_shares):
    if not values or any(day not in values for day in days):
        return None
    close, volume = zip(*(values[day] for day in days), strict=True)
    if any(not finite(p) or not 0 < p <= 10**9 for p in close):
        return None
    if require_shares and any(not finite(v) or not 0 < v <= 10**14 or not float(v).is_integer() for v in volume):
        return None
    return np.asarray(close, dtype=float), volume


def _demo_history():
    folder = Path(paths.PRICE_CACHE_DIR)
    cutoff = settled_session()
    equities = {p.stem: _csv(p, cutoff) for p in sorted(folder.glob("*.csv"))
                if re.fullmatch(r"[1-8][0-9]{3}", p.stem)}
    equities["^TWII"] = _csv(folder / "TAIEX.csv", cutoff)
    if len(equities) < 2 or not all(equities.values()):
        raise ValueError("INSUFFICIENT_UNIVERSE")
    end = min(max(series) for series in equities.values())
    return sector_sessions.window(end), equities


class FactorOrthogonalizationEngine:
    CORE_FACTORS = ("RETURN_5D_PCT", "PREVIOUS_15D_PCT", "VOL_20D_ANN_PCT", "TAIEX_BETA", "VOLUME_5D_VS_15D")

    def __init__(self, db_path: Path | None = None):
        self.db_path = Path(db_path) if db_path is not None else paths.DATA_DIR / "institutional.db"

    @staticmethod
    def standardize_cross_section(X: np.ndarray) -> np.ndarray:
        centered = _center(X)
        scale = centered.std(axis=0)
        if not np.isfinite(scale).all() or np.any(scale <= 0):
            raise ValueError("CONSTANT_EXPOSURE")
        return centered / scale

    @classmethod
    def gram_schmidt_orthogonalize(cls, F):
        """Ordered residualization. Each output column has unit population variance."""
        raw = cls.standardize_cross_section(F)
        q, r = np.linalg.qr(raw, mode="reduced")
        if np.linalg.matrix_rank(r) != raw.shape[1]:
            raise ValueError("SINGULAR_FACTORS")
        return _orthogonal(q * np.sign(r.diagonal()) * math.sqrt(len(raw)))

    @classmethod
    def lowdin_orthogonalize(cls, F):
        """Symmetric whitening in the original factor order by the polar decomposition."""
        raw = cls.standardize_cross_section(F)
        u, s, vt = np.linalg.svd(raw, full_matrices=False)
        if s[-1] <= s[0] * max(raw.shape) * np.finfo(float).eps:
            raise ValueError("SINGULAR_FACTORS")
        return _orthogonal((u @ vt) * math.sqrt(len(raw)))

    @classmethod
    def pca_orthogonalize(cls, F):
        raw = cls.standardize_cross_section(F)
        u, s, vt = np.linalg.svd(raw, full_matrices=False)
        if s[-1] <= s[0] * max(raw.shape) * np.finfo(float).eps:
            raise ValueError("SINGULAR_FACTORS")
        # Fix SVD sign ambiguity by the largest loading.
        signs = np.sign(vt[np.arange(len(s)), np.abs(vt).argmax(axis=1)])
        return _orthogonal(u * signs * math.sqrt(len(raw)))

    @staticmethod
    def calculate_vif_and_condition_number(C):
        """Diagonal of inverse correlation and condition number of C, before whitening."""
        corr = np.asarray(C)
        if (corr.ndim != 2 or not corr.size or corr.shape[0] != corr.shape[1] or corr.dtype.kind not in "iuf"
                or not np.isfinite(corr).all() or not np.allclose(corr.T, corr, atol=1e-10, rtol=0)
                or not np.allclose(np.diag(corr), 1, atol=1e-10, rtol=0)):
            raise ValueError("INVALID_CORRELATION")
        eigen = np.linalg.eigvalsh(corr)
        if eigen[0] <= eigen[-1] * 1e-12:
            raise ValueError("SINGULAR_FACTORS")
        vifs = np.linalg.inv(corr).diagonal()
        if not np.isfinite(vifs).all() or np.any(vifs < 1 - 1e-9):
            raise ValueError("INVALID_VIF")
        return vifs.tolist(), float(eigen[-1] / eigen[0])

    @classmethod
    def orthogonalize_cross_section(cls, records, factor_cols, method="lowdin", weights=None):
        """Transform a complete strategy cross section. Never inject neutral observations."""
        n, k = len(records), len(factor_cols)
        clean = [dict(row) for row in records]
        for row in clean:
            row.pop("pure_alpha_score", None)
            for col in factor_cols:
                row.pop(f"{col}_ortho", None)
        diag = {"sample_size": n, "factors_count": k, "is_orthogonalized": False}
        if n <= k or n < 5 or not k:
            return clean, {**diag, "status": "DEGRADED_SAMPLE_TOO_SMALL"}
        methods = {"lowdin": cls.lowdin_orthogonalize, "gram_schmidt": cls.gram_schmidt_orthogonalize,
                   "pca": cls.pca_orthogonalize}
        if not isinstance(method, str) or method.lower() not in methods or len(set(factor_cols)) != k:
            raise ValueError("INVALID_ORTHOGONALIZATION")
        values = [[row.get(col) for col in factor_cols] for row in clean]
        if any(not finite(v) for row in values for v in row):
            return clean, {**diag, "status": "INCOMPLETE_CROSS_SECTION"}
        raw = np.asarray(values, dtype=float)
        median = np.median(raw, axis=0)
        scale = 3 * 1.4826 * np.median(np.abs(raw - median), axis=0)
        trimmed = np.where(scale > 0, np.clip(raw, median - scale, median + scale), raw)
        try:
            z = cls.standardize_cross_section(trimmed)
            vifs, condition = cls.calculate_vif_and_condition_number(z.T @ z / n)
            scores = methods[method.lower()](z)
        except (ValueError, np.linalg.LinAlgError):
            return clean, {**diag, "status": "UNIDENTIFIED_FACTORS"}
        if weights is None:
            weights = dict.fromkeys(factor_cols, 1 / k)
        if (not isinstance(weights, dict) or set(weights) != set(factor_cols)
                or not all(map(finite, weights.values())) or not any(weights.values())):
            raise ValueError("INVALID_FACTOR_WEIGHTS")
        mix = np.array([weights[c] for c in factor_cols], dtype=float)
        alpha = np.clip(50 + 15 * (scores @ (mix / math.fsum(map(abs, mix)))), 0, 100)
        for i, row in enumerate(clean):
            row.update({f"{col}_ortho": float(scores[i, j]) for j, col in enumerate(factor_cols)})
            row["pure_alpha_score"] = round(float(alpha[i]), 2)
        return clean, {
            **diag, "status": "SUCCESS", "condition_number": condition, "max_vif": max(vifs),
            "is_orthogonalized": True, "method": method.lower(),
        }

    @staticmethod
    def calculate_factor_half_life(series):
        """AR(1) with intercept. A positive stationary coefficient is required."""
        missing = FactorDecayReport("UNKNOWN", 0., 0., 0., "DATA_UNAVAILABLE")
        if len(series) < 5 or not all(map(finite, series)):
            return missing
        x, y = np.asarray(series[:-1], float), np.asarray(series[1:], float)
        x = x - x.mean()
        if x @ x <= 0:
            return missing
        phi = float(x @ (y - y.mean()) / (x @ x))
        if not 0 < phi < 1:
            return missing
        decay = -math.log(phi)
        half_life = math.log(2) / decay
        regime = "FAST_DECAY" if half_life <= 3 else "MEDIUM_DECAY" if half_life <= 15 else "PERSISTENT"
        return FactorDecayReport("", phi, decay, half_life, regime)

    def _market_history(self):
        if paths.FROZEN_DEMO:
            return _demo_history()
        end = last_closed_session()
        if not end or not self.db_path.is_file():
            raise ValueError("MISSING_MARKET_SESSIONS")
        try:
            with db_session(str(self.db_path), readonly=True) as db:
                db.execute("BEGIN")
                days, history, _ = sector_sessions.read_panel(db, end)
        except sqlite3.Error as exc:
            raise ValueError("MISSING_MARKET_SESSIONS") from exc
        if not days or days != sector_sessions.window(end):
            raise ValueError("MISSING_MARKET_SESSIONS")
        return days, history

    def _extract(self, top_n):
        if type(top_n) is not int or not len(self.CORE_FACTORS) < top_n <= 100:
            raise ValueError("INVALID_SAMPLE_SIZE")
        newest, history = self._market_history()
        days = list(reversed(newest))
        index = _prices(history.get("^TWII"), days, require_shares=False)
        if index is None:
            raise ValueError("MISSING_BENCHMARK")
        levels = index[0]
        market = np.diff(levels) / levels[:-1]
        centered = market - market.mean()
        if centered @ centered < 1e-12:
            raise ValueError("BENCHMARK_VARIANCE_ZERO")
        eligible = []
        for code, rows in history.items():
            if not re.fullmatch(r"[1-8][0-9]{3}", code):
                continue
            observed = _prices(rows, days, require_shares=True)
            if observed is None:
                continue
            closes, volumes = observed
            shares = np.array(volumes[1:], float)
            changes = np.diff(closes) / closes[:-1]
            if changes.var() < 1e-12:
                continue
            values = (
                (closes[-1] / closes[-6] - 1) * 100,
                (closes[-6] / closes[0] - 1) * 100,
                changes.std(ddof=1) * math.sqrt(252) * 100,
                centered @ (changes - changes.mean()) / (centered @ centered),
                shares[-5:].mean() / shares[:-5].mean(),
            )
            evidence = {"closes": closes.tolist(), "shares": list(map(int, volumes))}
            eligible.append((shares.mean(), code, values, evidence))
        eligible.sort(key=lambda item: (-item[0], item[1]))
        if len(eligible) <= len(self.CORE_FACTORS):
            raise ValueError("INSUFFICIENT_UNIVERSE")
        selected = eligible[:top_n]
        tickers = [item[1] for item in selected]
        raw = np.array([item[2] for item in selected], dtype=float)
        evidence = {"taiex": levels.tolist(), "equities": {item[1]: item[3] for item in selected}}
        return tickers, raw, days, evidence, len(eligible), len(history) - 1

    def extract_empirical_cross_section(self, top_n=30):
        """One observation per name. No factor time series is implied by these rows."""
        tickers, raw, *_ = self._extract(top_n)
        return tickers, raw, {}

    def run_full_orthogonalization(self, top_n=30):
        tickers, raw, days, evidence, eligible, candidates = self._extract(top_n)
        z = self.standardize_cross_section(raw)
        correlation = z.T @ z / len(z)
        vifs, condition = self.calculate_vif_and_condition_number(correlation)
        factors = list(self.CORE_FACTORS)
        reports = [
            FactorVIFReport(name, value, value >= 5, "PASS" if value < 5 else "MODERATE" if value < 10 else "SEVERE")
            for name, value in zip(factors, vifs, strict=True)
        ]

        def named(matrix):
            return {code: dict(zip(factors, map(float, row), strict=True))
                    for code, row in zip(tickers, matrix, strict=True)}

        return OrthogonalizationResult(
            universe_size=len(z), eligible_count=eligible, candidate_count=candidates, requested_size=top_n,
            tickers=tickers, factor_names=factors, raw_correlation_matrix=correlation.tolist(),
            vif_reports=reports, condition_number=condition, is_system_stable=condition < 25 and max(vifs) < 10,
            raw_values=named(raw), gram_schmidt_scores=named(self.gram_schmidt_orthogonalize(z)),
            lowdin_scores=named(self.lowdin_orthogonalize(z)),
            source="demo_csv" if paths.FROZEN_DEMO else "exchange_reports", dates=days, evidence=evidence,
        )

"""Single-expiry SVI fit to observed OTM quotes, with finite-grid diagnostics."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.optimize import brentq, least_squares

from core.market_beta import finite


@dataclass
class SVISliceParameters:
    a: float
    b: float
    rho: float
    m: float
    sigma: float
    tau: float
    forward: float
    rmse: float = 0.
    # One finite grid cannot certify all strikes or calendar spreads.
    is_arbitrage_free: bool | None = None
    roger_lee_satisfied: bool = False
    butterfly_grid_passed: bool = False
    min_strike: float | None = None
    max_strike: float | None = None
    observations: int = 0
    iv_rmse_pp: float | None = None


class SVIVolatilitySurface:
    """Fit total variance w(k), where k = log(K/F), independently for each maturity."""

    def __init__(self):
        self.slices: dict[str, SVISliceParameters] = {}

    @staticmethod
    def raw_svi_total_variance(k, a, b, rho, m, sigma):
        x = k - m
        hyp = np.hypot(x, sigma) if isinstance(x, np.ndarray) else math.hypot(x, sigma)
        return a + b * (rho * x + hyp)

    @classmethod
    def implied_volatility(cls, strike, forward, tau, params):
        if not all(finite(x) and x > 0 for x in (strike, forward, tau)):
            raise ValueError("INVALID_SVI_INPUTS")
        if forward != params.forward or tau != params.tau:
            raise ValueError("SVI_SLICE_MISMATCH")
        variance = cls.raw_svi_total_variance(
            math.log(strike / forward), params.a, params.b, params.rho, params.m, params.sigma,
        )
        if not finite(variance) or variance <= 0:
            raise ValueError("INVALID_SVI_VARIANCE")
        return math.sqrt(variance / tau)

    @staticmethod
    def verify_roger_lee_boundary(params):
        if (not all(finite(x) for x in (params.a, params.b, params.rho, params.sigma, params.m,
                                        params.tau, params.forward)) or
                params.tau <= 0 or params.forward <= 0 or params.sigma <= 0 or params.b < 0 or abs(params.rho) >= 1):
            return False
        return bool(params.b * (1. + abs(params.rho)) < 2.)

    @classmethod
    def verify_butterfly_arbitrage(cls, params, k_grid=None):
        """Check the Gatheral density condition locally and in the wings on a finite grid."""
        if not cls.verify_roger_lee_boundary(params):
            return False
        a, b, rho, m, sigma = params.a, params.b, params.rho, params.m, params.sigma
        if a + b * sigma * math.sqrt(1 - rho * rho) <= 0:
            return False
        if k_grid is None:
            k = np.r_[np.linspace(-2., 2., 801), m + sigma * np.linspace(-10., 10., 501)]
        else:
            k = np.asarray(k_grid, dtype=float)
        if k.ndim != 1 or not len(k) or not np.all(np.isfinite(k)):
            return False
        x = k - m
        d = np.hypot(x, sigma)
        w = a + b * (rho * x + d)
        if np.any(w <= 0) or not np.all(np.isfinite(w)):
            return False
        first = b * (rho + x / d)
        second = b * sigma**2 / d**3
        density = (1 - k * first / (2 * w))**2 - .25 * first**2 * (1 / w + .25) + .5 * second
        return bool(np.all(np.isfinite(density)) and np.min(density) >= -1e-10)

    def calibrate_slice(self, expiry_code, forward, tau, strikes, market_ivs):
        """Fit the linear SVI terms for each center and scale, then refine locally."""
        if not isinstance(expiry_code, str) or not expiry_code.strip():
            raise ValueError("INVALID_EXPIRY_CODE")
        self.slices.pop(expiry_code, None)
        if (not finite(forward) or forward <= 0 or not finite(tau) or tau <= 0 or
                len(strikes) < 5 or len(strikes) != len(market_ivs) or
                any(not finite(v) or v <= 0 for row in (strikes, market_ivs) for v in row) or
                any(a >= b for a, b in zip(strikes, strikes[1:])) or
                not strikes[0] < forward < strikes[-1]):
            raise ValueError("INVALID_SVI_SAMPLE")
        ks = np.log(np.asarray(strikes, dtype=float) / forward)
        ivs = np.asarray(market_ivs, dtype=float)
        with np.errstate(over="ignore", invalid="ignore"):
            market = ivs**2 * tau
        if not np.all(np.isfinite(market)) or np.any(market <= 0):
            raise ValueError("INVALID_SVI_VARIANCE")
        width, scale = float(np.ptp(ks)), float(np.mean(market))
        if not finite(width) or width <= 0 or not finite(scale):
            raise ValueError("INVALID_SVI_SAMPLE")
        best = None

        def consider(a, b, rho, m, sigma):
            nonlocal best
            if b < 0 or sigma <= 0 or abs(rho) >= 1 or a + b * sigma * math.sqrt(1 - rho**2) <= 0:
                return
            fitted = self.raw_svi_total_variance(ks, a, b, rho, m, sigma)
            rmse = float(np.sqrt(np.mean((fitted - market)**2)))
            if not finite(rmse) or (best and rmse >= best.rmse):
                return
            p = SVISliceParameters(*map(float, (a, b, rho, m, sigma)), tau, forward, rmse)
            if not self.verify_butterfly_arbitrage(p):
                return
            p.roger_lee_satisfied = p.butterfly_grid_passed = True
            p.min_strike, p.max_strike = float(strikes[0]), float(strikes[-1])
            p.observations = len(ks)
            p.iv_rmse_pp = float(100 * np.sqrt(np.mean((np.sqrt(fitted / tau) - ivs)**2)))
            best = p

        if float(np.ptp(market)) <= scale * 1e-12:
            # Constant observed variance is exactly representable by the b=0 submodel.
            consider(scale, 0., 0., 0., width)
        else:
            for center in np.linspace(ks[0] - .25 * width, ks[-1] + .25 * width, 25):
                x = ks - center
                for spread in np.geomspace(.015 * width, 2 * width, 17):
                    basis = np.column_stack([np.ones_like(ks), x, np.hypot(x, spread)])
                    try:
                        (a, d, b), _, rank, _ = np.linalg.lstsq(basis, market, rcond=None)
                    except np.linalg.LinAlgError:
                        continue
                    if rank == 3 and b > abs(d):
                        consider(a, b, d / b, center, spread)
        if best is None:
            raise ValueError("SVI_NO_VALID_FIT")
        if best.b > 0:
            def residual(p):
                return (self.raw_svi_total_variance(ks, *p) - market) / scale

            start = (best.a, best.b, best.rho, best.m, best.sigma)
            refined = least_squares(
                residual, start, x_scale="jac", max_nfev=200,
                bounds=([-np.inf, 0., -1., ks[0] - width, width * .001],
                        [np.inf, 2., 1., ks[-1] + width, width * 5]),
            )
            if refined.success:
                consider(*refined.x)
        self.slices[expiry_code] = best
        return best

    @classmethod
    def _delta_strike(cls, p, rate, call):
        """Solve for absolute Black-76 forward delta of 0.25 within the fitted strike range."""
        lo, hi = (p.forward, p.max_strike) if call else (p.min_strike, p.forward)
        discount = math.exp(-rate * p.tau)

        def residual(k):
            std = cls.implied_volatility(k, p.forward, p.tau, p) * math.sqrt(p.tau)
            d1 = math.log(p.forward / k) / std + std / 2
            return .5 * discount * math.erfc((-1 if call else 1) * d1 / math.sqrt(2)) - .25

        if residual(lo) * residual(hi) > 0:
            return None
        return float(brentq(residual, lo, hi))

    def get_smile_curve(self, expiry_code, num_points=25, *, rate=.016):
        if expiry_code not in self.slices:
            return {"status": "DATA_UNAVAILABLE", "reason": "UNCALIBRATED_SLICE"}
        if type(num_points) is not int or not 2 <= num_points <= 1001 or not finite(rate) or abs(rate) > 1:
            raise ValueError("INVALID_SMILE_REQUEST")
        p = self.slices[expiry_code]
        grid = np.linspace(p.min_strike, p.max_strike, num_points)
        def iv(k):
            return self.implied_volatility(float(k), p.forward, p.tau, p)

        call = self._delta_strike(p, rate, True)
        put = self._delta_strike(p, rate, False)
        skew = (iv(put) - iv(call)) * 100 if put and call else None
        return {
            "status": "success", "expiry": expiry_code, "forward_price": p.forward, "tau_years": p.tau,
            "atm_vol_pct": 100 * iv(p.forward), "skew_25d_pct": skew,
            "put_25d_strike": put, "call_25d_strike": call,
            "parameters": {"a": p.a, "b": p.b, "rho": p.rho, "m": p.m, "sigma": p.sigma},
            "rmse": p.rmse, "iv_rmse_pp": p.iv_rmse_pp, "observations": p.observations,
            "is_arbitrage_free": p.is_arbitrage_free, "roger_lee_satisfied": p.roger_lee_satisfied,
            "butterfly_grid_passed": p.butterfly_grid_passed, "check_scope": "SINGLE_EXPIRY_GRID_AND_WINGS",
            "smile_points": [{"strike": float(k), "moneyness": float(k / p.forward), "implied_vol_pct": 100 * iv(k)}
                             for k in grid],
        }

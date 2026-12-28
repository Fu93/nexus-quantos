"""Historical risk attribution on common Taiwan closes.

The market is always fitted first. In the optional three-factor fit the
incremental explained variance of the two ETF spreads is averaged over
the two possible entry orders. Residuals can contain shared risk.
"""
from __future__ import annotations

import math
from statistics import covariance, stdev

import numpy as np

from core import paths
from core.decision_policy import last_closed_session
from core.market_beta import finite, fit_returns
from core.portfolio_history import InsufficientCoverage
from core.risk_inputs import INDEX, panel, weights as parse_weights
from core.stock_history import resolve_codes


DEFAULT = ("2330", "2317", "2454", "2382", "2603")
PROXIES = ("0050", "0051", "0052")
SCALE = math.sqrt(252)
FACTORS = (INDEX, "0051-0050", "0052-0050")


def unavailable(reason, *, codes=(), days=None, model=None):
    return {
        "status": "DATA_UNAVAILABLE", "available": False, "reason": reason, "frozen": paths.FROZEN_DEMO,
        "symbols": list(codes), "model": model, "sessions": days, "risk_decomposition": None,
    }


def _allocation(symbols, weights):
    if symbols is None:
        symbols = list(DEFAULT)
    if (not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= 24
            or not all(isinstance(code, str) and len(code) <= 15 for code in symbols)):
        raise ValueError("INVALID_PORTFOLIO")
    cleaned = [code.strip().upper() for code in symbols]
    if any("," in s for s in cleaned):
        raise ValueError("INVALID_PORTFOLIO")
    codes = list(resolve_codes(",".join(cleaned)))
    if weights is None:
        return {code: 1 / len(codes) for code in codes}
    if (not isinstance(weights, (list, tuple)) or len(weights) != len(codes)
            or any(not finite(w) or not 0 < w <= 1 for w in weights)
            or math.fsum(weights) > 1):
        raise ValueError("INVALID_PORTFOLIO_WEIGHTS")
    return dict(zip(codes, map(float, weights), strict=True))


def _regress(y, features):
    """Regress with an intercept. Reject any unidentified factor, even in the smaller fits."""
    x = np.column_stack(features)
    centered = x - x.mean(axis=0)
    target = y - y.mean()
    coefficients, _, rank, singular = np.linalg.lstsq(centered, target, rcond=None)
    if (rank != len(features) or singular[-1] <= singular[0] * 1e-8
            or np.min(np.var(x, axis=0, ddof=1)) < 1e-12):
        raise ValueError("UNIDENTIFIED_FACTORS")
    fitted = centered @ coefficients
    residual = target - fitted
    intercept = float(y.mean() - x.mean(axis=0) @ coefficients)
    explained = float(fitted @ fitted / (target @ target))
    if not math.isfinite(explained) or not -1e-9 <= explained <= 1. + 1e-9:
        raise ValueError("UNIDENTIFIED_FACTORS")
    return min(1., max(0., explained)), coefficients, intercept, residual


def _attribute(prices, allocation, days, model):
    dates, returns = prices.dates, prices.returns
    if (len(dates) != days + 1
            or any(len(v) != days or any(not finite(r) or r <= -1 for r in v) for v in returns.values())):
        raise ValueError("INCOMPLETE_PANEL")
    market = returns[INDEX]
    portfolio = [math.fsum(w * returns[k][i] for k, w in allocation.items()) for i in range(days)]
    fit = fit_returns(portfolio, market, minimum=20, require_variance=True)
    y = np.asarray(portfolio, dtype=float)
    series = [np.asarray(market, dtype=float)]
    shares = [fit.r_squared]
    if model == "spreads":
        series.extend(np.subtract(returns[k], returns["0050"]) for k in PROXIES[1:])
    explained, coefficients, intercept, residuals = _regress(y, series)
    if model == "spreads":
        mid = _regress(y, series[:2])[0]
        tech = _regress(y, [series[0], series[2]])[0]
        shares.extend(((mid - shares[0] + explained - tech) / 2, (tech - shares[0] + explained - mid) / 2))
    if min(shares) < -1e-9 or not math.isclose(sum(shares), explained, abs_tol=1e-9):
        raise ValueError("UNIDENTIFIED_FACTORS")
    daily = stdev(portfolio)
    annual_pct = daily * SCALE * 100
    factors = []
    for name, values, beta, share in zip(FACTORS[:len(series)], series, coefficients, shares, strict=True):
        factors.append({
            "name": name, "beta": float(beta), "variance_share_pct": 100 * max(0., share),
            "daily_marginal_volatility": covariance(values.tolist(), portfolio) / daily,
        })
    holdings = []
    for code, weight in allocation.items():
        asset = returns[code]
        beta = fit_returns(asset, market, minimum=20, require_variance=True).beta
        share = weight * covariance(asset, portfolio) / daily**2
        holdings.append({
            "code": code, "weight": weight, "close_twd": prices.instruments[code]["close_twd"],
            "annual_volatility_pct": stdev(asset) * SCALE * 100, "market_beta": beta,
            "variance_share_pct": 100 * share, "risk_contribution_pp": annual_pct * share,
        })
    if not math.isclose(math.fsum(h["risk_contribution_pp"] for h in holdings), annual_pct, abs_tol=1e-8):
        raise ValueError("UNRECONCILED_VARIANCE")
    observations = []
    for i, day in enumerate(dates[1:]):
        observations.append({
            "start": dates[i], "end": day, "portfolio_pct": 100 * portfolio[i],
            "moves_pct": [100 * float(v[i]) for v in series],
            "fitted_pct": 100 * (portfolio[i] - float(residuals[i])),
            "residual_pct": 100 * float(residuals[i]),
            "asset_pct": [100 * returns[code][i] for code in allocation],
        })
    return {
        "status": "success", "available": True, "symbols": list(allocation),
        "weights": list(allocation.values()), "cash_weight": max(0., 1. - math.fsum(allocation.values())),
        "source": "demo_csv" if paths.FROZEN_DEMO else prices.source,
        "basis": "PRICE_RETURNS_FIXED_DAILY_WEIGHTS_ZERO_CASH_RETURN_BEFORE_COSTS",
        "model": model, "factors_count": len(factors), "sessions": days,
        "start": dates[0], "end": dates[-1], "last_observations": prices.latest,
        "holdings": holdings, "factors": factors, "observations": observations,
        "risk_decomposition": {
            "total_volatility_pct": annual_pct, "daily_volatility_pct": daily * 100,
            "factor_risk_variance": explained * daily**2, "residual_variance": (1. - explained) * daily**2,
            "factor_risk_pct": explained * 100, "residual_risk_pct": 100 * (1. - explained),
            "market_beta": fit.beta, "market_r_squared": fit.r_squared,
            "daily_intercept_pct": 100 * intercept, "annualization_sessions": 252,
            "active_risk_pct": SCALE * 100 * stdev([p - m for p, m in zip(portfolio, market, strict=True)]),
            "portfolio_factor_exposures": {f["name"]: f["beta"] for f in factors},
            "factor_marginal_risk_contributions": {f["name"]: f["daily_marginal_volatility"] for f in factors},
            "factor_percentage_risk_contributions": {f["name"]: f["variance_share_pct"] for f in factors},
        },
    }


def evaluate(symbols=None, weights=None, *, days=60, model="market"):
    """Fit historical returns. A missing or mismatched holding vetoes the entire basket."""
    if type(days) is not int or days not in (20, 60, 120):
        return unavailable("INVALID_WINDOW")
    if model not in ("market", "spreads"):
        return unavailable("INVALID_MODEL")
    try:
        allocation = _allocation(symbols, weights)
    except ValueError as exc:
        return unavailable("INVALID_WEIGHTS" if str(exc) == "INVALID_PORTFOLIO_WEIGHTS" else "INVALID_PORTFOLIO")
    requested = list(allocation)
    if model == "spreads":
        if any(c in allocation for c in PROXIES):
            return unavailable("PROXY_IN_PORTFOLIO", codes=allocation, days=days, model=model)
        requested.extend(PROXIES)
    detail = {}
    try:
        # The frozen workspace already contains its one split correction.
        # A normal workspace must cover the latest closed session.
        session = None if paths.FROZEN_DEMO else last_closed_session()
        if not paths.FROZEN_DEMO and not session:
            raise ValueError("NO_CLOSED_SESSION")
        prices = panel(requested, source="local", days=days, as_of=session,
                       prices_dir=paths.PRICE_CACHE_DIR if paths.FROZEN_DEMO else None)
        if session and prices.dates[-1] != session:
            raise ValueError("INCOMPLETE_PANEL")
        return _attribute(prices, allocation, days, model)
    except InsufficientCoverage as exc:
        reason = "INSUFFICIENT_HISTORY"
        detail = {"common_closes": exc.common, "needed_closes": exc.needed,
                  "affected": [code for code, count in exc.counts.items() if count < exc.needed]}
    except (ValueError, OSError, TypeError, KeyError, OverflowError, np.linalg.LinAlgError) as exc:
        reason, _, message = str(exc).partition(":")
        if reason == "MISSING_PRICE_HISTORY" or reason.startswith("MISSING_CLOSE_ON_"):
            # Return identifiers from the validated request, never raw paths or error text.
            reported = [v.strip().removesuffix(".csv") for v in message.split(",")]
            detail["affected"] = [key for key in [*requested, INDEX] if key in reported]
            if reason.startswith("MISSING_CLOSE_ON_"):
                reason = "INCOMPLETE_PANEL"
        if reason not in {
            "NO_CLOSED_SESSION", "INCOMPLETE_PANEL", "ASSET_VARIANCE_ZERO", "BENCHMARK_VARIANCE_ZERO",
            "UNIDENTIFIED_FACTORS", "UNRECONCILED_VARIANCE", "PRICE_HISTORY_GAP", "MISSING_PRICE_HISTORY",
        }:
            reason = "INCOMPLETE_PANEL"
    return {**unavailable(reason, codes=allocation, days=days, model=model), **detail}


def from_instructions(symbols, *, days=60, model="market"):
    if symbols is None:
        return evaluate(days=days, model=model)
    if not isinstance(symbols, str) or len(symbols) > 640:
        return unavailable("INVALID_PORTFOLIO")
    if ":" not in symbols:
        return evaluate(symbols.split(","), days=days, model=model)
    try:
        allocation = parse_weights(symbols)
    except ValueError:
        return unavailable("INVALID_WEIGHTS")
    return evaluate(list(allocation), list(allocation.values()), days=days, model=model)

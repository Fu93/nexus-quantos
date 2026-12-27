# -*- coding: utf-8 -*-
"""
core/options_greeks_engine.py
================================================================================
European Black-76 Analytical Pricing & Full Greeks Matrix Engine.
================================================================================
Computes:
1. First-Order Greeks: Delta, Gamma, Vega, Theta, Rho
2. Higher-Order Volatility Greeks:
   - Vanna (Cross-derivative: dDelta/dVol = dVega/dSpot)
   - Volga / Vomma (Convexity of Vega w.r.t Volatility: d2Vega/dVol2)
3. Ex-Dividend Forward Index Stripping for TAIFEX Index Options (TXO)

100% Zero-Emoji Compliance.
"""

import math
from core.market_beta import finite
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass


def _std_norm_cdf(x: float) -> float:
    return .5 * math.erfc(-x / math.sqrt(2.))


def _std_norm_pdf(x: float) -> float:
    return (1.0 / math.sqrt(2.0 * math.pi)) * math.exp(-0.5 * x * x)


@dataclass
class OptionGreeksResult:
    strike: float
    forward: float
    tau: float
    volatility: float
    call_price: float
    put_price: float
    call_delta: float
    put_delta: float
    gamma: float
    vega: float          # Per 1% vol change
    call_theta: float    # Per 1 calendar day decay
    put_theta: float     # Per 1 calendar day decay
    rho: float           # Call rho, per 1% rate change. F-space (forward held fixed),
                         # consistent with call_delta/put_delta being dV/dF not dV/dS.
                         # A negative value here is therefore CORRECT, not a sign bug.
    vanna: float         # dDelta / dVol
    volga: float         # dVega / dVol (Vomma)
    call_charm: float = 0.0  # dDelta / dt per calendar day
    put_charm: float = 0.0   # dDelta_P / dt per calendar day
    smile_delta: float = 0.0 # Smile-consistent Delta (if dwdk provided)
    put_rho: float = 0.0  # Put rho, per 1% rate change (opposite sign convention to rho)


class OptionsGreeksEngine:
    """
    Institutional Black-76 Analytical Pricing and Greeks Matrix Engine.
    """

    @staticmethod
    def construct_forward(
        spot: float,
        tau: float,
        rate: float = 0.016,
        dividend_yield: float = 0.028,
        discrete_dividends_pv: float = 0.0
    ) -> float:
        """
        Constructs Forward Index price accounting for Taiwan cash dividend season:
        F = (S0 - PV(Div)) * exp((r - q) * tau)
        """
        if (not all(finite(x) for x in (spot, tau, rate, dividend_yield, discrete_dividends_pv)) or
                tau <= 0 or not 0 <= discrete_dividends_pv < spot):
            raise ValueError("INVALID_FORWARD_INPUT")
        adjusted_spot = spot - discrete_dividends_pv
        return round(adjusted_spot * math.exp((rate - dividend_yield) * tau), 2)

    @staticmethod
    def extract_forward_from_parity(
        strike: float,
        call_price: float,
        put_price: float,
        tau: float,
        rate: float = 0.016
    ) -> float:
        """
        Extracts implied synthetic forward from Put-Call Parity:
        F = K + exp(r * tau) * (C - P)
        """
        if (not all(finite(x) for x in (strike, call_price, put_price, tau, rate)) or
                min(strike, call_price, put_price, tau) <= 0):
            raise ValueError("INVALID_PARITY_INPUT")
        forward = strike + math.exp(rate * tau) * (call_price - put_price)
        if not finite(forward) or forward <= 0:
            raise ValueError("INVALID_PARITY_FORWARD")
        return forward

    @staticmethod
    def calculate_greeks(
        forward: float,
        strike: float,
        tau: float,
        volatility: float,
        rate: float = 0.016,
        dwdk: Optional[float] = None
    ) -> OptionGreeksResult:
        """
        Closed-form analytical Black-76 Greeks including Vanna, Volga, Charm, and smile-consistent Delta.
        """
        if (not all(finite(x) for x in (forward, strike, tau, volatility, rate)) or
                min(forward, strike, tau, volatility) <= 0 or abs(rate * tau) > 100 or
                (dwdk is not None and not finite(dwdk))):
            raise ValueError("INVALID_GREEKS_INPUT")
        f, k, t, v, r = map(float, (forward, strike, tau, volatility, rate))

        sqrt_t = math.sqrt(t)
        d1 = (math.log(f / k) + 0.5 * v * v * t) / (v * sqrt_t)
        d2 = d1 - v * sqrt_t

        df = math.exp(-r * t)
        pdf_d1 = _std_norm_pdf(d1)
        cdf_d1 = _std_norm_cdf(d1)
        cdf_d2 = _std_norm_cdf(d2)
        cdf_neg_d1 = _std_norm_cdf(-d1)
        cdf_neg_d2 = _std_norm_cdf(-d2)

        # 1. Option Prices (Black-76)
        call_px = df * (f * cdf_d1 - k * cdf_d2)
        put_px = df * (k * cdf_neg_d2 - f * cdf_neg_d1)

        # 2. First-Order Greeks
        call_delta = df * cdf_d1
        put_delta = -df * cdf_neg_d1

        gamma = (df * pdf_d1) / (f * v * sqrt_t)
        vega_total = df * f * sqrt_t * pdf_d1
        vega_1pct = vega_total / 100.0  # Normalized to 1% vol shift

        # Theta per calendar day (/ 365)
        # For Black-76 on forward contracts: dC/dt_calendar = (- (df * F * pdf(d1) * v) / (2 * sqrt(tau)) + r * Price) / 365.0
        call_theta = (- (df * f * pdf_d1 * v) / (2.0 * sqrt_t) + r * call_px) / 365.0
        put_theta = (- (df * f * pdf_d1 * v) / (2.0 * sqrt_t) + r * put_px) / 365.0

        # Rho per 1% interest rate (/ 100)
        call_rho = (-t * call_px) / 100.0
        put_rho = (-t * put_px) / 100.0

        # 3. Higher-Order Volatility Greeks
        # Vanna = dDelta / dVol = -df * pdf(d1) * (d2 / vol)
        vanna = -df * pdf_d1 * (d2 / v)

        # Volga / Vomma = dVega / dVol = Vega_total * (d1 * d2 / vol)
        volga = vega_total * (d1 * d2 / v) / 100.0  # Normalized

        # Charm = dDelta / dt per calendar day (/ 365)
        call_charm_annual = r * df * cdf_d1 + df * pdf_d1 * (d2 / (2.0 * t))
        put_charm_annual = -r * df * cdf_neg_d1 + df * pdf_d1 * (d2 / (2.0 * t))
        call_charm = call_charm_annual / 365.0
        put_charm = put_charm_annual / 365.0

        # Smile-Consistent Delta: Delta_smile = Delta_BS - [Vega_total / (2 * vol * tau * F)] * (dw / dk)
        if dwdk is not None:
            smile_adj = (vega_total / (2.0 * v * t * f)) * dwdk
            smile_delta = call_delta - smile_adj
        else:
            smile_delta = call_delta

        return OptionGreeksResult(
            strike=k,
            forward=f,
            tau=t,
            volatility=v,
            call_price=round(max(0.0, call_px), 2),
            put_price=round(max(0.0, put_px), 2),
            call_delta=round(call_delta, 4),
            put_delta=round(put_delta, 4),
            gamma=round(gamma, 6),
            vega=round(vega_1pct, 2),
            call_theta=round(call_theta, 2),
            put_theta=round(put_theta, 2),
            rho=round(call_rho, 2),
            put_rho=round(put_rho, 2),
            vanna=round(vanna, 4),
            volga=round(volga, 4),
            call_charm=round(call_charm, 6),
            put_charm=round(put_charm, 6),
            smile_delta=round(smile_delta, 4)
        )

    @classmethod
    def calculate_chain_greeks(
        cls,
        forward: float,
        tau: float,
        strikes: List[float],
        volatilities: List[float],
        rate: float = 0.016,
        dwdk_list: Optional[List[float]] = None
    ) -> List[OptionGreeksResult]:
        """Calculates Greeks matrix across a full strike chain."""
        results = []
        if (not len(strikes) or len(volatilities) != len(strikes)
                or (dwdk_list is not None and len(dwdk_list) != len(strikes))):
            raise ValueError("MISALIGNED_GREEKS_INPUTS")
        dwdk_vals = dwdk_list if dwdk_list is not None else [None] * len(strikes)
        for k, v, dw in zip(strikes, volatilities, dwdk_vals, strict=True):
            g = cls.calculate_greeks(
                forward=forward,
                strike=k,
                tau=tau,
                volatility=v,
                rate=rate,
                dwdk=dw
            )
            results.append(g)
        return results

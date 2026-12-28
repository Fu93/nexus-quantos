# -*- coding: utf-8 -*-
"""
api.services.terminal_derivatives_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Terminal 衍生品分析業務邏輯層。
封裝 SVI (Stochastic Volatility Inspired) 波動率曲面校準、高階希臘字母矩陣
以及 同日橫截面因子正交化 (Factor Orthogonalization)。
"""

import math
from dataclasses import asdict
from typing import Optional, Dict, Any

from core.derivatives_engine import DerivativesEngine, observed_iv_rows
from core.option_chain import RATE, OptionDataError, load_chain
from core.svi_volatility_surface import SVIVolatilitySurface
from core.options_greeks_engine import OptionsGreeksEngine
from core.factor_orthogonalization import FactorOrthogonalizationEngine


class TerminalDerivativesService:
    """提供 TXO 台指選擇權 SVI 波動率曲面與因子正交化服務"""

    @classmethod
    def get_svi_surface(
        cls, spot_price: Optional[float] = None, days_to_expiry: Optional[int] = None, num_strikes: int = 31,
        *, expiry=None, as_of_date=None, forward=None, tau=None, rate=RATE,
    ) -> Dict[str, Any]:
        """Calibrate the display, Greek ladder and diagnostics against one dated chain."""
        engine = DerivativesEngine()
        chain = load_chain(
            engine.db_path, as_of=as_of_date, expiry=expiry, days=days_to_expiry,
            spot=spot_price, forward=forward, tau=tau, rate=rate,
        )
        quotes = observed_iv_rows(chain, num_strikes)
        strikes = [q["strike"] for q in quotes]
        ivs = [q["iv"] for q in quotes]
        fwd, years = chain.forward, chain.tau
        model = SVIVolatilitySurface()
        try:
            params = model.calibrate_slice(chain.code, fwd, years, strikes, ivs)
            smile = model.get_smile_curve(chain.code, num_points=25, rate=rate)
            greeks = []
            for quote in quotes:
                k = quote["strike"]
                x = math.log(k / fwd) - params.m
                derivative = params.b * (params.rho + x / math.hypot(x, params.sigma))
                g = OptionsGreeksEngine.calculate_greeks(
                    fwd, k, years, model.implied_volatility(k, fwd, years, params),
                    rate=rate, dwdk=derivative,
                )
                greeks.append({**asdict(g), "observed_iv": quote["iv"], "side": quote["side"]})
        except (ArithmeticError, ValueError) as exc:
            raise OptionDataError("SVI_FIT_UNAVAILABLE") from exc
        return {
            "status": "success", **chain.metadata(), "as_of_time": chain.day,
            "spot_price": chain.spot, "observed_ivs": quotes, "svi_parameters": asdict(params),
            "smile_curve": smile, "greeks_matrix": greeks, "delta_basis": "DISCOUNTED_FORWARD",
        }

    @classmethod
    def run_factor_orthogonalization(cls, top_n: int = 25) -> Dict[str, Any]:
        """以 21 個收盤日的同一批個股檢查因子重疊。"""
        from numpy.linalg import LinAlgError
        try:
            result = FactorOrthogonalizationEngine().run_full_orthogonalization(top_n=top_n)
        except (OSError, ValueError, LinAlgError, OverflowError) as exc:
            reason = str(exc)
            if reason not in {
                "INVALID_SAMPLE_SIZE", "MISSING_MARKET_SESSIONS", "INSUFFICIENT_UNIVERSE", "MISSING_BENCHMARK",
                "BENCHMARK_VARIANCE_ZERO", "INVALID_CORRELATION", "CONSTANT_EXPOSURE", "SINGULAR_FACTORS",
                "INVALID_VIF",
            }:
                reason = "INCOMPLETE_CROSS_SECTION"
            return {"status": "DATA_UNAVAILABLE", "reason": reason, "available": False, "data": None}
        return {"status": "success", "available": True, "data": result.to_dict()}

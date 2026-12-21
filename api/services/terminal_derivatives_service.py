# -*- coding: utf-8 -*-
"""
api.services.terminal_derivatives_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Terminal 衍生品分析業務邏輯層。
封裝 SVI (Stochastic Volatility Inspired) 波動率曲面校準、高階希臘字母矩陣
以及 Fama-MacBeth 因子正交化 (Factor Orthogonalization)。
"""

import math
import time
from dataclasses import asdict
from typing import Optional, Dict, Any, List

from core.derivatives_engine import DerivativesEngine
from core.svi_volatility_surface import SVIVolatilitySurface
from core.options_greeks_engine import OptionsGreeksEngine
from core.factor_orthogonalization import FactorOrthogonalizationEngine


class TerminalDerivativesService:
    """提供 TXO 台指選擇權 SVI 波動率曲面與因子正交化服務"""

    @classmethod
    def get_svi_surface(
        cls,
        spot_price: Optional[float] = None,
        days_to_expiry: int = 14,
        num_strikes: int = 15
    ) -> Dict[str, Any]:
        """Gatheral SVI 波動率曲面校準與高階希臘字母 (Vanna, Volga, Charm, Smile Delta) 矩陣"""
        engine = DerivativesEngine()
        spot = spot_price if spot_price and spot_price > 1000.0 else engine.get_latest_index_price()
        macro_info = engine.get_latest_taifex_macro()

        tau = max(1.0, float(days_to_expiry)) / 365.0
        forward = OptionsGreeksEngine.construct_forward(spot, tau)
        expiry_code = f"TXO_{days_to_expiry}D"

        # 實證 TAIFEX 選擇權報價 IV 切片
        strikes, market_ivs = engine.get_empirical_options_iv_slice(
            forward=forward,
            tau=tau,
            num_strikes=num_strikes
        )

        svi_model = SVIVolatilitySurface()
        params = svi_model.calibrate_slice(
            expiry_code=expiry_code,
            forward=forward,
            tau=tau,
            strikes=strikes,
            market_ivs=market_ivs
        )

        smile_data = svi_model.get_smile_curve(expiry_code, num_points=25)

        # 計算高階希臘字母矩陣
        greeks_chain = []
        for k in strikes:
            k_moneyness = math.log(k / forward)
            w = SVIVolatilitySurface.raw_svi_total_variance(
                k_moneyness, params.a, params.b, params.rho, params.m, params.sigma
            )
            vol = round(math.sqrt(max(1e-4, w) / tau), 4)

            # SVI 一階偏導 w'(k)
            dis = k_moneyness - params.m
            hyp = math.sqrt(dis * dis + params.sigma * params.sigma)
            dwdk = params.b * (params.rho + dis / hyp)

            g = OptionsGreeksEngine.calculate_greeks(
                forward=forward,
                strike=k,
                tau=tau,
                volatility=vol,
                dwdk=dwdk
            )
            greeks_chain.append(asdict(g))

        return {
            "status": "success",
            "as_of_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "spot_price": spot,
            "forward_price": forward,
            "days_to_expiry": days_to_expiry,
            "tau_years": round(tau, 4),
            "macro_pc_ratio": macro_info.get("pc_ratio", 100.0),
            "macro_bias": macro_info.get("macro_bias", "NEUTRAL"),
            "svi_parameters": {
                "a": params.a,
                "b": params.b,
                "rho": params.rho,
                "m": params.m,
                "sigma": params.sigma,
                "rmse": params.rmse,
                "is_arbitrage_free": params.is_arbitrage_free,
                "roger_lee_satisfied": params.roger_lee_satisfied
            },
            "smile_curve": smile_data,
            "greeks_matrix": greeks_chain
        }

    @classmethod
    def run_factor_orthogonalization(cls, top_n: int = 25) -> Dict[str, Any]:
        """台股動態因子正交化 (Gram-Schmidt & Lowdin)、VIF 共線性檢驗與半衰期衰減"""
        engine = FactorOrthogonalizationEngine()
        result = engine.run_full_orthogonalization(top_n=top_n)
        return {
            "status": "success",
            "data": result.to_dict()
        }

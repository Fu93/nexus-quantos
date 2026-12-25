# -*- coding: utf-8 -*-
"""
api/services/terminal_risk_service.py
================================================================================
T-Terminal 風險中樞、Barra 多因子模型與防過擬合檢定服務 (Terminal Risk Service)
================================================================================
職責：
- Barra 風格多因子風險模型分解 (Ledoit-Wolf 協方差收縮、組合因子風險)
- Brinson-Fachler 投資組合主動風險與績效歸因矩陣 (Portfolio Attribution)
- 機構級投資組合風險指標中樞 (Parametric & Historical VaR, CVaR, 最大回撤)
- 動態 Beta 中性避險方案精算 (TXF / MTX 整數規劃與保證金需求)
- Marcos Lopez de Prado 偏態調整之多重試錯防過擬合檢定 (Deflated Sharpe Ratio)
- Bailey & Lopez de Prado 因子特化 DSR 檢定
"""
import math
import time
import logging
from typing import Optional, List, Dict, Any
import numpy as np

from core.model_cache import ModelCacheRegistry, generate_cache_key
from core.data_provider import DataProvider

logger = logging.getLogger("twquant.api.terminal.risk")


class TerminalRiskService:
    @staticmethod
    def evaluate_barra_decomposition(symbols: Optional[str] = None) -> Dict[str, Any]:
        """執行 Barra 風格多因子模型分解，計算 Ledoit-Wolf 協方差收縮與組合因子風險"""
        cache = ModelCacheRegistry.get().get_or_create("barra_decomposition", ttl_seconds=300.0, maxsize=64)
        cache_key = generate_cache_key("barra", symbols=symbols or "DEFAULT")
        hit, cached_val = cache.get(cache_key)
        if hit:
            return cached_val

        from core.barra_risk_model import BarraRiskModel
        t0 = time.perf_counter()
        sym_list = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
        model = BarraRiskModel()
        res = model.evaluate_live_portfolio_risk(symbols=sym_list)
        cost_ms = (time.perf_counter() - t0) * 1000.0
        cache.set(cache_key, res, cost_ms=cost_ms)
        return res

    @staticmethod
    def run_dsr_test(
        observed_sharpe: float,
        n_periods: int,
        n_trials: int,
        var_trials: float,
        skewness: float = 0.0,
        kurtosis: float = 3.0,
        benchmark_sr: Optional[float] = None
    ) -> Dict[str, Any]:
        """執行 Marcos Lopez de Prado 偏態調整之多重試錯防過擬合檢定 (Deflated Sharpe Ratio)

        var_trials (V) 是檢定輸入而非可選裝飾: 缺席時本函式拒絕計算，
        不再讓 HTTP 層以 DEFAULT_TRIAL_VARIANCE 代打。
        """
        if var_trials is None or not math.isfinite(float(var_trials)) or float(var_trials) <= 0:
            raise ValueError(f"MISSING_TRIAL_VARIANCE: var_trials 必須為有限正數，收到 {var_trials!r}")
        from core.anti_overfitting import DeflatedSharpeRatio
        res = DeflatedSharpeRatio.test_dsr(
            observed_sharpe=observed_sharpe,
            n_periods=n_periods,
            n_trials=n_trials,
            skewness=skewness,
            kurtosis=kurtosis,
            benchmark_sr=benchmark_sr,
            variance_sr=float(var_trials)
        )
        res["trial_variance"] = float(var_trials)
        res["trial_variance_source"] = "caller"
        return res

    @staticmethod
    def run_factors_dsr_test(
        best_returns: Optional[List[float]] = None,
        all_trials_sr: Optional[List[float]] = None,
        annualization_factor: float = 252.0,
        symbol: Optional[str] = None
    ) -> Dict[str, Any]:
        """Bailey & Lopez de Prado Deflated Sharpe Ratio 多重試驗過度擬合檢定

        symbol 不再預設 "2330": 呼叫端未提供試驗資料時，必須明確說要分析哪一檔，
        否則舊碼會在沒有指定標的的情況下默默回傳台積電的分析結果。
        """
        from fastapi import HTTPException
        if not best_returns and not all_trials_sr and not symbol:
            raise HTTPException(
                status_code=422,
                detail=[{"loc": ["body", "symbol"], "msg": "symbol is required when best_returns and all_trials_sr are not supplied", "type": "missing"}],
            )
        clean_sym = (symbol or "").replace(".TWO", "").replace(".TW", "").strip()

        if not best_returns or not all_trials_sr:
            res = DataProvider.get_cached_close_series(clean_sym, days=300)
            if not res or len(res[1]) < 30:
                raise HTTPException(status_code=400, detail=f"Insufficient price history for {symbol}")

            closes = np.array(res[1], dtype=float)
            ret = np.diff(closes) / closes[:-1]
            if not best_returns:
                best_returns = ret.tolist()

            if not all_trials_sr:
                trials = []
                # 嚴格因果滑動視窗 (trailing MA)，杜絕 mode='same' 偷看未來 t+1..t+w/2 的前視偏差
                for w in [5, 10, 15, 20, 30, 45, 60, 90, 120]:
                    if len(ret) <= w + 2:
                        continue
                    causal_ma = np.convolve(ret, np.ones(w) / w, mode='valid')
                    sig = np.sign(causal_ma[:-1])
                    strat_ret = sig * ret[w:]
                    std = float(np.std(strat_ret, ddof=1)) if len(strat_ret) > 1 else 0.0
                    sr = (float(np.mean(strat_ret)) / max(std, 1e-12)) * np.sqrt(annualization_factor)
                    trials.append(float(sr))
                all_trials_sr = trials

        from core.institutional_friction_engine import DeflatedSharpeEngine
        dsr_res = DeflatedSharpeEngine.compute_dsr(
            best_returns=np.array(best_returns),
            all_trials_sr=np.array(all_trials_sr),
            annualization_factor=annualization_factor
        )
        return {
            "status": "success",
            "symbol": symbol or "",
            "dsr_analysis": dsr_res
        }

    @staticmethod
    def get_portfolio_attribution() -> Dict[str, Any]:
        """Brinson-Fachler 投資組合主動風險與績效歸因矩陣"""
        from core.portfolio_attribution import PortfolioAttributionEngine
        engine = PortfolioAttributionEngine()
        return engine.run_attribution()

    @staticmethod
    def get_risk_analytics() -> Dict[str, Any]:
        """機構級投資組合風險中樞 (Parametric & Historical VaR 95%/99%, CVaR, 最大回撤)"""
        from core.portfolio_attribution import PortfolioAttributionEngine
        engine = PortfolioAttributionEngine()
        return engine.calculate_risk_metrics()

    @staticmethod
    def get_macro_hedge_plan(
        portfolio_capital: Optional[float] = None,
        portfolio_beta: Optional[float] = None,
        regime: Optional[str] = None
    ) -> Dict[str, Any]:
        """動態 Beta 中性避險方案精算 (TXF / MTX 整數規劃與保證金需求)

        2026-10-17 (A-09): 資金/Beta 為必要輸入，缺少即報錯，不以 1,000 萬 / 1.15 代打。
        """
        if portfolio_capital is None or portfolio_beta is None:
            raise ValueError(
                "MISSING_HEDGE_INPUTS: get_macro_hedge_plan 需要 portfolio_capital 與 portfolio_beta"
            )
        portfolio_capital = float(portfolio_capital)
        portfolio_beta = float(portfolio_beta)
        if not (math.isfinite(portfolio_capital) and portfolio_capital > 0 and
                math.isfinite(portfolio_beta) and portfolio_beta > 0):
            raise ValueError(
                "INVALID_HEDGE_INPUTS: portfolio_capital 與 portfolio_beta 必須為有限正數"
            )
        from core.derivatives_engine import DerivativesEngine
        engine = DerivativesEngine()
        return engine.calculate_macro_hedge_plan(
            portfolio_capital=portfolio_capital,
            portfolio_beta=portfolio_beta,
            regime=regime
        )

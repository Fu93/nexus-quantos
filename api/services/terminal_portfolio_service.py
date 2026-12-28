# -*- coding: utf-8 -*-
"""
api/services/terminal_portfolio_service.py
================================================================================
T-Terminal 投資組合最佳化與風險計算服務 (Portfolio Optimization Service)
================================================================================
"""
from typing import Dict, Any, List, Optional
from copy import deepcopy
import json
import logging
import math
import time

from core.data_provider import DataProvider
from core.securities_master import SecuritiesMaster
from core.paths import DATA_DIR
from core.model_cache import ModelCacheRegistry, generate_cache_key
from core.portfolio_history import aligned_returns
from core.portfolio_optimizer import InstitutionalPortfolioOptimizer
from core.trading_constants import DEFAULT_BROKER_DISCOUNT

logger = logging.getLogger("twquant.api.terminal.portfolio")


class TerminalPortfolioService:
    @staticmethod
    def optimize_portfolio(
        symbols: List[str],
        max_sector_weight: float,
        objective: str,
        risk_free_rate: float,
        max_single_weight: float = 0.60,
        linkage_method: str = "single",
    ) -> Dict[str, Any]:
        """SciPy SLSQP 現代投資組合凸優化計算 (支援產業中性化上限約束)"""
        valid_symbols = [s.strip().upper().removesuffix(".TWO").removesuffix(".TW") for s in symbols]
        if not all(valid_symbols) or len(set(valid_symbols)) != len(valid_symbols):
            raise ValueError("Each symbol must be non-empty and unique")
        if not 0 < max_single_weight <= 1 or not 0 < max_sector_weight <= 1:
            raise ValueError("Single-name and sector limits must be in (0, 1]")
        # The provider already reads the local daily_quotes fallback. Never
        # silently optimise a smaller universe when one history is missing.
        histories = {s: DataProvider.get_cached_close_series(s, days=250) for s in valid_symbols}
        indexed_sectors = {}
        use_index = all(series is None for series in histories.values())
        if use_index:
            # Use one basis for the entire allocation. Do not mix or splice tracks.
            from core.taiwan_history import indexed_kline, indexed_sector

            for symbol in valid_symbols:
                prices = indexed_kline(symbol)
                if prices:
                    histories[symbol] = (prices.dates, prices.closes)
                    indexed_sectors[symbol] = indexed_sector(prices)
        dates, hist_returns = aligned_returns(histories, min_returns=29)
        sec_master = SecuritiesMaster.get()

        # Resolve authentic TWSE/TPEx industry classification via market_data.db + OFFICIAL_SECTOR_NAMES
        from core.sector_engine import OFFICIAL_SECTOR_NAMES

        market_industries: Dict[str, str] = {}
        market_db_path = DATA_DIR / "market_data.db"
        if market_db_path.exists() and valid_symbols:
            try:
                from core.db_helper import db_session
                with db_session(market_db_path) as mconn:
                    placeholders = ",".join("?" for _ in valid_symbols)
                    for r_code, r_ind in mconn.execute(
                        f"SELECT code, industry FROM market WHERE code IN ({placeholders})",
                        tuple(valid_symbols),
                    ).fetchall():
                        raw_ind = str(r_ind or "").strip()
                        if raw_ind:
                            mapped = OFFICIAL_SECTOR_NAMES.get(raw_ind.zfill(2), raw_ind)
                            market_industries[str(r_code).strip()] = mapped
            except Exception as exc:
                logger.debug("[portfolio] market_data.db industry lookup skipped: %s", exc)

        sector_map = {}
        for s in valid_symbols:
            sec = sec_master.lookup(s)
            sec_name = ""
            if sec and sec.sector:
                raw_sec = str(sec.sector).strip()
                sec_name = OFFICIAL_SECTOR_NAMES.get(raw_sec.zfill(2), raw_sec) if raw_sec.isdigit() else raw_sec
            sector_map[s] = indexed_sectors.get(s) or market_industries.get(s) or sec_name or "未分類"

        eff_single_cap = float(max_single_weight)
        obj_upper = objective.upper()
        if "HRP" in obj_upper or "HIERARCHICAL" in obj_upper:
            obj_code = "HRP"
        elif "SHARPE" in obj_upper:
            obj_code = "MAX_SHARPE"
        elif "VAR" in obj_upper:
            obj_code = "MIN_VARIANCE"
        elif "PARITY" in obj_upper:
            obj_code = "RISK_PARITY"
        else:
            raise ValueError(f"Unsupported portfolio objective {objective}")

        # Check coverage and classify sectors on every request. A refresh,
        # correction or removal must invalidate the solve even within the TTL.
        cache = ModelCacheRegistry.get().get_or_create("portfolio_optimization", ttl_seconds=300.0, maxsize=64)
        inputs = [use_index, valid_symbols, dates, hist_returns, sector_map, max_sector_weight,
                  eff_single_cap, obj_code, linkage_method, risk_free_rate]
        cache_key = generate_cache_key("port_opt", json.dumps(inputs, allow_nan=False, separators=(",", ":")))
        hit, cached = cache.get(cache_key)
        if hit:
            return deepcopy(cached)
        started = time.perf_counter()

        opt = InstitutionalPortfolioOptimizer(
            symbols=valid_symbols,
            historical_returns=hist_returns,
            sector_map=sector_map,
            max_sector_weight=max_sector_weight,
            risk_free_rate=risk_free_rate,
            asset_bounds=[(0.0, eff_single_cap) for _ in valid_symbols],
        )

        result = opt.optimize(
            objective=obj_code,
            max_single_weight=eff_single_cap,
            linkage_method=linkage_method,
        )
        weights_dict = {sym: float(w) for sym, w in zip(result.symbols, result.weights)}

        # Side-by-side Hierarchical Risk Parity (Lopez de Prado 2016) benchmark allocation
        # The reference has the same single-name limit, without the sector overlay.
        hrp_comparison: Optional[Dict[str, Any]] = None
        if len(valid_symbols) >= 2:
            try:
                from core.hrp_optimizer import HierarchicalRiskParityOptimizer

                hrp_res = HierarchicalRiskParityOptimizer.from_returns(
                    symbols=valid_symbols,
                    historical_returns=hist_returns,
                    linkage_method=linkage_method,
                ).optimize(max_single_weight=eff_single_cap)
                hrp_comparison = {
                    "max_sector_weight_limit": None,
                    "solver": hrp_res.solver_name,
                    "linkage": hrp_res.linkage_method,
                    "ordered_symbols": hrp_res.ordered_symbols,
                    "weights": {
                        sym: float(w)
                        for sym, w in zip(hrp_res.symbols, hrp_res.weights)
                    },
                    "cash_weight": float(hrp_res.cash_weight),
                    "annual_volatility_pct": round(float(hrp_res.expected_annual_volatility_pct), 2),
                    "diversification_ratio": round(float(hrp_res.diversification_ratio), 3),
                    "herfindahl_index": round(float(hrp_res.herfindahl_index), 4),
                    "effective_n": round(float(hrp_res.effective_n), 2),
                }
            except (ValueError, TypeError) as exc:
                logger.warning("[portfolio] HRP side-by-side comparison skipped: %s", exc)

        if "未分類" in sector_map.values():
            result.diagnostics.append("Unknown industries share one conservative sector limit")
        hhi = sum(w * w for w in result.weights) + result.cash_weight ** 2
        response = {
            "status": "success",
            "objective": obj_code,
            **({"basis": "MARKET_REPORTS"} if use_index else {}),
            "sample_start": dates[0],
            "sample_end": dates[-1],
            "overlapping_bars": len(dates) - 1,
            "herfindahl_index": result.herfindahl_index,
            "effective_n": round(1 / hhi, 3) if hhi > 0 else None,
            "solver": result.solver_name,
            "weights": weights_dict,
            "cash_weight": float(result.cash_weight),
            "expected_annual_return_pct": round(float(result.expected_portfolio_return), 2),
            "annual_volatility_pct": round(float(result.expected_portfolio_volatility), 2),
            "sharpe_ratio": round(float(result.expected_sharpe_ratio), 3),
            # 逐檔產業映射：前端不得自行臆測列產業，必須用伺服器實際 lookup 的結果。
            "sector_map": sector_map,
            "sector_allocations": {k: round(float(v), 4) for k, v in result.sector_allocations.items()},
            "max_sector_weight_limit": max_sector_weight,
            "max_single_weight_limit": eff_single_cap,
            "hrp_comparison": hrp_comparison,
            "diagnostics": result.diagnostics
        }
        cache.set(cache_key, deepcopy(response), cost_ms=(time.perf_counter() - started) * 1000.0)
        return response

    @classmethod
    def generate_rebalance_plan(
        cls,
        symbols: Optional[List[str]] = None,
        total_capital: Optional[float] = None,
        current_cash: Optional[float] = None,
        current_positions: Optional[Dict[str, int]] = None,
        strategy: str = "ALMGREN_CHRISS"
    ) -> Dict[str, Any]:
        """基於 Alpha 觀點與 Barra/Black-Litterman 之買方閉環再平衡計畫書 (AlphaToExecutionPipeline)

        2026-10-17 (A-09): 資金與現金為必要輸入。舊碼預設 5,000,000 / 2,000,000，
        讓直接呼叫端得到一組與真實帳戶無關的完整計畫；現在缺少即明確報錯。
        """
        if total_capital is None or current_cash is None:
            raise ValueError(
                "MISSING_ACCOUNT_CAPITAL: generate_rebalance_plan 需要 total_capital 與 current_cash"
            )
        total_capital = float(total_capital)
        current_cash = float(current_cash)
        if not (math.isfinite(total_capital) and total_capital > 0 and
                math.isfinite(current_cash) and current_cash >= 0):
            raise ValueError(
                "INVALID_ACCOUNT_CAPITAL: total_capital 必須為有限正數、current_cash 必須為有限非負數"
            )
        from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline, RebalanceStrategy
        clean_symbols = [s.replace('.TWO', '').replace('.TW', '').strip() for s in (symbols or []) if s.strip()]
        if not clean_symbols:
            # 2026-10-21 (P0): 伺服器不得替呼叫端決定標的。舊碼在此代入五檔預設
            #   觀察清單，讓不帶 symbols 的請求得到一份完整再平衡計畫。
            raise ValueError(
                "MISSING_SYMBOLS: generate_rebalance_plan 需要呼叫端提供至少一個 symbols；"
                "不以預設觀察清單代打"
            )

        valid_symbols = []
        hist_returns = []
        current_prices = {}
        for sym in clean_symbols:
            series = DataProvider.get_cached_close_series(sym, days=60)
            if series and len(series[0]) >= 10:
                closes = series[1]
                if closes and float(closes[-1]) > 0:
                    valid_symbols.append(sym)
                    current_prices[sym] = float(closes[-1])
                    rets = [(closes[i] - closes[i-1]) / closes[i-1] for i in range(1, len(closes))]
                    hist_returns.append(rets)
            else:
                logger.warning(f"[TerminalPortfolioService] 標的 {sym} 歷史行情不足，實施 Fail-Closed 剔除，絕不合成假數據")

        if not valid_symbols:
            return {
                "status": "DATA_UNAVAILABLE",
                "message": "候選標的皆無有效歷史行情，無法建立再平衡計畫",
                "plan": None
            }

        strat_enum = RebalanceStrategy.ALMGREN_CHRISS
        if strategy.upper() == "TWAP":
            strat_enum = RebalanceStrategy.TWAP
        elif strategy.upper() == "VWAP":
            strat_enum = RebalanceStrategy.VWAP

        pipeline = AlphaToExecutionPipeline()
        plan = pipeline.generate_rebalance_plan(
            symbols=valid_symbols,
            historical_returns=hist_returns,
            current_positions=current_positions or {},
            current_prices=current_prices,
            total_portfolio_capital=total_capital,
            current_cash=current_cash,
            execution_algo=strat_enum
        )

        return {
            "status": "success",
            "plan_id": plan.plan_id,
            "timestamp": plan.timestamp,
            "target_capital": plan.target_capital,
            "current_cash": plan.current_cash,
            "target_weights": plan.target_weights,
            "delta_shares": plan.delta_shares,
            "parent_orders_count": len(plan.parent_orders),
            "child_orders_count": len(plan.child_orders),
            "parent_orders": [
                {
                    "order_id": o.order_id,
                    "stock_id": o.stock_id,
                    "action": o.action.value,
                    "quantity": o.quantity,
                    "price": o.price,
                    "algo_type": o.algo_type.value
                } for o in plan.parent_orders
            ],
            "summary": plan.summary,
            "diagnostics": plan.diagnostics
        }

    @classmethod
    def solve_almgren_chriss_trajectory(
        cls,
        symbol: str,
        total_shares: float,
        side: str = "BUY",
        execution_mode: str = "SWING",
        duration_minutes: float = 240.0,
        num_slices: int = 12,
        risk_aversion: float = 1e-7,
        broker_discount: float = DEFAULT_BROKER_DISCOUNT,
        price_override: Optional[float] = None,
        adv_override: Optional[float] = None,
        vol_override: Optional[float] = None
    ) -> Dict[str, Any]:
        """Read the current profile before each estimate, including after snapshot changes."""
        from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine

        res = OptimalExecutionTrajectoryEngine.solve_trajectory(
            symbol=symbol,
            total_shares=total_shares,
            side=side,
            execution_mode=execution_mode,
            duration_minutes=duration_minutes,
            num_slices=num_slices,
            risk_aversion=risk_aversion,
            broker_discount=broker_discount,
            price_override=price_override,
            adv_override=adv_override,
            vol_override=vol_override
        )
        return {"status": "success", "data": res.to_dict()}



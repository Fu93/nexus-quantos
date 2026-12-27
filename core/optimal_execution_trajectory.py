# -*- coding: utf-8 -*-
"""
core/optimal_execution_trajectory.py
================================================================================
Almgren-Chriss Optimal Execution Trajectory Engine for Taiwan Equities
================================================================================
Implements:
1. Hamilton-Jacobi-Bellman / Euler-Lagrange optimal trajectory x_j:
   x_j = X_0 * sinh(kappa * (T - t_j)) / sinh(kappa * T)
   kappa = sqrt(lambda * sigma^2 / eta)
   In the limit lambda -> 0: Linear TWAP x_j = X_0 * (1 - t_j / T)
2. Taiwan Market Square-Root Law Calibration:
   - Permanent Impact: gamma = alpha_p * (sigma_daily * P_0 / ADV_20)
   - Temporary Impact: eta = Y * sigma_daily * P_0 / (2 * sqrt(ADV_20 * (X_0 / T)))
3. Full Taiwan Regulatory & Institutional Frictions:
   - TWSE Transaction Tax: 0.3% (swing sell), 0.15% (day-trade sell), 0.0% (buy)
   - Broker Commission: statutory 0.1425% * discount tier, min NT$20 floor
   - Discrete TWSE Tick Mesh Snap: aligns child order execution to legal tick steps
4. Execution Risk Analytics:
   - Expected Execution Cost E[x]
   - Execution Variance V[x]
   - Value at Risk (VaR 95%) and Expected Shortfall (CVaR 95%)
   - Slippage vs TWAP benchmark (bps)

Prices and volumes are observed or supplied by the caller. Impact coefficients
and normally distributed execution risk are modelling assumptions.
"""

import math
import logging
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, asdict, fields
from functools import wraps
import numpy as np

from core.tick_mesh import tw_tick_flags, floor_to_tick, ceil_to_tick
# 2026-10-11 (摩擦 SSOT): 佣金/稅率自單一事實來源取用，不再本地硬編。
from core.trading_constants import STATUTORY_COMMISSION_RATE, BROKER_MIN_COMMISSION_TWD, sell_tax_rate, DEFAULT_BROKER_DISCOUNT

logger = logging.getLogger("optimal_execution_trajectory")



@dataclass
class ExecutionSlice:
    step: int
    time_minutes: float
    remaining_shares: float
    trade_shares: float
    pct_of_total: float
    benchmark_price: float
    impact_price: float
    discrete_tick_price: float
    temp_impact_bps: float
    perm_impact_bps: float
    gross_notional: float
    broker_commission: float
    transaction_tax: float
    total_friction: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ExecutionTrajectoryResult:
    symbol: str
    side: str                          # BUY or SELL
    execution_mode: str                # SWING or DAY_TRADE
    total_shares: float
    initial_price: float
    adv_20_shares: float
    daily_volatility_pct: float
    risk_aversion_lambda: float
    total_duration_minutes: float
    num_slices: int
    kappa: float                       # AC decay curvature parameter
    half_life_minutes: float           # AC trajectory half life
    gamma_perm: float                  # Permanent impact coefficient
    eta_temp: float                    # Temporary impact coefficient
    expected_slippage_bps: float
    expected_cost_twd: float
    cost_variance_twd2: float
    var_95_twd: float                  # Value at Risk 95%
    cvar_95_twd: float                 # Expected Shortfall / CVaR 95%
    total_commission_twd: float
    total_tax_twd: float
    total_friction_twd: float
    vwap_equivalent_price: float
    twap_benchmark_cost_twd: float
    cost_savings_vs_twap_twd: float
    slices: List[ExecutionSlice]
    as_of: Optional[str]
    input_source: str
    overrides: List[str]
    broker_discount: float
    commission_rate: float
    minimum_commission_twd: float
    sell_tax_rate: float
    gross_notional_twd: float
    tick_impact_twd: float
    estimated_total_cost_twd: float
    estimated_cash_flow_twd: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _finite(name, value):
    if type(value) not in (int, float):
        raise ValueError(f"INVALID_{name.upper()}")
    try:
        if math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise ValueError(f"INVALID_{name.upper()}")


def _whole_shares(raw, quantity):
    """Hamilton apportionment. Break equal remainders by earlier interval."""
    floors = [int(math.floor(v)) for v in raw]
    remaining = quantity - sum(floors)
    if not 0 <= remaining <= len(raw):
        raise ValueError("INVALID_EXECUTION_ROUNDING")
    indices = sorted(range(len(raw)), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in indices[:remaining]:
        floors[i] += 1
    return floors


def _checked_result(solve):
    @wraps(solve)
    def checked(*args, **kwargs):
        try:
            result = solve(*args, **kwargs)
            for record in [result, *result.slices]:
                for field in fields(record):
                    value = getattr(record, field.name)
                    if isinstance(value, float) and not math.isfinite(value):
                        raise ValueError("INVALID_EXECUTION_RESULT")
            return result
        except ArithmeticError as exc:
            raise ValueError("INVALID_EXECUTION_RANGE") from exc

    return checked


class OptimalExecutionTrajectoryEngine:
    """
    Almgren-Chriss Optimal Execution Trajectory Solver for Taiwan Markets.
    """

    ALPHA_P = 0.15     # Permanent impact scaling constant
    Y_COEFF = 0.35     # Temporary square-root scaling constant
    # 2026-10-11 (摩擦 SSOT): 改引用單一事實來源常數（值不變，消除第二份真相）。
    TWSE_COMMISSION_RATE = STATUTORY_COMMISSION_RATE
    MIN_COMMISSION_TWD = BROKER_MIN_COMMISSION_TWD

    @staticmethod
    def profile_from_history(symbol, dates, closes, volumes):
        """Use the final 20 returns and daily share counts on the same sessions."""
        from datetime import date
        from core.forming_bar_fix import settled_session
        from core.trading_calendar import has_calendar_coverage, is_trading_day, previous_trading_day

        if not 21 <= len(dates) == len(closes) == len(volumes):
            raise ValueError("INSUFFICIENT_EXECUTION_HISTORY")
        days = [date.fromisoformat(d) for d in dates[-21:]]
        if (days[-1] > settled_session() or not is_trading_day(days[-1])
                or any(day.isoformat() != raw or not has_calendar_coverage(day)
                       for day, raw in zip(days, dates[-21:], strict=True))
                or any(previous_trading_day(days[i]) != days[i - 1] for i in range(1, len(days)))):
            raise ValueError("UNALIGNED_EXECUTION_HISTORY")
        prices, shares = closes[-21:], volumes[-20:]
        if (any(type(c) not in (float, int) or not math.isfinite(c) or c <= 0 for c in prices)
                or any(type(v) not in (float, int) or not 0 < v < 2**53 or int(v) != v for v in shares)):
            raise ValueError("INVALID_EXECUTION_HISTORY")
        returns = [p / prior - 1 for prior, p in zip(prices, prices[1:])]
        vol = float(np.std(returns))
        if not math.isfinite(vol) or vol <= 0:
            raise ValueError("INVALID_EXECUTION_VOLATILITY")
        return {"symbol": symbol, "price": float(prices[-1]), "adv_20": math.fsum(shares) / 20,
                "vol_daily": vol, "as_of": days[-1].isoformat()}

    @classmethod
    def get_stock_market_profile(cls, symbol: str) -> Optional[Dict[str, Any]]:
        """Read the same verified venue and share unit as the price provider."""
        from core.data_provider import DataProvider

        try:
            kline = DataProvider.get_kline(symbol, days=21)
            if kline is not None:
                return cls.profile_from_history(symbol, kline.dates, kline.closes, kline.volumes)
        except (TypeError, ValueError, ArithmeticError, AttributeError) as exc:
            logger.info("EXECUTION_PROFILE_UNAVAILABLE symbol=%s type=%s", symbol, type(exc).__name__)
        return None

    @classmethod
    @_checked_result
    def solve_trajectory(
        cls,
        symbol: str,
        total_shares: float,
        side: str = "BUY",
        execution_mode: str = "SWING",
        duration_minutes: float = 240.0,   # Standard 4-hour execution
        num_slices: int = 12,              # 20-min slices
        risk_aversion: float = 1e-7,       # Institutional Lambda parameter (1e-7)
        broker_discount: float = DEFAULT_BROKER_DISCOUNT,  # 2026-10-12 SSOT: 6折 (舊碼 0.30/3折 低估成本)
        price_override: Optional[float] = None,
        adv_override: Optional[float] = None,
        vol_override: Optional[float] = None
    ) -> ExecutionTrajectoryResult:
        """
        Solves discrete Almgren-Chriss optimal trajectory for specified trade.
        """
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("INVALID_SYMBOL")
        symbol = symbol.strip().upper()
        side_raw = side.strip().upper() if isinstance(side, str) else ""
        if side_raw in ("SELL", "SHORT_SELL", "SHORT"):
            side_clean = "SELL"
        elif side_raw in ("BUY", "BUY_TO_COVER", "LONG"):
            side_clean = "BUY"
        else:
            raise ValueError("INVALID_EXECUTION_SIDE")
        mode_clean = execution_mode.strip().upper() if isinstance(execution_mode, str) else ""
        if mode_clean not in ("SWING", "DAY_TRADE"):
            raise ValueError("INVALID_EXECUTION_MODE")
        flags = tw_tick_flags(symbol)
        if flags["is_futures"]:
            raise ValueError("Cash-equity trajectories require share volume and cannot price index futures")

        X0 = _finite("total_shares", total_shares)
        if not (0 < X0 < 2**53 and X0.is_integer()):
            raise ValueError("INVALID_TOTAL_SHARES")
        if type(num_slices) is not int or not 1 <= num_slices <= 1440:
            raise ValueError("INVALID_NUM_SLICES")
        N = num_slices
        T = _finite("duration_minutes", duration_minutes)
        if not 0 < T <= 270:
            raise ValueError("INVALID_DURATION_MINUTES")
        tau = T / N
        if tau < 1e-6:
            raise ValueError("INVALID_INTERVAL")
        risk_aversion = _finite("risk_aversion", risk_aversion)
        broker_discount = _finite("broker_discount", broker_discount)
        if risk_aversion < 0:
            raise ValueError("INVALID_RISK_AVERSION")
        if not 0 < broker_discount <= 1:
            raise ValueError("INVALID_BROKER_DISCOUNT")

        given = {"price": price_override, "adv_20": adv_override, "vol_daily": vol_override}
        overrides = [name for name, value in given.items() if value is not None]
        for name in overrides:
            if _finite(name, given[name]) <= 0:
                raise ValueError(f"INVALID_{name.upper()}")
        prof = {} if len(overrides) == 3 else cls.get_stock_market_profile(symbol)
        if prof is None:
            raise ValueError("DATA_UNAVAILABLE: need 21 consecutive closes and observed share volumes")
        if prof.get("symbol", symbol) != symbol:
            raise ValueError("DATA_UNAVAILABLE: inconsistent execution profile")
        profile = {**prof, **{key: given[key] for key in overrides}}
        p0, adv, vol_daily = (_finite(name, profile.get(name)) for name in given)
        if p0 < 0.01 or adv <= 0 or vol_daily <= 0:
            raise ValueError("INVALID_EXECUTION_PROFILE")

        # Convert daily parameters into minute units
        # Taiwan trading session: 270 minutes (09:00 - 13:30)
        session_minutes = 270.0
        sigma_min = vol_daily * p0 / math.sqrt(session_minutes)
        adv_min = adv / session_minutes

        # 1. Impact parameters calibration
        # Permanent impact parameter gamma ($/share)
        gamma = cls.ALPHA_P * (vol_daily * p0) / adv

        # Temporary impact parameter eta ($ / (shares/min))
        # Square-root temporary impact calibrated at average trading speed (X0 / T)
        avg_rate = X0 / T
        eta = (cls.Y_COEFF * vol_daily * p0) / (2.0 * math.sqrt(adv_min * avg_rate))
        variance_rate = sigma_min ** 2
        if not all(math.isfinite(x) and x > 0 for x in (gamma, eta, variance_rate)):
            raise ValueError("INVALID_IMPACT_COEFFICIENTS")

        # 2. This equivalent asinh form avoids losing small risk terms when
        # adding to 1 inside acosh. A risk-neutral trajectory is exactly TWAP.
        kappa = 2 * math.asinh(0.5 * tau * math.sqrt(risk_aversion * variance_rate / eta)) / tau
        span = kappa * T
        if not math.isfinite(span):
            raise ValueError("INVALID_EXECUTION_CURVATURE")
        if span < 1e-6:
            half_life_min = T / 2
        elif span > 25:
            half_life_min = math.log(2) / kappa
        else:
            # Solve x(t) = X0 / 2 on the finite interval [0, T].
            half_life_min = T - math.asinh(0.5 * math.sinh(span)) / kappa

        # 3. Trajectory computation
        # x_j = X0 * sinh(kappa * (T - t_j)) / sinh(kappa * T)
        slices: List[ExecutionSlice] = []

        remaining_shares = X0
        cost_variance_sum = 0.0
        total_comm = 0.0
        total_tax = 0.0

        # Tax rate determination
        # 2026-10-11 修復(摩擦 SSOT / 不變量 4): 舊碼硬編 0.0030 / 0.0015 → ETF 賣出被超收 3 倍稅，
        #   使執行成本軌跡、滑價與 VaR/CVaR 估計同步失真。改逐標的別查權威稅率表。
        if side_clean == "SELL":
            tax_rate = sell_tax_rate(symbol, is_day_trade=(mode_clean == "DAY_TRADE"))
        else:
            tax_rate = 0.0

        side_sign = 1.0 if side_clean == "BUY" else -1.0

        # Compare against an executable, whole-share TWAP on the same grid.
        per_slice, extra = divmod(int(X0), N)
        twap_shares = [per_slice + (j < extra) for j in range(N)]
        if span < 1e-6:
            alloc_trades = twap_shares
        else:
            raw_trades = []
            sim_rem = X0
            for j in range(1, N + 1):
                t_j = j * tau
                if j == N:
                    target = 0.0
                else:
                    # sinh(A)/sinh(B) in decaying exponentials only.
                    ratio = (math.exp(-kappa * t_j) * math.expm1(-2 * kappa * (T - t_j))
                             / math.expm1(-2 * span))
                    target = min(sim_rem, max(0.0, X0 * ratio))
                raw_trades.append(sim_rem - target)
                sim_rem = target
            alloc_trades = _whole_shares(raw_trades, int(X0))

        for j in range(1, N + 1):
            t_j = j * tau
            n_j = alloc_trades[j - 1]
            prev_rem = remaining_shares
            x_j = max(0.0, prev_rem - n_j)
            if j == N:
                x_j = 0.0
            remaining_shares = x_j

            # Impact breakdown
            # Permanent impact shifts market price (exact midpoint of slice execution: X0 - 0.5 * (prev_rem + x_j))
            executed_midpoint = X0 - 0.5 * (prev_rem + x_j)
            perm_impact_shift = gamma * executed_midpoint
            perm_bps = (perm_impact_shift / p0) * 10000.0

            # Temporary impact on child order:
            # eta is calibrated in [TWD / (share/min)]. temp_rate = n_j / tau [shares/min].
            # Therefore Delta P_temp = eta * temp_rate (or square-root form consistent with calibration).
            # To preserve scale consistency with Almgren-Chriss formulation:
            temp_rate = n_j / tau
            temp_impact_shift = eta * temp_rate
            temp_bps = (temp_impact_shift / p0) * 10000.0

            # Net impact price
            impact_px = p0 + side_sign * (perm_impact_shift + temp_impact_shift)

            # A non-positive or sub-tick sell estimate cannot yield revenue.
            if not math.isfinite(impact_px) or impact_px < 0.01:
                raise ValueError("IMPACT_OUTSIDE_PRICE_RANGE")
            if side_clean == "BUY":
                tick_px = ceil_to_tick(impact_px, **flags)
            else:
                tick_px = floor_to_tick(impact_px, **flags)

            if tick_px <= 0 or not math.isfinite(tick_px):
                raise ValueError("IMPACT_OUTSIDE_PRICE_RANGE")
            gross_notional = round(n_j * tick_px, 2)

            # Broker commission with floor (zero-share slices incur 0 commission, never phantom NT$20)
            if n_j <= 0.0 or gross_notional <= 0.0:
                comm = 0.0
            else:
                comm = round(max(cls.MIN_COMMISSION_TWD, gross_notional * cls.TWSE_COMMISSION_RATE * broker_discount), 2)

            # Transaction tax
            tax = round(gross_notional * tax_rate, 2)
            friction = round(comm + tax, 2)

            total_comm += comm
            total_tax += tax

            # Use midpoint inventory over slice j so single-slice (N=1) execution accurately carries holding variance
            mid_inventory = 0.5 * (prev_rem + x_j)
            cost_variance_sum += variance_rate * tau * (mid_inventory ** 2)

            slices.append(ExecutionSlice(
                step=j,
                time_minutes=round(t_j, 6),
                remaining_shares=round(x_j, 1),
                trade_shares=round(n_j, 1),
                pct_of_total=round((n_j / X0) * 100.0, 2),
                benchmark_price=round(p0, 2),
                impact_price=round(impact_px, 2),
                discrete_tick_price=round(tick_px, 2),
                temp_impact_bps=round(temp_bps, 2),
                perm_impact_bps=round(perm_bps, 2),
                gross_notional=gross_notional,
                broker_commission=comm,
                transaction_tax=tax,
                total_friction=friction
            ))

        # Overall Expected Cost E[x] = 0.5 * gamma * X0^2 + eta * sum(n_j^2 / tau)
        ac_expected_cost = 0.5 * gamma * (X0 ** 2) + eta * sum((s.trade_shares ** 2) / tau for s in slices)
        ac_expected_cost = round(ac_expected_cost, 2)
        expected_bps = (ac_expected_cost / (X0 * p0)) * 10000.0

        twap_cost = 0.5 * gamma * (X0 ** 2) + eta * sum(q ** 2 / tau for q in twap_shares)
        twap_cost = round(twap_cost, 2)
        cost_savings = round(twap_cost - ac_expected_cost, 2)

        # VaR and CVaR 95%
        cost_std = math.sqrt(max(0.0, cost_variance_sum))
        var_95 = round(ac_expected_cost + 1.645 * cost_std, 2)
        cvar_95 = round(ac_expected_cost + 2.062 * cost_std, 2)

        # Volume-weighted average price across executed slices
        tot_notional = round(math.fsum(s.gross_notional for s in slices), 2)
        vwap_px = round(tot_notional / X0, 2)
        discrete_cost = round(side_sign * (tot_notional - p0 * X0), 2)
        friction_cost = round(total_comm + total_tax, 2)

        return ExecutionTrajectoryResult(
            symbol=symbol,
            side=side_clean,
            execution_mode=mode_clean,
            total_shares=round(X0, 1),
            initial_price=round(p0, 2),
            adv_20_shares=adv,
            daily_volatility_pct=vol_daily * 100,
            risk_aversion_lambda=risk_aversion,
            total_duration_minutes=T,
            num_slices=N,
            kappa=kappa,
            half_life_minutes=half_life_min,
            gamma_perm=gamma,
            eta_temp=eta,
            expected_slippage_bps=round(expected_bps, 2),
            expected_cost_twd=ac_expected_cost,
            cost_variance_twd2=round(cost_variance_sum, 2),
            var_95_twd=var_95,
            cvar_95_twd=cvar_95,
            total_commission_twd=round(total_comm, 2),
            total_tax_twd=round(total_tax, 2),
            total_friction_twd=friction_cost,
            vwap_equivalent_price=vwap_px,
            twap_benchmark_cost_twd=twap_cost,
            cost_savings_vs_twap_twd=cost_savings,
            slices=slices,
            as_of=prof.get("as_of"),
            input_source="SCENARIO" if len(overrides) == 3 else ("MIXED" if overrides else "OBSERVED"),
            overrides=overrides,
            broker_discount=broker_discount,
            commission_rate=cls.TWSE_COMMISSION_RATE * broker_discount,
            minimum_commission_twd=cls.MIN_COMMISSION_TWD,
            sell_tax_rate=tax_rate,
            gross_notional_twd=tot_notional,
            tick_impact_twd=discrete_cost,
            estimated_total_cost_twd=round(discrete_cost + friction_cost, 2),
            estimated_cash_flow_twd=round(-side_sign * tot_notional - friction_cost, 2),
        )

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

100% Zero-Emoji Compliance. Strictly empirical inputs.
"""

import math
import logging
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, asdict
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

    def to_dict(self) -> Dict[str, Any]:
        res = asdict(self)
        res["slices"] = [s.to_dict() if isinstance(s, ExecutionSlice) else s for s in self.slices]
        return res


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
        side_raw = str(side or "BUY").upper()
        if side_raw in ("SELL", "SHORT_SELL", "SHORT"):
            side_clean = "SELL"
        elif side_raw in ("BUY", "BUY_TO_COVER", "LONG"):
            side_clean = "BUY"
        else:
            side_clean = "BUY"

        mode_clean = execution_mode.upper()
        if mode_clean not in ["SWING", "DAY_TRADE"]:
            mode_clean = "SWING"

        # Obtain market profile
        flags = tw_tick_flags(symbol)
        if flags["is_futures"]:
            raise ValueError("Cash-equity trajectories require share volume and cannot price index futures")
        # 顯式傳入覆寫值時不可靜默忽略 <= 0 或非有限值（fail-closed）
        if price_override is not None and (not math.isfinite(float(price_override)) or float(price_override) <= 0.0):
            raise ValueError(f"標的 {symbol} price_override 必須為正有限值 (收到 {price_override!r})")
        if adv_override is not None and (not math.isfinite(float(adv_override)) or float(adv_override) <= 0.0):
            raise ValueError(f"標的 {symbol} adv_override 必須為正有限值 (收到 {adv_override!r})")
        if vol_override is not None and (not math.isfinite(float(vol_override)) or float(vol_override) <= 0.0):
            raise ValueError(f"標的 {symbol} vol_override 必須為正有限值 (收到 {vol_override!r})")

        supplied = all(value is not None for value in (price_override, adv_override, vol_override))
        prof = None if supplied else cls.get_stock_market_profile(symbol)
        if supplied:
            p0, adv, vol_daily = float(price_override), float(adv_override), float(vol_override)
        elif prof is not None:
            p0 = float(price_override) if price_override is not None else prof["price"]
            adv = float(adv_override) if adv_override is not None else prof["adv_20"]
            vol_daily = float(vol_override) if vol_override is not None else prof["vol_daily"]
        else:
            raise ValueError(f"DATA_UNAVAILABLE: {symbol} 需要連續 21 個交易日的收盤價及成交股數")

        if not math.isfinite(p0) or p0 <= 0.0:
            raise ValueError(f"標的 {symbol} 價格無效 ({p0!r})，拒絕估算執行軌跡")
        if not math.isfinite(adv) or adv <= 0.0:
            raise ValueError(f"標的 {symbol} ADV 無效 ({adv!r})，拒絕估算執行軌跡")
        if not math.isfinite(vol_daily) or vol_daily <= 0.0:
            raise ValueError(f"標的 {symbol} 日波動率必須為正有限值 ({vol_daily!r})，拒絕估算執行軌跡")

        if total_shares <= 0:
            return ExecutionTrajectoryResult(
                symbol=symbol,
                side=side_clean,
                execution_mode=mode_clean,
                total_shares=0.0,
                initial_price=round(p0, 2),
                adv_20_shares=round(adv, 1),
                daily_volatility_pct=round(vol_daily * 100.0, 2),
                risk_aversion_lambda=risk_aversion,
                total_duration_minutes=round(duration_minutes, 1),
                num_slices=num_slices,
                kappa=0.0,
                half_life_minutes=0.0,
                gamma_perm=0.0,
                eta_temp=0.0,
                expected_slippage_bps=0.0,
                expected_cost_twd=0.0,
                cost_variance_twd2=0.0,
                var_95_twd=0.0,
                cvar_95_twd=0.0,
                total_commission_twd=0.0,
                total_tax_twd=0.0,
                total_friction_twd=0.0,
                vwap_equivalent_price=round(p0, 2),
                twap_benchmark_cost_twd=0.0,
                cost_savings_vs_twap_twd=0.0,
                slices=[ExecutionSlice(
                    step=0,
                    time_minutes=0.0,
                    remaining_shares=0.0,
                    trade_shares=0.0,
                    pct_of_total=100.0,
                    benchmark_price=round(p0, 2),
                    impact_price=round(p0, 2),
                    discrete_tick_price=round(p0, 2),
                    temp_impact_bps=0.0,
                    perm_impact_bps=0.0,
                    gross_notional=0.0,
                    broker_commission=0.0,
                    transaction_tax=0.0,
                    total_friction=0.0
                )]
            )

        X0 = float(total_shares)
        T = max(1.0, float(duration_minutes))  # in minutes
        N = max(1, int(num_slices))
        tau = T / float(N)                     # slice duration in minutes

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
        avg_rate = max(1.0, X0 / T)
        eta = (cls.Y_COEFF * vol_daily * p0) / (2.0 * math.sqrt(adv_min * avg_rate))

        # 2. Almgren-Chriss curvature kappa
        # Continuous: kappa = sqrt(lambda * sigma^2 / eta)
        # Discrete Almgren-Chriss formula: cosh(kappa * tau) = 1 + 0.5 * lambda * sigma^2 * tau^2 / eta
        variance_rate = (sigma_min ** 2)
        arg = 1.0 + 0.5 * (risk_aversion * variance_rate * (tau ** 2)) / eta
        arg = max(1.0000001, arg)

        try:
            # arcosh(x) = ln(x + sqrt(x^2 - 1))
            kappa_tau = math.acosh(arg)
            kappa = kappa_tau / tau
        except Exception:
            kappa = math.sqrt(max(1e-9, risk_aversion * variance_rate / eta))

        half_life_min = math.log(2.0) / kappa if kappa > 1e-6 else (T / 2.0)

        # 3. Trajectory computation
        # x_j = X0 * sinh(kappa * (T - t_j)) / sinh(kappa * T)
        slices: List[ExecutionSlice] = []

        remaining_shares = X0
        cumulative_traded = 0.0
        expected_cost_sum = 0.0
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

        # Pre-compute continuous HJB trajectory and enforce exact integer Hamilton largest-remainder conservation
        raw_trades: List[float] = []
        sim_rem = X0
        for j in range(1, N + 1):
            t_j = j * tau
            if j == N:
                x_target = 0.0
            else:
                if risk_aversion <= 1e-9 or (kappa * T) < 1e-6:
                    x_target = X0 * (1.0 - t_j / T)
                else:
                    A = kappa * (T - t_j)
                    B = kappa * T
                    if B <= 25.0:
                        ratio = math.sinh(A) / math.sinh(B)
                    else:
                        exp_2A = math.exp(-2.0 * A) if A < 30.0 else 0.0
                        exp_2B = math.exp(-2.0 * B) if B < 30.0 else 0.0
                        ratio = math.exp(-kappa * t_j) * (1.0 - exp_2A) / max(1e-12, 1.0 - exp_2B)
                    x_target = X0 * max(0.0, min(1.0, ratio))
                x_target = max(0.0, min(sim_rem, x_target))
            raw_trades.append(max(0.0, sim_rem - x_target))
            sim_rem = x_target

        if abs(X0 - round(X0)) < 1e-6:
            target_int = int(round(X0))
            floors = [int(math.floor(v)) for v in raw_trades]
            rem_int = target_int - sum(floors)
            order_idx = sorted(range(N), key=lambda i: (raw_trades[i] - floors[i]), reverse=True)
            for idx in order_idx[:max(0, rem_int)]:
                floors[idx] += 1
            alloc_trades: List[float] = [float(v) for v in floors]
        else:
            alloc_trades = raw_trades

        for j in range(1, N + 1):
            t_j = j * tau
            n_j = alloc_trades[j - 1]
            prev_rem = remaining_shares
            x_j = max(0.0, prev_rem - n_j)
            if j == N:
                x_j = 0.0
            remaining_shares = x_j
            cumulative_traded += n_j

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

            # Legal tick mesh rounding
            if side_clean == "BUY":
                tick_px = ceil_to_tick(impact_px, **flags)
            else:
                tick_px = floor_to_tick(impact_px, **flags)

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

            # Contribution to Expected Cost and Variance
            # Use midpoint inventory over slice j so single-slice (N=1) execution accurately carries holding variance
            slice_cost = 0.5 * gamma * (n_j ** 2) + eta * (n_j ** 2) / tau
            expected_cost_sum += slice_cost
            mid_inventory = 0.5 * (prev_rem + x_j)
            cost_variance_sum += variance_rate * tau * (mid_inventory ** 2)

            slices.append(ExecutionSlice(
                step=j,
                time_minutes=round(t_j, 1),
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

        # TWAP benchmark cost for comparison: n_j = X0 / N for all j
        twap_cost = 0.5 * gamma * (X0 ** 2) + eta * (X0 ** 2) / T
        twap_cost = round(twap_cost, 2)
        cost_savings = round(twap_cost - ac_expected_cost, 2)

        # VaR and CVaR 95%
        cost_std = math.sqrt(max(0.0, cost_variance_sum))
        var_95 = round(ac_expected_cost + 1.645 * cost_std, 2)
        cvar_95 = round(ac_expected_cost + 2.062 * cost_std, 2)

        # Volume-weighted average price across executed slices
        tot_notional = sum(s.gross_notional for s in slices)
        vwap_px = round(tot_notional / max(1.0, X0), 2)

        return ExecutionTrajectoryResult(
            symbol=symbol,
            side=side_clean,
            execution_mode=mode_clean,
            total_shares=round(X0, 1),
            initial_price=round(p0, 2),
            adv_20_shares=round(adv, 1),
            daily_volatility_pct=round(vol_daily * 100.0, 2),
            risk_aversion_lambda=risk_aversion,
            total_duration_minutes=round(T, 1),
            num_slices=N,
            kappa=round(kappa, 6),
            half_life_minutes=round(half_life_min, 1),
            gamma_perm=round(gamma, 8),
            eta_temp=round(eta, 6),
            expected_slippage_bps=round(expected_bps, 2),
            expected_cost_twd=ac_expected_cost,
            cost_variance_twd2=round(cost_variance_sum, 2),
            var_95_twd=var_95,
            cvar_95_twd=cvar_95,
            total_commission_twd=round(total_comm, 2),
            total_tax_twd=round(total_tax, 2),
            total_friction_twd=round(total_comm + total_tax, 2),
            vwap_equivalent_price=vwap_px,
            twap_benchmark_cost_twd=twap_cost,
            cost_savings_vs_twap_twd=cost_savings,
            slices=slices
        )

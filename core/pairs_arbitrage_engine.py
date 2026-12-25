# -*- coding: utf-8 -*-
"""
core/pairs_arbitrage_engine.py
================================================================================
多資產統計套利與協整回測引擎 (Multi-Asset Statistical Arbitrage & Cointegration Engine)
================================================================================
1. Engle-Granger 兩步法協整檢定 (OLS 迴歸 + 殘差增廣迪基-福勒 ADF 檢定)
2. 連續時間 Ornstein-Uhlenbeck (OU) 隨機過程校準:
   - dX_t = theta * (mu - X_t) dt + sigma * dW_t
   - 離散 AR(1) 解析映射: X_t = a + b * X_{t-1} + eta
   - 均值回歸速度: theta = -ln(b) / dt
   - 半衰期 (Half-Life): t_1/2 = ln(2) / theta
   - 平衡標準差: sigma_eq = sqrt(sigma_eta^2 / (1 - b^2))
3. 基於半衰期的動態自適應進出場門檻:
   - 入場閾值: Z_entry = 1.35 + 0.04 * t_1/2
   - 平倉閾值: Z_exit = 0.15
   - 停損閾值: Z_stop = Z_entry + 1.50
   - 時間強制平倉: 持倉天數 > 2.5 * t_1/2
4. 台灣市場真實摩擦力整合 (證交稅、折讓佣金、滑價)
5. 100% 嚴格零 Emoji 規範。
"""

import os
import sys
import math
from typing import Dict, Any, List, Optional, Tuple
import numpy as np
import polars as pl
from scipy import stats

from core.institutional_friction_engine import (
    TaiwanFrictionEngine,
    InstrumentType,
    CommissionTier
)

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TW_CACHE_DIR = os.path.join(BASE_DIR, "data", "tw_cache")


class PairsArbitrageEngine:
    """
    機構級配對交易與 OU 過程回測引擎
    """
    def __init__(
        self,
        dt: float = 1.0 / 252.0,
        friction_tier: CommissionTier = CommissionTier.DMA_VIP_15
    ):
        self.dt = dt
        self.friction_engine = TaiwanFrictionEngine(tier=friction_tier)

    @staticmethod
    def engle_granger_test(
        series_y: np.ndarray,
        series_x: np.ndarray
    ) -> Dict[str, Any]:
        """
        Engle-Granger 兩步法協整檢定
        y = alpha + beta * x + residual
        檢驗 residual 之定態性 (ADF t-stat)
        """
        y = np.asarray(series_y, dtype=float)
        x = np.asarray(series_x, dtype=float)
        n = len(y)
        if n < 30 or np.var(x) < 1e-12 or np.var(y) < 1e-12:
            return {
                "is_cointegrated": False,
                "adf_t_stat": 0.0,
                "p_value": 1.0,
                "beta": 1.0,
                "alpha": 0.0,
                "r_squared": 0.0,
                "residuals": y - x
            }

        # Step 1: OLS 協整迴歸
        slope, intercept, r_value, p_value_ols, std_err = stats.linregress(x, y)
        if np.isnan(slope):
            return {
                "is_cointegrated": False,
                "adf_t_stat": 0.0,
                "p_value": 1.0,
                "beta": 1.0,
                "alpha": 0.0,
                "r_squared": 0.0,
                "residuals": y - x
            }
        residuals = y - (intercept + slope * x)

        if np.var(residuals) < 1e-12:
            return {
                "is_cointegrated": True,
                "adf_t_stat": -99.9,
                "p_value": 0.0001,
                "beta": round(float(slope), 4),
                "alpha": round(float(intercept), 4),
                "r_squared": round(float(r_value ** 2), 4) if not np.isnan(r_value) else 1.0,
                "residuals": residuals
            }

        # Step 2: 殘差平穩性檢驗 (近似 ADF 檢驗)
        res_lag = residuals[:-1]
        delta_res = np.diff(residuals)
        res_slope, res_intercept, _, _, res_stderr = stats.linregress(res_lag, delta_res)

        if np.isnan(res_slope) or np.isnan(res_stderr):
            adf_t_stat = 0.0
        else:
            adf_t_stat = res_slope / max(res_stderr, 1e-12)

        # MacKinnon 協整殘差臨界值 (99% 約 -3.90, 95% 約 -3.34)
        is_coint = bool(adf_t_stat < -3.34)
        approx_p_val = 0.01 if adf_t_stat < -3.90 else (0.05 if adf_t_stat < -3.34 else 0.20)

        return {
            "is_cointegrated": is_coint,
            "adf_t_stat": round(float(adf_t_stat), 4),
            "p_value": round(float(approx_p_val), 4),
            "beta": round(float(slope), 4),
            "alpha": round(float(intercept), 4),
            "r_squared": round(float(r_value ** 2), 4),
            "residuals": residuals
        }

    def calibrate_ou_process(self, spread_series: np.ndarray) -> Dict[str, Any]:
        """
        校準連續時間 Ornstein-Uhlenbeck 過程
        dX_t = theta * (mu - X_t) dt + sigma * dW_t
        """
        x = np.asarray(spread_series, dtype=float)
        n = len(x)
        if n < 10 or np.var(x) < 1e-12:
            return {
                "is_stationary": False,
                "theta": 0.0,
                "half_life_days": 999.0,
                "mu": float(np.mean(x)) if n > 0 else 0.0,
                "sigma": 0.0,
                "sigma_eq": 0.0
            }

        x_lag = x[:-1]
        x_curr = x[1:]

        # 迴歸 X_t = a + b * X_{t-1} + eta
        b, a, _, _, _ = stats.linregress(x_lag, x_curr)

        if np.isnan(b) or b >= 0.9999 or b <= 0.0:
            return {
                "is_stationary": False,
                "theta": 0.0,
                "half_life_days": 999.0,
                "mu": float(np.mean(x)),
                "sigma": 0.0,
                "sigma_eq": float(np.std(x))
            }

        residuals = x_curr - (a + b * x_lag)
        sigma_eta_sq = float(np.var(residuals))

        theta = -math.log(b) / self.dt
        mu = a / (1.0 - b)
        sigma = math.sqrt(sigma_eta_sq * (-2.0 * math.log(b)) / (self.dt * (1.0 - b ** 2)))
        sigma_eq = math.sqrt(sigma_eta_sq / (1.0 - b ** 2))
        half_life_days = (math.log(2.0) / theta) * 252.0

        return {
            "is_stationary": True,
            "theta": round(float(theta), 4),
            "half_life_days": round(float(half_life_days), 2),
            "mu": round(float(mu), 4),
            "sigma": round(float(sigma), 4),
            "sigma_eq": round(float(sigma_eq), 4)
        }

    def backtest_pair(
        self,
        prices_y: np.ndarray,
        prices_x: np.ndarray,
        symbol_y: str = "ASSET_A",
        symbol_x: str = "ASSET_B",
        adv_y: Optional[float] = None,
        adv_x: Optional[float] = None,
        vol_y: Optional[float] = None,
        vol_x: Optional[float] = None,
        initial_capital: float = 10_000_000.0
    ) -> Dict[str, Any]:
        """
        執行全功能配對交易回測 (含 OU 動態門檻與真實摩擦力)
        """
        y = np.asarray(prices_y, dtype=float)
        x = np.asarray(prices_x, dtype=float)
        n = min(len(y), len(x))
        if n < 60:
            return {"error": "Insufficient historical data for pairs backtest"}

        y = y[:n]
        x = x[:n]

        # 動態計算實證日報酬波動率與 ADV (拒絕硬編碼常數假數據)
        if vol_y is None or vol_y <= 0:
            vol_y = float(np.std(np.diff(y) / y[:-1])) if len(y) >= 2 else 0.02
        if vol_x is None or vol_x <= 0:
            vol_x = float(np.std(np.diff(x) / x[:-1])) if len(x) >= 2 else 0.02

        if adv_y is None or adv_y <= 0:
            adv_y = 1_000_000.0
            try:
                from core.data_provider import DataProvider
                kl = DataProvider.get_kline(symbol_y, days=20)
                if kl and kl.volumes:
                    v_win = [float(v) for v in kl.volumes[-20:] if v and float(v) > 0]
                    if v_win:
                        adv_y = float(sum(v_win) / len(v_win))
            except Exception:
                pass

        if adv_x is None or adv_x <= 0:
            adv_x = 1_000_000.0
            try:
                from core.data_provider import DataProvider
                kl = DataProvider.get_kline(symbol_x, days=20)
                if kl and kl.volumes:
                    v_win = [float(v) for v in kl.volumes[-20:] if v and float(v) > 0]
                    if v_win:
                        adv_x = float(sum(v_win) / len(v_win))
            except Exception:
                pass

        # 檢驗協整與計算初始價差
        coint_res = self.engle_granger_test(y[:n // 2], x[:n // 2])
        beta = coint_res["beta"]
        alpha = coint_res["alpha"]

        spread = y - (alpha + beta * x)
        ou_calib = self.calibrate_ou_process(spread[:n // 2])

        mu = ou_calib.get("mu", 0.0)
        sigma_eq = max(ou_calib.get("sigma_eq", 1.0), 1e-4)
        t_half = float(ou_calib.get("half_life_days", 999.0))

        # 動態閥值
        z_entry = max(1.20, min(2.50, 1.35 + 0.04 * t_half))
        z_exit = 0.15
        z_stop = z_entry + 1.50
        max_holding_bars = int(min(60, math.ceil(2.5 * max(t_half, 2.0))))

        z_scores = (spread - mu) / sigma_eq

        position = 0  # 1: Long Spread (Buy Y, Short X), -1: Short Spread (Short Y, Buy X), 0: Flat
        holding_bars = 0
        entry_idx = 0
        entry_cost = 0.0
        trade_log = []
        equity_curve = [initial_capital]
        current_capital = initial_capital

        shares_y = 0.0
        shares_x = 0.0

        # 僅於樣本外區間 (n//2 .. n-1) 進行回測，杜絕校準期內前視偏差
        start_bar = max(1, n // 2)
        for i in range(start_bar, n):
            z = z_scores[i]
            p_y = y[i]
            p_x = x[i]

            # 檢查平倉條件
            if position != 0:
                holding_bars += 1
                should_exit = False
                exit_reason = ""

                if abs(z) <= z_exit:
                    should_exit = True
                    exit_reason = "mean_reversion"
                elif abs(z) >= z_stop:
                    should_exit = True
                    exit_reason = "stop_loss"
                elif holding_bars >= max_holding_bars:
                    should_exit = True
                    exit_reason = "time_stop"

                if should_exit:
                    # 計算平倉摩擦力
                    # 若 position == 1: 買 Y 空 X。平倉時賣出 Y (普通股賣出無借券費)，買回 X (X 是放空借券部位，計借券費)
                    if position == 1:
                        cost_y = self.friction_engine.evaluate_order_cost(
                            InstrumentType.STOCK, True, p_y, shares_y, adv_y, vol_y, holding_days=0
                        )
                        cost_x = self.friction_engine.evaluate_order_cost(
                            InstrumentType.STOCK, False, p_x, shares_x, adv_x, vol_x
                        )
                        # 補計 X 借券費:
                        sbl_x = (shares_x * x[entry_idx]) * (self.friction_engine.sbl_annual_rate / 365.0) * holding_bars
                        gross_pnl = (shares_y * p_y - shares_x * p_x) - (shares_y * y[entry_idx] - shares_x * x[entry_idx]) - sbl_x
                    else:
                        # position == -1: 空 Y 買 X。平倉時買回 Y (Y 是放空借券部位，計借券費)，賣出 X (普通股賣出無借券費)
                        cost_y = self.friction_engine.evaluate_order_cost(
                            InstrumentType.STOCK, False, p_y, shares_y, adv_y, vol_y
                        )
                        cost_x = self.friction_engine.evaluate_order_cost(
                            InstrumentType.STOCK, True, p_x, shares_x, adv_x, vol_x, holding_days=0
                        )
                        # 補計 Y 借券費:
                        sbl_y = (shares_y * y[entry_idx]) * (self.friction_engine.sbl_annual_rate / 365.0) * holding_bars
                        gross_pnl = (shares_x * p_x - shares_y * p_y) - (shares_x * x[entry_idx] - shares_y * y[entry_idx]) - sbl_y

                    exit_cost = cost_y["total_friction"] + cost_x["total_friction"]
                    total_cost = entry_cost + exit_cost
                    net_pnl = gross_pnl - total_cost
                    # entry_cost 已於開倉時自 current_capital 扣除，此處僅扣除平倉成本 exit_cost
                    pre_trade_capital = current_capital + entry_cost
                    current_capital += (gross_pnl - exit_cost)

                    trade_log.append({
                        "entry_bar": entry_idx,
                        "exit_bar": i,
                        "holding_bars": holding_bars,
                        "position_type": "long_spread" if position == 1 else "short_spread",
                        "exit_reason": exit_reason,
                        "gross_pnl": round(gross_pnl, 2),
                        "total_cost": round(total_cost, 2),
                        "net_pnl": round(net_pnl, 2),
                        "return_pct": round((net_pnl / max(pre_trade_capital, 1.0)) * 100.0, 4)
                    })
                    position = 0
                    holding_bars = 0
                    entry_cost = 0.0

            # 檢查開倉條件 (嚴格遵守單腿 20% 資金硬上限與價差空間正確對沖比 shares_x = shares_y * |beta|)
            if position == 0:
                if z <= -z_entry:
                    # Long Spread: 買 Y，空 X
                    position = 1
                    entry_idx = i
                    holding_bars = 0
                    alloc_per_leg = current_capital * 0.20
                    max_y_by_y = math.floor(alloc_per_leg / max(p_y, 1e-6))
                    max_y_by_x = math.floor(alloc_per_leg / max(abs(beta) * p_x, 1e-6))
                    shares_y = max(1.0, min(max_y_by_y, max_y_by_x))
                    shares_x = max(1.0, math.floor(shares_y * abs(beta)))
                    cost_y = self.friction_engine.evaluate_order_cost(InstrumentType.STOCK, False, p_y, shares_y, adv_y, vol_y)
                    cost_x = self.friction_engine.evaluate_order_cost(InstrumentType.STOCK, True, p_x, shares_x, adv_x, vol_x, holding_days=0, is_short=True)
                    entry_cost = cost_y["total_friction"] + cost_x["total_friction"]
                    current_capital -= entry_cost

                elif z >= z_entry:
                    # Short Spread: 空 Y，買 X
                    position = -1
                    entry_idx = i
                    holding_bars = 0
                    alloc_per_leg = current_capital * 0.20
                    max_y_by_y = math.floor(alloc_per_leg / max(p_y, 1e-6))
                    max_y_by_x = math.floor(alloc_per_leg / max(abs(beta) * p_x, 1e-6))
                    shares_y = max(1.0, min(max_y_by_y, max_y_by_x))
                    shares_x = max(1.0, math.floor(shares_y * abs(beta)))
                    cost_y = self.friction_engine.evaluate_order_cost(InstrumentType.STOCK, True, p_y, shares_y, adv_y, vol_y, holding_days=0, is_short=True)
                    cost_x = self.friction_engine.evaluate_order_cost(InstrumentType.STOCK, False, p_x, shares_x, adv_x, vol_x)
                    entry_cost = cost_y["total_friction"] + cost_x["total_friction"]
                    current_capital -= entry_cost

            # 逐日盯市 (Mark-To-Market) 計算未實現損益更新 equity_curve
            if position != 0:
                if position == 1:
                    # Long Y, Short X
                    sbl_x = (shares_x * x[entry_idx]) * (self.friction_engine.sbl_annual_rate / 365.0) * holding_bars
                    unrealized_pnl = (shares_y * (p_y - y[entry_idx])) - (shares_x * (p_x - x[entry_idx])) - sbl_x
                else:
                    # Short Y, Long X
                    sbl_y = (shares_y * y[entry_idx]) * (self.friction_engine.sbl_annual_rate / 365.0) * holding_bars
                    unrealized_pnl = (shares_x * (p_x - x[entry_idx])) - (shares_y * (p_y - y[entry_idx])) - sbl_y
                equity_curve.append(current_capital + unrealized_pnl)
            else:
                equity_curve.append(current_capital)

        # 績效統計
        returns = np.diff(equity_curve) / np.array(equity_curve[:-1])
        total_pnl = current_capital - initial_capital
        total_return_pct = (total_pnl / initial_capital) * 100.0
        ann_return = total_return_pct * (252.0 / max(n, 1))

        daily_std = float(np.std(returns)) if len(returns) > 0 else 0.01
        sharpe_ratio = (float(np.mean(returns)) / max(daily_std, 1e-12)) * math.sqrt(252.0)

        # 最大回撤
        eq = np.array(equity_curve)
        peak = np.maximum.accumulate(eq)
        drawdown = (eq - peak) / peak
        max_drawdown_pct = float(np.min(drawdown)) * 100.0

        win_trades = [t for t in trade_log if t["net_pnl"] > 0]
        win_rate = (len(win_trades) / len(trade_log) * 100.0) if len(trade_log) > 0 else 0.0

        return {
            "pair": f"{symbol_y} vs {symbol_x}",
            "cointegration": {
                "is_cointegrated": coint_res["is_cointegrated"],
                "beta": coint_res["beta"],
                "adf_t_stat": coint_res["adf_t_stat"],
                "p_value": coint_res["p_value"]
            },
            "ou_calibration": ou_calib,
            "thresholds": {
                "z_entry": round(z_entry, 3),
                "z_exit": round(z_exit, 3),
                "z_stop": round(z_stop, 3),
                "max_holding_bars": max_holding_bars
            },
            "performance": {
                "initial_capital": initial_capital,
                "final_equity": round(current_capital, 2),
                "total_pnl": round(total_pnl, 2),
                "total_return_pct": round(total_return_pct, 2),
                "annualized_return_pct": round(ann_return, 2),
                "sharpe_ratio": round(sharpe_ratio, 3),
                "max_drawdown_pct": round(max_drawdown_pct, 2),
                "total_trades": len(trade_log),
                "win_rate_pct": round(win_rate, 2)
            },
            "trade_log": trade_log[:20]
        }

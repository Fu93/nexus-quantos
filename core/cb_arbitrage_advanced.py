"""
[T-Terminal Institutional Engine: Phase 3]
Advanced Convertible Bond Greeks & Delta-Neutral Convexity Arbitrage Engine
(台股可轉債進階 Greeks 敏感度與 Delta 中性凸性套利引擎)
Zero-Emoji Compliance: Standard financial notation only.
"""

from typing import Dict, Any, List, Optional
import math
import numpy as np
from scipy.stats import norm

# 2026-10-12 SSOT: 無風險利率一律取 core.macro_params, 不硬編 0.015。
from core.macro_params import RISK_FREE_RATE
from core.trading_constants import SWING_TAX_RATE, commission_rate


class AdvancedCBArbitrageEngine:
    """
    可轉債 (Convertible Bond) Black-Scholes-Merton 嵌入式美式選擇權定價、
    完整 Greeks (Delta, Gamma, Vega, Theta) 敏度分析與 Delta 中性放空避險計算器
    """

    def __init__(self, risk_free_rate: float = RISK_FREE_RATE):
        # risk_free_rate: SSOT core.macro_params.RISK_FREE_RATE (預設 1.6%, 可經 MACRO_RF 覆寫)
        self.r = float(risk_free_rate)

    def calculate_cb_greeks(
        self,
        stock_price: float,
        conversion_price: float,
        time_to_maturity_years: float,
        volatility: float = 0.30,
        cb_market_price: Optional[float] = None,
        dividend_yield: float = 0.02,
        credit_spread: float = 0.015
    ) -> Dict[str, Any]:
        """
        計算單檔可轉債之 BSM 嵌入選擇權價值與四大 Greeks 敏感度
        """
        S = max(1.0, float(stock_price))
        K = max(1.0, float(conversion_price))
        T = max(0.01, float(time_to_maturity_years))
        sigma = max(0.05, float(volatility))
        q = float(dividend_yield)
        cs = float(credit_spread)

        # 1. 轉換平價 (Conversion Parity)
        parity = (S / K) * 100.0

        # 2. 純債底價 (Bond Floor, 折現率 = 無風險率 + 信用利差)
        discount_rate = self.r + cs
        bond_floor = 100.0 / ((1.0 + discount_rate) ** T)

        # 3. BSM 嵌入式買權公式
        d1 = (math.log(S / K) + (self.r - q + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)

        call_option_val = S * math.exp(-q * T) * norm.cdf(d1) - K * math.exp(-self.r * T) * norm.cdf(d2)
        # 每張 CB 面額 100,000 元，換股張數 multiplier = 100 / K
        option_component = (call_option_val / K) * 100.0
        theoretical_cb_price = bond_floor + option_component

        if cb_market_price is None or cb_market_price <= 0:
            cb_market_price = theoretical_cb_price

        # 4. 溢價率計算
        parity_premium_pct = ((cb_market_price - parity) / parity) * 100.0
        floor_premium_pct = ((cb_market_price - bond_floor) / bond_floor) * 100.0

        # 5. Greeks 計算
        # Delta: 對現股價格之敏感度
        delta = float(math.exp(-q * T) * norm.cdf(d1))

        # Gamma: Delta 對現股價格之變動率 (凸性)
        gamma = float((math.exp(-q * T) * norm.pdf(d1)) / (S * sigma * math.sqrt(T)))

        # Vega: 對隱含波動率之敏感度 (1% 波動率變動對應之 CB 價格變動)
        vega = float((S * math.exp(-q * T) * norm.pdf(d1) * math.sqrt(T)) / 100.0)

        # Theta: 每日時間價值流逝 (Time Decay per day)
        term1 = -(S * sigma * math.exp(-q * T) * norm.pdf(d1)) / (2.0 * math.sqrt(T))
        term2 = -self.r * K * math.exp(-self.r * T) * norm.cdf(d2)
        term3 = q * S * math.exp(-q * T) * norm.cdf(d1)
        theta_annual = term1 + term2 + term3
        theta_daily = float(theta_annual / 250.0)

        # 每百元面額可轉債換股乘數 (100 / K) 對應之債券層級 Greeks
        conv_ratio_per_100 = 100.0 / K
        return {
            "stock_price": round(S, 2),
            "conversion_price": round(K, 2),
            "time_to_maturity_years": round(T, 2),
            "volatility_pct": round(sigma * 100.0, 1),
            "conversion_parity": round(parity, 2),
            "bond_floor": round(bond_floor, 2),
            "cb_market_price": round(cb_market_price, 2),
            "theoretical_price": round(theoretical_cb_price, 2),
            "parity_premium_pct": round(parity_premium_pct, 2),
            "floor_premium_pct": round(floor_premium_pct, 2),
            "greeks": {
                "delta": round(delta, 4),
                "gamma": round(gamma, 5),
                "vega": round(vega, 4),
                "theta_daily": round(theta_daily, 4),
                "bond_delta": round(delta * conv_ratio_per_100, 5),
                "bond_gamma": round(gamma * conv_ratio_per_100, 6),
                "bond_vega": round(vega * conv_ratio_per_100, 4),
                "bond_theta_daily": round(theta_daily * conv_ratio_per_100, 4),
            }
        }

    def compute_delta_neutral_hedge_plan(
        self,
        symbol: str,
        cb_code: str,
        holding_cb_bonds: int = 10,
        stock_price: float = 100.0,
        conversion_price: float = 95.0,
        time_to_maturity_years: float = 2.0,
        volatility: float = 0.30
    ) -> Dict[str, Any]:
        """
        計算 Delta 中性動態避險計劃與 Gamma 凸性套利損益矩陣
        holding_cb_bonds: 持有可轉債張數 (每張面額 100,000 元)
        """
        greeks_res = self.calculate_cb_greeks(
            stock_price=stock_price,
            conversion_price=conversion_price,
            time_to_maturity_years=time_to_maturity_years,
            volatility=volatility
        )

        delta = greeks_res["greeks"]["delta"]
        gamma = greeks_res["greeks"]["gamma"]
        K = greeks_res["conversion_price"]
        S = greeks_res["stock_price"]

        # 每張 CB 可轉換為多少股現股 (Shares per bond)
        shares_per_bond = 100000.0 / K

        # 總潛在轉換股數
        total_convertible_shares = holding_cb_bonds * shares_per_bond

        # 達到 Delta 中性需借券放空的現股股數 (Short Shares)
        target_short_shares = int(round(total_convertible_shares * delta))
        target_short_lots = int(target_short_shares // 1000)
        odd_short_shares = int(target_short_shares % 1000)

        # 依臺灣證券交易所 (TWSE) 規定：零股交易不得為融資融券或借券賣出。
        # 因此實盤放空避險必須以「整張」(1,000 股) 執行，剩餘零股無法在現貨融券/借券放空，構成殘差未避險 Delta
        executable_short_shares = target_short_lots * 1000
        residual_unhedged_shares = odd_short_shares

        # 法定交易摩擦成本：現股放空賣出 0.30% 證交稅 + 現股開平倉雙邊手續費 + CB 買賣手續費 + 30 日借券費 (約 3.0% 年化)
        eff_comm = commission_rate()
        short_notional = executable_short_shares * S
        cb_notional = holding_cb_bonds * 100000.0 * (greeks_res["cb_market_price"] / 100.0)
        short_tax_twd = short_notional * SWING_TAX_RATE
        short_comm_twd = short_notional * (2.0 * eff_comm)
        cb_comm_twd = cb_notional * (2.0 * 0.001)  # CB 集中市場手續費上限千分之一
        sbl_borrow_30d_twd = short_notional * (0.03 * 30.0 / 365.0)
        total_friction_twd = round(short_tax_twd + short_comm_twd + cb_comm_twd + sbl_borrow_30d_twd, 0)

        # 凸性情境模擬 (現股波動 +/- 5% 與 +/- 10% 時之避險組合淨損益，嚴格扣除法定稅費與借券成本)
        scenarios = []
        shifts = [-0.10, -0.05, 0.0, 0.05, 0.10]
        for shift in shifts:
            new_s = S * (1.0 + shift)
            # CB 價格變動估計 (Taylor 展開: Delta * dS + 0.5 * Gamma * dS^2)
            ds = new_s - S
            # 依可轉債換股比例 shares_per_bond = 100,000 / K 嚴格計算權益部位台幣損益
            cb_pnl_twd = total_convertible_shares * (delta * ds + 0.5 * gamma * (ds ** 2))

            # 現股放空部位損益 (以實盤可執行整張股數計算: Short Stock PnL = -Executable Shares * dS)
            stock_short_pnl_twd = -executable_short_shares * ds

            gross_hedged_pnl = round(cb_pnl_twd + stock_short_pnl_twd, 0)
            net_hedged_pnl = round(gross_hedged_pnl - total_friction_twd, 0)
            scenarios.append({
                "price_shock_pct": f"{shift * 100:+.0f}%",
                "simulated_stock_price": round(new_s, 2),
                "cb_leg_pnl_twd": round(cb_pnl_twd, 0),
                "stock_short_leg_pnl_twd": round(stock_short_pnl_twd, 0),
                "gross_portfolio_pnl_twd": gross_hedged_pnl,
                "friction_cost_twd": total_friction_twd,
                "net_portfolio_pnl_twd": net_hedged_pnl
            })

        return {
            "symbol": symbol,
            "cb_code": cb_code,
            "holding_cb_bonds": holding_cb_bonds,
            "delta": delta,
            "gamma": gamma,
            "shares_per_bond": round(shares_per_bond, 1),
            "target_short_shares": target_short_shares,
            "target_short_lots": target_short_lots,
            "executable_short_shares": executable_short_shares,
            "odd_short_shares": odd_short_shares,
            "residual_unhedged_shares": residual_unhedged_shares,
            "regulatory_short_constraint": (
                "依 TWSE 規定零股不得融券或借券賣出，實盤放空避險委託必須向下取整至整張 (1,000 股)；"
                f"殘差 {residual_unhedged_shares} 股無法借券放空，需透過個股期貨或台指期進行微型 Delta 補償。"
            ),
            "hedge_ratio_pct": round(delta * 100.0, 2),
            "greeks_summary": greeks_res,
            "convexity_scenarios": scenarios,
            "comment": (
                f"持有 {holding_cb_bonds} 張 {cb_code}（Delta={delta:.3f}），"
                f"實盤應借券放空整股 {target_short_lots} 張 ({executable_short_shares:,} 股)；"
                f"殘差零股 {residual_unhedged_shares} 股因台股法規限制不得放空；"
                f"正向 Gamma (+{gamma:.4f}) 賦予波動度收割 (Volatility Harvesting) 與非對稱凸性收益。"
            )
        }

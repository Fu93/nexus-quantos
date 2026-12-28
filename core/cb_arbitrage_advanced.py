"""European conversion-option sensitivities, per 100 par and per NTD 100,000 face.

This is a scenario model. It ignores issuer calls, investor puts, conversion
windows, default, coupons and liquidity. A model value is never a market quote.
"""
import math

from core.macro_params import RISK_FREE_RATE
from core.trading_constants import (
    CONVERTIBLE_BOND_FEE_RATE as CB_FEE,
    CONVERTIBLE_BOND_TAX_RATE, MIN_COMMISSION_TWD, SWING_TAX_RATE, commission_rate,
)

FACE = 100_000
BORROW_RATE = 0.03


def _number(value, name, low=0.0001, high=1e7):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"Invalid {name}")
    return float(value)


def _cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


def _option(s, k, t, sigma, r, q):
    """Unrounded European call and derivatives per underlying share."""
    root = math.sqrt(t)
    dq, dr = math.exp(-q * t), math.exp(-r * t)
    d1 = (math.log(s / k) + (r - q + 0.5 * sigma * sigma) * t) / (sigma * root)
    d2 = d1 - sigma * root
    density = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    delta = dq * _cdf(d1)
    strike_leg = k * dr * _cdf(d2)
    value = max(0.0, s * delta - strike_leg)
    gamma = dq * density / (s * sigma * root)
    vega = s * dq * density * root / 100
    theta = (-s * sigma * dq * density / (2 * root) - r * strike_leg + q * s * delta) / 365
    return value, delta, gamma, vega, theta


def _costs(short, cover, entry, exit_value, days):
    from core.oms.settlements import twse_charge

    def fee(amount):
        return twse_charge(amount, commission_rate(), MIN_COMMISSION_TWD) if amount else 0.0

    return {
        "stock_commission": round(fee(short) + fee(cover), 2),
        "stock_sell_tax": twse_charge(short, SWING_TAX_RATE),
        "borrow": twse_charge(short, BORROW_RATE * days / 365),
        "cb_commission": round(twse_charge(entry, CB_FEE) + twse_charge(exit_value, CB_FEE), 2),
        "cb_sell_tax": twse_charge(exit_value, CONVERTIBLE_BOND_TAX_RATE),
    }


class AdvancedCBArbitrageEngine:
    def __init__(self, risk_free_rate=RISK_FREE_RATE):
        self.r = _number(risk_free_rate, "risk-free rate", -0.1, 0.5)

    def calculate_cb_greeks(
        self, stock_price, conversion_price, time_to_maturity_years, volatility=0.30,
        cb_market_price=None, dividend_yield=0.02, credit_spread=0.015,
    ):
        """Vega is per volatility point. Theta is per calendar day, ACT/365."""
        s = _number(stock_price, "stock price")
        k = _number(conversion_price, "conversion price")
        t = _number(time_to_maturity_years, "maturity", 1 / 365, 50)
        sigma = _number(volatility, "volatility", 0.0001, 5)
        q = _number(dividend_yield, "dividend yield", 0, 1)
        spread = _number(credit_spread, "credit spread", 0, 1)
        price = None if cb_market_price is None else _number(cb_market_price, "bond price")
        parity = s / k * 100
        floor = 100 * math.exp(-(self.r + spread) * t)
        option, delta, gamma, vega, theta = _option(s, k, t, sigma, self.r, q)
        scale = 100 / k
        return {
            "model": "EUROPEAN_CALL_ZERO_COUPON",
            "stock_price": s, "conversion_price": k, "time_to_maturity_years": t,
            "volatility_pct": sigma * 100, "risk_free_rate_pct": self.r * 100,
            "dividend_yield_pct": q * 100, "credit_spread_pct": spread * 100,
            "conversion_parity": round(parity, 6), "bond_floor": round(floor, 6),
            "cb_market_price": price, "theoretical_price": round(floor + option * scale, 6),
            "parity_premium_pct": round(100 * (price / parity - 1), 6) if price else None,
            "floor_premium_pct": round(100 * (price / floor - 1), 6) if price else None,
            "greeks": {
                "delta": delta, "gamma": gamma, "vega": vega, "theta_daily": theta,
                "bond_delta": delta * scale, "bond_gamma": gamma * scale,
                "bond_vega": vega * scale,
                # As maturity approaches the discounted face amount accretes.
                "floor_theta_daily": (self.r + spread) * floor / 365,
                "bond_theta_daily": theta * scale + (self.r + spread) * floor / 365,
            },
        }

    def compute_delta_neutral_hedge_plan(
        self, symbol, cb_code, holding_cb_bonds=10, stock_price=None, conversion_price=None,
        time_to_maturity_years=2.0, volatility=0.30, *, cb_market_price=None,
        dividend_yield=0.02, credit_spread=0.015,
    ):
        """Reprice constant-time shocks and deduct a separately disclosed fee budget."""
        if type(holding_cb_bonds) is not int or not 1 <= holding_cb_bonds <= 100_000:
            raise ValueError("Invalid bond count")
        base = self.calculate_cb_greeks(
            stock_price, conversion_price, time_to_maturity_years, volatility,
            cb_market_price, dividend_yield, credit_spread,
        )
        s, k, t = stock_price, conversion_price, time_to_maturity_years
        delta = base["greeks"]["delta"]
        shares = FACE / k
        exposure = holding_cb_bonds * shares * delta
        if max(exposure * s, holding_cb_bonds * FACE) > 1e12:
            raise ValueError("Position outside model range")
        lots = math.floor(exposure / 1000)
        short = lots * 1000
        remainder = math.floor(exposure) - short
        scale = FACE * holding_cb_bonds / 100
        floor = 100 * math.exp(-(self.r + credit_spread) * t)
        borrow_days = min(30, math.floor(365 * t + 1e-9))

        def mark(spot):
            option = _option(spot, k, t, volatility, self.r, dividend_yield)[0]
            return (floor + option * 100 / k) * scale

        entry = mark(s)
        scenarios = []
        for shock in (-10, -5, 0, 5, 10):
            new_s = s * (1 + shock / 100)
            exit_value = mark(new_s)
            cb_pnl = round(exit_value - entry, 2)
            short_pnl = round(-short * (new_s - s), 2)
            gross = round(cb_pnl + short_pnl, 2)
            costs = _costs(short * s, short * new_s, entry, exit_value, borrow_days)
            friction = round(sum(costs.values()), 2)
            scenarios.append({
                "price_shock_pct": f"{shock:+d}%", "simulated_stock_price": round(new_s, 6),
                "cb_leg_pnl_twd": cb_pnl, "stock_short_leg_pnl_twd": short_pnl,
                "gross_portfolio_pnl_twd": gross, "charges_twd": costs,
                "friction_cost_twd": friction, "net_portfolio_pnl_twd": round(gross - friction, 2),
            })
        return {
            "symbol": symbol, "cb_code": cb_code, "holding_cb_bonds": holding_cb_bonds,
            "face_twd": FACE, "delta": delta, "gamma": base["greeks"]["gamma"],
            "shares_per_bond": shares, "delta_shares": exposure,
            "target_short_shares": math.floor(exposure), "target_short_lots": lots,
            "executable_short_shares": short, "odd_short_shares": remainder,
            "odd_lot_remainder": remainder, "residual_unhedged_shares": exposure - short,
            "hedge_ratio_pct": round(100 * short / exposure, 4) if exposure else None,
            "greeks_summary": base, "convexity_scenarios": scenarios,
            "cost_model": {
                "basis": "CONSTANT_TIME_MODEL_MARKS", "borrow_days": borrow_days,
                "annual_borrow_pct": BORROW_RATE * 100, "cb_fee_pct": CB_FEE * 100,
                "cb_sell_tax_pct": CONVERTIBLE_BOND_TAX_RATE * 100,
                "stock_fee_pct": commission_rate() * 100, "min_stock_fee_twd": MIN_COMMISSION_TWD,
                "stock_sell_tax_pct": SWING_TAX_RATE * 100,
            },
            "regulatory_short_constraint": "整張敏感度試算，未驗證可借數量或交易資格。",
            "comment": "依簡化模型重估股價變動，扣除假設成本。未計流動性、信用事件及提前贖回。",
        }

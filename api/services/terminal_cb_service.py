"""A dated convertible quotation or an explicit, separately labelled scenario."""
from datetime import date

from fastapi import HTTPException

from core.cb_arbitrage_advanced import AdvancedCBArbitrageEngine
from core.convertible_bond_engine import ConvertibleBondEngine, symbol


class TerminalCBService:
    @staticmethod
    def get_convertible_bonds(code):
        code = symbol(code)
        engine = ConvertibleBondEngine()
        rows = engine.get_cbs_for_underlying(code)
        close = engine.latest_spot(code)
        return {
            "status": "success" if rows or close else "DATA_UNAVAILABLE", "code": code,
            "count": len(rows), "convertible_bonds": rows, "reference_close": close,
            "reason": None if rows else engine.reason or "NO_MATCHING_PAIR",
        }

    @staticmethod
    def get_market_dashboard():
        return ConvertibleBondEngine().get_market_cb_dashboard()

    @staticmethod
    def compute_cb_greeks(
        code, cb_code=None, conversion_price=None, holding_cb_bonds=10, volatility=0.30,
        maturity_date=None, reference_price=None, quote_date=None, dividend_yield=0.02,
        credit_spread=0.015,
    ):
        code = symbol(code)
        engine = ConvertibleBondEngine()
        manual = any(v is not None for v in (conversion_price, maturity_date, reference_price))
        if manual:
            if cb_code is not None or conversion_price is None or type(maturity_date) is not date:
                raise ValueError("A scenario requires a conversion price and maturity, without an issue ID")
            if reference_price is not None and (type(reference_price) not in (int, float)
                                                or not 0.0001 <= reference_price <= 1e7):
                raise ValueError("Invalid scenario price")
            close = engine.latest_spot(code)
            if not close:
                raise HTTPException(404, "No dated local close")
            day, spot, price = date.fromisoformat(close["date"]), close["close"], None
        else:
            rows = engine.get_cbs_for_underlying(code)
            if cb_code is not None:
                rows = [row for row in rows if row["cb_code"] == cb_code.strip().upper()]
            if not rows:
                raise HTTPException(404, "No matching dated convertible quote")
            if len(rows) != 1:
                raise HTTPException(409, "Select one convertible issue")
            row, = rows
            cb_code, conversion_price = row["cb_code"], row["conversion_price"]
            spot, price = row["spot_price"], row["cb_market_price"]
            day, maturity_date = date.fromisoformat(row["quote_date"]), date.fromisoformat(row["maturity_date"])
        if quote_date is not None and day != quote_date:
            raise HTTPException(409, "The underlying observation has changed. Reload the data.")
        days = (maturity_date - day).days
        plan = AdvancedCBArbitrageEngine().compute_delta_neutral_hedge_plan(
            code, cb_code, holding_cb_bonds, spot, conversion_price, days / 365, volatility,
            cb_market_price=price, dividend_yield=dividend_yield, credit_spread=credit_spread,
        )
        plan.update(
            basis="SCENARIO" if manual else "PAIRED_CLOSE",
            quote_date=day.isoformat(), maturity_date=maturity_date.isoformat(), days_to_maturity=days,
            scenario_price=reference_price,
            scenario_premium_pct=round(100 * (reference_price / (100 * spot / conversion_price) - 1), 6)
            if reference_price is not None else None,
        )
        if not manual:
            # Preserve evidence in the download even when the simple model
            # ignores specific windows and coupons.
            plan["observation"] = row
        return {"status": "success", "data": plan}

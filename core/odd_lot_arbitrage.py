"""Indicative board-lot, odd-lot and single-stock futures spread estimates.

Quotes on different books need not be contemporaneous or executable. Cost
estimates use one commission minimum per leg and exclude slippage and funding.
The five-second auction assumption is for the 2026 Taiwan market snapshot.
"""
from __future__ import annotations

import logging
import math
from typing import Any, Optional

from core.trading_constants import INDEX_FUTURES_TAX_RATE, STATUTORY_COMMISSION_RATE, sell_tax_rate

logger = logging.getLogger(__name__)


def _price(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if price > 0 and math.isfinite(price) else None


def _board_quote(code: str, rejected: list[dict]) -> tuple[float | None, str]:
    from core.market_streamer import (
        PROVENANCE_LIVE, PROVENANCE_SIMULATED, PROVENANCE_SNAPSHOT,
        get_order_book, snapshot_provenance,
    )

    try:
        snap = get_order_book(code).get_snapshot()
        provenance = snapshot_provenance(snap)
        if provenance == PROVENANCE_SIMULATED:
            logger.warning("REJECTED_SIMULATED_MARKET_DATA consumer=odd_lot_arbitrage symbol=%s", code)
            rejected.append({
                "consumer": "odd_lot_arbitrage", "symbol": code, "source": "SIMULATED",
                "reason": "simulated order book cannot supply lot_price",
            })
        elif provenance in (PROVENANCE_LIVE, PROVENANCE_SNAPSHOT):
            price = _price(snap.get("current_price"))
            if price is not None:
                return price, "LIVE_ORDER_BOOK" if provenance == PROVENANCE_LIVE else "EOD_SNAPSHOT"
    except (OSError, ValueError, TypeError, LookupError) as exc:
        logger.debug("Board quote unavailable for %s: %s", code, exc)

    from core.data_provider import DataProvider

    try:
        bars = DataProvider.get_kline(code, days=1)
        price = _price(bars.closes[-1]) if bars and len(bars.closes) else None
        if price is not None:
            return price, "EOD_CLOSE"
    except (OSError, ValueError, TypeError, LookupError) as exc:
        logger.debug("Board close unavailable for %s: %s", code, exc)
    return None, "DATA_UNAVAILABLE"


class OddLotArbitrageEngine:
    """Research-only estimates for an existing inventory, in TWD."""

    def __init__(self, broker_discount: float = 0.28, min_fee_twd: float = 1.0):
        self.broker_discount = float(broker_discount)
        self.min_fee_twd = float(min_fee_twd)
        if not 0 <= self.broker_discount <= 1 or not math.isfinite(self.min_fee_twd) or self.min_fee_twd < 0:
            raise ValueError("Invalid commission multiplier or minimum")
        self.standard_fee_rate = STATUTORY_COMMISSION_RATE
        self.effective_fee_rate = self.standard_fee_rate * self.broker_discount

    def _fee(self, turnover: float) -> float:
        return max(self.min_fee_twd, turnover * self.effective_fee_rate)

    def calculate_arbitrage_spread(
        self,
        symbol: str,
        lot_price: Optional[float] = None,
        odd_price: Optional[float] = None,
        shares: int = 1000,
    ) -> dict[str, Any]:
        code = str(symbol).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        if type(shares) is not int or shares <= 0:
            raise ValueError("Enter a positive whole number of shares")
        if any(value is not None and _price(value) is None for value in (lot_price, odd_price)):
            raise ValueError("Supplied prices must be positive and finite")
        rejected: list[dict] = []
        board, source = _board_quote(code, rejected) if lot_price is None else (float(lot_price), "caller")
        odd = _price(odd_price)
        tax_rate = sell_tax_rate(code)
        base = {
            "symbol": code,
            "shares": shares,
            "matching_cycle": "5_SECOND_CALL_AUCTION",
            "lot_price": board,
            "lot_price_source": source,
            "odd_price": odd,
            "odd_price_source": "caller" if odd is not None else "DATA_UNAVAILABLE",
            "rejected_sources": rejected,
            "day_trading_eligible": False,
            "inventory_required": True,
            "settlement_constraint": "零股不得現沖。賣出需有可交割庫存，兩個市場的價格與成交時間可能不同。",
        }
        rates = {"broker_discount": f"{self.broker_discount * 10:.1f}折", "sell_tax_rate": tax_rate}
        if board is None or odd is None:
            missing = [k for k, v in (("lot_price", board), ("odd_price", odd)) if v is None]
            return {
                **base, "available": False, "missing": missing,
                "price_diff_twd": None, "spread_pct": None, "spread_bps": None,
                "friction_breakdown": {
                    **rates, "effective_fee_buy_twd": None, "effective_fee_sell_twd": None,
                    "securities_tax_sell_twd": None, "total_friction_twd": None, "total_friction_bps": None,
                },
                "net_profit_twd": None, "net_spread_bps": None, "is_arbitrage_profitable": None,
                "signal": "LOT_PRICE_UNAVAILABLE" if board is None else "ODD_PRICE_UNAVAILABLE",
                "action_guidance": "整股和零股需各有一筆有效報價才能估算價差。",
            }

        buy = min(board, odd) * shares
        sell = max(board, odd) * shares
        fee_buy, fee_sell = self._fee(buy), self._fee(sell)
        tax = sell * tax_rate
        friction = round(fee_buy + fee_sell + tax, 2)
        net = round((sell - buy) - friction, 2)
        diff = odd - board
        spread_bps = diff / board * 10000
        hurdle_bps = friction / (board * shares) * 10000
        net_bps = net / (board * shares) * 10000
        if not all(map(math.isfinite, (net, spread_bps, hurdle_bps, net_bps))):
            raise ValueError("Prices outside the supported numeric range")
        if net <= 0:
            signal = "NO_ARBITRAGE_OPPORTUNITY"
        elif diff > 0:
            signal = "ODD_PREMIUM_BUY_LOT_SELL_ODD"
        else:
            signal = "ODD_DISCOUNT_BUY_ODD_SELL_LOT"
        return {
            **base, "available": True, "missing": [],
            "price_diff_twd": round(diff, 4), "spread_pct": round(spread_bps / 100, 3),
            "spread_bps": round(spread_bps, 2),
            "friction_breakdown": {
                **rates,
                "effective_fee_buy_twd": round(fee_buy, 2), "effective_fee_sell_twd": round(fee_sell, 2),
                "securities_tax_sell_twd": round(tax, 2),
                "total_friction_twd": friction, "total_friction_bps": round(hurdle_bps, 2),
            },
            "net_profit_twd": net, "net_spread_bps": round(net_bps, 2),
            "is_arbitrage_profitable": net > 0,
            "signal": signal,
            "action_guidance": (
                f"{shares:,} 股扣除估算稅費後價差 NT$ {net:,.2f}。每邊只計一次最低手續費，"
                "未計分批成交的額外費用、滑價與資金成本。"
            ),
        }

    def evaluate_market_odd_lot_radar(self, symbols: Optional[list[str]] = None) -> list[dict[str, Any]]:
        """Keep incomplete rows visible, after all priced pairs, in input order."""
        if symbols is None:
            symbols = ["2330", "2454", "2317", "2382", "2603", "3035", "2308", "2881"]

        radar = []
        for symbol in symbols:
            res = self.calculate_arbitrage_spread(symbol)
            radar.append({
                **{k: res[k] for k in (
                    "symbol", "available", "missing", "lot_price", "lot_price_source", "rejected_sources",
                    "odd_price", "odd_price_source", "spread_bps", "net_profit_twd", "net_spread_bps", "signal",
                )},
                "total_friction_bps": res["friction_breakdown"]["total_friction_bps"],
                "is_profitable": res["is_arbitrage_profitable"],
            })
        radar.sort(key=lambda row: (not row["available"], -(row["net_spread_bps"] or 0)))
        return radar

    def evaluate_ssf_hedged_arbitrage(
        self,
        symbol: str,
        odd_price: float,
        ssf_price: float,
        inventory_shares: int = 0,
        contracts: int = 1,
    ) -> dict[str, Any]:
        """Standard 2,000-share contract, cash settlement and a restored spot position.

        Both directions include the futures round trip. Assume spot is closed or
        repurchased at the reference futures price, with one tax on the spot sale.
        """
        code = str(symbol).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        if type(contracts) is not int or contracts < 1 or type(inventory_shares) is not int or inventory_shares < 0:
            raise ValueError("Invalid number of contracts or inventory shares")
        odd, future = _price(odd_price), _price(ssf_price)
        if odd is None or future is None:
            raise ValueError("Prices must be positive and finite")
        shares = contracts * 2000
        odd_turnover, ssf_turnover = odd * shares, future * shares
        premium = odd > future
        costs = {
            "odd_fee_twd": self._fee(odd_turnover),
            "spot_unwind_fee_twd": self._fee(ssf_turnover),
            "spot_tax_twd": (odd_turnover if premium else ssf_turnover) * sell_tax_rate(code),
            "futures_tax_twd": 2 * ssf_turnover * INDEX_FUTURES_TAX_RATE,
            "futures_fee_twd": 2 * contracts * 15.0,
        }
        costs = {k: round(v, 2) for k, v in costs.items()}
        friction = round(sum(costs.values()), 2)
        net = round(abs(odd_turnover - ssf_turnover) - friction, 2)
        spread = (odd - future) / future * 10000
        if not math.isfinite(net) or not math.isfinite(spread):
            raise ValueError("Prices outside the supported numeric range")
        eligible = not premium or inventory_shares >= shares
        if premium:
            signal = "SELL_ODD_BUY_SSF" if net > 0 and eligible else "UNPROFITABLE_OR_NO_INVENTORY"
        else:
            signal = "BUY_ODD_SHORT_SSF" if net > 0 else "SPREAD_BELOW_HURDLE"
        return {
            "symbol": code, "contracts": contracts, "shares": shares, "odd_price": odd, "ssf_price": future,
            "price_diff_twd": round(odd - future, 4), "spread_bps": round(spread, 2),
            "friction_breakdown": {**costs, "total_friction_twd": friction},
            "net_profit_twd": net, "is_profitable": net > 0 and eligible, "signal": signal,
            "action_guidance": (
                f"含雙邊期貨及現貨平倉稅費，估算淨價差 NT$ {net:,.2f}。尚未計入基差與滑價。"
                if eligible else "賣出零股所需庫存不足。"
            ),
            "inventory_checked": True, "inventory_sufficient": eligible, "inventory_shares": inventory_shares,
        }

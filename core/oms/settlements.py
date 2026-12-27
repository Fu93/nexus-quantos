"""Account for each paper position from flat to flat, including all entry and exit fees."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import math

from core.oms.order import OrderAction


def twse_charge(notional: float, rate: float, minimum: float = 0.) -> float:
    """Settle each Taiwan cash-equity fee once to cents, including half cents.

    A tick price times a whole number of shares is exact to cents on this
    board. Discard binary multiplication noise before applying the rate.
    Use the same amount for a reservation, cash, trade basis and receipt.
    """
    charge = Decimal(str(round(notional, 2))) * Decimal(str(rate))
    return float(max(Decimal(str(minimum)), charge).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def apply_fill(active, gate, *, symbol, action, remaining, notional, fees, reason="CLOSED", new=False):
    """Apply exactly one successful fill while the owning broker holds its account lock.

    Notional means contracts × points × multiplier for futures. Tracking the
    economic trades this way cancels initial margin and all margin releases.
    A snapshot predating this record has no trustworthy entry or partial fills.
    Its existing position is excluded until flat.
    """
    entry = action in (OrderAction.BUY, OrderAction.SHORT_SELL)
    if new and entry:
        active[symbol] = {
            "side": "LONG" if action == OrderAction.BUY else "SHORT",
            "entry_value": 0., "net": 0., "shares": 0,
        }
    trade = active.get(symbol)
    if trade is None:
        if not remaining:
            active.pop(symbol, None)
        return
    if entry:
        trade["entry_value"] += notional
    proceeds = notional if action in (OrderAction.SELL, OrderAction.SHORT_SELL) else -notional
    trade["net"] = math.fsum((trade["net"], proceeds, -fees))
    trade["shares"] = remaining
    if not remaining:
        active.pop(symbol)
        if gate is not None:
            gate.record_settled_trade(
                symbol, trade["side"], 100. * round(trade["net"], 2) / trade["entry_value"],
                exit_reason=reason,
            )


def checked_open_trades(raw, positions):
    """Validate the unfinished trade for each position before changing the account."""
    if not isinstance(raw, dict) or raw.keys() != positions.keys():
        raise ValueError("paper settlement positions differ from holdings")
    result = {}
    for symbol, row in raw.items():
        if row is None:  # Version 1 or 2 position that has never gone flat.
            result[symbol] = None
            continue
        if not isinstance(row, dict) or set(row) != {"side", "entry_value", "net", "shares"}:
            raise ValueError("incomplete paper settlement")
        pos = positions[symbol]
        if (row["side"] != pos["side"] or type(row["shares"]) is not int
                or row["shares"] != pos["shares"]):
            raise ValueError("paper settlement quantity or side mismatch")
        for field in ("net", "entry_value"):
            if type(row[field]) not in (int, float) or not math.isfinite(row[field]):
                raise ValueError("nonfinite paper settlement")
        if row["entry_value"] <= 0:
            raise ValueError("invalid paper entry value")
        result[symbol] = row.copy()
    return result

"""Dated TWSE terms. Price continuity, share conversion and cash are distinct."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP


@dataclass(frozen=True)
class CorporateAction:
    symbol: str
    effective: str
    kind: str
    prior: Decimal
    reference: Decimal
    auction: Decimal
    replacement_per_1000: Decimal
    bonus_per_1000: Decimal
    refund: Decimal
    dividend: Decimal
    subscription_per_1000: Decimal
    offer: Decimal

    def __post_init__(self):
        amounts = (self.prior, self.reference, self.auction, self.replacement_per_1000,
                   self.bonus_per_1000, self.refund, self.dividend, self.subscription_per_1000, self.offer)
        if (not self.symbol or date.fromisoformat(self.effective).isoformat() != self.effective
                or not all(isinstance(v, Decimal) and v.is_finite() and v >= 0 for v in amounts)
                or min(amounts[:4]) <= 0 or self.replacement_per_1000 > 1000):
            raise ValueError("Invalid corporate action")
        if self.kind not in ("reduction", "loss_reduction", "cash", "rights", "mixed"):
            raise ValueError("Unsupported action type")
        reducing = self.kind in ("reduction", "loss_reduction")
        if (reducing != (self.replacement_per_1000 < 1000)
                or (self.kind == "reduction") != bool(self.refund)
                or (self.kind in ("cash", "mixed") and not self.dividend)
                or (self.kind == "rights" and self.dividend)
                or (self.kind in ("rights", "mixed") and not (self.bonus_per_1000 or self.subscription_per_1000))
                or (self.kind == "cash" and (self.bonus_per_1000 or self.subscription_per_1000))
                or (self.subscription_per_1000 and not self.offer)):
            raise ValueError(f"Missing or inconsistent action terms for {self.symbol} on {self.effective}")

    @property
    def price_factor(self) -> float:
        """Convert a previous quote or risk threshold to ex-date quote units."""
        return float(self.reference / self.prior)

    @property
    def replacement(self) -> Decimal:
        return self.replacement_per_1000 / 1000

    def entitlement(self, old: Decimal) -> tuple[Decimal, Decimal, Decimal]:
        """Replacement shares, non-tradable bonus shares and a gross cash claim."""
        if not old.is_finite() or old < 0:
            raise ValueError("Invalid pre-event holding")
        return (old * self.replacement, old * self.bonus_per_1000 / 1000,
                (old * (self.refund + self.dividend)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


@dataclass
class Claim:
    """A non-spendable asset associated with one original entry and ex date."""
    symbol: str
    signal_date: str
    entry_date: str
    effective: str
    industry: str
    quantity: Decimal
    cash: Decimal
    basis: float
    entry_fee: float
    opening_value: float
    unit: int
    last_mark: str
    price: Decimal

    @property
    def value(self) -> float:
        return float((self.quantity * self.price).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))

    def rebase(self, quote):
        """Carry a restricted balance through later actions without adding a sale."""
        unit = quote.get("share_unit", 1)
        if unit != self.unit:
            self.quantity *= Decimal(int(unit)) / int(self.unit)
            self.price *= Decimal(int(self.unit)) / int(unit)
            self.unit = unit
        event = quote.get("action")
        if event:
            replacement, bonus, cash = event.entitlement(self.quantity)
            self.quantity = replacement + bonus
            self.cash += cash
            self.price = event.reference

    def record(self):
        return dict(stock_id=self.symbol, signal_date=self.signal_date, entry_date=self.entry_date,
                    effective=self.effective, shares=str(self.quantity), receivable=float(self.cash),
                    mark_value=self.value, basis=self.basis, entry_fee=self.entry_fee,
                    opening_value=self.opening_value, last_mark_date=self.last_mark, mark_price=float(self.price))

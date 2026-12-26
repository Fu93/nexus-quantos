# -*- coding: utf-8 -*-
"""
core/market_spec.py
================================================================================
Pluggable Multi-Market Statutory Microstructure Specification Registry
--------------------------------------------------------------------------------
Decouples exchange-specific taxes, regulatory levies, tick ladders, lot rules,
and settlement conventions behind a unified immutable `MarketSpec` contract:
  - TWSE / TPEx / TAIFEX (Taiwan — SSOT linked to core/trading_constants.py)
  - LSE (London Stock Exchange / UK Equities — 0.50% Buy-side SDRT + PTM levy)
  - US (NYSE / NASDAQ — RegNMS $0.01/$0.0001 tick + SEC Sec. 31 + FINRA TAF)
  - BINANCE_PERP (USDT-M Perpetual Futures — Maker/Taker tiers + 8h funding)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any, Callable, Dict, List, Optional

from core.trading_constants import (
    BROKER_MIN_COMMISSION_TWD,
    DEFAULT_BROKER_DISCOUNT,
    DAY_TRADE_TAX_RATE,
    ETF_TAX_RATE,
    INDEX_FUTURES_TAX_RATE,
    STATUTORY_COMMISSION_RATE,
    SWING_TAX_RATE,
)
from core.tick_mesh import get_tick_size as _twse_tick_size


def _lse_tick_size(price: float) -> float:
    """Simplified LSE SETS / MiFID II liquidity-band tick ladder (GBP)."""
    p = max(0.0, float(price))
    if p < 0.10:
        return 0.0001
    if p < 0.50:
        return 0.0005
    if p < 1.00:
        return 0.001
    if p < 5.00:
        return 0.002
    if p < 10.00:
        return 0.005
    if p < 50.00:
        return 0.01
    if p < 100.00:
        return 0.02
    return 0.05


def _us_tick_size(price: float) -> float:
    """US RegNMS Rule 612 tick size (USD): $0.01 at/above $1.00, $0.0001 below."""
    return 0.01 if float(price) >= 1.0 else 0.0001


def _binance_perp_tick_size(price: float) -> float:
    p = max(0.0, float(price))
    if p >= 1000.0:
        return 0.1
    if p >= 10.0:
        return 0.01
    if p >= 1.0:
        return 0.001
    return 0.0001


@dataclass(frozen=True)
class MarketSpec:
    code: str
    name: str
    currency: str
    settlement_cycle: str
    trading_days_per_year: int
    board_lot: int
    odd_lot_long_allowed: bool
    odd_lot_short_allowed: bool
    buy_tax_rate: float
    sell_tax_rate: float
    etf_sell_tax_rate: float
    day_trade_sell_tax_rate: float
    futures_two_sided_tax_rate: float
    commission_rate: float
    maker_fee_rate: float
    min_commission: float
    ptm_levy_threshold: float = 0.0
    ptm_levy_amount: float = 0.0
    finra_taf_per_share: float = 0.0
    finra_taf_cap: float = 0.0
    regulatory_reference: str = ""

    def tick_size(self, price: float, *, is_etf: bool = False, is_futures: bool = False) -> float:
        if self.code == "TWSE":
            return float(_twse_tick_size(price, is_etf=is_etf, is_futures=is_futures))
        if self.code == "LSE":
            return _lse_tick_size(price)
        if self.code == "US":
            return _us_tick_size(price)
        return _binance_perp_tick_size(price)

    def snap_price(self, price: float, is_sell: bool, *, is_etf: bool = False, is_futures: bool = False) -> float:
        t = self.tick_size(price, is_etf=is_etf, is_futures=is_futures)
        if t <= 0 or not math.isfinite(price) or price <= 0:
            return float(price)
        # Conservative adverse-selection snap: floor for sell, ceil for buy
        units = math.floor(price / t + 1e-9) if is_sell else math.ceil(price / t - 1e-9)
        return round(units * t, 6)

    def to_public_dict(self) -> Dict[str, Any]:
        return asdict(self)


MARKET_REGISTRY: Dict[str, MarketSpec] = {
    "TWSE": MarketSpec(
        code="TWSE",
        name="Taiwan Stock Exchange / TPEx / TAIFEX",
        currency="TWD",
        settlement_cycle="T+2",
        trading_days_per_year=252,
        board_lot=1000,
        odd_lot_long_allowed=True,
        odd_lot_short_allowed=False,
        buy_tax_rate=0.0,
        sell_tax_rate=SWING_TAX_RATE,
        etf_sell_tax_rate=ETF_TAX_RATE,
        day_trade_sell_tax_rate=DAY_TRADE_TAX_RATE,
        futures_two_sided_tax_rate=INDEX_FUTURES_TAX_RATE,
        commission_rate=STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT,
        maker_fee_rate=STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT,
        min_commission=BROKER_MIN_COMMISSION_TWD,
        regulatory_reference="TW Securities Transaction Tax Act Art. 2 & Futures Tax Act Art. 2",
    ),
    "LSE": MarketSpec(
        code="LSE",
        name="London Stock Exchange (UK Equities)",
        currency="GBP",
        settlement_cycle="T+2",
        trading_days_per_year=252,
        board_lot=1,
        odd_lot_long_allowed=True,
        odd_lot_short_allowed=True,
        buy_tax_rate=0.0050,  # UK Stamp Duty Reserve Tax (SDRT) 0.50% on equity purchases
        sell_tax_rate=0.0,
        etf_sell_tax_rate=0.0,
        day_trade_sell_tax_rate=0.0,
        futures_two_sided_tax_rate=0.0,
        commission_rate=0.0005,  # Institutional electronic DMA ~5 bps
        maker_fee_rate=0.0003,
        min_commission=1.50,
        ptm_levy_threshold=10_000.0,  # UK Panel on Takeovers and Mergers £1 levy > £10k
        ptm_levy_amount=1.00,
        regulatory_reference="UK Finance Act 1986 (0.50% SDRT) & Takeover Panel PTM Levy",
    ),
    "US": MarketSpec(
        code="US",
        name="US Equities (NYSE / NASDAQ)",
        currency="USD",
        settlement_cycle="T+1",
        trading_days_per_year=252,
        board_lot=1,
        odd_lot_long_allowed=True,
        odd_lot_short_allowed=True,
        buy_tax_rate=0.0,
        sell_tax_rate=0.0000278,  # SEC Section 31 fee ($27.80 per $1,000,000 notional)
        etf_sell_tax_rate=0.0000278,
        day_trade_sell_tax_rate=0.0000278,
        futures_two_sided_tax_rate=0.0,
        commission_rate=0.0002,  # Institutional DMA ~2 bps
        maker_fee_rate=0.0001,
        min_commission=1.00,
        finra_taf_per_share=0.000166,
        finra_taf_cap=8.30,
        regulatory_reference="SEC Section 31 Fee, FINRA TAF & RegNMS Rule 612",
    ),
    "BINANCE_PERP": MarketSpec(
        code="BINANCE_PERP",
        name="Binance USDT-M Perpetual Futures",
        currency="USDT",
        settlement_cycle="Continuous (8h Funding)",
        trading_days_per_year=365,
        board_lot=1,
        odd_lot_long_allowed=True,
        odd_lot_short_allowed=True,
        buy_tax_rate=0.0,
        sell_tax_rate=0.0,
        etf_sell_tax_rate=0.0,
        day_trade_sell_tax_rate=0.0,
        futures_two_sided_tax_rate=0.0,
        commission_rate=0.0005,  # Standard taker 5 bps
        maker_fee_rate=0.0002,   # Standard maker 2 bps
        min_commission=0.0,
        regulatory_reference="Binance Futures VIP0 Maker/Taker Schedule",
    ),
}


def get_market_spec(market: str) -> MarketSpec:
    key = str(market or "TWSE").strip().upper()
    aliases = {
        "TW": "TWSE",
        "TPEX": "TWSE",
        "TAIFEX": "TWSE",
        "UK": "LSE",
        "LONDON": "LSE",
        "NYSE": "US",
        "NASDAQ": "US",
        "CRYPTO": "BINANCE_PERP",
        "BINANCE": "BINANCE_PERP",
    }
    resolved = aliases.get(key, key)
    if resolved not in MARKET_REGISTRY:
        raise ValueError(f"Unsupported market spec: {market!r}. Supported: {sorted(MARKET_REGISTRY)}")
    return MARKET_REGISTRY[resolved]


def list_market_specs() -> List[Dict[str, Any]]:
    return [spec.to_public_dict() for spec in MARKET_REGISTRY.values()]


def evaluate_cross_market_cost(
    market: str,
    price: float,
    shares: float,
    is_sell: bool,
    *,
    is_etf: bool = False,
    is_day_trade: bool = False,
    is_futures: bool = False,
    is_maker: bool = False,
    commission_rate_override: Optional[float] = None,
    futures_point_value: float = 200.0,
) -> Dict[str, Any]:
    """Compute exact statutory commission, transaction tax, and exchange levies for any registered market."""
    spec = get_market_spec(market)
    px = float(price)
    qty = float(shares)
    if not math.isfinite(px) or px < 0 or not math.isfinite(qty) or qty < 0:
        raise ValueError("price and shares must be non-negative finite numbers")

    if spec.code == "TWSE" and is_futures and qty > 0.0:
        if not math.isfinite(futures_point_value) or futures_point_value <= 0:
            raise ValueError("futures_point_value must be positive and finite")
        # Support OMS convention (1 contract = 1,000 shares) as well as explicit small contract counts
        if qty >= 1000.0 and abs(qty % 1000.0) < 1e-6:
            n_contracts = max(1, int(round(qty / 1000.0)))
        else:
            n_contracts = max(1, int(round(qty)))
        notional = px * float(futures_point_value) * n_contracts
    else:
        n_contracts = 0
        notional = px * qty

    if notional <= 0.0:
        return {
            "market": spec.code,
            "currency": spec.currency,
            "notional": 0.0,
            "commission": 0.0,
            "tax": 0.0,
            "levy": 0.0,
            "total_statutory_cost": 0.0,
            "statutory_bps": 0.0,
            "tick_size": spec.tick_size(px, is_etf=is_etf, is_futures=is_futures),
            "snapped_price": px,
        }

    # 1. Commission
    if spec.code == "TWSE" and is_futures:
        commission = max(spec.min_commission, n_contracts * 50.0)
    else:
        if commission_rate_override is not None:
            fee_rate = max(0.0, float(commission_rate_override))
        else:
            fee_rate = spec.maker_fee_rate if is_maker else spec.commission_rate
        commission = max(spec.min_commission, notional * fee_rate)

    # 2. Statutory transaction tax (SDRT on LSE buy; TWSE sell tax; 2-sided TWSE futures tax; SEC Sec. 31)
    if is_futures and spec.futures_two_sided_tax_rate > 0:
        tax = notional * spec.futures_two_sided_tax_rate
    elif not is_sell:
        # LSE ETFs are SDRT-exempt; UK ordinary equities incur 0.50% SDRT on purchase
        tax = 0.0 if (spec.code == "LSE" and is_etf) else (notional * spec.buy_tax_rate)
    else:
        if is_etf:
            tax = notional * spec.etf_sell_tax_rate
        elif is_day_trade and spec.day_trade_sell_tax_rate > 0:
            tax = notional * spec.day_trade_sell_tax_rate
        else:
            tax = notional * spec.sell_tax_rate

    # 3. Regulatory levies (UK PTM levy > £10k; US FINRA TAF on sell)
    levy = 0.0
    if spec.ptm_levy_threshold > 0 and notional > spec.ptm_levy_threshold:
        levy += spec.ptm_levy_amount
    if is_sell and spec.finra_taf_per_share > 0:
        levy += min(spec.finra_taf_cap, qty * spec.finra_taf_per_share)

    total_cost = commission + tax + levy
    bps = (total_cost / notional) * 10000.0
    return {
        "market": spec.code,
        "currency": spec.currency,
        "notional": round(notional, 2),
        "commission": round(commission, 4),
        "tax": round(tax, 4),
        "levy": round(levy, 4),
        "total_statutory_cost": round(total_cost, 4),
        "statutory_bps": round(bps, 3),
        "tick_size": spec.tick_size(px, is_etf=is_etf, is_futures=is_futures),
        "snapped_price": spec.snap_price(px, is_sell=is_sell, is_etf=is_etf, is_futures=is_futures),
    }

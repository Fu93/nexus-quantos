# -*- coding: utf-8 -*-
"""
core/order_flow_engine.py
================================================================================
Institutional Tick-by-Tick Order Flow & Footprint Engine.
================================================================================
Implements:
1. Modified Lee-Ready Aggression Direction Algorithm (外盤 Buyer vs 內盤 Seller).
2. Continuous Cumulative Volume Delta (CVD) Accumulation.
3. Micro-Price (Order Book Imbalance Weighted Price) Tracking.
4. Footprint Price-Level Histogram (Bid Vol vs Ask Vol per Price Tick).
5. Point of Control (POC), Value Area (70% Volume), and Diagonal Imbalances (Ratio >= 3.0).
6. TWSE TMP Binary Packet Streaming Integration.

100% Zero-Emoji Compliance. Deterministic, zero synthetic randomness.
"""

import math
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field
from core.twse_tmp_parser import TWSETMPParser, TMPFormat6Message


def get_twse_tick_size(price: float) -> float:
    """台灣證券交易所 (TWSE) 升降單位規則"""
    if price < 10.0:
        return 0.01
    elif price < 50.0:
        return 0.05
    elif price < 100.0:
        return 0.1
    elif price < 500.0:
        return 0.5
    elif price < 1000.0:
        return 1.0
    else:
        return 5.0


@dataclass
class AggressiveTick:
    timestamp_us: int
    price: float
    volume: int
    direction: int         # +1 (Buyer-Initiated / 外盤), -1 (Seller-Initiated / 內盤)
    aggressor_type: str    # "QUOTE_ASK", "QUOTE_BID", "UPTICK", "DOWNTICK", "CARRY"
    cvd_after: int
    micro_price: float
    spread: float


@dataclass
class FootprintLevel:
    price: float
    bid_vol: int           # Market sells hitting the bid
    ask_vol: int           # Market buys lifting the ask
    total_vol: int
    delta: int             # ask_vol - bid_vol
    is_poc: bool = False
    is_ask_imbalance: bool = False
    is_bid_imbalance: bool = False


@dataclass
class RealtimeFootprintBar:
    symbol: str
    start_time_us: int
    end_time_us: int
    open: float
    high: float
    low: float
    close: float
    total_vol: int
    total_delta: int
    poc_price: float
    value_area_high: float
    value_area_low: float
    levels: List[FootprintLevel]
    stacked_buy_imbalances: List[float]
    stacked_sell_imbalances: List[float]


class InstitutionalOrderFlowEngine:
    """
    Stateful real-time Order Flow, CVD, and Footprint engine.
    """

    def __init__(self, symbol: str, imbalance_ratio: float = 3.0):
        self.symbol = symbol
        self.imbalance_ratio = imbalance_ratio

        # Order book state
        self.prev_trade_price: Optional[float] = None
        self.prev_direction: int = 1
        self.best_bid_price: float = 0.0
        self.best_ask_price: float = 0.0
        self.best_bid_qty: int = 0
        self.best_ask_qty: int = 0

        # CVD state
        self.cumulative_cvd: int = 0
        self.total_volume: int = 0

        # Current forming bar state
        self.bar_open: Optional[float] = None
        self.bar_high: float = -1.0
        self.bar_low: float = 1e9
        self.bar_close: float = 0.0
        self.bar_volume: int = 0
        self.bar_start_time_us: int = 0
        self.bar_levels: Dict[float, Dict[str, int]] = {}  # {price: {"bid": int, "ask": int}}

        # Historical completed bars
        self.completed_bars: List[RealtimeFootprintBar] = []
        self.recent_ticks: List[AggressiveTick] = []

    def update_book_depth(self, bids: List[Tuple[float, int]], asks: List[Tuple[float, int]]):
        """Update prevailing top of the book depth."""
        if bids:
            self.best_bid_price = bids[0][0]
            self.best_bid_qty = bids[0][1]
        if asks:
            self.best_ask_price = asks[0][0]
            self.best_ask_qty = asks[0][1]

    def compute_micro_price(self) -> float:
        """
        Micro-price accounts for order book volume asymmetry:
        P_micro = (P_bid * V_ask + P_ask * V_bid) / (V_bid + V_ask)
        """
        tot = self.best_bid_qty + self.best_ask_qty
        if tot <= 0 or self.best_bid_price <= 0 or self.best_ask_price <= 0:
            return self.prev_trade_price or 0.0
        return round(
            (self.best_bid_price * self.best_ask_qty + self.best_ask_price * self.best_bid_qty) / tot,
            2
        )

    def process_tick(self, timestamp_us: int, price: float, volume: int) -> AggressiveTick:
        """
        Classifies incoming trade using modified Lee-Ready protocol.
        """
        price = round(price, 2)
        volume = int(volume)

        # 1. Modified Lee-Ready Aggression Protocol
        if self.best_ask_price > 0 and price >= self.best_ask_price:
            direction = +1
            agg_type = "QUOTE_ASK"
        elif self.best_bid_price > 0 and price <= self.best_bid_price:
            direction = -1
            agg_type = "QUOTE_BID"
        elif self.prev_trade_price is not None:
            if price > self.prev_trade_price:
                direction = +1
                agg_type = "UPTICK"
            elif price < self.prev_trade_price:
                direction = -1
                agg_type = "DOWNTICK"
            else:
                direction = self.prev_direction
                agg_type = "CARRY"
        else:
            direction = +1
            agg_type = "DEFAULT_BUY"

        self.prev_direction = direction
        self.prev_trade_price = price

        # 2. CVD update
        self.cumulative_cvd += direction * volume
        self.total_volume += volume

        # 3. Micro-price & spread
        micro_px = self.compute_micro_price()
        spread = round(self.best_ask_price - self.best_bid_price, 2) if (self.best_ask_price > 0 and self.best_bid_price > 0) else 0.0

        tick_rec = AggressiveTick(
            timestamp_us=timestamp_us,
            price=price,
            volume=volume,
            direction=direction,
            aggressor_type=agg_type,
            cvd_after=self.cumulative_cvd,
            micro_price=micro_px,
            spread=spread
        )
        self.recent_ticks.append(tick_rec)
        if len(self.recent_ticks) > 1000:
            self.recent_ticks.pop(0)

        # 4. Aggregate into forming footprint bar
        if self.bar_open is None:
            self.bar_open = price
            self.bar_start_time_us = timestamp_us

        self.bar_high = max(self.bar_high, price)
        self.bar_low = min(self.bar_low, price)
        self.bar_close = price
        self.bar_volume += volume

        if price not in self.bar_levels:
            self.bar_levels[price] = {"bid": 0, "ask": 0}

        if direction > 0:
            self.bar_levels[price]["ask"] += volume
        else:
            self.bar_levels[price]["bid"] += volume

        return tick_rec

    def process_tmp_format_6(self, msg: TMPFormat6Message) -> AggressiveTick:
        """
        Directly ingest a decoded TWSE Format 6 message.
        """
        # Under TWSE Format 6, only terminal match in a sweep reveals new depth
        if msg.bids and msg.asks and msg.is_terminal_sweep:
            bid_pairs = [(b.price, b.quantity) for b in msg.bids]
            ask_pairs = [(a.price, a.quantity) for a in msg.asks]
            self.update_book_depth(bid_pairs, ask_pairs)

        return self.process_tick(
            timestamp_us=msg.match_time_us,
            price=msg.match_price,
            volume=msg.match_volume
        )

    def close_current_bar(self, end_time_us: int) -> Optional[RealtimeFootprintBar]:
        """
        Calculates POC, Value Area, and Diagonal Imbalances, then freezes bar.
        """
        if self.bar_open is None or not self.bar_levels:
            return None

        sorted_prices = sorted(self.bar_levels.keys())
        levels_data: List[FootprintLevel] = []
        max_vol = -1
        poc_price = sorted_prices[0]
        total_delta = 0

        for p in sorted_prices:
            b_vol = self.bar_levels[p]["bid"]
            a_vol = self.bar_levels[p]["ask"]
            tot = b_vol + a_vol
            d = a_vol - b_vol
            total_delta += d
            if tot > max_vol:
                max_vol = tot
                poc_price = p

            levels_data.append(FootprintLevel(
                price=p,
                bid_vol=b_vol,
                ask_vol=a_vol,
                total_vol=tot,
                delta=d,
                is_poc=False
            ))

        # Mark POC
        for lvl in levels_data:
            if lvl.price == poc_price:
                lvl.is_poc = True

        # Calculate Diagonal Imbalances:
        # Ask at price [i] vs Bid at price [i-1] (Buyer lifting offer vs Seller hitting bid below)
        stacked_buy = []
        stacked_sell = []
        consecutive_buy = 0
        consecutive_sell = 0

        for i in range(len(levels_data)):
            # Diagonal Ask Imbalance: Ask[i] >= imbalance_ratio * Bid[i-1]
            if i > 0:
                bid_below = levels_data[i - 1].bid_vol
                ask_curr = levels_data[i].ask_vol
                if bid_below > 0 and (ask_curr / bid_below) >= self.imbalance_ratio:
                    levels_data[i].is_ask_imbalance = True
                    consecutive_buy += 1
                    if consecutive_buy >= 3:
                        stacked_buy.append(levels_data[i].price)
                else:
                    consecutive_buy = 0

            # Diagonal Bid Imbalance: Bid[i] >= imbalance_ratio * Ask[i+1]
            if i < len(levels_data) - 1:
                ask_above = levels_data[i + 1].ask_vol
                bid_curr = levels_data[i].bid_vol
                if ask_above > 0 and (bid_curr / ask_above) >= self.imbalance_ratio:
                    levels_data[i].is_bid_imbalance = True
                    consecutive_sell += 1
                    if consecutive_sell >= 3:
                        stacked_sell.append(levels_data[i].price)
                else:
                    consecutive_sell = 0

        # Calculate Value Area (70% of total volume around POC)
        target_va_vol = self.bar_volume * 0.70
        curr_va_vol = max_vol
        poc_idx = next(idx for idx, lvl in enumerate(levels_data) if lvl.is_poc)
        up_idx = poc_idx + 1
        down_idx = poc_idx - 1

        while curr_va_vol < target_va_vol and (up_idx < len(levels_data) or down_idx >= 0):
            vol_up = levels_data[up_idx].total_vol if up_idx < len(levels_data) else 0
            vol_down = levels_data[down_idx].total_vol if down_idx >= 0 else 0

            if vol_up >= vol_down and up_idx < len(levels_data):
                curr_va_vol += vol_up
                up_idx += 1
            elif down_idx >= 0:
                curr_va_vol += vol_down
                down_idx -= 1
            elif up_idx < len(levels_data):
                curr_va_vol += vol_up
                up_idx += 1
            else:
                break

        vah = levels_data[min(up_idx - 1, len(levels_data) - 1)].price
        val = levels_data[max(down_idx + 1, 0)].price

        bar = RealtimeFootprintBar(
            symbol=self.symbol,
            start_time_us=self.bar_start_time_us,
            end_time_us=end_time_us,
            open=self.bar_open,
            high=self.bar_high,
            low=self.bar_low,
            close=self.bar_close,
            total_vol=self.bar_volume,
            total_delta=total_delta,
            poc_price=poc_price,
            value_area_high=vah,
            value_area_low=val,
            levels=levels_data,
            stacked_buy_imbalances=stacked_buy,
            stacked_sell_imbalances=stacked_sell
        )
        self.completed_bars.append(bar)

        # Reset forming bar
        self.bar_open = None
        self.bar_high = -1.0
        self.bar_low = 1e9
        self.bar_close = 0.0
        self.bar_volume = 0
        self.bar_start_time_us = 0
        self.bar_levels = {}

        return bar

    def get_order_flow_snapshot(self) -> Dict[str, Any]:
        """Summary metrics for terminal HUD and WebSocket streams."""
        return {
            "symbol": self.symbol,
            "cumulative_cvd": self.cumulative_cvd,
            "total_volume": self.total_volume,
            "micro_price": self.compute_micro_price(),
            "best_bid": self.best_bid_price,
            "best_ask": self.best_ask_price,
            "spread": round(self.best_ask_price - self.best_bid_price, 2) if (self.best_ask_price > 0 and self.best_bid_price > 0) else 0.0,
            "recent_tick_count": len(self.recent_ticks),
            "completed_bar_count": len(self.completed_bars),
            "current_forming_volume": self.bar_volume
        }

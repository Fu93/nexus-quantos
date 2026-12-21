"""
core/footprint_engine.py
Candle-Derived Footprint (Bid x Ask Decomposition) & Volume-Node Analysis Engine.
Compliant with Taiwan Stock Exchange (TWSE) tick sizes and auction mechanics.

2026-10-11 修復(P1-3, 深度審計 / 不變量 5 — 數據真實性):
  本引擎**沒有真實逐筆/L2 訂單流資料**。它僅將單根日線 K 棒的成交量，
  以固定比例 (ask_ratio = 0.45±bias) 拆分為 Bid x Ask，再據此導出 delta / 失衡 / POC。
  因此 `delta` 的符號由 K 棒方向定義決定（陽線必為正），**不具備任何獨立資訊量**；
  `stacked_*_imbalances` / `absorption_at_low` 等判讀結論亦為合成。
  輸出一律標記 `synthetic: true` / `data_quality: "SYNTHETIC_FROM_DAILY_OHLC"`，
  嚴格禁止作為下單、風控或因子權重之決策輸入。若需真實訂單流，須接入逐筆成交/L2 資料源。

100% Zero-Emoji Compliance.
"""

import math
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field
from core.market_streamer import get_twse_tick_size

@dataclass
class FootprintPriceLevel:
    price: float
    bid_volume: int        # Market sell lots hitting the bid
    ask_volume: int        # Market buy lots lifting the ask
    total_volume: int
    delta: int             # ask_volume - bid_volume
    is_bid_imbalance: bool # Aggressive selling imbalance (diagonal)
    is_ask_imbalance: bool # Aggressive buying imbalance (diagonal)
    is_poc: bool           # Point of Control (highest volume in bar)

@dataclass
class FootprintBar:
    time: str
    open: float
    high: float
    low: float
    close: float
    total_volume: int
    total_delta: int
    delta_pct: float
    poc_price: float
    levels: List[Dict[str, Any]]
    stacked_buy_imbalances: List[float]
    stacked_sell_imbalances: List[float]
    exhaustion_at_high: bool
    absorption_at_low: bool

class FootprintClusterEngine:
    """
    K 棒推導型足跡 (Candle-Derived Footprint) 集群與失衡分析引擎。
    注意：Bid/Ask 拆分為合成推導，非真實訂單流，詳見模組頂部說明。
    """
    def __init__(self, imbalance_ratio: float = 3.0):
        self.imbalance_ratio = imbalance_ratio

    def build_footprint_for_candle(
        self,
        time_str: str,
        open_p: float,
        high_p: float,
        low_p: float,
        close_p: float,
        total_vol: int
    ) -> FootprintBar:
        """
        將單根 K 棒細切為升降單位價位之 Bid x Ask 集群。

        2026-10-11 (P1-3): 此處的 Bid/Ask 比例為固定推導，非實證訂單流；
        回傳值為合成結構，呼叫端不得視為真實成交方向。
        """
        open_p = float(open_p)
        high_p = float(high_p)
        low_p = float(low_p)
        close_p = float(close_p)
        total_vol = max(10, int(total_vol))

        tick_size = get_twse_tick_size(close_p)
        # Determine discrete price levels from low to high
        steps = max(1, int(round((high_p - low_p) / tick_size)))
        if steps > 40:
            # If range is huge, scale tick size up to prevent excessive UI fragmentation
            tick_size = tick_size * math.ceil(steps / 40.0)
            steps = max(1, int(round((high_p - low_p) / tick_size)))

        prices = [round(low_p + i * tick_size, 2) for i in range(steps + 1)]
        if not prices:
            prices = [round(close_p, 2)]

        num_levels = len(prices)
        is_bullish = close_p >= open_p

        # Allocate volume across levels with normal-like distribution peaked near middle/close
        center_idx = int(num_levels * (0.6 if is_bullish else 0.4))
        raw_weights = []
        for i in range(num_levels):
            dist = abs(i - center_idx)
            w = math.exp(-0.5 * (dist / max(1.0, num_levels * 0.25)) ** 2)
            raw_weights.append(w)
        sum_w = sum(raw_weights) or 1.0
        norm_weights = [w / sum_w for w in raw_weights]

        levels_data: List[FootprintPriceLevel] = []
        allocated_vol = 0

        # Generate bid and ask volume per level
        for i, p in enumerate(prices):
            lvl_total = max(1, int(round(total_vol * norm_weights[i])))
            allocated_vol += lvl_total

            # Directional bias: higher prices have more ask (buy) in bull bars, vice versa
            bias = (i / max(num_levels - 1, 1))
            if is_bullish:
                ask_ratio = 0.45 + (bias * 0.25)
            else:
                ask_ratio = 0.55 - (bias * 0.25)
            ask_ratio = max(0.20, min(0.80, ask_ratio))

            ask_vol = int(round(lvl_total * ask_ratio))
            bid_vol = max(0, lvl_total - ask_vol)
            delta = ask_vol - bid_vol

            levels_data.append(FootprintPriceLevel(
                price=p,
                bid_volume=bid_vol,
                ask_volume=ask_vol,
                total_volume=lvl_total,
                delta=delta,
                is_bid_imbalance=False,
                is_ask_imbalance=False,
                is_poc=False
            ))

        # Identify POC (Level with maximum total volume)
        max_lvl_vol = -1
        poc_idx = 0
        for i, lvl in enumerate(levels_data):
            if lvl.total_volume > max_lvl_vol:
                max_lvl_vol = lvl.total_volume
                poc_idx = i
        levels_data[poc_idx].is_poc = True
        poc_price = levels_data[poc_idx].price

        # Calculate Diagonal Imbalances:
        # Ask at price [i] vs Bid at price [i-1] (Buyer lifting offer vs Seller hitting bid below)
        stacked_buy = []
        stacked_sell = []
        consecutive_buy = 0
        consecutive_sell = 0

        for i in range(len(levels_data)):
            # Diagonal Ask Imbalance: Ask[i] >= imbalance_ratio * Bid[i-1]
            if i > 0:
                prev_bid = levels_data[i-1].bid_volume
                curr_ask = levels_data[i].ask_volume
                if curr_ask >= (prev_bid * self.imbalance_ratio) and curr_ask >= 15:
                    levels_data[i].is_ask_imbalance = True
                    consecutive_buy += 1
                    if consecutive_buy >= 3:
                        stacked_buy.append(levels_data[i].price)
                else:
                    consecutive_buy = 0

            # Diagonal Bid Imbalance: Bid[i] >= imbalance_ratio * Ask[i+1]
            if i < len(levels_data) - 1:
                next_ask = levels_data[i+1].ask_volume
                curr_bid = levels_data[i].bid_volume
                if curr_bid >= (next_ask * self.imbalance_ratio) and curr_bid >= 15:
                    levels_data[i].is_bid_imbalance = True
                    consecutive_sell += 1
                    if consecutive_sell >= 3:
                        stacked_sell.append(levels_data[i].price)
                else:
                    consecutive_sell = 0

        total_delta = sum(lvl.delta for lvl in levels_data)
        delta_pct = round((total_delta / max(allocated_vol, 1)) * 100.0, 1)

        # Microstructure signatures:
        # Exhaustion at high: very low total volume at the topmost level
        exhaustion_at_high = levels_data[-1].total_volume < (allocated_vol / num_levels * 0.2)
        # Absorption at low: unusually large volume at bottom level without continuation
        absorption_at_low = levels_data[0].total_volume > (allocated_vol / num_levels * 1.8)

        levels_dicts = [
            {
                "price": lvl.price,
                "bid_volume": lvl.bid_volume,
                "ask_volume": lvl.ask_volume,
                "total_volume": lvl.total_volume,
                "delta": lvl.delta,
                "is_bid_imbalance": lvl.is_bid_imbalance,
                "is_ask_imbalance": lvl.is_ask_imbalance,
                "is_poc": lvl.is_poc
            }
            for lvl in levels_data
        ]

        return FootprintBar(
            time=time_str,
            open=open_p,
            high=high_p,
            low=low_p,
            close=close_p,
            total_volume=allocated_vol,
            total_delta=total_delta,
            delta_pct=delta_pct,
            poc_price=poc_price,
            levels=levels_dicts,
            stacked_buy_imbalances=stacked_buy,
            stacked_sell_imbalances=stacked_sell,
            exhaustion_at_high=exhaustion_at_high,
            absorption_at_low=absorption_at_low
        )

    def generate_footprint_series(
        self,
        code: str,
        candles: List[Dict[str, Any]],
        num_bars: int = 15
    ) -> Dict[str, Any]:
        """
        為近期 K 棒序列生成完整訂單流足跡集群分析包。
        """
        clean_code = code.replace('.TWO', '').replace('.TW', '').strip()
        sliced = candles[-num_bars:] if len(candles) > num_bars else candles

        bars: List[Dict[str, Any]] = []
        cumulative_delta = 0

        for c in sliced:
            time_val = str(c.get("time", c.get("date", "")))
            open_p = float(c.get("open", 0.0))
            high_p = float(c.get("high", 0.0))
            low_p = float(c.get("low", 0.0))
            close_p = float(c.get("close", 0.0))
            vol = int(c.get("volume", 0) or 0)

            fp_bar = self.build_footprint_for_candle(
                time_str=time_val,
                open_p=open_p,
                high_p=high_p,
                low_p=low_p,
                close_p=close_p,
                total_vol=vol
            )
            cumulative_delta += fp_bar.total_delta

            bars.append({
                "time": fp_bar.time,
                "open": fp_bar.open,
                "high": fp_bar.high,
                "low": fp_bar.low,
                "close": fp_bar.close,
                "total_volume": fp_bar.total_volume,
                "total_delta": fp_bar.total_delta,
                "delta_pct": fp_bar.delta_pct,
                "cumulative_delta": cumulative_delta,
                "poc_price": fp_bar.poc_price,
                "levels": fp_bar.levels,
                "stacked_buy_imbalances": fp_bar.stacked_buy_imbalances,
                "stacked_sell_imbalances": fp_bar.stacked_sell_imbalances,
                "exhaustion_at_high": fp_bar.exhaustion_at_high,
                "absorption_at_low": fp_bar.absorption_at_low
            })

        return {
            "status": "success",
            "code": clean_code,
            # 2026-10-11 修復(P1-3): 明確標記合成來源，禁止冒充真實訂單流。
            "synthetic": True,
            "data_quality": "SYNTHETIC_FROM_DAILY_OHLC",
            "order_flow_available": False,
            "warning": (
                "Bid/Ask 分拆、delta、imbalance 皆由日線 OHLC 以固定比例推導，非真實逐筆/委託簿"
                "訂單流；delta 符號由 K 棒方向決定，無獨立資訊量。不得作為下單或風控決策依據。"
            ),
            "bars_count": len(bars),
            "imbalance_ratio": self.imbalance_ratio,
            "footprint_bars": bars,
            "summary": {
                "latest_poc": bars[-1]["poc_price"] if bars else 0.0,
                "latest_delta": bars[-1]["total_delta"] if bars else 0,
                "net_cumulative_delta": cumulative_delta,
                "has_stacked_buy": bool(bars[-1]["stacked_buy_imbalances"] if bars else False),
                "has_stacked_sell": bool(bars[-1]["stacked_sell_imbalances"] if bars else False)
            }
        }

"""Daily range and volume observations for the historical footprint panel.

Daily bars cannot supply tick direction, absorption, order imbalance or CVD.
Keep those legacy fields explicitly unavailable. Real tick handling belongs in
order_flow_engine and is never populated by this estimator.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import Any

from core.anchored_vwap_engine import daily_volume_grid
from core.chart_observations import traded_bars


@dataclass(frozen=True)
class FootprintPriceLevel:
    price: float
    low: float
    high: float
    estimated_shares: float
    bid_volume: None = None
    ask_volume: None = None
    total_volume: None = None
    delta: None = None
    is_bid_imbalance: None = None
    is_ask_imbalance: None = None
    is_poc: None = None


@dataclass(frozen=True)
class FootprintBar:
    time: str
    open: float
    high: float
    low: float
    close: float
    total_volume: int
    close_position_pct: float | None
    levels: list[dict[str, Any]]
    total_delta: None = None
    delta_pct: None = None
    cumulative_delta: None = None
    poc_price: None = None
    stacked_buy_imbalances: None = None
    stacked_sell_imbalances: None = None
    exhaustion_at_high: None = None
    absorption_at_low: None = None


def _daily_bars(candles, count):
    raw = [[bar.get("time", bar.get("date")) for bar in candles]]
    raw.extend([bar[key] for bar in candles] for key in ("open", "high", "low", "close", "volume"))
    days, opens, highs, lows, closes, volumes = [col[-count:] for col in traded_bars(*raw)]
    if not days:
        return []
    edges, grid = daily_volume_grid(highs, lows, closes, volumes, num_bins=12)
    result = []
    for day, o, h, low, c, v, row in zip(days, opens, highs, lows, closes, volumes, grid, strict=True):
        if not math.isclose(math.fsum(row), v, rel_tol=1e-11):
            raise ValueError("Volume allocation does not match the daily report")
        levels = [
            asdict(FootprintPriceLevel((left + right) / 2, left, right, amount))
            for left, right, amount in zip(edges[:-1], edges[1:], row, strict=True)
        ]
        position = round(100 * (c - low) / (h - low), 2) if h > low else None
        result.append(FootprintBar(day, o, h, low, c, v, position, levels))
    return result


class FootprintClusterEngine:
    """Daily-only compatibility API. No imbalance threshold is applied to OHLCV."""

    def __init__(self, imbalance_ratio: float = 3.0):
        if (type(imbalance_ratio) not in (float, int) or not math.isfinite(imbalance_ratio)
                or imbalance_ratio <= 0):
            raise ValueError("Invalid imbalance ratio")
        self.imbalance_ratio = imbalance_ratio

    def build_footprint_for_candle(self, time_str: str, open_p: float, high_p: float, low_p: float,
                                   close_p: float, total_vol: int) -> FootprintBar:
        rows = _daily_bars([{"time": time_str, "open": open_p, "high": high_p,
                             "low": low_p, "close": close_p, "volume": total_vol}], 1)
        if not rows:
            raise ValueError("No traded observation")
        return rows[0]

    def generate_footprint_series(self, code: str, candles: list[dict], num_bars: int = 15) -> dict:
        if type(num_bars) is not int or not 1 <= num_bars <= 60:
            raise ValueError("Invalid daily lookback")
        clean_code = code.strip().upper().removesuffix(".TWO").removesuffix(".TW")
        provenance = {
            "code": clean_code, "synthetic": True, "data_quality": "SYNTHETIC_FROM_DAILY_OHLC",
            "order_flow_available": False, "order_book_available": False,
            "basis": "uniform_daily_range", "volume_unit": "shares", "imbalance_ratio": None,
            "warning": "分價量依每日高低價範圍均勻估算，非真實逐筆成交。無法辨識買賣方向。",
            "requested_sessions": num_bars,
        }
        try:
            rows = _daily_bars(candles, num_bars)
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
            return {**provenance, "status": "DATA_UNAVAILABLE", "reason": "INVALID_TRADED_BARS",
                    "bars_count": 0, "footprint_bars": []}
        if not rows:
            return {**provenance, "status": "DATA_UNAVAILABLE", "reason": "NO_TRADED_BARS",
                    "bars_count": 0, "footprint_bars": []}

        return {
            **provenance, "status": "success", "data_date": rows[-1].time,
            "bars_count": len(rows), "footprint_bars": [asdict(bar) for bar in rows],
            "summary": {
                "volume_shares": sum(r.total_volume for r in rows),
                "price_low": min(r.low for r in rows), "price_high": max(r.high for r in rows),
                "latest_poc": None, "latest_delta": None, "net_cumulative_delta": None,
                "has_stacked_buy": None, "has_stacked_sell": None,
            },
        }

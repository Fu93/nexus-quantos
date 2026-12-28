"""Daily volume-at-price estimates. No order sizes or aggressor attribution."""
from __future__ import annotations

import math

from core.anchored_vwap_engine import daily_volume_grid
from core.chart_observations import daily_chart_window


class LiquidityHeatmapEngine:
    """Keep the original import and endpoint for clients of the daily grid."""

    DATA_QUALITY = "DERIVED_FROM_DAILY_BARS"

    def __init__(self, price_bins_count: int = 40):
        if type(price_bins_count) is not int or not 1 <= price_bins_count <= 512:
            raise ValueError("Invalid heatmap resolution")
        self.price_bins_count = price_bins_count

    def generate_liquidity_heatmap(self, symbol: str, time_steps: int = 50,
                                   price_range_pct: float | None = None) -> dict:
        """A price-major matrix of **estimated shares** for the observed sessions.

        A narrower band leaves excluded shares unallocated. Never redistribute
        the out-of-band mass among visible levels.
        """
        if type(time_steps) is not int or not 1 <= time_steps <= 500:
            raise ValueError("Invalid heatmap lookback")
        if price_range_pct is not None and (type(price_range_pct) not in (float, int)
                                             or not 0 < price_range_pct < 1):
            raise ValueError("Invalid price band")
        code = str(symbol).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        provenance = {
            "symbol": code, "synthetic": True, "data_quality": self.DATA_QUALITY,
            "order_book_available": False, "order_flow_available": False,
            "liquidity_walls": [], "cvd_series": [], "basis": "uniform_daily_range",
            "volume_unit": "shares", "requested_sessions": time_steps,
        }
        try:
            candles = daily_chart_window(code, time_steps)
            if not candles:
                return {**provenance, "status": "DATA_UNAVAILABLE", "reason": "NO_TRADED_BARS"}
            last = candles[-1]["close"]
            bounds = None if price_range_pct is None else (last * (1 - price_range_pct), last * (1 + price_range_pct))
            columns = [[bar[key] for bar in candles] for key in ("high", "low", "close", "volume")]
            edges, rows = daily_volume_grid(*columns, num_bins=self.price_bins_count, bounds=bounds)
        except (TypeError, ValueError, AttributeError, OverflowError):
            return {**provenance, "status": "DATA_UNAVAILABLE", "reason": "INVALID_TRADED_BARS"}

        volumes = columns[-1]
        by_price = [list(column) for column in zip(*rows, strict=True)]
        excluded = []
        for row, reported in zip(rows, volumes, strict=True):
            visible = math.fsum(row)
            if math.isclose(visible, reported, rel_tol=1e-11):
                excluded.append(0)
            elif bounds is None or visible > reported:
                return {**provenance, "status": "DATA_UNAVAILABLE", "reason": "VOLUME_MISMATCH"}
            else:
                excluded.append(reported - visible)
        # Intensity is for display only. The original scale remains queryable.
        peak = max(max(row) for row in rows)
        return {
            **provenance, "status": "success", "data_date": candles[-1]["time"],
            "observations": len(candles), "base_price": last,
            "timestamps": [bar["time"] for bar in candles], "price_path": columns[2],
            "low_path": columns[1], "high_path": columns[0], "daily_volume_shares": volumes,
            "volume_shares": sum(volumes), "price_range_pct": price_range_pct,
            "price_edges": edges, "price_grid": [(x + y) / 2 for x, y in zip(edges, edges[1:])],
            "estimated_shares": by_price, "outside_shares": excluded, "max_cell_shares": peak,
            "intensity_matrix": [[v / peak if peak else 0.0 for v in group] for group in by_price],
        }

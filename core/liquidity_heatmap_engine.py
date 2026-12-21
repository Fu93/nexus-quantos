# -*- coding: utf-8 -*-
"""
core/liquidity_heatmap_engine.py
[T-Terminal Institutional Engine: Phase 4]
Liquidity Heatmap & Multi-Price Volume-at-Price Intensity Engine
(日線量能推導之價格剖面熱圖引擎)
Zero-Emoji Compliance: Standard financial notation only.

2026-10-11 修復(P1-3, 深度審計 / 不變量 5 — 數據真實性):
  本模組以「日線成交量與價位」推導量能剖面 (Volume-at-Price) 與高低量能節點，
  **並非**真實委託簿 (L2 Order Book) 掛單資料。輸出一律標記
  `synthetic: true` / `data_quality: "DERIVED_FROM_DAILY_BARS"`，嚴禁宣稱其為實證掛單強度，
  亦不得作為下單/風控之決策輸入。若需真實盤口深度，請改用 core.market_streamer.get_order_book (真 5 檔)。
"""

from typing import Dict, Any, List, Optional
import math
import numpy as np
from datetime import datetime, timedelta


class LiquidityHeatmapEngine:
    """
    機構級流動性深度熱圖 (Bookmap / TradingLite 規格)
    1. 實證成交量分佈 (Volume Profile / Volume-at-Price)
    2. 價格階梯掛單密度 (Resting Liquidity Intensity, 0.0 ~ 1.0)
    3. 實證大額支撐壓力長城 (High Volume Nodes, HVN) 偵測
    4. 累積成交量差 (Cumulative Volume Delta, CVD) 軌道疊加
    """

    # 輸出資料品質標記 (誠實揭露：來源為日線，非委託簿)
    DATA_QUALITY = "DERIVED_FROM_DAILY_BARS"

    def __init__(self, price_bins_count: int = 40):
        self.price_bins_count = int(price_bins_count)

    def generate_liquidity_heatmap(
        self,
        symbol: str,
        time_steps: int = 50,
        price_range_pct: float = 0.03
    ) -> Dict[str, Any]:
        """
        生成該標的歷史流動性掛單深度熱圖數據矩陣。
        完全依據真實歷史成交價格與量能分佈計算，杜絕假數據。
        """
        clean_code = str(symbol).replace(".TWO", "").replace(".TW", "").strip()

        from core.data_provider import DataProvider
        kline = DataProvider.get_kline(clean_code, days=max(60, time_steps))
        if not kline or not kline.closes:
            raise ValueError(f"標的 {clean_code} 查無歷史行情數據，無法生成流動性熱圖")

        base_price = float(kline.closes[-1])
        if base_price <= 0:
            raise ValueError(f"標的 {clean_code} 最新收盤價異常: {base_price}")

        # 1. 構建價格階梯 (Price Bins)
        min_p = round(base_price * (1.0 - price_range_pct), 2)
        max_p = round(base_price * (1.0 + price_range_pct), 2)
        price_grid = np.linspace(min_p, max_p, self.price_bins_count)
        price_grid = [round(float(p), 2) for p in price_grid]

        # 2. 構建時間序列切片 (過去 N 期歷史交易日/切片)
        n_avail = len(kline.dates)
        actual_steps = min(time_steps, n_avail)
        timestamps = list(kline.dates[-actual_steps:])
        price_path = [round(float(p), 2) for p in kline.closes[-actual_steps:]]
        highs = [float(h) for h in kline.highs[-actual_steps:]]
        lows = [float(l) for l in kline.lows[-actual_steps:]]
        vols = [float(v) for v in kline.volumes[-actual_steps:]]

        # 3. 實證成交量價格剖面 (Volume-at-Price Profile across bins)
        bin_volumes = np.zeros(self.price_bins_count)
        intensity_matrix = []

        # 計算每一個時間步與價格階梯的成交與掛單強度
        for p_idx, p in enumerate(price_grid):
            row = []
            for t_idx in range(actual_steps):
                c_p = price_path[t_idx]
                h_p = highs[t_idx]
                l_p = lows[t_idx]
                v_lots = vols[t_idx]

                # 若該價格階梯處於該 K 棒的高低價區間內，累積實證成交量
                if l_p <= p <= h_p:
                    span = max(0.1, h_p - l_p)
                    # 鐘型分佈權重集中於收盤價
                    w = math.exp(-0.5 * ((p - c_p) / span * 3.0) ** 2)
                    step_vol = (v_lots / self.price_bins_count) * w
                    bin_volumes[p_idx] += step_vol
                else:
                    dist = abs(p - c_p) / base_price
                    w = math.exp(-dist * 40.0) * 0.1

                row.append(w)
            intensity_matrix.append(row)

        # 正規化強度矩陣至 0.0 ~ 1.0
        max_int = max((max(r) for r in intensity_matrix if r), default=1.0) or 1.0
        for i in range(len(intensity_matrix)):
            intensity_matrix[i] = [round(float(val / max_int), 3) for val in intensity_matrix[i]]

        # 4. 實證主力掛單密集長城偵測 (High Volume Nodes, HVN)
        support_idx = int(self.price_bins_count * 0.3)
        resistance_idx = int(self.price_bins_count * 0.7)

        # 找出下方量能最大的價格階梯為支撐長城，上方為壓力長城
        mid_idx = self.price_bins_count // 2
        lower_bins = bin_volumes[:mid_idx]
        upper_bins = bin_volumes[mid_idx:]

        if len(lower_bins) > 0 and np.max(lower_bins) > 0:
            support_idx = int(np.argmax(lower_bins))
        if len(upper_bins) > 0 and np.max(upper_bins) > 0:
            resistance_idx = mid_idx + int(np.argmax(upper_bins))

        support_wall_p = price_grid[support_idx]
        resistance_wall_p = price_grid[resistance_idx]
        # 2026-10-11 修復(P1-3): 舊碼在無量能節點時以 `vols[-1]*0.15` / `*0.12` 捏造掛單量，
        #   並在輸出中以「實證大額籌碼」字眼對外呈現（合成冒充實證）。改為 0：無資料即不發明數字。
        est_support_lots = int(bin_volumes[support_idx]) if bin_volumes[support_idx] > 0 else 0
        est_resistance_lots = int(bin_volumes[resistance_idx]) if bin_volumes[resistance_idx] > 0 else 0

        # 5. 計算實證累積成交量差 (Cumulative Volume Delta, CVD)
        cvd_series = []
        cur_cvd = 0.0
        for i in range(actual_steps):
            delta_dir = 1.0 if price_path[i] >= price_path[i-1 if i > 0 else 0] else -1.0
            cur_cvd += delta_dir * (vols[i] * 0.1)
            cvd_series.append(round(cur_cvd, 1))

        # 6. 主力掛單長城結構化摘要
        liquidity_walls = [
            {
                "type": "RESISTANCE_WALL",
                "price": resistance_wall_p,
                "distance_pct": round(((resistance_wall_p - base_price) / base_price) * 100.0, 2),
                "estimated_lots": est_resistance_lots,
                "comment": "日線量能推導之高量能節點 (非實證掛單; 不可作為實盤依據)"
            },
            {
                "type": "SUPPORT_WALL",
                "price": support_wall_p,
                "distance_pct": round(((support_wall_p - base_price) / base_price) * 100.0, 2),
                "estimated_lots": est_support_lots,
                "comment": "日線量能推導之高量能節點 (非實證掛單; 不可作為實盤依據)"
            }
        ]

        return {
            "symbol": clean_code,
            # 2026-10-11 修復(P1-3): 明確標記合成來源，禁止冒充實證委託簿掛單。
            "synthetic": True,
            "data_quality": self.DATA_QUALITY,
            "order_book_available": False,
            "base_price": base_price,
            "timestamps": timestamps,
            "price_grid": price_grid,
            "price_path": price_path,
            "intensity_matrix": intensity_matrix,
            "cvd_series": cvd_series,
            "liquidity_walls": liquidity_walls,
            "render_spec": {
                "palette": "BOOKMAP_HEATMAP",
                "color_stops": [
                    {"intensity": 0.0, "color": "#0a0f1d"},
                    {"intensity": 0.25, "color": "#162b4d"},
                    {"intensity": 0.5, "color": "#1e6091"},
                    {"intensity": 0.75, "color": "#f59e0b"},
                    {"intensity": 1.0, "color": "#ef4444"}
                ]
            }
        }

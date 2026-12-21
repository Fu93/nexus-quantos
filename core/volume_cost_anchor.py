# -*- coding: utf-8 -*-
"""
core/volume_cost_anchor.py
================================================================================
大量 K 線成本區與結構定錨引擎 (High-Volume Bar Structural Cost Anchor Engine)
================================================================================
量化原理與架構：
1. 依據籌碼交換記憶原理，突發性天量長紅/長黑代表機構主力大規模換手成本所在。
2. 透過滾動 Volume Z-Score (>= 2.0) 與 ATR 實體振幅比率，客觀排除大振幅十字星噪聲，辨識方向性大量 K 線。
3. 輸出機構換手成本錨點：低點支撐錨點 (Low Anchor)、高點壓力錨點 (High Anchor)、收盤中樞。
4. 偵測「低檔大量長紅 + 縮量回踩成本底線不破」的健康低風險起漲結構，提供給 PositionLifecycleEngine
   作為 initial_stop 的物理結構防守線。
5. 嚴格遵循機構級終端規範，零裝飾 Emoji。
"""

import math
from typing import Dict, Any, List, Optional, Tuple


class VolumeCostAnchorEngine:
    """
    機構大量換手 K 線成本區與支撐阻力結構定錨引擎
    """

    @staticmethod
    def calc_volume_zscore(volumes: List[float], period: int = 20) -> List[Optional[float]]:
        """
        計算成交量滾動 Z-Score 序列。
        """
        n = len(volumes)
        out: List[Optional[float]] = [None] * n
        for i in range(period, n):
            win = volumes[i - period:i]
            m = sum(win) / len(win)
            if len(win) > 1:
                var = sum((x - m) ** 2 for x in win) / (len(win) - 1)
                sd = math.sqrt(var) if var > 1e-6 else (m * 0.1 if m > 0 else 1.0)
            else:
                sd = m * 0.1 if m > 0 else 1.0
            out[i] = round((volumes[i] - m) / sd, 2)
        return out

    @staticmethod
    def calc_atr_series(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> List[Optional[float]]:
        """計算真實波幅序列 (ATR)"""
        n = len(closes)
        tr = [None]
        for i in range(1, n):
            tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))

        out: List[Optional[float]] = [None] * n
        for i in range(period - 1, n):
            seg = [x for x in tr[i - period + 1:i + 1] if x is not None]
            if seg:
                out[i] = round(sum(seg) / len(seg), 4)
        return out

    @classmethod
    def detect_high_volume_bars(
        cls,
        highs: List[float],
        lows: List[float],
        closes: List[float],
        volumes: List[float],
        opens: Optional[List[float]] = None,
        period: int = 20,
        z_thresh: float = 2.0,
        min_body_atr: float = 0.5
    ) -> List[Dict[str, Any]]:
        """
        辨識歷史中所有具方向性之大量 K 線。
        """
        n = len(closes)
        if n < period + 2:
            return []

        zs = cls.calc_volume_zscore(volumes, period=period)
        atrs = cls.calc_atr_series(highs, lows, closes, period=14)
        o_list = opens if opens is not None and len(opens) == n else closes

        results = []
        for i in range(period, n):
            z = zs[i]
            if z is None or z < z_thresh:
                continue

            atr = atrs[i] if (atrs[i] and atrs[i] > 0) else max(1e-4, highs[i] - lows[i])
            body = closes[i] - o_list[i]
            body_atr = body / atr
            is_green = closes[i] > o_list[i]
            long_green = is_green and (body_atr >= min_body_atr)
            long_black = (not is_green) and (abs(body_atr) >= min_body_atr)

            if not (long_green or long_black):
                continue

            # 計算當前位置相對於近期波段低點分位 (判定是否為低檔換手)
            look = min(60, i)
            recent_lows = [x for x in lows[i - look:i + 1] if x is not None]
            base_low = min(recent_lows) if recent_lows else lows[i]
            ref_px = closes[i]
            loc_pct = (ref_px - base_low) / ref_px * 100.0 if ref_px > 0 else 50.0

            results.append({
                "bar_index": i,
                "z_score": z,
                "open": o_list[i],
                "high": highs[i],
                "low": lows[i],
                "close": closes[i],
                "volume": volumes[i],
                "body_pct": round(body / ref_px * 100.0, 2) if ref_px else 0.0,
                "body_atr": round(body_atr, 2),
                "is_long_green": long_green,
                "is_long_black": long_black,
                "cost_support": lows[i],
                "cost_resistance": highs[i],
                "cost_mid": round((highs[i] + lows[i]) / 2.0, 2),
                "location_pct": round(loc_pct, 1),
                "is_low_zone": loc_pct < 25.0
            })
        return results

    @classmethod
    def find_structural_cost_anchor(
        cls,
        highs: List[float],
        lows: List[float],
        closes: List[float],
        volumes: List[float],
        opens: Optional[List[float]] = None,
        lookback: int = 120
    ) -> Optional[Dict[str, Any]]:
        """
        在近期視窗中搜尋最具代表性之大量 K 線，作為當前結構支撐與初始停損定錨。
        """
        all_bars = cls.detect_high_volume_bars(
            highs=highs, lows=lows, closes=closes, volumes=volumes, opens=opens
        )
        if not all_bars:
            return None

        n = len(closes)
        recent_bars = [b for b in all_bars if (n - 1 - b["bar_index"]) <= lookback]
        if not recent_bars:
            recent_bars = all_bars[-3:]

        # 優先取最近的低檔大量長紅棒，若無則取 Z-Score 最大之大量棒
        long_green_bars = [b for b in recent_bars if b["is_long_green"]]
        if long_green_bars:
            chosen = max(long_green_bars, key=lambda b: (b["is_low_zone"], b["z_score"]))
        else:
            chosen = max(recent_bars, key=lambda b: b["z_score"])

        current_price = closes[-1]
        dist_to_support_pct = (current_price - chosen["cost_support"]) / current_price * 100.0
        is_above_support = current_price >= chosen["cost_support"]

        # 檢驗回踩量能是否萎縮 (健康洗盤驗證)
        recent_vol_5d = sum(volumes[-5:]) / 5.0 if n >= 5 else volumes[-1]
        is_volume_dry = recent_vol_5d <= (chosen["volume"] * 0.65)

        return {
            "anchor_bar_index": chosen["bar_index"],
            "bars_ago": n - 1 - chosen["bar_index"],
            "z_score": chosen["z_score"],
            "anchor_type": "LONG_GREEN" if chosen["is_long_green"] else "LONG_BLACK",
            "support_anchor": chosen["cost_support"],
            "resistance_anchor": chosen["cost_resistance"],
            "cost_mid": chosen["cost_mid"],
            "is_above_support": is_above_support,
            "dist_to_support_pct": round(dist_to_support_pct, 2),
            "is_healthy_pullback": is_above_support and is_volume_dry and (dist_to_support_pct <= 5.0),
            "recommended_initial_stop": round(chosen["cost_support"] * 0.99, 2)
        }

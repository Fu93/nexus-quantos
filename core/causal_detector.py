# -*- coding: utf-8 -*-
"""
core/causal_detector.py
================================================================================
因果擺動點與頂底背離檢定器 (Causal Pivot & Divergence Engine)
嚴格遵守金融工程反作弊不變量：
1. 嚴禁未來函數 (Zero Lookahead Bias):
   - 擺動高低點判定必須使用因果窗口 (k_window)，在第 t+k 根收盤前，第 t 根絕對不可被系統獲知。
2. 頂背離 (Bearish Divergence) 與 底背離 (Bullish Divergence) 因果確認。
3. 輸出結構化事件，對接 KeyBarTracker。
================================================================================
"""

import math
from dataclasses import dataclass
from typing import List, Optional, Dict, Any


@dataclass
class CausalPivot:
    bar_index: int                      # 實際極值發生棒 index (t)
    confirmed_bar_index: int            # 因果被確認的棒 index (t + k)
    price: float
    indicator_val: float
    pivot_type: str                     # "LOW" | "HIGH"


class CausalDetector:
    """因果擺動點與背離檢驗器"""

    def __init__(self, k_window: int = 3, max_span: int = 60):
        self.k = k_window
        self.max_span = max_span
        self.confirmed_lows: List[CausalPivot] = []
        self.confirmed_highs: List[CausalPivot] = []

    def process_bar(
        self,
        curr_idx: int,
        highs: List[float],
        lows: List[float],
        indicator_series: List[Optional[float]]
    ) -> Optional[Dict[str, Any]]:
        """
        在第 curr_idx 根收盤時，檢定第 curr_idx - k 根是否確立為有效擺動點，
        並比對前次擺動點檢驗是否構成因果背離。
        """
        k = self.k
        target_idx = curr_idx - k
        if target_idx < k:
            return None

        detected_event = None

        # 1. 檢驗擺動低點 Pivot Low
        t_low = lows[target_idx]
        left_lows = lows[target_idx - k : target_idx]
        right_lows = lows[target_idx + 1 : curr_idx + 1]

        if left_lows and right_lows:
            if t_low < min(left_lows) and t_low <= min(right_lows):
                raw_ind = indicator_series[target_idx] if target_idx < len(indicator_series) else None
                ind_val = float(raw_ind) if (raw_ind is not None and not math.isnan(raw_ind)) else 0.0
                p_low = CausalPivot(
                    bar_index=target_idx,
                    confirmed_bar_index=curr_idx,
                    price=t_low,
                    indicator_val=ind_val,
                    pivot_type="LOW"
                )
                self.confirmed_lows.append(p_low)

                # 檢驗底背離 (Bullish Divergence)
                if len(self.confirmed_lows) >= 2:
                    p1 = self.confirmed_lows[-2]
                    p2 = self.confirmed_lows[-1]
                    span = p2.bar_index - p1.bar_index
                    if k < span <= self.max_span:
                        if p2.price < p1.price and p2.indicator_val > p1.indicator_val:
                            detected_event = {
                                "type": "BULLISH_DIVERGENCE",
                                "p1_bar": p1.bar_index,
                                "p1_price": p1.price,
                                "p2_bar": p2.bar_index,
                                "p2_price": p2.price,
                                "confirmed_at": curr_idx,
                                "p1_ind": p1.indicator_val,
                                "p2_ind": p2.indicator_val
                            }

        # 2. 檢驗擺動高點 Pivot High
        t_high = highs[target_idx]
        left_highs = highs[target_idx - k : target_idx]
        right_highs = highs[target_idx + 1 : curr_idx + 1]

        if left_highs and right_highs:
            if t_high > max(left_highs) and t_high >= max(right_highs):
                raw_ind = indicator_series[target_idx] if target_idx < len(indicator_series) else None
                ind_val = float(raw_ind) if (raw_ind is not None and not math.isnan(raw_ind)) else 0.0
                p_high = CausalPivot(
                    bar_index=target_idx,
                    confirmed_bar_index=curr_idx,
                    price=t_high,
                    indicator_val=ind_val,
                    pivot_type="HIGH"
                )
                self.confirmed_highs.append(p_high)

                # 檢驗頂背離 (Bearish Divergence)
                if len(self.confirmed_highs) >= 2:
                    p1 = self.confirmed_highs[-2]
                    p2 = self.confirmed_highs[-1]
                    span = p2.bar_index - p1.bar_index
                    if k < span <= self.max_span:
                        if p2.price > p1.price and p2.indicator_val < p1.indicator_val:
                            detected_event = {
                                "type": "BEARISH_DIVERGENCE",
                                "p1_bar": p1.bar_index,
                                "p1_price": p1.price,
                                "p2_bar": p2.bar_index,
                                "p2_price": p2.price,
                                "confirmed_at": curr_idx,
                                "p1_ind": p1.indicator_val,
                                "p2_ind": p2.indicator_val
                            }

        return detected_event

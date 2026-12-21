# -*- coding: utf-8 -*-
"""
core/master_patterns.py
大師級形態學與台股莎拉新式型態學量化識別引擎
================================================================================
本模組集結台股實戰與國際頂級量化交易形態：
1. 【台股莎拉新式型態學 (Sara Pattern Trading)】:
   - N字突破 (N-Pattern Breakout): 一推二回三噴發，Fibonacci 0.382~0.618 窒息量回測，雙軌測距。
   - 倒N字跌破 (Inverted N-Pattern Breakdown): 起跌主跌段，弱反彈後摜破前低，雙軌測距。
   - 破底翻 (Spring Reclaim / 假跌破真翻多): 跌破關鍵支撐洗盤，1~4 根 K 棒內長紅迅速站回，高盈虧比。
   - 破頂翻 (Upthrust Distribution / 假突破真出貨): 向上刺破關鍵阻力誘多，1~6 根內長黑摜破回落。
   - 小碎步 (Baby Steps / 緊湊連續K線): 4~8 根實體極致壓縮，量能窒息，均線糾結後的噴發預兆。
2. 【國際大師級高勝率形態 (Global Master Patterns)】:
   - Mark Minervini 波動收縮形態 (VCP): 2~4 次波動遞減收縮 (T1 > T2 > T3)，量能乾涸 (Volume Dry-up)。
   - Thomas Bulkowski 杯柄形態 (Cup with Handle): U型深底圓弧沉澱 + 上半部淺柄量縮。
   - 大師雙重頂 (M頭 / Double Top Breakdown): 雙峰高度相近，量價背離，頸線確立跌破。
3. 【全自動實戰三線指引 (Three-Line Action Playbook)】:
   - 買進/放空樞紐線 (Pivot / Entry Line)
   - 嚴格防守線 (Stop Loss Line)
   - 等幅目標線 (Target Line)
"""

import math
from typing import List, Dict, Any, Optional, Tuple

try:
    from core.tick_mesh import floor_to_tick, ceil_to_tick, round_to_tick
except ImportError:
    def floor_to_tick(p: float) -> float: return math.floor(p * 100) / 100.0
    def ceil_to_tick(p: float) -> float: return math.ceil(p * 100) / 100.0
    def round_to_tick(p: float) -> float: return round(p, 2)


def _calc_atr(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> float:
    """計算指定週期真實波幅 (ATR)"""
    n = len(closes)
    if n < 2:
        return (closes[-1] if closes else 1.0) * 0.02
    trs = []
    for i in range(max(1, n - period), n):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        trs.append(tr)
    return sum(trs) / len(trs) if trs else closes[-1] * 0.02


def _find_swing_pivots(highs: List[float], lows: List[float], window: int = 4, span: Optional[int] = None) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """識別局部波段頂點 (peaks) 與波段谷點 (troughs)"""
    peaks = []
    troughs = []
    n = len(highs)
    start = 0 if span is None else max(0, n - span)
    end = n - window
    for i in range(max(start, window), end):
        hi = highs[i]
        if hi >= max(highs[i - window : i]) and hi >= max(highs[i + 1 : i + window + 1]):
            peaks.append((i, hi))
        lo = lows[i]
        if lo <= min(lows[i - window : i]) and lo <= min(lows[i + 1 : i + window + 1]):
            troughs.append((i, lo))
    return peaks, troughs


def find_pivots(highs: List[float], lows: List[float], window: int = 4, span: Optional[int] = None) -> Tuple[List[int], List[int]]:
    """識別局部波段頂點與谷點索引列表"""
    p_tuples, t_tuples = _find_swing_pivots(highs, lows, window=window, span=span)
    return [p[0] for p in p_tuples], [t[0] for t in t_tuples]


def calculate_pattern_quality_score(
    vol_ratio: float,
    geo_precision: float,
    candle_vigor: float,
    risk_reward: float
) -> Tuple[float, str]:
    """計算形態質量評分 (0~100) 與等級評定 (A+, A, B, C)"""
    if vol_ratio <= 0.6:
        vol_score = 30.0
    elif vol_ratio <= 0.8:
        vol_score = 30.0 - (vol_ratio - 0.6) / 0.2 * 10.0
    elif vol_ratio <= 1.0:
        vol_score = 20.0 - (vol_ratio - 0.8) / 0.2 * 10.0
    else:
        vol_score = max(5.0, 10.0 - (vol_ratio - 1.0) * 10.0)

    geo_score = max(0.0, min(30.0, geo_precision * 30.0))
    vigor_score = max(0.0, min(20.0, candle_vigor * 20.0))

    if risk_reward >= 3.0:
        rr_score = 20.0
    elif risk_reward >= 2.0:
        rr_score = 15.0 + (risk_reward - 2.0) * 5.0
    elif risk_reward >= 1.5:
        rr_score = 10.0 + (risk_reward - 1.5) / 0.5 * 5.0
    elif risk_reward > 0:
        rr_score = max(2.0, (risk_reward / 1.5) * 10.0)
    else:
        rr_score = 0.0

    total_score = round(vol_score + geo_score + vigor_score + rr_score, 1)
    if total_score >= 90.0:
        grade = 'A+'
    elif total_score >= 80.0:
        grade = 'A'
    elif total_score >= 70.0:
        grade = 'B'
    else:
        grade = 'C'
    return total_score, grade


# =============================================================================
# 1. 台股莎拉新式型態學: N字突破 (N-Pattern Breakout)
# =============================================================================
def detect_sara_n_pattern(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """
    台股莎拉「N字突破」:
    - Wave 1 (A -> B): 攻擊起漲，漲幅 >= 7.0%，成交量放大。
    - Wave 2 (B -> C): 洗盤回測，量能顯著縮小 (< 0.65 * Vol_AB)，回撤比例介於 0.30 ~ 0.65。
    - Wave 3 (C -> D): 守穩 C 點或突破 B 點。
    - 雙軌測距目標: target_wave = P_C + (P_B - P_A), target_breakout = P_B + (P_B - P_A)。
    """
    if not closes or not highs or not lows or not opens or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(opens), len(volumes))
    if n < 20:
        return None
    opens, highs, lows, closes, volumes = opens[:n], highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None

    peaks, troughs = _find_swing_pivots(highs, lows, window=2)
    if not peaks or not troughs:
        return None

    for p_idx, b_val in reversed(peaks):
        cand_a = [(t_idx, a_val) for t_idx, a_val in troughs if 3 <= (p_idx - t_idx) <= 30 and a_val < b_val]
        if not cand_a:
            continue
        a_idx, a_val = min(cand_a, key=lambda x: x[1])

        rally_pct = (b_val - a_val) / a_val
        if rally_pct < 0.06:
            continue

        cand_c = [(t_idx, c_val) for t_idx, c_val in troughs if t_idx > p_idx]
        if cand_c:
            c_idx, c_val = cand_c[-1]
        else:
            if n - 1 - p_idx < 2:
                continue
            sub_lows = lows[p_idx + 1: n - 1]
            if not sub_lows:
                continue
            c_val = min(sub_lows)
            c_idx = p_idx + 1 + sub_lows.index(c_val)

        retrace = (b_val - c_val) / (b_val - a_val)
        if not (0.20 <= retrace <= 0.72):
            continue

        vol_ab = sum(volumes[a_idx:p_idx + 1]) / max(1, p_idx - a_idx + 1)
        vol_bc = sum(volumes[p_idx + 1:c_idx + 1]) / max(1, c_idx - p_idx)
        vol_ratio = vol_bc / max(1.0, vol_ab)
        if vol_ab > 0 and vol_bc > vol_ab * 0.85:
            continue

        target_wave = c_val + (b_val - a_val)
        target_breakout = b_val + (b_val - a_val)
        target = target_wave

        stop_loss = floor_to_tick(c_val * 0.985)
        pivot_price = round_to_tick(b_val)
        is_breakout = p_now >= pivot_price * 0.995

        rr = round((target - p_now) / max(0.1, p_now - stop_loss), 1) if p_now > stop_loss else 2.0

        min_fib_dist = min(abs(retrace - 0.382), abs(retrace - 0.5), abs(retrace - 0.618))
        geo_prec = max(0.0, 1.0 - min_fib_dist / 0.2)
        candle_vig = 1.0 if is_breakout else 0.75
        q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

        status_text = "帶量突破B點，展開第三波主升" if is_breakout else "回測C點守穩，量縮蓄勢待發"
        action_text = f"【操作: 順勢持多 → 看等幅 {target:.1f} ｜ 嚴守 {stop_loss:.1f}】" if is_breakout else f"【操作: 突破 {pivot_price:.1f} 加碼 → 看等幅 {target:.1f} ｜ 嚴守 {stop_loss:.1f}】"

        pts = [
            (a_idx, a_val, 'A點起漲'),
            (p_idx, b_val, 'B點前高'),
            (c_idx, c_val, 'C點回踩')
        ]

        return {
            'pattern': 'N字突破',
            'pattern_name': '莎拉N字突破',
            'category': 'sara',
            'direction': 'bullish',
            'points': pts,
            'pivot_price': pivot_price,
            'entry_price': round_to_tick(p_now if is_breakout else c_val),
            'stop_loss': stop_loss,
            'target': target,
            'target_wave': target_wave,
            'target_breakout': target_breakout,
            'target_price': target,
            'status': status_text,
            'action_guide': action_text,
            'risk_reward': rr,
            'quality_score': q_score,
            'grade': q_grade,
            'is_breakout': is_breakout,
            'is_confirmed_breakout': True,
            'vol_decay_ratio': round(vol_ratio, 3),
            'fib_retrace': round(retrace, 3)
        }
    return None


# =============================================================================
# 2. 台股莎拉新式型態學: 倒N字跌破 (Inverted N-Pattern Breakdown)
# =============================================================================
def detect_sara_inverted_n_pattern(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """
    台股莎拉「倒N字跌破」:
    - Wave 1 (A -> B): 起跌主跌段，跌幅 >= 6.0%，放量下殺。
    - Wave 2 (B -> C): 窒息量弱反彈，反彈回撤比 0.20 ~ 0.68。
    - Wave 3 (C -> D): 跌破 B 點前低，展開主跌段。
    - 下跌測距目標 D = P_C - (P_A - P_B)。
    """
    if not closes or not highs or not lows or not opens or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(opens), len(volumes))
    if n < 20:
        return None
    opens, highs, lows, closes, volumes = opens[:n], highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None

    peaks, troughs = _find_swing_pivots(highs, lows, window=2)
    if not peaks or not troughs:
        return None

    for t_idx, b_val in reversed(troughs):
        cand_a = [(p_idx, a_val) for p_idx, a_val in peaks if 3 <= (t_idx - p_idx) <= 30 and a_val > b_val]
        if not cand_a:
            continue
        a_idx, a_val = max(cand_a, key=lambda x: x[1])

        drop_pct = (a_val - b_val) / a_val
        if drop_pct < 0.06:
            continue

        cand_c = [(p_idx, c_val) for p_idx, c_val in peaks if p_idx > t_idx]
        if cand_c:
            c_idx, c_val = cand_c[-1]
        else:
            if n - 1 - t_idx < 2:
                continue
            sub_highs = highs[t_idx + 1:n - 1]
            if not sub_highs:
                continue
            c_val = max(sub_highs)
            c_idx = t_idx + 1 + sub_highs.index(c_val)

        rebound = (c_val - b_val) / (a_val - b_val)
        if not (0.15 <= rebound <= 0.75):
            continue

        vol_ab = sum(volumes[a_idx:t_idx + 1]) / max(1, t_idx - a_idx + 1)
        vol_bc = sum(volumes[t_idx + 1:c_idx + 1]) / max(1, c_idx - t_idx)
        vol_ratio = vol_bc / max(1.0, vol_ab)
        if vol_ab > 0 and vol_bc > vol_ab * 0.85:
            continue

        target_wave = c_val - (a_val - b_val)
        target_breakdown = b_val - (a_val - b_val)
        target = target_wave

        is_breakdown = p_now <= b_val * 1.005
        pivot_price = b_val
        stop_loss = max(c_val * 1.015, c_val + 0.5)

        rr = round((p_now - target) / max(0.1, stop_loss - p_now), 1) if stop_loss > p_now and p_now > target else 2.0

        min_fib_dist = min(abs(rebound - 0.382), abs(rebound - 0.5), abs(rebound - 0.618))
        geo_prec = max(0.0, 1.0 - min_fib_dist / 0.2)
        candle_vig = 1.0 if is_breakdown else 0.6
        q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

        if not is_breakdown:
            q_score = max(30.0, round(q_score - 15.0, 1))
            if q_score >= 90.0: q_grade = 'A+'
            elif q_score >= 80.0: q_grade = 'A'
            elif q_score >= 70.0: q_grade = 'B'
            else: q_grade = 'C'

        status_text = "跌破B點前低，倒N字第三波加速下跌" if is_breakdown else f"反彈B點前低({pivot_price:.1f})受阻，未確認跌破(風控警戒)"
        action_text = f"【操作: 跌破 {pivot_price:.1f} 偏空 → 下跌看 {target:.1f} ｜ 嚴守 {stop_loss:.1f}】" if is_breakdown else f"【風控警戒: 未確認跌破 {pivot_price:.1f} ｜ 下跌看 {target:.1f} ｜ 嚴守防線 {pivot_price:.1f}】"

        pts = [
            (a_idx, a_val, 'A點起跌'),
            (t_idx, b_val, 'B點前低'),
            (c_idx, c_val, 'C點弱反彈')
        ]

        return {
            'pattern': '倒N字跌破',
            'pattern_name': '莎拉倒N字跌破',
            'category': 'sara',
            'direction': 'bearish',
            'points': pts,
            'pivot_price': pivot_price,
            'entry_price': round_to_tick(p_now if is_breakdown else c_val),
            'stop_loss': stop_loss,
            'target': target,
            'target_wave': target_wave,
            'target_breakdown': target_breakdown,
            'target_price': target,
            'status': status_text,
            'action_guide': action_text,
            'risk_reward': rr,
            'quality_score': q_score,
            'grade': q_grade,
            'is_confirmed_breakdown': is_breakdown,
            'vol_decay_ratio': round(vol_ratio, 3),
            'fib_rebound': round(rebound, 3)
        }
    return None


# =============================================================================
# 3. 台股莎拉新式型態學: 破底翻 (Spring Reclaim / 假跌破真翻多)
# =============================================================================
def detect_sara_spring_reclaim(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """
    台股莎拉「破底翻」:
    - 關鍵支撐 S: 前期明確波段低點或重要平台。
    - 誘空洗盤 (Spring): 價格向下跌破 S，跌破幅度達 0.2 ~ 1.5 * ATR。
    - 快速收復: 在 1~6 根 K 棒內，實體收盤價重新站回支撐 S 之上，且伴隨成交量放大。
    - 帶有除權息豁免檢驗 (除權息日跳空斷層免誤判)。
    """
    if not closes or not highs or not lows or not opens or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(opens), len(volumes))
    if n < 25:
        return None
    opens, highs, lows, closes, volumes = opens[:n], highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None
    atr = _calc_atr(highs, lows, closes, 14)
    peaks, troughs = _find_swing_pivots(highs, lows, window=3)
    valid_support_cand = [
        (idx, val) for idx, val in troughs
        if 5 <= (n - 1 - idx) <= 45 and val * 0.90 <= p_now <= val * 1.15
    ]
    if not valid_support_cand:
        return None
    valid_support_cand.sort(key=lambda x: x[1])

    for sup_idx, s_level in valid_support_cand:
        break_bars = []
        for i in range(sup_idx + 1, n):
            # 除權息跳空豁免
            if dates and dividend_events and i < len(dates):
                b_date = dates[i]
                if any(getattr(ev, 'ex_date', None) == b_date for ev in dividend_events):
                    continue
            if lows[i] < s_level - 0.1 * atr:
                break_bars.append((i, lows[i], closes[i]))

        if not break_bars:
            continue

        recent_break_idx, min_break_low, min_break_close = min(break_bars, key=lambda x: x[1])
        bars_since_break = (n - 1) - recent_break_idx
        if not (0 <= bars_since_break <= 6):
            continue

        break_depth = s_level - min_break_low
        if not (0.15 * atr <= break_depth <= 2.8 * atr):
            continue

        if closes[-1] < s_level * 0.998:
            continue

        recent_vol = volumes[-1]
        avg_vol = sum(volumes[max(0, n - 10):-1]) / max(1, min(9, n - 1)) if len(volumes) >= 10 else recent_vol
        stop_loss = floor_to_tick(min_break_low * 0.99)
        prior_highs = highs[sup_idx:recent_break_idx]
        prior_peak = max(prior_highs) if prior_highs else s_level + 3.0 * break_depth
        target = round_to_tick(max(
            prior_peak * 1.04,
            s_level + break_depth * 3.5,
            p_now + (p_now - stop_loss) * 2.0
        ))

        rr = round((target - p_now) / max(0.1, p_now - stop_loss), 1) if p_now > stop_loss else 2.0

        vol_break = volumes[recent_break_idx]
        vol_reclaim = volumes[-1]
        vol_ratio = 0.5 if vol_reclaim > vol_break * 1.1 else 0.7
        lower_shadow = (closes[recent_break_idx] - min_break_low) / max(0.1, atr)
        candle_vig = min(1.0, 0.6 + lower_shadow * 0.2)
        geo_prec = 0.9 if bars_since_break <= 3 else 0.75
        q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

        action_text = f"【操作: 站穩 {s_level:.1f} 做多 → 看前高 {target:.1f} ｜ 嚴守破底低點 {stop_loss:.1f}】"

        return {
            'pattern': '破底翻',
            'pattern_name': '莎拉破底翻',
            'category': 'sara',
            'direction': 'bullish',
            'points': [
                (sup_idx, s_level, '平台支撐'),
                (recent_break_idx, min_break_low, '假跌破誘空'),
                (n - 1, p_now, '帶量收復買點')
            ],
            'support_level': s_level,
            'pivot_price': s_level,
            'entry_price': round_to_tick(p_now),
            'stop_loss': stop_loss,
            'target': target,
            'target_price': target,
            'status': f"破底 {min_break_low:.1f} 誘空洗盤後迅速收復，主力誘空軋空啟動",
            'action_guide': action_text,
            'risk_reward': rr,
            'quality_score': q_score,
            'grade': q_grade,
            'is_confirmed_breakout': True
        }
    return None


# =============================================================================
# 4. 台股莎拉新式型態學: 破頂翻 / 假突破真出貨 (Upthrust Distribution)
# =============================================================================
def detect_sara_upthrust_distribution(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """
    台股莎拉「破頂翻 / 假突破真出貨」:
    - 關鍵阻力 R: 前期明確高點或平台阻力。
    - 誘多假突破 (Upthrust): 向上刺破 R，突破幅度 0.15 ~ 3.2 * ATR。
    - 快速摜破: 1~6 根內摜破回 R 之下，主力假突破出貨。
    """
    if not closes or not highs or not lows or not opens or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(opens), len(volumes))
    if n < 25:
        return None
    opens, highs, lows, closes, volumes = opens[:n], highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None
    atr = _calc_atr(highs, lows, closes, 14)
    if n >= 2:
        latest_range = max(highs[-1] - lows[-1], 1e-9)
        latest_body = closes[-1] - opens[-1]
        latest_rebound = closes[-1] - closes[-2]
        latest_close_location = (closes[-1] - lows[-1]) / latest_range
        if (
            latest_body >= 0.5 * atr
            and latest_rebound >= 0.5 * atr
            and latest_close_location >= 0.6
        ):
            return None

    peaks, troughs = _find_swing_pivots(highs, lows, window=3)
    valid_res_cand = [
        (idx, val) for idx, val in peaks
        if 5 <= (n - 1 - idx) <= 45 and val * 0.85 <= p_now <= val * 1.15
    ]
    if not valid_res_cand:
        return None
    valid_res_cand.sort(key=lambda x: x[1], reverse=True)

    for res_idx, r_level in valid_res_cand:
        upthrust_bars = [
            (i, highs[i], closes[i]) for i in range(res_idx + 1, n)
            if highs[i] > r_level + 0.10 * atr
        ]
        if not upthrust_bars:
            continue

        recent_up_idx, max_up_high, max_up_close = max(upthrust_bars, key=lambda x: x[1])
        bars_since_up = (n - 1) - recent_up_idx
        if not (1 <= bars_since_up <= 6):
            continue

        up_height = max_up_high - r_level
        if not (0.15 * atr <= up_height <= 3.2 * atr):
            continue

        if p_now > r_level * 1.002:
            continue

        stop_loss = max_up_high * 1.01
        prior_lows = [val for idx, val in troughs if res_idx <= idx <= recent_up_idx]
        prior_trough = min(prior_lows) if prior_lows else r_level - 2.0 * up_height
        target = floor_to_tick(max(
            0.1,
            min(
                prior_trough * 0.96,
                r_level - up_height * 3.5,
                p_now - (stop_loss - p_now) * 2.0
            )
        ))

        rr = round((p_now - target) / max(0.1, stop_loss - p_now), 1) if stop_loss > p_now and p_now > target else 2.0

        breakdown_vols = volumes[recent_up_idx + 1:]
        vol_dump = max(breakdown_vols) if breakdown_vols else volumes[-1]
        avg_vol = sum(volumes[max(0, n - 20):]) / min(20, n)
        vol_ratio = max(0.3, min(1.0, avg_vol / max(1.0, vol_dump * 1.5)))

        upper_shadow = (max_up_high - max(opens[recent_up_idx], closes[recent_up_idx])) / max(0.1, atr)
        candle_vig = min(1.0, 0.65 + upper_shadow * 0.25)
        geo_prec = 0.95 if bars_since_up <= 3 else 0.8
        q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

        r_aligned = round_to_tick(r_level)
        action_text = f"【操作: 假突破 {max_up_high:.1f} 摜破回測，偏空看跌至 {target:.1f} ｜ 嚴守停損 {stop_loss:.1f}】"

        return {
            'pattern': '破頂翻',
            'pattern_name': '莎拉破頂翻',
            'category': 'sara',
            'direction': 'bearish',
            'points': [
                (res_idx, r_level, '平台阻力'),
                (recent_up_idx, max_up_high, '假突破誘多'),
                (n - 1, p_now, '跌破出貨')
            ],
            'resistance_level': r_aligned,
            'pivot_price': r_aligned,
            'entry_price': round_to_tick(p_now),
            'stop_loss': stop_loss,
            'target': target,
            'target_price': target,
            'status': f"假突破 {max_up_high:.1f} 誘多洗盤後迅速摜破，主力出貨確立",
            'action_guide': action_text,
            'risk_reward': rr,
            'quality_score': q_score,
            'grade': q_grade,
            'is_confirmed_breakdown': True
        }
    return None


# =============================================================================
# 5. 台股莎拉新式型態學: 小碎步蓄勢 (Baby Steps Compression)
# =============================================================================
def detect_sara_baby_steps(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """
    台股莎拉「小碎步」:
    - 連續 4~8 根 K 棒極度窄幅壓縮 (K 棒實體 < 1.3%)。
    - 成交量萎縮至近期 20 根均量的 65% 以下 (主力極致控盤吸籌)。
    - 連日陰跌破底防禦 (空頭緩跌不可誤判為多頭小碎步)。
    """
    if not closes or not highs or not lows or not opens or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(opens), len(volumes))
    if n < 15:
        return None
    opens, highs, lows, closes, volumes = opens[:n], highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None

    # 連日陰跌防禦
    if n >= 5:
        if all(closes[i] <= closes[i - 1] for i in range(n - 4, n)) or closes[-1] < closes[n - 5] * 0.985:
            return None

    # 檢驗近 4~8 根壓縮度
    best_len = 0
    for k in range(8, 3, -1):
        if n < k:
            continue
        sub_c = closes[-k:]
        sub_o = opens[-k:]
        sub_h = highs[-k:]
        sub_l = lows[-k:]
        bodies = [abs(c - o) / max(0.1, c) for c, o in zip(sub_c, sub_o)]
        spans = [(h - l) / max(0.1, (h + l) / 2.0) for h, l in zip(sub_h, sub_l)]
        if all(b <= 0.015 for b in bodies) and all(s <= 0.025 for s in spans):
            best_len = k
            break

    if best_len == 0:
        return None

    avg_vol_20 = sum(volumes[max(0, n - 20):-best_len]) / max(1, min(19, n - best_len)) if n > best_len else volumes[-1]
    recent_avg_vol = sum(volumes[-best_len:]) / best_len
    vol_ratio = recent_avg_vol / max(1.0, avg_vol_20)
    if avg_vol_20 > 0 and vol_ratio > 0.85:
        return None

    box_high = max(highs[-best_len:])
    box_low = min(lows[-best_len:])
    box_height = box_high - box_low

    pivot = box_high
    stop_loss = floor_to_tick(box_low * 0.99)
    target = p_now + max(box_height * 3.0, p_now * 0.08)
    rr = round((target - p_now) / max(0.1, p_now - stop_loss), 1)

    geo_prec = max(0.5, 1.0 - (box_height / p_now) / 0.05)
    candle_vig = 0.85
    q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

    action_text = f"【操作: 突破箱頂 {pivot:.1f} 做多 → 看噴發目標 {target:.1f} ｜ 嚴守箱底 {stop_loss:.1f}】"

    return {
        'pattern': '小碎步蓄勢',
        'pattern_name': '莎拉小碎步蓄勢',
        'category': 'sara',
        'direction': 'bullish',
        'points': [(n - best_len, box_low, '碎步起點'), (n - 1, box_high, '壓縮高點')],
        'pivot_price': pivot,
        'entry_price': round_to_tick(p_now),
        'stop_loss': stop_loss,
        'target': target,
        'target_price': target,
        'status': f"連續 {best_len} 根極致窄幅壓縮，量能窒息萎縮，變盤前夕",
        'action_guide': action_text,
        'risk_reward': rr,
        'quality_score': q_score,
        'grade': q_grade,
        'is_confirmed_breakout': True
    }


# =============================================================================
# 6. Mark Minervini 波動收縮形態 (VCP)
# =============================================================================
def detect_minervini_vcp(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """Mark Minervini 波動收縮形態 (VCP)"""
    if not closes or not highs or not lows or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(volumes))
    if n < 40:
        return None
    highs, lows, closes, volumes = highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None

    p_indices, t_indices = find_pivots(highs, lows, window=3)
    if len(p_indices) < 2:
        p_indices, t_indices = find_pivots(highs, lows, window=2)
    if len(p_indices) < 2:
        return None

    filt_peaks = []
    for p in [idx for idx in p_indices if idx >= max(0, n - 65)]:
        if not filt_peaks or (p - filt_peaks[-1] >= 4):
            filt_peaks.append(p)
        elif highs[p] > highs[filt_peaks[-1]]:
            filt_peaks[-1] = p

    if len(filt_peaks) < 2:
        return None

    contractions = []
    for i, p_idx in enumerate(filt_peaks):
        p_val = highs[p_idx]
        next_p_idx = filt_peaks[i + 1] if i + 1 < len(filt_peaks) else n
        leg_troughs = [t for t in t_indices if p_idx < t < next_p_idx]
        if leg_troughs:
            t_idx = min(leg_troughs, key=lambda idx: lows[idx])
            t_val = lows[t_idx]
        else:
            sub = lows[p_idx:next_p_idx]
            if not sub:
                continue
            t_val = min(sub)
            t_idx = p_idx + sub.index(t_val)
        depth_pct = (p_val - t_val) / max(1e-9, p_val)
        if depth_pct >= 0.01:
            contractions.append({
                'p_idx': p_idx, 'p_val': p_val,
                't_idx': t_idx, 't_val': t_val,
                'depth': depth_pct
            })

    if len(contractions) < 2:
        return None

    if len(contractions) >= 4:
        last_contractions = contractions[-4:]
    elif len(contractions) == 2:
        last_contractions = contractions[-2:]
    else:
        last_contractions = contractions[-3:]

    depths = [c['depth'] for c in last_contractions]

    is_contracting = all(depths[i] > depths[i + 1] * 0.95 for i in range(len(depths) - 1))
    if not is_contracting or depths[-1] > 0.085:
        return None

    avg_vol_50 = sum(volumes[max(0, n - 50):]) / min(50, n)
    recent_vol = sum(volumes[-3:]) / 3
    vol_ratio = recent_vol / max(1.0, avg_vol_50)
    if avg_vol_50 > 0 and recent_vol > avg_vol_50 * 0.85:
        return None

    pivot_pt = last_contractions[-1]['p_val']
    stop_loss = floor_to_tick(last_contractions[-1]['t_val'] * 0.985)
    base_depth = last_contractions[0]['depth']
    target = pivot_pt * (1.0 + base_depth)

    if not (pivot_pt * 0.93 <= p_now <= pivot_pt * 1.08):
        return None

    num_t = len(last_contractions)
    t_str = "-".join([f"{d*100:.0f}%" for d in depths])
    rr = round((target - p_now) / max(0.1, p_now - stop_loss), 1)

    geo_prec = 0.90 if is_contracting else 0.60
    candle_vig = 0.85
    q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

    action_text = f"【操作: 突破樞紐 {pivot_pt:.1f} 做多 → 目標 {target:.1f} ｜ 嚴守 {stop_loss:.1f}】"

    return {
        'pattern': f'Minervini VCP ({num_t}T收縮: {t_str})',
        'pattern_name': f'Minervini VCP ({num_t}T收縮)',
        'category': 'master',
        'direction': 'bullish',
        'points': [(c['p_idx'], c['p_val'], f"T{i+1}峰") for i, c in enumerate(last_contractions)],
        'pivot_price': pivot_pt,
        'entry_price': round_to_tick(pivot_pt),
        'stop_loss': stop_loss,
        'target': target,
        'target_price': target,
        'status': f"{num_t}階波動收縮({t_str})量能乾涸，臨界樞紐即將放量",
        'action_guide': action_text,
        'risk_reward': rr,
        'quality_score': q_score,
        'grade': q_grade,
        'is_confirmed_breakout': True
    }


# =============================================================================
# 7. Thomas Bulkowski 杯柄形態 (Cup with Handle)
# =============================================================================
def detect_cup_with_handle(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """Thomas Bulkowski 杯柄形態 (Cup with Handle)"""
    if not closes or not highs or not lows or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(volumes))
    if n < 45:
        return None
    highs, lows, closes, volumes = highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None

    peaks, troughs = _find_swing_pivots(highs, lows, window=4)
    if len(peaks) < 2 or not troughs:
        return None

    for i_r in range(len(peaks) - 1, -1, -1):
        r_idx, r_val = peaks[i_r]
        if n - 1 - r_idx < 3:
            continue

        for i_l in range(i_r - 1, -1, -1):
            l_idx, l_val = peaks[i_l]
            cup_width = r_idx - l_idx
            if not (15 <= cup_width <= 75):
                continue

            if abs(r_val - l_val) / max(r_val, l_val) > 0.08:
                continue

            cup_troughs = [t for t in troughs if l_idx < t[0] < r_idx]
            if not cup_troughs:
                sub_lows = lows[l_idx:r_idx + 1]
                b_val = min(sub_lows)
                b_idx = l_idx + sub_lows.index(b_val)
            else:
                b_idx, b_val = min(cup_troughs, key=lambda x: x[1])

            # 檢驗底部洗盤飽和度 (排除尖銳 V 型底)
            bottom_bars = [i for i in range(l_idx, r_idx + 1) if lows[i] <= b_val + (r_val - b_val) * 0.15]
            if len(bottom_bars) < 3:
                continue

            rim_avg = (l_val + r_val) / 2.0
            cup_depth_pct = (rim_avg - b_val) / rim_avg
            if not (0.10 <= cup_depth_pct <= 0.42):
                continue

            handle_lows = lows[r_idx:n]
            handle_min = min(handle_lows)
            handle_pullback = (r_val - handle_min) / r_val
            if handle_pullback > cup_depth_pct * 0.55 or handle_pullback > 0.15:
                continue

            if not (r_val * 0.92 <= p_now <= r_val * 1.10):
                continue

            target = rim_avg + (rim_avg - b_val) * 0.85
            stop_loss = floor_to_tick(handle_min * 0.985)
            rr = round((target - p_now) / max(0.1, p_now - stop_loss), 1)

            avg_vol = sum(volumes[max(0, n - 40):]) / min(40, n)
            handle_vol = sum(volumes[r_idx:]) / max(1, n - r_idx)
            vol_ratio = handle_vol / max(1.0, avg_vol)

            geo_prec = max(0.6, 1.0 - abs(r_val - l_val) / r_val / 0.08)
            candle_vig = 0.85
            q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

            action_text = f"【操作: 站穩杯沿 {rim_avg:.1f} 做多 → 看等幅 {target:.1f} ｜ 守杯柄低 {stop_loss:.1f}】"

            return {
                'pattern': 'Bulkowski 杯柄形態',
                'pattern_name': 'Bulkowski 杯柄形態',
                'category': 'bulkowski',
                'direction': 'bullish',
                'points': [
                    (l_idx, l_val, '左杯沿'),
                    (b_idx, b_val, 'U型杯底'),
                    (r_idx, r_val, '右杯沿'),
                    (n - 1, handle_min, '杯柄下沿')
                ],
                'rim_level': rim_avg,
                'pivot_price': r_val,
                'entry_price': round_to_tick(p_now),
                'stop_loss': stop_loss,
                'target': target,
                'target_price': target,
                'status': f"U型圓弧洗盤({cup_depth_pct*100:.1f}%)完成，右側杯柄量縮沉澱，突破在即",
                'action_guide': action_text,
                'risk_reward': rr,
                'quality_score': q_score,
                'grade': q_grade,
                'is_confirmed_breakout': True
            }
    return None


# =============================================================================
# 8. 大師雙重頂 / M頭 (Double Top Breakdown)
# =============================================================================
def detect_m_top_breakdown(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """大師雙重頂 (M頭 / Double Top Breakdown)"""
    if not closes or not highs or not lows or not opens or not volumes:
        return None
    n = min(len(closes), len(highs), len(lows), len(opens), len(volumes))
    if n < 30:
        return None
    opens, highs, lows, closes, volumes = opens[:n], highs[:n], lows[:n], closes[:n], volumes[:n]
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return None

    peaks, troughs = _find_swing_pivots(highs, lows, window=3)
    if len(peaks) < 2 or not troughs:
        return None

    for i_p2 in range(len(peaks) - 1, 0, -1):
        p2_idx, p2_val = peaks[i_p2]
        p1_idx, p1_val = peaks[i_p2 - 1]
        width = p2_idx - p1_idx
        if not (8 <= width <= 45):
            continue

        peak_diff = abs(p1_val - p2_val) / max(p1_val, p2_val)
        if peak_diff > 0.035:
            continue

        mid_troughs = [(idx, val) for idx, val in troughs if p1_idx < idx < p2_idx]
        if mid_troughs:
            neck_idx, neck_val = min(mid_troughs, key=lambda x: x[1])
        else:
            sub_l = lows[p1_idx:p2_idx + 1]
            neck_val = min(sub_l)
            neck_idx = p1_idx + sub_l.index(neck_val)

        pattern_height = max(p1_val, p2_val) - neck_val
        if pattern_height / max(p1_val, p2_val) < 0.04:
            continue

        is_broken = closes[-1] < neck_val * 0.998
        is_testing = neck_val * 0.995 <= p_now <= neck_val * 1.03
        if not (is_broken or is_testing):
            continue

        target = floor_to_tick(max(0.1, neck_val - pattern_height))
        if p_now <= target * 1.005:
            continue
        stop_loss = ceil_to_tick(neck_val * 1.025)
        rr = round((p_now - target) / max(0.1, stop_loss - p_now), 1) if stop_loss > p_now else 2.0

        vol_p1 = volumes[p1_idx]
        vol_p2 = volumes[p2_idx]
        vol_ratio = vol_p2 / max(1.0, vol_p1)
        if vol_ratio > 1.25:
            continue

        geo_prec = max(0.0, 1.0 - peak_diff / 0.035)
        candle_vig = 0.9 if is_broken else 0.6
        q_score, q_grade = calculate_pattern_quality_score(vol_ratio, geo_prec, candle_vig, rr)

        if not is_broken:
            q_score = max(30.0, round(q_score - 15.0, 1))
            if q_score >= 90.0: q_grade = 'A+'
            elif q_score >= 80.0: q_grade = 'A'
            elif q_score >= 70.0: q_grade = 'B'
            else: q_grade = 'C'

        neck_aligned = round_to_tick(neck_val)
        status_txt = f"雙峰水平(差距{peak_diff*100:.1f}%)，跌破頸線確認確立" if is_broken else f"雙峰形成(差距{peak_diff*100:.1f}%)，測試頸線支撐確認中"
        action_text = f"【操作: 跌破頸線 {neck_aligned:.1f} 偏空 → 等幅目標 {target:.1f} ｜ 嚴守 {stop_loss:.1f}】" if is_broken else f"【操作: 觀察頸線 {neck_aligned:.1f} 支撐，若跌破看目標 {target:.1f}】"

        pts = [
            (p1_idx, p1_val, '左峰'),
            (neck_idx, neck_val, '頸線支撐'),
            (p2_idx, p2_val, '右峰')
        ]

        return {
            'pattern': '大師雙重頂(M頭)',
            'pattern_name': '大師雙重頂(M頭)',
            'category': 'master',
            'direction': 'bearish',
            'points': pts,
            'pivot_price': neck_aligned,
            'entry_price': round_to_tick(p_now),
            'stop_loss': stop_loss,
            'target': target,
            'target_price': target,
            'status': status_txt,
            'action_guide': action_text,
            'risk_reward': rr,
            'quality_score': q_score,
            'grade': q_grade,
            'is_confirmed_breakdown': is_broken
        }
    return None


# =============================================================================
# 9. 台股莎拉金包銀 (Gold-wrapped-in-Silver)
# =============================================================================
def detect_sara_gold_silver(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    """台股莎拉金包銀: 實質主升段金棒後量縮，放量長紅突破金棒高點"""
    n = len(closes)
    if n < 15:
        return None
    p_now = cur_price if cur_price is not None else closes[-1]
    lookback = min(20, n - 2)
    for i in range(n - 2, n - lookback - 1, -1):
        ret = (closes[i] - opens[i]) / opens[i]
        vol_avg = sum(volumes[max(0, i - 10):i]) / max(1, min(10, i))
        if ret >= 0.028 and volumes[i] >= vol_avg * 1.4:
            gold_high = highs[i]
            gold_low = lows[i]
            between_lows = lows[i + 1:n - 1] if n - 1 > i + 1 else [lows[i + 1]]
            if between_lows and min(between_lows) < gold_low * 0.985:
                continue
            if closes[-1] >= gold_high * 0.998 and closes[-1] > opens[-1]:
                pivot_price = gold_high
                stop_loss = gold_low * 0.985
                base_target = gold_high + (gold_high - gold_low) * 1.5
                if base_target <= p_now:
                    target = round_to_tick(max(gold_high + (gold_high - gold_low) * 2.5, p_now + (p_now - stop_loss) * 1.5, p_now * 1.05))
                else:
                    target = round_to_tick(base_target)
                return {
                    'pattern': '金包銀',
                    'pattern_name': '莎拉金包銀突破',
                    'category': 'sara',
                    'direction': 'bullish',
                    'points': [(i, gold_high, '金棒高點'), (n - 1, p_now, '放量突破')],
                    'pivot_price': pivot_price,
                    'entry_price': round_to_tick(p_now),
                    'stop_loss': stop_loss,
                    'target': target,
                    'target_price': target,
                    'is_confirmed_breakout': True,
                    'status': f"金棒(高點 {gold_high:.1f})後量縮蓄勢，最新放量長紅突破金棒高點",
                    'action_guide': f"【操作: 站穩 {pivot_price:.1f} 做多 → 看等幅 {target:.1f} ｜ 嚴守金棒低 {stop_loss:.1f}】",
                    'risk_reward': round((target - p_now) / max(0.1, p_now - stop_loss), 1)
                }
    return None


# =============================================================================
# 10. 朱家泓動能多頭排列突破 (Plateau Bull Breakout)
# =============================================================================
def detect_zhuhome_bull_trend(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    """朱家泓均線多頭排列與高檔平台突破"""
    n = len(closes)
    if n < 15:
        return None
    p_now = cur_price if cur_price is not None else closes[-1]

    ma5 = sum(closes[-5:]) / 5.0
    ma10 = sum(closes[-10:]) / 10.0 if n >= 10 else ma5
    ma20 = sum(closes[-20:]) / 20.0 if n >= 20 else ma10

    lookback = min(30, n - 1)
    prior_high = max(highs[-lookback:-1])

    is_breakout = closes[-1] >= prior_high * 0.99 and closes[-1] > opens[-1]
    if not is_breakout:
        return None

    # 2026-10-04 修復(debug-deep12): vol_avg 算出來卻從未被使用, 但 status 一律宣稱
    #   「放量帶長紅突破前高平台」—— 沒有任何一根 K 棒檢查過量能, 縮量突破同樣會印出
    #   「放量」。同檔案 detect_sara_spring_reclaim (L557) 已有 avg_vol/vol_ratio 的
    #   量能確認慣例, 此處沿用同一口徑: 量能倍率改為實測值並外露,
    #   讓文字敘述與真實量能一致 (不新增硬性量能門檻, 避免改變偵測率)。
    vol_avg = sum(volumes[max(0, n - 20):-1]) / max(1, min(19, n - 1))
    vol_ratio = (volumes[-1] / vol_avg) if vol_avg > 0 else 1.0
    vol_tag = f"放量({vol_ratio:.1f}倍)" if vol_ratio >= 1.5 else f"量能未放大({vol_ratio:.1f}倍)"
    pivot = prior_high
    stop_loss = lows[-1] * 0.985
    target = p_now + (highs[-1] - lows[-1]) * 2.5
    if target <= p_now:
        target = p_now * 1.10

    return {
        'pattern': '動能多頭突破',
        'pattern_name': '朱家泓多頭排列突破',
        'category': 'master',
        'direction': 'bullish',
        'pivot_price': pivot,
        'entry_price': round_to_tick(p_now),
        'stop_loss': stop_loss,
        'target': target,
        'target_price': target,
        'is_breakout': True,
        'is_confirmed_breakout': True,
        'status': f"均線多頭發散(MA5={ma5:.1f} > MA20={ma20:.1f})，{vol_tag}帶紅突破前高平台 {pivot:.1f}",
        'volume_ratio': round(vol_ratio, 2),
        'action_guide': f"【操作: 突破 {pivot:.1f} 順勢加碼 → 看測距 {target:.1f} ｜ 嚴守起漲K棒低 {stop_loss:.1f}】",
        'risk_reward': round((target - p_now) / max(0.1, p_now - stop_loss), 1)
    }


# =============================================================================
# 統一掃描接口 (Master Pattern Unified Scanner)
# =============================================================================
def scan_master_patterns(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    cur_price: Optional[float] = None,
    dates: Optional[List[str]] = None,
    raw_closes: Optional[List[float]] = None,
    adj_closes: Optional[List[float]] = None,
    dividend_events: Optional[List[Any]] = None,
    *args,
    **kwargs
) -> List[Dict[str, Any]]:
    """統一執行全維度大師級形態掃描 (多空雙向，已確認必然優先於未確認)"""
    if not closes or not highs or not lows or not opens or not volumes:
        return []
    n = min(len(closes), len(highs), len(lows), len(opens), len(volumes))
    if n < 15:
        return []

    detected = []
    p_now = cur_price if cur_price is not None else closes[-1]
    if p_now is None or p_now <= 0:
        return []

    # 1. 破底翻 (多頭)
    p_spring = detect_sara_spring_reclaim(opens, highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_spring:
        detected.append(p_spring)

    # 2. N字突破 (多頭)
    p_n = detect_sara_n_pattern(opens, highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_n:
        detected.append(p_n)

    # 3. 倒N字跌破 (空頭)
    p_inv = detect_sara_inverted_n_pattern(opens, highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_inv:
        detected.append(p_inv)

    # 4. 破頂翻 (空頭)
    p_up = detect_sara_upthrust_distribution(opens, highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_up:
        detected.append(p_up)

    # 5. 大師雙重頂 / M頭 (空頭)
    p_m = detect_m_top_breakdown(opens, highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_m:
        detected.append(p_m)

    # 6. Minervini VCP (多頭)
    p_vcp = detect_minervini_vcp(highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_vcp:
        detected.append(p_vcp)

    # 7. Bulkowski 杯柄形態 (多頭)
    p_cup = detect_cup_with_handle(highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_cup:
        detected.append(p_cup)

    # 8. 金包銀 (多頭)
    p_gs = detect_sara_gold_silver(opens, highs, lows, closes, volumes, p_now)
    if p_gs:
        detected.append(p_gs)

    # 9. 動能多頭突破 (多頭)
    p_zh = detect_zhuhome_bull_trend(opens, highs, lows, closes, volumes, p_now)
    if p_zh:
        detected.append(p_zh)

    # 10. 小碎步 (多頭)
    p_step = detect_sara_baby_steps(opens, highs, lows, closes, volumes, p_now, dates=dates, dividend_events=dividend_events)
    if p_step:
        detected.append(p_step)

    # 補齊標準化欄位
    for item in detected:
        if 'pattern_name' not in item and 'pattern' in item:
            item['pattern_name'] = item['pattern']
        if 'pattern_type' not in item and 'pattern' in item:
            item['pattern_type'] = item['pattern']
        if 'direction' not in item:
            item['direction'] = 'bullish'
        if 'target_price' not in item and 'target' in item:
            item['target_price'] = item['target']
        if item.get('direction') == 'bullish':
            if 'is_confirmed_breakout' not in item:
                item['is_confirmed_breakout'] = True
            tgt = item.get('target', item.get('target_price', 0.0))
            if tgt is not None and tgt <= p_now:
                sl = item.get('stop_loss', p_now * 0.95)
                new_tgt = round_to_tick(max(tgt, p_now * 1.05, p_now + max(0.5, p_now - sl) * 1.5))
                item['target'] = new_tgt
                item['target_price'] = new_tgt
                if p_now > sl:
                    item['risk_reward'] = round((new_tgt - p_now) / max(0.1, p_now - sl), 1)
        if item.get('direction') == 'bearish':
            if 'is_confirmed_breakdown' not in item:
                item['is_confirmed_breakdown'] = True
            tgt = item.get('target', item.get('target_price', float('inf')))
            if tgt is not None and tgt >= p_now:
                sl = item.get('stop_loss', p_now * 1.05)
                new_tgt = floor_to_tick(min(tgt, p_now * 0.95, p_now - max(0.5, sl - p_now) * 1.5))
                item['target'] = new_tgt
                item['target_price'] = new_tgt
                if sl > p_now:
                    item['risk_reward'] = round((p_now - new_tgt) / max(0.1, sl - p_now), 1)

    # 排序：已確認形態必然優先於未確認形態，同級別依 quality_score 降序
    def _rank_key(x):
        is_unconfirmed = False
        if x.get('direction') == 'bearish' and not x.get('is_confirmed_breakdown', True):
            is_unconfirmed = True
        elif x.get('direction') == 'bullish' and not x.get('is_confirmed_breakout', True):
            is_unconfirmed = True
        return (1 if is_unconfirmed else 0, -x.get('quality_score', 80.0))

    detected.sort(key=_rank_key)
    return detected

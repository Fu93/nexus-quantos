#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / candlestick_reversal.py
「K 線看漲反轉形態偵測 v1」— 基於研究報告《trading_books_core.md》落地 1+2

研究依據(誠實):
  - Quanta 72 (SPY 1993-2025): 單一 K 線形態單獨使用超額勝率≈0,甚至微負。
    → 因此本模組「K 線只當觸發器, 方向必須由趨勢濾鏡把關」(落地2)。
  - Lu, Shiu & Liu 2012 (Review of Financial Economics, 0050成分股 2002-2008):
    看漲反轉形態在台股確實有樣本外獲利能力。→ 台股優先落地(落地1)。
  - kim1208 Candles_TA: 多根組合形態(吞噬/啟明星)方向一致性明顯高於單根。
    → 組合形態權重 > 單根形態。

設計原則:
  [1] 純函式, 零外部相依(只用 python 標準庫), 不吃 tw_technical 避免循環 import。
  [2] 每個形態回傳「部位(context)敏感」的分數: 趨勢末段/關鍵支撐位出現才高分,
      盤整中隨機出現降權(呼應 Nison「位置決定形態成敗」+ Quanta「the candle is a passenger」)。
  [3] 輸出「方向濾鏡建議」: 形態需與大方向共振, 否則不當獨立訊號。
  [4] 可被 forward_validate / entryzone 前向驗證框架直接呼叫做樣本外檢定。

回傳 dict 或 None:
  {
    'signal': 'bull_reversal',           # 看漲反轉
    'pattern': 'bull_engulfing',         # 最強的主要形態
    'patterns': ['bull_engulfing','hammer'],  # 同時偵測到的全部
    'strength': 0-100,                   # 形態+位置合成強度
    'position': 'trend_end'|'support'|'mid'|'noise',  # 形態出現位置
    'trend': 'downtrend'|'uptrend'|'flat'|'unknown',  # 趨勢濾鏡結果
    'trend_filter': bool,                # 是否通過趨勢濾鏡(方向共振)
    'combo': int,                        # 同時出現的看漲形態數量(多根>單根)
    'context_score': 0-100,              # 位置/上下文加分
    'ztl': float|None,                   # 關鍵支撐位(影線錨點)
  }
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import math

# ── 形態定義權重: 多根組合 > 單根 (kim1208 結論, 落地)
SINGLE_WEIGHT = 20   # 錘子/十字/倒錘(單根) — 僅觸發器, 非獨立訊號
COMBO_WEIGHT  = 40   # 看漲吞噬/啟明星/曙光初現(多根組合)

def _body(o, c): return c - o
def _upper_wick(o, c, h): return h - max(o, c)
def _lower_wick(o, c, l): return min(o, c) - l
def _range(o, c, h, l):
    r = h - l
    return r if r > 0 else (abs(c-o) if abs(c-o) > 0 else 0.0001)

def _is_bull(o, c): return c > o

# ── 單根形態 ──
def _hammer(o, c, h, l):
    """錘子: 下影線≥2倍實體, 上影線<實體, 出現在跌勢末段才有意義"""
    r = _range(o, c, h, l)
    body, uw, lw = abs(_body(o, c)), _upper_wick(o, c, h), _lower_wick(o, c, l)
    if lw <= 0: return False
    # 允許 dragonfly doji (body≈0 但長下影) — 極強錘子信號
    if body <= 0:
        return lw >= r * 0.5 and uw <= r * 0.1  # 下影超過全幅 50%, 無上影
    return lw >= 2 * body and uw <= body

def _inverted_hammer(o, c, h, l):
    """倒錘: 上影線≥2倍實體, 下影線<實體"""
    r = _range(o, c, h, l)
    body, uw, lw = abs(_body(o, c)), _upper_wick(o, c, h), _lower_wick(o, c, l)
    if body <= 0 or uw <= 0: return False
    return uw >= 2 * body and lw <= body

# ── 多根組合形態 ──
def _bull_engulfing(o, c, h, l, i):
    """看漲吞噬: 前一根陰線, 後一根長陽實體完全包住前一根實體"""
    if i < 1: return False
    if _is_bull(o[i-1], c[i-1]): return False   # 前根須陰線
    if not _is_bull(o[i], c[i]): return False   # 後根須陽線
    prev_body_low, prev_body_high = min(o[i-1], c[i-1]), max(o[i-1], c[i-1])
    cur_body_low, cur_body_high = min(o[i], c[i]), max(o[i], c[i])
    # 後根實體完全包住前根實體(上下都超出)
    if cur_body_low < prev_body_low and cur_body_high > prev_body_high:
        return True
    return False

def _morning_star(o, c, h, l, i):
    """啟明星: 陰線→小實體十字(跳空)→陽線, 三根組合, 強反轉"""
    if i < 2: return False
    if _is_bull(o[i-2], c[i-2]): return False       # 第1根陰線
    if not _is_bull(o[i], c[i]): return False       # 第3根陽線
    mid_body = abs(_body(o[i-1], c[i-1]))
    mid_range = _range(o[i-1], c[i-1], h[i-1], l[i-1])
    # 第2根為小實體(十字星)
    if mid_body > mid_range * 0.3: return False
    # 第2根實體需低於前根實體中點 (或向下跳空), 避免假陽線/高位星線誤判
    first_body_low = min(o[i-2], c[i-2])
    first_body_mid = (o[i-2] + c[i-2]) / 2
    if min(o[i-1], c[i-1]) > first_body_mid: return False
    # 收在中位以上才確認反轉
    if c[i] < first_body_mid: return False
    return True

def _piercing(o, c, h, l, i):
    """曙光初現: 陰線後, 陽線收在前陰線實體中段之上"""
    if i < 1: return False
    if _is_bull(o[i-1], c[i-1]): return False       # 前根陰線
    if not _is_bull(o[i], c[i]): return False       # 後根陽線
    prev_body_high = max(o[i-1], c[i-1])
    prev_body_low = min(o[i-1], c[i-1])
    mid = (prev_body_high + prev_body_low) / 2
    # 開盤在陰線實體之下(往下跳), 收盤收上中段
    if o[i] <= prev_body_low and c[i] > mid:
        return True
    return False

# ── 趨勢濾鏡: 判斷是否存在下跌趨勢末段(反轉最有效的位置) ──
def _trend_filter(c, lookback=40):
    """用簡單均線趨勢判斷: 下跌趨勢末段 = 價格低於中長期均線但短期開始走平/轉折。
    回傳 (trend_label, is_downtrend_end)。基線: 簡單、可重演。"""
    if not c or len(c) < lookback + 5:
        return 'unknown', False
    closes = c[-lookback:]
    ma_fast = sum(closes[-10:]) / 10 if len(closes) >= 10 else sum(closes)/len(closes)
    ma_slow = sum(closes) / len(closes)
    # 最近 5 根是否走平/轉折(跌幅收斂)
    recent = closes[-5:]
    slope = (recent[-1] - recent[0]) / recent[0] * 100 if recent[0] else 0
    below_slow = closes[-1] < ma_slow
    flattening = abs(slope) < 3.0   # 5 根漲跌幅 <3% 視為走平
    turning_up = slope > 0
    if below_slow and (flattening or turning_up):
        return 'downtrend_end', True
    if below_slow:
        return 'downtrend', False
    return 'uptrend', False

def _support_anchor(l, lookback=40):
    """影線錨點: 近期最低點(追蹤止損/目標的自然參考)"""
    if not l: return None
    return min(l[-lookback:]) if len(l) >= lookback else min(l)

def detect_reversal(o, h, l, c, lookback=40):
    """主入口: 偵測看漲反轉形態, 回傳 dict 或 None。
    o/h/l/c 為同長度 list (已 clean, 無 NaN)。最後一根為「當下」。"""
    try:
        if not c or len(c) < 3: return None
        i = len(c) - 1
        patterns_detected = []
        # 單根形態 (只看當下這根)
        if _hammer(o[i], c[i], h[i], l[i]): patterns_detected.append('hammer')
        if _inverted_hammer(o[i], c[i], h[i], l[i]): patterns_detected.append('inverted_hammer')
        # 多根組合形態
        if _bull_engulfing(o, c, h, l, i): patterns_detected.append('bull_engulfing')
        if _morning_star(o, c, h, l, i): patterns_detected.append('morning_star')
        if _piercing(o, c, h, l, i): patterns_detected.append('piercing')

        if not patterns_detected: return None

        # 位置/上下文 (Nison 核心)
        trend, is_downtrend_end = _trend_filter(c, lookback)
        # 位置分類
        if is_downtrend_end:
            position = 'trend_end'      # 下跌末段 = 最有效
        elif trend == 'downtrend':
            position = 'support'        # 下跌中(關鍵支撐附近)
        elif trend == 'uptrend':
            position = 'mid'            # 上升趨勢的回檔(次佳)
        else:
            position = 'noise'          # 盤整, 可信度最低

        # 強度合成
        combo = len(patterns_detected)
        combo_bonus = min(3, combo - 1) * 10   # 同時多個形態加分
        has_combo_pattern = any(p in ('bull_engulfing','morning_star','piercing') for p in patterns_detected)
        base_w = COMBO_WEIGHT if has_combo_pattern else SINGLE_WEIGHT
        # 位置加成
        pos_bonus = {'trend_end': 30, 'support': 20, 'mid': 10, 'noise': 0}[position]
        strength = min(100, base_w + pos_bonus + combo_bonus)

        # 趨勢濾鏡: 反轉形態需與大方向共振
        # 台股/加密看漲反轉最可貴的是「下跌末段」; 上升趨勢回檔也屬共振
        trend_filter = position in ('trend_end', 'support', 'mid')

        ztl = _support_anchor(l, lookback)

        return {
            'signal': 'bull_reversal',
            'pattern': patterns_detected[0],   # 主要形態(優先顯示組合形態)
            'patterns': patterns_detected,
            'strength': strength,
            'position': position,
            'trend': trend,
            'trend_filter': trend_filter,
            'combo': combo,
            'context_score': pos_bonus + combo_bonus,
            'ztl': ztl,
        }
    except Exception:
        return None

if __name__ == '__main__':
    # 自測: 用合成資料驗證各形態偵測
    import random
    random.seed(42)
    # 建一段下跌趨勢, 末段放一個啟明星
    o, h, l, c = [], [], [], []
    px = 100.0
    for _ in range(50):
        px -= random.uniform(0.5, 1.5)
        o.append(px + random.uniform(0, 0.5))
        c.append(px)
        h.append(max(o[-1], c[-1]) + random.uniform(0, 0.5))
        l.append(min(o[-1], c[-1]) - random.uniform(0, 0.5))
    # 手動安插啟明星三根(最後3根): 陰→十字→陽
    o[-3], c[-3], h[-3], l[-3] = 92.0, 90.0, 92.5, 89.5   # 陰
    o[-2], c[-2], h[-2], l[-2] = 90.2, 90.1, 90.6, 89.8   # 十字
    o[-1], c[-1], h[-1], l[-1] = 90.3, 93.0, 93.4, 90.0   # 陽(反轉)
    r = detect_reversal(o, h, l, c)
    print("偵測結果:", r)

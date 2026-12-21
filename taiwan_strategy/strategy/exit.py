"""
出場策略模組 (Exit)
===================
負責停損、停利、trailing stop、時間出場邏輯。

從 strategy_v4_5.py 的 _simulate_atr_exit / update_exit_prices 抽取。
"""

import numpy as np
import pandas as pd
from typing import Optional, Tuple

DEFAULT_TP1_ATR_MULT = 1.5
DEFAULT_TP2_ATR_MULT = 3.0
DEFAULT_MAX_HOLD_DAYS = 30
DEFAULT_TRAILING_ATR_MULT = 2.0
DEFAULT_TRAILING_MAX_HOLD = 240


def simulate_atr_exit(
    stock_id: str,
    entry_date: str,
    entry_price: float,
    direction: int,
    atr_at_entry: float,
    stop_mult: float,
    max_hold: int,
    period: Optional[str] = None,
    regime_at_entry: Optional[str] = None,
    price_df=None,
    partial_take_profit: bool = True,
):
    """
    模擬基於 ATR 的出場邏輯 (含 TP1 平半)

    Args:
        stock_id: 股票代碼
        entry_date: 進場日期
        entry_price: 進場價格
        direction: 方向 (1=做多, -1=做空)
        atr_at_entry: 進場時 ATR 值
        stop_mult: 停損乘數
        max_hold: 最大持有天數
        period: 週期 (short/mid/long)
        regime_at_entry: 進場市場環境
        price_df: 股價 DataFrame (get_price_cached 的輸出)，若為 None 則回傳未完成
        partial_take_profit: 是否啟用 TP1 平半

    Returns:
        (exit_price, exit_date, reason) 或 (None, None, None) 若仍未出場
    """
    if pd.isna(atr_at_entry) or atr_at_entry <= 0:
        return None, None, "無ATR資料，無法模擬出場"

    if price_df is None or len(price_df) < 1:
        return None, None, None

    price_df = price_df[price_df["date"] >= entry_date].sort_values("date").reset_index(drop=True)
    if len(price_df) < 1:
        return None, None, None

    max_hold = int(max_hold) if pd.notna(max_hold) else DEFAULT_MAX_HOLD_DAYS

    if not partial_take_profit:
        stop_price = entry_price - direction * stop_mult * atr_at_entry
        tp_price = entry_price + direction * DEFAULT_TP2_ATR_MULT * atr_at_entry
        for i, row in price_df.iterrows():
            day_open = row.get("open", row["close"])
            day_high = row.get("high", row.get("max", row["close"]))
            day_low = row.get("low", row.get("min", row["close"]))
            day_close = row["close"]

            if i == 0:
                # 進場當根 K 棒：嚴禁日內穿倉止損豁免 (No Intrabar Stop Loss Immunity)
                # 盤中最低/最高價穿透停損時，必須立即以保守從嚴原則止損結算
                if direction == 1:
                    if day_open <= stop_price:
                        return round(float(day_open), 2), row["date"], "停損觸發(開盤跳空)"
                    sl_hit = day_low <= stop_price
                    tp_hit = day_high >= tp_price
                    if sl_hit and tp_hit:
                        is_bearish = day_close <= day_open
                        dist_to_sl = abs(day_open - stop_price)
                        dist_to_tp = abs(day_open - tp_price)
                        if is_bearish or dist_to_sl <= dist_to_tp:
                            return round(stop_price, 2), row["date"], "停損觸發(雙邊衝突保守從嚴)"
                        else:
                            return round(tp_price, 2), row["date"], "停利觸發(多頭實體先觸及停利)"
                    elif sl_hit:
                        return round(stop_price, 2), row["date"], "停損觸發"
                    elif tp_hit:
                        return round(tp_price, 2), row["date"], "停利觸發"
                else:
                    if day_open >= stop_price:
                        return round(float(day_open), 2), row["date"], "停損觸發(開盤跳空)"
                    sl_hit = day_high >= stop_price
                    tp_hit = day_low <= tp_price
                    if sl_hit and tp_hit:
                        is_bullish = day_close >= day_open
                        dist_to_sl = abs(day_open - stop_price)
                        dist_to_tp = abs(day_open - tp_price)
                        if is_bullish or dist_to_sl <= dist_to_tp:
                            return round(stop_price, 2), row["date"], "停損觸發(雙邊衝突保守從嚴)"
                        else:
                            return round(tp_price, 2), row["date"], "停利觸發(空頭實體先觸及停利)"
                    elif sl_hit:
                        return round(stop_price, 2), row["date"], "停損觸發"
                    elif tp_hit:
                        return round(tp_price, 2), row["date"], "停利觸發"
                continue

            if direction == 1:
                # 隔夜跳空低開貫穿停損：以開盤價成交，杜絕跳空免疫
                if day_open <= stop_price:
                    return round(float(day_open), 2), row["date"], "停損觸發(開盤跳空)"

                sl_hit = day_low <= stop_price
                tp_hit = day_high >= tp_price

                # 單根 K 棒同時觸及停損與停利：保守風控原則判定先觸及停損
                if sl_hit and tp_hit:
                    is_bearish = day_close <= day_open
                    dist_to_sl = abs(day_open - stop_price)
                    dist_to_tp = abs(day_open - tp_price)
                    if is_bearish or dist_to_sl <= dist_to_tp:
                        return round(stop_price, 2), row["date"], "停損觸發(雙邊衝突保守從嚴)"
                    else:
                        return round(tp_price, 2), row["date"], "停利觸發(多頭實體先觸及停利)"
                elif sl_hit:
                    return round(stop_price, 2), row["date"], "停損觸發"
                elif tp_hit:
                    return round(tp_price, 2), row["date"], "停利觸發"
            else:
                # 做空：隔夜跳空高開貫穿停損
                if day_open >= stop_price:
                    return round(float(day_open), 2), row["date"], "停損觸發(開盤跳空)"

                sl_hit = day_high >= stop_price
                tp_hit = day_low <= tp_price

                if sl_hit and tp_hit:
                    is_bullish = day_close >= day_open
                    dist_to_sl = abs(day_open - stop_price)
                    dist_to_tp = abs(day_open - tp_price)
                    if is_bullish or dist_to_sl <= dist_to_tp:
                        return round(stop_price, 2), row["date"], "停損觸發(雙邊衝突保守從嚴)"
                    else:
                        return round(tp_price, 2), row["date"], "停利觸發(空頭實體先觸及停利)"
                elif sl_hit:
                    return round(stop_price, 2), row["date"], "停損觸發"
                elif tp_hit:
                    return round(tp_price, 2), row["date"], "停利觸發"

            if i >= max_hold:
                return round(float(day_close), 2), row["date"], "到期強制出場"
        if len(price_df) >= max_hold:
            last = price_df.iloc[-1]
            return round(float(last["close"]), 2), last["date"], "到期強制出場"
        return None, None, None

    # === TP1 平半邏輯 ===
    stop_price = entry_price - direction * stop_mult * atr_at_entry
    tp1_price = entry_price + direction * DEFAULT_TP1_ATR_MULT * atr_at_entry
    tp2_price = entry_price + direction * DEFAULT_TP2_ATR_MULT * atr_at_entry
    tp1_hit = False
    leg1_price, leg1_date = None, None

    for i, row in price_df.iterrows():
        day_open = float(row.get("open", row["close"]))
        day_high = float(row.get("high", row.get("max", row["close"])))
        day_low = float(row.get("low", row.get("min", row["close"])))
        day_close = float(row["close"])

        if i == 0:
            # 進場當根 K 棒：嚴禁日內穿倉止損豁免 (No Intrabar Stop Loss Immunity)
            if direction == 1:
                if day_open <= stop_price:
                    return round(float(day_open), 2), row["date"], "全額停損觸發 (未達 TP1, 開盤跳空)"
                sl_hit = day_low <= stop_price
                tp_hit = day_high >= tp1_price
                if sl_hit:
                    return round(stop_price, 2), row["date"], "全額停損觸發 (未達 TP1, 進場當日穿倉)"
                elif tp_hit:
                    tp1_hit, leg1_price, leg1_date = True, tp1_price, row["date"]
                    stop_price = entry_price
            else:
                if day_open >= stop_price:
                    return round(float(day_open), 2), row["date"], "全額停損觸發 (未達 TP1, 開盤跳空)"
                sl_hit = day_high >= stop_price
                tp_hit = day_low <= tp1_price
                if sl_hit:
                    return round(stop_price, 2), row["date"], "全額停損觸發 (未達 TP1, 進場當日穿倉)"
                elif tp_hit:
                    tp1_hit, leg1_price, leg1_date = True, tp1_price, row["date"]
                    stop_price = entry_price
            continue

        if not tp1_hit:
            if direction == 1:
                if day_open <= stop_price:
                    return round(float(day_open), 2), row["date"], "全額停損觸發 (未達 TP1, 開盤跳空)"

                sl_hit = day_low <= stop_price
                tp_hit = day_high >= tp1_price

                if sl_hit and tp_hit:
                    is_bearish = day_close <= day_open
                    dist_to_sl = abs(day_open - stop_price)
                    dist_to_tp = abs(day_open - tp1_price)
                    if is_bearish or dist_to_sl <= dist_to_tp:
                        return round(stop_price, 2), row["date"], "全額停損觸發 (未達 TP1, 雙邊衝突從嚴)"
                    else:
                        tp1_hit, leg1_price, leg1_date = True, tp1_price, row["date"]
                        stop_price = entry_price
                elif sl_hit:
                    return round(stop_price, 2), row["date"], "全額停損觸發 (未達 TP1)"
                elif tp_hit:
                    tp1_hit, leg1_price, leg1_date = True, tp1_price, row["date"]
                    stop_price = entry_price  # 剩部位停損移至成本價
            else:
                if day_open >= stop_price:
                    return round(float(day_open), 2), row["date"], "全額停損觸發 (未達 TP1, 開盤跳空)"

                sl_hit = day_high >= stop_price
                tp_hit = day_low <= tp1_price

                if sl_hit and tp_hit:
                    is_bullish = day_close >= day_open
                    dist_to_sl = abs(day_open - stop_price)
                    dist_to_tp = abs(day_open - tp1_price)
                    if is_bullish or dist_to_sl <= dist_to_tp:
                        return round(stop_price, 2), row["date"], "全額停損觸發 (未達 TP1, 雙邊衝突從嚴)"
                    else:
                        tp1_hit, leg1_price, leg1_date = True, tp1_price, row["date"]
                        stop_price = entry_price
                elif sl_hit:
                    return round(stop_price, 2), row["date"], "全額停損觸發 (未達 TP1)"
                elif tp_hit:
                    tp1_hit, leg1_price, leg1_date = True, tp1_price, row["date"]
                    stop_price = entry_price

            if i >= max_hold:
                return round(float(day_close), 2), row["date"], "到期強制出場(未達 TP1)"
        else:
            # 剩餘半數部位追蹤
            if direction == 1:
                if day_open <= stop_price:
                    actual_sl = float(day_open)
                    return round((leg1_price + actual_sl) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位開盤跳空停損"

                sl_hit = day_low <= stop_price
                tp_hit = day_high >= tp2_price

                if sl_hit and tp_hit:
                    is_bearish = day_close <= day_open
                    dist_to_sl = abs(day_open - stop_price)
                    dist_to_tp = abs(day_open - tp2_price)
                    if is_bearish or dist_to_sl <= dist_to_tp:
                        return round((leg1_price + stop_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位成本價停損"
                    else:
                        return round((leg1_price + tp2_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位 TP2 停利"
                elif sl_hit:
                    return round((leg1_price + stop_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位成本價停損"
                elif tp_hit:
                    return round((leg1_price + tp2_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位 TP2 停利"
            else:
                if day_open >= stop_price:
                    actual_sl = float(day_open)
                    return round((leg1_price + actual_sl) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位開盤跳空停損"

                sl_hit = day_high >= stop_price
                tp_hit = day_low <= tp2_price

                if sl_hit and tp_hit:
                    is_bullish = day_close >= day_open
                    dist_to_sl = abs(day_open - stop_price)
                    dist_to_tp = abs(day_open - tp2_price)
                    if is_bullish or dist_to_sl <= dist_to_tp:
                        return round((leg1_price + stop_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位成本價停損"
                    else:
                        return round((leg1_price + tp2_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位 TP2 停利"
                elif sl_hit:
                    return round((leg1_price + stop_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位成本價停損"
                elif tp_hit:
                    return round((leg1_price + tp2_price) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位 TP2 停利"

            if i >= max_hold:
                return round((leg1_price + float(day_close)) / 2, 2), row["date"], f"TP1平半({leg1_date})+ 剩部位到期出場"

    if len(price_df) >= max_hold:
        last = price_df.iloc[-1]
        if tp1_hit:
            return round((leg1_price + float(last["close"])) / 2, 2), last["date"], f"TP1平半({leg1_date})+ 剩部位到期出場"
        return round(float(last["close"]), 2), last["date"], "到期強制出場(未達 TP1)"
    return None, None, None


def simulate_trailing_exit(
    entry_price: float,
    direction: int,
    price_df: pd.DataFrame,
    atr_mult: float = 2.0,
    trailing_type: str = "atr",
    max_hold: int = 240,
):
    """
    模擬 trailing stop 出場，支援多空雙向與開盤跳空保護。

    支援兩種方式：
    - "atr": highest_close - trail_mult * atr (多) / lowest_close + trail_mult * atr (空)
    - "donchian": 最低回撤百分比 8%
    """
    if price_df is None or len(price_df) < 2:
        return None, None, "無資料"

    highest_close = float(price_df.iloc[0]["close"])
    lowest_close = float(price_df.iloc[0]["close"])

    for i, row in price_df.iterrows():
        if i == 0:
            continue

        day_open = float(row.get("open", row["close"]))
        day_close = float(row["close"])
        atr = float(row.get("atr", 0))

        # 2026-10-12 修復(P1, 深度審計): 缺 atr 欄位時 row.get("atr", 0) → atr=0 → atr 模式的
        #   trailing 門檻塌成「當日開盤/當日收盤即出場」(bar-1 出場, 且無任何痕跡)。
        #   比照 simulate_atr_exit 的 fail-closed 慣例: 無有效 ATR 就不模擬出場。
        if trailing_type == "atr" and atr <= 0:
            return None, None, "無ATR資料, 無法模擬出場"

        if direction == 1:
            # 1. 嚴格時態因果律：以昨日為止的最高價計算今日開盤 trailing stop 門檻，杜絕前視偏差
            if trailing_type == "atr":
                trailing_stop_open = highest_close - atr_mult * atr
            else:
                trailing_stop_open = highest_close * 0.92  # 8% 回撤

            # 跳空開低直接在開盤出場
            if day_open <= trailing_stop_open:
                return round(day_open, 2), row["date"], f"Trailing stop 觸發(開盤跳空, {trailing_type})"

            highest_close = max(highest_close, day_close)
            if trailing_type == "atr":
                trailing_stop = highest_close - atr_mult * atr
            else:
                trailing_stop = highest_close * 0.92  # 8% 回撤

            if day_close <= trailing_stop:
                return round(trailing_stop, 2), row["date"], f"Trailing stop 觸發 ({trailing_type})"
        else:
            # 做空：以昨日為止的最低價計算今日開盤 trailing stop 門檻
            if trailing_type == "atr":
                trailing_stop_open = lowest_close + atr_mult * atr
            else:
                trailing_stop_open = lowest_close * 1.08  # 8% 反彈回撤

            # 做空：跳空開高直接在開盤出場
            if day_open >= trailing_stop_open:
                return round(day_open, 2), row["date"], f"Trailing stop 觸發(開盤跳空, {trailing_type})"

            lowest_close = min(lowest_close, day_close)
            if trailing_type == "atr":
                trailing_stop = lowest_close + atr_mult * atr
            else:
                trailing_stop = lowest_close * 1.08  # 8% 反彈回撤

            # 2026-10-12 修復(P1, 深度審計): 做空的移動停損應在「價格漲到門檻之上」才觸發。
            #   舊碼寫 `<=`，而 lowest_close 每根都含當日收盤(lowest_close <= day_close 恆真)
            #   → 幾乎每根都判定觸發, 空單在第一根就被以 lowest_close+atr 價位平倉。
            if day_close >= trailing_stop:
                return round(trailing_stop, 2), row["date"], f"Trailing stop 觸發 ({trailing_type})"
        if i >= max_hold:
            return round(float(day_close), 2), row["date"], "到期強制出場"

    last = price_df.iloc[-1]
    return round(float(last["close"]), 2), last["date"], "到期強制出場"
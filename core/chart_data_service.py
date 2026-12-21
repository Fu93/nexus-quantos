# -*- coding: utf-8 -*-
"""
core/chart_data_service.py
================================================================================
量化圖表與微觀結構統一數據服務 (Unified Institutional Chart Data Service)
================================================================================
本模組做為前後端協同之權威資料適配層：
1. 聚合多時間週期 (日K / 週K) 行情，提供全預熱 0 缺失指標 (MA/VolMA/MACD/RSI/Chandelier)
2. 聚合微觀訂單流 (CVD 逐日累計差額 / VPIN 毒性指數)
3. 提取 SMC 智慧金錢向量 (FVG 缺口框體 / 價值區 POC/VAH/VAL)
4. 對接 core/anchored_vwap_engine，生成多錨點 (法人建倉/法說會/放量突破) 動態時序曲線
5. 封裝實戰交易計畫與風控執行矩陣 (Entry Zone, Stop Loss, TP1/TP2, RR)
6. 支援前端任意指定日期之動態 AVWAP 秒級重算
================================================================================
"""

import os
import sys
import math
import numpy as np
import pandas as pd
from typing import Dict, Any, List, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.data_provider import DataProvider
from core.anchored_vwap_engine import (
    calc_anchored_vwap_profile,
    calc_custom_anchor_vwap,
    calc_anchored_vwap_series
)
import structure_filter as sf
from core import valuation as val
import chip_cost as cc
from trailing_stop import chandelier


class ChartDataService:
    """提供標準結構化量化圖表與微觀結構數據之單一服務類別"""

    @staticmethod
    def get_symbol_chart_data(symbol_or_code: str, days: int = 260) -> Optional[Dict[str, Any]]:
        """
        為指定標的產生全維度機構級結構化圖表資料封包。
        包含：日K、週K、指標、SMC向量、AVWAP軌道束、微觀流動性與風控執行計畫。
        """
        code = str(symbol_or_code).upper().replace(".TWO", "").replace(".TW", "").strip()
        if not code:
            return None

        # 1. 取得歷史 K 線數據 (預熱 260 天以上)
        kline = DataProvider.get_kline(code, days=max(days, 260))
        if not kline or len(kline.closes) == 0:
            return None

        # 過濾成交量為 0 的休市日假 K 棒
        raw_n = len(kline.closes)
        valid_indices = [i for i in range(raw_n) if kline.volumes[i] is not None and kline.volumes[i] > 0]
        if not valid_indices:
            valid_indices = list(range(raw_n))

        dates = [str(kline.dates[i])[:10] for i in valid_indices]
        opens = [float(kline.opens[i]) for i in valid_indices]
        highs = [float(kline.highs[i]) for i in valid_indices]
        lows = [float(kline.lows[i]) for i in valid_indices]
        closes = [float(kline.closes[i]) for i in valid_indices]
        volumes = [float(kline.volumes[i]) for i in valid_indices]
        n = len(closes)

        if n < 20:
            return None

        symbol_name = getattr(kline, "name", "") or ""
        if not symbol_name or symbol_name == code:
            try:
                from core.securities_master import SecuritiesMaster
                sec = SecuritiesMaster().lookup(code)
                if sec and sec.name:
                    symbol_name = sec.name
            except Exception:
                pass
        symbol_name = symbol_name or code
        full_symbol = f"{code} {symbol_name}".strip() if symbol_name != code else code
        current_price = closes[-1]
        latest_date = dates[-1]

        # 2. 技術指標序列計算 (預熱無缺漏)
        ma20 = []
        ma60 = []
        ma120 = []
        vol_ma20 = []
        for i in range(n):
            m20 = sum(closes[max(0, i - 19):i + 1]) / min(20, i + 1) if i >= 19 else None
            m60 = sum(closes[max(0, i - 59):i + 1]) / min(60, i + 1) if i >= 59 else None
            m120 = sum(closes[max(0, i - 119):i + 1]) / min(120, i + 1) if i >= 119 else None
            vm20 = sum(volumes[max(0, i - 19):i + 1]) / min(20, i + 1) if i >= 19 else None
            ma20.append(round(m20, 2) if m20 is not None else None)
            ma60.append(round(m60, 2) if m60 is not None else None)
            ma120.append(round(m120, 2) if m120 is not None else None)
            vol_ma20.append(round(vm20, 1) if vm20 is not None else None)

        # 吊燈停損線 (Chandelier Stop)
        try:
            ch_stops, _, _ = chandelier(highs, lows, closes, n=22, mult=3.0, direction="long")
            chandelier_series = [round(float(s), 2) if s is not None else None for s in ch_stops]
        except Exception:
            chandelier_series = [None] * n

        # 訂單流 CVD (Cumulative Volume Delta) 與 Delta
        cum_cvd = 0.0
        cvd_series = []
        for i in range(n):
            rng = highs[i] - lows[i]
            pos = (closes[i] - lows[i]) / rng if rng > 0 else 0.5
            delta = volumes[i] * (2.0 * pos - 1.0)
            cum_cvd += delta
            cvd_series.append(round(cum_cvd, 1))

        # MACD (12, 26, 9)
        c_series = pd.Series(closes)
        ema12 = c_series.ewm(span=12, adjust=False).mean()
        ema26 = c_series.ewm(span=26, adjust=False).mean()
        dif = ema12 - ema26
        dea = dif.ewm(span=9, adjust=False).mean()
        macd_hist = (dif - dea) * 2.0

        # RSI 14
        delta_p = c_series.diff()
        gain = delta_p.clip(lower=0)
        loss = -delta_p.clip(upper=0)
        avg_gain = gain.rolling(14, min_periods=14).mean()
        avg_loss = loss.rolling(14, min_periods=14).mean()
        rs = avg_gain / avg_loss.replace(0, np.nan)
        rsi14 = 100.0 - (100.0 / (1.0 + rs))
        rsi14 = rsi14.fillna(50.0)

        # 組合日 K 記錄 (取最後 min(n, 120) 根供前台高精細呈現，避免過度臃腫)
        display_bars = min(n, 120)
        start_cut = n - display_bars

        daily_candles = []
        daily_ma20 = []
        daily_ma60 = []
        daily_ma120 = []
        daily_vol_ma20 = []
        daily_chandelier = []
        daily_cvd = []
        macd_hist_records = []
        dif_records = []
        dea_records = []
        rsi_records = []

        for i in range(start_cut, n):
            d_str = dates[i]
            daily_candles.append({
                "time": d_str,
                "open": round(opens[i], 2),
                "high": round(highs[i], 2),
                "low": round(lows[i], 2),
                "close": round(closes[i], 2),
                "volume": int(volumes[i])
            })
            if ma20[i] is not None:
                daily_ma20.append({"time": d_str, "value": ma20[i]})
            if ma60[i] is not None:
                daily_ma60.append({"time": d_str, "value": ma60[i]})
            if ma120[i] is not None:
                daily_ma120.append({"time": d_str, "value": ma120[i]})
            if vol_ma20[i] is not None:
                daily_vol_ma20.append({"time": d_str, "value": vol_ma20[i]})
            if chandelier_series[i] is not None:
                daily_chandelier.append({"time": d_str, "value": chandelier_series[i]})
            daily_cvd.append({"time": d_str, "value": cvd_series[i]})

            # MACD records
            h_val = round(float(macd_hist.iloc[i]), 2)
            macd_hist_records.append({
                "time": d_str,
                "value": h_val,
                "color": "#ef5350" if h_val >= 0 else "#26a69a"
            })
            dif_records.append({"time": d_str, "value": round(float(dif.iloc[i]), 2)})
            dea_records.append({"time": d_str, "value": round(float(dea.iloc[i]), 2)})
            rsi_records.append({"time": d_str, "value": round(float(rsi14.iloc[i]), 1)})

        # 3. 週 K 線重取樣
        weekly_candles = []
        weekly_ma20 = []
        try:
            df_daily = pd.DataFrame({
                'Open': opens,
                'High': highs,
                'Low': lows,
                'Close': closes,
                'Volume': volumes
            }, index=pd.to_datetime(dates))
            w_df = df_daily.resample('W-FRI').agg({
                'Open': 'first',
                'High': 'max',
                'Low': 'min',
                'Close': 'last',
                'Volume': 'sum'
            }).dropna()
            w_closes = w_df['Close'].tolist()
            w_dates = [d.strftime('%Y-%m-%d') for d in w_df.index]
            for w_idx in range(len(w_closes)):
                w_str = w_dates[w_idx]
                weekly_candles.append({
                    "time": w_str,
                    "open": round(float(w_df['Open'].iloc[w_idx]), 2),
                    "high": round(float(w_df['High'].iloc[w_idx]), 2),
                    "low": round(float(w_df['Low'].iloc[w_idx]), 2),
                    "close": round(float(w_closes[w_idx]), 2),
                    "volume": int(w_df['Volume'].iloc[w_idx])
                })
                if w_idx >= 19:
                    w_m20 = sum(w_closes[w_idx - 19:w_idx + 1]) / 20.0
                    weekly_ma20.append({"time": w_str, "value": round(w_m20, 2)})
            # 限制最近 60 週
            weekly_candles = weekly_candles[-60:]
            weekly_ma20 = [x for x in weekly_ma20 if x["time"] >= (weekly_candles[0]["time"] if weekly_candles else "")]
        except Exception:
            weekly_candles = []
            weekly_ma20 = []

        # 4. SMC 缺口 (FVG)
        fvg_zones = []
        try:
            fvgs = sf.find_fair_value_gaps(highs, lows, closes)
            if fvgs:
                for f in fvgs[-4:]:
                    f_idx = max(0, min(n - 1, f.get('formed_idx', 0)))
                    fvg_zones.append({
                        "side": f.get('side', 'bull'),
                        "top": round(float(f.get('top', 0)), 2),
                        "bottom": round(float(f.get('bottom', 0)), 2),
                        "startDate": dates[f_idx],
                        "endDate": dates[-1],
                        "mitigated": f.get('mitigated', False)
                    })
        except Exception:
            fvg_zones = []

        # 5. 事件錨定 VWAP (AVWAP) 軌道束
        avwap_anchors = []
        try:
            av_prof = calc_anchored_vwap_profile(code, dates, highs, lows, closes, volumes)
            if av_prof.get('status') == 'OK' and av_prof.get('anchors'):
                for a in av_prof['anchors']:
                    # 僅保留顯示窗口內的 series 數據，避免過量
                    a_series = a.get('series', [])
                    filtered_series = [s for s in a_series if s['time'] >= dates[start_cut]]
                    avwap_anchors.append({
                        "type": a.get('type'),
                        "name": a.get('name'),
                        "anchor_date": a.get('anchor_date'),
                        "avwap": a.get('avwap'),
                        "sigma": a.get('sigma'),
                        "bands": a.get('bands'),
                        "vp": a.get('vp'),
                        "z_score": a.get('z_score'),
                        "deviation_pct": a.get('deviation_pct'),
                        "series": filtered_series
                    })
        except Exception:
            avwap_anchors = []

        # 6. 估值與法人成本
        fair_price = 0.0
        try:
            fp_res = val.calculate_fair_price(code)
            if fp_res and isinstance(fp_res, dict):
                fair_price = round(float(fp_res.get('fair_price', 0.0)), 2)
        except Exception:
            fair_price = 0.0

        inst_cost = 0.0
        try:
            ic_res = cc.calculate_institutional_cost(code)
            if ic_res and isinstance(ic_res, dict):
                inst_cost = round(float(ic_res.get('cost', 0.0)), 2)
        except Exception:
            inst_cost = 0.0

        # 7. 戰術執行計畫 (Trade Plan)
        stop_loss = round(current_price * 0.94, 2)
        if chandelier_series[-1] is not None:
            stop_loss = round(chandelier_series[-1], 2)
        entry_lo = round(min(current_price, current_price * 0.985), 2)
        entry_hi = round(max(current_price, current_price * 1.01), 2)
        tp1 = round(current_price * 1.08, 2)
        tp2 = round(current_price * 1.15, 2)

        risk_val = max(1.0, current_price - stop_loss)
        reward_val = max(1.0, tp1 - current_price)
        rr_ratio = round(reward_val / risk_val, 2)

        trade_plan = {
            "direction": "long",
            "entry_range": [entry_lo, entry_hi],
            "stop_loss": stop_loss,
            "tp1": tp1,
            "tp2": tp2,
            "down_target": 0.0,
            "fair_price": fair_price,
            "institutional_cost": inst_cost,
            "rr_ratio": rr_ratio,
            "risk_per_share": round(risk_val, 2)
        }

        # 8. 整合輸出資料包
        return {
            "status": "success",
            "symbol": full_symbol,
            "code": code,
            "name": symbol_name,
            "current_price": round(current_price, 2),
            "data_date": latest_date,
            "daily": {
                "candles": daily_candles,
                "ma20": daily_ma20,
                "ma60": daily_ma60,
                "ma120": daily_ma120,
                "vol_ma20": daily_vol_ma20,
                "chandelier": daily_chandelier,
                "cvd": daily_cvd,
                "macd": {
                    "hist": macd_hist_records,
                    "dif": dif_records,
                    "dea": dea_records
                },
                "rsi": rsi_records
            },
            "weekly": {
                "candles": weekly_candles,
                "ma20": weekly_ma20
            },
            "smc": {
                "fvgs": fvg_zones,
                "poc": avwap_anchors[0]["vp"]["poc"] if (avwap_anchors and "vp" in avwap_anchors[0]) else 0.0,
                "vah": avwap_anchors[0]["vp"]["vah"] if (avwap_anchors and "vp" in avwap_anchors[0]) else 0.0,
                "val": avwap_anchors[0]["vp"]["val"] if (avwap_anchors and "vp" in avwap_anchors[0]) else 0.0
            },
            "anchors": avwap_anchors,
            "trade_plan": trade_plan
        }

    @staticmethod
    def calculate_dynamic_avwap(symbol_or_code: str, anchor_date: str) -> Dict[str, Any]:
        """
        為前端提供任意指定日期的動態生根 AVWAP 軌道計算。
        """
        code = str(symbol_or_code).upper().replace(".TWO", "").replace(".TW", "").strip()
        kline = DataProvider.get_kline(code, days=365)
        if not kline or len(kline.closes) == 0:
            return {"status": "error", "message": f"標的 {code} 無 K 線資料"}

        dates = [str(d)[:10] for d in kline.dates]
        highs = [float(h) for h in kline.highs]
        lows = [float(l) for l in kline.lows]
        closes = [float(c) for c in kline.closes]
        volumes = [float(v) for v in kline.volumes]

        res = calc_custom_anchor_vwap(dates, highs, lows, closes, volumes, anchor_date)
        return {"status": "success", "data": res}

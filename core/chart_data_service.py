# -*- coding: utf-8 -*-
"""
core/chart_data_service.py
================================================================================
量化圖表與微觀結構統一數據服務 (Unified Institutional Chart Data Service)
================================================================================
本模組做為前後端協同之權威資料適配層：
1. 聚合多時間週期 (日K / 週K) 行情，提供可用指標 (MA/VolMA/MACD/RSI/Chandelier)
2. 以收盤價在日內高低區間的位置和成交量估算 CVD
3. 提取 SMC 智慧金錢向量 (FVG 缺口框體 / 價值區 POC/VAH/VAL)
4. 對接 core/anchored_vwap_engine，生成多錨點 (法人建倉/法說會/放量突破) 動態時序曲線
5. 列出與收盤價相符的研究價位 (Entry Zone, Stop Loss, TP1/TP2, RR)
6. 支援前端任意指定日期之動態 AVWAP 秒級重算
================================================================================
"""

import os
import sys
import logging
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
from core.indicators import macd_series, rsi_series
from core.chart_observations import research_levels, weekly_bars
from core.unified_engine import UnifiedAssetEngine
from trailing_stop import chandelier


class ChartDataService:
    """提供標準結構化量化圖表與微觀結構數據之單一服務類別"""

    @staticmethod
    def get_symbol_chart_data(symbol_or_code: str, days: int = 260, *, include_plan: bool = True) -> Optional[Dict[str, Any]]:
        """
        為指定標的產生全維度機構級結構化圖表資料封包。
        包含：日K、週K、指標、SMC向量、AVWAP軌道束、微觀流動性與風控執行計畫。
        """
        code = str(symbol_or_code).upper().replace(".TWO", "").replace(".TW", "").strip()
        if not code:
            return None

        # 1. 取得歷史 K 線數據 (預熱 260 天以上)
        days = max(1, min(500, days))
        kline = DataProvider.get_kline(code, days=max(days, 260))
        if not kline or len(kline.closes) == 0:
            return None

        # 過濾成交量為 0 的休市日假 K 棒
        raw_n = len(kline.closes)
        valid_indices = [i for i in range(raw_n) if kline.volumes[i] is not None and kline.volumes[i] > 0]
        if not valid_indices:
            return None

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

        # The CVD proxy resets at the first visible session, as on the PNG.
        start_cut = max(0, n - days)
        cum_cvd = 0.0
        cvd_series = []
        for i in range(start_cut, n):
            rng = highs[i] - lows[i]
            pos = (closes[i] - lows[i]) / rng if rng > 0 else 0.5
            delta = volumes[i] * (2.0 * pos - 1.0)
            cum_cvd += delta
            cvd_series.append(round(cum_cvd, 1))

        dif, dea, macd_hist = macd_series(closes)
        rsi14 = rsi_series(closes)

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
            daily_cvd.append({"time": d_str, "value": cvd_series[i - start_cut]})

            # MACD records
            h_val = round(float(macd_hist[i]), 2)
            macd_hist_records.append({
                "time": d_str,
                "value": h_val,
                "color": "#ef5350" if h_val >= 0 else "#26a69a"
            })
            dif_records.append({"time": d_str, "value": round(float(dif[i]), 2)})
            dea_records.append({"time": d_str, "value": round(float(dea[i]), 2)})
            if rsi14[i] is not None:
                rsi_records.append({"time": d_str, "value": round(float(rsi14[i]), 1)})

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
            w_df = weekly_bars(df_daily.iloc[start_cut:])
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

        # A data-only caller should not need to run the full decision engine.
        # Missing, stale or failed analysis leaves candles available without
        # prescribing an arbitrary long trade.
        trade_plan = None
        plan_status = "not_requested"
        if include_plan:
            try:
                card = UnifiedAssetEngine(code).analyze()
                trade_plan = research_levels(card, latest_date, current_price)
                plan_status = "research_only" if trade_plan else "no_matching_card"
            except Exception as exc:
                logging.getLogger(__name__).warning("Chart analysis unavailable for %s (%s)", code, exc)
                plan_status = "analysis_unavailable"

        profile = (avwap_anchors[0].get("vp") or {}) if avwap_anchors else {}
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
                "cvd_basis": "close_location_volume_proxy",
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
                "poc": profile.get("poc"),
                "vah": profile.get("vah"),
                "val": profile.get("val")
            },
            "anchors": avwap_anchors,
            "trade_plan_status": plan_status,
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

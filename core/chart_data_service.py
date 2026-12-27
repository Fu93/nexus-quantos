# -*- coding: utf-8 -*-
"""
core/chart_data_service.py
================================================================================
量化圖表與微觀結構統一數據服務 (Unified Institutional Chart Data Service)
================================================================================
本模組做為前後端協同之權威資料適配層：
1. 聚合多時間週期 (日K / 週K) 行情，提供可用指標 (MA/VolMA/MACD/RSI/Chandelier)
2. 計算收盤位置加權成交量（A/D 線）
3. 提取 SMC 智慧金錢向量 (FVG 缺口框體 / 價值區 POC/VAH/VAL)
4. 依外資與投信合計轉買、公司事件或放量突破等日期計算錨定均價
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
    calc_anchored_volume_profile,
)
import structure_filter as sf
from core.indicators import macd_series, rsi_series
from core.chart_observations import close_location_volume, research_levels, traded_bars, weekly_bars
from core.unified_engine import UnifiedAssetEngine
from trailing_stop import chandelier

MIN_CHART_BARS = 20


class ChartDataService:
    """提供標準結構化量化圖表與微觀結構數據之單一服務類別"""

    @staticmethod
    def get_symbol_chart_data(symbol_or_code: str, days: int = 260, *, include_plan: bool = True) -> Optional[Dict[str, Any]]:
        """
        為指定標的產生全維度機構級結構化圖表資料封包。
        包含：日K、週K、指標、SMC向量、AVWAP軌道束、微觀流動性與風控執行計畫。
        """
        import re

        ticker = str(symbol_or_code).upper().strip()
        match = re.fullmatch(r"([0-9]{4,6}[A-Z]?)(\.TWO?)?", ticker)
        if ticker in ("TWII", "^TWII", "TAIEX"):
            ticker = code = "TWII"
            board = ".index"
        elif match:
            code, board = match.groups()
        else:
            return None
        days = max(1, min(500, days))
        kline = DataProvider.get_kline(ticker, days=max(days, 260))
        if not kline or (board and board != getattr(kline, "board", None)):
            return None
        return ChartDataService.from_kline(code, kline, days=days, include_plan=include_plan)

    @staticmethod
    def from_kline(code: str, kline, *, days: int = 260, include_plan: bool = False):
        """Chart one revision. A scan must not fetch a second card or stock history."""
        if (type(days) is not int or days < 1 or days > 500 or not kline
                or code != getattr(kline, "code", code) or not kline.closes):
            return None
        board = getattr(kline, "board", None)
        index = board == ".index"
        try:
            dates, opens, highs, lows, closes, volumes = traded_bars(
                kline.dates, kline.opens, kline.highs, kline.lows, kline.closes, kline.volumes,
                index=index,
            )
        except (TypeError, ValueError) as exc:
            logging.getLogger(__name__).warning("Unusable chart history for %s (%s)", code, exc)
            return None
        n = len(closes)

        if (n < MIN_CHART_BARS or getattr(kline, "latest_date", dates[-1]) != dates[-1]
                or getattr(kline, "latest_close", closes[-1]) != closes[-1]):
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

        # Keep the legacy JSON field for existing chart clients.
        start_cut = max(0, n - days)
        cvd_series = close_location_volume(
            highs[start_cut:], lows[start_cut:], closes[start_cut:], volumes[start_cut:]
        )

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
                "open": opens[i],
                "high": highs[i],
                "low": lows[i],
                "close": closes[i],
                "volume": None if index else int(volumes[i])
            })
            if ma20[i] is not None:
                daily_ma20.append({"time": d_str, "value": ma20[i]})
            if ma60[i] is not None:
                daily_ma60.append({"time": d_str, "value": ma60[i]})
            if ma120[i] is not None:
                daily_ma120.append({"time": d_str, "value": ma120[i]})
            if not index and vol_ma20[i] is not None:
                daily_vol_ma20.append({"time": d_str, "value": vol_ma20[i]})
            if chandelier_series[i] is not None:
                daily_chandelier.append({"time": d_str, "value": chandelier_series[i]})
            if not index:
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
                    "open": float(w_df['Open'].iloc[w_idx]),
                    "high": float(w_df['High'].iloc[w_idx]),
                    "low": float(w_df['Low'].iloc[w_idx]),
                    "close": float(w_closes[w_idx]),
                    "volume": None if index else int(w_df['Volume'].iloc[w_idx])
                })
                if w_idx >= 19:
                    w_m20 = sum(w_closes[w_idx - 19:w_idx + 1]) / 20.0
                    weekly_ma20.append({"time": w_str, "value": round(w_m20, 2)})
        except Exception:
            weekly_candles = []
            weekly_ma20 = []

        # The detector reports positions relative to its own input. Keep the
        # window inside its 60-session mitigation sweep and use real dates.
        gap_start = max(start_cut, n - 60)
        fvg_zones = [{
            "side": gap["side"], "top": gap["top"], "bottom": gap["bottom"],
            "startDate": dates[gap_start + gap["formed_idx"]], "endDate": dates[-1],
            "mitigated": gap["mitigated"], "fill_pct": gap["fill_pct"],
        } for gap in sf.fvg_zone(
            highs[gap_start:], lows[gap_start:], closes[gap_start:],
            lookback=60, min_gap_pct=.1, need_active=True,
        )[:4]]

        # 5. 事件錨定 VWAP (AVWAP) 軌道束
        avwap_anchors = []
        try:
            av_prof = {} if index else calc_anchored_vwap_profile(
                code, dates[start_cut:], highs[start_cut:], lows[start_cut:], closes[start_cut:], volumes[start_cut:]
            )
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
        plan_status = "not_applicable" if index else "not_requested"
        if include_plan and not index:
            try:
                card = UnifiedAssetEngine(code + (board or "")).analyze()
                if (card and card.symbol.split()[0] == code and board in (".TW", ".TWO")
                        and card.raw_data.get("board") == board):
                    trade_plan = research_levels(card, latest_date, current_price)
                plan_status = "research_only" if trade_plan else "no_matching_card"
            except Exception as exc:
                logging.getLogger(__name__).warning("Chart analysis unavailable for %s (%s)", code, exc)
                plan_status = "analysis_unavailable"

        profile = {} if index else calc_anchored_volume_profile(start_cut, highs, lows, closes, volumes, num_bins=35)
        return {
            "status": "success",
            "symbol": full_symbol,
            "board": board,
            "price_unit": "points" if index else "TWD",
            "volume_unit": None if index else "shares",
            "code": code,
            "name": symbol_name,
            "current_price": current_price,
            "data_date": latest_date,
            "daily": {
                "candles": daily_candles,
                "ma20": daily_ma20,
                "ma60": daily_ma60,
                "ma120": daily_ma120,
                "vol_ma20": daily_vol_ma20,
                "chandelier": daily_chandelier,
                "cvd": daily_cvd,
                "cvd_basis": None if index else "close_location_volume_proxy",
                "accumulation_distribution": daily_cvd,
                "accumulation_distribution_unit": None if index else "shares",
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
                "val": profile.get("val"),
                "profile": profile
            },
            "anchors": avwap_anchors,
            "trade_plan_status": plan_status,
            "trade_plan": trade_plan
        }

    @staticmethod
    def calculate_dynamic_avwap(symbol_or_code: str, anchor_date: Optional[str] = None,
                                anchor_type: Optional[str] = None) -> Dict[str, Any]:
        """Calculate from the last available session, including in a frozen demo."""
        from datetime import date

        code = str(symbol_or_code).upper().replace(".TWO", "").replace(".TW", "").strip()
        mode = anchor_type if anchor_type is not None else ("DATE" if anchor_date is not None else "YTD")
        if mode not in {"DATE", "MTD", "YTD", "FILING"}:
            return {"status": "DATA_UNAVAILABLE", "reason": "INVALID_ANCHOR_TYPE"}
        if anchor_date is not None or mode == "DATE":
            try:
                if not anchor_date or date.fromisoformat(anchor_date).isoformat() != anchor_date:
                    raise ValueError
            except (TypeError, ValueError):
                return {"status": "DATA_UNAVAILABLE", "reason": "INVALID_ANCHOR_DATE"}
            if mode != "DATE":
                return {"status": "DATA_UNAVAILABLE", "reason": "CONFLICTING_ANCHOR"}

        kline = DataProvider.get_kline(code, days=500)
        if not kline:
            return {"status": "DATA_UNAVAILABLE", "reason": "NO_TRADED_BARS"}
        try:
            days, _, highs, lows, closes, volumes = traded_bars(
                kline.dates, kline.opens, kline.highs, kline.lows, kline.closes, kline.volumes
            )
            if not days:
                return {"status": "DATA_UNAVAILABLE", "reason": "NO_TRADED_BARS"}
            if mode == "YTD":
                anchor_date = days[-1][:4] + "-01-01"
            elif mode == "MTD":
                anchor_date = days[-1][:7] + "-01"
            elif mode == "FILING":
                from core.pit_engine import PointInTimeCalendar as calendar
                anchor_date = calendar.get_quarterly_deadline(*calendar.get_available_quarter(days[-1]))
            result = calc_custom_anchor_vwap(days, highs, lows, closes, volumes, anchor_date)
        except (TypeError, ValueError, OverflowError, AttributeError) as exc:
            logging.getLogger(__name__).warning("Invalid chart data for %s (%s)", code, exc)
            return {"status": "DATA_UNAVAILABLE", "reason": "INVALID_TRADED_BARS"}
        if result["status"] != "OK":
            return result
        return {"status": "success", "data": {**result, "code": code, "anchor_type": mode}}

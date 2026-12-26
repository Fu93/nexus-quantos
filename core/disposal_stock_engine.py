# -*- coding: utf-8 -*-
"""
[T-Terminal Institutional Engine: Phase 3]
Disposal Stock Microstructure & Liquidity Auction Engine (台股處置股集合競價與流動性穿透模型)
Zero-Emoji Compliance: Standard financial notation only.
100% Zero-Mock Compliance: Prioritizes real TWSE/TPEx regulatory disposition data.
"""

import os
import re
import math
import sqlite3
import numpy as np
from datetime import datetime, date, timedelta
from typing import Dict, Any, List, Optional, Tuple

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "institutional.db")


def parse_period(period_str: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """
    解析處置期間字串 (支援民國年與西元年混合格式，例如 115/09/23～115/10/05 或 2026-09-28)
    """
    if not period_str:
        return None, None
    matches = re.findall(r'(\d{2,4})[/\-\.年](\d{1,2})[/\-\.月](\d{1,2})', str(period_str))
    dates = []
    for y, m, d in matches:
        year = int(y)
        if year < 1000:
            year += 1911  # 民國年轉西元年
        try:
            d_obj = date(year, int(m), int(d))
            dates.append(d_obj.strftime("%Y-%m-%d"))
        except Exception:
            pass
    if len(dates) >= 2:
        return dates[0], dates[-1]
    elif len(dates) == 1:
        return dates[0], dates[0]
    return None, None


class DisposalStockEngine:
    """
    台股處置股制度與微觀結構集合競價撮合引擎
    支援：
    1. 第一次處置 (5分鐘盤，單筆>=10張或累計>=30張預收款券)
    2. 第二次處置 (20分鐘盤，全數預收款券，人工管制撮合)
    3. 累積撮合失衡估計 (Accumulated Match Imbalance Indicator, AMII)
    4. 流動性黑洞與衝擊成本 (Slippage Impact Model)
    5. 出關解處置倒數計時與跳空動能預測
    """

    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path

    def _resolve_stock_name(self, clean_code: str, fallback_name: Optional[str] = None) -> str:
        try:
            from core.securities_master import SecuritiesMaster
            sec = SecuritiesMaster.get().lookup(clean_code)
            if sec and sec.name:
                return sec.name
        except Exception:
            pass
        if fallback_name and fallback_name.strip() and not any(ord(c) == 0xFFFD for c in fallback_name):
            return fallback_name.strip()
        return clean_code

    def _get_db_disposal(self, clean_code: str, as_of_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """查詢該標的最新監管處置/注意記錄 (優先走 DuckDB 湖倉快路徑，未命中則回退 SQLite)

        2026-10-11 修復(P2-1, 深度審計): 補上 PIT(point-in-time)謂詞 `date <= as_of_date`。
        舊碼無此謂詞 → 歷史回測(如 2024)會讀到 2026 才發生的處置紀錄(前視偏誤)，
        與 `regulatory_guardrail.py`(:331) 及 `lakehouse_manager.get_regulatory_record`
        已正確實作的 PIT 口徑不一致。
        """
        pit = str(as_of_date)[:10] if as_of_date else None
        # 1. 優先透過向量化湖倉快路徑查詢 (DuckDB Parquet Cache, < 1ms)
        try:
            from core.lakehouse_manager import LakehouseManager
            lhm = LakehouseManager.get_instance()
            if lhm.is_regulatory_ready():
                rec = lhm.get_regulatory_record(clean_code, as_of_date=pit)
                if rec:
                    return rec
        except Exception:
            pass

        # 2. 平滑回退 SQLite 主資料庫
        if not os.path.exists(self.db_path):
            return None
        try:
            from core.db_helper import db_session
            with db_session(self.db_path, readonly=True) as conn:
                cursor = conn.cursor()
                if pit:
                    cursor.execute("""
                        SELECT date, stock_id, stock_name, status, disposition_type, period, reason, market
                        FROM regulatory_status
                        WHERE stock_id = ? AND date <= ?
                        ORDER BY date DESC
                        LIMIT 1
                    """, (clean_code, pit))
                else:
                    cursor.execute("""
                        SELECT date, stock_id, stock_name, status, disposition_type, period, reason, market
                        FROM regulatory_status
                        WHERE stock_id = ?
                        ORDER BY date DESC
                        LIMIT 1
                    """, (clean_code,))
                row = cursor.fetchone()
            if row:
                return {
                    "date": row[0],
                    "stock_id": row[1],
                    "stock_name": row[2],
                    "status": row[3],
                    "disposition_type": row[4],
                    "period": row[5],
                    "reason": row[6],
                    "market": row[7]
                }
        except Exception:
            pass
        return None

    def get_disposal_status(self, symbol: str, as_of_date: Optional[str] = None) -> Dict[str, Any]:
        """
        查詢特定標的處置狀態、撮合週期與解處置倒數 (支援歷史基準日 as_of_date)
        """
        clean_code = str(symbol).replace(".TWO", "").replace(".TW", "").strip()
        
        # 1. 優先查詢真實交易所監管資料庫 (帶 PIT 基準日，防歷史回測前視)
        db_rec = self._get_db_disposal(clean_code, as_of_date)
        
        if db_rec and db_rec["status"] == "DISPOSITION":
            disp_type = str(db_rec.get("disposition_type") or "5_MIN").upper()
            level = 2 if "20" in disp_type else 1
            interval_minutes = 20 if level == 2 else 5
            pre_thresh = 1 if level == 2 else 10
            pre_cumul = 1 if level == 2 else 30
            start_date, end_date = parse_period(db_rec.get("period"))
            reason = db_rec.get("reason") or "主管機關公告處置股票"
            is_disposed = True
            source = "EXCHANGE_REGULATORY_DB"
            name = self._resolve_stock_name(clean_code, db_rec.get("stock_name"))
            financing_restricted = (level >= 2)
            shorting_restricted = (level >= 2)
        else:
            # 常態標的：無處置
            level = 0
            interval_minutes = 0  # 逐筆撮合 Continuous Matching
            pre_thresh = 0
            pre_cumul = 0
            start_date = None
            end_date = None
            if db_rec and db_rec["status"] == "WARNING":
                reason = f"注意股票 (WARNING): {db_rec.get('reason', '')}"
            else:
                reason = "正常交易無處置限制"
            is_disposed = False
            source = "EXCHANGE_REGULATORY_DB" if db_rec else "STANDARD_QUOTES"
            name = self._resolve_stock_name(clean_code)
            financing_restricted = False
            shorting_restricted = False

        # 計算倒數交易日與期滿自動解禁校驗
        days_remaining = 0
        has_expired = False
        if is_disposed and end_date:
            try:
                end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
                ref_dt = datetime.strptime(str(as_of_date)[:10], "%Y-%m-%d").date() if as_of_date else date.today()
                diff = (end_dt - ref_dt).days
                if diff < 0:
                    has_expired = True
                    days_remaining = 0
                else:
                    days_remaining = diff
            except Exception:
                days_remaining = 3

        if is_disposed and has_expired:
            # 處置期滿自動解禁：依主管機關規定回歸常態連續撮合
            is_disposed = False
            level = 0
            interval_minutes = 0
            pre_thresh = 0
            pre_cumul = 0
            financing_restricted = False
            shorting_restricted = False
            reason = f"已解處置 (原處置至 {end_date})"

        if level == 1:
            matching_mode = "5_MIN_CALL_AUCTION"
            pre_collect_desc = "單筆 10 張或累計 30 張預收款券"
            liquidity_drop_pct = 75.0
        elif level >= 2:
            matching_mode = "20_MIN_CALL_AUCTION"
            pre_collect_desc = "全數委託預收款券 (100% 預收款券管制)"
            liquidity_drop_pct = 92.0
        else:
            matching_mode = "CONTINUOUS_TRADING"
            pre_collect_desc = "常態免預收款券"
            liquidity_drop_pct = 0.0

        return {
            "symbol": clean_code,
            "name": name,
            "is_disposed": is_disposed,
            "disposal_level": level,
            "matching_mode": matching_mode,
            "interval_minutes": interval_minutes,
            "pre_collection_desc": pre_collect_desc,
            "pre_collection_threshold_lots": pre_thresh,
            "pre_collection_cumulative_lots": pre_cumul,
            "start_date": start_date,
            "end_date": end_date,
            "days_remaining": days_remaining,
            "reason": reason,
            "financing_restricted": financing_restricted,
            "shorting_restricted": shorting_restricted,
            "liquidity_drop_pct": liquidity_drop_pct,
            "data_source": source,
            "comment": (
                f"處置第 {level} 級：每 {interval_minutes} 分鐘集合競價撮合一次；"
                f"{pre_collect_desc}；距解處置約 {days_remaining} 個營業日"
                if is_disposed else "常態逐筆撮合，無處置限制"
            )
        }

    def calculate_amii_and_slippage(
        self,
        symbol: str,
        order_size_lots: float,
        is_buy: bool = True,
        as_of_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        計算累積撮合失衡指標 (AMII) 與處置股委託衝擊滑價 (Price Slippage)
        AMII = |Delta P / P| / (Dollar Volume) * 10^6
        在處置股 5分/20分 盤中，深度驟降 75%~92%，大額委託將造成劇烈非線性滑價。
        """
        status = self.get_disposal_status(symbol, as_of_date=as_of_date)
        level = status["disposal_level"]
        interval = status["interval_minutes"]

        # 基礎價格與常態成交量 (嚴格 Fail-Closed，禁止捏造 100 元假行情)
        from core.data_provider import DataProvider
        kline = DataProvider.get_kline(status["symbol"], days=20)
        if not kline or not hasattr(kline, "closes") or len(kline.closes) == 0:
            return {
                "status": "DATA_UNAVAILABLE",
                "symbol": symbol,
                "error": f"No valid price history available for {symbol} to calculate auction slippage",
                "disposal_level": level,
                "interval_minutes": interval,
            }
        base_price = float(kline.closes[-1])
        if base_price <= 0:
            return {
                "status": "DATA_UNAVAILABLE",
                "symbol": symbol,
                "error": f"Invalid non-positive price {base_price} for {symbol}",
            }

        # 常態單筆可承載量 (Lots): 依歷史 ADV 動態推導，不再寫死 50 張魔術數字
        adv_lots = (float(np.mean(kline.volumes)) if hasattr(kline, "volumes") and len(kline.volumes) > 0 else 5000.0) / 1000.0
        norm_capacity = max(1.0, adv_lots * 0.02)
        if level == 1:
            depth_factor = 0.25   # 深度剩餘 25%
            auction_cycles = 54   # 每日 270 分鐘 / 5 分鐘 = 54 個撮合點
        elif level >= 2:
            depth_factor = 0.08   # 深度剩餘 8%
            auction_cycles = 13   # 每日 270 分鐘 / 20 分鐘 = 13.5 個撮合點
        else:
            depth_factor = 1.00
            auction_cycles = 270  # 逐筆撮合流暢

        effective_capacity = max(1.0, norm_capacity * depth_factor)
        impact_ratio = float(order_size_lots) / effective_capacity

        # 非線性平方根衝擊模型 (Almgren-Chriss Framework)
        slippage_pct = round(0.15 * math.sqrt(impact_ratio) * (1.0 + (level * 0.8)), 3)
        slippage_twd = round(base_price * (slippage_pct / 100.0), 2)
        exec_price = round(base_price + (slippage_twd if is_buy else -slippage_twd), 2)

        # 撮合失衡估計 AMII (bps per 10 lots)
        amii_bps = round(float(slippage_pct * 100.0 / max(1.0, order_size_lots / 10.0)), 2)

        # 處置風險等級
        if level == 0:
            risk_tier = "LOW"
        elif level == 1 and order_size_lots <= 10:
            risk_tier = "MODERATE"
        elif level == 1 and order_size_lots > 10:
            risk_tier = "HIGH"
        else:
            risk_tier = "EXTREME_ILLIQUID"

        return {
            "symbol": status["symbol"],
            "disposal_level": level,
            "interval_minutes": interval,
            "order_size_lots": order_size_lots,
            "action": "BUY" if is_buy else "SELL",
            "benchmark_price": base_price,
            "expected_execution_price": exec_price,
            "slippage_twd": slippage_twd,
            "slippage_pct": slippage_pct,
            "amii_imbalance_bps": amii_bps,
            "daily_auction_cycles": auction_cycles,
            "risk_tier": risk_tier,
            "warning": (
                f"處置盤撮合點稀疏 (僅 {auction_cycles} 次/日)，單筆 {order_size_lots} 張將造成 {slippage_pct}% 價格滑價衝擊！"
                if level > 0 and slippage_pct >= 0.5 else "流動性在風控閥值內"
            )
        }

    def get_all_active_disposals(self) -> List[Dict[str, Any]]:
        """
        獲取目前全市場監控中之真實處置股清單 (結合 SQLite 監管庫與基準校準庫)
        """
        seen_symbols = set()
        result = []

        # 1. 查詢 SQLite 中的真實處置股票
        if os.path.exists(self.db_path):
            try:
                from core.db_helper import db_session
                with db_session(self.db_path, readonly=True) as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        SELECT r.stock_id
                        FROM regulatory_status r
                        INNER JOIN (
                            SELECT stock_id, MAX(date) as max_date
                            FROM regulatory_status
                            GROUP BY stock_id
                        ) latest ON r.stock_id = latest.stock_id AND r.date = latest.max_date
                        WHERE r.status = 'DISPOSITION'
                        ORDER BY r.disposition_type DESC, r.stock_id ASC
                    """)
                    rows = cursor.fetchall()
                for row in rows:
                    sid = str(row[0]).strip()
                    if sid and sid not in seen_symbols:
                        st = self.get_disposal_status(sid)
                        if st.get("is_disposed"):
                            result.append(st)
                            seen_symbols.add(sid)
            except Exception:
                pass

        # 依處置等級降冪排序 (20分盤最嚴重在前)
        result.sort(key=lambda x: (x["disposal_level"], x["symbol"]), reverse=True)
        return result


# ==============================================================================
# Taiwan Regulatory Attention & Disposal State Machine (注意與處置股票狀態轉移模型)
# Invariants Enforced: Taiwan SEC & TWSE/TPEx Regulatory Rules Compliance
# ==============================================================================

class DisposalWarningStateMachine:
    """
    證交所《公布或通知注意交易資訊暨處置作業要點》量化狀態機
    可精確評估注意標的何時進入處置股票 (Disposal Stage 1 或 Stage 2)。
    """

    @staticmethod
    def evaluate_attention_conditions(
        price_series: List[float],
        volume_series: List[float],
        high_series: Optional[List[float]] = None,
        low_series: Optional[List[float]] = None,
        day_trade_volumes: Optional[List[float]] = None,
        total_shares_outstanding: float = 100_000_000.0,
        benchmark_6d_return: float = 0.02
    ) -> Dict[str, Any]:
        """
        評估單日是否達到證交所關鍵注意股票門檻
        """
        n = len(price_series)
        if n < 7:
            return {
                "is_attention_triggered": False,
                "attention_reasons": [],
                "attention_score": 0.0,
                "metrics": {}
            }

        p_curr = float(price_series[-1])
        p_6d_ago = float(price_series[-7])
        p_prev = float(price_series[-2])

        # 1. 6日累積漲幅異常 (>= 32% 且與大盤偏離值 >= 20%)
        return_6d = (p_curr - p_6d_ago) / p_6d_ago
        deviation_6d = return_6d - float(benchmark_6d_return)
        trig_6d = (return_6d >= 0.32 and deviation_6d >= 0.20)

        # 2. 30日與60日漲幅
        return_30d = (p_curr - price_series[-min(n, 31)]) / price_series[-min(n, 31)] if n >= 31 else 0.0
        return_60d = (p_curr - price_series[-min(n, 61)]) / price_series[-min(n, 61)] if n >= 61 else 0.0
        trig_long_term = (return_30d >= 1.00 or return_60d >= 1.30)

        # 3. 週轉率 (當日 >= 10% 且 6日累計 >= 50%)
        turnover_1d = float(volume_series[-1]) / max(1.0, float(total_shares_outstanding))
        turnover_6d = sum(float(v) for v in volume_series[-6:]) / max(1.0, float(total_shares_outstanding))
        trig_turnover = (turnover_1d >= 0.10 and turnover_6d >= 0.50)

        # 4. 當沖比率 (6日平均當沖比 >= 60% 且當日 >= 60%)
        day_trade_ratio_1d = 0.0
        day_trade_ratio_6d = 0.0
        trig_day_trade = False
        if day_trade_volumes and len(day_trade_volumes) >= 6:
            dt_sum_6d = sum(float(d) for d in day_trade_volumes[-6:])
            vol_sum_6d = sum(float(v) for v in volume_series[-6:])
            day_trade_ratio_6d = dt_sum_6d / max(1.0, vol_sum_6d)
            day_trade_ratio_1d = float(day_trade_volumes[-1]) / max(1.0, float(volume_series[-1]))
            trig_day_trade = (day_trade_ratio_6d >= 0.60 and day_trade_ratio_1d >= 0.60)

        # 5. 單日振幅 (>= 15%)
        amplitude_1d = 0.0
        trig_amplitude = False
        if high_series and low_series and len(high_series) >= 2:
            amplitude_1d = (float(high_series[-1]) - float(low_series[-1])) / max(0.01, p_prev)
            trig_amplitude = (amplitude_1d >= 0.15)

        reasons = []
        if trig_6d:
            reasons.append(f"6日累積漲幅達 {return_6d*100:.1f}% (偏離大盤 {deviation_6d*100:.1f}%)")
        if trig_long_term:
            reasons.append(f"中長期累積漲幅異常 (30日: {return_30d*100:.1f}%, 60日: {return_60d*100:.1f}%)")
        if trig_turnover:
            reasons.append(f"週轉率過高 (單日 {turnover_1d*100:.1f}%, 6日累計 {turnover_6d*100:.1f}%)")
        if trig_day_trade:
            reasons.append(f"當沖比率過熱 (當日 {day_trade_ratio_1d*100:.1f}%, 6日均 {day_trade_ratio_6d*100:.1f}%)")
        if trig_amplitude:
            reasons.append(f"單日振幅達 {amplitude_1d*100:.1f}%")

        score = (
            (1.0 if trig_6d else 0.0) * 0.35 +
            (1.0 if trig_long_term else 0.0) * 0.25 +
            (1.0 if trig_turnover else 0.0) * 0.20 +
            (1.0 if trig_day_trade else 0.0) * 0.15 +
            (1.0 if trig_amplitude else 0.0) * 0.05
        )

        return {
            "is_attention_triggered": len(reasons) > 0,
            "attention_score": round(score, 3),
            "attention_reasons": reasons,
            "metrics": {
                "return_6d_pct": round(return_6d * 100.0, 2),
                "return_30d_pct": round(return_30d * 100.0, 2),
                "turnover_1d_pct": round(turnover_1d * 100.0, 2),
                "turnover_6d_pct": round(turnover_6d * 100.0, 2),
                "day_trade_ratio_1d_pct": round(day_trade_ratio_1d * 100.0, 2),
                "amplitude_1d_pct": round(amplitude_1d * 100.0, 2)
            }
        }

    @staticmethod
    def evaluate_disposal_escalation_risk(
        consecutive_warning_days: int,
        warning_days_in_last_10: int,
        warning_days_in_last_30: int,
        current_disposal_level: int = 0
    ) -> Dict[str, Any]:
        """
        處置晉級判定規則：
        - 連續 5 日注意 -> 進入第 1 次處置 (5分盤)
        - 最近 10 日內 6 日注意 -> 進入第 1 次處置 (5分盤)
        - 最近 30 日內 12 日注意 -> 進入第 1 次處置 (5分盤)
        - 處置期間再次觸發注意 -> 晉級第 2 次處置 (20分盤，100% 圈存)
        """
        triggers = []
        is_escalation_likely = False
        target_level = current_disposal_level

        if consecutive_warning_days >= 5:
            triggers.append(f"連續 {consecutive_warning_days} 個營業日列為注意股票")
            is_escalation_likely = True
        elif warning_days_in_last_10 >= 6:
            triggers.append(f"最近 10 個營業日內有 {warning_days_in_last_10} 日列為注意股票")
            is_escalation_likely = True
        elif warning_days_in_last_30 >= 12:
            triggers.append(f"最近 30 個營業日內有 {warning_days_in_last_30} 日列為注意股票")
            is_escalation_likely = True

        if is_escalation_likely:
            if current_disposal_level == 0:
                target_level = 1
            else:
                target_level = 2

        # 處置機率推算 (0% ~ 100%)
        prob = min(100.0, max(
            consecutive_warning_days / 5.0 * 100.0,
            warning_days_in_last_10 / 6.0 * 100.0,
            warning_days_in_last_30 / 12.0 * 100.0
        ))

        return {
            "is_escalation_likely": is_escalation_likely,
            "current_level": current_disposal_level,
            "predicted_next_level": target_level,
            "disposal_probability_pct": round(prob, 1),
            "matching_cycle_minutes": 20 if target_level == 2 else (5 if target_level == 1 else 0),
            "pre_collection_requirement": (
                "100% 全面全額預收款券 (每筆委託均須預收)" if target_level == 2 else (
                    "單筆達 10 張或累計達 30 張預收款券" if target_level == 1 else "常態免預收款券"
                )
            ),
            "triggers": triggers,
            "comment": (
                f"預警即將進入第 {target_level} 級處置股票管制！" if is_escalation_likely else "目前處置指標在安全閥值內"
            )
        }


class DisposalUnfreezeDynamics:
    """
    處置出關日 (Unfreeze Day) 噴發與倒貨動能模型
    在處置解禁日 (T_unfreeze)，連續撮合流動性重啟，監控開盤 30 分鐘倒貨指數 (Dump Index)。
    """

    @staticmethod
    def calculate_dump_index(
        trade_volumes: List[float],
        trade_prices: List[float],
        tick_directions: List[int],
        high_30m: float,
        low_30m: float,
        vwap_30m: float
    ) -> Dict[str, Any]:
        """
        計算出關日開盤前 30 分鐘之倒貨指數 (DI_30):
        DI_30 = (主動賣出量 / 總成交量) * ((VWAP - High) / (High - Low))
        """
        total_vol = sum(float(v) for v in trade_volumes)
        if total_vol <= 0 or (high_30m <= low_30m):
            return {
                "dump_index": 0.0,
                "regime": "INSUFFICIENT_VOLUME",
                "action_recommendation": "觀望"
            }

        sell_vol = sum(
            float(v) for v, d in zip(trade_volumes, tick_directions) if d <= 0
        )
        sell_pressure_ratio = sell_vol / total_vol

        # 價格重心偏離高點幅度 (越高越接近低點，代表拉高倒貨或開高走低)
        price_drop_ratio = max(0.0, (high_30m - vwap_30m) / max(0.01, high_30m - low_30m))
        dump_index = round(sell_pressure_ratio * price_drop_ratio, 4)

        if dump_index >= 0.60:
            regime = "HIGH_VOLUME_DUMP"
            rec = "主力高檔巨量倒貨 (假出關真出貨)，嚴禁追多，建議反手放空或多單獲利了結"
        elif dump_index <= 0.25 and (vwap_30m - low_30m) / max(0.01, high_30m - low_30m) > 0.70:
            regime = "MOMENTUM_TAKEOVER_RALLY"
            rec = "接力拉抬噴發模式，主動買盤強勁且重心貼近最高點，出關行情續抱"
        else:
            regime = "NEUTRAL_REBALANCE"
            rec = "流動性重啟常態換手，注意日內區間支撐"

        return {
            "dump_index": dump_index,
            "sell_pressure_ratio": round(sell_pressure_ratio, 3),
            "price_drop_ratio": round(price_drop_ratio, 3),
            "regime": regime,
            "action_recommendation": rec
        }


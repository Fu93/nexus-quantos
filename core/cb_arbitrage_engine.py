# -*- coding: utf-8 -*-
"""
core/cb_arbitrage_engine.py
台股可轉債現貨聯動與套利雷達引擎 (Convertible Bond Synergy & Arbitrage Radar)
========================================================================
量化金融工程規範：
1. 理論轉換平價 (Parity Price):
   Parity = (100.0 / P_conv) * P_spot
2. 轉換溢價率 (Conversion Premium Ratio, CPR %):
   CPR = ((P_CB - Parity) / Parity) * 100%
   - CPR < 0: 負溢價 (折價) 套利空間，買進 CB 申請轉換為現貨對沖。
   - CPR > 0: 正溢價，現貨推升驅動 CB 平價同步上升。
3. 130% 強制贖回條款 (Forced Redemption Call Trigger):
   P_call = 1.30 * P_conv
   連續 30 個營業日收盤價達 P_call 時，發行公司得行使收回權以面額贖回。
   主力誘因：拉抬現貨達標，迫使債券持有人全數轉換為普通股，消滅公司負債。
4. 賣回權保護底線 (Floor / Put Option Support):
   當 CB 價格接近賣回價 (Put Price, 通常 100.0 或 101.5)，下檔風險被債券面額鎖定，
   具備「下檔有限、上檔無窮」之凸性 (Convexity) 期權特徵。
5. 零 EMOJI 合規。
"""

import os
import json
import logging
from datetime import datetime, date
from pathlib import Path
from typing import Dict, List, Any, Optional
from core.db_helper import db_session
from core.cb_arbitrage_advanced import AdvancedCBArbitrageEngine
from core.trading_constants import SWING_TAX_RATE, commission_rate

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
CB_JSON_PATH = REPO_ROOT / "data" / "taiwan_convertible_bonds.json"
INST_DB_PATH = REPO_ROOT / "data" / "institutional.db"


class CBArbitrageEngine:
    """
    可轉債聯動與折溢價套利雷達 (整合進階 Greeks 與 Delta 中性避險引擎)
    """

    def __init__(
        self,
        cb_file_path: Optional[Path] = None,
        inst_db_path: Optional[Path] = None,
        advanced_engine: Optional[AdvancedCBArbitrageEngine] = None
    ):
        self.cb_file_path = cb_file_path or CB_JSON_PATH
        self.inst_db_path = inst_db_path or INST_DB_PATH
        self.advanced_engine = advanced_engine or AdvancedCBArbitrageEngine()
        self._cb_records: List[Dict[str, Any]] = []
        self._load_cb_universe()

    def _load_cb_universe(self) -> None:
        """載入全台可轉債發行與條款參數"""
        if self.cb_file_path.exists():
            try:
                with open(self.cb_file_path, "r", encoding="utf-8") as f:
                    self._cb_records = json.load(f)
            except Exception as e:
                logger.debug(f"[cb_arbitrage] load universe failed: {e}")
                self._cb_records = []
        else:
            self._cb_records = []

    def get_latest_spot_price(self, underlying_code: str) -> Optional[Dict[str, Any]]:
        """從 institutional.db 取得最新現貨收盤價與日期"""
        clean_code = underlying_code.strip().replace(".TW", "").replace(".TWO", "")
        if not self.inst_db_path.exists():
            return None

        try:
            with db_session(self.inst_db_path, readonly=True) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT date, close FROM daily_quotes WHERE code = ? ORDER BY date DESC LIMIT 1",
                    (clean_code,),
                )
                row = cursor.fetchone()
                if row and row[1] is not None:
                    return {"date": str(row[0]), "close": float(row[1])}
        except Exception as e:
            logger.debug(f"[cb_arbitrage] get spot price failed for {clean_code}: {e}")
        return None

    def analyze_cb(self, cb_dict: Dict[str, Any], spot_price: Optional[float] = None) -> Dict[str, Any]:
        """
        計算單一可轉債之計量指標與套利狀態
        """
        cb_code = cb_dict.get("cb_code", "")
        cb_name = cb_dict.get("cb_name", "")
        underlying_code = cb_dict.get("underlying_code", "")
        underlying_name = cb_dict.get("underlying_name", "")
        conv_price = float(cb_dict.get("conversion_price", 0.0))
        raw_cb_px = cb_dict.get("cb_market_price")
        cb_market_price = float(raw_cb_px) if (raw_cb_px is not None and float(raw_cb_px) > 0) else None
        put_price = float(cb_dict.get("put_price", 100.0))
        next_put_date_str = cb_dict.get("next_put_date", "")
        maturity_date_str = cb_dict.get("maturity_date", "")
        issue_size_m = float(cb_dict.get("total_issue_size_m", 0.0))
        credit_rating = cb_dict.get("credit_rating", "N/A")
        is_secured = bool(cb_dict.get("is_secured", False))

        if conv_price <= 0.0:
            return {
                "cb_code": cb_code,
                "cb_name": cb_name,
                "has_analysis": False,
                "error": "無效轉換價格",
            }

        # 理論平價 Parity Price
        if spot_price and spot_price > 0.0 and conv_price > 0.0:
            parity_price = round((100.0 / conv_price) * spot_price, 2)
            cpr_pct = round(((cb_market_price - parity_price) / parity_price) * 100.0, 2) if cb_market_price is not None else None
        else:
            parity_price = None
            cpr_pct = None

        # 130% 強制贖回價位
        call_trigger_price = round(conv_price * 1.30, 2)
        if spot_price and spot_price > 0.0:
            dist_to_call_pct = round(((call_trigger_price - spot_price) / spot_price) * 100.0, 2)
            is_above_130 = spot_price >= call_trigger_price
        else:
            dist_to_call_pct = None
            is_above_130 = False

        # 下次賣回權倒數日
        days_to_put = None
        if next_put_date_str:
            try:
                put_dt = datetime.strptime(next_put_date_str, "%Y-%m-%d").date()
                today = date.today()
                days_to_put = (put_dt - today).days
            except Exception as e:
                logger.debug(f"[cb_arbitrage] parse put date failed: {e}")

        # 判定套利與主力聯動狀態
        state = "NORMAL_TRADING"
        state_label = "常態連動交易"
        synergy_score = 50.0  # 0 ~ 100
        tactics_note = "現貨與債券價位處於一般供需均衡區間。"

        # 法定摩擦成本扣除 (TWSE 現股放空 0.30% 證交稅 + CB/現股雙腿手續費 + T+5 轉股期間借券費約 3.0% 年化)
        arb_friction_pct = round((SWING_TAX_RATE + 2.0 * commission_rate() + (0.03 * 5.0 / 365.0)) * 100.0, 3)
        net_arb_spread_pct = round(-cpr_pct - arb_friction_pct, 2) if cpr_pct is not None else None

        if cb_market_price is None:
            state = "NO_MARKET_PRICE"
            state_label = "無即時市價"
            synergy_score = 50.0
            tactics_note = "查無該可轉債即時集中市場撮合報價，不捏造市價與折溢價率。"
        elif spot_price and spot_price > 0.0 and parity_price is not None and cpr_pct is not None:
            if is_above_130:
                state = "ABOVE_130_REDEMPTION_ZONE"
                state_label = "突破130%強迫贖回區"
                synergy_score = 92.0
                tactics_note = "現貨已超越 130% 贖回門檻，若維持 30 日達標，公司將強制收回，債權人勢必轉股賣現貨或拉高套現。"
            elif dist_to_call_pct is not None and 0.0 < dist_to_call_pct <= 8.0:
                state = "PUMP_TO_REDEMPTION_TARGET"
                state_label = "逼近130%強贖拉抬目標"
                synergy_score = 88.0
                tactics_note = f"現貨距 130% 贖回價僅差 {dist_to_call_pct}%，主力與公司派有強烈拉抬動機，促使債轉股免除償債壓力。"
            elif net_arb_spread_pct is not None and net_arb_spread_pct >= 1.0:
                state = "DISCOUNT_ARBITRAGE"
                state_label = "負溢價(折價)套利機會"
                synergy_score = 85.0
                tactics_note = (
                    f"CB 出現折價 {abs(cpr_pct):.2f}%，扣除現股放空 0.30% 證交稅、雙邊手續費與 T+5 借券成本 ({arb_friction_pct:.2f}%) 後，"
                    f"淨套利利差約 +{net_arb_spread_pct:.2f}%（仍須確認券源流動性）。"
                )
            elif cb_market_price <= 105.0:
                state = "FLOOR_PROTECTION_ASYMMETRY"
                state_label = "保底價不對稱買點"
                synergy_score = 75.0
                tactics_note = f"CB 價格 {cb_market_price} 元貼近賣回底價 {put_price} 元，下檔風險極低，具備高度凸性向上期權空間。"
            elif cpr_pct > 25.0:
                state = "HIGH_PREMIUM_WARNING"
                state_label = "高溢價虛胖警戒"
                synergy_score = 35.0
                tactics_note = f"CB 溢價率高達 {cpr_pct}%，遠高於現貨轉換平價，現貨回檔時 CB 修正壓力劇烈。"
            else:
                state = "HEALTHY_EQUITY_LINKAGE"
                state_label = "健康連動區間"
                synergy_score = 65.0
                tactics_note = "CB 與現貨保持正常 0~15% 溢價率，走勢隨標的正向連動。"

        return {
            "cb_code": cb_code,
            "cb_name": cb_name,
            "underlying_code": underlying_code,
            "underlying_name": underlying_name,
            "conversion_price": conv_price,
            "cb_market_price": cb_market_price,
            "spot_price": spot_price,
            "parity_price": parity_price,
            "cpr_pct": cpr_pct,
            "arbitrage_friction_pct": arb_friction_pct,
            "net_arbitrage_spread_pct": net_arb_spread_pct,
            "call_trigger_price": call_trigger_price,
            "dist_to_call_pct": dist_to_call_pct,
            "is_above_130": is_above_130,
            "put_price": put_price,
            "next_put_date": next_put_date_str,
            "days_to_put": days_to_put,
            "maturity_date": maturity_date_str,
            "credit_rating": credit_rating,
            "is_secured": is_secured,
            "total_issue_size_m": issue_size_m,
            "state": state,
            "state_label": state_label,
            "synergy_score": synergy_score,
            "tactics_note": tactics_note,
        }

    def get_cb_analysis_for_stock(self, stock_id: str) -> Dict[str, Any]:
        """
        查詢特定個股名下所有可轉債之聯動與套利狀態
        """
        clean_code = stock_id.strip().replace(".TW", "").replace(".TWO", "")
        matched = [cb for cb in self._cb_records if cb.get("underlying_code") == clean_code]

        quote_info = self.get_latest_spot_price(clean_code)
        spot_price = quote_info["close"] if quote_info else None
        quote_date = quote_info["date"] if quote_info else None

        if not matched:
            return {
                "stock_id": clean_code,
                "has_cb": False,
                "cb_count": 0,
                "quote_date": quote_date,
                "spot_price": spot_price,
                "cb_list": [],
                "summary": f"標的 {clean_code} 目前市場上無掛牌中之可轉換公司債 (CB)。",
            }

        cb_results = [self.analyze_cb(cb, spot_price=spot_price) for cb in matched]
        # 依 synergy_score 排序
        cb_results.sort(key=lambda x: x.get("synergy_score", 0), reverse=True)

        top_cb = cb_results[0]

        # 查詢借券賣出與融券餘額 (SBL & Margin Short) 以驗證套利閉環
        sbl_info = {
            "sbl_balance": 0,
            "sbl_sell": 0,
            "short_balance": 0,
            "short_margin_ratio": 0.0,
            "arbitrage_loop_status": "NONE",
            "arbitrage_loop_label": "無借券套利跡象"
        }
        if self.inst_db_path.exists():
            try:
                with db_session(self.inst_db_path, readonly=True) as conn:
                    cur = conn.cursor()
                    cur.execute("""
                        SELECT sbl_balance, sbl_sell, short_balance, short_margin_ratio
                        FROM margin_daily
                        WHERE stock_id = ?
                        ORDER BY date DESC
                        LIMIT 1
                    """, (clean_code,))
                    row = cur.fetchone()
                    if row:
                        sbl_b = row[0] or 0
                        sbl_s = row[1] or 0
                        sh_b = row[2] or 0
                        sm_r = row[3] or 0.0
                        sbl_info["sbl_balance"] = sbl_b
                        sbl_info["sbl_sell"] = sbl_s
                        sbl_info["short_balance"] = sh_b
                        sbl_info["short_margin_ratio"] = round(float(sm_r), 2)

                        if top_cb.get("parity_price", 0) >= 102.0 and (sbl_b > 1000 or sh_b > 500):
                            sbl_info["arbitrage_loop_status"] = "DELTA_HEDGED_LOCKED"
                            sbl_info["arbitrage_loop_label"] = "[鎖定套利] CB溢價借券賣出避險閉環"
                        elif top_cb.get("is_above_130") or (top_cb.get("dist_to_call_pct") is not None and top_cb.get("dist_to_call_pct") <= 8.0):
                            sbl_info["arbitrage_loop_status"] = "CALL_PUMPING_SPOT"
                            sbl_info["arbitrage_loop_label"] = "[現貨拉抬] 主力衝刺130%強迫贖回"
                        elif top_cb.get("cpr_pct", 0) < -1.0:
                            sbl_info["arbitrage_loop_status"] = "DISCOUNT_CASH_CONVERSION"
                            sbl_info["arbitrage_loop_label"] = "[折價套利] 買CB轉現股鎖定價差"
            except Exception as e:
                logger.debug(f"[cb_arbitrage] sbl query failed for {clean_code}: {e}")

        summary = (
            f"標的 {clean_code} 發行有 {len(matched)} 檔可轉債。主力關注檔「{top_cb['cb_name']}」"
            f"轉換價 {top_cb['conversion_price']} 元，強贖門檻 {top_cb['call_trigger_price']} 元 "
            f"(距目前現貨 {top_cb['dist_to_call_pct']}%). 溢價率 {top_cb['cpr_pct']}%, 狀態: {top_cb['state_label']}。"
            f" 借券套利閉環: {sbl_info['arbitrage_loop_label']}。"
        )

        return {
            "stock_id": clean_code,
            "has_cb": True,
            "cb_count": len(cb_results),
            "quote_date": quote_date,
            "spot_price": spot_price,
            "cb_list": cb_results,
            "top_cb": top_cb,
            "sbl_info": sbl_info,
            "summary": summary,
        }

    def scan_market_wide_cb_radar(self) -> List[Dict[str, Any]]:
        """
        掃描全市場可轉債套利機會 (折價套利、逼近強贖、保底不對稱買點)
        """
        results = []
        for cb in self._cb_records:
            u_code = cb.get("underlying_code", "")
            quote_info = self.get_latest_spot_price(u_code)
            spot_p = quote_info["close"] if quote_info else None
            res = self.analyze_cb(cb, spot_price=spot_p)
            results.append(res)

        # 優先推薦高套利/高聯動價值的標的
        results.sort(key=lambda x: x.get("synergy_score", 0), reverse=True)
        return results

    def calculate_cb_greeks(
        self,
        stock_price: float,
        conversion_price: float,
        time_to_maturity_years: float,
        volatility: float = 0.30,
        cb_market_price: Optional[float] = None,
        dividend_yield: float = 0.02,
        credit_spread: float = 0.015
    ) -> Dict[str, Any]:
        """委託進階引擎計算 BSM 嵌入選擇權價值與四大 Greeks (Delta, Gamma, Vega, Theta)"""
        return self.advanced_engine.calculate_cb_greeks(
            stock_price=stock_price,
            conversion_price=conversion_price,
            time_to_maturity_years=time_to_maturity_years,
            volatility=volatility,
            cb_market_price=cb_market_price,
            dividend_yield=dividend_yield,
            credit_spread=credit_spread
        )

    def compute_delta_neutral_hedge_plan(
        self,
        symbol: str,
        cb_code: str,
        holding_cb_bonds: int = 10,
        stock_price: float = 100.0,
        conversion_price: float = 95.0,
        time_to_maturity_years: float = 2.0,
        volatility: float = 0.30
    ) -> Dict[str, Any]:
        """委託進階引擎計算 Delta 中性動態放空避險計劃與 Gamma 凸性套利矩陣"""
        return self.advanced_engine.compute_delta_neutral_hedge_plan(
            symbol=symbol,
            cb_code=cb_code,
            holding_cb_bonds=holding_cb_bonds,
            stock_price=stock_price,
            conversion_price=conversion_price,
            time_to_maturity_years=time_to_maturity_years,
            volatility=volatility
        )


# 單例引擎執行個體
cb_arbitrage_engine = CBArbitrageEngine()

__all__ = [
    "CBArbitrageEngine",
    "AdvancedCBArbitrageEngine",
    "cb_arbitrage_engine"
]

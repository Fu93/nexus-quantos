# -*- coding: utf-8 -*-
"""
core/derivatives_engine.py
================================================================================
TAIFEX Derivatives, Options Surface & Dynamic Macro Hedging Desk
(<DERIV> / <MAXPAIN> / <HEDGE>)
================================================================================
Calculates:
1. TXO Options Strike Ladder, Call/Put Open Interest distribution & Implied Volatility.
2. Max Pain Point (莊家最大獲利結算點):
   Pain(K) = sum(OI_C * max(0, K - K_C) * 50) + sum(OI_P * max(0, K_P - K) * 50)
3. Call Wall (壓力長城) & Put Wall (支撐長城) identification.
4. Black-Scholes Option Greeks approximation (Delta, Gamma, Theta, Vega).
5. Dynamic Beta-Neutral Macro Hedging overlay (TXF x 200, MTX x 50) integration.

100% Zero-Emoji Compliance.
"""

import os
import sys
import math
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field, asdict
from core.db_helper import db_session

logger = logging.getLogger("derivatives_engine")

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "institutional.db"

def _std_norm_cdf(x: float) -> float:
    """標準常態分佈累積概率函數 CDF"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def _std_norm_pdf(x: float) -> float:
    """標準常態分佈機率密度函數 PDF"""
    return (1.0 / math.sqrt(2.0 * math.pi)) * math.exp(-0.5 * x * x)

def _black_scholes_greeks(
    spot: float,
    strike: float,
    tte: float,
    vol: float,
    r: float = 0.016
) -> Dict[str, float]:
    """
    計算歐式/台指選擇權 Black-Scholes Greeks:
    tte: 年化到期時間 (例如 15/365)
    vol: 年化隱含波動率 (例如 0.18)
    r: 無風險利率 (例如 0.016)
    """
    if spot <= 0 or strike <= 0 or tte <= 0.001 or vol <= 0.001:
        return {
            "call_delta": 0.5, "put_delta": -0.5,
            "gamma": 0.0001, "vega": 10.0,
            "call_theta": -10.0, "put_theta": -10.0
        }

    sqrt_tte = math.sqrt(tte)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * tte) / (vol * sqrt_tte)
    d2 = d1 - vol * sqrt_tte

    pdf_d1 = _std_norm_pdf(d1)
    call_delta = _std_norm_cdf(d1)
    put_delta = call_delta - 1.0

    gamma = pdf_d1 / (spot * vol * sqrt_tte)
    vega = spot * sqrt_tte * pdf_d1 / 100.0  # 每 1% 波動率之敏感度

    # Theta (以每日為單位計算，除以 365)
    df = math.exp(-r * tte)
    term1 = -(spot * pdf_d1 * vol) / (2.0 * sqrt_tte)
    call_theta = (term1 - r * strike * df * _std_norm_cdf(d2)) / 365.0
    put_theta = (term1 + r * strike * df * _std_norm_cdf(-d2)) / 365.0

    return {
        "call_delta": round(call_delta, 4),
        "put_delta": round(put_delta, 4),
        "gamma": round(gamma, 6),
        "vega": round(vega, 2),
        "call_theta": round(call_theta, 2),
        "put_theta": round(put_theta, 2)
    }

def _bs_price(spot: float, strike: float, tte: float, vol: float, r: float, is_call: bool) -> float:
    """Black-Scholes 閉合解價格"""
    if tte <= 0 or vol <= 0:
        return max(0.0, spot - strike) if is_call else max(0.0, strike - spot)
    sqrt_tte = math.sqrt(tte)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * tte) / (vol * sqrt_tte)
    d2 = d1 - vol * sqrt_tte
    df = math.exp(-r * tte)
    if is_call:
        return spot * _std_norm_cdf(d1) - strike * df * _std_norm_cdf(d2)
    else:
        return strike * df * _std_norm_cdf(-d2) - spot * _std_norm_cdf(-d1)

def bs_implied_vol(
    spot: float,
    strike: float,
    tte: float,
    market_price: float,
    r: float = 0.016,
    is_call: bool = True
) -> float:
    """
    透過牛頓-拉夫森法 (Newton-Raphson) 結合二分法求解選擇權真實隱含波動率。
    嚴禁使用經驗二次多項式硬編碼造假。
    """
    if market_price <= 0:
        return 0.18
    # 歐式期權無套利下限 (Lower Arbitrage Bound)
    # Call: max(0, S - K * e^(-r*T)), Put: max(0, K * e^(-r*T) - S)
    df = math.exp(-r * max(0.0, tte))
    intrinsic = max(0.0, spot - strike * df) if is_call else max(0.0, strike * df - spot)
    if market_price < intrinsic:
        return 0.10
    vol = math.sqrt(2.0 * math.pi / max(0.001, tte)) * (market_price / spot)
    vol = max(0.05, min(2.0, vol))

    for _ in range(30):
        p = _bs_price(spot, strike, tte, vol, r, is_call)
        diff = p - market_price
        if abs(diff) < 1e-3:
            return round(vol, 4)
        sqrt_tte = math.sqrt(tte)
        d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * tte) / (vol * sqrt_tte)
        vega = spot * sqrt_tte * _std_norm_pdf(d1)
        if vega < 1e-4:
            break
        vol -= diff / vega
        if vol <= 0.01 or vol > 3.0:
            break

    low, high = 0.01, 3.0
    for _ in range(40):
        mid = 0.5 * (low + high)
        p = _bs_price(spot, strike, tte, mid, r, is_call)
        if abs(p - market_price) < 1e-3:
            return round(mid, 4)
        if p < market_price:
            low = mid
        else:
            high = mid
    return round(0.5 * (low + high), 4)

@dataclass

class OptionStrikeLevel:
    strike: float
    call_oi: int
    call_vol: int
    call_iv_pct: float
    call_delta: float
    call_gamma: float
    call_theta: float
    put_oi: int
    put_vol: int
    put_iv_pct: float
    put_delta: float
    put_gamma: float
    put_theta: float
    total_loss_pain: float
    is_max_pain: bool = False
    is_call_wall: bool = False
    is_put_wall: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

@dataclass
class DerivativesSurfaceResult:
    spot_index: float
    expiry_date: str
    days_to_expiry: int
    # 2026-10-04: 期交所每日行情表不含未平倉量。OI 缺資料時下列 6 欄為 None
    # （而非 0），否則 Max Pain / Walls 會退化成無意義的首檔履約價卻仍被
    # 當成有效結論輸出。total_*_oi 永遠是真實總和。
    max_pain_strike: Optional[float]
    min_pain_value_twd: Optional[float]
    call_wall_strike: Optional[float]
    call_wall_oi: Optional[int]
    put_wall_strike: Optional[float]
    put_wall_oi: Optional[int]
    total_call_oi: int
    total_put_oi: int
    pc_ratio_oi: Optional[float]
    pc_ratio_volume: float
    market_maker_bias: str
    strikes: List[OptionStrikeLevel]
    narrative: str

    def to_dict(self) -> Dict[str, Any]:
        res = asdict(self)
        res["strikes"] = [s.to_dict() if isinstance(s, OptionStrikeLevel) else s for s in self.strikes]
        return res

class DerivativesEngine:
    """
    機構級台指選擇權 (TXO) 與期貨衍生品量化引擎。
    """
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = Path(db_path) if db_path else DB_PATH

    def get_latest_index_price(self) -> float:
        """動態讀取加權指數收盤價 (優先讀取即時大盤、K 線、CSV 或資料庫真實行情)"""
        try:
            from core.realtime_twse import get_realtime_index
            rt = get_realtime_index(include_ohlc=False)
            if rt and rt.get("index") and float(rt["index"]) > 1000.0:
                return float(rt["index"])
        except Exception:
            pass

        try:
            from core.data_provider import UnifiedDataProvider
            kline = UnifiedDataProvider.get_kline('^TWII')
            if kline and kline.closes and float(kline.closes[-1]) > 1000.0:
                return float(kline.closes[-1])
        except Exception:
            pass

        # Real price from price_cache/TAIEX.csv
        taiex_file = BASE_DIR / "price_cache" / "TAIEX.csv"
        if taiex_file.exists():
            try:
                import pandas as pd
                df = pd.read_csv(taiex_file)
                if not df.empty and "close" in df.columns:
                    val = float(df.iloc[-1]["close"])
                    if val > 1000.0:
                        return val
            except Exception:
                pass

        if self.db_path.exists():
            try:
                with db_session(str(self.db_path)) as conn:
                    r = conn.execute("SELECT close FROM daily_quotes WHERE code = '^TWII' ORDER BY date DESC LIMIT 1").fetchone()
                    if r and r[0] and float(r[0]) > 1000.0:
                        return float(r[0])
            except Exception:
                pass

        raise RuntimeError("加權指數真實行情不可用 (即時大盤、UnifiedDataProvider、TAIEX.csv 皆查無數據)")

    def get_latest_taifex_macro(self) -> Dict[str, Any]:
        """從 institutional.db 取得最新 TAIFEX 數據，嚴禁偽造未平倉數字。

        2026-10-18: 改為共用 core.taifex_macro_engine 的驗證。舊碼自己查表，
        futures timeout 留下的 long/short OI=0 列會被當成有效數據回傳；
        現在同一列會被判為不可用，回傳 DATA_UNAVAILABLE 讓風控降級。
        """
        try:
            from core.taifex_macro_engine import get_latest_taifex_macro as _get_latest
            macro = _get_latest(str(self.db_path))
            if isinstance(macro, dict):
                return macro
        except Exception as e:
            logger.error(f"[DerivativesEngine] 讀取期交所數據失敗: {e}")

        return {
            "date": "N/A",
            "foreign_tx_net_oi": 0,
            "foreign_tx_daily_diff": 0,
            "itrust_tx_net_oi": 0,
            "dealer_tx_net_oi": 0,
            "pc_ratio": 100.0,
            "put_oi": 0,
            "call_oi": 0,
            "macro_bias": "DATA_UNAVAILABLE",
            "macro_risk_multiplier": 1.0
        }

    @staticmethod
    def calculate_max_pain(
        strikes: List[float],
        call_ois: List[int],
        put_ois: List[int],
        point_multiplier: float = 50.0
    ) -> Tuple[float, float, List[float]]:
        """
        計算選擇權結算最大痛點 (Max Pain):
        Pain(K) = sum_{j} [ OI_C(j) * max(0, K - Strike_j) + OI_P(j) * max(0, Strike_j - K) ] * point_multiplier
        """
        n = len(strikes)
        if n == 0:
            return 0.0, 0.0, []

        pain_values: List[float] = []
        min_pain = float("inf")
        best_strike = strikes[0]

        for k in strikes:
            total_pain = 0.0
            for j in range(n):
                c_strike = strikes[j]
                c_oi = call_ois[j]
                p_oi = put_ois[j]

                # 買權買方獲利 (若結算價 k > 履約價 c_strike)
                if k > c_strike:
                    total_pain += (k - c_strike) * c_oi * point_multiplier

                # 賣權買方獲利 (若結算價 k < 履約價 c_strike)
                if k < c_strike:
                    total_pain += (c_strike - k) * p_oi * point_multiplier

            pain_values.append(round(total_pain, 2))
            if total_pain < min_pain:
                min_pain = total_pain
                best_strike = k

        return best_strike, round(min_pain, 2), pain_values

    def build_options_surface(
        self,
        spot_override: Optional[float] = None,
        days_to_expiry: int = 14,
        as_of_date: Optional[str] = None
    ) -> DerivativesSurfaceResult:
        """
        建立台指選擇權真實履約價階梯、未平倉長城、莊家痛點與 Greeks 矩陣。
        100% 來自期交所每日盤後結算數據 (taifex_options_daily)，絕無高斯分佈合成或假數據。
        """
        spot = spot_override if spot_override and spot_override > 1000.0 else self.get_latest_index_price()
        macro_info = self.get_latest_taifex_macro()
        tte = max(1.0, float(days_to_expiry)) / 365.0

        # 先以 SQLite SSOT 決定目標交易日。湖倉 parquet 可能落後於 DB；
        # 若直接讓湖倉自己挑 MAX(trade_date)，會把舊日 OI 當成最新盤面。
        if not self.db_path.exists():
            raise RuntimeError(f"資料庫不存在: {self.db_path}")
        if as_of_date:
            target_date = str(as_of_date)[:10]
        else:
            with db_session(str(self.db_path)) as conn:
                date_row = conn.execute(
                    "SELECT trade_date FROM taifex_options_daily ORDER BY trade_date DESC LIMIT 1"
                ).fetchone()
            if not date_row:
                raise RuntimeError("期交所選擇權數據表 taifex_options_daily 無任何真實契約數據")
            target_date = str(date_row[0])

        # ── 向量化湖倉快路徑 (DuckDB Vectorized Lakehouse Fast-Path) ──
        lakehouse_data = None
        try:
            from core.lakehouse_manager import LakehouseManager
            lhm = LakehouseManager.get_instance()
            if lhm.is_options_ready():
                lakehouse_data = lhm.get_options_surface_data(
                    spot=spot, days_to_expiry=days_to_expiry, as_of_date=target_date
                )
                if lakehouse_data:
                    # 湖倉必須真的回傳同一交易日，且不是全零 OI，才可取代 SQLite。
                    if str(lakehouse_data.get("target_date")) != target_date:
                        lakehouse_data = None
                    else:
                        lh_oi = sum(
                            int(r[1] or 0) + int(r[2] or 0)
                            for r in lakehouse_data.get("data_rows") or []
                        )
                        if lh_oi <= 0:
                            lakehouse_data = None
        except Exception:
            lakehouse_data = None

        if lakehouse_data:
            active_month = lakehouse_data["active_month"]
            strikes = lakehouse_data["strikes"]
            data_rows = lakehouse_data["data_rows"]
        else:
            # ── 平滑回退 SQLite (Fallback to SQLite SSOT) ──
            with db_session(str(self.db_path)) as conn:
                # 尋找該交易日最具流動性之結算月份 (例如當月或次月契約)
                active_month_row = conn.execute(
                    "SELECT contract_month FROM taifex_options_daily WHERE trade_date = ? GROUP BY contract_month ORDER BY SUM(volume) DESC LIMIT 1",
                    (target_date,)
                ).fetchone()
                if not active_month_row:
                    raise RuntimeError(f"期交所選擇權數據表 taifex_options_daily 中交易日 {target_date} 無任何契約數據")
                active_month = active_month_row[0]

                # 抓取該交易日最接近現貨價之 21 檔真實履約價
                strike_rows = conn.execute(
                    """
                    SELECT strike
                    FROM taifex_options_daily
                    WHERE trade_date = ? AND contract_month = ?
                    GROUP BY strike
                    ORDER BY ABS(strike - ?) ASC
                    LIMIT 21
                    """,
                    (target_date, active_month, spot)
                ).fetchall()

                if not strike_rows:
                    raise RuntimeError(f"taifex_options_daily 中交易日 {target_date} 查無契約 {active_month} 之履約價數據")

                strikes = sorted([float(r[0]) for r in strike_rows])

                # 取得各履約價之買權與賣權未平倉量、成交量與收盤結算價 (嚴格鎖定單一交易日)
                q_data = """
                SELECT strike,
                       SUM(CASE WHEN option_type='Call' THEN open_interest ELSE 0 END) as c_oi,
                       SUM(CASE WHEN option_type='Put' THEN open_interest ELSE 0 END) as p_oi,
                       SUM(CASE WHEN option_type='Call' THEN volume ELSE 0 END) as c_vol,
                       SUM(CASE WHEN option_type='Put' THEN volume ELSE 0 END) as p_vol,
                       MAX(CASE WHEN option_type='Call' THEN close_price ELSE 0 END) as c_px,
                       MAX(CASE WHEN option_type='Put' THEN close_price ELSE 0 END) as p_px
                FROM taifex_options_daily
                WHERE trade_date = ? AND contract_month = ? AND strike >= ? AND strike <= ?
                GROUP BY strike
                ORDER BY strike ASC
                """
                data_rows = conn.execute(q_data, (target_date, active_month, strikes[0], strikes[-1])).fetchall()

        data_map = {r[0]: r for r in data_rows}
        call_ois: List[int] = []
        put_ois: List[int] = []
        call_vols: List[int] = []
        put_vols: List[int] = []
        c_pxs: List[float] = []
        p_pxs: List[float] = []

        for k in strikes:
            if k in data_map:
                r = data_map[k]
                call_ois.append(int(r[1]))
                put_ois.append(int(r[2]))
                call_vols.append(int(r[3]))
                put_vols.append(int(r[4]))
                c_pxs.append(float(r[5]))
                p_pxs.append(float(r[6]))
            else:
                call_ois.append(0)
                put_ois.append(0)
                call_vols.append(0)
                put_vols.append(0)
                c_pxs.append(0.0)
                p_pxs.append(0.0)

        # 求解莊家結算最大痛點 (Max Pain)
        best_strike, min_pain, pain_values = self.calculate_max_pain(
            strikes=strikes,
            call_ois=call_ois,
            put_ois=put_ois,
            point_multiplier=50.0
        )

        # 找出 Call Wall 和 Put Wall
        max_c_oi = -1
        call_wall_strike = strikes[0]
        max_p_oi = -1
        put_wall_strike = strikes[0]

        for i, k in enumerate(strikes):
            if call_ois[i] > max_c_oi:
                max_c_oi = call_ois[i]
                call_wall_strike = k
            if put_ois[i] > max_p_oi:
                max_p_oi = put_ois[i]
                put_wall_strike = k

        # 建立完整的 Strike Level 資料與 Greeks
        strike_data_list: List[OptionStrikeLevel] = []
        for i, k in enumerate(strikes):
            # 實證反推隱含波動率 Implied Volatility
            c_iv_val = bs_implied_vol(spot, k, tte, c_pxs[i], r=0.016, is_call=True)
            p_iv_val = bs_implied_vol(spot, k, tte, p_pxs[i], r=0.016, is_call=False)

            c_iv = round(c_iv_val * 100.0, 2)
            p_iv = round(p_iv_val * 100.0, 2)

            greeks_c = _black_scholes_greeks(
                spot=spot,
                strike=k,
                tte=tte,
                vol=max(0.01, c_iv_val),
                r=0.016
            )
            greeks_p = _black_scholes_greeks(
                spot=spot,
                strike=k,
                tte=tte,
                vol=max(0.01, p_iv_val),
                r=0.016
            )

            level = OptionStrikeLevel(
                strike=k,
                call_oi=call_ois[i],
                call_vol=call_vols[i],
                call_iv_pct=c_iv,
                call_delta=greeks_c["call_delta"],
                call_gamma=greeks_c["gamma"],
                call_theta=greeks_c["call_theta"],
                put_oi=put_ois[i],
                put_vol=put_vols[i],
                put_iv_pct=p_iv,
                put_delta=greeks_p["put_delta"],
                put_gamma=greeks_p["gamma"],
                put_theta=greeks_p["put_theta"],
                total_loss_pain=pain_values[i],
                is_max_pain=(k == best_strike),
                is_call_wall=(k == call_wall_strike),
                is_put_wall=(k == put_wall_strike)
            )
            strike_data_list.append(level)

        tot_call_oi = sum(call_ois)
        tot_put_oi = sum(put_ois)
        tot_vol_c = sum(call_vols)
        tot_vol_p = sum(put_vols)

        # ── 資料充足性守門 (2026-10-04) ──
        # 期交所 optDailyMarketReport 頁面**不含未平倉量**（該欄全為 '-'），
        # 因此本引擎目前能拿到成交量與價格，但拿不到 OI。
        # 舊版不管有沒有 OI 都照跑，結果退化輸出：
        #   max_pain_strike = strikes[0]（無意義）、min_pain = 0、call/put_wall_oi = 0，
        #   narrative 卻宣稱「莊家痛點落於 X 點」「多空未平倉壁壘分明」——全是假陳述。
        # 缺 OI 時 Max Pain / Call Wall / Put Wall / P/C-OI 在數學上無意義
        # （所有 payoff 項皆為 0），必須誠實降級，不得包裝成有效結論。
        oi_available = (tot_call_oi > 0) or (tot_put_oi > 0)

        if oi_available:
            pc_ratio_oi = round((tot_put_oi / max(1, tot_call_oi)) * 100.0, 2)
            foreign_tx = macro_info.get("foreign_tx_net_oi", 0)
            if pc_ratio_oi < 85.0 and foreign_tx < -30000:
                mm_bias = "EXTREME_BEARISH_PINNING"
                bias_text = "莊家防守與外資避險強烈偏空，指數受壓於 Call Wall 下方，有向 Max Pain 壓制結算傾向。"
            elif pc_ratio_oi > 110.0:
                mm_bias = "BULLISH_SUPPORT"
                bias_text = "賣權未平倉強勁支撐，Put Wall 提供下檔硬鐵板，有利指數向上挑戰 Call Wall。"
            else:
                mm_bias = "RANGE_BOUND_EQUILIBRIUM"
                bias_text = "多空未平倉壁壘分明，預期加權指數於 Put Wall 與 Call Wall 區間內震盪收斂。"

            import datetime
            now = datetime.date.today()
            expiry_str = (now + datetime.timedelta(days=days_to_expiry)).strftime("%Y-%m-%d")
            narrative = (
                f"台指選擇權莊家痛點落於 {best_strike:.0f} 點 (莊家總賠付 NT$ {min_pain:,.0f})。"
                f"壓力長城 (Call Wall) 構築於 {call_wall_strike:.0f} 點 (OI: {max_c_oi:,} 口)，"
                f"支撐長城 (Put Wall) 錨定於 {put_wall_strike:.0f} 點 (OI: {max_p_oi:,} 口)。"
                f"整體 P/C Ratio 為 {pc_ratio_oi:.2f}%，{bias_text}"
            )
            result = DerivativesSurfaceResult(
                spot_index=round(spot, 2),
                expiry_date=expiry_str,
                days_to_expiry=days_to_expiry,
                max_pain_strike=best_strike,
                min_pain_value_twd=min_pain,
                call_wall_strike=call_wall_strike,
                call_wall_oi=max_c_oi,
                put_wall_strike=put_wall_strike,
                put_wall_oi=max_p_oi,
                total_call_oi=tot_call_oi,
                total_put_oi=tot_put_oi,
                pc_ratio_oi=pc_ratio_oi,
                pc_ratio_volume=round((tot_vol_p / max(1, tot_vol_c)) * 100.0, 2),
                market_maker_bias=mm_bias,
                strikes=strike_data_list,
                narrative=narrative
            )
            return result

        # ── 無 OI：誠實降級 ──
        # 只回報可驗證的東西（現貨、履約價階梯、成交量），OI 依賴的欄位一律 None。
        import datetime
        now = datetime.date.today()
        expiry_str = (now + datetime.timedelta(days=days_to_expiry)).strftime("%Y-%m-%d")
        pc_ratio_vol = round((tot_vol_p / max(1, tot_vol_c)) * 100.0, 2)
        narrative = (
            f"[未平倉量資料缺失] 期交所每日行情表不含 OI（call_oi={tot_call_oi}, "
            f"put_oi={tot_put_oi}），因此 Max Pain / Call Wall / Put Wall / P-C-OI "
            f"本次無法計算，以下欄位回傳 None 而非填 0。"
            f"可驗證部分：現貨 {spot:,.2f}、契約 {active_month}、"
            f"近現貨 {len(strikes)} 檔履約價、買權成交量 {tot_vol_c:,} 口 / "
            f"賣權成交量 {tot_vol_p:,} 口（量 P/C Ratio {pc_ratio_vol:.2f}%）。"
        )
        return DerivativesSurfaceResult(
            spot_index=round(spot, 2),
            expiry_date=expiry_str,
            days_to_expiry=days_to_expiry,
            max_pain_strike=None,
            min_pain_value_twd=None,
            call_wall_strike=None,
            call_wall_oi=None,
            put_wall_strike=None,
            put_wall_oi=None,
            total_call_oi=tot_call_oi,
            total_put_oi=tot_put_oi,
            pc_ratio_oi=None,
            pc_ratio_volume=pc_ratio_vol,
            market_maker_bias="OI_DATA_UNAVAILABLE",
            strikes=strike_data_list,
            narrative=narrative
        )

    def get_empirical_options_iv_slice(
        self,
        forward: Optional[float] = None,
        tau: float = 0.05,
        num_strikes: int = 15,
        as_of_date: Optional[str] = None
    ) -> Tuple[List[float], List[float]]:
        """
        自期交所實證數據表 taifex_options_daily 提取真實履約價與市場隱含波動率切片。
        嚴禁使用硬編碼陣列或二次多項式擬造。
        """
        fwd = forward if forward and forward > 1000.0 else self.get_latest_index_price()
        if not self.db_path.exists():
            raise RuntimeError(f"資料庫不存在: {self.db_path}")

        with db_session(str(self.db_path)) as conn:
            if as_of_date:
                target_date = as_of_date
            else:
                date_row = conn.execute("SELECT trade_date FROM taifex_options_daily ORDER BY trade_date DESC LIMIT 1").fetchone()
                if not date_row:
                    raise RuntimeError("taifex_options_daily 中查無真實契約數據")
                target_date = date_row[0]

            active_month_row = conn.execute(
                "SELECT contract_month FROM taifex_options_daily WHERE trade_date = ? GROUP BY contract_month ORDER BY SUM(volume) DESC LIMIT 1",
                (target_date,)
            ).fetchone()
            if not active_month_row:
                raise RuntimeError(f"taifex_options_daily 中交易日 {target_date} 查無真實契約數據")
            active_month = active_month_row[0]

            strike_rows = conn.execute(
                """
                SELECT strike
                FROM taifex_options_daily
                WHERE trade_date = ? AND contract_month = ?
                GROUP BY strike
                ORDER BY ABS(strike - ?) ASC
                LIMIT ?
                """,
                (target_date, active_month, fwd, num_strikes)
            ).fetchall()

            if not strike_rows:
                raise RuntimeError(f"taifex_options_daily 中交易日 {target_date} 查無契約 {active_month} 之履約價數據")

            strikes = sorted([float(r[0]) for r in strike_rows])

            q_quotes = """
            SELECT strike, option_type, close_price, settlement_price
            FROM taifex_options_daily
            WHERE trade_date = ? AND contract_month = ? AND strike >= ? AND strike <= ?
            """
            rows = conn.execute(q_quotes, (target_date, active_month, strikes[0], strikes[-1])).fetchall()

        quotes_map = {}
        for strike, opt_type, close_px, sett_px in rows:
            px = close_px if close_px and close_px > 0 else (sett_px if sett_px and sett_px > 0 else 0.0)
            quotes_map[(float(strike), str(opt_type))] = float(px)

        market_ivs: List[float] = []
        for k in strikes:
            is_call = (k >= fwd)
            opt_type = "Call" if is_call else "Put"
            mkt_px = quotes_map.get((k, opt_type), 0.0)
            if mkt_px <= 0:
                alt_type = "Put" if is_call else "Call"
                mkt_px = quotes_map.get((k, alt_type), 0.0)
                is_call = (alt_type == "Call")

            iv = bs_implied_vol(fwd, k, tau, mkt_px, r=0.016, is_call=is_call)
            market_ivs.append(round(iv, 4))

        return strikes, market_ivs

    def calculate_macro_hedge_plan(
        self,
        portfolio_capital: Optional[float] = None,
        portfolio_beta: Optional[float] = None,
        regime: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        整合 MacroHedgingEngine 精算動態 Beta 中性避險方案：
        求解大台 (TXF x 200) 與小台 (MTX x 50) 最佳對沖口數。

        2026-10-17 (A-09): 不再以 1,000 萬 / Beta 1.15 當預設帳戶；
        缺少或非法即 raise，避免產生與真實組合無關的避險口數。
        """
        if portfolio_capital is None or portfolio_beta is None:
            raise ValueError(
                "MISSING_HEDGE_INPUTS: calculate_macro_hedge_plan 需要 portfolio_capital 與 portfolio_beta"
            )
        portfolio_capital = float(portfolio_capital)
        portfolio_beta = float(portfolio_beta)
        if not (math.isfinite(portfolio_capital) and portfolio_capital > 0 and
                math.isfinite(portfolio_beta) and portfolio_beta > 0):
            raise ValueError(
                "INVALID_HEDGE_INPUTS: portfolio_capital 與 portfolio_beta 必須為有限正數"
            )
        from core.macro_hedging_engine import MacroHedgingEngine

        macro_data = self.get_latest_taifex_macro()
        spot = self.get_latest_index_price()

        active_regime = regime or macro_data.get("macro_bias", "DEFENSIVE_HEDGE")
        foreign_tx = int(macro_data.get("foreign_tx_net_oi", 0))
        pc_ratio = float(macro_data.get("pc_ratio", 100.0))

        # 1. 精算動態避險比率 h in [0.0, 1.0]
        h_ratio, alerts = MacroHedgingEngine.compute_dynamic_hedge_ratio(
            regime_str=active_regime,
            foreign_tx_net_oi=foreign_tx,
            pc_ratio=pc_ratio
        )

        # 2. 需避險名義金額
        target_hedge_notional = portfolio_capital * portfolio_beta * h_ratio

        # 3. 台指期整數口數規劃
        overlay_res = MacroHedgingEngine.size_taifex_overlay(
            target_hedge_notional=target_hedge_notional,
            txf_price=spot
        )

        # 4. 避險後剩餘淨 Beta
        post_net_beta = round(portfolio_beta * (1.0 - (overlay_res.effective_hedge_notional / max(1.0, portfolio_capital * portfolio_beta))), 3)

        action_plan = (
            f"建議做空大台 (TXF) {overlay_res.txf_contracts} 口、"
            f"做空小台 (MTX) {overlay_res.mtx_contracts} 口，"
            f"總覆蓋金額 NT$ {overlay_res.effective_hedge_notional:,.0f} "
            f"(覆蓋率 {overlay_res.hedge_coverage_pct:.1f}%)，"
            f"預估需備妥原始保證金 NT$ {overlay_res.est_margin_required:,.0f}，"
            f"將投資組合系統性 Beta 自 {portfolio_beta:.2f} 降至 {post_net_beta:.2f}。"
        )

        return {
            "status": "success",
            "market": "TW_DERIVATIVES",
            "portfolio_capital": portfolio_capital,
            "portfolio_beta": portfolio_beta,
            "recommended_hedge_ratio": h_ratio,
            "target_hedge_notional": round(target_hedge_notional, 2),
            "effective_hedge_notional": overlay_res.effective_hedge_notional,
            "residual_unhedged_notional": overlay_res.residual_unhedged_notional,
            "hedge_coverage_pct": overlay_res.hedge_coverage_pct,
            "txf_contracts": overlay_res.txf_contracts,
            "mtx_contracts": overlay_res.mtx_contracts,
            "txf_price": overlay_res.txf_price,
            "est_margin_required": overlay_res.est_margin_required,
            "post_hedge_net_beta": post_net_beta,
            "regime": active_regime,
            "foreign_tx_net_oi": foreign_tx,
            "pc_ratio": pc_ratio,
            "macro_alerts": alerts,
            "action_plan": action_plan
        }

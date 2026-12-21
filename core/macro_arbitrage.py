"""
core/macro_arbitrage.py
Taiwan Institutional Macro Cross-Market Arbitrage & Spread Radar.
Calculates:
1. TXF Futures vs TAIEX Spot Basis Spread & Cost-of-Carry Arbitrage Signals.
2. TSMC ADR (TSM.N) vs Taiwan Spot (2330.TW) Parity, Premium %, and Rolling Z-Score.
3. TAIFEX Institutional (Foreign, Investment Trust, Dealers) Net Open Interest Dynamics.

100% Zero-Emoji Compliance.
"""

import math
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field
from core.db_helper import db_session, get_db_connection
# 2026-10-20 (成本數學 SSOT): 現貨賣出證交稅取自單一事實來源。
from core.trading_constants import SWING_TAX_RATE

logger = logging.getLogger("macro_arbitrage")

@dataclass
class TXFBasisResult:
    spot_price: float
    futures_price: float
    raw_basis: float
    basis_pct: float
    # 除息點數無實證來源時為 None；不得以常數冒充。
    adjusted_basis: Optional[float]
    annualized_yield_pct: float
    regime: str
    arbitrage_action: str
    explanation: str
    friction_points: float = 0.0
    carry_interest_points: float = 0.0
    net_basis: Optional[float] = 0.0
    net_annualized_yield_pct: Optional[float] = 0.0
    # 反向現金套利 (short spot / long futures) 的淨基差：
    #   -adjusted_basis - friction + carry_interest
    net_reverse_basis: Optional[float] = None
    net_reverse_annualized_yield_pct: Optional[float] = None
    dividend_points: Optional[float] = None
    dividend_points_source: str = "UNAVAILABLE"

@dataclass
class ADRParityResult:
    tsmc_tw_price: float
    tsm_adr_usd: float
    usdtwd_rate: float
    adr_ratio: float
    adr_equivalent_tw_price: float
    spread_twd: float
    premium_pct: float
    # 樣本不足時為 None（不得用 11.5 / 3.2 常數冒充歷史基準）。
    historical_mean_premium_pct: Optional[float]
    historical_std_pct: Optional[float]
    z_score: Optional[float]
    signal: str
    action_guidance: str
    baseline_available: bool = True
    sample_size: int = 0

class MacroArbitrageEngine:
    """
    機構級跨市場宏觀套利與期現基差雷達。
    """
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = Path(db_path) if db_path else (Path(__file__).resolve().parent.parent / "data" / "institutional.db")

    @staticmethod
    def calculate_txf_basis(
        spot_price: float,
        futures_price: float,
        days_to_expiry: int = 15,
        risk_free_rate: float = 0.016,
        expected_div_points: Optional[float] = None,
        spot_tax_rate: float = SWING_TAX_RATE,
        broker_fee_rate: float = 0.0008
    ) -> TXFBasisResult:
        """
        計算台指期 (TXF) 與加權指數 (TAIEX) 期現基差及持有成本套利空間。
        raw_basis = futures_price - spot_price
        正價差 (Contango): futures > spot
        逆價差 (Backwardation): futures < spot
        含台灣證券交易稅 0.3% (ETF為0.1%) 及手續費摩擦成本扣除之實質淨基差。

        2026-10-19 (fail-closed): expected_div_points 不再有 35.0 預設常數。
        除息點數若無實證來源，adjusted/net basis 一律 None，且不得輸出
        「除息貼水」或現金套利裁決；只保留可從現貨與期貨直接算出的毛基差。
        """
        spot = float(spot_price)
        fut = float(futures_price)
        raw_basis = round(fut - spot, 2)
        basis_pct = round((raw_basis / max(spot, 1.0)) * 100.0, 2)

        # 持有成本 (資金利息持有成本 + 現貨賣出證交稅 0.3% + 雙邊折讓手續費/期交稅)
        carry_interest_points = round(spot * risk_free_rate * (max(float(days_to_expiry), 1.0) / 365.0), 2)
        friction_rate = spot_tax_rate + broker_fee_rate
        friction_points = round(spot * friction_rate, 2)
        ann_factor = 365.0 / max(float(days_to_expiry), 1.0)
        annualized_yield = round((raw_basis / max(spot, 1.0)) * ann_factor * 100.0, 2)

        div_points = None if expected_div_points is None else float(expected_div_points)
        net_reverse_basis = None
        net_reverse_annualized = None
        if div_points is None:
            adjusted_basis = None
            net_basis = None
            net_annualized_yield = None
            div_source = "UNAVAILABLE"
        else:
            # 加回除權息預期蒸發點數後的實質基差 (現貨持有者到期前可收取除息)
            adjusted_basis = round(raw_basis + div_points, 2)
            net_basis = round(adjusted_basis - friction_points - carry_interest_points, 2)
            net_annualized_yield = round((net_basis / max(spot, 1.0)) * ann_factor * 100.0, 2)
            # 反向現金套利：放空現貨、買進期貨。必須「付出」除息點數、付出摩擦成本、
            # 收取放空所得之資金利息，淨值 = -adjusted_basis - friction + carry。
            # 舊碼只看 adjusted_basis < -60 就裁決套利，完全忽略 177.9 點摩擦。
            net_reverse_basis = round(-adjusted_basis - friction_points + carry_interest_points, 2)
            net_reverse_annualized = round(
                (net_reverse_basis / max(spot, 1.0)) * ann_factor * 100.0, 2
            )
            div_source = "CALLER"

        if raw_basis >= 60.0:
            regime = "SUPER_CONTANGO"
            if div_points is None:
                action = "MONITOR_REQUIRES_DIVIDEND_ESTIMATE"
                explanation = f"大幅正價差 (>60點，毛基差 {raw_basis:+.1f}點)：缺少除息點數的實證估值，無法計算淨基差與現金套利空間；不給出套利裁決。"
            elif net_basis > 0:
                action = "CASH_AND_CARRY_ARBITRAGE"
                explanation = f"大幅正價差 (>60點，毛基差 {raw_basis:+.1f}點)：扣除現貨證交稅({spot_tax_rate*100:.1f}%)及摩擦成本約 {friction_points:.1f}點後，淨基差為 {net_basis:+.1f}點 (淨年化 {net_annualized_yield:+.2f}%)，具備正向期現套利空間。"
            else:
                action = "NO_NET_EDGE"
                explanation = f"帳面大幅正價差 (>60點，毛基差 {raw_basis:+.1f}點)：但扣除現貨證交稅({spot_tax_rate*100:.1f}%)及摩擦成本約 {friction_points:.1f}點後，淨基差為 {net_basis:+.1f}點，無實質超額利潤。"
        elif raw_basis > 10.0:
            regime = "MILD_CONTANGO"
            action = "BULLISH_SENTIMENT_MONITOR"
            explanation = "溫和正價差：市場偏多預期，期貨領先現貨溢價。"
        elif -20.0 <= raw_basis <= 10.0:
            regime = "NORMAL_EQUILIBRIUM"
            action = "NEUTRAL"
            explanation = "基差處於常態無套利區間。"
        elif div_points is None:
            # 無除息點數就不能把逆價差歸因於「除息貼水」，也不給方向性裁決。
            regime = "DEEP_BACKWARDATION" if raw_basis < -60.0 else "BACKWARDATION"
            action = "MONITOR_REQUIRES_DIVIDEND_ESTIMATE"
            explanation = f"逆價差 (毛基差 {raw_basis:+.1f}點)：缺少除息點數的實證估值，無法區分結構性除息貼水或實質套利空間；不給出套利裁決。"
        elif adjusted_basis < -60.0:
            regime = "DEEP_BACKWARDATION"
            if net_reverse_basis is not None and net_reverse_basis > 0:
                action = "REVERSE_CASH_AND_CARRY"
                explanation = (
                    f"扣除除息後仍呈現實質異常深幅逆價差 (調整後基差 {adjusted_basis:+.1f}點)："
                    f"扣除現貨賣出摩擦 {friction_points:.1f}點並加回放空資金利息 "
                    f"{carry_interest_points:.1f}點後，反向淨基差 {net_reverse_basis:+.1f}點 "
                    f"(年化 {net_reverse_annualized:+.2f}%)，具備反向期現套利空間。"
                )
            else:
                action = "NO_NET_EDGE"
                explanation = (
                    f"帳面逆價差 (調整後基差 {adjusted_basis:+.1f}點)，但扣除現貨賣出摩擦 "
                    f"{friction_points:.1f}點並加回放空資金利息 {carry_interest_points:.1f}點後，"
                    f"反向淨基差 {net_reverse_basis:+.1f}點，無實質超額利潤。"
                )
        else:
            regime = "NORMAL_DIVIDEND_BACKWARDATION"
            action = "DIVIDEND_DISCOUNT_HOLD"
            explanation = "常態除息貼水逆價差：反映成分股除息預期點數蒸發，屬結構性常態。"

        return TXFBasisResult(
            spot_price=spot,
            futures_price=fut,
            raw_basis=raw_basis,
            basis_pct=basis_pct,
            adjusted_basis=adjusted_basis,
            annualized_yield_pct=annualized_yield,
            regime=regime,
            arbitrage_action=action,
            explanation=explanation,
            friction_points=friction_points,
            carry_interest_points=carry_interest_points,
            net_basis=net_basis,
            net_annualized_yield_pct=net_annualized_yield,
            net_reverse_basis=net_reverse_basis,
            net_reverse_annualized_yield_pct=net_reverse_annualized,
            dividend_points=div_points,
            dividend_points_source=div_source
        )

    @staticmethod
    def calculate_adr_parity(
        tsmc_tw_price: float,
        tsm_adr_usd: float,
        usdtwd_rate: Optional[float] = None,
        adr_ratio: float = 5.0,
        historical_premiums: Optional[List[float]] = None
    ) -> ADRParityResult:
        """
        計算台積電 ADR (TSM.N) 與台股現貨 (2330.TW) 換股溢價率與均值回歸統計套利 Z-Score。
        換股比率：1 ADR = 5 普通股
        ADR折算台幣每股價 = (TSM_USD * USDTWD) / 5
        """
        tw_p = float(tsmc_tw_price)
        adr_usd = float(tsm_adr_usd)
        if usdtwd_rate is None or usdtwd_rate <= 0:
            from core.macro_data_fetcher import MacroDataFetcher
            live_dict = MacroDataFetcher.get_live_adr_and_fx()
            val = live_dict.get("usdtwd_rate")
            if not val or float(val) <= 0:
                raise ValueError("即時 USD/TWD 匯率不可用，無法計算 ADR 等價台幣")
            fx = float(val)
        else:
            fx = float(usdtwd_rate)

        adr_equiv_tw = round((adr_usd * fx) / adr_ratio, 2)
        spread_twd = round(adr_equiv_tw - tw_p, 2)
        premium_pct = round((spread_twd / max(tw_p, 1.0)) * 100.0, 2)

        # 歷史基準溢價必須來自實際樣本；樣本不足時不得以 11.5 / 3.2 常數
        # 冒充「歷史均值」，也不得輸出均值回歸裁決。
        MIN_SAMPLE = 10
        sample_size = len(historical_premiums or [])
        if sample_size >= MIN_SAMPLE:
            mean_prem = sum(historical_premiums) / sample_size
            var_prem = sum((x - mean_prem) ** 2 for x in historical_premiums) / sample_size
            std_prem = math.sqrt(max(var_prem, 0.01))
            baseline_available = True
        else:
            mean_prem = None
            std_prem = None
            baseline_available = False

        z_score = (
            round((premium_pct - mean_prem) / max(std_prem, 0.1), 2)
            if baseline_available else None
        )

        if not baseline_available:
            signal = "BASELINE_UNAVAILABLE"
            guidance = (
                f"ADR 即時溢價 {premium_pct:+.2f}%，但歷史溢價樣本僅 {sample_size} 筆 "
                f"(門檻 {MIN_SAMPLE} 筆)，無法計算 Z-Score 或均值回歸訊號；"
                "不以常數基準冒充歷史統計。"
            )
        elif z_score >= 2.0:
            signal = "ADR_EXTREME_OVERVALUED"
            guidance = "ADR 溢價超過歷史均值 +2 倍標準差：ADR 面臨估值回調壓力，或台股現貨具備強烈補漲潛力 (配對交易：放空 ADR，做多台股現貨)。"
        elif z_score >= 1.0:
            signal = "ADR_EXPANSION_BULLISH"
            guidance = "ADR 溢價溫和擴大：外資在美股夜盤積極推升，台股開盤具跳空開高激勵動能。"
        elif z_score <= -1.8:
            signal = "ADR_EXTREME_DISCOUNT_COMPRESSION"
            guidance = "ADR 溢價異常收斂至極低或折價：外資買盤冷卻，台股現貨相對承壓，留意防禦修正。"
        else:
            signal = "EQUILIBRIUM_FAIR"
            guidance = "ADR 溢價處於歷史統計合理帶 (Z-Score 在 -1.0 到 +1.0 之間)，價格傳導平穩。"

        return ADRParityResult(
            tsmc_tw_price=tw_p,
            tsm_adr_usd=adr_usd,
            usdtwd_rate=fx,
            adr_ratio=adr_ratio,
            adr_equivalent_tw_price=adr_equiv_tw,
            spread_twd=spread_twd,
            premium_pct=premium_pct,
            historical_mean_premium_pct=None if mean_prem is None else round(mean_prem, 2),
            historical_std_pct=None if std_prem is None else round(std_prem, 2),
            z_score=z_score,
            signal=signal,
            action_guidance=guidance,
            baseline_available=baseline_available,
            sample_size=sample_size
        )

    @staticmethod
    def compute_composite_sentiment(
        inst_flow: Optional[Dict[str, Any]], adr_z_score: Optional[float]
    ) -> Dict[str, Any]:
        """三大分量（外資未平倉 40%、PC Ratio 30%、ADR z 30%）只在值存在時計入。

        2026-10-19 (AUDIT): 舊碼無條件用 inst_flow 的 0 / 100 計算，缺資料時
        oi_score=50、pc_score=60，composite 看起來中性偏多。
        新契約：缺值剔除後以剩餘權重重新正規化；全缺回 score=None。
        """
        components: List[tuple] = []
        flow = inst_flow or {}
        oi = flow.get("foreign_tx_net_oi")
        if oi is not None:
            components.append((
                "foreign_tx_net_oi",
                max(10.0, min(90.0, 50.0 + (float(oi) / 80000.0) * 30.0)),
                0.4,
            ))
        pc = flow.get("pc_ratio")
        if pc is not None:
            components.append(("pc_ratio", max(10.0, min(90.0, float(pc) * 0.6)), 0.3))
        if adr_z_score is not None:
            components.append((
                "adr_historical_baseline",
                max(10.0, min(90.0, 50.0 + (float(adr_z_score) * 12.0))),
                0.3,
            ))
        present = [c[0] for c in components]
        missing = [
            name for name in ("foreign_tx_net_oi", "pc_ratio", "adr_historical_baseline")
            if name not in present
        ]
        if not components:
            return {"score": None, "label": "DATA_UNAVAILABLE", "missing": missing, "coverage": 0.0}
        weight_sum = sum(c[2] for c in components)
        score = round(sum(c[1] * c[2] for c in components) / weight_sum, 1)
        if score >= 60.0:
            label = "BULLISH_FLOW"
        elif score <= 40.0:
            label = "BEARISH_HEDGE"
        else:
            label = "NEUTRAL"
        return {"score": score, "label": label, "missing": missing, "coverage": round(weight_sum, 2)}

    def get_institutional_futures_flow(self) -> Dict[str, Any]:
        """
        從 data/institutional.db 查詢台期所三大法人期貨未平倉最新佈局。
        無實證數據時誠實揭露 DATA_UNAVAILABLE，杜絕虛構合成數字。

        2026-10-19 (AUDIT): 缺資料時所有數值欄位一律 None。舊碼填入 0 / 0 / 0 / 100，
        讓 oi_score=50、pc_score=60 (偏多) 進入 composite_sentiment_score，
        使「沒有籌碼資料」看起來像「中性偏多」。None 才能讓下游剔除該分量。
        """
        if not self.db_path.exists():
            return {
                "date": "N/A",
                "foreign_tx_net_oi": None,
                "foreign_tx_daily_diff": None,
                "itrust_tx_net_oi": None,
                "dealer_tx_net_oi": None,
                "pc_ratio": None,
                "macro_bias": "DATA_UNAVAILABLE",
                "source": "UNAVAILABLE"
            }

        try:
            conn = get_db_connection(str(self.db_path))
            try:
                row = conn.execute(
                    """
                    SELECT date, foreign_tx_net_oi, foreign_tx_daily_diff,
                           itrust_tx_net_oi, dealer_tx_net_oi, pc_ratio, macro_bias
                    FROM taifex_macro_daily
                    ORDER BY date DESC LIMIT 1
                    """
                ).fetchone()
                if row:
                    # 個別欄位為 NULL 時保留 None，不以 0 / 100 補位。
                    def _oi(idx):
                        return None if row[idx] is None else int(row[idx])

                    return {
                        "date": None if row[0] is None else str(row[0]),
                        "foreign_tx_net_oi": _oi(1),
                        "foreign_tx_daily_diff": _oi(2),
                        "itrust_tx_net_oi": _oi(3),
                        "dealer_tx_net_oi": _oi(4),
                        "pc_ratio": None if row[5] is None else float(row[5]),
                        "macro_bias": str(row[6]) if row[6] is not None else "DATA_UNAVAILABLE",
                        "source": "DATABASE"
                    }
            finally:
                conn.close()
        except Exception as e:
            logger.error(f"[MacroArbitrageEngine] 查詢期貨籌碼失敗: {e}")

        return {
            "date": "N/A",
            "foreign_tx_net_oi": None,
            "foreign_tx_daily_diff": None,
            "itrust_tx_net_oi": None,
            "dealer_tx_net_oi": None,
            "pc_ratio": None,
            "macro_bias": "DATA_UNAVAILABLE",
            "source": "UNAVAILABLE"
        }

    def get_adr_history(self, days: int = 60) -> List[Dict[str, Any]]:
        """
        檢索 TSMC ADR (TSM.N) 與台積電現貨 (2330.TW) 真實歷史溢價時間序列，供圖表繪製河流通道。
        絕不使用三角函數合成模擬偽造數據。
        """
        from core.macro_data_fetcher import MacroDataFetcher
        from core.data_provider import DataProvider
        import numpy as np

        adr_bars = MacroDataFetcher.get_adr_history(days=days + 15)
        tw_series = DataProvider.get_cached_close_series("2330", days=days + 15)
        live_fx_dict = MacroDataFetcher.get_live_adr_and_fx()
        fx_val = live_fx_dict.get("usdtwd_rate")
        if not fx_val or float(fx_val) <= 0:
            raise ValueError("即時 USD/TWD 匯率不可用")
        fx_rate = float(fx_val)

        if not adr_bars or not tw_series:
            return []

        tw_dict = dict(zip(tw_series[0], tw_series[1]))
        history = []
        premiums = []

        for bar in adr_bars:
            d_str = bar["date"]
            adr_px = bar["adr_usd"]
            # Look up closest or matching Taiwan trade date
            tw_px = tw_dict.get(d_str)
            if tw_px and tw_px > 0:
                adr_equiv = (adr_px * fx_rate) / 5.0
                prem = round(((adr_equiv - tw_px) / tw_px) * 100.0, 2)
                premiums.append(prem)
                history.append({
                    "date": d_str,
                    "premium_pct": prem,
                    "adr_usd": adr_px,
                    "tw_close": tw_px
                })

        if not history:
            return []

        if len(premiums) >= 10:
            mean_prem = float(np.mean(premiums))
            std_prem = max(0.1, float(np.std(premiums)))
        else:
            mean_prem = None
            std_prem = None

        for item in history:
            if mean_prem is None or std_prem is None:
                # 樣本不足：通道與 Z-Score 無統計意義，不能以常數畫線。
                item["mean"] = None
                item["z_score"] = None
                item["upper_2std"] = None
                item["lower_2std"] = None
            else:
                item["mean"] = round(mean_prem, 2)
                item["z_score"] = round((item["premium_pct"] - mean_prem) / std_prem, 2)
                item["upper_2std"] = round(mean_prem + 2.0 * std_prem, 2)
                item["lower_2std"] = round(mean_prem - 2.0 * std_prem, 2)

        return history[-days:]

    def get_full_macro_profile(
        self,
        spot_price: Optional[float] = None,
        futures_price: Optional[float] = None,
        tsmc_tw_price: Optional[float] = None,
        tsm_adr_usd: Optional[float] = None,
        usdtwd_rate: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        產出全方位宏觀跨市場套利與未平倉整合資料包。
        完全依據實證真實行情與期交所盤後數據。
        """
        from core.macro_data_fetcher import MacroDataFetcher
        from core.data_provider import DataProvider, UnifiedDataProvider

        live_fx_dict = MacroDataFetcher.get_live_adr_and_fx()
        adr_val = tsm_adr_usd if (tsm_adr_usd and tsm_adr_usd > 0) else live_fx_dict.get("tsm_adr_usd")
        if not adr_val or float(adr_val) <= 0:
            raise ValueError("即時台積電 ADR 行情不可用")
        adr_usd = float(adr_val)

        fx_val = usdtwd_rate if (usdtwd_rate and usdtwd_rate > 0) else live_fx_dict.get("usdtwd_rate")
        if not fx_val or float(fx_val) <= 0:
            raise ValueError("即時 USD/TWD 匯率不可用")
        fx = float(fx_val)

        tw_2330 = tsmc_tw_price
        if tw_2330 is None:
            series = DataProvider.get_cached_close_series("2330", days=5)
            if series and len(series[1]) > 0:
                tw_2330 = float(series[1][-1])

        if tw_2330 is None and self.db_path.exists():
            try:
                with db_session(str(self.db_path)) as conn:
                    r = conn.execute("SELECT close FROM daily_quotes WHERE code = '2330' ORDER BY date DESC LIMIT 1").fetchone()
                    if r and r[0]:
                        tw_2330 = float(r[0])
            except Exception:
                pass

        if tw_2330 is None:
            kline = DataProvider.get_kline("2330", days=1)
            if kline and kline.closes:
                tw_2330 = float(kline.closes[-1])
        if tw_2330 is None:
            raise ValueError("台積電 (2330) 真實行情不可用")

        spot = spot_price
        if spot is None:
            try:
                from core.realtime_twse import get_realtime_index
                rt = get_realtime_index(include_ohlc=False)
                if rt and rt.get("index") and float(rt["index"]) > 0:
                    spot = float(rt["index"])
            except Exception:
                pass

        if spot is None:
            try:
                idx_kline = UnifiedDataProvider.get_kline('^TWII')
                if idx_kline and idx_kline.closes:
                    spot = float(idx_kline.closes[-1])
            except Exception:
                pass

        if spot is None:
            from core.derivatives_engine import DerivativesEngine
            spot = DerivativesEngine().get_latest_index_price()

        # 2026-10-19 (fail-closed): 缺期貨報價時不得以現貨指數冒充 futures_price。
        # 先向期交所取真實夜盤台指期；取不到才回 DATA_UNAVAILABLE，不以現貨補位。
        fut: Optional[float] = None
        fut_source: Optional[str] = None
        if futures_price is not None and float(futures_price) > 0:
            fut = float(futures_price)
            fut_source = "CALLER"
        else:
            try:
                from core.taifex_fetcher import get_tx_night_session
                _night = get_tx_night_session()
                _close = _night.get("close") if _night.get("status") == "OK" else None
                if _close is not None and float(_close) > 0:
                    fut = float(_close)
                    fut_source = "TAIFEX_NIGHT"
                else:
                    logger.warning(
                        "[MacroArbitrageEngine] 台指期報價不可用，期現基差停用: %s",
                        _night.get("error") or _night.get("status"),
                    )
            except Exception as exc:
                logger.warning("[MacroArbitrageEngine] 期交所夜盤抓取失敗，期現基差停用: %s", exc)
        basis_res = self.calculate_txf_basis(spot, fut) if fut is not None else None

        # ADR 歷史基準必須來自實際樣本；計算失敗或樣本不足時 baseline_available=False。
        historical_premiums: Optional[List[float]] = None
        try:
            hist_rows = self.get_adr_history(days=60)
            historical_premiums = [
                float(r["premium_pct"]) for r in hist_rows
                if r.get("premium_pct") is not None
            ]
        except Exception as exc:
            logger.warning(f"[MacroArbitrageEngine] ADR 歷史溢價樣本不可用: {exc}")
        adr_res = self.calculate_adr_parity(
            tw_2330, adr_usd, fx, historical_premiums=historical_premiums
        )
        inst_flow = self.get_institutional_futures_flow()

        # Composite Arbitrage Sentiment Score (0 to 100)
        # Foreign OI weight (40%), P/C Ratio weight (30%), ADR Premium weight (30%)
        # 任一分量缺值 → 剔除並重新正規化；全缺 → score=None / DATA_UNAVAILABLE。
        composite = self.compute_composite_sentiment(inst_flow, adr_res.z_score)
        composite_score = composite["score"]
        composite_missing = composite["missing"]

        tpex_data = None
        try:
            from core.realtime_twse import get_realtime_tpex
            tpex_data = get_realtime_tpex()
        except Exception:
            pass
        if not tpex_data:
            tpex_data = {"status": "DATA_UNAVAILABLE", "index": None, "change_pct": None, "yesterday_close": None}

        import datetime
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return {
            "status": "success",
            "timestamp": now_str,
            "tpex": tpex_data,
            "txf_basis": ({
                "status": "OK",
                "spot_price": basis_res.spot_price,
                "futures_price": basis_res.futures_price,
                "futures_price_source": fut_source,
                "raw_basis": basis_res.raw_basis,
                "basis_pct": basis_res.basis_pct,
                "adjusted_basis": basis_res.adjusted_basis,
                "annualized_yield_pct": basis_res.annualized_yield_pct,
                "regime": basis_res.regime,
                "arbitrage_action": basis_res.arbitrage_action,
                "explanation": basis_res.explanation,
                "friction_points": basis_res.friction_points,
                "carry_interest_points": basis_res.carry_interest_points,
                "net_basis": basis_res.net_basis,
                "net_annualized_yield_pct": basis_res.net_annualized_yield_pct,
                "net_reverse_basis": basis_res.net_reverse_basis,
                "net_reverse_annualized_yield_pct": basis_res.net_reverse_annualized_yield_pct,
                "dividend_points": basis_res.dividend_points,
                "dividend_points_source": basis_res.dividend_points_source
            } if basis_res is not None else {
                "status": "DATA_UNAVAILABLE",
                "missing": ["futures_price"],
                "spot_price": round(float(spot), 2) if spot is not None else None,
                "futures_price": None,
                "futures_price_source": "UNAVAILABLE",
                "raw_basis": None,
                "basis_pct": None,
                "adjusted_basis": None,
                "annualized_yield_pct": None,
                "regime": "DATA_UNAVAILABLE",
                "arbitrage_action": "NO_TRADE",
                "explanation": "缺少台指期 (TXF) 報價，不以現貨指數冒充期貨；期現基差與現金套利判斷停用。",
                "friction_points": None,
                "carry_interest_points": None,
                "net_basis": None,
                "net_annualized_yield_pct": None,
                "net_reverse_basis": None,
                "net_reverse_annualized_yield_pct": None,
                "dividend_points": None,
                "dividend_points_source": "UNAVAILABLE"
            }),
            "adr_parity": {
                "tsmc_tw_price": adr_res.tsmc_tw_price,
                "tsm_adr_usd": adr_res.tsm_adr_usd,
                "usdtwd_rate": adr_res.usdtwd_rate,
                "adr_ratio": adr_res.adr_ratio,
                "adr_equivalent_tw_price": adr_res.adr_equivalent_tw_price,
                "spread_twd": adr_res.spread_twd,
                "premium_pct": adr_res.premium_pct,
                "historical_mean_premium_pct": adr_res.historical_mean_premium_pct,
                "historical_std_pct": adr_res.historical_std_pct,
                "z_score": adr_res.z_score,
                "baseline_available": adr_res.baseline_available,
                "sample_size": adr_res.sample_size,
                "signal": adr_res.signal,
                "action_guidance": adr_res.action_guidance
            },
            "institutional_flow": inst_flow,
            "composite_sentiment_score": composite_score,
            "composite_missing": composite_missing,
            "composite_coverage": composite["coverage"],
            "composite_sentiment_label": composite["label"]
        }

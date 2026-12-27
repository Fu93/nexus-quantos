"""
core/macro_arbitrage.py
Taiwan Institutional Macro Cross-Market Arbitrage & Spread Radar.
Calculates:
1. TXF Futures vs TAIEX Spot Basis Spread & Cost-of-Carry Arbitrage Signals.
2. TSMC ADR (TSM.N) vs Taiwan Spot (2330.TW) Parity, Premium %, and Rolling Z-Score.
3. TAIFEX Institutional (Foreign, Investment Trust, Dealers) Net Open Interest Dynamics.

100% Zero-Emoji Compliance.
"""

import logging
from pathlib import Path
from typing import Dict, Any, List, Optional
from dataclasses import asdict, dataclass
from datetime import date
from statistics import fmean, pstdev
from core.macro_params import RISK_FREE_RATE
from core.market_time import market_now
from core.paths import DATA_DIR
from core.db_helper import get_db_connection
# 2026-10-20 (成本數學 SSOT): 現貨賣出證交稅取自單一事實來源。
from core.trading_constants import SWING_TAX_RATE

logger = logging.getLogger("macro_arbitrage")

WINDOW = 60
MIN_SAMPLE = 10


def _number(value):
    return type(value) in (float, int) and -1e12 < value < 1e12


def _quote(value):
    return _number(value) and value >= 1e-6


def _baseline(history):
    """Describe variation in previous sessions only. Never invent dispersion."""
    if len(history) < MIN_SAMPLE or not all(_number(x) for x in history):
        return None, None
    std = pstdev(history)
    return (fmean(history), std) if std > 1e-10 else (None, None)


def _matched_rows(adr_bars, tw_series):
    if not adr_bars or not tw_series:
        return []
    try:
        days, prices = tw_series
        if len(days) != len(prices) or list(days) != sorted(set(days)):
            return []
        tw = dict(zip(days, prices, strict=True))
        previous = ""
        history, premiums = [], []
        for bar in adr_bars:
            key = bar["date"]
            if date.fromisoformat(key).isoformat() != key or key <= previous:
                return []
            previous = key
            adr, fx, price = bar["adr_usd"], bar["usdtwd_rate"], tw.get(key)
            if not all(_quote(v) for v in (price, adr, fx)):
                continue
            converted = adr * fx / 5
            premium = (converted / price - 1) * 100
            trailing = premiums[-WINDOW:]
            mean, std = _baseline(trailing)
            history.append({
                "date": key, "adr_usd": adr, "usdtwd_rate": fx, "tw_close": price,
                "adr_equivalent_tw_price": round(converted, 2), "premium_pct": round(premium, 6),
                "sample_size": len(trailing),
                "mean": round(mean, 4) if std else None, "std": round(std, 4) if std else None,
                "z_score": round((premium - mean) / std, 2) if std else None,
                "upper_2std": round(mean + 2 * std, 4) if std else None,
                "lower_2std": round(mean - 2 * std, 4) if std else None,
            })
            premiums.append(premium)
        return history
    except (IndexError, TypeError, ValueError, KeyError, OverflowError):
        return []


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
        self.db_path = Path(db_path) if db_path else DATA_DIR / "institutional.db"

    @staticmethod
    def calculate_txf_basis(
        spot_price: float,
        futures_price: float,
        days_to_expiry: int = 15,
        risk_free_rate: float = RISK_FREE_RATE,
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
        if not all(_quote(v) for v in (spot_price, futures_price, days_to_expiry)):
            raise ValueError("INVALID_BASIS_INPUT")
        if (any(not _number(v) or not 0 <= v <= 1 for v in (spot_tax_rate, broker_fee_rate))
                or not _number(risk_free_rate) or not -1 <= risk_free_rate <= 1
                or (expected_div_points is not None and (
                    not _number(expected_div_points) or not 0 <= expected_div_points < spot_price))):
            raise ValueError("INVALID_CARRY_INPUT")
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
        if usdtwd_rate is None:
            from core.macro_data_fetcher import MacroDataFetcher
            usdtwd_rate = MacroDataFetcher.get_live_adr_and_fx().get("usdtwd_rate")
        if not all(_quote(v) for v in (tsmc_tw_price, tsm_adr_usd, usdtwd_rate, adr_ratio)):
            raise ValueError("INVALID_ADR_INPUT")

        tw_p, adr_usd, fx = float(tsmc_tw_price), float(tsm_adr_usd), float(usdtwd_rate)
        equivalent = adr_usd * fx / adr_ratio
        adr_equiv_tw = round(equivalent, 2)
        spread_twd = round(equivalent - tw_p, 2)
        premium = (equivalent / tw_p - 1) * 100
        premium_pct = round(premium, 2)
        samples = list(historical_premiums) if historical_premiums is not None else []
        sample_size = len(samples)
        mean_prem, std_prem = _baseline(samples)
        baseline_available = std_prem is not None
        z_score = round((premium - mean_prem) / std_prem, 2) if baseline_available else None
        if not baseline_available:
            signal = "BASELINE_UNAVAILABLE"
            guidance = f"基準需至少 {MIN_SAMPLE} 個有效觀察值且標準差大於零。現有 {sample_size} 筆。"
        elif z_score >= 2.0:
            signal, guidance = "ADR_EXTREME_OVERVALUED", "溢價高於歷史均值至少兩個標準差。"
        elif z_score >= 1.0:
            signal, guidance = "ADR_EXPANSION_BULLISH", "溢價高於歷史均值一至兩個標準差。"
        elif z_score <= -1.8:
            signal, guidance = "ADR_EXTREME_DISCOUNT_COMPRESSION", "溢價低於歷史均值至少 1.8 個標準差。"
        else:
            signal, guidance = "EQUILIBRIUM_FAIR", "溢價位於所用統計區間內。"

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
            from core.revenue_history import report_date
            cutoff = report_date(self.db_path.parent)
            conn = get_db_connection(str(self.db_path), readonly=True)
            try:
                row = conn.execute(
                    """
                    SELECT date, foreign_tx_net_oi, foreign_tx_daily_diff,
                           itrust_tx_net_oi, dealer_tx_net_oi, pc_ratio, macro_bias
                    FROM taifex_macro_daily WHERE date <= ?
                    ORDER BY date DESC LIMIT 1
                    """, (cutoff,)
                ).fetchone()
                if row:
                    # 個別欄位為 NULL 時保留 None，不以 0 / 100 補位。
                    def _oi(idx):
                        return int(row[idx]) if _number(row[idx]) and int(row[idx]) == row[idx] else None
                    if date.fromisoformat(row[0]).isoformat() != row[0]:
                        raise ValueError("Invalid futures report date")

                    return {
                        "date": None if row[0] is None else str(row[0]),
                        "foreign_tx_net_oi": _oi(1),
                        "foreign_tx_daily_diff": _oi(2),
                        "itrust_tx_net_oi": _oi(3),
                        "dealer_tx_net_oi": _oi(4),
                        "pc_ratio": float(row[5]) if _number(row[5]) and row[5] >= 0 else None,
                        "macro_bias": str(row[6]) if row[6] is not None else "DATA_UNAVAILABLE",
                        "source": "DATABASE"
                    }
            finally:
                conn.close()
        except Exception as e:
            logger.warning("No dated TAIFEX position report (%s)", e)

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
        """Same-labelled sessions for retrospective comparison, not simultaneous quotes."""
        from core.data_provider import DataProvider
        from core.macro_data_fetcher import MacroDataFetcher

        if type(days) is not int or not 1 <= days <= 250:
            raise ValueError("INVALID_HISTORY_WINDOW")
        tw = DataProvider.get_cached_close_series("2330", days=500)
        if not tw:
            return []
        # Warm up each row with up to 60 earlier common sessions, independent
        # of the visible range. Never let a later close change an earlier band.
        return _matched_rows(MacroDataFetcher.get_adr_history(days=500), tw)[-days:]

    @staticmethod
    def _basis(spot, futures, source):
        if not (_quote(spot) and _quote(futures)):
            return {
                "status": "DATA_UNAVAILABLE",
                "missing": [k for k, v in (("spot_price", spot), ("futures_price", futures)) if not _quote(v)],
                "spot_price": spot if _quote(spot) else None,
                "futures_price": futures if _quote(futures) else None,
                "futures_price_source": source or "UNAVAILABLE",
                "raw_basis": None, "basis_pct": None, "adjusted_basis": None,
                "annualized_yield_pct": None, "regime": "DATA_UNAVAILABLE",
                "arbitrage_action": "NO_TRADE", "explanation": "缺少可比較的指數或期貨報價。",
                "friction_points": None, "carry_interest_points": None, "net_basis": None,
                "net_annualized_yield_pct": None, "net_reverse_basis": None,
                "net_reverse_annualized_yield_pct": None,
                "dividend_points": None, "dividend_points_source": "UNAVAILABLE",
            }
        observed = asdict(MacroArbitrageEngine.calculate_txf_basis(spot, futures))
        # No expiry or dividend estimate in the two quotes. Do not annualize
        # using the standalone calculator's illustrative tenor.
        observed.update(status="OK", futures_price_source=source, annualized_yield_pct=None,
                        carry_interest_points=None, arbitrage_action="NO_TRADE",
                        explanation="僅列期貨和指數的價差。缺少到期日與除息估計，無法換算淨年化報酬。")
        return observed

    def get_full_macro_profile(
        self,
        spot_price: Optional[float] = None,
        futures_price: Optional[float] = None,
        tsmc_tw_price: Optional[float] = None,
        tsm_adr_usd: Optional[float] = None,
        usdtwd_rate: Optional[float] = None
    ) -> Dict[str, Any]:
        """Keep dated daily comparisons, prior close and user scenarios distinct."""
        from core.data_provider import DataProvider
        from core.data_router import _offline
        from core.taifex_fetcher import get_tx_night_session, matching_night_session

        supplied = (tsmc_tw_price, tsm_adr_usd, usdtwd_rate)
        if any(value is not None and not _quote(value) for value in (*supplied, spot_price, futures_price)):
            raise ValueError("INVALID_MACRO_QUOTE")
        scenario = any(value is not None for value in supplied)
        if scenario and (tsm_adr_usd is None or usdtwd_rate is None):
            raise ValueError("SUPPLY_ADR_AND_FX_TOGETHER")

        def local(code):
            series = DataProvider.get_cached_close_series(code, days=2)
            if series and series[0] and series[1] and _quote(series[1][-1]):
                return {"date": series[0][-1], "price": series[1][-1]}
            return None

        stock = local("2330")
        taiex = local("TWII")
        spot = spot_price if spot_price is not None else (taiex or {}).get("price")
        spot_day = None if spot_price is not None else (taiex or {}).get("date")
        tpex, night = {}, {}
        if not _offline():
            from core.realtime_twse import get_realtime_index, get_realtime_tpex
            if spot_price is None:
                index = get_realtime_index(include_ohlc=False)
                if index and _quote(index.get("index")):
                    spot, spot_day = index["index"], index.get("quote_date")
            tpex = get_realtime_tpex() or {}

        futures = futures_price
        source = "CALLER" if futures_price is not None else None
        if futures_price is None and spot is not None:
            night = get_tx_night_session() or {}
            if (night.get("status") == "OK" and _quote(night.get("close"))
                    and (spot_price is not None or matching_night_session(spot_day, night))):
                futures, source = night["close"], "TAIFEX_NIGHT"
        basis = self._basis(spot, futures, source)
        basis.update(spot_date=spot_day, futures_date=night.get("close_date"), contract=night.get("symbol"))

        history = self.get_adr_history(days=WINDOW + 1)
        latest = history[-1] if history else None
        adr = {"status": "DATA_UNAVAILABLE", "available": False, "signal": "BASELINE_UNAVAILABLE",
               "action_guidance": "需 2330、TSM 和 USD/TWD 同一日期的收盤紀錄。"}
        if scenario:
            tw = tsmc_tw_price if tsmc_tw_price is not None else (stock or {}).get("price")
            if tw is None:
                raise ValueError("SUPPLY_TSMC_TW_PRICE")
            inputs = tw, tsm_adr_usd, usdtwd_rate
            prior = history[-WINDOW:]
        elif latest:
            inputs = latest["tw_close"], latest["adr_usd"], latest["usdtwd_rate"]
            prior = history[:-1]
        if scenario or latest:
            samples = [(r["adr_usd"] * r["usdtwd_rate"] / 5 / r["tw_close"] - 1) * 100 for r in prior]
            parity = self.calculate_adr_parity(*inputs, historical_premiums=samples)
            adr = {**asdict(parity), "available": True,
                   "status": "SCENARIO" if scenario else "DAILY_CLOSES",
                   "date": None if scenario else latest["date"],
                   "baseline_start": prior[0]["date"] if prior else None,
                   "baseline_end": prior[-1]["date"] if prior else None}

        flow = self.get_institutional_futures_flow()
        # A price scenario or an arbitrarily older report cannot describe
        # observed sentiment on the date of another series.
        same_day = flow.get("date") == adr.get("date") and adr.get("date") is not None
        composite = self.compute_composite_sentiment(flow, adr.get("z_score") if same_day else None)
        has_data = adr["available"] or basis["status"] == "OK" or flow.get("source") == "DATABASE"
        return {
            "status": "success" if has_data else "DATA_UNAVAILABLE",
            "timestamp": market_now().isoformat(timespec="seconds"),
            "stock_reference": stock, "index_reference": taiex, "txf_basis": basis,
            "tpex": tpex if tpex else {"status": "DATA_UNAVAILABLE", "index": None, "change_pct": None},
            "adr_parity": adr, "history": history[-WINDOW:],
            "institutional_flow": flow, "composite_sentiment_score": composite["score"],
            "composite_missing": composite["missing"], "composite_coverage": composite["coverage"],
            "composite_sentiment_label": composite["label"],
        }

# -*- coding: utf-8 -*-
"""
core/macro_hedging_engine.py
系統性宏觀風險對沖與動態 Beta 中性避險 Overlay 引擎 (Macro Dynamic Beta-Neutral Hedging Engine)
================================================================================
純 Python 標準庫實作，零外部依賴。

理論背景：
1. Alpha-Beta 分離與系統性風險對沖：
   R_portfolio = α_port + β_port * R_market + ε
   當大盤面臨系統性暴跌（如台指期急殺 600 點、BTC 閃崩 15%）時，哪怕選出的股票再優異，
   也會被整體市場系統性 Beta 強行拉下水。
2. 期貨動態避險覆蓋 (Futures Dynamic Overlay):
   放空對等金額之大盤指數期貨（台指期 TXF/MTX 或 BTCUSDT 永續合約）：
   R_hedged = R_portfolio - h * β_port * R_market = α_port + (1 - h) * β_port * R_market
   當避險比率 h = 1.0 時，淨組合 Beta 歸零 (Market Neutral)，實現純 Alpha 收益。
3. 體制自適應調節 (Regime-Adaptive Sizing):
   - BULL 多頭趨勢: h = 0.0 (不避險，全額捕捉 Beta+Alpha 雙重利潤)
   - VOLATILE 震盪盤整: h = 0.35 (防禦性適度對沖)
   - BEAR 破線空頭 (大盤跌破月線/外資大額空單): h = 0.80 (高規格避險)
   - PANIC 全面恐慌 (融資斷頭/熔斷): h = 1.00 (完全市場中性)
4. 台指期整數規劃 (TXF & MTX Integer Sizing):
   - 大台 TXF: 點數 * 200 新台幣
   - 小台 MTX: 點數 * 50 新台幣
   - 最佳整數組合：min |N_TXF * 200 * P + N_MTX * 50 * P - h * V_beta|
"""

import math
from decimal import Decimal, ROUND_HALF_UP
from numbers import Integral

from core.market_beta import finite, fit_returns
from core.trading_constants import futures_initial_margin
from typing import Dict, Any, Optional, List, Tuple
from dataclasses import dataclass, field, asdict


@dataclass
class TaifexOverlayResult:
    """台指期動態避險口數規劃結果"""
    target_hedge_notional: float      # 目標對沖金額 ($NTD)
    txf_price: float                  # 當前台指期點數
    txf_contracts: int                # 建議做空大台口數 (每點 200)
    mtx_contracts: int                # 建議做空小台口數 (每點 50)
    effective_hedge_notional: float   # 實際對沖覆蓋金額 ($NTD)
    residual_unhedged_notional: float # 未對沖殘差金額 ($NTD)
    hedge_coverage_pct: float         # 實際避險覆蓋率 (%)
    est_margin_required: float        # 預估需備妥之期貨原始保證金 ($NTD)
    narrative: str
    price_source: str = "SUPPLIED_POINTS"
    price_date: Optional[str] = None


@dataclass
class CryptoOverlayResult:
    """加密期貨 BTC 永續避險結果"""
    target_hedge_notional: float      # 目標對沖金額 ($USD)
    btc_price: Optional[float]
    btc_short_qty: Optional[float]
    effective_hedge_notional: Optional[float]
    est_margin_required: Optional[float]
    funding_cost_daily_pct: Optional[float]
    narrative: str
    status: str = "success"
    reason: Optional[str] = None
    leverage: Optional[float] = None


@dataclass
class MacroHedgingCard:
    """宏觀動態對沖總體診斷卡"""
    market: str                       # 'TW_STOCK' | 'CRYPTO'
    portfolio_capital: float          # 投資組合總資金規模
    portfolio_gross_beta: float       # 組合加權總 Beta
    market_regime: str                # 當前大盤體制
    recommended_hedge_ratio: float    # 建議動態避險比率 h (0.0 ~ 1.0)
    target_hedge_notional: float      # 建議避險名義金額
    post_hedge_net_beta: Optional[float]
    is_hedging_active: bool           # 當前是否啟動避險指令
    taifex_overlay: Optional[TaifexOverlayResult] = None
    crypto_overlay: Optional[CryptoOverlayResult] = None
    macro_alerts: List[str] = field(default_factory=list)
    verdict: str = ""
    # 2026-10-20: 成功卡也帶 status，呼叫端才能把「算出來的避險」與「算不出來的避險」
    #   用同一個欄位區分（舊碼的 None 與「沒要求避險」住在同一個值裡）。
    status: str = "success"
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        res = asdict(self)
        return res


class HedgeInputUnavailable(ValueError):
    """避險估算所需輸入缺失、長度不足或統計退化。

    2026-10-20 (靜默失效 BUILD): 舊碼在這些情況回傳 beta=1.0（或整張卡片拋 TypeError
    後被呼叫端的 `except Exception` 吞掉），兩種結果都讓避險口數憑空成立。
    口數 = 資本 × beta × h，beta 是人造的，口數就是人造的。
    本例外攜帶 machine-readable reason，呼叫端必須轉成 DATA_UNAVAILABLE 狀態。
    """

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class MacroHedgingEngine:
    """系統性宏觀風險對沖與期貨動態覆蓋引擎"""

    # 台期所保證金基準 (以 2026 年最新典型保證金估算)
    TXF_INITIAL_MARGIN = futures_initial_margin("TXF")
    MTX_INITIAL_MARGIN = futures_initial_margin("MTX")

    @staticmethod
    def calculate_single_beta(asset_returns, benchmark_returns) -> float:
        """Fit one paired sample with an intercept. Callers must supply co-dated rows."""
        try:
            if asset_returns is None or benchmark_returns is None or not len(asset_returns) or not len(benchmark_returns):
                raise HedgeInputUnavailable("MISSING_RETURN_SERIES")
            if len(asset_returns) != len(benchmark_returns):
                raise HedgeInputUnavailable("UNALIGNED_OBSERVATIONS")
            if len(asset_returns) < 5:
                raise HedgeInputUnavailable("INSUFFICIENT_RETURN_OBSERVATIONS")
            return fit_returns(asset_returns, benchmark_returns).beta
        except HedgeInputUnavailable:
            raise
        except ValueError as exc:
            raise HedgeInputUnavailable(str(exc)) from exc
        except (TypeError, ArithmeticError) as exc:
            raise HedgeInputUnavailable("INVALID_RETURN") from exc

    @classmethod
    def calculate_portfolio_beta(cls, weights, asset_returns_matrix, benchmark_returns) -> float:
        """Use signed fractions of capital. Cash has zero beta and stays uninvested."""
        try:
            if weights is None or asset_returns_matrix is None or not len(weights) or not len(asset_returns_matrix):
                raise HedgeInputUnavailable("MISSING_RETURN_SERIES")
            if benchmark_returns is None or not len(benchmark_returns):
                raise HedgeInputUnavailable("MISSING_BENCHMARK_RETURNS")
            if len(weights) != len(asset_returns_matrix) or not all(finite(w) for w in weights):
                raise HedgeInputUnavailable("INVALID_PORTFOLIO_WEIGHTS")
            beta = math.fsum(float(w) * cls.calculate_single_beta(row, benchmark_returns)
                             for w, row in zip(weights, asset_returns_matrix, strict=True))
            if not math.isfinite(beta):
                raise HedgeInputUnavailable("INVALID_PORTFOLIO_BETA")
            return beta
        except HedgeInputUnavailable:
            raise
        except (ValueError, TypeError, ArithmeticError) as exc:
            raise HedgeInputUnavailable("INVALID_PORTFOLIO_WEIGHTS") from exc

    @classmethod
    def compute_dynamic_hedge_ratio(
        cls,
        regime_str: str,
        benchmark_closes: Optional[List[float]] = None,
        foreign_tx_net_oi: Optional[int] = None,
        pc_ratio: Optional[float] = None
    ) -> Tuple[float, List[str]]:
        """
        根據大盤技術體制與衍生品籌碼動態精算避險比率 h in [0.0, 1.0]

        規則：
        1. 基礎體制 h_base:
           - 多頭/擴張 (BULL): 0.0
           - 盤整/震盪 (RANGE): 0.35
           - 空頭/轉弱 (BEAR): 0.80
           - 恐慌/斷頭 (PANIC): 1.00
        2. 大盤均線破位調整下限
           - 跌破 MA20 時至少 50%
           - 跌破 MA60 時至少 85%
        3. 外資空單壓力調整 Δh_foreign:
           - 外資淨空單 > 30000 口: +0.15
           - P/C Ratio < 85%: +0.10
        """
        if not isinstance(regime_str, str) or not regime_str.strip():
            raise HedgeInputUnavailable("MISSING_MARKET_REGIME")
        if foreign_tx_net_oi is not None and (isinstance(foreign_tx_net_oi, bool) or
                                              not isinstance(foreign_tx_net_oi, Integral)):
            raise HedgeInputUnavailable("INVALID_FOREIGN_OI")
        if pc_ratio is not None and (not finite(pc_ratio) or pc_ratio <= 0):
            raise HedgeInputUnavailable("INVALID_PC_RATIO")
        alerts = []
        r_upper = regime_str.strip().upper()
        if r_upper in {"PANIC", "CIRCUIT", "CIRCUIT_BREAKER", "斷頭", "熔斷", "恐慌"}:
            h = 1.
        elif r_upper in {"BEAR", "BEARISH", "STRONG_BEAR", "BEAR_MARKET", "EXTREME_BEARISH_HEDGE",
                         "DEFENSIVE", "DEFENSIVE_HEDGE", "HEDGE", "空頭", "空方", "回檔", "防守", "避險"}:
            h = .8
        elif r_upper in {"RANGE", "VOLATILE_RANGE", "SIDEWAYS", "震盪", "盤整", "整理"}:
            h = .35
        elif r_upper in {"BULL", "BULLISH", "STRONG_BULL", "BULL_MARKET", "AGGRESSIVE_BULLISH",
                         "MILD_BULLISH", "NEUTRAL", "多頭", "多方", "中性"}:
            h = 0.
        else:
            raise HedgeInputUnavailable("UNKNOWN_MARKET_REGIME")
        alerts.append(f"{r_upper} 的起始避險目標為 {h:.0%}，整數口數可能留下曝險。")
        if benchmark_closes is not None:
            try:
                c = list(benchmark_closes)[-60:]
            except TypeError as exc:
                raise HedgeInputUnavailable("INVALID_BENCHMARK_CLOSE") from exc
            if not all(finite(x) and x > 0 for x in c):
                raise HedgeInputUnavailable("INVALID_BENCHMARK_CLOSE")
            for window, floor in ((60, .85), (20, .50)):
                if len(c) >= window and c[-1] < math.fsum(c[-window:]) / window:
                    h = max(h, floor)
                    alerts.append(f"收盤低於 {window} 日均線，目標下限為 {floor:.0%}。")
                    break

        if foreign_tx_net_oi is not None and foreign_tx_net_oi < -30000:
            h = min(1.0, h + 0.15)
            alerts.append(f"外資台指期累積淨空單高達 {abs(foreign_tx_net_oi):,} 口，避險覆蓋增強 +15%")

        if pc_ratio is not None and pc_ratio < 85.0:
            h = min(1.0, h + 0.10)
            alerts.append(f"選擇權 P/C Ratio 跌破 85% ({pc_ratio:.1f}%) 散戶看空格局，避險增強 +10%")

        final_h = round(max(0.0, min(1.0, h)), 2)
        return final_h, alerts

    @staticmethod
    def _money(value, reason, *, positive=False) -> Decimal:
        if not finite(value) or value < 0:
            raise HedgeInputUnavailable(reason)
        try:
            result = Decimal(str(value)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        except ArithmeticError as exc:
            raise HedgeInputUnavailable(reason) from exc
        if positive and result <= 0:
            raise HedgeInputUnavailable(reason)
        return result

    @classmethod
    def size_taifex_overlay(
        cls,
        target_hedge_notional: float,
        txf_price: Optional[float] = None,
    ) -> TaifexOverlayResult:
        """Nearest TXF/MTX short exposure in TWD. Prefer less exposure on an exact tie."""
        source, day = "SUPPLIED_POINTS", None
        if txf_price is None:
            from core.risk_inputs import dated_index_close
            try:
                day, txf_price = dated_index_close()
                source = "TAIEX_CLOSE_PROXY"
            except (ValueError, TypeError, OSError, RuntimeError) as exc:
                raise HedgeInputUnavailable("TXF_PRICE_UNAVAILABLE", "Missing dated TAIEX close") from exc
        price = cls._money(txf_price, "TXF_PRICE_INVALID", positive=True)
        if price <= 1000 or price != Decimal(str(txf_price)):
            raise HedgeInputUnavailable("TXF_PRICE_INVALID")
        target = cls._money(target_hedge_notional, "INVALID_HEDGE_TARGET")
        unit = price * 50
        lots, rest = divmod(target, unit)
        # One TXF is four MTX. This also handles a carry across a TXF boundary.
        tx, mt = divmod(int(lots) + int(rest * 2 > unit), 4)
        covered = price * (tx * 200 + mt * 50)
        residual = target - covered
        coverage = round(float(100 * covered / target), 2) if target else 0.
        margin = tx * cls.TXF_INITIAL_MARGIN + mt * cls.MTX_INITIAL_MARGIN
        status = "多避險" if residual < 0 else "未覆蓋" if residual > 0 else "差額"
        narrative = (
            f"以 {price:,.2f} 點試算，做空大台 {tx} 口與小台 {mt} 口可覆蓋 NT$ {covered:,.2f}。"
            f"相較目標 NT$ {target:,.2f}，{status} NT$ {abs(residual):,.2f}。"
            f"模擬原始保證金合計 NT$ {margin:,.0f}。"
        )
        return TaifexOverlayResult(
            target_hedge_notional=float(target), txf_price=float(price),
            txf_contracts=tx, mtx_contracts=mt, effective_hedge_notional=float(covered),
            residual_unhedged_notional=float(residual), hedge_coverage_pct=coverage,
            est_margin_required=margin, narrative=narrative, price_source=source, price_date=day,
        )

    @classmethod
    def size_crypto_overlay(
        cls,
        target_hedge_notional: float,
        btc_price: Optional[float] = None,
        funding_rate_8h: Optional[float] = None,
        leverage: Optional[float] = None,
    ) -> CryptoOverlayResult:
        """USD scenario with 0.0001 BTC increments. Funding is positive when a short receives it."""
        target = cls._money(target_hedge_notional, "INVALID_HEDGE_TARGET")
        if leverage is not None and (not finite(leverage) or leverage < 1):
            raise HedgeInputUnavailable("INVALID_LEVERAGE")
        if funding_rate_8h is not None and (not finite(funding_rate_8h) or abs(funding_rate_8h) > 1):
            raise HedgeInputUnavailable("INVALID_FUNDING_RATE")
        if btc_price is None:
            return CryptoOverlayResult(
                target_hedge_notional=float(target), btc_price=None, btc_short_qty=None,
                effective_hedge_notional=None, est_margin_required=None, funding_cost_daily_pct=None,
                narrative="缺少 BTC 報價，無法將避險目標換算成數量。", status="DATA_UNAVAILABLE",
                reason="BTC_PRICE_UNAVAILABLE",
            )
        price = cls._money(btc_price, "INVALID_BTC_PRICE", positive=True)
        quantity = (target / price).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)
        covered = (quantity * price).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        margin = (None if leverage is None else
                  float((covered / Decimal(str(leverage))).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)))
        daily = None if funding_rate_8h is None else round(float(funding_rate_8h) * 3 * 100., 8)
        return CryptoOverlayResult(
            target_hedge_notional=float(target), btc_price=float(price), btc_short_qty=float(quantity),
            effective_hedge_notional=float(covered), est_margin_required=margin,
            funding_cost_daily_pct=daily, leverage=leverage,
            narrative=f"以 BTC 價格 USD {price:,.2f} 試算，做空 {quantity:.4f} BTC 可覆蓋 USD {covered:,.2f}。",
        )

    @classmethod
    def build_hedging_card(
        cls,
        market: str,
        portfolio_capital: float,
        weights: List[float],
        asset_returns_matrix: List[List[float]],
        benchmark_returns: List[float],
        regime_str: str,
        benchmark_closes: Optional[List[float]] = None,
        txf_price: Optional[float] = None,
        btc_price: Optional[float] = None,
        foreign_tx_net_oi: Optional[int] = None,
        pc_ratio: Optional[float] = None,
        funding_rate_8h: Optional[float] = None,
        leverage: Optional[float] = None,
    ) -> MacroHedgingCard:
        """Compare a short-only scenario against the unrounded measured portfolio beta."""
        beta = cls.calculate_portfolio_beta(weights, asset_returns_matrix, benchmark_returns)
        return cls.scenario_from_beta(
            market, portfolio_capital, beta, regime_str, benchmark_closes=benchmark_closes,
            txf_price=txf_price, btc_price=btc_price, foreign_tx_net_oi=foreign_tx_net_oi, pc_ratio=pc_ratio,
            funding_rate_8h=funding_rate_8h, leverage=leverage,
        )

    @classmethod
    def scenario_from_beta(
        cls, market: str, portfolio_capital: float, beta: float, regime_str: str, *,
        benchmark_closes=None, txf_price=None, btc_price=None, foreign_tx_net_oi=None, pc_ratio=None,
        funding_rate_8h=None, leverage=None,
    ) -> MacroHedgingCard:
        """Use the same contract sizing for fitted and explicitly entered scenarios."""
        if market not in ("TW_STOCK", "CRYPTO"):
            raise HedgeInputUnavailable("UNKNOWN_HEDGE_MARKET")
        if not finite(beta):
            raise HedgeInputUnavailable("INVALID_PORTFOLIO_BETA")
        capital = float(cls._money(portfolio_capital, "INVALID_PORTFOLIO_CAPITAL", positive=True))
        ratio, alerts = cls.compute_dynamic_hedge_ratio(
            regime_str=regime_str, benchmark_closes=benchmark_closes,
            foreign_tx_net_oi=foreign_tx_net_oi, pc_ratio=pc_ratio,
        )
        if beta <= 0:
            ratio = 0.
            alerts.append("組合 Beta 非正，增加空頭會放大負曝險。本情境不建立空頭。")
        target = float(cls._money(capital * max(0., beta) * ratio, "INVALID_HEDGE_TARGET"))
        tw = crypto = None
        if market == "TW_STOCK":
            overlay = tw = cls.size_taifex_overlay(target, txf_price)
        else:
            overlay = crypto = cls.size_crypto_overlay(target, btc_price, funding_rate_8h, leverage)
        covered = overlay.effective_hedge_notional
        after = None if covered is None else beta - covered / capital
        if after is not None and beta > 0 > after:
            alerts.append("整數化後空頭超過原先的多頭曝險，淨 Beta 轉負。")
        if target and covered == 0:
            alerts.append("目標太小，最接近的可交易數量為零，Beta 維持原值。")
        verdict = overlay.narrative
        if after is not None:
            verdict += f"組合 Beta 由 {beta:.4f} 變為 {after:.4f}。"
        return MacroHedgingCard(
            market=market, portfolio_capital=capital, portfolio_gross_beta=beta, market_regime=regime_str,
            recommended_hedge_ratio=ratio, target_hedge_notional=target, post_hedge_net_beta=after,
            is_hedging_active=covered is not None and covered > 0,
            taifex_overlay=tw, crypto_overlay=crypto, macro_alerts=alerts, verdict=verdict,
            status="success" if covered is not None else "DATA_UNAVAILABLE",
            reason=None if covered is not None else overlay.reason,
        )

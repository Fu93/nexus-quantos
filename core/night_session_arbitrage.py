# -*- coding: utf-8 -*-
"""
core/night_session_arbitrage.py
================================================================================
TAIFEX Night Session (15:00~05:00) Cross-Asset Arbitrage Desk.
================================================================================
Models:
1. TSMC ADR (NYSE: TSM) Parity vs TSMC Common Shares (2330.TW).
   Ratio: 1 ADR = 5 Common Shares.
2. TAIEX Sensitivity to TSMC: ~8.35 index points per 1 TWD in 2330.
3. Synthetic Night TX (台指期夜盤) Fair Value & Basis Arbitrage Spread.
4. Systematic Non-TSMC Tech Beta Adjustment (US Nasdaq-100 Futures / EWT).

100% Zero-Emoji Compliance.
"""

import math
from typing import Dict, Any, List, Optional
from dataclasses import dataclass


@dataclass
class NightSessionArbSignal:
    tsmc_close_twd: float
    tsm_adr_usd: float
    fx_usdtwd: float
    structural_premium_pct: float
    implied_tsmc_twd: float
    tsmc_delta_twd: float
    tsmc_index_impact_pts: float
    us_tech_beta_pts: float
    synthetic_tx_fair: float
    market_tx_price: float
    basis_spread_pts: float
    parity_gap_pct: float      # (ADR 隱含價 - 現貨價) / 現貨價
    parity_consistent: bool    # parity_gap_pct 是否落在合理平價帶內
    signal: str                # "BUY_TX_SELL_ADR", "SELL_TX_BUY_ADR", "NEUTRAL",
                               # "INPUT_INCONSISTENT"
    confidence_score: float
    action_note: str


class NightSessionArbitrageEngine:
    """
    Institutional Cross-Asset Night Session Arbitrage Calculator.
    """

    # TSMC TAIEX Index Multiplier (Points per 1 TWD change)
    TSMC_PTS_PER_TWD = 8.35
    TECH_EXPOSURE = 0.65
    TECH_BETA = 0.60
    ADR_CONVERSION_RATIO = 5.0
    DEFAULT_STRUCTURAL_PREMIUM = 0.08  # scenario assumption, not a measured premium

    # 2026-10-04 新增。ADR 隱含價與台股現貨價的合理落差帶。
    #
    # 這個守門的存在理由: compute_arbitrage 的第一步算出 implied_tsmc（ADR 平價），
    # 第二步把 (implied_tsmc - 現貨價) 當成「台積電的預期漲跌」乘上
    # TSMC_PTS_PER_TWD 投射到 TAIEX。**但那個差值不是預期漲跌，而是兩份報價
    # 資料彼此不一致的程度。** 正常狀態下兩者應該幾乎相等，delta ≈ 0，這一項
    # 自然消失；一旦 ADR 與現貨對不上（資料源故障、ADR 換算比例搞錯、時區錯配），
    # 引擎會把這個落差忠實地放大成一個巨大的 TAIEX 衝擊，然後以滿信心輸出
    # 買賣建議。
    #
    # 實測事故（2026-10-04）: ADR $472.78 / FX 31.85 隱含台積電 NT$2,788.53，
    # 而 2330 現貨收盤 NT$2,500 —— **落差 +11.54%**。引擎據此算出 +2,410 點的
    # TAIEX 衝擊、-2,505 點的「價差」，並輸出
    # `BUY_TX_SELL_ADR, confidence=0.95`（滿信心）與
    # 「Buy TX, Short ADR」。那不是套利機會，那是資料品質問題被翻譯成交易建議。
    #
    # 為什麼是 5%
    # ------------------------------------------------------------------
    # 帶寬要從「什麼情況下這兩份報價**不可能**同時正確」推導，而不是從
    # 「今天看到多少」反推。否則就是拿單一樣本去調參數。
    #
    #   - DEFAULT_STRUCTURAL_PREMIUM(8%) 已經把台積電 ADR 的結構性溢價扣掉了，
    #     所以「正常」的意思是 ADR 隱含價 ≈ 現貨價 × 1.08 × 5 / FX，落差應在 0 附近。
    #   - 兩邊都是**收盤價**（ADR 是美股收盤、2330 是台股收盤），不是一邊即時一邊收盤，
    #     所以正常情況不該有時區造成的系統性落差。
    #   - 扣掉結構性溢價之後，台積電 ADR 對現貨的**殘差**折溢價在實務上是百分點以下到
    #     幾個百分點的量級。超過 5% 已經不是折溢價，是三個輸入裡至少一個（ADR 報價、
    #     匯率、現貨收盤）有問題 —— 而且引擎無法判斷是哪一個。
    #
    # 引擎無法判斷哪個輸入錯了，卻能給出 95% 信心的方向性建議，這正是本守門要擋的。
    # 5% 遠高於正常殘差範圍，同時遠低於實測的 11.54%，不是為了卡住這一個數字。
    PARITY_BAND_PCT = 0.05

    def __init__(
        self,
        threshold_pts: float = 35.0,
        slippage_margin_pts: float = 8.0
    ):
        self.threshold_pts = threshold_pts
        self.slippage_margin_pts = slippage_margin_pts

    def _calculate_confidence_score(self, abs_spread: float, net_trigger: float) -> float:
        """
        雙曲正切 (Tanh) S 型平滑信心分數模型 + 尾部結構性異常風險懲罰。
        解決線性 2.0x 門檻即過早飽和至 0.95 的過度自信問題：
        1. 突破門檻時，信心自 0.50 開始平滑上升；
        2. 在合理套利區間 (1.5x ~ 3.5x net_trigger) 逐漸爬升至 0.70 ~ 0.88；
        3. 極端異常價差 (> 6.0x net_trigger) 觸發尾端結構性風險折扣，避免單邊流動性枯竭時誤判為滿信心。
        """
        excess_ratio = max(0.0, (abs_spread - net_trigger) / max(1.0, net_trigger))
        base_conf = 0.50 + 0.40 * math.tanh(excess_ratio / 2.0)
        if excess_ratio > 5.0:
            tail_penalty = max(0.70, 1.0 - (excess_ratio - 5.0) * 0.05)
            base_conf *= tail_penalty
        return round(min(0.95, max(0.50, base_conf)), 2)

    def compute_arbitrage(
        self,
        tsmc_close_twd: float,
        tsm_adr_usd: float,
        market_tx_price: float,
        fx_usdtwd: Optional[float] = None,
        nasdaq100_change_pct: float = 0.0,
        base_tx_ref_price: Optional[float] = None,
        structural_premium: Optional[float] = None
    ) -> NightSessionArbSignal:
        """
        Computes synthetic fair value of night TX futures and arbitrage spread.
        """
        if fx_usdtwd is None:
            from core.macro_data_fetcher import MacroDataFetcher
            fx_usdtwd = MacroDataFetcher.get_live_adr_and_fx().get("usdtwd_rate")
        prem = structural_premium if structural_premium is not None else self.DEFAULT_STRUCTURAL_PREMIUM
        ref_tx = base_tx_ref_price
        if not all(type(v) in (float, int) and 0 < v < 1e12
                   for v in (tsmc_close_twd, tsm_adr_usd, market_tx_price, fx_usdtwd, ref_tx)):
            raise ValueError("INVALID_NIGHT_QUOTE")
        if (type(prem) not in (float, int) or not -1 < prem < 1e6
                or type(nasdaq100_change_pct) not in (float, int) or not -100 <= nasdaq100_change_pct < 1e8):
            raise ValueError("INVALID_NIGHT_ASSUMPTION")

        # 1. Calculate Implied TSMC price from ADR
        # TSM_ADR = (5 * P_2330 * (1 + prem)) / FX  =>  P_2330 = (TSM_ADR * FX) / (5 * (1 + prem))
        implied_tsmc = (tsm_adr_usd * fx_usdtwd) / (self.ADR_CONVERSION_RATIO * (1.0 + prem))
        tsmc_delta = implied_tsmc - tsmc_close_twd

        # 2. Index impact from TSMC move
        tsmc_impact_pts = tsmc_delta * self.TSMC_PTS_PER_TWD

        # 3. Non-TSMC Tech Beta spillover (65% of TAIEX correlated with US Tech at beta ~0.6)
        us_beta_pts = (nasdaq100_change_pct / 100.0) * ref_tx * self.TECH_EXPOSURE * self.TECH_BETA

        # 4. Synthetic Night TX Fair Value
        synthetic_tx = round(ref_tx + tsmc_impact_pts + us_beta_pts, 1)

        # 5. Basis Spread = Market Price - Fair Value
        spread = round(market_tx_price - synthetic_tx, 1)
        net_trigger = self.threshold_pts + self.slippage_margin_pts

        # 平價一致性守門（2026-10-04）：見 PARITY_BAND_PCT 的說明。
        # 落差超標時 basis_spread_pts 仍然輸出（它是診斷值），
        # 但不得給出方向性交易訊號 —— 方向是從一個壞掉的輸入推導出來的。
        parity_gap = (implied_tsmc - tsmc_close_twd) / tsmc_close_twd if tsmc_close_twd else 0.0
        parity_ok = abs(parity_gap) <= self.PARITY_BAND_PCT

        if not parity_ok:
            signal = "INPUT_INCONSISTENT"
            conf = 0.0
            note = (f"ADR 平價與現貨價落差 {parity_gap:+.1%} 超出合理帶 "
                    f"+/-{self.PARITY_BAND_PCT:.0%}（ADR ${tsm_adr_usd} / FX {fx_usdtwd} "
                    f"隱含 NT${implied_tsmc:,.0f} vs 現貨 NT${tsmc_close_twd:,.0f}）。"
                    f"價差 {spread:+.1f} 點在此前提下不可解讀為套利機會，"
                    f"疑似報價源故障或 ADR 換算比例錯誤 —— 請先核對資料，勿據此交易。")
        elif spread > net_trigger:
            signal = "SELL_TX_BUY_ADR"
            conf = self._calculate_confidence_score(abs(spread), net_trigger)
            note = f"TX Night overvalued by {spread:+.1f} pts relative to ADR parity. Scenario difference before execution costs."
        elif spread < -net_trigger:
            signal = "BUY_TX_SELL_ADR"
            conf = self._calculate_confidence_score(abs(spread), net_trigger)
            note = f"TX Night undervalued by {spread:+.1f} pts relative to ADR parity. Scenario difference before execution costs."
        else:
            signal = "NEUTRAL"
            conf = 0.50
            note = f"Spread {spread:+.1f} pts within the scenario threshold (+/-{net_trigger} pts)."

        return NightSessionArbSignal(
            tsmc_close_twd=round(tsmc_close_twd, 2),
            tsm_adr_usd=round(tsm_adr_usd, 2),
            fx_usdtwd=round(fx_usdtwd, 6),
            structural_premium_pct=round(prem * 100.0, 6),
            implied_tsmc_twd=round(implied_tsmc, 2),
            tsmc_delta_twd=round(tsmc_delta, 2),
            tsmc_index_impact_pts=round(tsmc_impact_pts, 1),
            us_tech_beta_pts=round(us_beta_pts, 1),
            synthetic_tx_fair=synthetic_tx,
            market_tx_price=round(market_tx_price, 1),
            basis_spread_pts=spread,
            parity_gap_pct=round(parity_gap * 100.0, 2),
            parity_consistent=parity_ok,
            signal=signal,
            confidence_score=conf,
            action_note=note
        )

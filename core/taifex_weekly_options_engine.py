# -*- coding: utf-8 -*-
r"""
core/taifex_weekly_options_engine.py
TAIFEX Weekly Options (W-TXO) Settlement SOQ, Max Pain & Pin Risk Engine
========================================================================================
嚴格依據臺灣期貨交易所 (TAIFEX) 官方業務規則與衍生品微觀結構：
1. 特別結算價 (Special Quotation, SOQ):
   - 採樣時間：週三到期日 13:00 至 13:30。
   - 採樣點數：13:00~13:25 每 5 秒揭示一筆 (300 點) + 13:30 收盤指數 (第 301 點)。
   - 整數化法規：簡單算術平均四捨五入至整數 (小數點 0 位，.5 強制向上進位)。
2. 動態最大痛點 (Dynamic Max Pain Model):
   - 莊家未平倉損失函數: TotalLoss(K) = 50 * [ \sum Call_OI*(S-K)+ + \sum Put_OI*(K-S)+ ]
   - 求解莊家賠付最小之最痛履約價 K*。
3. 週三尾盤 Pin Risk (釘盤引力) 與 Gamma Squeeze 對沖動力學:
   - 到期時刻 tau -> 0，價平期權 Gamma -> 無窮大。
   - 造市商 Long Gamma 避險形成向心負反饋阻尼 (Pinning Effect)。
   - Short Gamma 破位引發正反饋加速 (Gamma Squeeze 軋空/軋跌)。
4. Put/Call Ratio (PCR) 雙維度偏度反轉 Alpha:
   - 未平倉口數比 vs 契約金額比，歷史中位數約 105%~115% (<80% 恐慌買點, >140% 過熱高點)。
"""

import math
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass
import numpy as np


@dataclass
class TXOContractOI:
    strike: float
    call_oi: int
    put_oi: int
    call_settle_px: float = 0.0
    put_settle_px: float = 0.0


class TAIFEXSOQSimulator:
    """
    TAIFEX 選擇權週三 13:00~13:30 特別結算價 (SOQ) 追蹤與預測器
    """
    TOTAL_POINTS: int = 301

    def __init__(self):
        self.sampled_points: List[float] = []

    def push_tick(self, index_value: float) -> None:
        """注入盤中 5 秒加權指數或最終收盤指數"""
        if len(self.sampled_points) >= self.TOTAL_POINTS:
            raise ValueError(f"已達法定最大採樣點數 {self.TOTAL_POINTS}，不可重複注入")
        self.sampled_points.append(float(index_value))

    @property
    def current_count(self) -> int:
        return len(self.sampled_points)

    @staticmethod
    def _round_half_up(val: float) -> int:
        """法定規則：.5 向上取整"""
        return int(math.floor(float(val) + 0.5))

    def predict_soq(self, current_spot: float, annualized_vol: float = 0.16) -> Dict[str, Any]:
        """
        在鞅假設下預測最終結算價與殘餘方差收斂
        """
        t = self.current_count
        remaining_t = self.TOTAL_POINTS - t
        if t == 0:
            return {
                "sampled_count": 0,
                "remaining_count": remaining_t,
                "running_mean": current_spot,
                "expected_soq_integer": self._round_half_up(current_spot),
                "predicted_final_soq": self._round_half_up(current_spot),
                "variance_decay_pct": 0.0,
                "soq_std": 0.0
            }

        sum_sampled = sum(self.sampled_points)
        expected_remaining_sum = remaining_t * float(current_spot)
        expected_soq_raw = (sum_sampled + expected_remaining_sum) / self.TOTAL_POINTS

        # 殘餘方差估算 (每 5 秒間隔)
        dt = 5.0 / (252.0 * 5.0 * 3600.0)
        tick_vol = annualized_vol * math.sqrt(dt) * float(current_spot)
        if remaining_t > 0:
            steps = np.arange(1, remaining_t + 1)
            soq_std = float(np.sqrt(np.sum(steps ** 2)) * tick_vol / self.TOTAL_POINTS)
        else:
            soq_std = 0.0

        # 法定四捨五入至整數 (.5 向上進位)
        expected_soq_int = self._round_half_up(expected_soq_raw)
        decay_pct = round((t / self.TOTAL_POINTS) * 100.0, 1)

        return {
            "sampled_count": t,
            "remaining_count": remaining_t,
            "running_mean": round(sum_sampled / t, 2),
            "expected_soq_raw": round(expected_soq_raw, 3),
            "expected_soq_integer": expected_soq_int,
            "predicted_final_soq": expected_soq_int,
            "confidence_95_lower": round(expected_soq_raw - 1.96 * soq_std, 2),
            "confidence_95_upper": round(expected_soq_raw + 1.96 * soq_std, 2),
            "soq_std": round(soq_std, 2),
            "variance_decay_pct": decay_pct
        }

    def finalize_soq(self) -> int:
        """第 301 筆注入後，計算最終法定 SOQ"""
        if len(self.sampled_points) != self.TOTAL_POINTS:
            raise RuntimeError(f"採樣不足！當前僅有 {len(self.sampled_points)} 筆，需滿 301 筆")
        raw_mean = sum(self.sampled_points) / self.TOTAL_POINTS
        return self._round_half_up(raw_mean)


class DynamicMaxPainSolver:
    """
    台指選擇權 (TXO) 動態最大痛點計算引擎
    """
    TXO_MULTIPLIER: int = 50  # 每點新臺幣 50 元

    def __init__(self, contracts: List[TXOContractOI]):
        self.contracts = sorted(contracts, key=lambda x: x.strike)
        self.strikes = np.array([c.strike for c in self.contracts], dtype=np.float64)
        self.call_ois = np.array([c.call_oi for c in self.contracts], dtype=np.float64)
        self.put_ois = np.array([c.put_oi for c in self.contracts], dtype=np.float64)

    def total_loss_at_price(self, spot: float) -> float:
        r"""
        給定現貨指數 spot，計算全市場莊家總賠付 (NTD):
        Loss = 50 * [ \sum Call_OI * (S - K)+ + \sum Put_OI * (K - S)+ ]
        """
        call_intrinsic = np.maximum(0.0, spot - self.strikes)
        put_intrinsic = np.maximum(0.0, self.strikes - spot)
        call_loss = np.sum(self.call_ois * call_intrinsic) * self.TXO_MULTIPLIER
        put_loss = np.sum(self.put_ois * put_intrinsic) * self.TXO_MULTIPLIER
        return float(call_loss + put_loss)

    def find_max_pain_strike(self) -> Dict[str, Any]:
        """
        求解全域最大痛點履約價 K*
        """
        if len(self.strikes) == 0:
            return {"max_pain_strike": 0.0, "min_dealer_loss_ntd": 0.0, "loss_curve": []}

        loss_curve = []
        for k in self.strikes:
            l = self.total_loss_at_price(k)
            loss_curve.append({"strike": float(k), "total_loss_ntd": float(l)})

        losses = [x["total_loss_ntd"] for x in loss_curve]
        min_idx = int(np.argmin(losses))
        max_pain_k = float(self.strikes[min_idx])
        min_loss = float(losses[min_idx])

        total_call_oi = int(np.sum(self.call_ois))
        total_put_oi = int(np.sum(self.put_ois))
        pcr_oi = float(total_put_oi / max(1, total_call_oi))

        return {
            "max_pain_strike": max_pain_k,
            "min_dealer_loss_ntd": round(min_loss, 0),
            "minimum_loss_ntd": round(min_loss, 0),
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "pcr_oi": round(pcr_oi, 4),
            "loss_curve": loss_curve
        }

    @classmethod
    def calculate_max_pain(cls, contracts: List[TXOContractOI]) -> Dict[str, Any]:
        """捷徑輔助方法：直接傳入合約列表求解最大痛點"""
        solver = cls(contracts)
        return solver.find_max_pain_strike()


class PinRiskAndGammaGravity:
    """
    週三到期日造市商 Gamma 與 Pin Risk 釘盤引力模型
    """

    @staticmethod
    def calculate_atm_gamma(
        spot: float,
        strike: float,
        tau_years: float,
        volatility: float = 0.16,
        rate: float = 0.015
    ) -> float:
        """
        Black-Scholes 期權 Gamma:
        Gamma = exp(-r*tau) * phi(d1) / (S * vol * sqrt(tau))
        """
        if tau_years <= 1e-6:
            return 0.0 if abs(spot - strike) > 1e-3 else 999.0
        d1 = (math.log(spot / strike) + (rate + 0.5 * volatility ** 2) * tau_years) / (volatility * math.sqrt(tau_years))
        phi = (1.0 / math.sqrt(2.0 * math.pi)) * math.exp(-0.5 * d1 * d1)
        gamma = phi / (spot * volatility * math.sqrt(tau_years))
        return float(gamma)

    @classmethod
    def evaluate_pinning_force(
        cls,
        spot: float,
        pin_strike: float,
        tau_years: float,
        dealer_gamma_sign: int,  # +1: Long Gamma (釘盤), -1: Short Gamma (軋空)
        open_contracts: int,
        price_shock: float,
        volatility: float = 0.16
    ) -> Dict[str, Any]:
        """
        計算造市商在現貨位移 price_shock 時，在台指期貨（TX）所需的對沖手數:
        TX_Hedge = - (Gamma * dS * Contracts * 50) / 200 = - (Gamma * dS * Contracts) / 4
        """
        gamma = cls.calculate_atm_gamma(spot, pin_strike, tau_years, volatility)
        delta_change = float(dealer_gamma_sign) * gamma * float(price_shock) * float(open_contracts)
        # 1 口大台 = 4 口選擇權 Delta (200 / 50 = 4)
        tx_hedge_contracts = - delta_change / 4.0

        is_pinning = (tx_hedge_contracts * price_shock < 0)
        return {
            "spot_price": spot,
            "pin_strike": pin_strike,
            "atm_gamma": round(gamma, 6),
            "price_shock_points": price_shock,
            "tx_hedge_contracts": round(tx_hedge_contracts, 2),
            "mechanism": "PINNING_ATTRACTION" if is_pinning else "GAMMA_SQUEEZE_EXPLOSION",
            "market_guidance": (
                f"造市商 Long Gamma 高拋低吸，在現貨上漲時產生 {abs(tx_hedge_contracts):.1f} 口大台賣盤阻尼，強烈將指數鎖死於 {pin_strike} 點！"
                if is_pinning else
                f"造市商 Short Gamma 正反饋，空頭 Delta 爆發被迫追高買進 {tx_hedge_contracts:.1f} 口大台，引發結算日暴拉軋空行情！"
            )
        }


class PutCallRatioAnalyzer:
    """
    全市場 Put/Call Ratio (PCR) 雙維度與散戶未平倉反向指標
    """

    @staticmethod
    def evaluate_pcr_regime(
        put_oi_total: float,
        call_oi_total: float,
        put_notional_value: Optional[float] = None,
        call_notional_value: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        計算未平倉口數比與金額比，判定市場反向情緒極值
        """
        pcr_volume = float(put_oi_total) / max(1.0, float(call_oi_total))
        pcr_val = (float(put_notional_value) / max(1.0, float(call_notional_value))) if (put_notional_value and call_notional_value) else pcr_volume

        # 偏度狀態判定 (台股常態中位數 105%~115%)
        if pcr_volume < 0.80:
            regime = "EXTREME_FEAR_PANIC_BUY"
            signal = 1  # 反向多頭買點
            comment = f"PCR 僅 {pcr_volume*100:.1f}% (低於 80% 極限)，市場散戶充斥恐慌空單，主力融券軋空動能積累，強烈反向做多信號！"
        elif pcr_volume > 1.40:
            regime = "EXTREME_GREED_TOPPING_RISK"
            signal = -1  # 反向避險空點
            comment = f"PCR 高達 {pcr_volume*100:.1f}% (突破 140% 過熱)，莊家賣 Put 收租極度擁擠，隱含波動度受壓，微小利空即誘發多殺多踩踏！"
        else:
            regime = "NORMAL_BALANCED"
            signal = 0
            comment = f"PCR 為 {pcr_volume*100:.1f}%，處於 80%~140% 常態健康區間"

        return {
            "pcr_volume": round(pcr_volume, 4),
            "pcr_volume_pct": round(pcr_volume * 100.0, 1),
            "pcr_value": round(pcr_val, 4),
            "regime": regime,
            "contrarian_signal": signal,
            "comment": comment
        }

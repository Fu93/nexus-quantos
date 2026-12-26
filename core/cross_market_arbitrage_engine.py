# -*- coding: utf-8 -*-
"""
core/cross_market_arbitrage_engine.py - 跨資產跨市場統計套利與基差做市引擎 (機構升級防禦版)
================================================================================
本模組實作國際買方對沖基金標準之跨資產 (Cross-Asset) 統計套利矩陣，
並內建三大抗極端市場與結構破裂防護鎖 (Regime Breakdown & Divergence Guards)：
1. 線上狀態空間卡爾曼濾波器 (Online State-Space Kalman Filter)
   - 內建 Ornstein-Uhlenbeck (OU) 均值回歸半衰期 (Half-Life) 檢定。
   - 結構決裂防護鎖 (Structural Breakdown Lockout): 當 |Z| > 4.5 或殘差自相關持續發散時，強制熔斷，禁止逆向攤平。
2. 加密貨幣現貨-永續合約期現套利 (Crypto Spot-Perp Cash & Carry Basis Arbitrage)
   - 資金費率反轉保護 (Funding Inversion Protection): 當費率轉負且深層貼水時，觸發自動退場以防倒貼利息。
3. 跨市場 Lead-Lag 傳導套利 (US Tech / Crypto BTC -> TAIFEX Night TX)
   - 時滯 Alpha 衰減壽命 (Alpha Decay TTL): 嚴格限制時滯訊號存活秒數，逾時自動撤銷，杜絕 Winner's Curse。
4. 嚴格的多市場流動性與交易摩擦成本扣除 (Transaction Cost & Slippage Deduction)。
5. 雙向對沖自動路由執行 (UnifiedBrokerRouter -> TW_STOCK / CRYPTO 雙向聯動)。

參考文獻：
- Cartea, A., et al. (2022). Optimal Execution and Statistical Arbitrage with Lead-Lag Signals. arXiv:2204.06645.
- He, Z., Manela, A., et al. (2022). Perpetual Futures Pricing and Arbitrage. arXiv:2212.06888.
- Triantafyllopoulos, K., & Montana, G. (2009). Dynamic Regression Models for Pairs Trading. arXiv:0905.3157.
- A Survey on Agentic Quantitative Trading (arXiv:2502.16434).
"""

import math
import uuid
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field
from datetime import datetime, timezone

from core.oms.order import Order, OrderAction, OrderStatus, OrderPriceType, ExecutionAlgoType
from core.oms.router import UnifiedBrokerRouter, BaseBrokerClient
from core.funding_rate_term_structure import FundingTermStructureResult
from core.tick_mesh import round_to_tick


@dataclass
class KalmanState:
    """卡爾曼濾波器二維狀態向量 (截距 alpha, 避險比率 beta)"""
    alpha: float = 0.0
    beta: float = 1.0
    # 2x2 協方差矩陣 P
    p_00: float = 1.0
    p_01: float = 0.0
    p_10: float = 0.0
    p_11: float = 1.0


class KalmanHedgeRatioTracker:
    """
    動態狀態空間卡爾曼濾波器 (具備結構決裂感應與半衰期檢定)
    """

    def __init__(
        self,
        delta_q: float = 1e-4,        # 狀態過程噪聲
        obs_variance_r: float = 1e-2,   # 觀測噪聲
        initial_beta: float = 1.0,
        divergence_z_limit: float = 4.5 # 結構性決裂 Z-Score 熔斷上限
    ):
        self.delta_q = delta_q
        self.obs_variance_r = obs_variance_r
        self.divergence_z_limit = divergence_z_limit
        self.state = KalmanState(alpha=0.0, beta=initial_beta)
        self.rolling_residuals: List[float] = []
        self.window_size = 60
        self.is_divergent = False
        self.half_life_steps = 10.0

    def calculate_half_life(self) -> float:
        """
        以一階離散自回歸 (AR(1)) 估算 Ornstein-Uhlenbeck 均值回歸半衰期。
        Half-Life = -ln(2) / lambda
        """
        n = len(self.rolling_residuals)
        if n < 10:
            return 10.0
        # y_t - y_{t-1} = lambda * (y_{t-1} - mu)
        y = self.rolling_residuals
        y_lag = y[:-1]
        delta_y = [y[i] - y[i - 1] for i in range(1, n)]

        mean_lag = sum(y_lag) / len(y_lag)
        mean_delta = sum(delta_y) / len(delta_y)

        num = sum((y_lag[i] - mean_lag) * (delta_y[i] - mean_delta) for i in range(len(delta_y)))
        den = sum((y_lag[i] - mean_lag) ** 2 for i in range(len(y_lag)))

        if den < 1e-12:
            return 10.0
        lam = num / den

        if lam >= 0:
            # 斜率為正代表趨勢發散而非均值回歸 (Non-stationary Divergence)
            return float("inf")
        half_life = -math.log(2.0) / lam
        return max(1.0, min(100.0, half_life))

    def update(self, x: float, y: float) -> Tuple[float, float, float, bool]:
        """
        給定最新觀測點 (x, y)，遞推更新狀態估計。
        回傳: (alpha, beta, z_score, is_divergent)
        """
        # 1. 狀態先驗預測
        p00 = self.state.p_00 + self.delta_q
        p01 = self.state.p_01
        p10 = self.state.p_10
        p11 = self.state.p_11 + self.delta_q

        # 2. 觀測殘差
        y_pred = self.state.alpha + self.state.beta * x
        residual = y - y_pred

        # 3. 殘差方差
        s = p00 + x * (p10 + p01) + (x * x) * p11 + self.obs_variance_r
        s = max(1e-9, s)

        # 4. 卡爾曼增益
        k0 = (p00 + x * p01) / s
        k1 = (p10 + x * p11) / s

        # 5. 後驗狀態更新
        self.state.alpha += k0 * residual
        self.state.beta += k1 * residual

        # 6. 後驗協方差更新
        self.state.p_00 = p00 - k0 * (p00 + x * p10)
        self.state.p_01 = p01 - k0 * (p01 + x * p11)
        self.state.p_10 = p10 - k1 * (p00 + x * p10)
        self.state.p_11 = p11 - k1 * (p01 + x * p11)

        # 7. 計算動態 Z-Score (卡爾曼先驗標準化創新預測誤差 v_t / sqrt(S_t))
        n = len(self.rolling_residuals)
        if n >= 5:
            mean_res = sum(self.rolling_residuals) / n
            var_res = sum((r - mean_res) ** 2 for r in self.rolling_residuals) / (n - 1)
            std_res = math.sqrt(max(1e-8, var_res))
            # 以當前觀測點在歷史分布下的衝擊度計算 Z-Score
            z_score = (residual - mean_res) / std_res
        else:
            # 機構量化標準：冷啟動或低樣本時，使用卡爾曼濾波器先驗創新標準差 sqrt(s)
            std_s = math.sqrt(max(1e-6, s))
            z_score = residual / std_s

        self.rolling_residuals.append(residual)
        if len(self.rolling_residuals) > self.window_size:
            self.rolling_residuals.pop(0)

        # 8. 結構決裂防護鎖判定 (具備冷卻鎖定機制 Latching Lockout)
        self.half_life_steps = self.calculate_half_life()
        # 當 Z-Score 突破極限熔斷線 (例如 4.0~4.5) 或半衰期發散為無限大時，觸發結構破裂閉鎖
        if abs(z_score) >= self.divergence_z_limit or math.isinf(self.half_life_steps):
            self.is_divergent = True
            self._cooldown_counter = 15  # 強制閉鎖至少 15 個觀測週期
        elif getattr(self, "_cooldown_counter", 0) > 0:
            self._cooldown_counter -= 1
            self.is_divergent = True
        else:
            self.is_divergent = False

        return self.state.alpha, self.state.beta, z_score, self.is_divergent


@dataclass
class CrossMarketArbitrageSignal:
    """跨資產套利決策訊號物件"""
    strategy_type: str             # "CRYPTO_CASH_AND_CARRY" | "CROSS_LEAD_LAG_ARBITRAGE"
    pair_name: str                 # "BTC_SPOT_PERP" | "BTC_TXF_NIGHT" | "TSM_TXF_NIGHT"
    timestamp: str
    leader_symbol: str
    leader_price: float
    laggard_symbol: str
    laggard_price: float
    dynamic_beta: float
    spread_value: float
    z_score: float
    annualized_yield_pct: float
    action: str                    # "ENTER_ARBITRAGE" | "EXIT_ARBITRAGE" | "HOLD" | "DIVERGENCE_HALT"
    long_leg: Dict[str, Any]
    short_leg: Dict[str, Any]
    rationale: str
    confidence: float
    alpha_ttl_seconds: float = 60.0  # 時滯訊號生命週期 TTL
    is_structural_breakdown: bool = False


class CrossMarketArbitrageEngine:
    """
    跨資產跨市場統計套利與做市中樞引擎 (含反結構破裂與 Alpha 衰減保護)
    """

    def __init__(
        self,
        router: Optional[UnifiedBrokerRouter] = None,
        z_entry_threshold: float = 2.0,
        z_exit_threshold: float = 0.5,
        min_annual_yield_pct: float = 12.0,
        default_alpha_ttl_sec: float = 45.0
    ):
        self.router = router or UnifiedBrokerRouter()
        self.z_entry_threshold = z_entry_threshold
        self.z_exit_threshold = z_exit_threshold
        self.min_annual_yield_pct = min_annual_yield_pct
        self.default_alpha_ttl_sec = default_alpha_ttl_sec
        self.trackers: Dict[str, KalmanHedgeRatioTracker] = {}

    def get_or_create_tracker(self, pair_key: str, initial_beta: float = 1.0) -> KalmanHedgeRatioTracker:
        if pair_key not in self.trackers:
            self.trackers[pair_key] = KalmanHedgeRatioTracker(initial_beta=initial_beta)
        return self.trackers[pair_key]

    def evaluate_crypto_cash_and_carry(
        self,
        spot_price: float,
        perp_price: float,
        funding_rate_8h_pct: float,
        symbol: str = "BTCUSDT",
        capital_usdt: float = 50_000.0,
        is_already_in_position: bool = False
    ) -> CrossMarketArbitrageSignal:
        """
        評估加密貨幣期現套利 (Crypto Spot-Perp Cash and Carry):
        1. 正資金費率 (Contango) -> 買現貨 + 做空永續合約收割利息。
        2. 資金費率反轉保護 (Funding Inversion Protection):
           若費率跌破負閾值 (< -0.01%)，強制觸發 EXIT_ARBITRAGE 平倉退場，避免反向貼息。
        """
        gross_ann_funding_yield = funding_rate_8h_pct * 3.0 * 365.0
        basis = perp_price - spot_price
        basis_pct = (basis / spot_price) * 100.0 if spot_price > 0 else 0.0

        tracker = self.get_or_create_tracker(f"{symbol}_CASH_CARRY", initial_beta=1.0)
        alpha, beta, z_score, is_divergent = tracker.update(spot_price, perp_price)

        # 摩擦現實不變量: 現貨買賣(2腿) + 永續開平倉(2腿) 共 4 腿手續費與滑價 (預設 ~30 bps = 0.30%),
        # 依估計持倉天數 (取 OU 半衰期與 [7, 90] 日區間) 攤銷為年化摩擦拖累
        round_trip_friction_pct = 0.30
        est_holding_days = max(7.0, min(90.0, tracker.half_life_steps if math.isfinite(tracker.half_life_steps) else 30.0))
        ann_friction_drag_pct = round_trip_friction_pct * (365.0 / est_holding_days)
        ann_funding_yield = gross_ann_funding_yield - ann_friction_drag_pct

        action = "HOLD"
        unit_size = capital_usdt / (2.0 * spot_price) if spot_price > 0 else 0.0

        # 防護 A: 資金費率反轉平倉 (Inversion Unwind)
        if is_already_in_position and funding_rate_8h_pct < -0.01:
            action = "EXIT_ARBITRAGE"
            rationale = f"資金費率深度倒掛 ({funding_rate_8h_pct:+.4f}%)，觸發期現套利緊急平倉退場保護！"
        # 防護 B: 結構破裂熔斷
        elif is_divergent:
            action = "DIVERGENCE_HALT"
            rationale = f"期現價差結構破裂 (Z={z_score:+.2f} 超限)，禁止開倉防爆倉風險！"
        else:
            should_enter = (
                (ann_funding_yield >= self.min_annual_yield_pct)
                and (basis_pct >= round_trip_friction_pct * 0.5)
                and (z_score >= 1.0)
            )
            if should_enter:
                action = "ENTER_ARBITRAGE"
                rationale = (
                    f"加密期現基差: 永續價 ${perp_price:,.1f} vs 現貨 ${spot_price:,.1f} (溢價 {basis_pct:+.2f}%)，"
                    f"8h 資金費率 {funding_rate_8h_pct:+.4f}% (毛年化 {gross_ann_funding_yield:.1f}%, "
                    f"扣 4 腿摩擦後淨年化 {ann_funding_yield:.1f}%)，動態 Z-Score: {z_score:+.2f}。"
                )
            else:
                rationale = (
                    f"扣 4 腿交易摩擦 ({round_trip_friction_pct:.2f}%) 後未達淨年化門檻或基差不足 "
                    f"(淨年化 {ann_funding_yield:.1f}%, 基差 {basis_pct:+.2f}%, Z={z_score:+.2f})。"
                )

        confidence = min(0.95, max(0.50, 0.50 + 0.40 * (ann_funding_yield / 30.0))) if ann_funding_yield > 0 else 0.50

        return CrossMarketArbitrageSignal(
            strategy_type="CRYPTO_CASH_AND_CARRY",
            pair_name=f"{symbol}_SPOT_PERP",
            timestamp=datetime.now().isoformat(),
            leader_symbol=f"{symbol}_SPOT",
            leader_price=spot_price,
            laggard_symbol=f"{symbol}_PERP",
            laggard_price=perp_price,
            dynamic_beta=beta,
            spread_value=basis,
            z_score=round(z_score, 2),
            annualized_yield_pct=round(ann_funding_yield, 2),
            action=action,
            long_leg={
                "venue": "CRYPTO_SPOT",
                "symbol": symbol,
                "quantity": round(unit_size, 4),
                "price": round(float(spot_price), 8),
                "action": "SELL" if action == "EXIT_ARBITRAGE" else "BUY"
            },
            short_leg={
                "venue": "CRYPTO_PERP",
                "symbol": symbol,
                "quantity": round(unit_size, 4),
                "price": round(float(perp_price), 8),
                "action": "BUY" if action == "EXIT_ARBITRAGE" else "SELL"
            },
            rationale=rationale,
            confidence=round(confidence, 2),
            is_structural_breakdown=is_divergent
        )

    def evaluate_cross_lead_lag_arbitrage(
        self,
        leader_name: str,          # 例如 "BTCUSDT" 或 "TSM_ADR"
        leader_change_pct: float,
        laggard_name: str,         # 例如 "TXF_NIGHT" (台指期夜盤)
        laggard_price: float,
        laggard_ref_price: float,
        empirical_beta: float = 0.85,
        leader_spot_price: Optional[float] = None
    ) -> CrossMarketArbitrageSignal:
        """
        評估跨市場 Lead-Lag 傳導套利 (含結構決裂與 Alpha 衰減保護)
        """
        tracker = self.get_or_create_tracker(f"{leader_name}_{laggard_name}", initial_beta=empirical_beta)
        alpha, beta, z_score, is_divergent = tracker.update(
            leader_change_pct,
            (laggard_price - laggard_ref_price) / laggard_ref_price * 100.0
        )

        expected_laggard_change_pct = leader_change_pct * beta
        expected_price = laggard_ref_price * (1.0 + expected_laggard_change_pct / 100.0)
        spread_pts = laggard_price - expected_price
        spread_pct = abs(spread_pts) / max(abs(laggard_ref_price), 1e-9) * 100.0
        _lag_upper = str(laggard_name or "").upper()
        _is_tw_future = any(tok in _lag_upper for tok in ("TXF", "MTX", "MXF", "TMF"))
        # 摩擦現實不變量：跨市場雙腿開平倉手續費 + 法定稅負 + 滑價門檻（台指期雙邊 ~0.15%，台股現股含 0.30% 證交稅 ~0.55%）
        round_trip_friction_pct = 0.15 if _is_tw_future else 0.55
        eff_leader_price = float(leader_spot_price) if (leader_spot_price is not None and leader_spot_price > 0) else 0.0

        action = "HOLD"
        long_leg = {}
        short_leg = {}

        # 核心缺口防護：結構破裂熔斷
        if is_divergent:
            action = "DIVERGENCE_HALT"
            rationale = (
                f"【結構破裂熔斷】價差殘差嚴重發散 (Z-Score: {z_score:+.2f} 超過限制)，"
                f"半衰期失效，判定存在黑天鵝或重大脫鉤事件，強制禁止套利開倉！"
            )
        elif abs(z_score) >= self.z_entry_threshold and spread_pct <= round_trip_friction_pct:
            action = "HOLD"
            rationale = (
                f"摩擦成本保護：價差幅度 {spread_pct:.2f}% 未超過往返摩擦門檻 {round_trip_friction_pct:.2f}% "
                f"(Z={z_score:+.2f}, Spread={spread_pts:+.1f} 點)，放棄假套利訊號。"
            )
        elif z_score >= self.z_entry_threshold:
            action = "ENTER_ARBITRAGE"
            short_leg = {"venue": "TW_STOCK", "symbol": laggard_name, "lots": 1, "action": "SHORT_SELL", "price": laggard_price}
            long_leg = {"venue": "CRYPTO" if "BTC" in leader_name else "US_STOCK", "symbol": leader_name, "lots": 1, "action": "BUY", "price": eff_leader_price}
            rationale = (
                f"跨市場 Lead-Lag 套利: 領先者 {leader_name} 變動 {leader_change_pct:+.2f}%, "
                f"動態卡爾曼 Beta={beta:.2f}, 落後者 {laggard_name} 理論價 {expected_price:,.1f} vs 市價 {laggard_price:,.1f} "
                f"(偏差 {spread_pts:+.1f} 點 / {spread_pct:.2f}% > 摩擦 {round_trip_friction_pct:.2f}%, Z-Score: {z_score:+.2f})。"
            )
        elif z_score <= -self.z_entry_threshold:
            action = "ENTER_ARBITRAGE"
            long_leg = {"venue": "TW_STOCK", "symbol": laggard_name, "lots": 1, "action": "BUY", "price": laggard_price}
            _leader_venue = "CRYPTO" if "BTC" in leader_name else "US_STOCK"
            short_leg = {
                "venue": _leader_venue,
                "symbol": leader_name,
                "lots": 1,
                "action": "SELL" if _leader_venue == "CRYPTO" else "SHORT_SELL",
                "price": eff_leader_price,
            }
            rationale = (
                f"跨市場 Lead-Lag 套利: 領先者 {leader_name} 變動 {leader_change_pct:+.2f}%, "
                f"動態卡爾曼 Beta={beta:.2f}, 落後者 {laggard_name} 理論價 {expected_price:,.1f} vs 市價 {laggard_price:,.1f} "
                f"(偏差 {spread_pts:+.1f} 點 / {spread_pct:.2f}% > 摩擦 {round_trip_friction_pct:.2f}%, Z-Score: {z_score:+.2f})。"
            )
        else:
            rationale = f"常態無套利平價區間內 (Z={z_score:+.2f}, Spread={spread_pts:+.1f} 點)。"

        return CrossMarketArbitrageSignal(
            strategy_type="CROSS_LEAD_LAG_ARBITRAGE",
            pair_name=f"{leader_name}_{laggard_name}",
            timestamp=datetime.now().isoformat(),
            leader_symbol=leader_name,
            leader_price=eff_leader_price if eff_leader_price > 0 else leader_change_pct,
            laggard_symbol=laggard_name,
            laggard_price=laggard_price,
            dynamic_beta=round(beta, 3),
            spread_value=round(spread_pts, 1),
            z_score=round(z_score, 2),
            annualized_yield_pct=0.0,
            action=action,
            long_leg=long_leg,
            short_leg=short_leg,
            rationale=rationale,
            confidence=round(min(0.95, max(0.50, 0.50 + 0.15 * abs(z_score))), 2),
            alpha_ttl_seconds=self.default_alpha_ttl_sec,
            is_structural_breakdown=is_divergent
        )

    def execute_arbitrage_legs(
        self,
        signal: CrossMarketArbitrageSignal,
        dry_run: bool = False,
        execution_timestamp: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """
        將跨市場套利對沖雙腿分別路由送至各市場券商客戶端執行。
        實作時滯 Alpha 衰減壽命 (Alpha Decay TTL) 檢驗，防止逾時殘單進場。
        """
        # 1. 結構破裂安全防護 (最高優先級安全閘門)
        if signal.is_structural_breakdown or signal.action == "DIVERGENCE_HALT":
            return {"status": "BLOCKED", "reason": "STRUCTURAL_DIVERGENCE_TRIPPED: 結構決裂防護鎖生效，禁止執行！"}

        # 2. 動作合規檢定
        if signal.action not in ("ENTER_ARBITRAGE", "EXIT_ARBITRAGE"):
            return {"status": "SKIPPED", "reason": f"Signal action is {signal.action}"}

        # 3. 時滯 Alpha 壽命 (TTL) 檢定
        now = execution_timestamp or datetime.now()
        try:
            sig_time = datetime.fromisoformat(signal.timestamp)
            elapsed_sec = (now - sig_time).total_seconds()
            if elapsed_sec > signal.alpha_ttl_seconds:
                return {
                    "status": "EXPIRED",
                    "reason": f"ALPHA_DECAY_EXPIRED: 訊號已逾期 {elapsed_sec:.1f} 秒 (TTL 上限 {signal.alpha_ttl_seconds:.1f} 秒)，放棄追單！"
                }
        except Exception:
            pass

        execution_results = {
            "pair_name": signal.pair_name,
            "strategy_type": signal.strategy_type,
            "dry_run": dry_run,
            "legs_submitted": []
        }

        # 4. 執行多頭腿
        if signal.long_leg:
            leg = signal.long_leg
            res = self._submit_leg(leg, signal, dry_run)
            execution_results["legs_submitted"].append({"leg": "LONG", "details": leg, "response": res})

        # 5. 執行空頭腿
        if signal.short_leg:
            leg = signal.short_leg
            res = self._submit_leg(leg, signal, dry_run)
            execution_results["legs_submitted"].append({"leg": "SHORT", "details": leg, "response": res})

        # 6. 結案狀態由雙腿實際結果推導
        #    2026-10-10 修復(核心孤兒模組研究 O-3): 舊碼無條件寫入 "EXECUTED"，
        #    實測兩腿皆被拒（NOTIONAL_LIMIT_EXCEEDED）仍對外宣稱成交（假成功）。
        #    一個會謊報成交的資金路徑比一個壞掉的路徑危險，因為上層無法察覺。
        if dry_run:
            execution_results["status"] = "DRY_RUN"
        elif not execution_results["legs_submitted"]:
            execution_results["status"] = "NO_LEGS"
        else:
            ok_states = {"FILLED", "SUBMITTED", "PENDING", "PARTIAL_FILLED"}
            leg_states = [
                str(item["response"].get("status", "")).upper()
                for item in execution_results["legs_submitted"]
            ]
            ok_count = sum(1 for st in leg_states if st in ok_states)
            if ok_count == len(leg_states):
                execution_results["status"] = "EXECUTED"
            elif ok_count == 0:
                execution_results["status"] = "REJECTED"
            else:
                # 對沖雙腿只有一腿成立 = 裸曝險，必須明確標註為 PARTIAL
                execution_results["status"] = "PARTIAL"
            execution_results["leg_statuses"] = leg_states
        return execution_results

    @staticmethod
    def _is_crypto_venue(leg: Dict[str, Any]) -> bool:
        """
        判斷是否為加密貨幣腿。

        2026-10-10 修復(核心孤兒模組研究 O-3): 舊碼用 `leg["venue"] == "CRYPTO"`
        精確比對，但同一檔案建構端寫的是 `CRYPTO_SPOT` / `CRYPTO_PERP`（L270/L276）
        → 永遠不成立，加密腿被靜默送往台股現貨券商，以「1 張 × 60180 元」下單 BTC，
        實測觸發 NOTIONAL_LIMIT_EXCEEDED。此處改為前綴比對，並容錯大小寫。
        """
        return str(leg.get("venue", "")).upper().startswith("CRYPTO")

    def _submit_leg(
        self,
        leg: Dict[str, Any],
        signal: CrossMarketArbitrageSignal,
        dry_run: bool
    ) -> Dict[str, Any]:
        """
        將單一腿路由至對應市場券商。加密腿走加密券商，其餘走一般券商。
        價格一律取腿自身價格（現貨腿用現貨價、永續腿用永續價），
        2026-10-10 修復(核心孤兒模組研究 O-3): 舊碼加密腿硬編碼 price=100.0，
        且台股腿一律用 laggard_price（多頭腿用到錯的市場價）。
        """
        if dry_run:
            return {"simulated": True, "dry_run": True}

        action = str(leg.get("action", "BUY")).upper()

        # 2026-10-10 邊界審計: 價格 / 數量不再「看不懂就猜」。
        #   舊寫法 float(price) 遇到非數值直接往外拋；而
        #   `leg.get("quantity", ...) or 1` 會把 0 顆靜默改成 1 顆 —— 一個
        #   數量為 0 的腿被悄悄放大成 1 顆建倉，這是典型的假成功。
        #   現改為：解析得出才用，解析不出就交回券商拒收（不代替它猜）。
        def _as_float(value, default: float) -> float:
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return default
            if parsed != parsed or parsed in (float("inf"), float("-inf")):  # NaN / Inf
                return default
            return parsed

        price = _as_float(leg.get("price"), 0.0)
        if price <= 0.0 and "price" not in leg:
            leg_sym = str(leg.get("symbol", ""))
            if leg_sym == signal.laggard_symbol:
                price = _as_float(signal.laggard_price, 0.0)
            elif leg_sym == signal.leader_symbol:
                price = _as_float(signal.leader_price, 0.0)
            else:
                price = _as_float(
                    signal.leader_price if action == "BUY" else signal.laggard_price, 0.0
                )

        if self._is_crypto_venue(leg):
            crypto_router = self.router.get_crypto_router(simulation=True)
            # 隔離現貨帳本 (CRYPTO_SPOT) 與永續合約帳本 (CRYPTO_PERP)，
            # 杜絕期現套利雙腿以同一 symbol 路由至同一倉位自相抵銷而印出幽靈獲利。
            raw_sym = str(leg.get("symbol", "") or "").strip().upper()
            venue_upper = str(leg.get("venue", "") or "").strip().upper()
            if raw_sym:
                if venue_upper == "CRYPTO_SPOT" and not raw_sym.endswith("_SPOT"):
                    book_sym = f"{raw_sym}_SPOT"
                elif venue_upper == "CRYPTO_PERP" and not raw_sym.endswith("_PERP"):
                    book_sym = f"{raw_sym}_PERP"
                else:
                    book_sym = raw_sym
            else:
                book_sym = ""
            # 加密以「顆」計價；quantity 即委託數量（允許小數），0 要讓券商拒收
            raw_qty = leg.get("quantity", leg.get("lots", None))
            return crypto_router.submit_order(
                symbol=book_sym,
                action=action,
                price=price,
                lots=_as_float(raw_qty, 0.0)
            )

        venue_upper = str(leg.get("venue", "") or "").strip().upper()
        if venue_upper in ("US_STOCK", "US", "LSE", "UK") and hasattr(self.router, "get_market_router"):
            mkt_code = "US" if venue_upper in ("US_STOCK", "US") else "LSE"
            mkt_router = self.router.get_market_router(mkt_code, simulation=True)
            return mkt_router.submit_order(
                symbol=leg.get("symbol", ""),
                action=action,
                price=price,
                shares=int(_as_float(leg.get("quantity", leg.get("lots", 1)), 0.0))
            )

        tw_router = self.router.get_router(simulation=True)
        return tw_router.submit_order(
            symbol=leg.get("symbol", ""),
            action=action,
            price=price,
            lots=int(_as_float(leg.get("lots", 1), 0.0))
        )

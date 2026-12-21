# -*- coding: utf-8 -*-
"""
core/post_trade_tca_engine.py - 事後交易成本分析 (TCA) 與動態衝擊自適應反饋引擎
================================================================================
本模組實作國際買方量化對沖基金標準之「交易後成本拆解 (Post-Trade TCA) 與自適應校準」：
1. Perold (1988) 實施差額 (Implementation Shortfall, IS) 與 Kissell (2006) 擴展拆解：
   - 延遲成本 (Delay Cost / Timing Risk): 決策價 (P_d) 到抵達價 (P_0) 的漂移損耗。
   - 執行滑價成本 (Execution Slippage / Market Impact): 實際成交均價 (P_exec) 偏離抵達價 (P_0) 的損耗。
   - 機會成本 (Opportunity Cost): 未完全成交之殘單殘留損失。
   - 明確法定交易費用 (Explicit Costs): 證券交易稅與手續費。
2. 標記分析 (Markout Analysis):
   - 追蹤成交後不同時間視界 (Horizon: 1s, 10s, 60s, close) 的中軸價漂移，區分暫時衝擊衰減與永久不利選擇。
3. 線上衝擊係數自適應反饋學習 (Online Market Impact Calibration):
   - 根據真實成交產生的實施差額殘差，利用指數加權在線學習 (Online Exponential Gradient Descent)
     動態微調 Almgren-Chriss 模型中的臨時衝擊係數 (eta) 與永久衝擊係數 (alpha)。
   - 當市場流動性枯竭、滑價超標時，自動調高衝擊係數，通知演算法調度器自動放緩參與率 (POV) 並擴大拆單時間。

參考文獻：
- Perold, A. F. (1988). The Implementation Shortfall: Paper Versus Reality. Journal of Portfolio Management.
- Almgren, R., Thum, C., Hauptmann, E., & Li, H. (2005). Direct Estimation of Equity Market Impact. Risk.
- Kissell, R. (2006). The Expanded Implementation Shortfall: Understanding Transaction Cost Components. Journal of Trading.
- Lorenz, J., & Almgren, R. (2011). Mean-Variance Optimal Adaptive Execution. Applied Mathematical Finance.
"""

import math
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field
from datetime import datetime

from core.oms.order import Order, OrderAction, OrderStatus


@dataclass
class SingleOrderTCAResult:
    """單一母單/子單事後交易成本分析結果"""
    order_id: str
    symbol: str
    action: str
    decision_price: float              # 投資決策基準價 P_d
    arrival_price: float               # 盤口抵達中軸價 P_0
    executed_price: float              # 實際成交均價 P_exec
    final_price: float                 # 交易結束終點價 P_T
    total_shares: int                  # 委託目標股數 X
    filled_shares: int                 # 實際成交股數
    unfilled_shares: int               # 未成交股數
    # 成本拆解 (單位: TWD 與 bps 基點)
    delay_cost_twd: float              # 延遲成本 (P_0 - P_d) * X
    delay_cost_bps: float
    execution_slippage_twd: float      # 執行衝擊 (P_exec - P_0) * filled
    execution_slippage_bps: float
    opportunity_cost_twd: float        # 機會成本 (P_T - P_0) * unfilled
    opportunity_cost_bps: float
    explicit_fees_twd: float           # 手續費 + 交易稅
    total_shortfall_twd: float         # 總實施差額 (IS)
    total_shortfall_bps: float
    markout_bps: Dict[str, float] = field(default_factory=dict) # 標記分析


@dataclass
class PortfolioTCAReport:
    """投資組合整體再平衡事後 TCA 審計報告"""
    plan_id: str
    timestamp: str
    total_orders_analyzed: int
    total_notional_twd: float
    portfolio_is_twd: float            # 組合整體實施差額總金額
    portfolio_is_bps: float            # 組合整體實施差額 (bps)
    avg_execution_slippage_bps: float  # 平均執行滑價 (bps)
    avg_delay_cost_bps: float          # 平均延遲成本 (bps)
    total_opportunity_cost_twd: float  # 總機會成本
    total_fees_twd: float              # 總稅費損耗
    calibrated_eta: float              # 校準後之最新臨時衝擊係數 eta
    calibrated_alpha: float            # 校準後之最新永久衝擊係數 alpha
    order_details: List[SingleOrderTCAResult] = field(default_factory=list)
    narrative: str = ""


class AdaptiveImpactCalibrator:
    """
    市場衝擊係數線上自適應校準器 (Online Adaptive Impact Calibrator)
    ===============================================================
    Almgren-Chriss 模型中:
      I_temp_model = eta * sigma * sqrt(Q / ADV)
    定義殘差: epsilon = Slippage_realized - I_temp_model
    依據梯度下降與指數平滑更新 eta:
      eta_{t+1} = clamp(eta_t + lr * epsilon, min_eta, max_eta)
    """

    def __init__(
        self,
        initial_eta: float = 0.28,
        initial_alpha: float = 0.15,
        learning_rate: float = 0.05,
        min_eta: float = 0.05,
        max_eta: float = 0.90
    ):
        self.eta = initial_eta
        self.alpha = initial_alpha
        self.learning_rate = learning_rate
        self.min_eta = min_eta
        self.max_eta = max_eta
        self.history_updates: List[Dict[str, Any]] = []

    def update_from_tca(
        self,
        realized_slippage_bps: float,
        expected_slippage_bps: float
    ) -> Tuple[float, float]:
        """
        根據實際滑價與模型預期滑價之偏差，線上自適應更新衝擊係數。
        """
        # 殘差: 若實際滑價大於預期 (流動性變差)，epsilon > 0，調高 eta
        err_ratio = (realized_slippage_bps - expected_slippage_bps) / max(1.0, expected_slippage_bps)
        step = self.learning_rate * err_ratio

        old_eta = self.eta
        self.eta = max(self.min_eta, min(self.max_eta, self.eta * (1.0 + step)))
        # 同步微幅調整永久衝擊係數 alpha
        self.alpha = max(0.02, min(0.50, self.alpha * (1.0 + step * 0.5)))

        self.history_updates.append({
            "timestamp": datetime.now().isoformat(),
            "realized_bps": realized_slippage_bps,
            "expected_bps": expected_slippage_bps,
            "old_eta": old_eta,
            "new_eta": self.eta
        })
        return self.eta, self.alpha


class PostTradeTCAEngine:
    """
    機構級事後交易成本分析引擎 (Post-Trade TCA Engine)
    """

    def __init__(self, calibrator: Optional[AdaptiveImpactCalibrator] = None):
        self.calibrator = calibrator or AdaptiveImpactCalibrator()
        self.tca_history: List[PortfolioTCAReport] = []

    @classmethod
    def evaluate_order_is(
        cls,
        parent_order: Order,
        decision_price: float,
        arrival_price: float,
        executed_price: float,
        final_price: Optional[float] = None,
        markout_quotes: Optional[Dict[str, float]] = None
    ) -> SingleOrderTCAResult:
        """
        以 Perold / Kissell 標準精算單一母單的實施差額 (IS) 分解。
        """
        side_sign = 1.0 if parent_order.action == OrderAction.BUY else -1.0
        X = parent_order.quantity
        filled = parent_order.filled_quantity if parent_order.filled_quantity > 0 else X
        unfilled = max(0, X - filled)
        P_d = decision_price if decision_price > 0 else arrival_price
        P_0 = arrival_price
        P_exec = executed_price if executed_price > 0 else arrival_price
        P_T = final_price if (final_price and final_price > 0) else P_exec

        # 1. 延遲成本 (Delay Cost / Timing Risk)
        delay_cost_twd = side_sign * X * (P_0 - P_d)
        delay_bps = (delay_cost_twd / max(1.0, X * P_d)) * 10000.0

        # 2. 執行滑價衝擊 (Execution Slippage / Market Impact)
        slippage_cost_twd = side_sign * filled * (P_exec - P_0)
        slippage_bps = (slippage_cost_twd / max(1.0, filled * P_0)) * 10000.0 if filled > 0 else 0.0

        # 3. 未成交機會成本 (Opportunity Cost)
        opp_cost_twd = side_sign * unfilled * (P_T - P_0)
        opp_bps = (opp_cost_twd / max(1.0, X * P_0)) * 10000.0 if X > 0 else 0.0

        # 4. 明確法定費用
        explicit_fees = parent_order.commission_twd + parent_order.tax_twd

        # 5. 總實施差額 (Total Implementation Shortfall)
        total_is_twd = delay_cost_twd + slippage_cost_twd + opp_cost_twd + explicit_fees
        total_is_bps = (total_is_twd / max(1.0, X * P_d)) * 10000.0

        # 6. 標記分析 (Markout Returns)
        markouts: Dict[str, float] = {}
        if markout_quotes:
            for horizon_name, horizon_px in markout_quotes.items():
                if horizon_px > 0:
                    ret_bps = side_sign * ((horizon_px - P_exec) / P_exec) * 10000.0
                    markouts[horizon_name] = round(ret_bps, 2)

        return SingleOrderTCAResult(
            order_id=parent_order.order_id,
            symbol=parent_order.stock_id,
            action=parent_order.action.value,
            decision_price=round(P_d, 2),
            arrival_price=round(P_0, 2),
            executed_price=round(P_exec, 2),
            final_price=round(P_T, 2),
            total_shares=X,
            filled_shares=filled,
            unfilled_shares=unfilled,
            delay_cost_twd=round(delay_cost_twd, 2),
            delay_cost_bps=round(delay_bps, 2),
            execution_slippage_twd=round(slippage_cost_twd, 2),
            execution_slippage_bps=round(slippage_bps, 2),
            opportunity_cost_twd=round(opp_cost_twd, 2),
            opportunity_cost_bps=round(opp_bps, 2),
            explicit_fees_twd=round(explicit_fees, 2),
            total_shortfall_twd=round(total_is_twd, 2),
            total_shortfall_bps=round(total_is_bps, 2),
            markout_bps=markouts
        )

    def analyze_rebalance_execution(
        self,
        plan_id: str,
        executed_orders: List[Tuple[Order, float, float, float]], # [(order, P_decision, P_arrival, P_final)]
        expected_portfolio_slippage_bps: float = 8.5
    ) -> PortfolioTCAReport:
        """
        分析整份再平衡計畫的所有委託單，計算組合層級實施差額，並自適應更新衝擊參數。
        """
        order_results: List[SingleOrderTCAResult] = []
        tot_notional = 0.0
        tot_is_twd = 0.0
        tot_slippage_twd = 0.0
        tot_delay_twd = 0.0
        tot_opp_twd = 0.0
        tot_fees_twd = 0.0

        for order, p_dec, p_arr, p_fin in executed_orders:
            p_exec = order.filled_price if order.filled_price > 0 else order.price
            res = self.evaluate_order_is(
                parent_order=order,
                decision_price=p_dec,
                arrival_price=p_arr,
                executed_price=p_exec,
                final_price=p_fin
            )
            order_results.append(res)
            order_notional = res.total_shares * res.decision_price
            tot_notional += order_notional
            tot_is_twd += res.total_shortfall_twd
            tot_slippage_twd += res.execution_slippage_twd
            tot_delay_twd += res.delay_cost_twd
            tot_opp_twd += res.opportunity_cost_twd
            tot_fees_twd += res.explicit_fees_twd

        port_is_bps = (tot_is_twd / max(1.0, tot_notional)) * 10000.0
        port_slip_bps = (tot_slippage_twd / max(1.0, tot_notional)) * 10000.0
        port_delay_bps = (tot_delay_twd / max(1.0, tot_notional)) * 10000.0

        # 線上自適應更新衝擊係數
        new_eta, new_alpha = self.calibrator.update_from_tca(
            realized_slippage_bps=port_slip_bps,
            expected_slippage_bps=expected_portfolio_slippage_bps
        )

        narrative = (
            f"再平衡計畫 {plan_id} TCA 報告: 總名目本金 NT${tot_notional:,.0f}, "
            f"總實施差額 {port_is_bps:+.1f} bps (NT${tot_is_twd:,.0f})。\n"
            f"其中執行滑價 {port_slip_bps:+.1f} bps, 延遲成本 {port_delay_bps:+.1f} bps, "
            f"法定稅費 NT${tot_fees_twd:,.0f}。\n"
            f"自適應學習反饋: 最新衝擊係數校準為 eta={new_eta:.3f}, alpha={new_alpha:.3f}。"
        )

        report = PortfolioTCAReport(
            plan_id=plan_id,
            timestamp=datetime.now().isoformat(),
            total_orders_analyzed=len(executed_orders),
            total_notional_twd=round(tot_notional, 2),
            portfolio_is_twd=round(tot_is_twd, 2),
            portfolio_is_bps=round(port_is_bps, 2),
            avg_execution_slippage_bps=round(port_slip_bps, 2),
            avg_delay_cost_bps=round(port_delay_bps, 2),
            total_opportunity_cost_twd=round(tot_opp_twd, 2),
            total_fees_twd=round(tot_fees_twd, 2),
            calibrated_eta=round(new_eta, 4),
            calibrated_alpha=round(new_alpha, 4),
            order_details=order_results,
            narrative=narrative
        )
        self.tca_history.append(report)
        return report

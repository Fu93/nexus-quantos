# -*- coding: utf-8 -*-
"""
core/alpha_to_execution_pipeline.py - 全自動實盤閉環「神經中樞」
================================================================================
本模組實作國際買方對沖基金標準之「投研-組合優化-風控-演算法執行」一體化閉環：
1. Alpha 觀點萃取與篩選 (InstitutionalFunnelScreener & Pure Alphas)
2. 結構化風險因子分解 (Barra Risk Model & Covariance Matrix Shrinkage)
3. 組合優化與再平衡差額解算 (Institutional Portfolio Optimizer & Black-Litterman)
4. 動態現金約束 (Cash-Feasibility Scheduling) 與母單生成 (Parent Meta-Orders)
5. Almgren-Chriss 最優執行軌跡排程 (Algo EMS Child Order Slicing)
6. 盤前交易風控前置閘門驗證 (Pre-Trade Risk Gate)
7. 跨資產智能訂單路由與成交回報 (UnifiedBrokerRouter & Execution Feedback)

參考論文與工業架構：
- Almgren, R., & Chriss, N. (2000). Optimal execution of portfolio transactions.
- Safe Multi-Asset Optimal Execution under Dynamic Capital Constraints (arXiv:2306.12053).
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple
import logging
import math
import uuid

logger = logging.getLogger(__name__)

from core.oms.order import (
    Order,
    OrderStatus,
    OrderAction,
    OrderPriceType,
    ExecutionAlgoType
)
from core.oms.state_machine import OrderStateMachine
from core.oms.router import UnifiedBrokerRouter, BaseBrokerClient, PaperBrokerClient
from core.oms.risk_gate import PreTradeRiskGate, RiskGateResult
from core.oms.policy import (
    MAX_SINGLE_WEIGHT,
    MAX_SINGLE_POSITION_PCT,
    OMNI_MAX_SINGLE_WEIGHT,
)
from core.oms.algo_executor import AlgoExecutor
from core.portfolio_optimizer import (
    InstitutionalPortfolioOptimizer,
    PortfolioOptimizationResult
)
from core.barra_risk_model import BarraRiskModel
from core.tick_mesh import round_to_tick
from core.post_trade_tca_engine import PostTradeTCAEngine, PortfolioTCAReport


# 2026-10-18: 再平衡計畫的單一權重上限必須留給執行摩擦，否則「剛好 20%」的目標
#   會在子單限價/滑價/手續費上溢到 20.00% 以上，被風控以 POSITION_LIMIT 拒掉最後
#   幾筆切片。這不是風控上限，而是規劃層為成交摩擦預留的緩衝；不改變任何風控參數。
_EXECUTION_HEADROOM_PCT = 0.01


class RebalanceStrategy(Enum):
    """再平衡執行策略"""
    ALMGREN_CHRISS = "ALMGREN_CHRISS"
    TWAP = "TWAP"
    VWAP = "VWAP"
    IMMEDIATE = "IMMEDIATE"


@dataclass
class RebalancePlan:
    """組合再平衡決策計畫書"""
    plan_id: str
    timestamp: str
    target_capital: float
    current_cash: float
    current_positions: Dict[str, int]        # {symbol: current_shares}
    target_weights: Dict[str, float]         # {symbol: target_weight (0.0~1.0)}
    target_shares: Dict[str, int]            # {symbol: target_shares}
    delta_shares: Dict[str, int]             # {symbol: net_trade_shares (正買負賣)}
    prices: Dict[str, float]                 # {symbol: latest_price}
    parent_orders: List[Order] = field(default_factory=list)
    child_orders: List[Order] = field(default_factory=list)
    risk_decisions: Dict[str, RiskGateResult] = field(default_factory=dict)
    summary: str = ""
    diagnostics: List[str] = field(default_factory=list)


class AlphaToExecutionPipeline:
    """
    全自動投研到執行神經中樞 (End-to-End Alpha-to-Execution Pipeline)
    """

    def __init__(
        self,
        router: Optional[Any] = None,
        risk_gate: Optional[PreTradeRiskGate] = None,
        barra_model: Optional[BarraRiskModel] = None,
        tca_engine: Optional[PostTradeTCAEngine] = None,
        default_algo: RebalanceStrategy = RebalanceStrategy.ALMGREN_CHRISS
    ):
        if router is not None:
            self.router = router
        else:
            self.router = UnifiedBrokerRouter.get_router(simulation=True)
        self.risk_gate = risk_gate or PreTradeRiskGate()
        self.barra_model = barra_model or BarraRiskModel()
        self.tca_engine = tca_engine or PostTradeTCAEngine()
        self.default_algo = default_algo
        self.history_plans: List[RebalancePlan] = []

    def generate_rebalance_plan(
        self,
        symbols: List[str],
        historical_returns: List[List[float]],
        current_positions: Dict[str, int],
        current_prices: Dict[str, float],
        total_portfolio_capital: float,
        current_cash: float,
        confidence_scores: Optional[List[float]] = None,
        objective: str = "MAX_SHARPE",
        max_single_weight: float = MAX_SINGLE_WEIGHT,
        execution_algo: Optional[RebalanceStrategy] = None,
        algo_duration_minutes: float = 120.0,
        algo_slices: int = 6,
        risk_aversion: float = 1e-7,
        symbol_metadata: Optional[Dict[str, Dict[str, Any]]] = None
    ) -> RebalancePlan:
        """
        執行完整量化管線：協方差分解 -> 組合優化 -> 資本約束調度 -> 母子單切片。
        """
        plan_id = f"PLAN-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        diagnostics: List[str] = []
        algo_strategy = execution_algo or self.default_algo

        # 1. 組合優化 (Black-Litterman / Markowitz SLSQP)
        n = len(symbols)
        if n == 0:
            return RebalancePlan(
                plan_id=plan_id,
                timestamp=datetime.now().isoformat(),
                target_capital=total_portfolio_capital,
                current_cash=current_cash,
                current_positions=current_positions,
                target_weights={},
                target_shares={},
                delta_shares={},
                prices=current_prices,
                summary="標的池為空，終止再平衡。",
                diagnostics=["Empty universe input"]
            )

        # Fail-Closed: 任何標的缺少有效價格即拒絕出計畫，嚴禁以 100.0 等假價格代入
        bad_px = [s for s in symbols if not (current_prices.get(s) and current_prices[s] > 0)]
        if bad_px:
            raise ValueError(f"DATA_UNAVAILABLE: 標的缺少有效價格 {bad_px}，拒絕產生再平衡計畫")

        optimizer = InstitutionalPortfolioOptimizer(
            symbols=symbols,
            historical_returns=historical_returns,
            confidence_scores=confidence_scores
        )
        opt_res: PortfolioOptimizationResult = optimizer.optimize(
            objective=objective,
            max_single_weight=max_single_weight,
            portfolio_capital=total_portfolio_capital,
            prices=[current_prices[s] for s in symbols]
        )

        target_weights = {s: w for s, w in zip(opt_res.symbols, opt_res.weights)}
        diagnostics.extend(opt_res.diagnostics)

        # 2026-10-18 修復(避險閉環不一致): 舊碼只把 max_single_weight 傳給優化器，
        #   卻無條件信任它回傳的權重。任何忽略該參數的優化器(或外部注入的結果)
        #   都能產生遠超風控上限的母單，送到 PreTradeRiskGate 才被 POSITION_LIMIT
        #   逐筆拒掉 —— 計畫看起來合法，實際半數子單永遠成交不了。
        #   這裡在生成訂單前就用「呼叫端宣告上限」與「單一標的曝險政策上限」中較嚴者
        #   夾擠權重；不重新分配被削掉的權重(保留現金)，也不放寬風控。
        try:
            _declared_cap = float(max_single_weight)
            if not (math.isfinite(_declared_cap) and _declared_cap > 0.0):
                raise ValueError(max_single_weight)
        except (TypeError, ValueError):
            diagnostics.append(
                f"INVALID_MAX_SINGLE_WEIGHT: {max_single_weight!r}，改用政策上限 "
                f"{MAX_SINGLE_POSITION_PCT:.0%}"
            )
            _declared_cap = MAX_SINGLE_POSITION_PCT
        _effective_cap = min(_declared_cap, MAX_SINGLE_POSITION_PCT)
        # 預留執行摩擦(手續費/稅/滑價/限價跳動)，確保目標曝險不會因成交價高於
        #   規劃價而跨過風控上限。未分配部分同樣保留現金。
        _planning_cap = _effective_cap * (1.0 - _EXECUTION_HEADROOM_PCT)

        for _sym in symbols:
            _w = target_weights.get(_sym, 0.0)
            try:
                _w = float(_w)
            except (TypeError, ValueError):
                _w = math.nan
            if not math.isfinite(_w):
                diagnostics.append(f"INVALID_WEIGHT: {_sym} 權重非有限值 ({_w!r})，視為 0")
                target_weights[_sym] = 0.0
                continue
            if _w > _planning_cap:
                diagnostics.append(
                    f"WEIGHT_CLAMPED: {_sym} 目標權重 {_w:.2%} 超過規劃上限 "
                    f"{_planning_cap:.2%} (風控上限 {_effective_cap:.2%}，含 "
                    f"{_EXECUTION_HEADROOM_PCT:.1%} 執行摩擦緩衝)，已下調；"
                    "未分配資金保留現金"
                )
                target_weights[_sym] = _planning_cap
            else:
                target_weights[_sym] = _w

        # 2. 計算目標股數與 Delta Shares
        target_shares: Dict[str, int] = {}
        delta_shares: Dict[str, int] = {}

        for sym in symbols:
            px = current_prices.get(sym, 0.0)
            if px <= 0.0:
                diagnostics.append(f"標的 {sym} 價格異常 ({px})，跳過再平衡股數估算")
                target_shares[sym] = current_positions.get(sym, 0)
                delta_shares[sym] = 0
                continue

            target_val = total_portfolio_capital * target_weights.get(sym, 0.0)
            target_sh = int(math.floor(target_val / px))
            curr_sh = current_positions.get(sym, 0)
            delta_sh = target_sh - curr_sh

            target_shares[sym] = target_sh
            delta_shares[sym] = delta_sh

        # 3. 動態資本約束調度 (Cash-Feasibility Scheduling)
        # 遵循論文原則：賣單優先釋放流動性，買單依資金可用量梯次跟進
        sells: List[Tuple[str, int]] = []
        buys: List[Tuple[str, int]] = []

        for sym, d_sh in delta_shares.items():
            if d_sh < 0:
                sells.append((sym, abs(d_sh)))
            elif d_sh > 0:
                buys.append((sym, d_sh))

        # 4. 生成 Parent Meta-Orders (母單)
        parent_orders: List[Order] = []

        # (4.1) 先排賣單
        for sym, qty in sells:
            px = current_prices[sym]
            parent_order = Order(
                order_id=f"PRNT-{sym}-SELL-{uuid.uuid4().hex[:6].upper()}",
                stock_id=sym,
                action=OrderAction.SELL,
                quantity=qty,
                price=round_to_tick(px),
                status=OrderStatus.PENDING,
                order_type=OrderPriceType.LMT,
                details={
                    "asset_class": "TW_STOCK",
                    "plan_id": plan_id,
                    "target_weight": target_weights.get(sym, 0.0),
                    "execution_priority": "LIQUIDITY_RELEASE"
                }
            )
            parent_orders.append(parent_order)

        # (4.2) 再排買單
        meta = symbol_metadata or {}
        for sym, qty in buys:
            px = current_prices[sym]
            tox_ops = meta.get(sym, {})
            parent_order = Order(
                order_id=f"PRNT-{sym}-BUY-{uuid.uuid4().hex[:6].upper()}",
                stock_id=sym,
                action=OrderAction.BUY,
                quantity=qty,
                price=round_to_tick(px),
                status=OrderStatus.PENDING,
                order_type=OrderPriceType.LMT,
                details={
                    "asset_class": "TW_STOCK",
                    "plan_id": plan_id,
                    "target_weight": target_weights.get(sym, 0.0),
                    "execution_priority": "CAPITAL_DEPLOYMENT",
                    "vpin_toxicity": tox_ops.get("vpin_toxicity"),
                    "is_flow_veto_triggered": bool(tox_ops.get("is_flow_veto_triggered", False)),
                    "flow_veto_reason": str(tox_ops.get("flow_veto_reason", ""))
                }
            )
            parent_orders.append(parent_order)

        # (4.3) 宏觀避險 Overlay (Macro Hedging Overlay -> TXF / MTX Futures Short)
        hedging_overlay = getattr(opt_res, "hedging_overlay", None)
        if hedging_overlay and hedging_overlay.get("is_hedging_active"):
            overlay_data = hedging_overlay.get("taifex_overlay") or {}
            txf_c = int(overlay_data.get("txf_contracts", 0))
            mtx_c = int(overlay_data.get("mtx_contracts", 0))
            # Fail-Closed: 避險 overlay 若要求口數卻沒有真實 TXF 報價，
            #   不得以 22000 之類的常數代打指數價格（會生成一張看似合理的假空單）。
            #   改為不產生任何期貨避險單，並把原因寫進 plan.diagnostics。
            raw_txf_px = overlay_data.get("txf_price")
            try:
                txf_px = float(raw_txf_px) if raw_txf_px is not None else math.nan
            except (TypeError, ValueError):
                txf_px = math.nan
            if not (math.isfinite(txf_px) and txf_px > 0):
                if txf_c > 0 or mtx_c > 0:
                    diagnostics.append(
                        "HEDGE_DATA_UNAVAILABLE: 避險 overlay 要求 TXF "
                        f"{txf_c} 口 / MTX {mtx_c} 口，但缺少有效 txf_price "
                        f"(收到 {raw_txf_px!r})；本次不產生任何期貨避險單，"
                        "嚴禁以常數代打指數價格。"
                    )
                txf_px = None
            if txf_px is not None and txf_px > 0:
                if txf_c > 0:
                    h_order = Order(
                        order_id=f"HEDGE-TXF-{uuid.uuid4().hex[:6].upper()}",
                        stock_id="TXF",
                        action=OrderAction.SHORT_SELL,
                        quantity=txf_c * 1000,
                        price=round_to_tick(txf_px),
                        status=OrderStatus.PENDING,
                        order_type=OrderPriceType.LMT,
                        details={
                            "asset_class": "TAIFEX_FUTURE",
                            "contract_type": "TXF",
                            "execution_priority": "MACRO_HEDGING",
                            "contracts": txf_c,
                            "plan_id": plan_id
                        }
                    )
                    parent_orders.append(h_order)
                if mtx_c > 0:
                    h_order = Order(
                        order_id=f"HEDGE-MTX-{uuid.uuid4().hex[:6].upper()}",
                        stock_id="MTX",
                        action=OrderAction.SHORT_SELL,
                        quantity=mtx_c * 1000,
                        price=round_to_tick(txf_px),
                        status=OrderStatus.PENDING,
                        order_type=OrderPriceType.LMT,
                        details={
                            "asset_class": "TAIFEX_FUTURE",
                            "contract_type": "MTX",
                            "execution_priority": "MACRO_HEDGING",
                            "contracts": mtx_c,
                            "plan_id": plan_id
                        }
                    )
                    parent_orders.append(h_order)

        # 5. 子單切片拆解 (Child Orders EMS)
        all_child_orders: List[Order] = []
        for p_order in parent_orders:
            if p_order.details.get("asset_class") == "TAIFEX_FUTURE":
                p_order.algo_type = ExecutionAlgoType.DIRECT
                all_child_orders.append(p_order)
                continue
            if algo_strategy == RebalanceStrategy.ALMGREN_CHRISS:
                children = AlgoExecutor.decompose_order_almgren_chriss(
                    parent_order=p_order,
                    duration_minutes=algo_duration_minutes,
                    num_slices=algo_slices,
                    risk_aversion=risk_aversion
                )
            else:
                children = AlgoExecutor.decompose_order_twap(
                    parent_order=p_order,
                    duration_minutes=algo_duration_minutes,
                    num_slices=algo_slices
                )
            all_child_orders.extend(children)

        summary = (
            f"再平衡計畫 {plan_id}: 目標資金 NT${total_portfolio_capital:,.0f}, "
            f"標的數 {len(symbols)}, 生成母單 {len(parent_orders)} 筆 "
            f"(賣單 {len(sells)} 筆, 買單 {len(buys)} 筆), 切片子單 {len(all_child_orders)} 筆。"
        )

        plan = RebalancePlan(
            plan_id=plan_id,
            timestamp=datetime.now().isoformat(),
            target_capital=total_portfolio_capital,
            current_cash=current_cash,
            current_positions=current_positions,
            target_weights=target_weights,
            target_shares=target_shares,
            delta_shares=delta_shares,
            prices=current_prices,
            parent_orders=parent_orders,
            child_orders=all_child_orders,
            summary=summary,
            diagnostics=diagnostics
        )
        self.history_plans.append(plan)
        return plan

    @staticmethod
    def _advance_child_status(
        child: Order,
        target: OrderStatus,
        filled_qty: int = 0,
        avg_price: float = 0.0,
        reason: str = "",
    ) -> bool:
        """
        將子單推進到目標狀態；幂等、且絕不越級。

        2026-10-10 邊界審計(verify-real)揭發的真實缺陷：
          `PaperBrokerClient.submit_order()` 會**直接改寫傳入 Order 的狀態機**，
          所以控制權回到本層時 child.status 往往已經是 SUBMITTED。舊寫法假設
          自己擁有狀態，於是「PENDING→SUBMITTED」失敗，立即成交的子單永遠
          停在 PENDING，事後 TCA 仍然拿到 0 筆輸入（即 O-2 的修復其實沒生效）。
        正確做法：先確認是否已達目標；需要時先經 SUBMITTED，再進入終態。
        """
        if child.status == target:
            return True

        if child.status == OrderStatus.PENDING:
            # PENDING 只允許 SUBMITTED / REJECTED / CANCELLED，先正常化到 SUBMITTED
            OrderStateMachine.transition(order=child, new_status=OrderStatus.SUBMITTED)
            if child.status == target:
                return True

        return OrderStateMachine.transition(
            order=child,
            new_status=target,
            filled_qty=filled_qty,
            avg_price=avg_price,
            reason=reason,
        )

    def execute_rebalance_plan(
        self,
        plan: RebalancePlan,
        dry_run: bool = False,
        l2_snapshots: Optional[Dict[str, Any]] = None,
        urgency_factor: float = 1.0
    ) -> Dict[str, Any]:
        """
        將已審批的再平衡計畫送往風控前置閘門與跨市場智能訂單路由。
        支援先賣後買 (Sell-First) 的資金安全釋放保證。
        若提供 l2_snapshots，則對每個子單進行自適應微觀結構掛單優化 (Adaptive Microstructure Pegging)。
        """
        results: Dict[str, Any] = {
            "plan_id": plan.plan_id,
            "dry_run": dry_run,
            "passed_children": 0,
            "rejected_children": 0,
            "submitted_children": 0,
            "working_children": 0,
            "submitted_orders": [],
            "executed_fills": [],
            "state_transition_failures": [],
            "risk_rejections": [],
            "microstructure_adjustments": [],
            "status": "COMPLETED"
        }

        # 依母單優先級排序子單：賣單切片優先執行，買單切片在後
        from core.trading_constants import commission_rate, BROKER_MIN_COMMISSION_TWD, sell_tax_rate
        sorted_children = sorted(
            plan.child_orders,
            key=lambda c: 0 if c.action == OrderAction.SELL else 1
        )
        working_positions: Dict[str, int] = dict(plan.current_positions)
        working_cash: float = float(plan.current_cash)

        # 2026-10-18 修復(避險閉環不一致): 風控的「單一標的 20%」是佔「帳戶淨值」，
        #   舊碼卻傳 plan.target_capital (策略分配資金) — 兩者不同時，同一筆合法
        #   避險/再平衡單會被以錯誤的分母誤拒(或反之放行)。優先取券商實際淨值，
        #   取不到才退回計畫資本；不調整任何風控上限。
        _risk_equity = float(plan.target_capital)
        _risk_equity_source = "plan.target_capital"
        try:
            _acct = self.router.get_account_summary()
            _eq = float(_acct.get("total_equity_twd"))
            if math.isfinite(_eq) and _eq > 0.0:
                _risk_equity = _eq
                _risk_equity_source = "router.total_equity_twd"
        except (AttributeError, TypeError, ValueError, KeyError, RuntimeError) as e:
            # 2026-10-18 (靜默失敗可觀測化): 取不到券商淨值時仍退回計畫資本（不中斷），
            #   但必須讓輸出看得到「風控分母其實是策略資本」，否則風控誤拒/誤放無法追查。
            results["risk_equity_error"] = f"{type(e).__name__}: {e}"
            logger.warning(
                "execute_rebalance_plan RISK_EQUITY_FALLBACK error=%s: %s; "
                "改用 plan.target_capital=%.2f 作為風控分母",
                type(e).__name__, e, _risk_equity
            )
        results["risk_equity_source"] = _risk_equity_source
        results["risk_account_equity_twd"] = round(_risk_equity, 2)

        for child in sorted_children:
            # 0. 自適應微觀結構掛單優化 (若有 L2 實時行情)
            if l2_snapshots and child.stock_id in l2_snapshots:
                snap = l2_snapshots[child.stock_id]
                tactical_advice = AlgoExecutor.apply_adaptive_microstructure_pegging(
                    child_order=child,
                    l2_snapshot=snap,
                    urgency_factor=urgency_factor
                )
                results["microstructure_adjustments"].append({
                    "child_id": child.order_id,
                    "symbol": child.stock_id,
                    "tactical_action": tactical_advice.tactical_action,
                    "target_price": tactical_advice.target_price,
                    "toxicity_score": tactical_advice.toxicity_score,
                    "rationale": tactical_advice.rationale
                })

            # 1. 盤前微秒級風控審批 (Pre-Trade Risk Gate)
            held = working_positions.get(child.stock_id, 0)
            decision: RiskGateResult = self.risk_gate.evaluate_order(
                symbol=child.stock_id,
                action=child.action,
                price=child.price,
                quantity=child.quantity,
                held_shares=held,
                cash_balance=working_cash,
                account_equity=_risk_equity,
                current_position_value=max(0, held) * child.price,
                current_position_side=("LONG" if held > 0 else None),
                is_flow_veto_triggered=bool(child.details.get("is_flow_veto_triggered", False)),
                veto_reason=str(child.details.get("flow_veto_reason", "")),
                vpin_toxicity=child.details.get("vpin_toxicity"),
                details=child.details
            )
            plan.risk_decisions[child.order_id] = decision

            if not decision.passed:
                results["rejected_children"] += 1
                results["risk_rejections"].append({
                    "child_id": child.order_id,
                    "symbol": child.stock_id,
                    "action": child.action.value,
                    "reason": decision.reason,
                    "gate_code": decision.gate_code
                })
                # 拒絕子單狀態推進
                OrderStateMachine.transition(
                    order=child,
                    new_status=OrderStatus.REJECTED,
                    filled_qty=0,
                    reason=decision.reason
                )
                continue

            results["passed_children"] += 1
            notional_c = child.price * child.quantity
            comm_c = max(BROKER_MIN_COMMISSION_TWD, notional_c * commission_rate())
            if child.action == OrderAction.SELL:
                working_positions[child.stock_id] = max(0, held - child.quantity)
                tax_c = round(notional_c * sell_tax_rate(code=child.stock_id), 2)
                working_cash += max(0.0, notional_c - comm_c - tax_c)
            elif child.action == OrderAction.BUY:
                working_cash = max(0.0, working_cash - (notional_c + comm_c))
                working_positions[child.stock_id] = held + child.quantity

            # 2. 如果為 Dry Run 模式，僅標記通過
            if dry_run:
                continue

            # 3. 路由送至券商端執行 (Router Dispatch)
            if hasattr(self.router, "submit_order_object"):
                route_res = self.router.submit_order_object(child)
            else:
                route_res = self.router.submit_order(order=child)
            results["submitted_children"] += 1

            # 3.1 成交回報寫回 (Execution Feedback) — 2026-10-10 修復(核心孤兒模組研究 O-2):
            #   舊碼把 router 回應丟在一旁，child.status 永遠停在 PENDING，
            #   導致步驟 4 的 TCA 輸入恆為 0 筆（事後衝擊校準全線死碼）。
            #   同時「executed_fills」舊碼收的是 SUBMITTED（已送出未成交）的單，
            #   對帳語意失真；現改為：派送紀錄放 submitted_orders，真成交才進 executed_fills。
            route_status = str(route_res.get("status", "")).upper()
            results["submitted_orders"].append({
                "child_id": child.order_id,
                "symbol": child.stock_id,
                "action": child.action.value,
                "quantity": child.quantity,
                "router_response": route_res
            })

            filled_qty = int(route_res.get("filled_quantity", 0) or 0)
            filled_avg = float(route_res.get("filled_price", 0.0) or 0.0)

            # 2026-10-10 邊界審計(假成功獵捕 / 自己修過的 TCA 死碼其實沒修好):
            #   狀態機禁止越級 —— VALID_TRANSITIONS[PENDING] = [SUBMITTED, REJECTED,
            #   CANCELLED]，PENDING 直接跳 FILLED / PARTIAL_FILLED 會被拒絕、
            #   transition() 回傳 False。舊寫法忽略回傳值，於是券商立即成交時
            #   子單狀態永遠停在 PENDING（實測 child 狀態集合={'PENDING'}、
            #   executed_fills=12），事後 TCA 依然拿不到任何輸入。
            #   因此：一律先推進到 SUBMITTED 再前進，且每一步都必須檢查回傳值。
            if route_status == "FILLED":
                if not self._advance_child_status(
                    child,
                    OrderStatus.FILLED,
                    filled_qty=filled_qty if filled_qty > 0 else child.quantity,
                    avg_price=filled_avg or child.price,
                ):
                    results["state_transition_failures"].append({
                        "child_id": child.order_id,
                        "symbol": child.stock_id,
                        "reason": f"券商回報 FILLED 但無法由 {child.status.value} 推进",
                    })
                results["executed_fills"].append({
                    "child_id": child.order_id,
                    "symbol": child.stock_id,
                    "action": child.action.value,
                    "quantity": child.filled_quantity or child.quantity,
                    "price": child.filled_price or child.price,
                    "state": child.status.value,
                    "router_response": route_res
                })
            elif route_status in ("SUBMITTED", "PENDING", "PARTIAL_FILLED"):
                target = OrderStatus.PARTIAL_FILLED if route_status == "PARTIAL_FILLED" else OrderStatus.SUBMITTED
                if not self._advance_child_status(child, target, filled_qty=filled_qty, avg_price=filled_avg):
                    results["state_transition_failures"].append({
                        "child_id": child.order_id,
                        "symbol": child.stock_id,
                        "reason": f"券商回報 {route_status} 但無法由 {child.status.value} 推进",
                    })
                results["working_children"] += 1
            else:
                # 路由明確拒絕 → 狀態機推入 REJECTED，不得計入成功
                if not self._advance_child_status(
                    child,
                    OrderStatus.REJECTED,
                    reason=str(route_res.get("error_reason", "") or route_status or "ROUTER_REJECTED"),
                ):
                    results["state_transition_failures"].append({
                        "child_id": child.order_id,
                        "symbol": child.stock_id,
                        "reason": f"券商拒絕但無法由 {child.status.value} 標記 REJECTED",
                    })
                results["rejected_children"] += 1
                results["risk_rejections"].append({
                    "child_id": child.order_id,
                    "symbol": child.stock_id,
                    "action": child.action.value,
                    "reason": str(route_res.get("error_reason", "") or route_status),
                    "gate_code": "ROUTER_REJECTED"
                })

        # 4. 事後交易成本分析 (Post-Trade TCA) 與自適應衝擊參數校準
        if not dry_run and len(results["executed_fills"]) > 0:
            tca_input: List[Tuple[Order, float, float, float]] = []
            for child in sorted_children:
                if child.status == OrderStatus.FILLED:
                    p_dec = plan.prices.get(child.stock_id, child.price)
                    p_arr = child.price
                    p_fin = child.filled_price if child.filled_price > 0 else child.price
                    tca_input.append((child, p_dec, p_arr, p_fin))

            if tca_input:
                tca_report: PortfolioTCAReport = self.tca_engine.analyze_rebalance_execution(
                    plan_id=plan.plan_id,
                    executed_orders=tca_input
                )
                results["tca_report"] = {
                    "portfolio_is_bps": tca_report.portfolio_is_bps,
                    "portfolio_is_twd": tca_report.portfolio_is_twd,
                    "avg_slippage_bps": tca_report.avg_execution_slippage_bps,
                    "avg_delay_bps": tca_report.avg_delay_cost_bps,
                    "calibrated_eta": tca_report.calibrated_eta,
                    "calibrated_alpha": tca_report.calibrated_alpha,
                    "narrative": tca_report.narrative
                }

        # 5. 結案狀態由子單結果推導 — 2026-10-10 修復(核心孤兒模組研究 O-2):
        #   舊碼 status 硬編碼 "COMPLETED"，即使風控全拒或路由全拒也宣稱完成（假成功）。
        _total_children = len(sorted_children)
        if dry_run:
            results["status"] = "DRY_RUN"
        elif _total_children == 0:
            results["status"] = "NO_ORDERS"
        elif results["rejected_children"] >= _total_children:
            results["status"] = "REJECTED"
        elif results["rejected_children"] > 0:
            results["status"] = "PARTIAL"
        elif results["working_children"] > 0 and not results["executed_fills"]:
            # 全數子單僅送出掛單、尚無任何成交: 不得宣稱 COMPLETED
            results["status"] = "WORKING"
        else:
            results["status"] = "COMPLETED"

        return results

    def generate_plan_from_omni_reports(
        self,
        reports: List[Any],
        total_portfolio_capital: float,
        current_cash: float,
        current_positions: Optional[Dict[str, int]] = None,
        current_prices: Optional[Dict[str, float]] = None,
        max_single_weight: float = OMNI_MAX_SINGLE_WEIGHT,
        historical_returns: Optional[List[List[float]]] = None,
        execution_algo: Optional[RebalanceStrategy] = None,
        returns_by_symbol: Optional[Dict[str, List[float]]] = None,
    ) -> RebalancePlan:
        """
        以 OmniIntelligenceCIOBrain 的六維情報輸出報告直接生成機構級再平衡計畫。
        自動排除觸發硬性一票否決 (Hard Veto) 之標的，並運用 PSS (Perfect Storm Score) 作為觀點信心值。
        """
        curr_pos = current_positions or {}
        curr_px = current_prices or {}

        # 1. 篩選未觸發一票否決且具備多頭信號之標的
        valid_reports = []
        for r in reports:
            if getattr(r, "is_hard_veto_triggered", False):
                continue
            act = getattr(r, "strategic_action", "")
            if act in ("ALPHA_CONVICTION_BUY", "TACTICAL_BUY", "SQUEEZE_LONG") or not act:
                valid_reports.append(r)

        dropped_msgs: List[str] = []

        # 2. 取得真實歷史報酬率。優先序: 呼叫端提供 > returns_by_symbol > 離線價格快取。
        #    Fail-Closed: 真實報酬 < 10 筆的標的直接剔除，嚴禁以常數序列/正弦波捏造
        #    (常數序列方差為 0，會使協方差矩陣退化並讓優化器得出虛假結論)。
        if historical_returns is not None and len(historical_returns) == len(valid_reports):
            kept_reports = list(valid_reports)
            hist_ret = [list(h) for h in historical_returns]
        else:
            kept_reports = []
            per_symbol_rets: List[List[float]] = []
            for r in valid_reports:
                real_rets: List[float] = []
                if returns_by_symbol and returns_by_symbol.get(r.symbol):
                    real_rets = [float(x) for x in returns_by_symbol[r.symbol]]
                else:
                    try:
                        from core.data_loader import get_price_cached
                        df_px = get_price_cached(r.symbol, offline=True)
                        if df_px is not None and len(df_px) >= 5 and "close" in df_px.columns:
                            c_vals = df_px["close"].tail(31).values
                            real_rets = [float((c_vals[t_] - c_vals[t_ - 1]) / c_vals[t_ - 1]) for t_ in range(1, len(c_vals))]
                    except Exception:
                        real_rets = []
                if len(real_rets) >= 10:
                    kept_reports.append(r)
                    per_symbol_rets.append(real_rets[-30:])
                else:
                    dropped_msgs.append(f"DATA_UNAVAILABLE: {r.symbol} 真實歷史報酬 {len(real_rets)} 筆 (<10)，剔除出優化池")
            # 對齊至共同長度 (不補 0、不捏造)
            common_len = min((len(x) for x in per_symbol_rets), default=0)
            hist_ret = [x[-common_len:] for x in per_symbol_rets] if common_len else []

        symbols = [r.symbol for r in kept_reports]
        conf_scores = [float(getattr(r, "perfect_storm_score", 50.0)) for r in kept_reports]

        # 3. 價格必須是呼叫端提供的真實價格；缺價標的剔除而非以 100.0 代入
        prices: Dict[str, float] = {}
        final_symbols: List[str] = []
        final_hist: List[List[float]] = []
        final_conf: List[float] = []
        for i, s in enumerate(symbols):
            px = curr_px.get(s)
            if px is None or px <= 0:
                dropped_msgs.append(f"DATA_UNAVAILABLE: {s} 無有效價格，剔除出優化池")
                continue
            prices[s] = px
            final_symbols.append(s)
            final_hist.append(hist_ret[i])
            final_conf.append(conf_scores[i])
        symbols, hist_ret, conf_scores = final_symbols, final_hist, final_conf

        sym_metadata = {
            r.symbol: getattr(r, "tactical_operations", {}) or {}
            for r in kept_reports
        }
        plan = self.generate_rebalance_plan(
            symbols=symbols,
            historical_returns=hist_ret,
            current_positions=curr_pos,
            current_prices=prices,
            total_portfolio_capital=total_portfolio_capital,
            current_cash=current_cash,
            confidence_scores=conf_scores if conf_scores else None,
            max_single_weight=max_single_weight,
            execution_algo=execution_algo,
            symbol_metadata=sym_metadata
        )
        if dropped_msgs:
            plan.diagnostics.extend(dropped_msgs)
        return plan

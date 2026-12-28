# -*- coding: utf-8 -*-
"""
core/oms/router.py - 統一券商路由器 (Unified Broker Routing Layer)
================================================================================
提供全系統統一的 BaseBrokerClient 介面，並支援：
1. PaperBrokerClient (本機高真撮合、庫存持倉、法定手續費/證交稅計算與資產守恆)。
2. ShioajiBrokerClient (串接永豐金證券 OpenAPI 實盤連線池)。
3. 一鍵在模擬與實盤之間平滑切換，並自動掛載 PreTradeRiskGate。
"""

from copy import copy, deepcopy
from numbers import Real
import uuid
import time
import math
import logging
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, Any, List, Optional
from core.market_time import market_now_str

logger = logging.getLogger(__name__)

import core.oms.paper_ledger as paper_ledger
from core.oms import settlements
from core.oms.order import Order, OrderStatus, OrderAction, OrderPriceType, ExecutionAlgoType
from core.oms.state_machine import OrderStateMachine
from core.oms.risk_gate import PreTradeRiskGate, RiskGateResult
# 2026-10-11 (P3 SSOT): 稅率/費率統一從單一事實來源取數，杜絕魔術數字漂移
from core.trading_constants import (
    DEFAULT_BROKER_DISCOUNT,
    BROKER_MIN_COMMISSION_TWD,
    STATUTORY_COMMISSION_RATE,
    FUTURES_FORCED_LIQUIDATION_RATIO,
    FUTURES_MARGIN_CALL_RATIO,
    INDEX_FUTURES_TAX_RATE,
    futures_initial_margin,
    futures_maintenance_margin,
    is_foreign_currency_etf,
    sell_tax_rate as _ssot_sell_tax_rate,
)


def _futures_point_value(symbol: str) -> float:
    """契約乘數：台指期 TXF 為 200 元/點，小台 MTX/MXF 為 50 元/點。"""
    return 200.0 if "TXF" in str(symbol or "") else 50.0


def _is_futures(symbol: str, details: Optional[Dict[str, Any]] = None) -> bool:
    """期貨（保證金商品）判定 —— 單一事實來源。

    2026-10-17 (SSOT): 舊碼在 router 內 8+ 處各自硬寫 `"TXF" in sym or "MTX" in sym`，
    風險在於任一處漏改（或漏掉第四代小台代號 MXF）就會讓風控、資源預留與結算對同一張
    委託有不同認定，也使新加的維持率／斷頭看不到真實部位。一律改由
    trading_constants.futures_initial_margin 判定；查無保證金基準者僅在顯式
    asset_class="TAIFEX_FUTURE" 時視為期貨，並由建倉處 fail-closed 拒收。
    """
    if futures_initial_margin(symbol) > 0.0:
        return True
    return bool(details and details.get("asset_class") == "TAIFEX_FUTURE")


class BaseBrokerClient(ABC):
    """券商客戶端抽象基礎類別"""

    @abstractmethod
    def submit_order(
        self,
        symbol: str = "",
        action: str = "BUY",
        price: float = 100.0,
        lots: int = 1,
        order_type: str = "LMT",
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        code: Optional[str] = None,
        prev_close: Optional[float] = None,
        is_day_trade: Optional[bool] = None,
        order: Optional[Order] = None,
        shares: Optional[int] = None
    ) -> Dict[str, Any]:
        with self._lock:
            return self._submit_order_unlocked(
                symbol=symbol,
                action=action,
                price=price,
                lots=lots,
                order_type=order_type,
                stop_loss=stop_loss,
                take_profit=take_profit,
                code=code,
                prev_close=prev_close,
                is_day_trade=is_day_trade,
                order=order,
                shares=shares,
            )

    def _submit_order_unlocked(
        self,
        symbol: str = "",
        action: str = "BUY",
        price: float = 100.0,
        lots: int = 1,
        order_type: str = "LMT",
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        code: Optional[str] = None,
        prev_close: Optional[float] = None,
        is_day_trade: Optional[bool] = None,
        order: Optional[Order] = None,
        shares: Optional[int] = None
    ) -> Dict[str, Any]:
        pass

    def submit_order_object(self, order: Order) -> Dict[str, Any]:
        """直接送交 Order 強型別物件之預設轉發方法 (保留精確股數支援零股)"""
        lots = max(1, order.quantity // 1000) if order.quantity >= 1000 else 0
        return self.submit_order(
            symbol=order.stock_id,
            action=order.action.value if isinstance(order.action, OrderAction) else str(order.action),
            price=order.price,
            lots=lots,
            order_type=order.order_type.value if hasattr(order.order_type, "value") else str(order.order_type),
            order=order,
            shares=order.quantity
        )

    @abstractmethod
    def get_account_summary(self) -> Dict[str, Any]:
        pass

    @abstractmethod
    def get_positions(self) -> Dict[str, Dict[str, Any]]:
        pass

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        return {"status": "SUCCESS", "order_id": order_id, "message": "Cancelled"}

    def get_orders(self) -> List[Dict[str, Any]]:
        return []

    def submit_batch_orders(
        self,
        orders_payload: List[Dict[str, Any]],
        capital_allocator: Optional[Any] = None
    ) -> List[Dict[str, Any]]:
        """多標的並發批次委託排程 (預設依序呼叫 submit_order)"""
        results = []
        for p in orders_payload:
            results.append(self.submit_order(**p))
        return results



class PaperBrokerClient(BaseBrokerClient):
    """
    高真模擬券商客戶端 (Zero-Mock，遵循台灣交易所撮合與法規稅費)
    """

    def __init__(
        self,
        initial_cash: float = 10_000_000.0,
        # 2026-10-11 修復(P3 SSOT 回歸 / 不變量 4 — 摩擦真實性):
        #   先前重構誤把法定費率 0.001425 預先乘上券商折讓，而 _execute_paper_match
        #   又再乘一次 self.broker_discount → 折讓被重複套用 (0.6×0.6)，實際只收 0.0513%，
        #   較法定折讓後 0.0855% 少收 40%。commission_rate 必須維持法定費率，折讓僅在
        #   結算處套用一次 (tests/test_core_invariants.py I-1 以此為準)。
        commission_rate: float = STATUTORY_COMMISSION_RATE,
        broker_discount: float = DEFAULT_BROKER_DISCOUNT,
        swing_tax_rate: Optional[float] = None,
        day_trade_tax_rate: Optional[float] = None,
        journal_path: Optional[str] = None,
        drawdown_circuit_breaker_pct: float = 2.0,
        market_spec: Optional[Any] = None,
    ):
        self._lock = threading.RLock()
        self.cash = float(initial_cash)
        self.initial_equity = float(initial_cash)
        self.high_water_mark = float(initial_cash)
        self.commission_rate = commission_rate
        self.broker_discount = broker_discount
        # 2026-10-11 (P3 SSOT): 稅率常量預設直接引用單一事實來源，避免與
        #   institutional_friction_engine 的權威稅率表再次漂移（即 P1-7 的 ETF 0.1% 矛盾）。
        self.swing_tax_rate = swing_tax_rate if swing_tax_rate is not None else _ssot_sell_tax_rate(is_day_trade=False)
        self.day_trade_tax_rate = day_trade_tax_rate if day_trade_tax_rate is not None else _ssot_sell_tax_rate(is_day_trade=True)
        self.realized_pnl_twd = 0.0
        self.deficit_liability_twd = 0.0
        self.drawdown_circuit_breaker_pct = max(0.01, float(drawdown_circuit_breaker_pct))

        from core.market_spec import MarketSpec, get_market_spec
        if market_spec is None:
            self.market_spec: MarketSpec = get_market_spec("TWSE")
        elif isinstance(market_spec, MarketSpec):
            self.market_spec = market_spec
        else:
            self.market_spec = get_market_spec(str(market_spec))

        # 持倉: {symbol: {"shares": int, "avg_cost": float, "lots": int}}
        self.positions: Dict[str, Dict[str, Any]] = {}
        # 訂單儲存: {order_id: Order}
        self.orders: Dict[str, Order] = {}
        self.paper_session = uuid.uuid4().hex
        self._session_opening_cash = self.cash
        self._open_trades = {}
        self._ledger_source: Optional[tuple[Path, bytes]] = None
        self._ticket_receipts = {}
        self._request_keys = {}
        self.risk_gate = PreTradeRiskGate(
            enforce_tick_snap=True,
            market_spec=self.market_spec,
        )
        from core.oms.event_log import OMSEventJournal
        self.audit_journal = OMSEventJournal(
            persist_path=Path(journal_path) if journal_path else None
        )

    def preview_account(self) -> "PaperBrokerClient":
        """Fork balances and reservations for a dry run with a private, memory-only journal."""
        from core.oms.event_log import OMSEventJournal

        with self._lock:
            preview = copy(self)
            preview._lock = threading.RLock()
            preview.paper_session = uuid.uuid4().hex
            preview.positions = deepcopy(self.positions)
            preview._open_trades = deepcopy(self._open_trades)
            preview.orders = deepcopy(self.orders)
            preview.risk_gate = deepcopy(self.risk_gate)
            preview._request_keys = {}
            preview._ticket_receipts = {}
            preview.audit_journal = OMSEventJournal()
            return preview

    def _log_audit_event(
        self,
        *,
        event_type: str,
        order_id: str,
        symbol: str,
        action: str,
        quantity: int,
        price: Any,
        reason: str = "",
    ) -> None:
        if hasattr(self, "audit_journal"):
            self.audit_journal.append(
                event_type=event_type,
                order_id=order_id,
                symbol=symbol,
                action=action,
                quantity=quantity,
                price=price,
                cash_after=self.cash,
                realized_pnl_after=self.realized_pnl_twd,
                deficit_after=getattr(self, "deficit_liability_twd", 0.0),
                reason=reason,
            )

    def get_audit_journal(self, limit: int = 50) -> Dict[str, Any]:
        """回傳 SHA-256 雜湊鏈 OMS 審計日誌摘要與驗鏈狀態。"""
        return self.audit_journal.summary(limit=limit)

    def get_held_shares(self, symbol: str) -> int:
        pos = self.positions.get(symbol, {})
        if pos.get("side") == "SHORT":
            return 0
        return pos.get("shares", 0)

    def get_held_short_shares(self, symbol: str) -> int:
        pos = self.positions.get(symbol, {})
        if pos.get("side") == "SHORT":
            return pos.get("shares", 0)
        return 0

    def _get_reserved_resources(self, exclude_order_id: Optional[str] = None) -> Dict[str, Any]:
        """計算在途演算法委託 (SUBMITTED / PARTIALLY_FILLED) 已凍結之現金與各標的股數"""
        reserved_cash = 0.0
        reserved_long_shares: Dict[str, int] = {}
        reserved_short_shares: Dict[str, int] = {}
        reserved_position_value: Dict[str, float] = {}
        for oid, o in self.orders.items():
            if exclude_order_id and oid == exclude_order_id:
                continue
            if o.status not in (OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED):
                continue
            rem_qty = max(0, int(o.quantity) - int(getattr(o, "filled_quantity", 0)))
            if rem_qty <= 0:
                continue
            sym = o.stock_id.replace(".TWO", "").replace(".TW", "").strip()
            if o.action == OrderAction.SELL:
                reserved_long_shares[sym] = reserved_long_shares.get(sym, 0) + rem_qty
            elif o.action == OrderAction.BUY_TO_COVER:
                reserved_short_shares[sym] = reserved_short_shares.get(sym, 0) + rem_qty
            elif o.action == OrderAction.BUY:
                # 2026-10-17: 期貨多單佔用的是保證金而非全額價款 —— 預留資源必須同期貨口徑，
                #   否則一張 TXF 買單會把 2,000 萬全額「預留」掉，avail_cash 直接歸零，
                #   後續任何委託都被風控以 INSUFFICIENT_CASH 誤拒。
                is_fut = _is_futures(sym, o.details)
                if is_fut:
                    contracts = max(1, rem_qty // 1000)
                    point_val = _futures_point_value(sym)
                    notional = o.price * point_val * contracts
                    comm = max(20.0, contracts * 50.0)
                    tax = round(notional * INDEX_FUTURES_TAX_RATE, 2)
                    reserved_cash += (futures_initial_margin(sym) * contracts + comm + tax)
                else:
                    notional = rem_qty * o.price
                    if self.market_spec.code != "TWSE":
                        from core.market_spec import evaluate_cross_market_cost
                        _q = evaluate_cross_market_cost(
                            market=self.market_spec.code,
                            price=o.price,
                            shares=rem_qty,
                            is_sell=False,
                            is_etf=bool(o.details.get("is_etf", False)),
                            is_maker=bool(o.details.get("is_maker", False)),
                        )
                        reserved_cash += (notional + float(_q["commission"]) + float(_q["tax"]) + float(_q["levy"]))
                    else:
                        comm = settlements.twse_charge(notional, self.commission_rate * self.broker_discount, BROKER_MIN_COMMISSION_TWD)
                        reserved_cash += (notional + comm)
                reserved_position_value[sym] = reserved_position_value.get(sym, 0.0) + notional
            elif o.action == OrderAction.SHORT_SELL:
                is_fut = _is_futures(sym, o.details)
                if is_fut:
                    contracts = max(1, rem_qty // 1000)
                    margin_req = futures_initial_margin(sym) * contracts
                    comm = max(20.0, contracts * 50.0)
                    point_val = _futures_point_value(sym)
                    notional = o.price * point_val * contracts
                    reserved_position_value[sym] = reserved_position_value.get(sym, 0.0) + notional
                    tax = round(o.price * point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
                else:
                    notional = rem_qty * o.price
                    reserved_position_value[sym] = reserved_position_value.get(sym, 0.0) + notional
                    if self.market_spec.code != "TWSE":
                        from core.market_spec import evaluate_cross_market_cost
                        _q = evaluate_cross_market_cost(
                            market=self.market_spec.code,
                            price=o.price,
                            shares=rem_qty,
                            is_sell=True,
                            is_etf=bool(o.details.get("is_etf", False)),
                            is_maker=bool(o.details.get("is_maker", False)),
                        )
                        comm = float(_q["commission"])
                        tax = float(_q["tax"]) + float(_q["levy"])
                    else:
                        comm = settlements.twse_charge(notional, self.commission_rate * self.broker_discount, BROKER_MIN_COMMISSION_TWD)
                        tax = settlements.twse_charge(notional, _ssot_sell_tax_rate(code=sym, is_day_trade=False))
                    margin_req = notional * 0.90
                reserved_cash += (margin_req + comm + tax)
        return {
            "cash": reserved_cash,
            "long_shares": reserved_long_shares,
            "short_shares": reserved_short_shares,
            "position_value": reserved_position_value,
        }

    # ------------------------------------------------------------------
    # 帳本持久化 (跨 cron 行程保留現金/持倉/高水位/已實現損益)
    # ------------------------------------------------------------------
    LEDGER_VERSION = paper_ledger.VERSION

    def _require_settled_unlocked(self) -> None:
        if any(order.is_active for order in self.orders.values()):
            raise ValueError("PAPER_ORDERS_OPEN: cancel or settle working orders before changing the ledger")

    @classmethod
    def _check_valuation(cls, state: Dict[str, Any]) -> None:
        rows = state["positions"].items()
        try:
            values = [
                sum(cls._calc_position_equity(s, p) for s, p in rows),
                sum(cls._calc_position_notional(s, p) for s, p in rows),
                sum(cls._calc_position_unrealized(s, p) for s, p in rows),
            ]
            values.append(state["cash"] + values[0] - state["deficit_liability_twd"])
            if not all(math.isfinite(x) for x in values):
                raise ValueError("paper position totals must be finite")
        except OverflowError as exc:
            raise ValueError("paper position totals overflow") from exc

    def save_state(self, path: str) -> None:
        """Publish settled holdings only if the last observed ledger is still current."""
        target = Path(path).resolve()
        with self._lock:
            self._require_settled_unlocked()
            streak_gate = self.risk_gate.streak_gate
            if streak_gate is None:
                raise ValueError("Cannot save a paper account without loss controls")
            checkpoint = streak_gate.checkpoint()
            copy(streak_gate).restore(checkpoint)
            state, content = paper_ledger.prepare(self.market_spec.code, {
                # Imported balances may not contain their original opening fills.
                "open_trades": {**dict.fromkeys(self.positions), **self._open_trades},
                "loss_control": checkpoint,
                "cash": self.cash,
                "initial_equity": self.initial_equity,
                "high_water_mark": self.high_water_mark,
                "realized_pnl_twd": self.realized_pnl_twd,
                "deficit_liability_twd": self.deficit_liability_twd,
                "positions": self.positions,
            })
            self._check_valuation(state)
            source = self._ledger_source
            expected = source[1] if source and source[0] == target else None
            paper_ledger.publish(target, expected, content)
            self._ledger_source = (target, content)

    def load_state(self, path: str) -> bool:
        """Restore one complete account or leave the running account unchanged."""
        target = Path(path).resolve()
        with self._lock:
            self._require_settled_unlocked()
            content = paper_ledger.read_bytes(target)
            if content is None:
                if self._ledger_source and self._ledger_source[0] == target:
                    raise ValueError("PAPER_LEDGER_MISSING: previously loaded ledger disappeared")
                return False
            try:
                state = paper_ledger.decode(content, self.market_spec.code)
                self._check_valuation(state)
                streak_gate = copy(self.risk_gate.streak_gate)
                if streak_gate is None:
                    raise ValueError("Missing loss control policy")
                streak_gate.restore(state["loss_control"])
            except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                raise ValueError(f"paper ledger corrupt: {target.name}: {exc}") from exc

            session = uuid.uuid4().hex
            self.audit_journal.append(
                event_type="STATE_RESET", order_id="LEDGER-LOAD", symbol="ACCOUNT", action="LOAD_STATE",
                quantity=len(state["positions"]), price=0.0, cash_after=state["cash"],
                realized_pnl_after=state["realized_pnl_twd"], deficit_after=state["deficit_liability_twd"],
                reason=f"Loaded persisted paper ledger from {target.name}",
            )
            self.cash = state["cash"]
            self.high_water_mark = state["high_water_mark"]
            self.initial_equity = state["initial_equity"]
            self.realized_pnl_twd = state["realized_pnl_twd"]
            self.deficit_liability_twd = state["deficit_liability_twd"]
            self.positions = state["positions"]
            self._open_trades = state["open_trades"]
            self.risk_gate.streak_gate = streak_gate
            self._ledger_source = (target, content)
            self.paper_session = session
            self._session_opening_cash = self.cash
            self.orders.clear()
            self._ticket_receipts.clear()
            self._request_keys.clear()
            return True

    @staticmethod
    def _calc_position_equity(sym: str, p: Dict[str, Any]) -> float:
        px = p.get("last_price", p["avg_cost"])
        is_fut = _is_futures(sym, p)
        if p.get("side") == "SHORT":
            if is_fut:
                point_val = _futures_point_value(sym)
                contracts = max(1, int(p["shares"]) // 1000)
                return p.get("margin_deposit", 0.0) + (p["avg_cost"] - px) * point_val * contracts
            return p.get("margin_deposit", 0.0) + (p["avg_cost"] - px) * p["shares"]
        # 2026-10-17: 期貨多單佔用保證金而非全額價款 —— 部位權益 = 保證金 + (現價 − 成本)
        #   × 點值 × 口數。舊碼一律 `shares × px`，1 口 TXF 會被估值成 2,000 萬。
        if is_fut:
            point_val = _futures_point_value(sym)
            contracts = max(1, int(p["shares"]) // 1000)
            return p.get("margin_deposit", 0.0) + (px - p["avg_cost"]) * point_val * contracts
        return p["shares"] * px

    @staticmethod
    def _calc_position_notional(sym: str, p: Dict[str, Any]) -> float:
        """Return gross marked exposure, including futures contract multipliers."""
        px = float(p.get("last_price", p["avg_cost"]))
        shares = int(p["shares"])
        is_future = _is_futures(sym, p)
        if is_future:
            point_value = _futures_point_value(sym)
            contracts = shares // 1000
            return px * point_value * contracts
        return px * shares

    @staticmethod
    def _calc_position_unrealized(sym: str, p: Dict[str, Any]) -> float:
        px = p.get("last_price", p["avg_cost"])
        is_fut = _is_futures(sym, p)
        if p.get("side") == "SHORT":
            if is_fut:
                point_val = _futures_point_value(sym)
                contracts = max(1, int(p["shares"]) // 1000)
                return (p["avg_cost"] - px) * point_val * contracts
            return (p["avg_cost"] - px) * p["shares"]
        # 2026-10-17: 期貨多單未實現損益以點值 × 口數計算（與空單口徑對稱）
        if is_fut:
            point_val = _futures_point_value(sym)
            contracts = max(1, int(p["shares"]) // 1000)
            return (px - p["avg_cost"]) * point_val * contracts
        return (px - p["avg_cost"]) * p["shares"]

    def _calc_total_equity_unlocked(self) -> float:
        """精確淨值守恆口徑：總淨值 = 現金 + Σ 部位權益 − 穿倉欠款負債 (deficit_liability_twd)。"""
        return (
            self.cash
            + sum(self._calc_position_equity(sym, p) for sym, p in self.positions.items())
            - float(getattr(self, "deficit_liability_twd", 0.0))
        )

    def _credit_cash_unlocked(self, amount: float) -> None:
        """現金入帳時優先沖抵既有穿倉欠款 (deficit_liability_twd)，剩餘再計入可用現金。"""
        amt = float(amount)
        if amt <= 0.0:
            self.cash += amt
            return
        deficit = float(getattr(self, "deficit_liability_twd", 0.0))
        if deficit > 0.0:
            repay = min(deficit, amt)
            self.deficit_liability_twd = round(max(0.0, deficit - repay), 8)
            amt -= repay
        self.cash += amt

    def _apply_marks_unlocked(self, prices: Optional[Dict[str, float]]) -> None:
        if prices is None:
            return
        if not isinstance(prices, dict):
            raise ValueError("INVALID_MARK_PRICE: expected a symbol to price mapping")
        updates = {}
        for raw, price in prices.items():
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("INVALID_MARK_SYMBOL")
            symbol = raw.strip().removesuffix(".TWO").removesuffix(".TW")
            if symbol not in self.positions:
                continue
            if not self._positive_number(price):
                raise ValueError(f"INVALID_MARK_PRICE: {symbol}")
            if symbol in updates and updates[symbol] != float(price):
                raise ValueError(f"CONFLICTING_MARKS: {symbol}")
            updates[symbol] = float(price)
        if updates:
            # Validate the entire marked portfolio before publishing even one price.
            candidate = dict(self.positions)
            for symbol, price in updates.items():
                candidate[symbol] = {**candidate[symbol], "last_price": price}
            self._check_valuation({"positions": candidate, "cash": self.cash,
                                   "deficit_liability_twd": self.deficit_liability_twd})
            self.positions = candidate

    def update_mark_to_market(self, prices: Optional[Dict[str, float]] = None) -> float:
        """Apply observations together, then update the account's high-water mark."""
        with self._lock:
            self._apply_marks_unlocked(prices)
            current_equity = self._calc_total_equity_unlocked()
            if not math.isfinite(current_equity):
                raise ValueError("INVALID_ACCOUNT_EQUITY")
            if current_equity > self.high_water_mark:
                self.high_water_mark = current_equity
            return current_equity

    def get_circuit_breaker_status(self) -> Dict[str, Any]:
        with self._lock:
            total_equity = self._calc_total_equity_unlocked()
            if math.isfinite(total_equity) and total_equity > self.high_water_mark:
                self.high_water_mark = total_equity

            if not math.isfinite(total_equity) or not math.isfinite(self.high_water_mark):
                return {
                    "is_tripped": True,
                    "drawdown_pct": 100.0,
                    "high_water_mark": self.high_water_mark,
                    "current_equity": total_equity,
                    "reason": "INVALID_ACCOUNT_EQUITY: 帳戶淨值或高水位不是有限數值，禁止新增曝險"
                }

            if self.high_water_mark > 0:
                dd_pct = max(0.0, (self.high_water_mark - total_equity) / self.high_water_mark * 100.0)
            else:
                dd_pct = 0.0
            cb_limit = float(getattr(self, "drawdown_circuit_breaker_pct", 2.0))
            tripped = dd_pct >= cb_limit or float(getattr(self, "deficit_liability_twd", 0.0)) > 1e-9
            return {
                "is_tripped": tripped,
                "drawdown_pct": round(dd_pct, 2),
                "high_water_mark": round(self.high_water_mark, 2),
                "current_equity": round(total_equity, 2),
                "reason": (
                    f"帳戶尚有穿倉欠款 {self.deficit_liability_twd:,.2f} 元，禁止新增曝險"
                    if float(getattr(self, "deficit_liability_twd", 0.0)) > 1e-9
                    else (f"帳戶累計回撤達 {dd_pct:.2f}% (超過 {cb_limit:.1f}% 風控上限)" if tripped else "")
                )
            }

    # ── 台指期維持率 / 追繳 / 強制平倉 (2026-10-17 新增, 獨立探針 probe_oms) ──────
    #   缺口來源: docs/QUANT_AUDIT_2026-10-12.md:135「帳戶權益不含未實現損益；無強平、
    #   無追繳」。MTM 已在前一輪補上，這裡補上帳戶層級的維持率、追繳鎖與斷頭代沖銷。

    MARGIN_CALL_LEVEL_OK = "OK"
    MARGIN_CALL_LEVEL_CALL = "MARGIN_CALL"
    MARGIN_CALL_LEVEL_FORCED = "FORCED_LIQUIDATION"

    @staticmethod
    def _futures_contracts(sym: str, p: Dict[str, Any]) -> int:
        """部位口數（1 口 = 內部慣例 1,000 股）；現貨部位回 0。"""
        if not _is_futures(sym, p):
            return 0
        shares = p.get("shares")
        if not PaperBrokerClient._whole_units(shares) or shares % 1000:
            raise ValueError(f"INVALID_FUTURES_QUANTITY: {sym}")
        return int(shares) // 1000

    def get_margin_status(self, prices: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        """台指期帳戶層級維持率與追繳狀態（保證金商品專用，現貨不適用）。

        定義（TAIFEX 慣例，SSOT 在 core/trading_constants.py）：
          權益總值   = 帳戶權益（現金 + Σ 部位權益，含未實現損益）
          維持率     = 權益總值 / 未沖銷部位所需維持保證金 × 100%
          所需維持保證金 = Σ(原始保證金 × 75% × 口數)
        分級：≥100% OK；<100% MARGIN_CALL（追繳，禁止新增期貨曝險）；
              <25% FORCED_LIQUIDATION（斷頭代沖銷）。

        分子用「帳戶權益總值」而非僅保證金餘額：進場保證金已自現金扣除、又經
        _calc_position_equity 加回，故不會重複計算；現貨部位與未動用現金一併計入，
        與券商「權益總值」口徑一致，也讓追繳可用補繳/減倉解除（不會成為死結）。
        僅現貨帳戶（無任何期貨部位）回 applicable=False，不虛構維持率。
        """
        with self._lock:
            self._apply_marks_unlocked(prices)
            margin_deposit = 0.0
            unrealized = 0.0
            required = 0.0
            unpriced: List[str] = []
            per_position: List[Dict[str, Any]] = []
            for sym, p in self.positions.items():
                contracts = self._futures_contracts(sym, p)
                if contracts <= 0:
                    continue
                if (futures_initial_margin(sym) <= 0.0 or p.get("side") not in ("LONG", "SHORT")
                        or not all(self._positive_number(p.get(key))
                                   for key in ("last_price", "avg_cost", "margin_deposit"))):
                    # 保證金商品但 SSOT 查無基準（例如早期帳本遗留的非台指期商品）：
                    #   不得默默略過 —— 略過等於風控盲區；改以「無法計價」fail-closed，禁止新增期貨曝險。
                    unpriced.append(sym)
                    continue
                pos_equity = self._calc_position_equity(sym, p)
                pos_unrealized = self._calc_position_unrealized(sym, p)
                maint = futures_maintenance_margin(sym, contracts)
                margin_deposit += float(p.get("margin_deposit", 0.0))
                unrealized += pos_unrealized
                required += maint
                per_position.append({
                    "symbol": sym,
                    "contracts": contracts,
                    "side": str(p.get("side", "LONG")).upper(),
                    "equity_twd": round(pos_equity, 2),
                    "unrealized_pnl_twd": round(pos_unrealized, 2),
                    "maintenance_margin_twd": round(maint, 2),
                    "ratio_pct": pos_equity / maint * 100.0,
                    "below_liquidation_threshold": pos_equity < maint * FUTURES_FORCED_LIQUIDATION_RATIO,
                })

            applicable = required > 0.0 or bool(unpriced)
            account_equity = self._calc_total_equity_unlocked() if not unpriced else None
            if applicable and not unpriced and not math.isfinite(account_equity):
                raise ValueError("INVALID_ACCOUNT_EQUITY")
            ratio: Optional[float] = None
            if not applicable:
                call_level = self.MARGIN_CALL_LEVEL_OK
            elif unpriced:
                call_level = self.MARGIN_CALL_LEVEL_CALL
            else:
                ratio = account_equity / required
                if (account_equity < required * FUTURES_FORCED_LIQUIDATION_RATIO or
                        any(pos["below_liquidation_threshold"] for pos in per_position)):
                    call_level = self.MARGIN_CALL_LEVEL_FORCED
                elif ratio < FUTURES_MARGIN_CALL_RATIO:
                    call_level = self.MARGIN_CALL_LEVEL_CALL
                else:
                    call_level = self.MARGIN_CALL_LEVEL_OK

            return {
                "status": "DATA_UNAVAILABLE" if unpriced else "success",
                "applicable": applicable,
                "call_level": call_level,
                "maintenance_ratio_pct": ratio * 100.0 if ratio is not None else None,
                "account_equity_twd": round(account_equity, 2) if applicable and not unpriced else None,
                "futures_margin_deposit_twd": round(margin_deposit, 2),
                "futures_unrealized_pnl_twd": round(unrealized, 2),
                "maintenance_margin_required_twd": round(required, 2) if not unpriced else None,
                "margin_call_ratio_pct": FUTURES_MARGIN_CALL_RATIO * 100.0,
                "forced_liquidation_ratio_pct": FUTURES_FORCED_LIQUIDATION_RATIO * 100.0,
                "unpriced_margin_symbols": unpriced,
                "positions": per_position,
            }

    def _force_liquidate(self, sym: str, snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """以最新標記價強制平倉單一保證金部位（斷頭代沖銷）。

        現金永不為負：強平後若現金仍不足，現金歸零並在事件中明確記錄 deficit，
        不得留下負現金（與 submit_order 的「現金不得為負」不變量一致），也不得靜默
        吞掉超額虧損。
        """
        pos = self.positions.get(sym)
        if not pos:
            return {"symbol": sym, "skipped": "POSITION_GONE"}
        mark = float(pos.get("last_price", pos.get("avg_cost", 0.0)))
        contracts = self._futures_contracts(sym, pos)
        point_val = _futures_point_value(sym)
        side = str(pos.get("side", "LONG")).upper()
        comm = max(20.0, contracts * 50.0)
        # 依《期貨交易稅條例》第 2 條，股價類期貨買賣雙邊皆課徵 0.002% 期交稅（無論多空平倉）。
        tax = round(mark * point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
        released_margin = float(pos.get("margin_deposit", 0.0))
        avg = float(pos.get("avg_cost", 0.0))
        gross_pnl = (avg - mark) * point_val * contracts if side == "SHORT" \
            else (mark - avg) * point_val * contracts
        net_pnl = gross_pnl - comm - tax
        cash_before = self.cash
        net_delta = released_margin + net_pnl
        raw_cash = cash_before + net_delta
        if raw_cash < 0.0:
            self.cash = 0.0
            deficit = -raw_cash
            self.deficit_liability_twd = getattr(self, "deficit_liability_twd", 0.0) + deficit
        else:
            deficit = 0.0
            self.cash = cash_before
            self._credit_cash_unlocked(net_delta)
        self.realized_pnl_twd += net_pnl
        self.positions.pop(sym, None)
        settlements.apply_fill(
            self._open_trades, self.risk_gate.streak_gate, symbol=sym,
            action=OrderAction.BUY_TO_COVER if side == "SHORT" else OrderAction.SELL,
            remaining=0, notional=mark * point_val * contracts, fees=comm + tax,
            reason="MARGIN_LIQUIDATION",
        )
        if hasattr(self, "audit_journal"):
            self.audit_journal.append(
                event_type="FORCED_LIQUIDATION",
                order_id=f"LIQ-{sym}",
                symbol=sym,
                action="BUY_TO_COVER" if side == "SHORT" else "SELL",
                quantity=contracts * 1000,
                price=mark,
                cash_after=self.cash,
                realized_pnl_after=self.realized_pnl_twd,
                deficit_after=getattr(self, "deficit_liability_twd", 0.0),
                reason="FORCED_LIQUIDATION_MARGIN_25PCT",
            )
        return {
            "symbol": sym,
            "side": side,
            "contracts": contracts,
            "mark_price": mark,
            "maintenance_ratio_pct": (snapshot or {}).get("ratio_pct"),
            "released_margin_twd": round(released_margin, 2),
            "realized_pnl_twd": round(net_pnl, 2),
            "commission_twd": comm,
            "tax_twd": tax,
            "cash_before_twd": round(cash_before, 2),
            "cash_after_twd": round(self.cash, 2),
            "deficit_twd": round(deficit, 2),
            "reason": "FORCED_LIQUIDATION_MARGIN_25PCT",
        }

    def enforce_margin(self, prices: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        """追繳評估與斷頭代沖銷（保證金商品專用）。

        政策（與 TAIFEX 實務一致）：
          1. 帳戶維持率 < 25% 或「任一部位自身維持率 < 25%」→ 由維持率最低的部位開始
             強制平倉，直到兩者都不再跌破 25%，或已無期貨部位。
          2. 維持率 < 100% 但 ≥ 25% → 僅標記追繳（MARGIN_CALL），不自動平倉；此時
             submit_order 會擋掉新增期貨曝險，補繳（現金進帳）/平倉仍可執行。
          3. 現貨部位一律不受本機制影響：不斷頭、不因期貨追繳被拒單。
        回傳結構化事件，供風控告警與終端直接取用。
        """
        with self._lock:
            return self._enforce_margin_unlocked(prices)

    def _enforce_margin_unlocked(self, prices: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        status_before = self.get_margin_status(prices)
        if status_before["unpriced_margin_symbols"]:
            raise ValueError("MARGIN_DATA_UNAVAILABLE: " + ", ".join(status_before["unpriced_margin_symbols"]))
        if not status_before["applicable"]:
            return {
                "status": "success",
                "call_level": status_before["call_level"],
                "liquidations": [],
                "liquidated_count": 0,
                "reason": "NO_MARGIN_POSITION",
                "margin_status": status_before,
            }

        liquidations: List[Dict[str, Any]] = []
        while True:
            state = self.get_margin_status()
            if state["call_level"] != self.MARGIN_CALL_LEVEL_FORCED:
                break
            worst = min(state["positions"], key=lambda item: item["ratio_pct"])
            liquidations.append(self._force_liquidate(worst["symbol"], worst))
            if liquidations[-1].get("skipped"):
                # 部位被其他流程移除而無法平倉 → 不可無限迴圈；明確記錄後停止。
                break

        status_after = self.get_margin_status()
        return {
            "status": "success",
            "call_level": status_after["call_level"],
            "liquidations": liquidations,
            "liquidated_count": len(liquidations),
            "margin_status": status_after,
        }

    def snapshot_buy_capacity(self, symbol: str, reference: float, close: float) -> Dict[str, Any]:
        """Size a whole-lot cash buy at the demo close without placing a test order.

        For this single-price buy the size, exposure and cash constraints are
        monotone. Every other gate is independent of size. Keep a single locked
        view of the account throughout the search. Submit always rechecks it.
        """
        if is_foreign_currency_etf(symbol):
            raise ValueError("UNSUPPORTED_QUOTE_CURRENCY")
        if self.market_spec.code != "TWSE" or _is_futures(symbol, {}):
            raise ValueError("Snapshot sizing is only available for TWSE cash trades")
        with self._lock:
            reserved = self._get_reserved_resources()
            pos = self.positions.get(symbol, {})
            exposure = self._calc_position_notional(symbol, pos) if pos else 0.0
            cb = self.get_circuit_breaker_status()
            available = self.cash - reserved["cash"]
            if not math.isfinite(available) or not math.isfinite(cb["current_equity"]):
                raise ValueError("Invalid equity or cash balance")

            def check(lots: int) -> RiskGateResult:
                return self.risk_gate.evaluate_order(
                    symbol=symbol, action=OrderAction.BUY, price=close, quantity=lots * 1000,
                    cash_balance=max(0.0, available), account_equity=cb["current_equity"],
                    circuit_breaker_tripped=cb["is_tripped"], current_position_side=pos.get("side"),
                    current_position_value=exposure + reserved["position_value"].get(symbol, 0.0),
                    position_commission_rate=self.commission_rate * self.broker_discount,
                    minimum_commission_twd=BROKER_MIN_COMMISSION_TWD, is_futures_contract=False,
                    reference_price=reference, snapshot_close=close,
                )

            lo, hi = 0, self.risk_gate.max_single_lots + 1
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if check(mid).passed:
                    lo = mid
                else:
                    hi = mid
            return {"max_buy_lots": lo, "limiting_gate": check(hi).gate_code}

    def submit_order(
        self,
        symbol: str = "",
        action: str = "BUY",
        price: Optional[float] = None,
        lots: int = 1,
        order_type: str = "LMT",
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        code: Optional[str] = None,
        prev_close: Optional[float] = None,
        is_day_trade: Optional[bool] = None,
        order: Optional[Order] = None,
        shares: Optional[int] = None,
        snapshot_close: Optional[float] = None,
        request_id: Optional[str] = None,
        paper_session: Optional[str] = None,
        quote_date: Optional[str] = None,
        observed_close: Optional[float] = None,
    ) -> Dict[str, Any]:
        """One paper account lock covers duplicate detection, settlement and its receipt."""
        with self._lock:
            if paper_session is not None and paper_session != self.paper_session:
                raise ValueError("PAPER_SESSION_CHANGED")
            if request_id is not None:
                if order is not None or not isinstance(request_id, str) or not 1 <= len(request_id) <= 96:
                    raise ValueError("INVALID_REQUEST_ID")
                fields = (code or symbol, action, price, lots, shares, order_type, prev_close,
                          snapshot_close, quote_date, observed_close, is_day_trade, stop_loss, take_profit)
                if request_id in self._request_keys:
                    original, answer = self._request_keys[request_id]
                    if original != fields:
                        raise ValueError("PAPER_REQUEST_CONFLICT")
                    if answer is None:
                        raise ValueError("PAPER_RECEIPT_UNCONFIRMED")
                    return {**deepcopy(answer), "idempotent": True}
                # Preserve the reservation if settlement raises after a partial write.
                self._request_keys[request_id] = (fields, None)

            before = round(self.cash, 2)
            result = self._submit_order_unlocked(
                symbol=symbol, action=action, price=price, lots=lots, order_type=order_type,
                stop_loss=stop_loss, take_profit=take_profit, code=code, prev_close=prev_close,
                is_day_trade=is_day_trade, order=order, shares=shares, snapshot_close=snapshot_close,
            )
            oid = result["order_id"]
            if result.get("idempotent"):
                return {**result, **self._ticket_receipts.get(oid, {})}
            if oid in self.orders and quote_date is not None:
                after = round(self.cash, 2)
                receipt = {
                    "request_id": request_id,
                    "paper_session": self.paper_session,
                    "quote_date": quote_date,
                    "reference_price": prev_close,
                    "observed_close": observed_close,
                    "limit_price": None if order_type == "MKT" else price,
                    "execution_basis": "settled_close" if snapshot_close is not None else "staged_limit",
                    "cash_before_twd": before,
                    "cash_after_twd": after,
                    "cash_change_twd": round(after - before, 2),
                }
                self._ticket_receipts[oid] = receipt
                result.update(receipt)
            if request_id is not None:
                self._request_keys[request_id] = (fields, deepcopy(result))
            return deepcopy(result)

    def _submit_order_unlocked(
        self,
        symbol: str = "",
        action: str = "BUY",
        price: Optional[float] = None,
        lots: int = 1,
        order_type: str = "LMT",
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        code: Optional[str] = None,
        prev_close: Optional[float] = None,
        is_day_trade: Optional[bool] = None,
        order: Optional[Order] = None,
        shares: Optional[int] = None,
        snapshot_close: Optional[float] = None,
    ) -> Dict[str, Any]:
        if order is not None:
            clean_sym = order.stock_id.strip().removesuffix(".TWO").removesuffix(".TW")
            order.stock_id = clean_sym
            act_enum = order.action if isinstance(order.action, OrderAction) else OrderAction(str(order.action).upper())
            qty = order.quantity
            price = order.price
            oid = order.order_id
            if not isinstance(oid, str) or not oid.strip():
                raise ValueError("INVALID_ORDER_ID")
            previous = self.orders.get(oid)
            if previous is not None:
                if ((previous.stock_id, previous.action, previous.quantity, previous.price, previous.order_type,
                     previous.algo_type, previous.parent_order_id)
                        != (clean_sym, act_enum, qty, price, order.order_type, order.algo_type, order.parent_order_id)):
                    raise ValueError("DUPLICATE_ORDER_ID")
                return {**previous.to_dict(), "symbol": previous.stock_id, "simulated": True, "idempotent": True}
            if order.status != OrderStatus.PENDING or order.filled_quantity:
                raise ValueError("INVALID_INITIAL_ORDER_STATE")
            if not self._whole_units(qty):
                return self._reject_malformed_order(clean_sym, act_enum, price, "INVALID_QUANTITY: 請提供正整數股數")
            target_order = order
        else:
            target_sym = code or symbol
            clean_sym = target_sym.strip().removesuffix(".TWO").removesuffix(".TW") if isinstance(target_sym, str) else ""
            act_enum = OrderAction(action.upper())
            size = shares if shares is not None else lots
            if not self._whole_units(size):
                return self._reject_malformed_order(clean_sym, act_enum, price, "INVALID_QUANTITY: 請提供正整數股數或張數")
            qty = int(size) if shares is not None else int(size) * 1000
            ot_upper = str(order_type).upper()
            if ot_upper not in ("TWAP", "VWAP", "ICEBERG", "LMT", "MKT"):
                return self._reject_malformed_order(clean_sym, act_enum, price, "INVALID_ORDER_TYPE")
            if ot_upper in ("TWAP", "VWAP", "ICEBERG"):
                price_type = OrderPriceType.LMT
                algo_enum = ExecutionAlgoType(ot_upper)
            else:
                price_type = OrderPriceType(ot_upper)
                algo_enum = ExecutionAlgoType.DIRECT

            oid = f"TW-OMS-{uuid.uuid4().hex[:16].upper()}"
            if oid in self.orders:
                raise ValueError("ORDER_ID_COLLISION")
            received = market_now_str("%Y-%m-%d %H:%M:%S")
            target_order = Order(
                order_id=oid,
                created_at=received,
                updated_at=received,
                stock_id=clean_sym,
                action=act_enum,
                quantity=qty,
                price=price,
                order_type=price_type,
                algo_type=algo_enum,
                total_slices=5 if algo_enum in (ExecutionAlgoType.TWAP, ExecutionAlgoType.VWAP) else 1,
                status=OrderStatus.PENDING
            )
            if algo_enum == ExecutionAlgoType.TWAP:
                target_order.details["algo_strategy"] = "TWAP_UNIFORM_TIME_SLICING"
                target_order.details["interval_min"] = 3
                target_order.details["slice_lots"] = max(1, target_order.lots // 5)
            elif algo_enum == ExecutionAlgoType.VWAP:
                target_order.details["algo_strategy"] = "VWAP_VOLUME_PROFILE_SLICING"
                target_order.details["volume_curve"] = "U_SHAPE_TWSE_INTRADAY"
                target_order.details["slice_lots"] = max(1, target_order.lots // 5)
            elif algo_enum == ExecutionAlgoType.ICEBERG:
                target_order.details["algo_strategy"] = "ICEBERG_STEALTH_RESERVE"
                target_order.details["display_lots"] = 1
                target_order.details["hidden_lots"] = max(0, target_order.lots - 1)

        # 2026-10-12 修復(P1, 深度審計): 當沖稅率不得由「市價/限價」推斷 —— OrderPriceType
        #   是價格屬性, 與持倉期間無關。舊碼把每筆 MKT 賣單當當沖(0.15%), 低估稅負。
        #   改為顯式 opt-in(預設 False → 法定一般稅率 0.30%), 與 trading_constants /
        #   institutional_friction_engine 的 is_day_trade 慣例一致(同日買賣是否算當沖屬
        #   商品決策, 不由 order_type 猜測)。
        if not clean_sym:
            return self._reject_malformed_order(clean_sym, act_enum, price, "INVALID_SYMBOL")
        if not self._positive_number(price):
            return self._reject_malformed_order(clean_sym, act_enum, None, "INVALID_PRICE: 請提供有限正數價格")
        target_order.details["is_day_trade"] = bool(is_day_trade)

        parent_oid = getattr(target_order, "parent_order_id", None)
        reserved = self._get_reserved_resources(exclude_order_id=parent_oid)
        held = max(0, self.get_held_shares(clean_sym) - reserved["long_shares"].get(clean_sym, 0))
        held_short = max(0, self.get_held_short_shares(clean_sym) - reserved["short_shares"].get(clean_sym, 0))
        avail_cash = max(0.0, self.cash - reserved["cash"])
        pos_info = self.positions.get(clean_sym, {})
        short_margin = float(pos_info.get("margin_deposit", 0.0)) if pos_info.get("side") == "SHORT" else 0.0
        short_avg = float(pos_info.get("avg_cost", 0.0)) if pos_info.get("side") == "SHORT" else 0.0
        position_side = pos_info.get("side")
        if pos_info:
            current_position_value = self._calc_position_notional(clean_sym, pos_info)
        else:
            current_position_value = 0.0
        current_position_value += reserved["position_value"].get(clean_sym, 0.0)

        cb_status = self.get_circuit_breaker_status()
        if not math.isfinite(self.cash) or not math.isfinite(cb_status["current_equity"]):
            risk_res = RiskGateResult(
                False,
                price,
                "INVALID_ACCOUNT_EQUITY: 帳戶現金或淨值不是有限數值，拒絕委託",
                "REJECT_INVALID_CAPITAL"
            )
            target_order.price = price
            self.orders[oid] = target_order
            OrderStateMachine.transition(target_order, OrderStatus.REJECTED, reason=risk_res.reason)
            self._log_audit_event(
                event_type="ORDER_REJECTED",
                order_id=oid,
                symbol=clean_sym,
                action=act_enum.value,
                quantity=qty,
                price=price,
                reason=risk_res.reason,
            )
            return {
                "order_id": oid,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": act_enum.value,
                "price": price,
                "quantity": qty,
                "lots": qty // 1000,
                "error_reason": risk_res.reason,
                "simulated": True
            }

        # 1-00. 穿倉欠款鎖：存在未償還 deficit_liability_twd 時，嚴禁新增開倉（僅允許平倉減險抵債）
        if act_enum in (OrderAction.BUY, OrderAction.SHORT_SELL) and float(getattr(self, "deficit_liability_twd", 0.0)) > 1e-9:
            reject_reason = (
                f"ACCOUNT_DEFICIT_LIABILITY: 帳戶尚有穿倉欠款 {self.deficit_liability_twd:,.2f} 元，"
                f"禁止建立新倉（僅允許平倉減險優先償債）"
            )
            target_order.price = price
            self.orders[oid] = target_order
            OrderStateMachine.transition(target_order, OrderStatus.REJECTED, reason=reject_reason)
            self._log_audit_event(
                event_type="ORDER_REJECTED",
                order_id=oid,
                symbol=clean_sym,
                action=act_enum.value,
                quantity=qty,
                price=price,
                reason=reject_reason,
            )
            return {
                "order_id": oid,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": act_enum.value,
                "price": price,
                "quantity": qty,
                "lots": qty // 1000,
                "error_reason": reject_reason,
                "simulated": True
            }

        # 1-0. 期貨追繳鎖：維持率 < 100% 時禁止新增期貨曝險（平倉/回補不受限）。
        #   2026-10-17 新增(獨立探針 probe_oms): 沒有這道鎖，帳戶已觸追繳線仍可繼續加槓桿，
        #   維持率只會愈開愈低。現貨部位不受期貨保證金狀態影響（保證金商品専用）。
        if act_enum in (OrderAction.BUY, OrderAction.SHORT_SELL) and _is_futures(
            clean_sym, target_order.details
        ):
            margin_state = self.get_margin_status()
            if margin_state["applicable"] and margin_state["call_level"] != self.MARGIN_CALL_LEVEL_OK:
                # 維持率可能為 None（僅存在無法計價的保證金部位）——不得直接格式化，
                #   否則這道鎖自己會擲 TypeError，讓 fail-closed 變成 500。
                if margin_state["maintenance_ratio_pct"] is None:
                    detail = f"無法計價之保證金部位 {margin_state.get('unpriced_margin_symbols')}"
                elif any(row["below_liquidation_threshold"] for row in margin_state["positions"]):
                    detail = "部位維持率低於強制平倉門檻"
                else:
                    detail = (
                        f"維持率 {margin_state['maintenance_ratio_pct']:.2f}%"
                        f"低於追繳線 {margin_state['margin_call_ratio_pct']:.0f}%（追繳狀態）"
                    )
                reject_reason = (
                    f"MARGIN_CALL: 台指期{detail}，"
                    f"禁止新增期貨部位；請先補足保證金或自行平倉"
                )
                target_order.price = price
                self.orders[oid] = target_order
                OrderStateMachine.transition(target_order, OrderStatus.REJECTED, reason=reject_reason)
                self._log_audit_event(
                    event_type="ORDER_REJECTED",
                    order_id=oid,
                    symbol=clean_sym,
                    action=act_enum.value,
                    quantity=qty,
                    price=price,
                    reason=reject_reason,
                )
                return {
                    "order_id": oid,
                    "status": OrderStatus.REJECTED.value,
                    "symbol": clean_sym,
                    "action": act_enum.value,
                    "price": price,
                    "quantity": qty,
                    "lots": qty // 1000,
                    "error_reason": reject_reason,
                    "simulated": True
                }

        # 1. 前置風控評估
        _eff_comm_rate = (
            self.market_spec.commission_rate
            if self.market_spec.code != "TWSE"
            else (self.commission_rate * self.broker_discount)
        )
        _eff_min_comm = (
            self.market_spec.min_commission
            if self.market_spec.code != "TWSE"
            else BROKER_MIN_COMMISSION_TWD
        )
        risk_res = self.risk_gate.evaluate_order(
            symbol=clean_sym,
            action=act_enum,
            price=price,
            quantity=qty,
            held_shares=held,
            cash_balance=avail_cash,
            stop_loss=stop_loss,
            take_profit=take_profit,
            circuit_breaker_tripped=cb_status["is_tripped"],
            is_flow_veto_triggered=bool(target_order.details.get("is_flow_veto_triggered", False)),
            veto_reason=str(target_order.details.get("flow_veto_reason", "")),
            vpin_toxicity=target_order.details.get("vpin_toxicity"),
            details=target_order.details,
            held_short_shares=held_short,
            short_margin_deposit=short_margin,
            short_avg_cost=short_avg,
            account_equity=cb_status["current_equity"],
            current_position_value=current_position_value,
            current_position_side=position_side,
            position_commission_rate=_eff_comm_rate,
            minimum_commission_twd=_eff_min_comm,
            # 2026-10-17 (SSOT 一致性): 風控必須與撮合/維持率引擎對「是否期貨」有一致認定，
            #   否則 asset_class=TAIFEX_FUTURE 但代號不在 SSOT 的商品會被當現貨套 20% 敞口上限
            #   （拒絕理由誤導），也讓 UNKNOWN_FUTURES_MARGIN 的 fail-closed 永遠到不了。
            is_futures_contract=_is_futures(clean_sym, target_order.details),
            reference_price=prev_close,
            snapshot_close=snapshot_close,
        )

        if self.market_spec.code == "TWSE" and is_foreign_currency_etf(clean_sym):
            risk_res = RiskGateResult(
                False, price, "UNSUPPORTED_QUOTE_CURRENCY: 新台幣模擬帳戶無法結算外幣 ETF",
                "REJECT_UNSUPPORTED_QUOTE_CURRENCY",
            )
        target_order.price = risk_res.snapped_price
        self.orders[oid] = target_order

        if not risk_res.passed:
            OrderStateMachine.transition(target_order, OrderStatus.REJECTED, reason=risk_res.reason)
            if hasattr(self, "audit_journal"):
                self.audit_journal.append(
                    event_type="ORDER_REJECTED",
                    order_id=oid,
                    symbol=clean_sym,
                    action=act_enum.value,
                    quantity=qty,
                    price=risk_res.snapped_price,
                    cash_after=self.cash,
                    realized_pnl_after=self.realized_pnl_twd,
                    deficit_after=getattr(self, "deficit_liability_twd", 0.0),
                    reason=risk_res.reason,
                )
            return {
                "order_id": oid,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": act_enum.value,
                "price": risk_res.snapped_price,
                "quantity": qty,
                "lots": qty // 1000,
                "error_reason": risk_res.reason,
                "simulated": True
            }

        # 2. 通過風控，轉移至 SUBMITTED 並在模擬盤內撮合
        OrderStateMachine.transition(target_order, OrderStatus.SUBMITTED)
        if target_order.algo_type == ExecutionAlgoType.DIRECT or getattr(target_order, "parent_order_id", None):
            # 子單切片 (parent_order_id 非空) 已是單一限價單，直接撮合；僅「母單層級」演算法單才進入掛單等待
            if not self._execute_paper_match(target_order):
                if hasattr(self, "audit_journal"):
                    self.audit_journal.append(
                        event_type="ORDER_REJECTED",
                        order_id=oid,
                        symbol=clean_sym,
                        action=act_enum.value,
                        quantity=qty,
                        price=target_order.price,
                        cash_after=self.cash,
                        realized_pnl_after=self.realized_pnl_twd,
                        deficit_after=getattr(self, "deficit_liability_twd", 0.0),
                        reason=getattr(target_order, "error_reason", "REJECTED_AT_MATCH"),
                    )
                return {
                    "order_id": oid,
                    "status": OrderStatus.REJECTED.value,
                    "symbol": clean_sym,
                    "action": act_enum.value,
                    "price": target_order.price,
                    "quantity": qty,
                    "lots": qty // 1000,
                    "error_reason": getattr(target_order, "error_reason", "REJECTED_AT_MATCH"),
                    "simulated": True
                }
            fill_px = target_order.filled_price
            fill_qty = target_order.filled_quantity
            comm = target_order.commission_twd
            tax = target_order.tax_twd
            msg = "Order executed and settled on institutional paper gateway."
            if hasattr(self, "audit_journal"):
                self.audit_journal.append(
                    event_type="ORDER_FILLED",
                    order_id=oid,
                    symbol=clean_sym,
                    action=act_enum.value,
                    quantity=fill_qty,
                    price=fill_px,
                    cash_after=self.cash,
                    realized_pnl_after=self.realized_pnl_twd,
                    deficit_after=getattr(self, "deficit_liability_twd", 0.0),
                    reason=msg,
                )
        else:
            fill_px = 0.0
            fill_qty = 0
            comm = 0.0
            tax = 0.0
            msg = f"Algo order {target_order.algo_type.value} submitted and working in simulated order book."

        return {
            "order_id": oid,
            "status": target_order.status.value,
            "symbol": clean_sym,
            "action": act_enum.value,
            "price": fill_px if fill_px > 0 else target_order.price,
            "quantity": qty,
            "lots": qty // 1000,
            "order_type": target_order.order_type.value,
            "algo_type": target_order.algo_type.value,
            "details": target_order.details,
            "filled_quantity": fill_qty,
            "commission_twd": comm,
            "tax_twd": tax,
            "simulated": True,
            "message": msg
        }

    @staticmethod
    def _positive_number(value):
        try:
            return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value) and value > 0
        except (TypeError, OverflowError, ValueError):
            return False

    @classmethod
    def _whole_units(cls, value):
        return cls._positive_number(value) and int(value) == value and value <= 2**53 - 1

    def _reject_malformed_order(
        self,
        clean_sym: str,
        act_enum: OrderAction,
        price: Any,
        reason: str
    ) -> Dict[str, Any]:
        """解析階段即不合法（非有限股數等）→ 結構化拒單，不建單、不動帳。

        2026-10-17 修復(獨立探針 probe_oms): 這類輸入過去以 ValueError/OverflowError
        逃出 submit_order，呼叫端（API/FastAPI）只能得到 500，拿不到拒單原因。
        """
        oid = f"TW-OMS-REJECTED-{uuid.uuid4().hex[:8].upper()}"
        self._log_audit_event(
            event_type="ORDER_REJECTED",
            order_id=oid,
            symbol=clean_sym,
            action=act_enum.value,
            quantity=0,
            price=price,
            reason=reason,
        )
        return {
            "order_id": oid,
            "status": OrderStatus.REJECTED.value,
            "symbol": clean_sym,
            "action": act_enum.value,
            "price": price,
            "quantity": 0,
            "lots": 0,
            "error_reason": reason,
            "simulated": True
        }

    @staticmethod
    def _order_exposure(sym: str, price: float, quantity: int) -> float:
        """委託名目曝險：期貨以契約乘數計（點值 × 口數），現貨為價 × 股數。

        2026-10-17 修復(獨立探針 probe_oms): 撮合層舊碼一律用 `price × quantity` 檢查
        單一標的上限，但期貨的 quantity 是「口數 × 1000」的內部慣例，1 口 TXF 會被
        算成 20,000 × 1,000 = 2,000 萬（真實名目為 20,000 × 200 = 400 萬，高估 5 倍），
        連正常避險空單都被 20% 上限誤拒。
        """
        if _is_futures(sym):
            point_val = _futures_point_value(sym)
            contracts = max(1, int(quantity) // 1000)
            return float(price) * point_val * contracts
        return float(price) * int(quantity)

    def _execute_paper_match(self, order: Order) -> bool:
        """本機撮合成交與金流計算。現金不足時拒單（不得出現負現金）。

        2026-10-11 修復(P0-3, 深度審計): 冪等性缺口 —— 舊碼對同一 Order 物件重複呼叫
        會「二次結算」：現金再扣一次、持倉再加碼一次、已實現損益再算一次（重放攻擊式
        雙重成交）。補上終態守門：若訂單已處於 FILLED / REJECTED / CANCELLED 等終態，
        直接略過結算並回傳既有結果（與 OrderStateMachine 終態不可重入原則一致）。
        """
        # 冪等守門：終態訂單不得再次結算（防止重放雙重成交）
        if order.status in (OrderStatus.FILLED, OrderStatus.REJECTED, OrderStatus.CANCELLED):
            return order.status == OrderStatus.FILLED
        if order.action in (OrderAction.BUY, OrderAction.SHORT_SELL) and float(getattr(self, "deficit_liability_twd", 0.0)) > 1e-9:
            OrderStateMachine.transition(
                order, OrderStatus.REJECTED,
                reason=f"ACCOUNT_DEFICIT_LIABILITY_AT_MATCH: 帳戶尚有穿倉欠款 {self.deficit_liability_twd:,.2f} 元，拒絕建立新倉"
            )
            return False
        order.stock_id = order.stock_id.replace(".TWO", "").replace(".TW", "").strip()
        opening = order.stock_id not in self.positions
        size_multiplier = 1.
        gate = self.risk_gate.streak_gate
        if gate is not None and order.action in (OrderAction.BUY, OrderAction.SHORT_SELL):
            # A resting entry can outlive another position's losing close.
            limit = gate.evaluate_streak_risk(order.stock_id, order.action)
            if limit["blocked"]:
                OrderStateMachine.transition(order, OrderStatus.REJECTED, reason=limit["reason"])
                return False
            size_multiplier = limit["size_multiplier"]
            if size_multiplier < 1. and (
                order.quantity > max(1, int(self.risk_gate.max_single_lots * size_multiplier)) * 1000
                or self._order_exposure(order.stock_id, order.price, order.quantity) >
                    self.risk_gate.max_notional_twd * size_multiplier
            ):
                OrderStateMachine.transition(order, OrderStatus.REJECTED, reason="LOSS_SIZE_LIMIT_AT_MATCH")
                return False
        notional = order.price * order.quantity
        if self.market_spec.code != "TWSE":
            from core.market_spec import evaluate_cross_market_cost
            _ms_quote = evaluate_cross_market_cost(
                market=self.market_spec.code,
                price=order.price,
                shares=order.quantity,
                is_sell=(order.action in (OrderAction.SELL, OrderAction.SHORT_SELL)),
                is_etf=bool(order.details.get("is_etf", False)),
                is_day_trade=bool(order.details.get("is_day_trade", False)),
                is_maker=bool(order.details.get("is_maker", False)),
            )
            comm = float(_ms_quote["commission"])
            _ms_tax_levy = float(_ms_quote["tax"]) + float(_ms_quote["levy"])
        else:
            comm = settlements.twse_charge(notional, self.commission_rate * self.broker_discount, BROKER_MIN_COMMISSION_TWD)
            _ms_tax_levy = None

        if order.action == OrderAction.BUY:
            existing_pos = self.positions.get(order.stock_id)
            if existing_pos and existing_pos.get("side") == "SHORT" and existing_pos.get("shares", 0) > 0:
                OrderStateMachine.transition(
                    order, OrderStatus.REJECTED,
                    reason=f"SHORT_POSITION_CONFLICT: {order.stock_id} 尚有空頭部位 {existing_pos['shares']:,} 股，平倉請使用 BUY_TO_COVER")
                return False
            # 2026-10-17 修復(獨立探針 probe_oms): 期貨多單是保證金交易 —— 舊碼沿用現貨
            #   `notional + comm`，1 口 TXF 會索價 2,001 萬現金、收 17,100 手續費（同口數
            #   空單只收 50），且部位沒有保證金欄位，get_account_summary 把它估值成 2,000 萬。
            #   改為與 SHORT_SELL 同口徑：保證金 + 每口手續費，買進無交易稅。
            tax = float(_ms_tax_levy) if _ms_tax_levy is not None else 0.0
            is_fut_order = _is_futures(order.stock_id, order.details)
            if is_fut_order:
                contracts = max(1, order.quantity // 1000)
                margin_req = futures_initial_margin(order.stock_id) * contracts
                if margin_req <= 0.0:
                    # 2026-10-17 (SSOT fail-closed): 保證金基準查無此商品時不得以 0 建倉 ——
                    #   否則部位會沒有 margin_deposit，維持率／追繳／斷頭全部失效（風控盲區）。
                    OrderStateMachine.transition(
                        order, OrderStatus.REJECTED,
                        reason=f"UNKNOWN_FUTURES_MARGIN_AT_MATCH: 無法對 {order.stock_id} 取得原始保證金基準 (SSOT)，拒絕建倉")
                    return False
                comm = max(20.0, contracts * 50.0)
                point_val = _futures_point_value(order.stock_id)
                # 依《期貨交易稅條例》第 2 條，期貨買賣雙邊課徵 0.002% 期交稅
                tax = round(order.price * point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
                total_cost = margin_req + comm + tax
            else:
                margin_req = 0.0
                total_cost = notional + comm + tax
            if total_cost > self.cash:
                OrderStateMachine.transition(
                    order, OrderStatus.REJECTED,
                    reason=f"INSUFFICIENT_CASH_AT_MATCH: 需 {total_cost:,.0f} 元，"
                           f"可用 {self.cash:,.0f} 元")
                return False
            pos = existing_pos or {"shares": 0, "avg_cost": 0.0}
            account_equity = self.get_circuit_breaker_status()["current_equity"]
            max_position_value = max(0.0, account_equity * self.risk_gate.max_single_position_pct * size_multiplier)
            current_value = self._calc_position_notional(order.stock_id, pos) if existing_pos else 0.0
            # 2026-10-17 修復(獨立探針 probe_oms): 單一標的 20% 曝險上限只約束現貨部位；
            #   期貨為保證金交易（1 口 TXF 名目即 400 萬，遠高於一般帳戶淨值 20%），
            #   套用同一上限會把合法避險多單全部誤拒，改由保證金充足性與單筆名目上限把關。
            #   曝險一律走 _order_exposure（契約乘數），不再用 price × quantity 高估 5 倍。
            projected_position_cost = current_value + self._order_exposure(
                order.stock_id, order.price, order.quantity
            ) + comm + tax
            permitted_qty = 0
            if math.isfinite(account_equity) and (
                is_fut_order or projected_position_cost <= max_position_value
            ):
                permitted_qty = order.quantity
            if order.quantity > permitted_qty:
                OrderStateMachine.transition(
                    order,
                    OrderStatus.REJECTED,
                    reason=f"POSITION_LIMIT_EXCEEDED_AT_MATCH: 可新增 {permitted_qty:,} 股，委託 {order.quantity:,} 股"
                )
                return False
            self.cash -= total_cost
            if is_fut_order:
                # 期貨進場手續費與雙邊期交稅皆於發生時認列，確保 Δequity == realized_pnl + unrealized_pnl 精確守恆。
                self.realized_pnl_twd -= (comm + tax)

            new_shares = pos["shares"] + order.quantity
            if is_fut_order:
                # 期貨 avg_cost 為進場點數（不含保證金/費用）—— MTM 由 _calc_position_equity /
                #   _calc_position_unrealized 以點值 × 口數計算，兩邊必須同口徑。
                new_cost = ((pos["shares"] * pos["avg_cost"]) + order.price * order.quantity) / new_shares
            else:
                new_cost = ((pos["shares"] * pos["avg_cost"]) + total_cost) / new_shares
            new_pos = {
                "shares": new_shares,
                "lots": new_shares // 1000,
                "avg_cost": round(new_cost, 8),
                "last_price": order.price,
                "side": "LONG"
            }
            if is_fut_order:
                new_pos["margin_deposit"] = float(pos.get("margin_deposit", 0.0)) + margin_req
                new_pos["asset_class"] = "TAIFEX_FUTURE"
            self.positions[order.stock_id] = new_pos
        elif order.action == OrderAction.SHORT_SELL:
            existing_pos = self.positions.get(order.stock_id)
            if existing_pos and existing_pos.get("side") == "LONG" and int(existing_pos.get("shares", 0)) > 0:
                OrderStateMachine.transition(
                    order,
                    OrderStatus.REJECTED,
                    reason=f"POSITION_CONFLICT: {order.stock_id} 已有多頭持倉，不可用 SHORT_SELL 覆寫"
                )
                return False
            # 2026-10-13 P1 閉環: 融券/期貨放空微觀結構 (保證金扣款 + 賣出交易稅)
            is_future = _is_futures(order.stock_id, order.details)
            if is_future:
                contracts = max(1, order.quantity // 1000)
                margin_req = futures_initial_margin(order.stock_id) * contracts
                if margin_req <= 0.0:
                    # 見上：無保證金基準的期貨部位會讓維持率機制失效，一律 fail-closed。
                    OrderStateMachine.transition(
                        order, OrderStatus.REJECTED,
                        reason=f"UNKNOWN_FUTURES_MARGIN_AT_MATCH: 無法對 {order.stock_id} 取得原始保證金基準 (SSOT)，拒絕建倉")
                    return False
                comm = max(20.0, contracts * 50.0)
                point_val = _futures_point_value(order.stock_id)
                tax = round(order.price * point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)  # 期交稅 (SSOT)
            else:
                if not self.market_spec.odd_lot_short_allowed and (order.quantity <= 0 or order.quantity % 1000 != 0):
                    OrderStateMachine.transition(
                        order,
                        OrderStatus.REJECTED,
                        reason=f"ODD_LOT_SHORT_PROHIBITED_AT_MATCH: 放空股數必須為 1,000 股整倍數 (實際 {order.quantity})"
                    )
                    return False
                if _ms_tax_levy is not None:
                    tax = float(_ms_tax_levy)
                else:
                    tax_rate = _ssot_sell_tax_rate(code=order.stock_id, is_day_trade=False)
                    tax = settlements.twse_charge(notional, tax_rate)
                margin_req = notional * 0.90
            total_cash_required = margin_req + comm + tax
            if existing_pos and existing_pos.get("side") == "SHORT":
                current_short_notional = self._calc_position_notional(order.stock_id, existing_pos)
            else:
                current_short_notional = 0.0
            account_equity = self.get_circuit_breaker_status()["current_equity"]
            if not math.isfinite(account_equity):
                OrderStateMachine.transition(
                    order,
                    OrderStatus.REJECTED,
                    reason="INVALID_ACCOUNT_EQUITY_AT_MATCH: 帳戶淨值不是有限數值，拒絕建立空頭部位"
                )
                return False
            # 2026-10-17 修復(獨立探針 probe_oms): 20% 單一標的曝險上限只約束現貨；期貨
            #   空單以保證金/名目上限管制，且曝險須用契約乘數（見 _order_exposure）。
            if not is_future:
                order_exposure = self._order_exposure(
                    order.stock_id, order.price, order.quantity
                )
                if current_short_notional + order_exposure > account_equity * self.risk_gate.max_single_position_pct * size_multiplier:
                    OrderStateMachine.transition(
                        order,
                        OrderStatus.REJECTED,
                        reason="POSITION_LIMIT_EXCEEDED_AT_MATCH: 空頭標的曝險超過帳戶淨值 20% 上限"
                    )
                    return False
            if total_cash_required > self.cash:
                OrderStateMachine.transition(
                    order, OrderStatus.REJECTED,
                    reason=f"INSUFFICIENT_MARGIN_AT_MATCH: 需保證金與稅費 {total_cash_required:,.0f} 元，"
                           f"可用 {self.cash:,.0f} 元")
                return False
            # 扣除保證金與交易稅費；無論現股融券或期貨，開倉 avg_cost 均不含手續費與稅，
            # 故一律於開倉時計入 realized_pnl_twd，確保 Δequity == realized_pnl + unrealized_pnl 嚴格守恆。
            self.cash -= total_cash_required
            self.realized_pnl_twd -= (comm + tax)
            pos = self.positions.get(order.stock_id, {"shares": 0, "avg_cost": 0.0, "margin_deposit": 0.0, "side": "SHORT"})
            new_shares = pos["shares"] + order.quantity
            new_margin = pos.get("margin_deposit", 0.0) + margin_req
            new_cost = ((pos["shares"] * pos["avg_cost"]) + notional) / new_shares
            self.positions[order.stock_id] = {
                "shares": new_shares,
                "lots": new_shares // 1000,
                "avg_cost": round(new_cost, 8),
                "last_price": order.price,
                "margin_deposit": new_margin,
                "side": "SHORT",
                "asset_class": "TAIFEX_FUTURE" if is_future else "EQUITY"
            }
        elif order.action == OrderAction.BUY_TO_COVER:
            # 2026-10-13 P1 閉環: 融券買進回補平空 (釋放 90% 保證金 + 結算空頭價差損益)
            pos = self.positions.get(order.stock_id)
            if pos and pos.get("side") == "LONG":
                OrderStateMachine.transition(
                    order,
                    OrderStatus.REJECTED,
                    reason=f"POSITION_SIDE_MISMATCH: {order.stock_id} 為多頭，回補單不得改寫多頭持倉"
                )
                return False
            tax = float(_ms_tax_levy) if _ms_tax_levy is not None else 0.0
            pos = self.positions.get(order.stock_id)
            if not pos or pos.get("side") != "SHORT" or pos["shares"] < order.quantity:
                OrderStateMachine.transition(
                    order, OrderStatus.REJECTED,
                    reason=f"NO_SHORT_POSITION_TO_COVER: 當前融券部位不足以回補 {order.quantity:,} 股")
                return False
            is_future = _is_futures(order.stock_id, pos)
            if order.quantity <= 0 or ((not self.market_spec.odd_lot_short_allowed or is_future) and order.quantity % 1000 != 0):
                OrderStateMachine.transition(
                    order,
                    OrderStatus.REJECTED,
                    reason=(
                        f"ODD_LOT_SHORT_COVER_PROHIBITED_AT_MATCH: 融券/期貨回補必須為 1,000 股整倍數 "
                        f"(實際 {order.quantity})"
                    ),
                )
                return False
            cover_ratio = order.quantity / pos["shares"]
            released_margin = pos.get("margin_deposit", 0.0) * cover_ratio
            if is_future:
                if order.quantity <= 0 or order.quantity % 1000 != 0:
                    OrderStateMachine.transition(
                        order,
                        OrderStatus.REJECTED,
                        reason=f"INVALID_FUTURES_CONTRACT_QTY: 期貨回補必須為 1,000 股/口整數倍 (實際 {order.quantity})",
                    )
                    return False
                contracts = order.quantity // 1000
                comm = max(20.0, contracts * 50.0)
                point_val = _futures_point_value(order.stock_id)
                # 依《期貨交易稅條例》第 2 條，期貨買進平倉亦課徵 0.002% 期交稅
                tax = round(order.price * point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
                gross_pnl = (pos["avg_cost"] - order.price) * point_val * contracts
            else:
                gross_pnl = (pos["avg_cost"] - order.price) * order.quantity
            net_pnl = gross_pnl - comm - tax
            if self.cash + released_margin + net_pnl < 0:
                OrderStateMachine.transition(
                    order, OrderStatus.REJECTED,
                    reason=f"INSUFFICIENT_CASH_TO_COVER_AT_MATCH: 結算後現金不足")
                return False
            # 歸還保證金並計入損益至可用現金（若有既有穿倉欠款則優先償還）
            self._credit_cash_unlocked(released_margin + net_pnl)
            self.realized_pnl_twd += net_pnl
            rem_shares = pos["shares"] - order.quantity
            if rem_shares > 0:
                self.positions[order.stock_id] = {
                    "shares": rem_shares,
                    "lots": rem_shares // 1000,
                    "avg_cost": pos["avg_cost"],
                    "last_price": order.price,
                    "margin_deposit": pos.get("margin_deposit", 0.0) - released_margin,
                    "side": "SHORT",
                    "asset_class": pos.get("asset_class", "EQUITY")
                }
            else:
                self.positions.pop(order.stock_id, None)
        else: # SELL (現股多頭賣出平倉)
            # 2026-10-11 (P3 SSOT): 賣出證交稅一律查單一事實來源，依 ETF 前綴 '00' 自動判定
            #   0.1% 或一般個股 0.3%（當沖另依 is_day_trade 取 0.15%），與
            #   institutional_friction_engine / broker_shioaji 權威表一致。
            # 2026-10-12 修復(P1, 深度審計): 當沖與否改讀顯式標記(submit_order 寫入
            #   order.details["is_day_trade"]), 不得由 OrderPriceType(價格屬性) 推斷。
            # 2026-10-17 修復(獨立探針 probe_oms): 結算層自我守衛 —— 舊碼此分支完全不檢查
            #   庫存就 `self.cash += net_proceeds`，任何繞過前置風控的呼叫點（直接呼叫
            #   _execute_paper_match，或未來新增的呼叫端）都能「無中生有賣出」並增加現金，
            #   破壞資產守恆（現金 + 部位 ≠ 初始資本 − 費用）。風控層的 NAKED_SHORT 攔截
            #   不能取代結算層：結算層是最後一道，必須自己也 fail-closed。
            _pos = self.positions.get(order.stock_id)
            held_for_sell = 0
            if _pos and _pos.get("side", "LONG") != "SHORT":
                held_for_sell = int(_pos.get("shares", 0))
            if held_for_sell < order.quantity:
                OrderStateMachine.transition(
                    order,
                    OrderStatus.REJECTED,
                    reason=f"NAKED_SHORT_PROHIBITED_AT_MATCH: 結算層持股 {held_for_sell:,} 股，"
                           f"不足以賣出 {order.quantity:,} 股，拒絕結算"
                )
                return False
            if _pos is not None and _is_futures(order.stock_id, _pos):
                if order.quantity <= 0 or order.quantity % 1000 != 0:
                    OrderStateMachine.transition(
                        order,
                        OrderStatus.REJECTED,
                        reason=f"INVALID_FUTURES_CONTRACT_QTY: 期貨多單平倉必須為 1,000 股/口整數倍 (實際 {order.quantity})",
                    )
                    return False
                contracts = order.quantity // 1000
                point_val = _futures_point_value(order.stock_id)
                comm = max(20.0, contracts * 50.0)
                tax = round(order.price * point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
                held = max(1, int(_pos["shares"]))
                released_margin = float(_pos.get("margin_deposit", 0.0)) * (order.quantity / held)
                net_pnl = (order.price - float(_pos["avg_cost"])) * point_val * contracts - comm - tax
                if self.cash + released_margin + net_pnl < 0:
                    OrderStateMachine.transition(
                        order,
                        OrderStatus.REJECTED,
                        reason="INSUFFICIENT_CASH_TO_CLOSE_FUTURES: 期貨平倉結算後現金將為負值",
                    )
                    return False
                self._credit_cash_unlocked(released_margin + net_pnl)
                self.realized_pnl_twd += net_pnl
                rem_shares = held - order.quantity
                if rem_shares > 0:
                    self.positions[order.stock_id] = {
                        "shares": rem_shares,
                        "lots": rem_shares // 1000,
                        "avg_cost": _pos["avg_cost"],
                        "last_price": order.price,
                        "side": "LONG",
                        "margin_deposit": max(0.0, float(_pos.get("margin_deposit", 0.0)) - released_margin),
                        "asset_class": "TAIFEX_FUTURE"
                    }
                else:
                    self.positions.pop(order.stock_id, None)
            else:
                if _ms_tax_levy is not None:
                    tax = float(_ms_tax_levy)
                else:
                    _is_day_trade = bool(order.details.get("is_day_trade", False))
                    tax_rate = _ssot_sell_tax_rate(code=order.stock_id, is_day_trade=_is_day_trade)
                    tax = settlements.twse_charge(notional, tax_rate)
                net_proceeds = notional - comm - tax
                self._credit_cash_unlocked(net_proceeds)

                pos = _pos if _pos else {"shares": 0, "avg_cost": 0.0}
                rem_shares = max(0, pos["shares"] - order.quantity)
                pnl = (order.price - pos["avg_cost"]) * order.quantity - comm - tax
                self.realized_pnl_twd += pnl

                if rem_shares > 0:
                    self.positions[order.stock_id] = {
                        "shares": rem_shares,
                        "lots": rem_shares // 1000,
                        "avg_cost": pos["avg_cost"],
                        "last_price": order.price,
                        "side": pos.get("side", "LONG")
                    }
                else:
                    self.positions.pop(order.stock_id, None)

        OrderStateMachine.transition(
            order=order,
            new_status=OrderStatus.FILLED,
            filled_qty=order.quantity,
            avg_price=order.price,
            commission=comm,
            tax=tax
        )
        settlements.apply_fill(
            self._open_trades, gate, symbol=order.stock_id, action=order.action, new=opening,
            remaining=self.positions.get(order.stock_id, {}).get("shares", 0),
            notional=self._order_exposure(order.stock_id, order.price, order.quantity),
            fees=comm + tax,
        )
        return True

    def get_positions(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return deepcopy(self.positions)

    def get_session_summary(self) -> Dict[str, Any]:
        """Anchor the current ticket history separately from persisted account balances."""
        with self._lock:
            return {
                **self.get_account_summary(),
                "session_opening_cash_twd": round(self._session_opening_cash, 2),
                "session_order_count": len(self.orders),
            }

    def get_account_summary(self) -> Dict[str, Any]:
        with self._lock:
            mkt_val = sum(self._calc_position_equity(sym, p) for sym, p in self.positions.items())
            tot_eq = self._calc_total_equity_unlocked()
            if math.isfinite(tot_eq) and tot_eq > self.high_water_mark:
                self.high_water_mark = tot_eq
            cb = self.get_circuit_breaker_status()
            unrealized = sum(self._calc_position_unrealized(sym, p) for sym, p in self.positions.items())
            return {
                "status": "success",
                "account_id": f"{self.market_spec.code}-PAPER-VIP01",
                "paper_session": self.paper_session,
                "simulation": True,
                "commission_rate": (self.commission_rate * self.broker_discount
                                    if self.market_spec.code == "TWSE" else self.market_spec.commission_rate),
                "minimum_commission": (BROKER_MIN_COMMISSION_TWD if self.market_spec.code == "TWSE"
                                       else self.market_spec.min_commission),
                "market": self.market_spec.code,
                "currency": self.market_spec.currency,
                "cash_balance_twd": round(self.cash, 2),
                "market_value_twd": round(mkt_val, 2),
                "total_equity_twd": round(tot_eq, 2),
                "high_water_mark_twd": round(self.high_water_mark, 2),
                "realized_pnl_twd": round(self.realized_pnl_twd, 2),
                "unrealized_pnl_twd": round(unrealized, 2),
                "deficit_liability_twd": round(getattr(self, "deficit_liability_twd", 0.0), 2),
                "circuit_breaker": cb,
                "loss_control": self.risk_gate.streak_gate.status() if self.risk_gate.streak_gate else None,
                "drawdown_limit_pct": self.drawdown_circuit_breaker_pct,
                "futures_margin": self.get_margin_status(),
                "positions_count": len(self.positions),
                "positions": deepcopy(self.positions)
            }

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        with self._lock:
            target = self.orders.get(order_id)
            if not target:
                return {"status": "ERROR", "order_id": order_id, "message": f"Order {order_id} not found"}

            if target.status == OrderStatus.FILLED:
                return {
                    "status": "ERROR",
                    "order_id": order_id,
                    "order_status": target.status.value,
                    "message": f"Cannot cancel order {order_id} that has already been FILLED."
                }

            if target.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED):
                return {
                    "status": "ERROR",
                    "order_id": order_id,
                    "order_status": target.status.value,
                    "message": f"Order {order_id} is already in terminal state {target.status.value}."
                }

            ok = OrderStateMachine.transition(target, OrderStatus.CANCELLED, reason="User requested cancellation")
            if not ok:
                return {
                    "status": "ERROR",
                    "order_id": order_id,
                    "order_status": target.status.value,
                    "message": f"Unable to cancel order {order_id} from status {target.status.value}."
                }

            self._log_audit_event(
                event_type="ORDER_CANCELLED",
                order_id=order_id,
                symbol=target.stock_id,
                action=target.action.value if hasattr(target.action, "value") else str(target.action),
                quantity=target.quantity,
                price=target.price,
                reason="User requested cancellation",
            )
            return {
                "status": "SUCCESS",
                "order_id": order_id,
                "order_status": target.status.value,
                "message": f"Order {order_id} successfully cancelled."
            }

    def get_orders(self) -> List[Dict[str, Any]]:
        # Entries are appended under this lock, including rejected orders. UUIDs
        # carry no ordering information and timestamps can share the same second.
        with self._lock:
            return self._blotter_unlocked()

    def _blotter_unlocked(self) -> List[Dict[str, Any]]:
        result = []
        for oid, o in reversed(self.orders.items()):
            t_str = "--:--:--"
            _ts_val = getattr(o, "timestamp", None) or getattr(o, "created_at", None)
            if _ts_val:
                try:
                    t_str = _ts_val.strftime("%H:%M:%S")
                except Exception:
                    t_str = str(_ts_val)[11:19] or "--:--:--"
            result.append({
                "order_id": oid,
                "code": o.stock_id,
                "action": o.action.value if hasattr(o.action, "value") else str(o.action),
                "order_type": o.order_type.value if hasattr(o.order_type, "value") else str(o.order_type),
                "price": o.filled_price if (hasattr(o, "filled_price") and o.filled_price > 0) else o.price,
                "lots": o.quantity // 1000,
                "quantity": o.quantity,
                "filled_quantity": getattr(o, "filled_quantity", 0),
                "status": o.status.value if hasattr(o.status, "value") else str(o.status),
                "commission_twd": getattr(o, "commission_twd", 0.0),
                "tax_twd": o.tax_twd,
                "created_at": o.created_at,
                "time": t_str,
                "algo_type": o.algo_type.value if isinstance(o.algo_type, ExecutionAlgoType) else str(o.algo_type),
                "error_reason": o.error_reason if o.status == OrderStatus.REJECTED else "",
                **self._ticket_receipts.get(oid, {}),
            })
        return result

    def submit_batch_orders(
        self,
        orders_payload: List[Dict[str, Any]],
        capital_allocator: Optional[Any] = None
    ) -> List[Dict[str, Any]]:
        """
        多標的並發批次委託排程 (依 Rank IC / 預期勝率排程資金水位)
        """
        if not orders_payload:
            return []

        from core.oms.capital_allocator import ConcurrentCapitalAllocator, AllocationCandidate
        alloc = capital_allocator or ConcurrentCapitalAllocator()

        # 1. 建立 AllocationCandidate 清單
        candidates: List[AllocationCandidate] = []
        payload_map: Dict[str, Dict[str, Any]] = {}
        for item in orders_payload:
            raw_sym = str(item.get("code") or item.get("symbol", "")).strip().upper()
            sym = raw_sym.replace(".TWO", "").replace(".TW", "")
            act_str = str(item.get("action", "BUY")).upper()
            act_enum = OrderAction(act_str)
            price = float(item.get("price", 0.0))
            shares = int(item.get("shares")) if item.get("shares") is not None else int(item.get("lots", 1) * 1000)
            cand = AllocationCandidate(
                symbol=sym,
                action=act_enum,
                price=price,
                shares=shares,
                stop_price=float(item.get("stop_loss", 0.0)),
                tp1_price=item.get("take_profit"),
                rank_ic=float(item.get("rank_ic", 0.0)),
                win_rate=float(item.get("win_rate", 0.50)),
                reward_risk=float(item.get("reward_risk", 1.5)),
                signal_strength=float(item.get("signal_strength", 1.0)),
                metadata=item
            )
            candidates.append(cand)
            payload_map[sym] = item

        # 2. 取得帳戶資金現況
        summary = self.get_account_summary()
        equity = float(summary.get("total_equity_twd", summary.get("total_equity", self.cash)))
        cash = float(summary.get("cash_balance_twd", summary.get("cash", self.cash)))
        invested = sum(
            abs(self._calc_position_notional(psym, p))
            for psym, p in self.positions.items()
        )

        # 3. 呼叫分配器
        decisions = alloc.allocate_batch(
            candidates=candidates,
            total_equity=equity,
            available_cash=cash,
            current_invested_capital=invested,
            allow_partial_scaling=True
        )

        results: List[Dict[str, Any]] = []
        for dec in decisions:
            sym = dec.symbol
            orig_item = payload_map.get(sym, {})
            if not dec.allowed or dec.allocated_shares <= 0:
                self._log_audit_event(
                    event_type="ORDER_REJECTED",
                    order_id=f"BATCH-REJ-{uuid.uuid4().hex[:6].upper()}",
                    symbol=sym,
                    action=dec.action.value,
                    quantity=dec.requested_shares,
                    price=float(orig_item.get("price", 0.0)),
                    reason=str(dec.rejection_reason or "ALLOCATOR_REJECTED"),
                )
                results.append({
                    "symbol": sym,
                    "action": dec.action.value,
                    "status": "REJECTED",
                    "quantity": dec.requested_shares,
                    "allocated_shares": 0,
                    "error_reason": dec.rejection_reason,
                    "priority_rank": dec.priority_rank,
                    "priority_score": dec.priority_score
                })
                continue

            # 送交單筆委託
            sub_res = self.submit_order(
                symbol=sym,
                action=dec.action.value,
                price=float(orig_item.get("price", 0.0)),
                shares=dec.allocated_shares,
                order_type=orig_item.get("order_type", "LMT"),
                stop_loss=orig_item.get("stop_loss"),
                take_profit=orig_item.get("take_profit"),
                is_day_trade=orig_item.get("is_day_trade")
            )
            sub_res["priority_rank"] = dec.priority_rank
            sub_res["priority_score"] = dec.priority_score
            sub_res["is_partially_scaled"] = dec.is_partially_scaled
            results.append(sub_res)

        return results



class UnifiedBrokerRouter:
    """全域唯一券商路由器實例管理 (分別維護模擬盤、實盤、加密與跨市場實例，避免單例覆蓋)"""
    _lock = threading.RLock()
    _sim_instance: Optional[BaseBrokerClient] = None
    _live_instance: Optional[BaseBrokerClient] = None
    _crypto_instance: Optional[BaseBrokerClient] = None
    _market_instances: Dict[str, BaseBrokerClient] = {}

    @classmethod
    def get_router(cls, simulation: bool = True) -> BaseBrokerClient:
        with cls._lock:
            if simulation:
                if cls._sim_instance is None:
                    import os
                    j_path = os.environ.get("QUANTOS_OMS_JOURNAL_PATH", "").strip() or None
                    cls._sim_instance = PaperBrokerClient(journal_path=j_path)
                return cls._sim_instance
            else:
                if cls._live_instance is None:
                    from core.broker_shioaji import ShioajiBrokerClient
                    cls._live_instance = ShioajiBrokerClient(simulation=False)
                return cls._live_instance

    @classmethod
    def get_market_router(cls, market: str, simulation: bool = True) -> BaseBrokerClient:
        """取得指定多市場（如 US / LSE / TWSE）的券商客戶端。"""
        from core.market_spec import get_market_spec
        spec = get_market_spec(market)
        if spec.code == "TWSE":
            return cls.get_router(simulation=simulation)
        if spec.code == "BINANCE_PERP":
            return cls.get_crypto_router(simulation=simulation)
        with cls._lock:
            if spec.code not in cls._market_instances:
                cls._market_instances[spec.code] = PaperBrokerClient(market_spec=spec)
            return cls._market_instances[spec.code]

    @classmethod
    def get_crypto_router(cls, simulation: bool = True) -> BaseBrokerClient:
        """取得跨資產加密期貨券商路由客戶端"""
        with cls._lock:
            if cls._crypto_instance is None:
                from core.oms.crypto_broker import CryptoBrokerClient
                cls._crypto_instance = CryptoBrokerClient()
            return cls._crypto_instance

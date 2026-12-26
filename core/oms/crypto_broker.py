# -*- coding: utf-8 -*-
"""
core/oms/crypto_broker.py
================================================================================
跨資產加密期貨合約券商適配器 (Multi-Asset Crypto Perpetual Futures Broker Client)
================================================================================
量化原理與架構：
1. 實作 BaseBrokerClient 統一抽象介面，無縫對接 OMS 狀態機與執行路由器。
2. 支援 USDT 本位雙向永續合約 (USDT-Margined Perpetual Contracts)。
3. 嚴謹的維持保證金率 (MMR) 與強平破產價格模型：
   - 多頭強平價: Entry * (1 - 1/Leverage + MMR)
   - 空頭強平價: Entry * (1 + 1/Leverage - MMR)
4. 追蹤資金費率收付 (Funding Rate Settlement) 與槓桿風險曝險。
5. 嚴格遵循機構級終端規範，零裝飾 Emoji。
"""

import uuid
import math
import threading
from typing import Dict, Any, List, Optional
from datetime import datetime

from core.oms.order import Order, OrderStatus, OrderAction, OrderPriceType, ExecutionAlgoType
from core.oms.state_machine import OrderStateMachine
from core.oms.risk_gate import PreTradeRiskGate, RiskGateResult
from core.oms.router import BaseBrokerClient


class CryptoBrokerClient(BaseBrokerClient):
    """
    USDT 永續合約模擬與實戰抽象客戶端
    """

    def __init__(
        self,
        initial_usdt: float = 100_000.0,
        maker_fee_rate: float = 0.0002,   # 萬2
        taker_fee_rate: float = 0.0005,   # 萬5
        default_leverage: float = 5.0,
        default_mmr: float = 0.005        # 0.5% 維持保證金率
    ):
        self._lock = threading.RLock()
        self.collateral_usdt = float(initial_usdt)
        self.initial_equity_usdt = float(initial_usdt)
        self.maker_fee_rate = maker_fee_rate
        self.taker_fee_rate = taker_fee_rate
        self.default_leverage = default_leverage
        self.default_mmr = default_mmr
        self.realized_pnl_usdt = 0.0
        self.total_fees_usdt = 0.0
        self.deficit_liability_usdt = 0.0

        # 持倉: {symbol: {"size": float, "entry_price": float, "direction": "LONG"|"SHORT", "leverage": float, "liquidation_price": float}}
        self.positions: Dict[str, Dict[str, Any]] = {}
        # 訂單儲存: {order_id: Order}
        self.orders: Dict[str, Order] = {}
        self.risk_gate = PreTradeRiskGate(max_single_lots=1000, max_notional_twd=100_000_000.0)

    @property
    def net_realized_pnl_usdt(self) -> float:
        """Net realized PnL after trading fees (realized_pnl_usdt - total_fees_usdt)."""
        with self._lock:
            return self.realized_pnl_usdt - self.total_fees_usdt

    @staticmethod
    def calc_liquidation_price(entry_price: float, leverage: float, direction: str = "LONG", mmr: float = 0.005) -> float:
        """
        計算永續合約強制平倉價格。
        多頭強平價: Entry * (1 - 1/L + MMR)
        空頭強平價: Entry * (1 + 1/L - MMR)
        """
        lev = max(1.0, float(leverage))
        if direction.upper() in ("LONG", "BUY"):
            liq = entry_price * (1.0 - (1.0 / lev) + mmr)
            return max(0.0, round(liq, 8))
        else:
            liq = entry_price * (1.0 + (1.0 / lev) - mmr)
            return round(liq, 8)

    def submit_order(
        self,
        symbol: str,
        action: str,
        price: float,
        lots: int,
        order_type: str = "LMT",
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        code: Optional[str] = None,
        prev_close: Optional[float] = None,
        leverage: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        提交期貨委託 (1 lot = 1 合約單位或 0.01 顆)
        """
        # 注意: str(None) == "None" 而非空字串，故 None 必須先擋掉，
        #   否則會以代號 "NONE" 建倉（邊界審計實測）。
        clean_sym = "" if symbol is None else str(symbol).strip().upper()
        order_id = f"CRYPTO-{uuid.uuid4().hex[:8]}"

        # 2026-10-10 邊界審計(假成功獵捕): 舊碼任何非 "BUY" 的字串都會變成 SELL
        #   （action="HOLD"/"TYPO" → 默默送出一張空單），且空代號也能建倉。
        #   委託意圖不明確時必須拒收，而不是猜。
        if not clean_sym:
            return {
                "order_id": order_id,
                "status": OrderStatus.REJECTED.value,
                "symbol": "",
                "action": str(action),
                "error_reason": "INVALID_SYMBOL: 加密委託代號不可為空",
                "simulated": True
            }
        _act = str(action).strip().upper()
        if _act not in ("BUY", "SELL"):
            return {
                "order_id": order_id,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": _act,
                "error_reason": f"INVALID_ACTION: 加密委託僅接受 BUY/SELL (收到 {action!r})",
                "simulated": True
            }
        norm_action = OrderAction.BUY if _act == "BUY" else OrderAction.SELL

        # 2026-10-10 修復(核心孤兒模組研究 O-3): 加密資產以「顆」計價，必須允許小數
        #   （例：0.4167 BTC）。舊碼 qty = int(lots) 會把 0.4167 截斷為 0，
        #   再無條件推進狀態機至 FILLED → 對外宣稱成交，實際下了一張 0 口單（假成功）。
        #   同時補上非正數與無效價格的硬拒絕，杜絕零口單「成交」。
        try:
            qty = float(lots)
        except (TypeError, ValueError):
            return {
                "order_id": order_id,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": norm_action.value,
                "error_reason": f"INVALID_QUANTITY: 無法解析委託數量 {lots!r}",
                "simulated": True
            }
        if not math.isfinite(qty) or qty <= 0:
            return {
                "order_id": order_id,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": norm_action.value,
                "error_reason": f"INVALID_QUANTITY: 加密委託數量必須為正 (收到 {lots!r})",
                "simulated": True
            }
        try:
            price = float(price)
        except (TypeError, ValueError):
            price = 0.0
        if not math.isfinite(price) or price <= 0:
            return {
                "order_id": order_id,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": norm_action.value,
                "error_reason": f"INVALID_PRICE: 加密委託價格必須為正 (收到 {price!r})",
                "simulated": True
            }
        lev = float(leverage or self.default_leverage)
        if not math.isfinite(lev) or lev < 1.0 or lev > 125.0:
            return {
                "order_id": order_id,
                "status": OrderStatus.REJECTED.value,
                "symbol": clean_sym,
                "action": norm_action.value,
                "error_reason": f"INVALID_LEVERAGE: 槓桿必須介於 [1, 125] (收到 {leverage!r})",
                "simulated": True
            }

        with self._lock:
            # 1. 建立訂單物件
            order = Order(
                order_id=order_id,
                stock_id=clean_sym,
                action=norm_action,
                quantity=qty,
                price=price,
                order_type=OrderPriceType.MKT if order_type.upper() == "MKT" else OrderPriceType.LMT,
                algo_type=ExecutionAlgoType.DIRECT
            )

            # 2. 狀態機推入 SUBMITTED
            OrderStateMachine.transition(order, OrderStatus.SUBMITTED)
            self.orders[order_id] = order

            # 3. 撮合與保證金結算
            fee_rate = self.taker_fee_rate if order_type.upper() == "MKT" else self.maker_fee_rate
            notional = qty * price
            fee = notional * fee_rate

            curr_pos = self.positions.get(clean_sym)
            close_qty = 0.0
            open_qty = qty
            if curr_pos is not None and curr_pos["size"] > 0:
                same_dir = (curr_pos["direction"] == "LONG" and norm_action == OrderAction.BUY) or \
                           (curr_pos["direction"] == "SHORT" and norm_action == OrderAction.SELL)
                if same_dir:
                    open_qty = qty            # 同向加倉：全部為開倉
                else:
                    close_qty = min(curr_pos["size"], qty)
                    open_qty = qty - close_qty   # 超量部分必須另建反向倉，不得靜默丟棄

            # 3.0 穿倉欠款鎖與名目上限風控（僅阻擋開倉，允許純平倉減險）
            if open_qty > 0:
                if self.deficit_liability_usdt > 1e-9:
                    OrderStateMachine.transition(
                        order, OrderStatus.REJECTED,
                        reason=f"ACCOUNT_DEFICIT_LIABILITY: 帳戶尚有穿倉欠款 {self.deficit_liability_usdt:,.2f} USDT，禁止建立新倉"
                    )
                    return {
                        "order_id": order_id,
                        "status": OrderStatus.REJECTED.value,
                        "symbol": clean_sym,
                        "action": norm_action.value,
                        "error_reason": order.error_reason if hasattr(order, "error_reason") else "ACCOUNT_DEFICIT_LIABILITY",
                        "simulated": True
                    }
                if notional > self.risk_gate.max_notional_twd:
                    OrderStateMachine.transition(
                        order, OrderStatus.REJECTED,
                        reason=f"NOTIONAL_LIMIT_EXCEEDED: 名目金額 {notional:,.2f} USDT 超過單筆上限 {self.risk_gate.max_notional_twd:,.2f}"
                    )
                    return {
                        "order_id": order_id,
                        "status": OrderStatus.REJECTED.value,
                        "symbol": clean_sym,
                        "action": norm_action.value,
                        "error_reason": order.error_reason if hasattr(order, "error_reason") else "NOTIONAL_LIMIT_EXCEEDED",
                        "simulated": True
                    }

            # 3.1 預估平倉釋放資金後之保證金充足性檢驗（支援全倉反手不誤拒，並杜絕開倉穿倉）
            est_close_delta = 0.0
            if close_qty > 0 and curr_pos is not None:
                est_pnl = (
                    close_qty * (price - curr_pos["entry_price"])
                    if curr_pos["direction"] == "LONG"
                    else close_qty * (curr_pos["entry_price"] - price)
                )
                est_release = curr_pos.get("margin_locked", 0.0) * (close_qty / max(curr_pos["size"], 1e-12))
                est_close_delta = est_pnl + est_release

            if open_qty > 0:
                projected_collateral = self.collateral_usdt + est_close_delta - self.deficit_liability_usdt
                required_margin = (open_qty * price) / lev
                required_total = required_margin + fee
                if required_total > projected_collateral:
                    OrderStateMachine.transition(
                        order, OrderStatus.REJECTED,
                        reason=f"INSUFFICIENT_MARGIN: 開倉需凍結 {required_margin:,.2f} USDT "
                               f"(槓桿 {lev:.1f}x) + 手續費 {fee:,.2f}，可用保證金僅 {max(0.0, projected_collateral):,.2f}"
                    )
                    return {
                        "order_id": order_id,
                        "status": OrderStatus.REJECTED.value,
                        "symbol": clean_sym,
                        "action": norm_action.value,
                        "error_reason": order.error_reason if hasattr(order, "error_reason") else "INSUFFICIENT_MARGIN",
                        "simulated": True
                    }

            # 3.2 平倉段：實現損益並釋放對應比例之凍結保證金
            if close_qty > 0 and curr_pos is not None:
                if curr_pos["direction"] == "LONG":
                    pnl = close_qty * (price - curr_pos["entry_price"])
                else:
                    pnl = close_qty * (curr_pos["entry_price"] - price)
                release = curr_pos.get("margin_locked", 0.0) * (close_qty / max(curr_pos["size"], 1e-12))
                self.realized_pnl_usdt += pnl
                self.collateral_usdt += (pnl + release)
                curr_pos["size"] -= close_qty
                curr_pos["margin_locked"] = max(0.0, curr_pos.get("margin_locked", 0.0) - release)
                curr_pos["shares"] = curr_pos["size"]
                curr_pos["lots"] = curr_pos["size"]
                if curr_pos["size"] <= 1e-12:
                    del self.positions[clean_sym]
                    curr_pos = None

            # 3.3 開倉段（含超量反向新倉與混合有效槓桿重算）
            if open_qty > 0:
                lock_amt = (open_qty * price) / lev
                self.collateral_usdt -= lock_amt
                if curr_pos is None:
                    pos_dir = "LONG" if norm_action == OrderAction.BUY else "SHORT"
                    liq_p = self.calc_liquidation_price(price, lev, pos_dir, self.default_mmr)
                    self.positions[clean_sym] = {
                        "size": open_qty,
                        "entry_price": price,
                        "direction": pos_dir,
                        "leverage": lev,
                        "liquidation_price": liq_p,
                        "margin_locked": lock_amt,
                        "shares": open_qty,
                        "lots": open_qty
                    }
                else:
                    # 同向加倉：依總名目 / 總凍結保證金重算真實混合有效槓桿與強平價
                    total_size = curr_pos["size"] + open_qty
                    avg_p = ((curr_pos["size"] * curr_pos["entry_price"]) + (open_qty * price)) / total_size
                    new_locked = curr_pos.get("margin_locked", 0.0) + lock_amt
                    eff_lev = max(1.0, (total_size * avg_p) / max(new_locked, 1e-12))
                    curr_pos["size"] = total_size
                    curr_pos["entry_price"] = avg_p
                    curr_pos["margin_locked"] = new_locked
                    curr_pos["leverage"] = round(eff_lev, 4)
                    curr_pos["shares"] = total_size
                    curr_pos["lots"] = total_size
                    curr_pos["liquidation_price"] = self.calc_liquidation_price(
                        avg_p, eff_lev, curr_pos["direction"], self.default_mmr
                    )

            # 3.4 手續費（獨立記於 total_fees_usdt；realized_pnl_usdt 維持毛交易損益口徑以符合資產守恆：
            #     collateral + locked - deficit == initial + realized_pnl - total_fees == initial + net_realized_pnl）
            self.collateral_usdt -= fee
            self.total_fees_usdt += fee
            if self.collateral_usdt < 0.0:
                self.deficit_liability_usdt += (-self.collateral_usdt)
                self.collateral_usdt = 0.0
            elif self.deficit_liability_usdt > 0.0 and self.collateral_usdt > 0.0:
                repay = min(self.deficit_liability_usdt, self.collateral_usdt)
                self.deficit_liability_usdt = round(max(0.0, self.deficit_liability_usdt - repay), 8)
                self.collateral_usdt -= repay

            # 4. 轉為 FILLED
            OrderStateMachine.transition(
                order,
                OrderStatus.FILLED,
                filled_qty=qty,
                avg_price=price,
                commission=fee,
                tax=0.0
            )

            total_eq = self.collateral_usdt + sum(p.get("margin_locked", 0.0) for p in self.positions.values()) - self.deficit_liability_usdt
            return {
                "order_id": order_id,
                "status": order.status.value,
                "symbol": clean_sym,
                "action": norm_action.value,
                "filled_quantity": qty,
                "filled_price": price,
                "commission_usdt": round(fee, 4),
                "deficit_liability_usdt": round(self.deficit_liability_usdt, 4),
                "account_equity_usdt": round(total_eq, 2)
            }

    def get_account_summary(self) -> Dict[str, Any]:
        """帳戶權益與保證金總覽"""
        with self._lock:
            locked = sum(p.get("margin_locked", 0.0) for p in self.positions.values())
            total_eq = self.collateral_usdt + locked - self.deficit_liability_usdt
            return {
                "collateral_usdt": round(self.collateral_usdt, 2),
                "margin_locked_usdt": round(locked, 2),
                "deficit_liability_usdt": round(self.deficit_liability_usdt, 4),
                "total_equity_usdt": round(total_eq, 2),
                "initial_equity_usdt": round(self.initial_equity_usdt, 2),
                "realized_pnl_usdt": round(self.realized_pnl_usdt, 4),
                "net_realized_pnl_usdt": round(self.realized_pnl_usdt - self.total_fees_usdt, 4),
                "total_fees_usdt": round(self.total_fees_usdt, 4),
                "open_positions_count": len(self.positions),
                "positions": self.positions
            }

    def get_positions(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return self.positions

# -*- coding: utf-8 -*-
"""
core/oms/state_machine.py - 機構級訂單生命週期狀態機
================================================================================
保證狀態轉移單向確定性，嚴格禁止非法越級（如終結狀態再次轉移）。
成交時自動執行量加權平均價 (Cumulative VWAP) 與摩擦成本累進更新。
"""

from datetime import datetime, timedelta, timezone
from core.oms.order import Order, OrderStatus

_TAIPEI_TZ = timezone(timedelta(hours=8))


class OrderStateMachine:
    """機構級訂單狀態機"""

    # 合法狀態轉移圖
    VALID_TRANSITIONS = {
        OrderStatus.PENDING: [
            OrderStatus.SUBMITTED,
            OrderStatus.REJECTED,
            OrderStatus.CANCELLED
        ],
        OrderStatus.SUBMITTED: [
            OrderStatus.PARTIAL_FILLED,
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED
        ],
        OrderStatus.PARTIAL_FILLED: [
            OrderStatus.PARTIAL_FILLED,
            OrderStatus.FILLED,
            OrderStatus.CANCELLED
        ],
        OrderStatus.FILLED: [],
        OrderStatus.CANCELLED: [],
        OrderStatus.REJECTED: [],
    }

    @classmethod
    def can_transition(cls, current_status: OrderStatus, new_status: OrderStatus) -> bool:
        """檢查狀態轉移是否合法"""
        # 相容 PARTIALLY_FILLED 別名
        target = OrderStatus.PARTIAL_FILLED if new_status.value == "PARTIAL_FILLED" else new_status
        src = OrderStatus.PARTIAL_FILLED if current_status.value == "PARTIAL_FILLED" else current_status
        allowed = cls.VALID_TRANSITIONS.get(src, [])
        return target in allowed

    @classmethod
    def transition(
        cls,
        order: Order,
        new_status: OrderStatus,
        filled_qty: int = 0,
        avg_price: float = 0.0,
        commission: float = 0.0,
        tax: float = 0.0,
        slippage: float = 0.0,
        reason: str = ""
    ) -> bool:
        """
        執行狀態轉移。
        若包含成交量，自動更新 VWAP 均價與相關手續費、稅費。
        """
        target_status = OrderStatus.PARTIAL_FILLED if new_status.value == "PARTIAL_FILLED" else new_status
        if not cls.can_transition(order.status, target_status):
            return False

        if filled_qty > 0 and order.quantity > 0 and (order.filled_quantity + filled_qty) > order.quantity:
            raise ValueError(
                f"OVERFILL_GUARD: order {order.order_id} fill {order.filled_quantity + filled_qty} exceeds quantity {order.quantity}"
            )

        order.status = target_status
        if reason:
            order.error_reason = reason

        if filled_qty > 0:
            prev_qty = order.filled_quantity
            new_total_qty = prev_qty + filled_qty
            if prev_qty > 0 and new_total_qty > 0:
                # 累計成交量加權平均價 (Cumulative VWAP)
                order.filled_price = round(
                    ((prev_qty * order.filled_price) + (filled_qty * avg_price)) / new_total_qty,
                    4
                )
            else:
                order.filled_price = round(avg_price, 4)
            order.filled_quantity = new_total_qty

        if commission > 0:
            order.commission_twd += round(commission, 2)
        if tax > 0:
            order.tax_twd += round(tax, 2)
        if slippage > 0:
            order.slippage_twd += round(slippage, 2)

        order.updated_at = datetime.now(_TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S")
        return True

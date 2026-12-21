# -*- coding: utf-8 -*-
"""
core/oms/order.py - 機構級強型別訂單與成交回報資料結構
================================================================================
Zero-Emoji Compliance: 嚴格遵循標準金融命名與資料結構規範。
支援母子單（Parent-Child Order）階層架構、演算法拆單切片與摩擦損耗明細記錄。
"""

from enum import Enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Any, Optional, List


class OrderStatus(str, Enum):
    """標準訂單生命週期狀態"""
    PENDING = "PENDING"                # 待發送 / 準備中
    SUBMITTED = "SUBMITTED"            # 已向市場/券商委託
    PARTIAL_FILLED = "PARTIAL_FILLED"  # 部分成交 (相容舊名)
    PARTIALLY_FILLED = "PARTIAL_FILLED"# 別名
    FILLED = "FILLED"                  # 全部完全成交
    CANCELLED = "CANCELLED"            # 已取消
    REJECTED = "REJECTED"              # 委託失敗 / 遭事前風控攔截


class OrderAction(str, Enum):
    """委託買賣方向 (支援台股現股與信用融券/借券雙向)"""
    BUY = "BUY"                        # 現股買進
    SELL = "SELL"                      # 現股賣出
    SHORT_SELL = "SHORT_SELL"          # 融券/借券賣出 (開空)
    BUY_TO_COVER = "BUY_TO_COVER"      # 融券/借券買進 (回補平空)


class OrderPriceType(str, Enum):
    """委託價格屬性"""
    LMT = "LMT"                        # 限價單
    MKT = "MKT"                        # 市價單


class ExecutionAlgoType(str, Enum):
    """演算法執行類型"""
    DIRECT = "DIRECT"                  # 直通直接下單
    ALMGREN_CHRISS = "ALMGREN_CHRISS"  # Almgren-Chriss 衝擊最小化軌跡拆單
    TWAP = "TWAP"                      # 時間加權均價拆單
    VWAP = "VWAP"                      # 成交量加權均價拆單
    ICEBERG = "ICEBERG"                # 冰山隱藏委託單


@dataclass
class Order:
    """
    機構級統一訂單資料結構 (支援母單 Parent 與切片子單 Child)
    """
    order_id: str
    stock_id: str
    action: OrderAction
    quantity: int                      # 總股數 (1張 = 1,000股)
    price: float                       # 委託限價 (或市價基準)
    filled_quantity: int = 0           # 已累計成交股數
    filled_price: float = 0.0          # 累計成交量加權平均價 (VWAP)
    status: OrderStatus = OrderStatus.PENDING
    order_type: OrderPriceType = OrderPriceType.LMT
    algo_type: ExecutionAlgoType = ExecutionAlgoType.DIRECT
    parent_order_id: Optional[str] = None
    slice_index: int = 0               # 子單切片索引 (0 = 母單或直通單)
    total_slices: int = 1              # 總切片數
    error_reason: str = ""
    commission_twd: float = 0.0        # 累計法定券商手續費
    tax_twd: float = 0.0               # 累計證券交易稅
    slippage_twd: float = 0.0          # 累計市場衝擊與點差滑價損耗
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    updated_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    details: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        """是否處於活躍可操作狀態 (未終結)"""
        return self.status in (OrderStatus.PENDING, OrderStatus.SUBMITTED, OrderStatus.PARTIAL_FILLED)

    @property
    def remaining_quantity(self) -> int:
        """剩餘未成交股數"""
        return max(0, self.quantity - self.filled_quantity)

    @property
    def lots(self) -> int:
        """換算整張數 (千股)"""
        return self.quantity // 1000

    @property
    def notional_twd(self) -> float:
        """委託名目本金"""
        return round(self.quantity * self.price, 2)

    def to_dict(self) -> Dict[str, Any]:
        """結構化字典導出"""
        return {
            "order_id": self.order_id,
            "stock_id": self.stock_id,
            "action": self.action.value if isinstance(self.action, OrderAction) else str(self.action),
            "quantity": self.quantity,
            "lots": self.lots,
            "price": self.price,
            "filled_quantity": self.filled_quantity,
            "filled_price": self.filled_price,
            "status": self.status.value if isinstance(self.status, OrderStatus) else str(self.status),
            "order_type": self.order_type.value if isinstance(self.order_type, OrderPriceType) else str(self.order_type),
            "algo_type": self.algo_type.value if isinstance(self.algo_type, ExecutionAlgoType) else str(self.algo_type),
            "parent_order_id": self.parent_order_id,
            "slice_index": self.slice_index,
            "total_slices": self.total_slices,
            "error_reason": self.error_reason,
            "commission_twd": self.commission_twd,
            "tax_twd": self.tax_twd,
            "slippage_twd": self.slippage_twd,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "is_active": self.is_active,
            "remaining_quantity": self.remaining_quantity
        }

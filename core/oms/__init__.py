# -*- coding: utf-8 -*-
"""
core/oms/__init__.py - 機構級統一訂單管理與執行系統 (OMS/EMS) 核心導出
================================================================================
Zero-Emoji Compliance.
"""

from core.oms.order import (
    Order,
    OrderStatus,
    OrderAction,
    OrderPriceType,
    ExecutionAlgoType
)
from core.oms.state_machine import OrderStateMachine
from core.oms.risk_gate import PreTradeRiskGate, RiskGateResult, StreakRiskGate
from core.oms.algo_executor import AlgoExecutor
from core.oms.router import (
    BaseBrokerClient,
    PaperBrokerClient,
    UnifiedBrokerRouter
)
from core.oms.crypto_broker import CryptoBrokerClient
from core.oms.defense_listener import (
    RealtimeDefenseListener,
    ManagedDefensePosition
)

__all__ = [
    "Order",
    "OrderStatus",
    "OrderAction",
    "OrderPriceType",
    "ExecutionAlgoType",
    "OrderStateMachine",
    "PreTradeRiskGate",
    "RiskGateResult",
    "StreakRiskGate",
    "AlgoExecutor",
    "BaseBrokerClient",
    "PaperBrokerClient",
    "UnifiedBrokerRouter",
    "CryptoBrokerClient",
    "RealtimeDefenseListener",
    "ManagedDefensePosition"
]

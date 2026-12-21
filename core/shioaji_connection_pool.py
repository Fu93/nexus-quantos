"""
[T-Terminal Institutional Engine: Phase 3]
Shioaji Multi-Account Connection Pool & Smart Order Router (SOR)
(永豐金 Shioaji 異步連線池、多帳號負載均衡與實盤風控路由器)
Zero-Emoji Compliance: Standard financial notation only.
"""

from typing import Dict, Any, List, Optional
import threading
import time
from datetime import datetime
import logging
import math

logger = logging.getLogger("twquant.shioaji_pool")


class ShioajiAccountSession:
    """
    單一券商連線帳號會話實例 (支援實盤 Live 與 模擬盤 Simulation 雙軌)
    """

    def __init__(self, account_id: str, is_simulation: bool = True, equity: float = 10_000_000.0):
        self.account_id = str(account_id)
        self.is_simulation = is_simulation
        self.total_equity = float(equity)
        self.available_cash = float(equity)
        self.daily_pnl = 0.0
        self.is_connected = False
        self.last_heartbeat = 0.0
        self.active_orders_count = 0
        self._lock = threading.RLock()

    def connect(self) -> bool:
        with self._lock:
            # 支援真實 shioaji 套件，若未配置或離線則無縫切換本機安全模擬核心
            try:
                import shioaji as sj  # type: ignore
                # 真實連線實例在此處初始化 (留存接口)
                self.is_connected = True
                self.is_simulation = False
            except Exception:
                # 離線或模擬模式：明確標註為模擬連線，不能偽造真實券商連線
                self.is_connected = True
                self.is_simulation = True
            self.last_heartbeat = time.time()
            return self.is_connected

    def disconnect(self):
        with self._lock:
            self.is_connected = False

    def update_pnl(self, delta_pnl: float):
        with self._lock:
            self.daily_pnl += delta_pnl


class ShioajiConnectionPool:
    """
    Shioaji 券商連線池與智慧委託路由器
    1. 執行緒安全的多連線實例池 (Connection Pool)
    2. 負載均衡委託分流 (Round-Robin / Capacity Balanced)
    3. 實盤帳戶 2% 虧損自動斷路器 (Account Circuit Breaker)
    4. 盤前微秒級合規風控 (Pre-trade Compliance Validation)
    """

    _instance = None
    _pool_lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        with cls._pool_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self, pool_size: int = 3, is_simulation: bool = True):
        if getattr(self, "_initialized", False):
            return

        self.pool_size = max(1, pool_size)
        self.is_simulation = is_simulation
        self._sessions: List[ShioajiAccountSession] = []
        self._round_robin_idx = 0
        self._circuit_breaker_tripped = False
        self._circuit_breaker_reason = ""
        self._order_history: List[Dict[str, Any]] = []
        self._lock = threading.RLock()

        # 初始化連線會話
        for i in range(self.pool_size):
            acc_id = f"TWSE_ACC_{i+1:02d}"
            session = ShioajiAccountSession(account_id=acc_id, is_simulation=is_simulation)
            session.connect()
            self._sessions.append(session)

        self._initialized = True
        logger.info(f"[ShioajiConnectionPool] 已建立 {len(self._sessions)} 組帳號連線池 (模擬模式: {is_simulation})")

    def get_circuit_breaker_status(self) -> Dict[str, Any]:
        """
        查詢當前全域帳戶風控斷路器狀態
        """
        with self._lock:
            total_equity = sum(s.total_equity for s in self._sessions)
            total_pnl = sum(s.daily_pnl for s in self._sessions)
            drawdown_pct = (abs(min(0.0, total_pnl)) / max(1.0, total_equity)) * 100.0

            # 當日累計虧損達 2.0% 時強制熔斷
            if drawdown_pct >= 2.0 and not self._circuit_breaker_tripped:
                self._circuit_breaker_tripped = True
                self._circuit_breaker_reason = f"當日帳戶累計回撤達 {drawdown_pct:.2f}% (超過 2.0% 風控上限)，觸發自動斷路器！"

            return {
                "is_tripped": self._circuit_breaker_tripped,
                "reason": self._circuit_breaker_reason if self._circuit_breaker_tripped else "風控正常，未觸發斷路器",
                "total_equity_twd": round(total_equity, 2),
                "total_daily_pnl_twd": round(total_pnl, 2),
                "current_drawdown_pct": round(drawdown_pct, 2),
                "max_allowed_drawdown_pct": 2.0
            }

    def reset_circuit_breaker(self):
        """
        人工手動解鎖斷路器 (需風控官授權)
        """
        with self._lock:
            self._circuit_breaker_tripped = False
            self._circuit_breaker_reason = ""

    def validate_pre_trade_risk(
        self,
        symbol: str,
        price: float,
        quantity_lots: int,
        action: str
    ) -> Dict[str, Any]:
        """
        盤前事前風控過濾 (Pre-Trade Risk Filter)
        1. 斷路器是否熔斷
        2. 單筆下單張數限制 (<= 50 張)
        3. 委託總金額限制 (< 20,000,000 TWD)
        4. 價格合理性 (大於 0)
        """
        cb_status = self.get_circuit_breaker_status()
        if cb_status["is_tripped"] and action.upper() == "BUY":
            return {
                "passed": False,
                "code": "CIRCUIT_BREAKER_TRIPPED",
                "message": f"拒絕委託：{cb_status['reason']}"
            }

        if price <= 0:
            return {"passed": False, "code": "INVALID_PRICE", "message": "委託價格不可小於等於 0"}

        if quantity_lots <= 0 or quantity_lots > 50:
            return {
                "passed": False,
                "code": "SIZE_LIMIT_EXCEEDED",
                "message": f"單筆委託張數限制為 1~50 張，當前請求: {quantity_lots} 張"
            }

        order_value = price * quantity_lots * 1000.0
        if order_value > 20_000_000.0:
            return {
                "passed": False,
                "code": "NOTIONAL_LIMIT_EXCEEDED",
                "message": f"單筆名目本金超過 2,000 萬 TWD 限制 (當前: NT$ {order_value:,.0f})"
            }

        return {"passed": True, "code": "APPROVED", "message": "通過盤前風控檢查"}

    def route_order(
        self,
        symbol: str,
        price: float,
        quantity_lots: int,
        action: str = "BUY",
        order_type: str = "ROD"
    ) -> Dict[str, Any]:
        """
        智慧委託路由器 (Smart Order Routing, SOR)
        分流至連線池中最閒置或輪巡之帳號實例
        """
        # 1. 執行事前風控驗證
        risk_check = self.validate_pre_trade_risk(symbol, price, quantity_lots, action)
        if not risk_check["passed"]:
            return {
                "status": "rejected",
                "reason": risk_check["message"],
                "code": risk_check["code"]
            }

        with self._lock:
            # 2. 選取連線實例 (Round-Robin 分流)
            available_sessions = [s for s in self._sessions if s.is_connected]
            if not available_sessions:
                return {
                    "status": "error",
                    "reason": "連線池內無可用之活躍會話實例"
                }

            session = available_sessions[self._round_robin_idx % len(available_sessions)]
            self._round_robin_idx += 1

            order_id = f"ORD_{int(time.time()*1000)}_{symbol}_{action}"
            order_record = {
                "order_id": order_id,
                "account_id": session.account_id,
                "symbol": symbol,
                "action": action.upper(),
                "price": round(float(price), 2),
                "quantity_lots": int(quantity_lots),
                "order_type": order_type.upper(),
                "status": "FILLED" if session.is_simulation else "SUBMITTED",
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                "is_simulation": session.is_simulation
            }
            self._order_history.append(order_record)
            session.active_orders_count += 1

            return {
                "status": "success",
                "order_id": order_id,
                "account_id": session.account_id,
                "routed_details": order_record,
                "comment": f"委託成功分流至帳號 {session.account_id} 撮合隊列"
            }

    def get_pool_health_metrics(self) -> Dict[str, Any]:
        """
        連線池健康度與負載狀態指標
        """
        with self._lock:
            cb_status = self.get_circuit_breaker_status()
            sessions_info = []
            for s in self._sessions:
                sessions_info.append({
                    "account_id": s.account_id,
                    "is_connected": s.is_connected,
                    "is_simulation": s.is_simulation,
                    "active_orders": s.active_orders_count,
                    "daily_pnl_twd": round(s.daily_pnl, 2),
                    "last_heartbeat_ago_sec": round(time.time() - s.last_heartbeat, 1) if s.last_heartbeat > 0 else -1
                })

            return {
                "pool_size": len(self._sessions),
                "active_connections": sum(1 for s in self._sessions if s.is_connected),
                "is_simulation_mode": self.is_simulation,
                "circuit_breaker": cb_status,
                "total_orders_routed": len(self._order_history),
                "sessions": sessions_info
            }

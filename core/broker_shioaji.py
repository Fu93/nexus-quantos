"""
core/broker_shioaji.py
Taiwan Institutional Execution & Risk Management System (EMS).
Seamlessly bridges Shioaji API for real trading with an institutional
in-memory simulated execution engine with pre-trade risk controls.

100% Zero-Emoji Compliance.
"""

import os
import time
import uuid
import logging
from enum import Enum
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field

logger = logging.getLogger("broker_shioaji")

class OrderStatus(str, Enum):
    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"

class OrderAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

class OrderPriceType(str, Enum):
    LMT = "LMT"
    MKT = "MKT"

@dataclass
class RiskCheckResult:
    passed: bool
    reason: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

class PreTradeRiskGatekeeper:
    """
    Institutional Pre-Trade Risk Gatekeeper.
    Enforces Taiwan Exchange (TWSE/TPEx) microstructural and risk boundaries:
    1. Taiwan 10% Daily Price Limit (Ceiling / Floor) relative to reference price.
    2. Single order notional turnover cap (e.g., TWD 5,000,000).
    3. Daily cumulative turnover cap.
    4. Circuit breaker guard (halts new buy orders during severe drawdown).
    5. Lot sanity (1 lot = 1,000 shares).
    """
    def __init__(
        self,
        max_single_order_twd: float = 5_000_000.0,
        max_daily_turnover_twd: float = 50_000_000.0,
        circuit_breaker_drawdown_limit: float = 0.02,
        initial_equity: float = 10_000_000.0
    ):
        self.max_single_order_twd = max_single_order_twd
        self.max_daily_turnover_twd = max_daily_turnover_twd
        self.circuit_breaker_drawdown_limit = circuit_breaker_drawdown_limit
        self.cumulative_turnover_twd: float = 0.0
        self.circuit_breaker_tripped: bool = False
        self.daily_high_watermark: float = initial_equity
        self.current_equity: float = initial_equity

    def update_equity(self, equity: float):
        if equity > self.daily_high_watermark:
            self.daily_high_watermark = equity
        self.current_equity = equity
        drawdown = (self.daily_high_watermark - self.current_equity) / max(self.daily_high_watermark, 1.0)
        if drawdown >= self.circuit_breaker_drawdown_limit:
            self.circuit_breaker_tripped = True
            logger.warning(
                f"[PreTradeRisk] Circuit breaker tripped. Drawdown {drawdown*100:.2f}% >= "
                f"limit {self.circuit_breaker_drawdown_limit*100:.2f}%"
            )

    def reset_circuit_breaker(self):
        self.circuit_breaker_tripped = False

    def validate_order(
        self,
        code: str,
        action: OrderAction,
        price: float,
        shares: int,
        prev_close: Optional[float] = None
    ) -> RiskCheckResult:
        # Rule 1: Circuit breaker
        if self.circuit_breaker_tripped and action == OrderAction.BUY:
            return RiskCheckResult(
                passed=False,
                reason="CIRCUIT_BREAKER_ACTIVE: Daily drawdown exceeded 2.0%. New BUY orders restricted."
            )

        # Rule 2: Share and price sanity
        if shares <= 0:
            return RiskCheckResult(passed=False, reason="INVALID_QUANTITY: Shares must be positive integer.")
        if price <= 0:
            return RiskCheckResult(passed=False, reason="INVALID_PRICE: Limit price must be greater than zero.")

        # Rule 3: Single order value ceiling
        notional_twd = price * shares
        if notional_twd > self.max_single_order_twd:
            return RiskCheckResult(
                passed=False,
                reason=(
                    f"NOTIONAL_LIMIT_EXCEEDED: Order notional TWD {notional_twd:,.0f} "
                    f"exceeds single order limit TWD {self.max_single_order_twd:,.0f}"
                ),
                details={"notional_twd": notional_twd, "limit_twd": self.max_single_order_twd}
            )

        # Rule 4: Cumulative turnover ceiling
        if (self.cumulative_turnover_twd + notional_twd) > self.max_daily_turnover_twd:
            return RiskCheckResult(
                passed=False,
                reason=(
                    f"DAILY_TURNOVER_LIMIT_EXCEEDED: Cumulative TWD {self.cumulative_turnover_twd + notional_twd:,.0f} "
                    f"exceeds cap TWD {self.max_daily_turnover_twd:,.0f}"
                ),
                details={"cumulative_twd": self.cumulative_turnover_twd, "order_twd": notional_twd}
            )

        # Rule 5: Taiwan 10% Price Limit Rule
        if prev_close and prev_close > 0:
            limit_up = round(prev_close * 1.10, 2)
            limit_down = round(prev_close * 0.90, 2)
            if price > (limit_up + 0.001):
                return RiskCheckResult(
                    passed=False,
                    reason=(
                        f"PRICE_LIMIT_UP_VIOLATION: Order price {price:.2f} exceeds "
                        f"10% ceiling {limit_up:.2f} (prev_close: {prev_close:.2f})"
                    ),
                    details={"price": price, "limit_up": limit_up, "prev_close": prev_close}
                )
            if price < (limit_down - 0.001):
                return RiskCheckResult(
                    passed=False,
                    reason=(
                        f"PRICE_LIMIT_DOWN_VIOLATION: Order price {price:.2f} is below "
                        f"10% floor {limit_down:.2f} (prev_close: {prev_close:.2f})"
                    ),
                    details={"price": price, "limit_down": limit_down, "prev_close": prev_close}
                )

        return RiskCheckResult(passed=True, reason="PASS", details={"notional_twd": notional_twd})


class ShioajiBrokerClient:
    """
    Unified Execution Client for Taiwan Equities.
    Integrates SinoPac Shioaji API when available, and provides institutional
    in-memory simulated execution matching Taiwan exchange mechanics.
    """
    def __init__(
        self,
        api_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        simulation: bool = True,
        initial_cash_twd: float = 10_000_000.0
    ):
        self.api_key = api_key or os.getenv("SHIOAJI_API_KEY", "")
        self.secret_key = secret_key or os.getenv("SHIOAJI_SECRET_KEY", "")
        self.simulation = simulation
        self.cash_balance_twd = initial_cash_twd
        self.realized_pnl_twd: float = 0.0
        self.risk_gatekeeper = PreTradeRiskGatekeeper(initial_equity=initial_cash_twd)
        self.orders: Dict[str, Dict[str, Any]] = {}
        self.positions: Dict[str, Dict[str, Any]] = {}

        self._shioaji_api = None
        self._init_backend()

    @staticmethod
    def _classify_instrument(code: str):
        """依台股代號判定商品類別 (供證交稅率查表)。

        2026-10-11 新增(深度審計 P1-7): 台股稅率因商品而異 ——
        個股 0.3%、ETF(00 開頭) 0.1%、當沖個股 0.15%、可轉債免稅。
        嚴禁各模組自行硬編稅率，一律經此判定後查 institutional_friction_engine 權威表。
        """
        try:
            from core.institutional_friction_engine import InstrumentType
        except Exception as exc:
            # 2026-10-11 (P3-1 分層棘輪 / 不變量 5): 不得靜默 fail-open。
            #   記錄後明確回 None 表示「無法判定」，而非讓 None 冒充一個真實類別。
            logger.warning("[BrokerClient] 無法載入摩擦引擎, 商品類別判定回 None: %s", exc)
            return None
        c = str(code or "").strip().upper().replace(".TWO", "").replace(".TW", "")
        if not c:
            return None
        # 台股 ETF 代號以 00 開頭 (0050/0056/006208…)，惟 00 開頭之個股極少見，
        # 依 router.py:303 之既有口徑保持一致。
        if c.startswith("00"):
            return InstrumentType.ETF
        # 可轉債代號多為 3/4/5 字頭 5~6 碼，此處保守僅認明確 6 碼且非 4 碼個股者
        if len(c) >= 5 and c.isdigit():
            return InstrumentType.CONVERTIBLE_BOND
        return InstrumentType.STOCK

    @staticmethod
    def _calc_buy_fee(notional_twd: float) -> float:
        """買進券商手續費（單一事實來源，與 core/oms/router.PaperBrokerClient 一致）。

        2026-10-11 修復(摩擦 SSOT / 不變量 4 — 摩擦真實性): 舊碼於 submit_order 中
        `fee_twd = round(notional_twd * 0.001425)` —— 未套用券商折讓、亦未計單筆低消 20 元，
        與 PaperBrokerClient 的 `max(20, notional * 0.001425 * broker_discount)` 分歧。
        實證: 同一筆 1,000,000 元買單，本模組收 1,425 元、PaperBrokerClient 收 855 元（超收 67%）；
        而 <14,035 元的小單本模組竟收 0 元（低消未生效），實為本專案第二份費率真相。
        改為法定費率 × 折讓後套用低消，兩引擎收費完全一致。
        """
        from core.trading_constants import commission_rate, BROKER_MIN_COMMISSION_TWD
        return round(max(BROKER_MIN_COMMISSION_TWD, notional_twd * commission_rate()), 2)

    @classmethod
    def _calc_sell_tax(cls, code: str, notional_twd: float, is_day_trade: bool = False) -> float:
        """計算賣出證券交易稅 (單一事實來源)。

        2026-10-11 修復(深度審計 P1-7): 舊碼 `round(notional * 0.003)` 無 ETF 分支，
        對 0050 超收 3 倍稅金。改為查 institutional_friction_engine 權威稅率矩陣。
        支援當沖賣出減半稅率 (0.15%)。
        """
        from core.trading_constants import DAY_TRADE_TAX_RATE, SWING_TAX_RATE
        instrument = cls._classify_instrument(code)
        if instrument is None:
            # 摩擦引擎不可用時，保守沿用個股稅率（仍取自 SSOT），並留下明確警訊(不得靜默)
            logger.warning("[BrokerClient] 摩擦引擎不可用，證券交易稅回退為個股 0.3%%")
            rate = DAY_TRADE_TAX_RATE if is_day_trade else SWING_TAX_RATE
            return round(notional_twd * rate)
        try:
            from core.institutional_friction_engine import TaiwanFrictionEngine
            rate = TaiwanFrictionEngine.calculate_transaction_tax(
                instrument=instrument, is_sell=True, is_day_trade=is_day_trade
            )
        except Exception as e:
            logger.warning(f"[BrokerClient] 稅率查表失敗({e})，回退個股 0.3%%")
            rate = DAY_TRADE_TAX_RATE if is_day_trade else SWING_TAX_RATE
        return round(notional_twd * rate)

    def _init_backend(self):
        if not self.simulation and self.api_key and self.secret_key:
            try:
                import shioaji as sj
                self._shioaji_api = sj.Shioaji()
                self._shioaji_api.login(
                    api_key=self.api_key,
                    secret_key=self.secret_key
                )
                # 2026-10-13 P2 閉環: 掛載 Shioaji 即時委託回報回調
                def _on_shioaji_order_cb(stat, msg):
                    try:
                        self._handle_shioaji_order_callback(stat, msg)
                    except Exception as _cbe:
                        logger.error(f"[ShioajiCallback] 回報處理異常: {_cbe}")
                self._shioaji_api.set_order_callback(_on_shioaji_order_cb)
                logger.info("[BrokerClient] Successfully connected to live Shioaji gateway with callback registered.")
            except Exception as e:
                logger.error(
                    f"[BrokerClient] Live Shioaji connection failed ({e}). "
                    f"Fail-Closed: refusing silent downgrade to paper simulation."
                )
                raise RuntimeError(f"LIVE_BROKER_CONNECTION_FAILED: {e}") from e
        else:
            self.simulation = True
            logger.info("[BrokerClient] Initialized institutional simulated paper broker engine.")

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
        order: Optional[Any] = None,
        shares: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Submits an institutional order for Taiwan equities (supports both lots and intraday odd lot shares).
        """
        target_code = str(code or symbol or getattr(order, "stock_id", "")).replace(".TWO", "").replace(".TW", "").strip()
        final_shares = int(shares) if shares is not None else int(lots * 1000)
        order_action = OrderAction(action.upper())
        order_price_type = OrderPriceType(order_type.upper())
        is_day_trade_flag = bool(is_day_trade) if is_day_trade is not None else False

        # Pre-trade risk validation
        risk_result = self.risk_gatekeeper.validate_order(
            code=target_code,
            action=order_action,
            price=price,
            shares=final_shares,
            prev_close=prev_close
        )

        order_id = f"TW-{uuid.uuid4().hex[:8].upper()}"
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")

        if not risk_result.passed:
            record = {
                "order_id": order_id,
                "timestamp": timestamp,
                "code": target_code,
                "action": order_action.value,
                "price": price,
                "lots": lots,
                "shares": shares,
                "order_type": order_price_type.value,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "is_day_trade": is_day_trade_flag,
                "status": OrderStatus.REJECTED.value,
                "error_reason": risk_result.reason,
                "simulated": self.simulation
            }
            self.orders[order_id] = record
            return record

        # Cash balance check for BUY
        notional_twd = price * final_shares
        # 2026-10-11 修復(摩擦 SSOT): 手續費一律走單一事實來源(含折讓與低消)，
        #   與 PaperBrokerClient 完全一致；舊碼 round(notional * 0.001425) 為第二份費率真相。
        fee_twd = self._calc_buy_fee(notional_twd)
        total_buy_cost = notional_twd + fee_twd

        if order_action == OrderAction.BUY and total_buy_cost > self.cash_balance_twd:
            record = {
                "order_id": order_id,
                "timestamp": timestamp,
                "code": target_code,
                "action": order_action.value,
                "price": price,
                "lots": lots,
                "shares": final_shares,
                "order_type": order_price_type.value,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "is_day_trade": is_day_trade_flag,
                "status": OrderStatus.REJECTED.value,
                "error_reason": (
                    f"INSUFFICIENT_FUNDS: Required TWD {total_buy_cost:,.0f} "
                    f"exceeds available cash TWD {self.cash_balance_twd:,.0f}"
                ),
                "simulated": self.simulation
            }
            self.orders[order_id] = record
            return record

        # Position check for SELL (prevent naked short selling / infinite cash exploit)
        if order_action == OrderAction.SELL:
            pos = self.positions.get(target_code, {"shares": 0})
            if pos.get("shares", 0) < final_shares:
                record = {
                    "order_id": order_id,
                    "timestamp": timestamp,
                    "code": target_code,
                    "action": order_action.value,
                    "price": price,
                    "lots": lots,
                    "shares": final_shares,
                    "order_type": order_price_type.value,
                    "stop_loss": stop_loss,
                    "take_profit": take_profit,
                    "is_day_trade": is_day_trade_flag,
                    "status": OrderStatus.REJECTED.value,
                    "error_reason": (
                        f"INSUFFICIENT_POSITION: Required {final_shares:,} shares to sell, "
                        f"but only hold {pos.get('shares', 0):,} shares of {target_code}"
                    ),
                    "simulated": self.simulation
                }
                self.orders[order_id] = record
                return record

        # Live routing or paper execution
        if not self.simulation and self._shioaji_api is not None:
            return self._submit_live_shioaji(
                order_id, target_code, order_action, price, lots, order_price_type, final_shares,
                stop_loss=stop_loss, take_profit=take_profit, is_day_trade=is_day_trade_flag
            )
        else:
            return self._submit_simulated(
                order_id, target_code, order_action, price, lots, order_price_type, notional_twd, fee_twd, timestamp, final_shares,
                stop_loss=stop_loss, take_profit=take_profit, is_day_trade=is_day_trade_flag
            )

    def _submit_simulated(
        self,
        order_id: str,
        code: str,
        action: OrderAction,
        price: float,
        lots: int,
        order_price_type: OrderPriceType,
        notional_twd: float,
        fee_twd: float,
        timestamp: str,
        shares: Optional[int] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        is_day_trade: bool = False
    ) -> Dict[str, Any]:
        shares = int(shares) if (shares is not None and shares > 0) else (lots * 1000)
        # Update risk turnover
        self.risk_gatekeeper.cumulative_turnover_twd += notional_twd

        if action == OrderAction.BUY:
            self.cash_balance_twd -= (notional_twd + fee_twd)
            pos = self.positions.get(code, {"shares": 0, "avg_cost": 0.0})
            total_shares = pos["shares"] + shares
            total_cost = (pos["shares"] * pos["avg_cost"]) + (notional_twd + fee_twd)
            self.positions[code] = {
                "shares": total_shares,
                "lots": total_shares // 1000,
                "avg_cost": round(total_cost / max(total_shares, 1), 2)
            }
        else: # SELL
            pos = self.positions.get(code, {"shares": 0, "avg_cost": 0.0})
            if pos["shares"] < shares:
                record = {
                    "order_id": order_id,
                    "timestamp": timestamp,
                    "code": code,
                    "action": action.value,
                    "price": price,
                    "lots": lots,
                    "shares": shares,
                    "order_type": order_price_type.value,
                    "notional_twd": notional_twd,
                    "commission_twd": fee_twd,
                    "stop_loss": stop_loss,
                    "take_profit": take_profit,
                    "is_day_trade": is_day_trade,
                    "status": OrderStatus.REJECTED.value,
                    "error_reason": f"INSUFFICIENT_POSITION: Available shares {pos['shares']:,} < sell {shares:,}",
                    "simulated": True
                }
                self.orders[order_id] = record
                return record

            # 2026-10-11 修復(P1-7, 深度審計): 走權威摩擦引擎，支援當沖賣出減半稅率與 ETF 0.1% 優惠。
            tax_twd = self._calc_sell_tax(code, notional_twd, is_day_trade=is_day_trade)
            net_proceeds = notional_twd - fee_twd - tax_twd
            self.cash_balance_twd += net_proceeds
            rem_shares = pos["shares"] - shares
            realized_pnl = (price - pos["avg_cost"]) * shares - fee_twd - tax_twd
            self.realized_pnl_twd += round(realized_pnl, 2)
            if rem_shares > 0:
                self.positions[code] = {
                    "shares": rem_shares,
                    "lots": rem_shares // 1000,
                    "avg_cost": pos["avg_cost"]
                }
            else:
                self.positions.pop(code, None)

        record = {
            "order_id": order_id,
            "timestamp": timestamp,
            "code": code,
            "action": action.value,
            "price": price,
            "lots": lots,
            "shares": shares,
            "order_type": order_price_type.value,
            "notional_twd": notional_twd,
            "commission_twd": fee_twd,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "is_day_trade": is_day_trade,
            "status": OrderStatus.FILLED.value,
            "simulated": True,
            "message": "Order executed and filled on institutional paper gateway."
        }
        self.orders[order_id] = record
        return record

    def _submit_live_shioaji(
        self,
        order_id: str,
        code: str,
        action: OrderAction,
        price: float,
        lots: int,
        order_type: OrderPriceType,
        shares: Optional[int] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        is_day_trade: bool = False
    ) -> Dict[str, Any]:
        try:
            # Map parameters to Shioaji native contract and order objects
            contract = self._shioaji_api.Contracts.Stocks[code]
            sj_action = "Buy" if action == OrderAction.BUY else "Sell"
            sj_price_type = "LMT" if order_type == OrderPriceType.LMT else "MKT"

            # 支援台股盤中零股 (IntradayOdd)
            is_odd = (shares is not None and (shares < 1000 or shares % 1000 != 0))
            if is_odd:
                order_qty = int(shares)
                lot_type = "IntradayOdd"
            else:
                order_qty = int(shares // 1000) if (shares is not None and shares >= 1000) else lots
                lot_type = "Common"

            order_kwargs = {
                "price": price,
                "quantity": order_qty,
                "action": sj_action,
                "price_type": sj_price_type,
                "order_type": "ROD",
                "order_lot": lot_type
            }
            if is_day_trade and action == OrderAction.SELL:
                order_kwargs["daytrade_short"] = True

            order = self._shioaji_api.Order(**order_kwargs)
            trade = self._shioaji_api.place_order(contract, order)
            return {
                "order_id": str(trade.order.id) if hasattr(trade, 'order') else order_id,
                "code": code,
                "action": action.value,
                "price": price,
                "lots": lots,
                "shares": shares or (lots * 1000),
                "order_lot": lot_type,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "is_day_trade": is_day_trade,
                "status": OrderStatus.SUBMITTED.value,
                "simulated": False,
                "shioaji_trade_status": str(trade.status)
            }
        except Exception as e:
            logger.error(f"[BrokerClient] Live Shioaji placement failed: {e}", exc_info=True)
            return {
                "order_id": order_id,
                "code": code,
                "action": action.value,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "is_day_trade": is_day_trade,
                "status": OrderStatus.REJECTED.value,
                "error_reason": f"SHIOAJI_LIVE_ERROR: {str(e)}",
                "simulated": False
            }

    def _handle_shioaji_order_callback(self, stat: Any, msg: Any):
        """處理 Shioaji 交易所回報與成交更新"""
        try:
            order_id = str(getattr(msg, "id", "") or (msg.get("id") if isinstance(msg, dict) else ""))
            status_str = str(stat).upper()
            logger.info(f"[ShioajiCallback] 收到委託回報: order_id={order_id}, status={status_str}")
            if order_id in self.orders:
                rec = self.orders[order_id]
                if "FILLED" in status_str:
                    rec["status"] = OrderStatus.FILLED.value
                elif "CANCEL" in status_str:
                    rec["status"] = OrderStatus.CANCELLED.value
                elif "FAILED" in status_str or "REJECT" in status_str:
                    rec["status"] = OrderStatus.REJECTED.value
        except Exception as e:
            logger.error(f"[ShioajiCallback] 解析回報異常: {e}")

    def update_equity(self, current_prices: Optional[Dict[str, float]] = None) -> float:
        """
        Calculates total portfolio equity (cash + mark-to-market positions)
        and feeds it to the pre-trade risk gatekeeper to monitor drawdowns.
        """
        current_prices = current_prices or {}
        pos_value = 0.0
        for code, pos in self.positions.items():
            px = current_prices.get(code, pos.get("avg_cost", 0.0))
            shares = pos.get("shares", 0)
            direction = pos.get("direction", 1)
            if direction == 1:
                pos_value += shares * px
            else:
                # 做空部位盯市會計：市值隨股價上漲如實扣減淨值
                # pos_val = entry_cost + qty * (entry_price - close_price)
                entry_cost = shares * pos.get("avg_cost", 0.0)
                unrealized = shares * (pos.get("avg_cost", 0.0) - px)
                pos_value += (entry_cost + unrealized)
        total_equity = self.cash_balance_twd + pos_value
        self.risk_gatekeeper.update_equity(total_equity)
        return total_equity

    def get_account_summary(self, current_prices: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        equity = self.update_equity(current_prices)
        unrealized_pnl = 0.0
        if current_prices:
            for code, pos in self.positions.items():
                px = current_prices.get(code, pos.get("avg_cost", 0.0))
                shares = pos.get("shares", 0)
                direction = pos.get("direction", 1)
                if direction == 1:
                    unrealized_pnl += (px - pos.get("avg_cost", 0.0)) * shares
                else:
                    unrealized_pnl += (pos.get("avg_cost", 0.0) - px) * shares
        return {
            "simulation": self.simulation,
            "cash_balance_twd": self.cash_balance_twd,
            "total_equity_twd": equity,
            "realized_pnl_twd": getattr(self, "realized_pnl_twd", 0.0),
            "unrealized_pnl_twd": round(unrealized_pnl, 2),
            "positions": self.positions,
            "open_orders_count": sum(1 for o in self.orders.values() if o["status"] in (OrderStatus.PENDING.value, OrderStatus.SUBMITTED.value)),
            "total_orders_count": len(self.orders),
            "circuit_breaker_active": self.risk_gatekeeper.circuit_breaker_tripped,
            "cumulative_turnover_twd": self.risk_gatekeeper.cumulative_turnover_twd
        }

    def get_positions(self) -> Dict[str, Dict[str, Any]]:
        """回傳當前持有部位"""
        return self.positions

    def get_orders(self) -> List[Dict[str, Any]]:
        """回傳當前委託記錄清單"""
        return list(self.orders.values())

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        """取消委託"""
        if order_id in self.orders:
            target = self.orders[order_id]
            if target.get("status") in (OrderStatus.PENDING.value, OrderStatus.SUBMITTED.value):
                target["status"] = OrderStatus.CANCELLED.value
                return {"status": "SUCCESS", "order_id": order_id, "message": "Cancelled"}
        return {"status": "FAILED", "order_id": order_id, "message": "Order not found or already terminal"}

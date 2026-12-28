# -*- coding: utf-8 -*-
"""
core/oms/risk_gate.py - 交易前事前剛性風控閘門 (Pre-Trade Risk Gates)
================================================================================
依據台灣證券市場法規與頂級量化風控規範，執行微秒級下單前守門：
1. 法定跳動檔位自動齒輪咬合 (Tick-Mesh Auto Snapping)。
2. 絕對禁止裸賣空頭 (No Naked Shorting)。
3. 帳戶 2% 回撤自動熔斷器 (Account Drawdown Circuit Breaker)。
4. 交易摩擦吞噬檢驗 (Net Risk-Reward Ratio >= 1.3)。
5. 單筆委託上限與名目本金風控 (Turnover & Size Caps)。
"""

import math
from typing import Dict, Any, Optional, List
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.market_time import market_now
from core.oms.order import Order, OrderAction
from core.oms.settlements import twse_charge
from core.tick_mesh import round_to_tick, is_valid_tick_price, ordinary_equity_band
from core.trading_friction import TradingFrictionEngine
# 2026-10-11 (摩擦 SSOT): 事前閘門的估費必須與撮合段同一口徑（法定費率×折讓 + 單筆低消）。
from core.trading_constants import (
    commission_rate,
    BROKER_MIN_COMMISSION_TWD,
    DEFAULT_BROKER_DISCOUNT,
    INDEX_FUTURES_TAX_RATE,
    futures_initial_margin,
    ETF_CODE_PREFIX,
    sell_tax_rate,
)
from core.oms.policy import (
    MAX_SINGLE_LOTS,
    MAX_ORDER_NOTIONAL_TWD,
    MAX_SINGLE_POSITION_PCT,
)


@dataclass
class RiskGateResult:
    passed: bool
    snapped_price: float
    reason: str = ""
    gate_code: str = "PASS"
    details: Dict[str, Any] = field(default_factory=dict)


class StreakRiskGate:
    """
    反馬丁格爾連虧禁空鎖與自律風控守門員 (Anti-Martingale Streak Risk Gate)
    ========================================================================
    量化風控原理（源自 coin_streak_guard.py 與 risk_engine_v0.py）：
    1. 單標的連虧禁空冷凍鎖 (Symbol Freeze Lock)：
       - 滾動 10 筆已結算交易中，若虧損率 >= 70% 且樣本數 >= 5 筆，對該標的下達 7 天禁空冷凍期。
       - 嚴格防前視偏差：僅記錄已平倉結算 (SL/TP/TIME_EXIT)，持有中浮動盈虧不計入。
    2. 帳戶連虧階梯降額 (Consecutive Loss Dampening)：
       - 連虧 2 筆：單筆部位上限與曝險自動縮減 40% (size_multiplier = 0.60)。
       - 連虧 3 筆：啟動強制 24 小時冷卻禁閉鎖 (Cooling-off Lockout)，當日全面禁止新開倉。
    3. 連勝淨值鎖定 (Consecutive Win Lock)：
       - 連勝 3 筆以上：提示獲利鎖定，收緊追蹤防守線。
    """

    def __init__(
        self,
        win_size: int = 10,
        loss_ratio_threshold: float = 0.70,
        min_sample_size: int = 5,
        freeze_days: int = 7,
        lockout_consecutive_losses: int = 3
    ):
        self.win_size = win_size
        self.loss_ratio_threshold = loss_ratio_threshold
        self.min_sample_size = min_sample_size
        self.freeze_days = freeze_days
        self.lockout_consecutive_losses = lockout_consecutive_losses

        # {symbol: [{"direction": "SHORT"|"LONG", "pnl_pct": float, "settled_at": datetime, "is_loss": bool}]}
        self._symbol_history: Dict[str, List[Dict[str, Any]]] = {}
        self._global_consecutive_losses = 0
        self._global_consecutive_wins = 0
        self._lockout_until: Optional[datetime] = None

    @staticmethod
    def _clock(moment: Optional[datetime] = None) -> datetime:
        now = market_now()
        if moment is None:
            return now
        if not isinstance(moment, datetime):
            raise ValueError("Expected a settlement time")
        if moment.tzinfo is None:
            return moment.replace(tzinfo=now.tzinfo)
        return moment.astimezone(now.tzinfo)

    def status(self, current_time: Optional[datetime] = None) -> Dict[str, Any]:
        until = self._lockout_until
        locked = until is not None and self._clock(current_time) < until
        return {
            "consecutive_losses": self._global_consecutive_losses,
            "consecutive_wins": self._global_consecutive_wins,
            "entry_locked_until": until.isoformat() if locked else None,
            "entry_size_multiplier": 0. if locked else (0.60 if self._global_consecutive_losses >= 2 else 1.),
        }

    def checkpoint(self) -> Dict[str, Any]:
        """Keep the absolute deadline, even if a later risk-reducing trade wins."""
        return {
            "losses": self._global_consecutive_losses,
            "wins": self._global_consecutive_wins,
            "until": self._lockout_until.isoformat() if self._lockout_until else None,
            "short_exits": {
                symbol: [{"return_pct": row["pnl_pct"], "settled_at": row["settled_at"].isoformat(),
                          "reason": row["exit_reason"]} for row in rows]
                for symbol, rows in self._symbol_history.items()
            },
        }

    def restore(self, data: Dict[str, Any]) -> None:
        """Validate all counters and time zones before replacing any active state."""
        def time_value(value):
            if not isinstance(value, str):
                raise ValueError("Invalid settlement time")
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                raise ValueError("Missing settlement time zone")
            return self._clock(dt)

        if not isinstance(data, dict) or set(data) != {"losses", "wins", "until", "short_exits"}:
            raise ValueError("Incomplete loss control")
        losses, wins = data["losses"], data["wins"]
        if (type(losses) is not int or type(wins) is not int or min(losses, wins) < 0 or (losses and wins)):
            raise ValueError("Invalid settled trade counters")
        until = time_value(data["until"]) if data["until"] is not None else None
        if losses >= self.lockout_consecutive_losses and not until:
            raise ValueError("Missing lockout time")
        if not isinstance(data["short_exits"], dict):
            raise ValueError("Invalid short settlements")
        history = {}
        for symbol, rows in data["short_exits"].items():
            if (not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper()
                    or not isinstance(rows, list) or not 1 <= len(rows) <= self.win_size):
                raise ValueError("Invalid short history")
            history[symbol] = items = []
            for row in rows:
                if not isinstance(row, dict) or set(row) != {"return_pct", "settled_at", "reason"}:
                    raise ValueError("Missing short settlement fields")
                pnl = row["return_pct"]
                when = time_value(row["settled_at"])
                if (type(pnl) not in (int, float) or not math.isfinite(pnl) or not isinstance(row["reason"], str)
                        or (items and when < items[-1]["settled_at"])):
                    raise ValueError("Invalid short settlement")
                items.append({"direction": "SHORT", "pnl_pct": pnl, "settled_at": when,
                              "exit_reason": row["reason"], "is_loss": pnl < 0})
        self._symbol_history = history
        self._lockout_until = until
        self._global_consecutive_losses, self._global_consecutive_wins = losses, wins

    def record_settled_trade(
        self,
        symbol: str,
        direction: str,
        pnl_pct: float,
        exit_reason: str = "SL",
        settled_at: Optional[datetime] = None
    ):
        """
        記錄一筆已平倉結算交易（防前視偏差）
        """
        clean_sym = symbol.strip().upper()
        norm_dir = direction.strip().upper()
        dt = self._clock(settled_at)
        if not clean_sym or norm_dir not in {"LONG", "SHORT", "BUY", "SELL"}:
            raise ValueError("Invalid settlement symbol or side")
        if type(pnl_pct) not in (float, int) or not math.isfinite(pnl_pct):
            raise ValueError("Invalid settlement return")
        is_loss = pnl_pct < 0.0

        record = {
            "direction": norm_dir,
            "pnl_pct": float(pnl_pct),
            "settled_at": dt,
            "exit_reason": exit_reason,
            "is_loss": is_loss
        }

        # Long exits cannot erase recent short losses for the seven-day short gate.
        if norm_dir in ("SHORT", "SELL"):
            recent = self._symbol_history.setdefault(clean_sym, [])
            recent.append(record)
            del recent[:-self.win_size]

        if is_loss:
            self._global_consecutive_losses += 1
            self._global_consecutive_wins = 0
            if self._global_consecutive_losses >= self.lockout_consecutive_losses:
                self._lockout_until = dt + timedelta(hours=24)
        else:
            self._global_consecutive_wins = self._global_consecutive_wins + 1 if pnl_pct > 0 else 0
            self._global_consecutive_losses = 0

    def evaluate_streak_risk(
        self,
        symbol: str,
        action: OrderAction,
        current_time: Optional[datetime] = None,
        current_position_side: Optional[str] = None,
        allow_risk_reducing: Optional[bool] = None
    ) -> Dict[str, Any]:
        """
        評估連虧風控狀態，回傳是否阻擋委託及部位縮放倍數。
        """
        now = self._clock(current_time)
        clean_sym = symbol.strip().upper()

        is_risk_reducing = (
            (action == OrderAction.SELL and current_position_side == "LONG") or
            (action == OrderAction.BUY_TO_COVER and current_position_side == "SHORT")
        )
        if allow_risk_reducing is not None:
            is_risk_reducing = bool(allow_risk_reducing) and action in (OrderAction.SELL, OrderAction.BUY_TO_COVER)
        if self._lockout_until and now < self._lockout_until and not is_risk_reducing:
            rem_hrs = (self._lockout_until - now).total_seconds() / 3600.0
            return {
                "blocked": True,
                "reason": f"CONSECUTIVE_LOSS_LOCKOUT: 連虧冷卻期間僅可減倉或平倉 (剩餘 {rem_hrs:.1f} 小時)",
                "gate_code": "REJECT_CONSECUTIVE_LOSS_LOCKOUT",
                "size_multiplier": 0.0
            }

        is_short = (action == OrderAction.SHORT_SELL)
        sym_records = self._symbol_history.get(clean_sym, [])
        if is_short and sym_records:
            short_samples = [r for r in sym_records if r["direction"] in ("SHORT", "SELL")][-self.win_size:]
            if len(short_samples) >= self.min_sample_size:
                losses = sum(1 for r in short_samples if r["is_loss"])
                loss_ratio = losses / len(short_samples)
                if loss_ratio >= self.loss_ratio_threshold:
                    last_settled = short_samples[-1]["settled_at"]
                    freeze_until = last_settled + timedelta(days=self.freeze_days)
                    if now < freeze_until:
                        rem_days = (freeze_until - now).total_seconds() / 86400.0
                        return {
                            "blocked": True,
                            "reason": f"COIN_STREAK_FROZEN: {clean_sym} 做空近 {len(short_samples)} 筆虧損率達 {loss_ratio*100:.0f}%，強制禁空冷凍中 (剩餘 {rem_days:.1f} 天)",
                            "gate_code": "REJECT_STREAK_FROZEN",
                            "size_multiplier": 0.0
                        }

        size_mult = 1.0
        if self._global_consecutive_losses >= 2:
            size_mult = 0.60

        return {
            "blocked": False,
            "reason": "",
            "gate_code": "PASS",
            "size_multiplier": size_mult,
            "consecutive_losses": self._global_consecutive_losses,
            "consecutive_wins": self._global_consecutive_wins
        }


class PreTradeRiskGate:
    """交易前多維剛性風控閘門"""

    def __init__(
        self,
        max_single_lots: int = MAX_SINGLE_LOTS,
        max_notional_twd: float = MAX_ORDER_NOTIONAL_TWD,
        enforce_tick_snap: bool = True,
        enforce_friction_check: bool = False,
        min_net_rr: float = 1.3,
        streak_gate: Optional[StreakRiskGate] = None,
        max_single_position_pct: float = MAX_SINGLE_POSITION_PCT,
        market_spec: Optional[Any] = None,
    ):
        if not math.isfinite(max_single_position_pct) or not 0.0 < max_single_position_pct <= 1.0:
            raise ValueError("max_single_position_pct must be finite and in (0, 1]")
        self.max_single_lots = max_single_lots
        self.max_notional_twd = max_notional_twd
        self.max_single_position_pct = max_single_position_pct
        self.enforce_tick_snap = enforce_tick_snap
        self.enforce_friction_check = enforce_friction_check
        self.min_net_rr = min_net_rr
        self.streak_gate = streak_gate or StreakRiskGate()
        if market_spec is None:
            self.market_spec = None
        elif isinstance(market_spec, str):
            from core.market_spec import get_market_spec
            self.market_spec = get_market_spec(market_spec)
        else:
            self.market_spec = market_spec

    def evaluate_order(
        self,
        symbol: str,
        action: OrderAction,
        price: float,
        quantity: int,
        held_shares: int = 0,
        cash_balance: float = 0.0,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        circuit_breaker_tripped: bool = False,
        current_time: Optional[datetime] = None,
        is_flow_veto_triggered: bool = False,
        veto_reason: str = "",
        vpin_toxicity: Optional[float] = None,
        vpin_flow_direction: Optional[str] = None,
        is_toxic_sell_hazard: bool = False,
        details: Optional[Dict[str, Any]] = None,
        held_short_shares: Optional[int] = None,
        short_margin_deposit: float = 0.0,
        short_avg_cost: float = 0.0,
        account_equity: Optional[float] = None,
        current_position_value: float = 0.0,
        current_position_side: Optional[str] = None,
        allow_risk_reducing: Optional[bool] = None,
        position_commission_rate: Optional[float] = None,
        minimum_commission_twd: float = BROKER_MIN_COMMISSION_TWD,
        is_futures_contract: Optional[bool] = None,
        reference_price: Optional[float] = None,
        snapshot_close: Optional[float] = None,
    ) -> RiskGateResult:
        """
        全維度檢驗一筆委託是否符合進場條件。
        """
        try:
            price = float(price)
        except (TypeError, ValueError, OverflowError):
            price = math.nan
        if not math.isfinite(price) or price <= 0.0:
            return RiskGateResult(False, 0.0, "INVALID_PRICE: 委託價格必須為有限正數", "REJECT_INVALID_PRICE")

        try:
            quantity_value = float(quantity)
        except (TypeError, ValueError, OverflowError):
            quantity_value = math.nan
        if not math.isfinite(quantity_value) or quantity_value <= 0.0 or not quantity_value.is_integer():
            return RiskGateResult(False, price, "INVALID_QUANTITY: 委託股數必須為有限正整數", "REJECT_INVALID_QUANTITY")
        quantity = int(quantity_value)

        try:
            cash_balance = float(cash_balance)
        except (TypeError, ValueError, OverflowError):
            cash_balance = math.nan
        if not math.isfinite(cash_balance) or cash_balance < 0.0:
            return RiskGateResult(False, price, "INVALID_CASH_BALANCE: 可用現金必須為有限非負數", "REJECT_INVALID_BALANCE")

        if vpin_toxicity is not None:
            try:
                vpin_toxicity = float(vpin_toxicity)
            except (TypeError, ValueError, OverflowError):
                vpin_toxicity = math.nan
            if not math.isfinite(vpin_toxicity):
                return RiskGateResult(False, price, "INVALID_MARKET_DATA: VPIN 必須為有限數值", "REJECT_INVALID_MARKET_DATA")

        if account_equity is not None:
            try:
                account_equity = float(account_equity)
            except (TypeError, ValueError, OverflowError):
                account_equity = math.nan
            if not math.isfinite(account_equity):
                return RiskGateResult(False, price, "INVALID_ACCOUNT_EQUITY: 帳戶淨值必須為有限數值", "REJECT_INVALID_CAPITAL")
            # 帳戶穿倉 (account_equity <= 0) 僅阻擋增加風險的新開倉，不得封鎖平倉/減倉 (SELL / BUY_TO_COVER) 以免鎖死無法償債
            if account_equity <= 0.0 and action in (OrderAction.BUY, OrderAction.SHORT_SELL):
                return RiskGateResult(False, price, "INVALID_ACCOUNT_EQUITY: 帳戶淨值必須為有限正數", "REJECT_INVALID_CAPITAL")
        elif action in (OrderAction.BUY, OrderAction.SHORT_SELL):
            # Standalone gate callers may opt into the dynamic limit by supplying account equity;
            # broker routes always provide it.
            account_equity = None
        if position_commission_rate is None:
            # commission_rate() in core.trading_constants already applies DEFAULT_BROKER_DISCOUNT
            position_commission_rate = commission_rate()
        try:
            position_commission_rate = float(position_commission_rate)
            minimum_commission_twd = float(minimum_commission_twd)
        except (TypeError, ValueError, OverflowError):
            return RiskGateResult(False, price, "INVALID_COMMISSION: 委託手續費參數無效", "REJECT_INVALID_CAPITAL")
        if (
            not math.isfinite(position_commission_rate) or position_commission_rate < 0.0 or
            not math.isfinite(minimum_commission_twd) or minimum_commission_twd < 0.0
        ):
            return RiskGateResult(False, price, "INVALID_COMMISSION: 委託手續費參數必須為有限非負數", "REJECT_INVALID_CAPITAL")
        if current_position_side is not None:
            current_position_side = str(current_position_side).strip().upper()
            if current_position_side not in ("LONG", "SHORT"):
                return RiskGateResult(False, price, "INVALID_POSITION_SIDE: 持倉方向無效", "REJECT_INVALID_CAPITAL")
        try:
            current_position_value = float(current_position_value)
        except (TypeError, ValueError, OverflowError):
            current_position_value = math.nan
        if not math.isfinite(current_position_value) or current_position_value < 0.0:
            return RiskGateResult(False, price, "INVALID_POSITION_VALUE: 現有部位市值必須為有限非負數", "REJECT_INVALID_CAPITAL")

        # 1. 斷路器檢驗：只封鎖增加風險的開倉動作，不攔截減倉/平倉。
        if circuit_breaker_tripped and action in (OrderAction.BUY, OrderAction.SHORT_SELL):
            return RiskGateResult(
                passed=False,
                snapped_price=price,
                reason="CIRCUIT_BREAKER_ACTIVE: 帳戶已達當日最大虧損熔斷線，禁止新建多頭部位",
                gate_code="REJECT_CIRCUIT_BREAKER"
            )

        # 1.1 微觀訂單流知情毒性檢驗 (Order Flow Toxicity & VPIN Gate)
        # 僅對多頭買單 (BUY) 進行知情逆向選擇拋盤攔截；回補 (BUY_TO_COVER) 與賣單放行以利停損平倉
        if action == OrderAction.BUY:
            eff_dir = vpin_flow_direction or (details.get("vpin_flow_direction") if details else None)
            eff_toxic_sell = is_toxic_sell_hazard or (bool(details.get("is_toxic_sell_hazard")) if details else False)
            is_sell_dump = bool(
                eff_toxic_sell or
                eff_dir == "SELL_DOMINANT" or
                eff_dir is None
            )
            if is_flow_veto_triggered or (vpin_toxicity is not None and vpin_toxicity >= 0.45 and is_sell_dump):
                reject_msg = veto_reason or (
                    f"TOXIC_FLOW_REJECT: VPIN 毒性達 {vpin_toxicity:.2f} (>= 0.45) 且遭遇知情高毒性逆向拋盤，事前風控拒單！"
                    if vpin_toxicity else "TOXIC_FLOW_REJECT: 微觀訂單流知情高毒性拋盤熔斷，禁止做多接刀"
                )
                return RiskGateResult(
                    passed=False,
                    snapped_price=price,
                    reason=reject_msg,
                    gate_code="REJECT_TOXIC_FLOW"
                )



        # 1.2 連虧禁閉與單標的禁空檢驗 (Streak Risk Gate)
        # 平倉/減倉永遠放行，避免風控鎖把既有風險變成無法退出的部位。
        size_mult = 1.0
        effective_max_lots = self.max_single_lots
        is_risk_reducing = (
            (action == OrderAction.SELL and current_position_side == "LONG") or
            (action == OrderAction.BUY_TO_COVER and current_position_side == "SHORT")
        )
        if allow_risk_reducing is not None:
            is_risk_reducing = bool(allow_risk_reducing) and action in (OrderAction.SELL, OrderAction.BUY_TO_COVER)
        elif action in (OrderAction.SELL, OrderAction.BUY_TO_COVER) and current_position_side is None:
            is_risk_reducing = (
                (action == OrderAction.SELL and held_shares >= quantity) or
                (action == OrderAction.BUY_TO_COVER and held_short_shares is not None and held_short_shares >= quantity)
            )
        if self.streak_gate is not None:
            streak_eval = self.streak_gate.evaluate_streak_risk(
                symbol=symbol,
                action=action,
                current_time=current_time,
                current_position_side=current_position_side if is_risk_reducing else None,
                allow_risk_reducing=is_risk_reducing
            )
            if streak_eval["blocked"]:
                return RiskGateResult(
                    passed=False,
                    snapped_price=price,
                    reason=streak_eval["reason"],
                    gate_code=streak_eval["gate_code"],
                    details=streak_eval
                )
            # 若連虧 2 筆，動態調降單筆委託張數上限 (收縮 40%)
            size_mult = streak_eval.get("size_multiplier", 1.0)
            effective_max_lots = max(1, int(self.max_single_lots * size_mult))

        # 2. 法定跳動檔位齒輪咬合 (Tick-Mesh Snapping — 支援多市場 MarketSpec)
        _is_non_twse = self.market_spec is not None and getattr(self.market_spec, "code", "TWSE") != "TWSE"
        _odd_lot_short_allowed = bool(getattr(self.market_spec, "odd_lot_short_allowed", False)) if self.market_spec is not None else False
        is_future = (futures_initial_margin(symbol) > 0 if is_futures_contract is None
                     else bool(is_futures_contract))
        code = symbol.split(".")[0]
        is_etf = not is_future and code.startswith(ETF_CODE_PREFIX)
        if self.enforce_tick_snap:
            if _is_non_twse:
                snapped_price = self.market_spec.snap_price(
                    price, is_sell=(action in (OrderAction.SELL, OrderAction.SHORT_SELL))
                )
            else:
                snapped_price = round_to_tick(price, is_etf=is_etf, is_futures=is_future)
        else:
            snapped_price = price

        lots = quantity // 1000
        if not is_risk_reducing and quantity > effective_max_lots * 1000:
            return RiskGateResult(
                passed=False,
                snapped_price=snapped_price,
                reason=f"SIZE_LIMIT_EXCEEDED: 單筆委託上限 {effective_max_lots} 張 (經風控動態調節)，當前請求 {quantity:,} 股",
                gate_code="REJECT_SIZE_CAP"
            )

        # A reference belongs to a specific session. A stale or malformed
        # supplied value must not silently turn the band check off.
        ordinary_share = (not _is_non_twse and not is_future and len(code) == 4
                          and code.isdigit() and not is_etf)
        if ordinary_share and reference_price is not None:
            try:
                low, high = ordinary_equity_band(reference_price)
            except ValueError:
                return RiskGateResult(False, snapped_price, "INVALID_REFERENCE_PRICE: 無效的開盤參考價",
                                      "REJECT_REFERENCE_PRICE")
            if not low <= price <= high or not low <= snapped_price <= high:
                return RiskGateResult(False, snapped_price, f"PRICE_BAND: 委託價格超出 {low:g} – {high:g} 元",
                                      "REJECT_PRICE_BAND")
        if snapped_price <= 0:
            return RiskGateResult(False, snapped_price, "INVALID_PRICE: 委託價低於最小跳動單位",
                                  "REJECT_INVALID_PRICE")
        if snapshot_close is not None:
            # A frozen bar supplies one executable price, not a live order book.
            # Recalculate all downstream risk and cash checks at that price.
            if (isinstance(snapshot_close, bool) or not math.isfinite(snapshot_close) or snapshot_close <= 0 or
                    (not _is_non_twse and not is_valid_tick_price(snapshot_close, is_etf=is_etf, is_futures=is_future)) or
                    (ordinary_share and (reference_price is None or not low <= snapshot_close <= high))):
                return RiskGateResult(False, snapped_price, "INVALID_SNAPSHOT_PRICE: 收盤價無法核對",
                                      "REJECT_SNAPSHOT")
            buying = action in (OrderAction.BUY, OrderAction.BUY_TO_COVER)
            if (buying and price < snapshot_close) or (not buying and price > snapshot_close):
                return RiskGateResult(False, snapped_price,
                                      f"LIMIT_NOT_MARKETABLE: 限價無法按歷史收盤價 {snapshot_close:g} 元成交",
                                      "REJECT_LIMIT")
            snapped_price = snapshot_close
        if is_future:
            if quantity <= 0 or quantity % 1000 != 0:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=f"INVALID_FUTURES_CONTRACT_QTY: 期貨委託必須為 1,000 股/口整數倍 (實際 {quantity})",
                    gate_code="REJECT_ODD_LOT_FUTURES"
                )
            point_val = 200.0 if "TXF" in symbol else 50.0
            contracts = quantity // 1000
            notional = snapped_price * point_val * contracts
        else:
            notional = snapped_price * quantity

        maximum_notional = self.max_notional_twd * size_mult
        if not is_risk_reducing and notional > maximum_notional:
            return RiskGateResult(
                passed=False,
                snapped_price=snapped_price,
                reason=f"NOTIONAL_LIMIT_EXCEEDED: 委託金額 {notional:,.0f} 元超過單筆上限 {maximum_notional:,.0f} 元",
                gate_code="REJECT_NOTIONAL_CAP"
            )

        if action == OrderAction.SHORT_SELL and (
            current_position_side == "LONG" or held_shares > 0
        ):
            return RiskGateResult(
                passed=False,
                snapped_price=snapped_price,
                reason=f"POSITION_CONFLICT: {symbol} 已有現貨持倉，不可用 SHORT_SELL 覆寫",
                gate_code="REJECT_POSITION_CONFLICT"
            )
        if action == OrderAction.BUY and (
            current_position_side == "SHORT" or (held_short_shares is not None and held_short_shares > 0)
        ):
            return RiskGateResult(
                passed=False,
                snapped_price=snapped_price,
                reason=f"LONG_SHORT_POSITION_CONFLICT: {symbol} 尚有空頭部位，請使用 BUY_TO_COVER 平倉",
                gate_code="REJECT_POSITION_CONFLICT"
            )
        if action == OrderAction.BUY_TO_COVER and (
            current_position_side == "LONG" or held_shares > 0
        ):
            return RiskGateResult(
                passed=False,
                snapped_price=snapped_price,
                reason=f"POSITION_SIDE_MISMATCH: {symbol} 為多頭部位，請使用 SELL 減倉/平倉",
                gate_code="REJECT_POSITION_CONFLICT"
            )

        # 多市場法定稅費預估輔助（非 TWSE 時透過 core.market_spec 精確計算，含 LSE 0.50% SDRT + PTM / US SEC+TAF）
        def _estimate_non_twse_fees(act: OrderAction) -> tuple[float, float]:
            from core.market_spec import evaluate_cross_market_cost
            _d = details or {}
            q = evaluate_cross_market_cost(
                market=self.market_spec.code,
                price=snapped_price,
                shares=quantity,
                is_sell=(act in (OrderAction.SELL, OrderAction.SHORT_SELL)),
                is_etf=bool(_d.get("is_etf", False)),
                is_day_trade=bool(_d.get("is_day_trade", False)),
                is_maker=bool(_d.get("is_maker", False)),
            )
            return float(q["commission"]), float(q["tax"]) + float(q["levy"])

        # 2026-10-17 修復(獨立探針 probe_oms): 單一標的 20% 曝險上限只適用「現貨部位」。
        #   期貨為保證金交易，1 口 TXF 名目即 400 萬（20,000 點 × 200 元），本來就遠高於
        #   一般帳戶淨值的 20%；套用同一上限會把合法避險單全部誤拒。期貨另有保證金充足性
        #   與單筆名目上限把關，此處與 router 撮合層的期貨放行口徑一致。
        if account_equity is not None and not is_future and action in (OrderAction.BUY, OrderAction.SHORT_SELL):
            estimated_costs = 0.0
            if _is_non_twse:
                _ec, _et = _estimate_non_twse_fees(action)
                estimated_costs = _ec + _et
            elif action == OrderAction.BUY:
                estimated_costs = twse_charge(notional, position_commission_rate, minimum_commission_twd)
            elif not is_future:
                estimated_costs = twse_charge(notional, position_commission_rate, minimum_commission_twd)
                estimated_costs += twse_charge(notional, sell_tax_rate(code=symbol))

            position_cap = self.max_single_position_pct * size_mult
            max_position_value = max(0.0, account_equity * position_cap)
            projected_position_value = current_position_value + notional + estimated_costs
            if projected_position_value > max_position_value:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=(
                        f"POSITION_LIMIT_EXCEEDED: 委託後單一標的曝險 {projected_position_value:,.0f} 元 "
                        f"超過帳戶淨值 {position_cap:.0%} 上限 {max_position_value:,.0f} 元"
                    ),
                    gate_code="REJECT_POSITION_CAP",
                    details={"projected_position_value": projected_position_value, "max_position_value": max_position_value}
                )

        # 3.5 單筆最大停損風險硬上限 (2% Hard Risk Cap Invariant)
        if (
            account_equity is not None
            and account_equity > 0
            and stop_loss is not None
            and stop_loss > 0
            and action in (OrderAction.BUY, OrderAction.SHORT_SELL)
        ):
            risk_per_unit = abs(snapped_price - float(stop_loss))
            if is_future:
                point_val = 200.0 if "TXF" in symbol else 50.0
                est_risk = risk_per_unit * point_val * (quantity // 1000)
            else:
                est_risk = risk_per_unit * quantity
            max_risk_twd = account_equity * 0.02
            if est_risk > max_risk_twd + 1e-6:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=(
                        f"RISK_CAP_EXCEEDED: 單筆預估停損風險 {est_risk:,.0f} 元 "
                        f"超過帳戶淨值 2% 硬上限 {max_risk_twd:,.0f} 元"
                    ),
                    gate_code="REJECT_RISK_CAP",
                    details={"estimated_risk_twd": round(est_risk, 2), "max_risk_twd": round(max_risk_twd, 2)}
                )

        # 4. 裸賣空頭攔截
        if action == OrderAction.SELL:
            if held_shares < quantity:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=f"NAKED_SHORT_PROHIBITED: 當前持股 {held_shares:,} 股，不足以賣出 {quantity:,} 股 (禁止裸賣)",
                    gate_code="REJECT_NAKED_SHORT"
                )

        # 4-1. 融券/借券賣出微觀結構檢驗 (SHORT_SELL)
        if action == OrderAction.SHORT_SELL:
            # 依市場法規檢驗零股放空限制（台股嚴禁零股融券；LSE/US 等允許單股放空）
            if quantity <= 0 or ((not _odd_lot_short_allowed or is_future) and quantity % 1000 != 0):
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=f"ODD_LOT_SHORT_PROHIBITED: 台股法規嚴禁盤中零股融券/借券賣出，委託股數必須為 1,000 股整倍數 (當前請求 {quantity:,} 股)",
                    gate_code="REJECT_ODD_LOT_SHORT"
                )
            # 融券/期貨賣出保證金與交易稅費充足性
            if is_future:
                # 2026-10-17 (SSOT): 原始保證金基準統一從 trading_constants 取數。舊碼在此硬編
                #   300_000/75_000，既與 router 各自的算式重複（漏改即風控與結算不同步），
                #   也漏掉了小台 MXF。SSOT 查無基準時 fail-closed，不得以 0 保證金放行。
                contracts = max(1, quantity // 1000)
                margin_per = futures_initial_margin(symbol)
                if margin_per <= 0.0:
                    # SSOT 查無原始保證金基準 → 不得以 0 保證金放行（會建立沒有 margin_deposit
                    #   的部位，讓維持率／追繳／斷頭全部失效）—— fail-closed。
                    return RiskGateResult(
                        passed=False,
                        snapped_price=snapped_price,
                        reason=f"UNKNOWN_FUTURES_MARGIN: 無法對 {symbol} 取得原始保證金基準 (SSOT)，拒絕建倉",
                        gate_code="REJECT_INSUFFICIENT_MARGIN"
                    )
                est_comm = max(BROKER_MIN_COMMISSION_TWD, contracts * 50.0)
                fut_point_val = 200.0 if "TXF" in symbol else 50.0
                est_tax = round(snapped_price * fut_point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
                margin_required = margin_per * contracts + est_comm + est_tax
                reject_msg = f"INSUFFICIENT_MARGIN: 台指期/小台放空需保證金與稅費共 {margin_required:,.0f} 元，帳戶可用現金僅 {cash_balance:,.0f} 元"
            elif _is_non_twse:
                est_comm, est_tax = _estimate_non_twse_fees(OrderAction.SHORT_SELL)
                margin_required = notional * 0.90 + est_comm + est_tax
                reject_msg = f"INSUFFICIENT_MARGIN: 放空需 90% 保證金與稅費共 {margin_required:,.2f}，帳戶可用現金僅 {cash_balance:,.2f}"
            else:
                est_comm = twse_charge(notional, position_commission_rate, minimum_commission_twd)
                est_tax = twse_charge(notional, sell_tax_rate(code=symbol)) # 遵守 SSOT (股票 0.3%, ETF 0.1%)
                margin_required = notional * 0.90 + est_comm + est_tax
                reject_msg = f"INSUFFICIENT_MARGIN: 融券賣出需 90% 保證金與稅費共 {margin_required:,.0f} 元，帳戶可用現金僅 {cash_balance:,.0f} 元"

            if margin_required > cash_balance:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=reject_msg,
                    gate_code="REJECT_INSUFFICIENT_MARGIN"
                )

        # 5. 買進與回補現金充足性檢驗
        if action == OrderAction.BUY:
            if is_future:
                # 2026-10-17 修復(獨立探針 probe_oms): 期貨多單需的是保證金 + 每口手續費，不是
                #   全額價款 —— 舊碼以 notional（20,000 × 1,000 = 2,000 萬）要求現金，任何帳戶
                #   都建立不了台指期多單（實測 5M 帳戶被拒 INSUFFICIENT_CASH: 需 20,017,100）。
                #   口數亦必須是 1,000（1 口）整倍數，不得以 max(1, quantity // 1000) 悄悄進位。
                if quantity % 1000 != 0:
                    return RiskGateResult(
                        passed=False,
                        snapped_price=snapped_price,
                        reason=f"INVALID_FUTURES_CONTRACT_SIZE: 期貨口數必須為 1,000 (1 口) 整倍數，當前請求 {quantity:,}",
                        gate_code="REJECT_INVALID_QUANTITY"
                    )
                contracts = quantity // 1000
                margin_per = futures_initial_margin(symbol)
                if margin_per <= 0.0:
                    return RiskGateResult(
                        passed=False,
                        snapped_price=snapped_price,
                        reason=f"UNKNOWN_FUTURES_MARGIN: 無法對 {symbol} 取得原始保證金基準 (SSOT)，拒絕建倉",
                        gate_code="REJECT_INSUFFICIENT_MARGIN"
                    )
                margin_required = margin_per * contracts
                est_comm = max(BROKER_MIN_COMMISSION_TWD, contracts * 50.0)
                fut_point_val = 200.0 if "TXF" in symbol else 50.0
                est_tax = round(snapped_price * fut_point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
                total_required = margin_required + est_comm + est_tax
                if total_required > cash_balance:
                    return RiskGateResult(
                        passed=False,
                        snapped_price=snapped_price,
                        reason=f"INSUFFICIENT_MARGIN: 台指期/小台做多需保證金 {margin_required:,.0f} 元與稅費 {est_comm + est_tax:,.0f} 元"
                               f"共 {total_required:,.0f} 元，帳戶可用現金僅 {cash_balance:,.0f} 元",
                        gate_code="REJECT_INSUFFICIENT_MARGIN"
                    )
            elif _is_non_twse:
                est_comm, est_tax = _estimate_non_twse_fees(OrderAction.BUY)
                total_required = notional + est_comm + est_tax
                if total_required > cash_balance:
                    return RiskGateResult(
                        passed=False,
                        snapped_price=snapped_price,
                        reason=f"INSUFFICIENT_CASH: 買進含稅費需 {total_required:,.2f}，帳戶可用現金僅 {cash_balance:,.2f}",
                        gate_code="REJECT_INSUFFICIENT_FUNDS"
                    )
            else:
                est_comm = twse_charge(notional, position_commission_rate, minimum_commission_twd)
                total_required = notional + est_comm
                if total_required > cash_balance:
                    return RiskGateResult(
                        passed=False,
                        snapped_price=snapped_price,
                        reason=f"INSUFFICIENT_CASH: 買進需 {total_required:,.0f} 元，帳戶可用現金僅 {cash_balance:,.0f} 元",
                        gate_code="REJECT_INSUFFICIENT_FUNDS"
                    )
        elif action == OrderAction.BUY_TO_COVER:
            # 依市場法規檢驗回補單位（台股融券/期貨須 1,000 股整倍數；LSE/US 允許單股回補）
            if quantity <= 0 or ((not _odd_lot_short_allowed or is_future) and quantity % 1000 != 0):
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=(
                        f"ODD_LOT_SHORT_COVER_PROHIBITED: 台股法規禁止以零股融券/期貨買進回補，"
                        f"回補股數必須為 1,000 股整倍數 (當前請求 {quantity:,} 股)"
                    ),
                    gate_code="REJECT_ODD_LOT_SHORT"
                )
            if held_short_shares is not None and held_short_shares < quantity:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=f"NO_SHORT_POSITION_TO_COVER: 當前空頭部位 {held_short_shares:,} 股，不足以回補 {quantity:,} 股",
                    gate_code="REJECT_OVER_COVER"
                )
            est_tax = 0.0
            if is_future:
                contracts = max(1, quantity // 1000)
                est_comm = max(BROKER_MIN_COMMISSION_TWD, contracts * 50.0)
                fut_point_val = 200.0 if "TXF" in symbol else 50.0
                est_tax = round(snapped_price * fut_point_val * contracts * INDEX_FUTURES_TAX_RATE, 2)
            elif _is_non_twse:
                est_comm, est_tax = _estimate_non_twse_fees(OrderAction.BUY_TO_COVER)
            else:
                est_comm = twse_charge(notional, position_commission_rate, minimum_commission_twd)

            if short_margin_deposit > 0 and held_short_shares and held_short_shares > 0:
                cover_ratio = min(1.0, quantity / held_short_shares)
                released_margin = short_margin_deposit * cover_ratio
                if is_future:
                    point_val = 200.0 if "TXF" in symbol else 50.0
                    contracts = max(1, quantity // 1000)
                    gross_pnl = (short_avg_cost - snapped_price) * point_val * contracts
                else:
                    gross_pnl = (short_avg_cost - snapped_price) * quantity
                net_settlement = released_margin + gross_pnl - est_comm - est_tax
                required_extra_cash = max(0.0, -net_settlement)
            else:
                required_extra_cash = est_comm + est_tax

            if required_extra_cash > cash_balance:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=f"INSUFFICIENT_CASH_TO_COVER: 回補扣除釋放保證金後尚需現金 {required_extra_cash:,.0f} 元，帳戶可用現金僅 {cash_balance:,.0f} 元",
                    gate_code="REJECT_INSUFFICIENT_FUNDS"
                )

        # 6. 摩擦力吞噬與淨盈虧比檢驗 (選用)
        if self.enforce_friction_check and not is_risk_reducing and stop_loss and take_profit:
            frict_res = TradingFrictionEngine.calculate_net_rr(
                entry_price=snapped_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                shares=quantity,
                is_short=(action in (OrderAction.SELL, OrderAction.SHORT_SELL)),
                code=symbol
            )
            if frict_res.net_rr < self.min_net_rr:
                return RiskGateResult(
                    passed=False,
                    snapped_price=snapped_price,
                    reason=f"FRICTION_DOMINATED: 扣除稅費滑價後淨 RR 僅 {frict_res.net_rr:.2f}:1，低於機構門檻 {self.min_net_rr}:1",
                    gate_code="REJECT_FRICTION_DRAG",
                    details={"friction": frict_res.__dict__}
                )

        return RiskGateResult(
            passed=True,
            snapped_price=snapped_price,
            reason="風控檢驗通過",
            gate_code="PASS",
            details={"notional_twd": notional, "lots": lots}
        )

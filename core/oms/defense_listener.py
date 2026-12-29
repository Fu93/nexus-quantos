# -*- coding: utf-8 -*-
"""
core/oms/defense_listener.py
================================================================================
微觀盤口驅動動態防守監聽器 (Real-Time Microstructure Defense & Ratchet Stop Listener)
================================================================================
量化原理與架構：
1. 訂閱微秒級跨行程共享記憶體環形隊列 (SharedMemoryRingBuffer)。
2. 直接整合 PositionLifecycleEngine (波幅棘輪 Chandelier Exit 2.0 與法定保本推損 Breakeven Lock)。
3. 當即時盤口市價或買賣一檔穿透最嚴格防守線 (effective_stop) 時，於亞 5 毫秒內自主向 OMS 發起平倉。
4. 內建防重入互斥鎖 (Deduplication Guard)，杜絕高頻重複拋單。
5. 紀錄微秒級反應延遲與觸發審計日誌 (Trigger Audit Trail)。
6. 嚴格遵循機構級終端規範，零裝飾 Emoji。
"""

import sys
import time
import math
from decimal import Decimal
import logging
import threading
from typing import Dict, Any, List, Optional, Callable
from dataclasses import dataclass, field, asdict

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from core.shared_memory_ring_buffer import SharedMemoryRingBuffer
from core.position_lifecycle_engine import PositionLifecycleEngine, TrailingStopState
from core.oms.router import BaseBrokerClient, PaperBrokerClient
from core.oms.order import OrderAction, OrderPriceType

logger = logging.getLogger("defense_listener")


def _trade_symbol(value):
    return value.strip().upper().removesuffix(".TWO").removesuffix(".TW") if isinstance(value, str) else ""


def _eligible_trade(tick, now_ns=None):
    """Only fresh executions can move triggers, stops or position extrema.

    The local process_tick convenience API accepts an immediate observation
    without a message-type field. Shared-memory readers require typed slots.
    """
    if not isinstance(tick, dict) or not isinstance(tick.get("symbol"), str):
        return False
    kind = tick.get("msg_type", 1)
    if type(kind) is not int or kind != 1 or tick.get("is_simulated", False) is not False:
        return False
    if tick.get("is_stale") or tick.get("is_live", True) is not True:
        return False
    source = str(tick.get("source") or "").upper()
    if (str(tick.get("data_quality", "LIVE")).upper() != "LIVE"
            or any(word in source for word in ("SIMULATED", "REPLAY", "SYNTHETIC", "EOD", "MOCK", "UNAVAILABLE"))):
        return False
    if "timestamp_ns" in tick:
        stamp = tick["timestamp_ns"]
        if type(stamp) is not int or stamp <= 0 or abs((now_ns or time.time_ns()) - stamp) > 10_000_000_000:
            return False
    for key in ("price", "bid1", "ask1", "volume", "bid_vol1", "ask_vol1", "vol_pace", "pace_ratio", "obi"):
        raw = tick.get(key, 0)
        if type(raw) not in (int, float) or not -1 <= raw < 1e18 or not math.isfinite(raw):
            return False
        if (key == "obi" and raw > 1) or (key != "obi" and raw < 0):
            return False
    bid, ask = tick.get("bid1", 0), tick.get("ask1", 0)
    return tick.get("price", 0) > 0 and not (bid and ask and bid >= ask)


@dataclass
class ManagedDefensePosition:
    """受動態防守監控之持倉標的物件"""
    symbol: str
    direction: str = "LONG"               # "LONG" | "SHORT"
    shares: int = 1000                    # 持倉股數
    entry_price: float = 0.0              # 進場均價
    peak_high: float = 0.0                # 歷史最高峰值
    peak_low: float = 0.0                 # 歷史最低谷值 (做空專用)
    initial_stop: float = 0.0             # 初始結構停損價
    tp1_price: float = 0.0                # 第一獲利目標 (保本推損觸發線)
    tp2_price: Optional[float] = None     # 第二獲利目標
    atr_14: float = 0.0                   # 14日真實波幅
    tick_unit: float = 0.5                # 跳動檔位大小
    atr_multiplier: float = 2.5           # Chandelier 吊燈乘數
    entry_low: Optional[float] = None     # 計畫進場區下限
    entry_high: Optional[float] = None    # 計畫進場區上限
    avg_5d_vol: float = 0.0               # 5日均量 (用於量能投影比計算)
    is_triggered: bool = False            # 是否已觸發平倉防守 (防重複)
    is_aborted: bool = False              # 是否觸發逆向選擇撤單
    last_effective_stop: float = 0.0      # 最新計算之有效停損線
    last_ratchet_stage: str = "INITIAL"   # 棘輪所屬階段
    trigger_order_id: Optional[str] = None
    trigger_audit_record: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class RealtimeDefenseListener:
    """
    微觀訂單流與動態波幅棘輪防守監聽器
    """

    def __init__(
        self,
        broker_client: BaseBrokerClient,
        shm_buffer: Optional[SharedMemoryRingBuffer] = None,
        poll_interval_sec: float = 0.001
    ):
        self.broker_client = broker_client
        self.shm_buffer = shm_buffer
        self.poll_interval_sec = max(0.0001, poll_interval_sec)

        # 受管理持倉字典: {symbol: ManagedDefensePosition}
        self.managed_positions: Dict[str, ManagedDefensePosition] = {}
        self._positions_lock = threading.Lock()

        # 狀態控制
        self._stop_event = threading.Event()
        self._listener_thread: Optional[threading.Thread] = None

        # 審計與遙測指標
        self._total_ticks_inspected = 0
        self._total_triggers_fired = 0
        self._trigger_latencies_ms: List[float] = []
        self._trigger_audit_log: List[Dict[str, Any]] = []

    def register_position(
        self,
        symbol: str,
        direction: str = "LONG",
        shares: Optional[int] = None,
        entry_price: Optional[float] = None,
        initial_stop: Optional[float] = None,
        tp1_price: Optional[float] = None,
        tp2_price: Optional[float] = None,
        atr_14: Optional[float] = None,
        tick_unit: Optional[float] = None,
        atr_multiplier: float = 2.5,
        entry_low: Optional[float] = None,
        entry_high: Optional[float] = None,
        avg_5d_vol: float = 0.0
    ) -> ManagedDefensePosition:
        """
        註冊需受即時動態棘輪防守之持倉標的
        """
        norm_sym = _trade_symbol(symbol)
        norm_dir = direction.strip().upper()
        from core.tick_mesh import ceil_to_tick, floor_to_tick, get_tick_size, tw_tick_flags
        if not norm_sym or norm_dir not in {"LONG", "SHORT"} or not isinstance(shares, int) or shares <= 0:
            raise ValueError("A position requires a symbol, direction and positive share count")
        if any(v is None or not math.isfinite(v) or v <= 0 for v in (entry_price, atr_14, atr_multiplier)):
            raise ValueError("A position requires a positive entry, ATR and multiplier")
        flags = tw_tick_flags(norm_sym)
        if tick_unit is None:
            tick_unit = get_tick_size(entry_price, **flags)
        if initial_stop is None or tp1_price is None:
            # Compute exact percentage levels before applying directional tick rounding.
            entry = Decimal(str(entry_price))
            lower = float(entry * Decimal("0.95"))
            upper = float(entry * Decimal("1.05"))
            is_long = norm_dir == "LONG"
            # Round automatic stops toward entry to cap risk, targets away from entry.
            align = ceil_to_tick if is_long else floor_to_tick
            if initial_stop is None:
                initial_stop = align(lower if is_long else upper, **flags)
                if (is_long and initial_stop >= entry_price) or (not is_long and initial_stop <= entry_price):
                    raise ValueError("No valid stop tick within the risk limit")
            if tp1_price is None:
                tp1_price = align(upper if is_long else lower, **flags)
        if any(not math.isfinite(v) or v <= 0 for v in (initial_stop, tp1_price, tick_unit)):
            raise ValueError("Invalid defense price or tick")
        init_peak_h = entry_price if norm_dir == "LONG" else 0.0
        init_peak_l = entry_price if norm_dir == "SHORT" else 0.0

        pos = ManagedDefensePosition(
            symbol=norm_sym,
            direction=norm_dir,
            shares=shares,
            entry_price=entry_price,
            peak_high=init_peak_h,
            peak_low=init_peak_l,
            initial_stop=initial_stop,
            tp1_price=tp1_price,
            tp2_price=tp2_price,
            atr_14=atr_14,
            tick_unit=tick_unit,
            atr_multiplier=atr_multiplier,
            entry_low=entry_low,
            entry_high=entry_high,
            avg_5d_vol=avg_5d_vol,
            is_triggered=False,
            is_aborted=False,
            last_effective_stop=initial_stop,
            last_ratchet_stage="INITIAL"
        )

        with self._positions_lock:
            self.managed_positions[norm_sym] = pos

        logger.info(
            f"[RealtimeDefenseListener] 已註冊動態防守標的 {norm_sym}: "
            f"方向={norm_dir}, 股數={shares}, 成本={entry_price}, 初始停損={initial_stop}, TP1={tp1_price}"
        )
        return pos

    def unregister_position(self, symbol: str) -> bool:
        """解除特定標的之防守監控"""
        norm_sym = _trade_symbol(symbol)
        with self._positions_lock:
            if norm_sym in self.managed_positions:
                del self.managed_positions[norm_sym]
                return True
        return False

    def start(self):
        """啟動背景監聽執行緒"""
        if self._listener_thread is not None and self._listener_thread.is_alive():
            return
        self._stop_event.clear()
        self._listener_thread = threading.Thread(
            target=self._run_loop,
            name="RealtimeDefenseListenerThread",
            daemon=True
        )
        self._listener_thread.start()
        logger.info("[RealtimeDefenseListener] 即時微觀防守監聽線程已啟動")

    def stop(self, timeout: float = 2.0):
        """安全停止背景監聽執行緒"""
        self._stop_event.set()
        if self._listener_thread is not None:
            self._listener_thread.join(timeout=timeout)
            self._listener_thread = None
        logger.info("[RealtimeDefenseListener] 即時微觀防守監聽線程已終止")

    def _run_loop(self):
        """SharedMemoryRingBuffer 輪詢主迴圈"""
        while not self._stop_event.is_set():
            try:
                processed_any = self.poll_once()
                if not processed_any:
                    time.sleep(self.poll_interval_sec)
            except Exception as e:
                logger.error(f"[RealtimeDefenseListener] 輪詢迴圈異常: {e}", exc_info=True)
                time.sleep(0.01)

    def poll_once(self) -> bool:
        """
        單次輪詢共享記憶體槽位並處理。
        若讀取並處理了任一 slot 則回傳 True，否則 False。
        """
        if self.shm_buffer is None:
            return False

        slots = self.shm_buffer.read_latest_slots(max_count=256)
        if not slots:
            return False

        for slot in slots:
            if isinstance(slot, dict) and "msg_type" in slot and "timestamp_ns" in slot:
                self.process_tick(slot)
        return True

    def process_tick(self, tick: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        處理單筆行情 Tick，執行棘輪重算與亞 5 毫秒防守擊發。
        若觸發平倉，回傳結構化 Audit 紀錄，否則回傳 None。
        """
        t0 = time.perf_counter()
        self._total_ticks_inspected += 1

        if not _eligible_trade(tick):
            return None
        sym = _trade_symbol(tick["symbol"])
        if not sym:
            return None

        with self._positions_lock:
            pos = self.managed_positions.get(sym)
            if pos is None or pos.is_triggered or getattr(pos, "_exit_in_flight", False):
                return None

        price = float(tick.get("price", 0.0))
        if price <= 0:
            return None

        bid1 = float(tick.get("bid1", 0.0))
        ask1 = float(tick.get("ask1", 0.0))
        is_short = (pos.direction == "SHORT")

        # 1. 更新極值歷史
        if is_short:
            if pos.peak_low <= 0 or price < pos.peak_low:
                pos.peak_low = price
        else:
            if price > pos.peak_high:
                pos.peak_high = price

        # 2. 呼叫 PositionLifecycleEngine 計算動態棘輪防守線
        from core.tick_mesh import tw_tick_flags
        trailing_state: TrailingStopState = PositionLifecycleEngine.compute_dynamic_stop(
            tick_flags=tw_tick_flags(pos.symbol),
            symbol=pos.symbol,
            entry_price=pos.entry_price,
            current_price=price,
            peak_high=pos.peak_high,
            initial_stop=pos.initial_stop,
            tp1_price=pos.tp1_price,
            tp2_price=pos.tp2_price,
            atr_14=pos.atr_14,
            tick_unit=pos.tick_unit,
            atr_multiplier=pos.atr_multiplier,
            is_short=is_short,
            peak_low=pos.peak_low
        )

        pos.last_effective_stop = trailing_state.effective_stop
        pos.last_ratchet_stage = trailing_state.ratchet_stage

        # 3. 判斷是否穿價觸發防守
        # 多頭: 市價 <= 停損線，或買一價 <= 停損線 (流動性破位)
        # 空頭: 市價 >= 停損線，或賣一價 >= 停損線
        is_breached = False
        breach_price = price
        effective_stop = trailing_state.effective_stop

        if not is_short:
            if price <= effective_stop:
                is_breached = True
                breach_price = price
            elif bid1 > 0 and bid1 <= effective_stop:
                is_breached = True
                breach_price = bid1
        else:
            if price >= effective_stop:
                is_breached = True
                breach_price = price
            elif ask1 > 0 and ask1 >= effective_stop:
                is_breached = True
                breach_price = ask1

        if not is_breached:
            return None

        # 4. 觸發防守：原子鎖標記「嘗試中」，待 OMS 真實受理成功後才視為已觸發，
        #    避免「訂單被拒卻標記 is_triggered=True」導致部位永久裸露（舊碼缺陷）。
        with self._positions_lock:
            if self.managed_positions.get(sym) is not pos or pos.is_triggered or getattr(pos, "_exit_in_flight", False):
                return None
            pos._exit_in_flight = True

        # 5. 向 OMS 發起即時平倉委託（精確零股平倉，不可截斷成整張）
        # 2026-10-11 修復(P0-4, 深度審計): 舊碼 `exit_lots = max(1, pos.shares // 1000)`
        #   (a) 零股部位 (如 2330 持有 500 股) 會被截成 0 → max(1) 反向湊成 1 張(1000股) → 超賣裸空；
        #   (b) 高價權值股受 20% 上限制僅能買 0.6 張時，平倉湊整張會放大過平。
        #   改以「精確股數」下單（submit_order 支援 quantity=shares 直通），與現貨零股合規一致。
        exit_action = OrderAction.BUY_TO_COVER if is_short else OrderAction.SELL
        exit_shares = int(pos.shares)
        order_price = effective_stop

        # 以強型別 Order 直通精確股數（含零股），避免 lots*1000 截斷造成超賣/裸空。
        from core.oms.order import Order, OrderStatus as _OS
        exit_order = Order(
            order_id=f"DEF-EXIT-{pos.symbol}-{int(time.time_ns())}",
            stock_id=pos.symbol,
            action=exit_action,
            quantity=exit_shares,
            price=order_price,
            order_type=OrderPriceType.LMT,
            status=_OS.PENDING
        )
        order_res = self.broker_client.submit_order(order=exit_order)

        latency_ms = (time.perf_counter() - t0) * 1000.0
        self._trigger_latencies_ms.append(latency_ms)
        self._total_triggers_fired += 1

        order_status = str(order_res.get("status", ""))
        order_id = order_res.get("order_id", "")
        # 僅在 OMS 真實受理（FILLED / SUBMITTED / PARTIAL_FILLED）時，才標記終態防重入；
        # 若被風控/現金閘門拒絕，則釋放 in_flight 讓下一根 K 棒可再次嘗試平倉。
        if order_status in ("FILLED", "SUBMITTED", "PARTIAL_FILLED", "PARTIALLY_FILLED"):
            with self._positions_lock:
                pos.is_triggered = True
                pos._exit_in_flight = False
        else:
            with self._positions_lock:
                pos._exit_in_flight = False
            logger.error(
                f"[RealtimeDefenseListener] 防守平倉被拒，標的 {pos.symbol} 仍裸露未平: "
                f"{order_res.get('error_reason', order_status)}"
            )
            return None

        pos.trigger_order_id = order_id

        # 6. 生成嚴謹的金融審計紀錄 (Trigger Audit Trail)
        audit_record = {
            "timestamp_ns": tick.get("timestamp_ns", int(time.time_ns())),
            "symbol": pos.symbol,
            "direction": pos.direction,
            "shares": pos.shares,
            "entry_price": pos.entry_price,
            "peak_price": pos.peak_low if is_short else pos.peak_high,
            "trigger_price": breach_price,
            "effective_stop": effective_stop,
            "ratchet_stage": trailing_state.ratchet_stage,
            "unrealized_pnl_pct": trailing_state.unrealized_pnl_pct,
            "locked_profit_pct": trailing_state.locked_profit_pct,
            "order_id": order_id,
            "order_status": order_res.get("status", "SUBMITTED"),
            "reaction_latency_ms": round(latency_ms, 3)
        }
        pos.trigger_audit_record = audit_record
        self._trigger_audit_log.append(audit_record)

        logger.warning(
            f"[RealtimeDefenseListener] 防守線擊發! {pos.symbol} 觸發價={breach_price:.2f}, "
            f"防守線={effective_stop:.2f}, 階段={trailing_state.ratchet_stage}, "
            f"延遲={latency_ms:.3f}ms, 委託={order_id}"
        )
        return audit_record

    def inspect_watchdog(self, tick: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        微觀看門狗：盤中逆向選擇 (Adverse Selection) 爆量撤單與主力假單抽單熔斷
        """
        if not _eligible_trade(tick):
            return None
        sym = _trade_symbol(tick["symbol"])
        if not sym:
            return None

        with self._positions_lock:
            pos = self.managed_positions.get(sym)
            if pos is None or pos.is_aborted or pos.is_triggered:
                return None

        price = float(tick.get("price", 0.0))
        vol = float(tick.get("volume", 0.0))
        pace_ratio = float(tick.get("pace_ratio", 0.0))
        b_vol = float(tick.get("bid_vol1", 0.0))
        a_vol = float(tick.get("ask_vol1", 0.0))
        obi = float(tick.get("obi", 0.0))
        if b_vol + a_vol > 0 and obi == 0.0:
            obi = (b_vol - a_vol) / (b_vol + a_vol)

        # 1. 檢驗逆向選擇下殺 (Adverse Selection: 踩入進場下緣伴隨爆量殺盤 Pace >= 1.4x)
        if pos.entry_low is not None and price <= pos.entry_low and pace_ratio >= 1.40:
            with self._positions_lock:
                pos.is_aborted = True

            record = {
                "timestamp_ns": tick.get("timestamp_ns", int(time.time_ns())),
                "symbol": pos.symbol,
                "event": "ADVERSE_SELECTION_ALERT",
                "price": price,
                "entry_low": pos.entry_low,
                "pace_ratio": pace_ratio,
                "action": "EMERGENCY_CANCEL_BUYS",
                "desc": f"進場區遭遇爆量下殺 (Pace {pace_ratio:.2f}x >= 1.4x)，觸發逆向選擇熔斷撤單"
            }
            self._trigger_audit_log.append(record)
            logger.warning(f"[RealtimeDefenseListener] 逆向選擇熔斷: {sym} {record['desc']}")
            return record

        # 2. 檢驗主力假單抽單 (Spoofing Cancel: 買盤抽單出逃 OBI < -0.40)
        if obi < -0.40 and b_vol > 0 and (b_vol / (a_vol + 1.0)) < 0.25:
            record = {
                "timestamp_ns": tick.get("timestamp_ns", int(time.time_ns())),
                "symbol": pos.symbol,
                "event": "SPOOFING_CANCEL_ALERT",
                "price": price,
                "obi": round(obi, 3),
                "action": "WARN_SPOOFING_FLIGHT",
                "desc": f"委託簿買盤抽單嚴重 (OBI {obi:.2f} < -0.40)，防範主力假掛單誘多"
            }
            return record

        return None

    def get_defense_telemetry(self) -> Dict[str, Any]:
        """取得監聽器綜合遙測與延遲效能指標"""
        avg_lat = (
            round(sum(self._trigger_latencies_ms) / len(self._trigger_latencies_ms), 3)
            if self._trigger_latencies_ms else 0.0
        )
        max_lat = (
            round(max(self._trigger_latencies_ms), 3)
            if self._trigger_latencies_ms else 0.0
        )
        with self._positions_lock:
            managed_count = len(self.managed_positions)
            active_count = sum(1 for p in self.managed_positions.values() if not p.is_triggered)
            triggered_count = sum(1 for p in self.managed_positions.values() if p.is_triggered)

        return {
            "is_running": self._listener_thread is not None and self._listener_thread.is_alive(),
            "total_ticks_inspected": self._total_ticks_inspected,
            "total_triggers_fired": self._total_triggers_fired,
            "managed_positions_count": managed_count,
            "active_positions_count": active_count,
            "triggered_positions_count": triggered_count,
            "avg_reaction_latency_ms": avg_lat,
            "max_reaction_latency_ms": max_lat,
            "sub_5ms_compliance": max_lat < 5.0 if max_lat > 0 else True,
            "recent_audit_records": self._trigger_audit_log[-10:]
        }


from core.oms.capital_allocator import (
    ConcurrentCapitalAllocator,
    AllocationCandidate,
    AllocationDecision
)


@dataclass
class ManagedPendingEntry:
    """受盤中突破監控之候選進場標的 (來自 MACD / 漏斗之 SIGNAL_PENDING)"""
    symbol: str
    entry_trigger: float                  # 突破買進觸發價 (KeyBar High)
    stop_price: float                     # 防守停損價 (KeyBar Low / ATR 停損)
    suggested_shares: int                 # 0.5% 風險預算精算股數
    action: OrderAction = OrderAction.BUY # BUY (做多突破) | SHORT_SELL (破底放空)
    tp1_price: Optional[float] = None     # 1.5R 保本目標
    tp2_price: Optional[float] = None     # 2.5R 追蹤停利目標
    min_volume_pace: float = 1.0          # 量能爆發比門檻 (如 >= 1.2x 均量)
    rank_ic: float = 0.0                  # 滾動 Rank IC
    win_rate: float = 0.50                # 預期勝率
    reward_risk: float = 1.5              # 淨盈虧比
    signal_strength: float = 1.0          # 訊號共振強度 (1.0~3.0)
    is_triggered: bool = False            # 是否已擊發委託
    order_id: Optional[str] = None        # 擊發後取得之委託單號
    created_at: float = field(default_factory=time.time)
    _in_flight: bool = field(default=False, init=False, repr=False)
    _last_observation_ns: int = field(default=0, init=False, repr=False)


class RealtimeEntryTriggerListener:
    """
    盤中候選標的突破即時自動委託監聽器 (Real-time Entry Trigger Listener)
    專責將 SIGNAL_PENDING 標的在盤中 High/Close 穿透 entry_trigger 時，
    於亞 5 毫秒內自動轉換為實體限價委託單送交 OMS。
    內建 ConcurrentCapitalAllocator 多標的並發資金競態分配器，防範逆向選擇。
    """
    def __init__(
        self,
        broker_client: BaseBrokerClient,
        shm_buffer: Optional[SharedMemoryRingBuffer] = None,
        capital_allocator: Optional[ConcurrentCapitalAllocator] = None,
        poll_interval_sec: float = 0.001
    ):
        self.broker_client = broker_client
        self.shm_buffer = shm_buffer
        self.capital_allocator = capital_allocator or ConcurrentCapitalAllocator()
        self.poll_interval_sec = max(0.0001, poll_interval_sec)

        self.pending_entries: Dict[str, ManagedPendingEntry] = {}
        self._entries_lock = threading.Lock()
        self._allocation_lock = threading.RLock()

        self._stop_event = threading.Event()
        self._listener_thread: Optional[threading.Thread] = None
        self._total_ticks_inspected = 0
        self._total_entries_fired = 0
        self._total_entries_preempted = 0
        self._trigger_audit_log: List[Dict[str, Any]] = []

    def register_candidate(
        self,
        symbol: str,
        entry_trigger: float,
        stop_price: float,
        suggested_shares: int,
        action: OrderAction = OrderAction.BUY,
        tp1_price: Optional[float] = None,
        tp2_price: Optional[float] = None,
        min_volume_pace: float = 1.0,
        rank_ic: float = 0.0,
        win_rate: float = 0.50,
        reward_risk: float = 1.5,
        signal_strength: float = 1.0
    ) -> ManagedPendingEntry:
        """註冊 SIGNAL_PENDING 候選標的並配置阿爾法品質評分"""
        clean_sym = _trade_symbol(symbol)
        if not clean_sym or type(suggested_shares) is not int or suggested_shares <= 0:
            raise ValueError("A symbol and whole, positive shares are required")
        action = OrderAction(action)
        if action not in (OrderAction.BUY, OrderAction.SHORT_SELL):
            raise ValueError("Only opening orders can be registered")
        values = (entry_trigger, stop_price, min_volume_pace, rank_ic, win_rate, reward_risk, signal_strength)
        if (not all(type(v) in (int, float) and math.isfinite(v) for v in values)
                or min(entry_trigger, stop_price) <= 0 or min_volume_pace < 0 or not 0 <= win_rate <= 1
                or (action == OrderAction.BUY and stop_price >= entry_trigger)
                or (action == OrderAction.SHORT_SELL and stop_price <= entry_trigger)):
            raise ValueError("Invalid entry thresholds")
        cand = ManagedPendingEntry(
            symbol=clean_sym,
            entry_trigger=float(entry_trigger),
            stop_price=float(stop_price),
            suggested_shares=int(suggested_shares),
            action=action,
            tp1_price=tp1_price,
            tp2_price=tp2_price,
            min_volume_pace=min_volume_pace,
            rank_ic=rank_ic,
            win_rate=win_rate,
            reward_risk=reward_risk,
            signal_strength=signal_strength
        )
        with self._allocation_lock, self._entries_lock:
            self.pending_entries[clean_sym] = cand
        logger.info(
            f"[EntryListener] 成功掛載候選標的: {clean_sym} 動作={action.value} "
            f"觸發價={entry_trigger} 預算股數={suggested_shares} RankIC={rank_ic:.3f} WinRate={win_rate*100:.1f}%"
        )
        return cand

    def unregister_candidate(self, symbol: str):
        clean_sym = _trade_symbol(symbol)
        with self._allocation_lock, self._entries_lock:
            self.pending_entries.pop(clean_sym, None)

    def _extract_broker_financials(self) -> Dict[str, float]:
        """從 broker_client 提取最新權益、現金與已用曝險"""
        account = self.broker_client
        cash = getattr(account, "cash", None)
        positions = getattr(account, "positions", None)
        if type(cash) not in (int, float) or not math.isfinite(cash) or cash < 0 or not isinstance(positions, dict):
            raise ValueError("Missing or invalid available capital")
        equity = account.update_mark_to_market() if hasattr(account, "update_mark_to_market") else None
        if type(equity) not in (int, float) or not math.isfinite(equity) or equity <= 0:
            raise ValueError("Missing or invalid account equity")
        invested = 0.0
        for p in list(positions.values()):
            shares = p.get("shares") if isinstance(p, dict) else None
            price = p.get("last_price", p.get("avg_cost")) if isinstance(p, dict) else None
            if (type(shares) is not int or type(price) not in (int, float)
                    or not math.isfinite(price) or price <= 0):
                raise ValueError("Unknown position exposure")
            invested += abs(shares) * price
        if not math.isfinite(invested):
            raise ValueError("Invalid gross exposure")
        return {"total_equity": equity, "available_cash": cash, "current_invested_capital": invested}

    def process_batch_ticks(self, ticks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Allocate once per symbol using its latest eligible print in the batch."""
        if not ticks:
            return []
        with self._allocation_lock:
            now_ns = time.time_ns()
            latest = {}
            for tick in ticks:
                self._total_ticks_inspected += 1
                if not _eligible_trade(tick, now_ns):
                    continue
                sym = _trade_symbol(tick["symbol"])
                stamp = tick.get("timestamp_ns", now_ns)
                if sym and (sym not in latest or latest[sym][0] <= stamp):
                    latest[sym] = (stamp, tick)

            candidates = []
            tick_map = {}
            with self._entries_lock:
                for sym, (stamp, tick) in latest.items():
                    cand = self.pending_entries.get(sym)
                    if (cand is None or cand.is_triggered or cand._in_flight
                            or stamp < cand._last_observation_ns):
                        continue
                    cand._last_observation_ns = stamp
                    # A resting ask above the trigger is not a breakout trade.
                    price = tick["price"]
                    crossed = (price <= cand.entry_trigger if cand.action == OrderAction.SHORT_SELL
                               else price >= cand.entry_trigger)
                    if not crossed or tick.get("vol_pace", 0) < cand.min_volume_pace:
                        continue
                    cand._in_flight = True
                    candidates.append(cand)
                    tick_map[sym] = tick
            if not candidates:
                return []
            try:
                return self._allocate_entries(candidates, tick_map)
            finally:
                with self._entries_lock:
                    for candidate in candidates:
                        candidate._in_flight = False

    def _allocate_entries(self, qualifying_cands, tick_map):
        try:
            fin = self._extract_broker_financials()
        except (TypeError, ValueError, ArithmeticError) as exc:
            logger.warning("ENTRY_CAPITAL_UNAVAILABLE: %s", exc)
            return []
        alloc_candidates = [
            AllocationCandidate(
                symbol=c.symbol,
                action=c.action,
                price=c.entry_trigger,
                shares=c.suggested_shares,
                stop_price=c.stop_price,
                tp1_price=c.tp1_price,
                rank_ic=c.rank_ic,
                win_rate=c.win_rate,
                reward_risk=c.reward_risk,
                signal_strength=c.signal_strength
            )
            for c in qualifying_cands
        ]

        decisions = self.capital_allocator.allocate_batch(
            candidates=alloc_candidates,
            total_equity=fin["total_equity"],
            available_cash=fin["available_cash"],
            current_invested_capital=fin["current_invested_capital"],
            allow_partial_scaling=True
        )

        fired_records: List[Dict[str, Any]] = []
        from core.oms.order import Order, OrderStatus as _OS

        pending = {c.symbol: c for c in qualifying_cands}
        for dec in decisions:
            sym = dec.symbol
            cand = pending.pop(sym, None)
            if cand is None:
                continue
            if (dec.action != cand.action or type(dec.allocated_shares) is not int
                    or dec.allocated_shares > cand.suggested_shares):
                logger.warning("INVALID_ALLOCATION: %s", sym)
                continue

            t0 = time.perf_counter()
            if not dec.allowed or dec.allocated_shares <= 0:
                with self._entries_lock:
                    cand._in_flight = False
                self._total_entries_preempted += 1
                logger.warning(f"[EntryListener] 標的 {sym} 在競態分配中被阻擋/排擠: {dec.rejection_reason}")
                continue

            oid = f"AUTO-RACE-{sym}-{int(time.time_ns())}"
            entry_order = Order(
                order_id=oid,
                stock_id=sym,
                action=cand.action,
                quantity=dec.allocated_shares,
                price=cand.entry_trigger,
                order_type=OrderPriceType.LMT,
                status=_OS.PENDING
            )

            order_res = self.broker_client.submit_order(order=entry_order)
            order_status = str(order_res.get("status", ""))
            order_id = order_res.get("order_id", oid)

            if order_status in ("FILLED", "SUBMITTED", "PARTIAL_FILLED", "PARTIALLY_FILLED"):
                with self._entries_lock:
                    cand.is_triggered = True
                    cand._in_flight = False
                    cand.order_id = order_id
                self._total_entries_fired += 1
                lat_ms = (time.perf_counter() - t0) * 1000.0
                record = {
                    "timestamp_ns": time.time_ns(),
                    "symbol": sym,
                    "action": cand.action.value,
                    "trigger_price": cand.entry_trigger,
                    "market_price": tick_map[sym].get("price", cand.entry_trigger),
                    "shares": dec.allocated_shares,
                    "requested_shares": cand.suggested_shares,
                    "priority_rank": dec.priority_rank,
                    "priority_score": dec.priority_score,
                    "is_partially_scaled": dec.is_partially_scaled,
                    "order_id": order_id,
                    "latency_ms": round(lat_ms, 3),
                    "order_status": order_status
                }
                self._trigger_audit_log.append(record)
                fired_records.append(record)
                logger.info(
                    f"[EntryListener] 競態優選擊發: {sym} (排名#{dec.priority_rank}, 分數={dec.priority_score:.2f}) "
                    f"股數={dec.allocated_shares}/{cand.suggested_shares} 單號={order_id}"
                )
            else:
                with self._entries_lock:
                    cand._in_flight = False
                logger.error(f"[EntryListener] 委託遭 OMS 拒絕: {sym} 原因={order_res.get('error_reason', order_status)}")

        return fired_records

    def process_tick(self, tick: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """處理單筆行情 Tick，相容走微批次競態分配器"""
        results = self.process_batch_ticks([tick])
        return results[0] if results else None

    def get_telemetry(self) -> Dict[str, Any]:
        with self._entries_lock:
            pending_count = sum(1 for c in self.pending_entries.values() if not c.is_triggered)
            triggered_count = sum(1 for c in self.pending_entries.values() if c.is_triggered)
        return {
            "total_ticks_inspected": self._total_ticks_inspected,
            "total_entries_fired": self._total_entries_fired,
            "total_entries_preempted": self._total_entries_preempted,
            "pending_count": pending_count,
            "triggered_count": triggered_count,
            "recent_audit_records": self._trigger_audit_log[-10:]
        }


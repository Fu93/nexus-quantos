# -*- coding: utf-8 -*-
"""
core/mbo_orderbook_engine.py
================================================================================
Market-by-Order (MBO) L3 to L2 Five-Level Order Book Reconstruction Engine.
================================================================================
Mathematical & Structural Principles:
1. Strict Price-Time Priority FIFO Queuing per price tick.
2. Real-time L3 -> L2 Depth Aggregation (Best 5 Bids and Asks, Volumes, Order Counts).
3. Queue Position Tracking: Determines exact orders and lots ahead for any order_id.
4. Immediate Market Order Sweeping against opposite resting limit book.
5. Order Flow Imbalance (OFI) & Microprice computation:
   - Microprice = (BidVol1 * AskPrice1 + AskVol1 * BidPrice1) / (BidVol1 + AskVol1)
   - OFI = Delta(BidVol) - Delta(AskVol)
6. Optional IPC for typed order events. HTTP and WS client replay do not attach it.
"""

import time
import math
import threading
from typing import Dict, Any, List, Optional
from collections import deque
from dataclasses import dataclass

from core.quote_observations import quote_deltas, spread_ticks

from core.shared_memory_ring_buffer import SharedMemoryRingBuffer


class MBOAction:
    ADD = 1
    MODIFY = 2
    CANCEL = 3
    EXECUTE = 4


class MBOSide:
    BUY = 1
    SELL = -1


class MBOOrderType:
    LIMIT = 1
    MARKET = 2


@dataclass
class MBOOrder:
    order_id: int
    symbol: str
    side: int  # 1=BUY, -1=SELL
    price: float
    volume: int
    order_type: int = MBOOrderType.LIMIT
    timestamp_ns: int = 0
    priority_seq: int = 0


@dataclass
class PriceLevel:
    price: float
    total_volume: int
    order_count: int


@dataclass
class L2Snapshot:
    symbol: str
    timestamp_ns: int
    bids: List[PriceLevel]  # Best 5 bids descending
    asks: List[PriceLevel]  # Best 5 asks ascending
    mid_price: Optional[float]
    microprice: Optional[float]
    spread_ticks: Optional[float]
    spread_bps: Optional[float]
    total_bid_volume: int
    total_ask_volume: int
    book_imbalance: Optional[float]
    ofi: Optional[float]
    last_trade_price: Optional[float] = None
    last_trade_volume: Optional[int] = None
    orders_in_book: int = 0
    cumulative_volume: int = 0
    last_event: Optional[dict] = None

    def to_dict(self) -> Dict[str, Any]:
        def rounded(value, digits):
            return round(value, digits) if value is not None else None

        return {
            "orders_in_book": self.orders_in_book,
            "cumulative_volume": self.cumulative_volume,
            "last_event": dict(self.last_event) if self.last_event else None,
            "symbol": self.symbol,
            "timestamp_ns": self.timestamp_ns,
            "mid_price": rounded(self.mid_price, 4),
            "microprice": rounded(self.microprice, 4),
            "spread_ticks": rounded(self.spread_ticks, 2),
            "spread_bps": rounded(self.spread_bps, 2),
            "total_bid_volume": self.total_bid_volume,
            "total_ask_volume": self.total_ask_volume,
            "book_imbalance": rounded(self.book_imbalance, 4),
            "ofi": rounded(self.ofi, 2),
            "last_trade_price": rounded(self.last_trade_price, 2),
            "last_trade_volume": self.last_trade_volume,
            "bids": [{"level": i + 1, "price": b.price, "volume": b.total_volume, "orders": b.order_count} for i, b in enumerate(self.bids)],
            "asks": [{"level": i + 1, "price": a.price, "volume": a.total_volume, "orders": a.order_count} for i, a in enumerate(self.asks)]
        }


class MBOOrderBookReconstructor:
    """
    Market-by-Order (MBO) L3 Order Book Reconstructor & L2 Aggregator.
    Maintains in-memory FIFO queue per price level and publishes to SharedMemory IPC.
    """

    MAX_ACTIVE_ORDERS = 5000

    def __init__(
        self,
        symbol: str,
        ipc_buffer: Optional[SharedMemoryRingBuffer] = None,
        tick_size: float = 0.5,
        *, enforce_tw_ticks: bool = False,
    ):
        self._lock = threading.RLock()
        self.symbol = symbol
        self.ipc_buffer = ipc_buffer
        self.tick_size = tick_size
        self.enforce_tw_ticks = enforce_tw_ticks

        # Order indices
        self.orders: Dict[int, MBOOrder] = {}  # order_id -> MBOOrder
        self.bids: Dict[float, deque] = {}     # price -> deque[MBOOrder]
        self.asks: Dict[float, deque] = {}     # price -> deque[MBOOrder]

        # Prior snapshot metrics for OFI calculation
        self._prev_top = None
        self._current_ofi = None
        self._event_time_ns = 0
        self._last_event = None

        # Execution stats
        self._priority_counter = 0
        self._last_trade_price = None
        self._last_trade_volume = None
        self._cumulative_volume = 0

    def process_order_event(
        self,
        action: int,
        order_id: int,
        side: int,
        price: float,
        volume: int,
        order_type: int = MBOOrderType.LIMIT,
        timestamp_ns: Optional[int] = None
    ) -> L2Snapshot:
        """
        Processes an incoming MBO event (ADD, MODIFY, CANCEL, EXECUTE).
        Returns the updated L2 order book snapshot and broadcasts to shared memory.
        """
        if type(action) is not int or action not in (1, 2, 3, 4):
            raise ValueError("INVALID_MBO_ACTION")
        if type(order_id) is not int or not 0 < order_id < 2**63:
            raise ValueError("INVALID_MBO_ID")
        if type(order_type) is not int or order_type not in (MBOOrderType.LIMIT, MBOOrderType.MARKET):
            raise ValueError("INVALID_MBO_TYPE")
        if type(side) is not int or side not in (MBOSide.BUY, MBOSide.SELL):
            raise ValueError("INVALID_MBO_SIDE")
        if type(price) not in (int, float) or not 0 <= price <= 1e9 or not math.isfinite(price):
            raise ValueError("INVALID_MBO_PRICE")
        if type(volume) is not int or not 0 <= volume <= 1_000_000_000:
            raise ValueError("INVALID_MBO_VOLUME")
        if action in (MBOAction.ADD, MBOAction.EXECUTE) and not volume:
            raise ValueError("INVALID_MBO_VOLUME")
        if action == MBOAction.ADD and order_type == MBOOrderType.LIMIT and not price:
            raise ValueError("INVALID_MBO_PRICE")
        if self.enforce_tw_ticks and price:
            from core.tick_mesh import is_valid_tick_price, tw_tick_flags

            if not is_valid_tick_price(price, **tw_tick_flags(self.symbol)):
                raise ValueError("INVALID_MBO_PRICE_TICK")

        with self._lock:
            ts = timestamp_ns if timestamp_ns is not None else time.time_ns()
            if type(ts) is not int or not 0 < ts < 2**63 or ts < self._event_time_ns:
                raise ValueError("INVALID_MBO_TIME")
            resting = self.orders.get(order_id)
            prior = resting.volume if resting else 0
            if action == MBOAction.ADD:
                if resting is not None:
                    raise ValueError("DUPLICATE_MBO_ORDER")
                if order_type == MBOOrderType.LIMIT and len(self.orders) >= self.MAX_ACTIVE_ORDERS:
                    crosses = (side == MBOSide.BUY and self.asks and price >= min(self.asks)) or (
                        side == MBOSide.SELL and self.bids and price <= max(self.bids)
                    )
                    if not crosses:
                        raise ValueError(f"MBO_BOOK_CAPACITY_EXCEEDED: max {self.MAX_ACTIVE_ORDERS} resting orders")
            else:
                if resting is None or resting.side != side or order_type != resting.order_type:
                    raise ValueError("UNKNOWN_OR_MISMATCHED_MBO_ORDER")
                if (price > 0 or action == MBOAction.EXECUTE) and price != resting.price:
                    raise ValueError("MBO_PRICE_MISMATCH")
                if action in (MBOAction.CANCEL, MBOAction.EXECUTE) and volume > prior:
                    raise ValueError("MBO_SIZE_EXCEEDS_REMAINING")
                if action == MBOAction.EXECUTE:
                    queue = self.bids if side == MBOSide.BUY else self.asks
                    best = max(queue) if side == MBOSide.BUY else min(queue)
                    if queue[best][0] is not resting:
                        raise ValueError("MBO_PRICE_TIME_PRIORITY")

            before = self._cumulative_volume
            if action == MBOAction.ADD:
                self._handle_add(order_id, side, float(price), volume, order_type, ts)
            elif action == MBOAction.MODIFY:
                self._handle_modify(order_id, volume, ts)
            elif action == MBOAction.CANCEL:
                self._decrement(order_id, volume)
            else:
                self._handle_execute(order_id, float(price), volume)

            filled = self._cumulative_volume - before
            remaining = self.orders[order_id].volume if order_id in self.orders else 0
            self._last_event = {
                "order_id": order_id, "action": action, "side": side, "quantity": volume,
                "filled": filled, "resting": remaining,
                "cancelled": max(0, (volume if action == MBOAction.ADD else prior) - filled - remaining),
            }
            self._event_time_ns = ts
            snapshot = self._get_l2_snapshot_unlocked(update=True)

            # Publish to Shared Memory IPC if configured
            if self.ipc_buffer:
                bid1 = snapshot.bids[0].price if snapshot.bids else 0.0
                bid_vol1 = snapshot.bids[0].total_volume if snapshot.bids else 0
                ask1 = snapshot.asks[0].price if snapshot.asks else 0.0
                ask_vol1 = snapshot.asks[0].total_volume if snapshot.asks else 0

                self.ipc_buffer.write_slot(
                    msg_type=action + 1,  # 2=MBO_ADD, 3=MBO_MODIFY, 4=MBO_CANCEL, 5=MBO_EXEC
                    symbol=self.symbol,
                    price=float(price),
                    volume=volume,
                    side=side,
                    order_id=order_id,
                    bid1=bid1,
                    ask1=ask1,
                    bid_vol1=bid_vol1,
                    ask_vol1=ask_vol1,
                    ofi=snapshot.ofi,
                    timestamp_ns=ts
                )

            return snapshot

    def _handle_add(self, order_id: int, side: int, price: float, volume: int, order_type: int, ts: int):
        self._priority_counter += 1
        order = MBOOrder(
            order_id=order_id,
            symbol=self.symbol,
            side=side,
            price=price,
            volume=volume,
            order_type=order_type,
            timestamp_ns=ts,
            priority_seq=self._priority_counter
        )

        # Market Order Sweeping: if market order or crossing limit order, execute immediately
        if order_type == MBOOrderType.MARKET:
            self._sweep_market_order(order)
            return

        # Check for crossing limits (aggressive crossing order)
        if side == MBOSide.BUY and self.asks and price >= min(self.asks.keys()):
            rem = self._cross_sweep_order(order)
            if rem <= 0:
                return
            order.volume = rem
        elif side == MBOSide.SELL and self.bids and price <= max(self.bids.keys()):
            rem = self._cross_sweep_order(order)
            if rem <= 0:
                return
            order.volume = rem

        # Post to resting book
        self.orders[order_id] = order
        book = self.bids if side == MBOSide.BUY else self.asks
        if price not in book:
            book[price] = deque()
        book[price].append(order)

    def _handle_modify(self, order_id: int, new_volume: int, ts: int):
        order = self.orders[order_id]
        if not new_volume:
            self._remove_order(order)
            return
        if new_volume > order.volume:
            # A size increase loses time priority, a decrease keeps it.
            book = self.bids if order.side == MBOSide.BUY else self.asks
            queue = book[order.price]
            queue.remove(order)
            self._priority_counter += 1
            order.priority_seq = self._priority_counter
            order.timestamp_ns = ts
            queue.append(order)
        order.volume = new_volume

    def _remove_order(self, order: MBOOrder):
        book = self.bids if order.side == MBOSide.BUY else self.asks
        queue = book[order.price]
        queue.remove(order)
        if not queue:
            del book[order.price]
        del self.orders[order.order_id]

    def _decrement(self, order_id: int, volume: int):
        order = self.orders[order_id]
        if not volume or volume == order.volume:
            self._remove_order(order)
        else:
            order.volume -= volume

    def _handle_execute(self, order_id: int, exec_price: float, exec_volume: int):
        self._decrement(order_id, exec_volume)
        self._last_trade_price = exec_price
        self._last_trade_volume = exec_volume
        self._cumulative_volume += exec_volume

    def _sweep_market_order(self, order: MBOOrder):
        """Sweeps incoming market order against resting book."""
        book = self.asks if order.side == MBOSide.BUY else self.bids
        rem_vol = order.volume

        while rem_vol > 0 and book:
            best_price = min(book.keys()) if order.side == MBOSide.BUY else max(book.keys())
            q = book[best_price]
            while q and rem_vol > 0:
                resting = q[0]
                fill_vol = min(rem_vol, resting.volume)
                self._handle_execute(resting.order_id, best_price, fill_vol)
                rem_vol -= fill_vol

    def _cross_sweep_order(self, order: MBOOrder) -> int:
        """Sweeps crossing limit order against opposing book."""
        book = self.asks if order.side == MBOSide.BUY else self.bids
        rem_vol = order.volume

        while rem_vol > 0 and book:
            best_price = min(book.keys()) if order.side == MBOSide.BUY else max(book.keys())
            is_crossing = (order.side == MBOSide.BUY and order.price >= best_price) or \
                          (order.side == MBOSide.SELL and order.price <= best_price)
            if not is_crossing:
                break

            q = book[best_price]
            while q and rem_vol > 0:
                resting = q[0]
                fill_vol = min(rem_vol, resting.volume)
                self._handle_execute(resting.order_id, best_price, fill_vol)
                rem_vol -= fill_vol

        return rem_vol

    def get_l2_snapshot(self, depth: int = 5) -> L2Snapshot:
        """
        Aggregates L3 orders into Best-N L2 Order Book depth snapshot.
        Calculates Microprice, Book Imbalance, and Order Flow Imbalance (OFI).
        """
        if type(depth) is not int or not 1 <= depth <= 5000:
            raise ValueError("INVALID_MBO_DEPTH")
        with self._lock:
            return self._get_l2_snapshot_unlocked(depth=depth)

    def _get_l2_snapshot_unlocked(self, depth: int = 5, *, update: bool = False) -> L2Snapshot:
        sorted_bid_prices = sorted(self.bids.keys(), reverse=True)
        sorted_ask_prices = sorted(self.asks.keys())

        bids_l2 = []
        for p in sorted_bid_prices[:depth]:
            v = sum(o.volume for o in self.bids[p])
            bids_l2.append(PriceLevel(price=p, total_volume=v, order_count=len(self.bids[p])))

        asks_l2 = []
        for p in sorted_ask_prices[:depth]:
            v = sum(o.volume for o in self.asks[p])
            asks_l2.append(PriceLevel(price=p, total_volume=v, order_count=len(self.asks[p])))

        bid1 = bids_l2[0].price if bids_l2 else 0.0
        bid_vol1 = bids_l2[0].total_volume if bids_l2 else 0
        ask1 = asks_l2[0].price if asks_l2 else 0.0
        ask_vol1 = asks_l2[0].total_volume if asks_l2 else 0

        total_bid_vol = sum(b.total_volume for b in bids_l2)
        total_ask_vol = sum(a.total_volume for a in asks_l2)

        paired = bid1 > 0 and ask1 > bid1
        mid = microprice = ticks = spread_bps = imbalance = top = None
        if paired:
            mid = (bid1 + ask1) / 2
            microprice = (bid_vol1 * ask1 + ask_vol1 * bid1) / (bid_vol1 + ask_vol1)
            ticks = spread_ticks(self.symbol, bid1, ask1)
            spread_bps = ((ask1 - bid1) / mid) * 10000.0
            imbalance = (total_bid_vol - total_ask_vol) / (total_bid_vol + total_ask_vol)
            top = {"bid_price_1": bid1, "ask_price_1": ask1,
                   "bid_volume_1": bid_vol1, "ask_volume_1": ask_vol1}

        # Only an accepted order event advances the prior quote. Inspecting the
        # same state or changing requested depth must leave the interval intact.
        if update:
            self._current_ofi = None
            if self._prev_top and top:
                bid_delta, ask_delta = quote_deltas(self._prev_top, top)
                self._current_ofi = bid_delta - ask_delta
            self._prev_top = top

        return L2Snapshot(
            symbol=self.symbol,
            timestamp_ns=self._event_time_ns,
            bids=bids_l2,
            asks=asks_l2,
            mid_price=mid,
            microprice=microprice,
            spread_ticks=ticks,
            spread_bps=spread_bps,
            total_bid_volume=total_bid_vol,
            total_ask_volume=total_ask_vol,
            book_imbalance=imbalance,
            ofi=self._current_ofi,
            last_trade_price=self._last_trade_price,
            last_trade_volume=self._last_trade_volume,
            orders_in_book=len(self.orders),
            cumulative_volume=self._cumulative_volume,
            last_event=dict(self._last_event) if self._last_event else None,
        )

    def get_queue_position(self, order_id: int) -> Optional[Dict[str, Any]]:
        """
        Determines queue priority and volume ahead for an order in the book.
        """
        with self._lock:
            if order_id not in self.orders:
                return None

            target = self.orders[order_id]
            book = self.bids if target.side == MBOSide.BUY else self.asks
            if target.price not in book:
                return None

            q = book[target.price]
            orders_ahead = 0
            volume_ahead = 0

            for o in q:
                if o.order_id == order_id:
                    break
                orders_ahead += 1
                volume_ahead += o.volume

            total_price_vol = sum(o.volume for o in q)
            rank_pct = (volume_ahead / total_price_vol * 100.0) if total_price_vol > 0 else 0.0

            return {
                "order_id": order_id,
                "symbol": self.symbol,
                "side": "BUY" if target.side == MBOSide.BUY else "SELL",
                "price": target.price,
                "order_volume": target.volume,
                "orders_ahead": orders_ahead,
                "volume_ahead": volume_ahead,
                "total_level_volume": total_price_vol,
                "queue_percentile": round(rank_pct, 1),
                "is_at_head": bool(orders_ahead == 0)
            }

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
6. Inter-Process Communication (IPC) integration with SharedMemoryRingBuffer (< 15ms).
7. Strict Zero-Emoji compliance.
"""

import sys
import time
import math
import threading
from typing import Dict, Any, List, Optional, Tuple
from collections import deque
from dataclasses import dataclass, field, asdict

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
    mid_price: float
    microprice: float
    spread_ticks: float
    spread_bps: float
    total_bid_volume: int
    total_ask_volume: int
    book_imbalance: float  # (BidVol - AskVol) / (BidVol + AskVol)
    ofi: float
    last_trade_price: float = 0.0
    last_trade_volume: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timestamp_ns": self.timestamp_ns,
            "mid_price": round(self.mid_price, 2),
            "microprice": round(self.microprice, 4),
            "spread_ticks": round(self.spread_ticks, 2),
            "spread_bps": round(self.spread_bps, 2),
            "total_bid_volume": self.total_bid_volume,
            "total_ask_volume": self.total_ask_volume,
            "book_imbalance": round(self.book_imbalance, 4),
            "ofi": round(self.ofi, 2),
            "last_trade_price": round(self.last_trade_price, 2),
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
        tick_size: float = 0.5
    ):
        self._lock = threading.RLock()
        self.symbol = symbol
        self.ipc_buffer = ipc_buffer
        self.tick_size = tick_size

        # Order indices
        self.orders: Dict[int, MBOOrder] = {}  # order_id -> MBOOrder
        self.bids: Dict[float, deque] = {}     # price -> deque[MBOOrder]
        self.asks: Dict[float, deque] = {}     # price -> deque[MBOOrder]

        # Prior snapshot metrics for OFI calculation
        self._prev_bid1 = 0.0
        self._prev_bid1_vol = 0
        self._prev_ask1 = 0.0
        self._prev_ask1_vol = 0
        self._current_ofi = 0.0

        # Execution stats
        self._priority_counter = 0
        self._last_trade_price = 0.0
        self._last_trade_volume = 0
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
        ts = timestamp_ns if timestamp_ns is not None else time.time_ns()
        if not isinstance(price, (int, float)) or not math.isfinite(float(price)) or float(price) < 0.0:
            raise ValueError(f"INVALID_MBO_PRICE: price must be finite and >= 0 (got {price})")
        if not isinstance(volume, int) or volume < 0 or volume > 1_000_000_000:
            raise ValueError(f"INVALID_MBO_VOLUME: volume out of bounds (got {volume})")
        if side not in (MBOSide.BUY, MBOSide.SELL):
            raise ValueError(f"INVALID_MBO_SIDE: side must be 1 or -1 (got {side})")

        with self._lock:
            if action == MBOAction.ADD and order_id not in self.orders and len(self.orders) >= self.MAX_ACTIVE_ORDERS:
                raise ValueError(f"MBO_BOOK_CAPACITY_EXCEEDED: max {self.MAX_ACTIVE_ORDERS} resting orders per symbol")

            if action == MBOAction.ADD:
                self._handle_add(order_id, side, float(price), volume, order_type, ts)
            elif action == MBOAction.MODIFY:
                self._handle_modify(order_id, volume, ts)
            elif action == MBOAction.CANCEL:
                self._handle_cancel(order_id, volume, ts)
            elif action == MBOAction.EXECUTE:
                self._handle_execute(order_id, float(price), volume, ts)

            snapshot = self.get_l2_snapshot()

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
        if volume <= 0:
            return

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
            self._sweep_market_order(order, ts)
            return

        # Check for crossing limits (aggressive crossing order)
        if side == MBOSide.BUY and self.asks and price >= min(self.asks.keys()):
            rem = self._cross_sweep_order(order, ts)
            if rem <= 0:
                return
            order.volume = rem
        elif side == MBOSide.SELL and self.bids and price <= max(self.bids.keys()):
            rem = self._cross_sweep_order(order, ts)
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
        if order_id not in self.orders:
            return
        order = self.orders[order_id]
        if new_volume <= 0:
            self._handle_cancel(order_id, order.volume, ts)
            return

        if new_volume > order.volume:
            # Volume increase loses queue priority: moved to tail of price deque
            book = self.bids if order.side == MBOSide.BUY else self.asks
            if order.price in book:
                try:
                    book[order.price].remove(order)
                except ValueError:
                    pass
                order.volume = new_volume
                self._priority_counter += 1
                order.priority_seq = self._priority_counter
                book[order.price].append(order)
        else:
            # Volume decrease retains queue priority
            order.volume = new_volume

    def _handle_cancel(self, order_id: int, cancel_volume: Optional[int], ts: int):
        if order_id not in self.orders:
            return
        order = self.orders[order_id]
        cv = cancel_volume if cancel_volume and cancel_volume > 0 else order.volume

        if cv >= order.volume:
            # Remove entire order
            del self.orders[order_id]
            book = self.bids if order.side == MBOSide.BUY else self.asks
            if order.price in book:
                try:
                    book[order.price].remove(order)
                except ValueError:
                    pass
                if not book[order.price]:
                    del book[order.price]
        else:
            order.volume -= cv

    def _handle_execute(self, order_id: int, exec_price: float, exec_volume: int, ts: int):
        self._last_trade_price = exec_price
        self._last_trade_volume = exec_volume
        self._cumulative_volume += exec_volume

        if order_id in self.orders:
            order = self.orders[order_id]
            if exec_volume >= order.volume:
                del self.orders[order_id]
                book = self.bids if order.side == MBOSide.BUY else self.asks
                if order.price in book:
                    try:
                        book[order.price].remove(order)
                    except ValueError:
                        pass
                    if not book[order.price]:
                        del book[order.price]
            else:
                order.volume -= exec_volume

    def _sweep_market_order(self, order: MBOOrder, ts: int):
        """Sweeps incoming market order against resting book."""
        book = self.asks if order.side == MBOSide.BUY else self.bids
        rem_vol = order.volume

        while rem_vol > 0 and book:
            best_price = min(book.keys()) if order.side == MBOSide.BUY else max(book.keys())
            q = book[best_price]
            while q and rem_vol > 0:
                resting = q[0]
                fill_vol = min(rem_vol, resting.volume)
                self._handle_execute(resting.order_id, best_price, fill_vol, ts)
                rem_vol -= fill_vol
            if not q and best_price in book:
                del book[best_price]

    def _cross_sweep_order(self, order: MBOOrder, ts: int) -> int:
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
                self._handle_execute(resting.order_id, best_price, fill_vol, ts)
                rem_vol -= fill_vol
            if not q and best_price in book:
                del book[best_price]

        return rem_vol

    def get_l2_snapshot(self, depth: int = 5) -> L2Snapshot:
        """
        Aggregates L3 orders into Best-N L2 Order Book depth snapshot.
        Calculates Microprice, Book Imbalance, and Order Flow Imbalance (OFI).
        """
        with self._lock:
            return self._get_l2_snapshot_unlocked(depth=depth)

    def _get_l2_snapshot_unlocked(self, depth: int = 5) -> L2Snapshot:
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

        # Mid Price and Microprice
        if bid1 > 0 and ask1 > 0:
            mid = (bid1 + ask1) * 0.5
            tot_v1 = bid_vol1 + ask_vol1
            microprice = (bid_vol1 * ask1 + ask_vol1 * bid1) / tot_v1 if tot_v1 > 0 else mid
            try:
                from core.tick_mesh import get_tick_size
                effective_tick = get_tick_size(mid)
            except Exception:
                effective_tick = self.tick_size if self.tick_size > 0 else 0.5
            spread_ticks = (ask1 - bid1) / effective_tick if effective_tick > 0 else 0.0
            spread_bps = ((ask1 - bid1) / mid) * 10000.0
        elif bid1 > 0:
            mid = bid1
            microprice = bid1
            spread_ticks = 0.0
            spread_bps = 0.0
        elif ask1 > 0:
            mid = ask1
            microprice = ask1
            spread_ticks = 0.0
            spread_bps = 0.0
        else:
            mid = self._last_trade_price
            microprice = self._last_trade_price
            spread_ticks = 0.0
            spread_bps = 0.0

        # Book Imbalance
        denom = total_bid_vol + total_ask_vol
        imbalance = (total_bid_vol - total_ask_vol) / denom if denom > 0 else 0.0

        # Calculate Cont-Kukanov-Stoikov Order Flow Imbalance (OFI)
        if self._prev_bid1 > 0 and self._prev_ask1 > 0:
            if bid1 > self._prev_bid1:
                delta_bid = bid_vol1
            elif bid1 == self._prev_bid1:
                delta_bid = bid_vol1 - self._prev_bid1_vol
            else:
                delta_bid = -self._prev_bid1_vol

            if ask1 < self._prev_ask1:
                delta_ask = ask_vol1
            elif ask1 == self._prev_ask1:
                delta_ask = ask_vol1 - self._prev_ask1_vol
            else:
                delta_ask = -self._prev_ask1_vol

            self._current_ofi = float(delta_bid - delta_ask)

        self._prev_bid1 = bid1
        self._prev_bid1_vol = bid_vol1
        self._prev_ask1 = ask1
        self._prev_ask1_vol = ask_vol1

        return L2Snapshot(
            symbol=self.symbol,
            timestamp_ns=time.time_ns(),
            bids=bids_l2,
            asks=asks_l2,
            mid_price=mid,
            microprice=microprice,
            spread_ticks=spread_ticks,
            spread_bps=spread_bps,
            total_bid_volume=total_bid_vol,
            total_ask_volume=total_ask_vol,
            book_imbalance=imbalance,
            ofi=self._current_ofi,
            last_trade_price=self._last_trade_price,
            last_trade_volume=self._last_trade_volume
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

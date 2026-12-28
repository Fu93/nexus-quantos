"""Per-session, per-symbol order-flow estimates from ordered trade observations.

A caller supplies one unit (shares, lots or contracts) for the entire stream.
Prices and quantities are validated before a trade can change the running totals.
The most recently supplied book must precede the trade. The aggressor is an
estimate, including when a trade executes at the prevailing bid or offer.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from numbers import Integral, Real
from threading import RLock

from core.tick_mesh import get_tick_size, tick_step, tw_tick_flags
from core.twse_tmp_parser import TMPFormat6Message


def get_twse_tick_size(price: float) -> float:
    """Compatibility helper for ordinary shares."""
    return get_tick_size(price)


def _positive_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral) or not 0 < value < 2**64:
        raise ValueError(f"Invalid {name}")
    return int(value)


def _code(symbol: str) -> str:
    return symbol.strip().upper().removesuffix(".TWO").removesuffix(".TW")


@dataclass(frozen=True)
class AggressiveTick:
    timestamp_us: int
    price: float
    volume: int
    direction: int   # +1 estimated buyer, -1 estimated seller, 0 unknown
    aggressor_type: str
    cvd_after: int | None
    micro_price: float | None
    spread: float | None


@dataclass
class FootprintLevel:
    price: float
    bid_vol: int
    ask_vol: int
    total_vol: int
    delta: int | None
    is_poc: bool = False
    is_ask_imbalance: bool = False
    is_bid_imbalance: bool = False
    unknown_vol: int = 0


@dataclass
class RealtimeFootprintBar:
    symbol: str
    start_time_us: int
    end_time_us: int
    open: float
    high: float
    low: float
    close: float
    total_vol: int
    total_delta: int | None
    poc_price: float | None
    value_area_high: float | None
    value_area_low: float | None
    levels: list[FootprintLevel]
    stacked_buy_imbalances: list[float]
    stacked_sell_imbalances: list[float]
    unknown_vol: int = 0


def _value_area(levels: list[FootprintLevel], total: int):
    peak = max(row.total_vol for row in levels)
    maxima = [i for i, row in enumerate(levels) if row.total_vol == peak]
    if len(maxima) != 1:
        return None, None, None
    lower = upper = maxima[0]
    poc = levels[lower]
    poc.is_poc = True
    included = peak
    while 10 * included < 7 * total:
        above = levels[upper + 1].total_vol if upper + 1 < len(levels) else -1
        below = levels[lower - 1].total_vol if lower else -1
        if above >= below:
            upper += 1
            included += above
        else:
            lower -= 1
            included += below
    return poc.price, levels[lower].price, levels[upper].price


class InstitutionalOrderFlowEngine:
    """One session of ordered executions. Missing history is never backfilled."""

    def __init__(self, symbol: str, imbalance_ratio: float = 3.0, *, volume_unit: str = "input_units"):
        if not isinstance(symbol, str) or not _code(symbol):
            raise ValueError("Missing symbol")
        if (type(imbalance_ratio) not in (int, float) or not math.isfinite(imbalance_ratio)
                or imbalance_ratio <= 1):
            raise ValueError("Imbalance ratio must exceed one")
        if volume_unit not in ("shares", "lots", "contracts", "input_units"):
            raise ValueError("Unknown trade volume unit")
        self.symbol = _code(symbol)
        self.volume_unit = volume_unit
        self.imbalance_ratio = imbalance_ratio
        self._tick_flags = tw_tick_flags(self.symbol)
        self._lock = RLock()
        self._set_top(None)
        self.prev_trade_price = None
        self.prev_direction = 0
        self._last_move = 0
        self._timestamp = self._closed_through = 0
        self._packet_sequence = self._packet_volume = 0
        self._missing_volume = 0
        self.cumulative_cvd = 0
        self.total_volume = self.buy_volume = self.sell_volume = self.unknown_volume = 0
        self.tick_count = self.completed_bar_count = 0
        self._reset_bar()
        self.completed_bars: list[RealtimeFootprintBar] = []
        self.recent_ticks: list[AggressiveTick] = []

    def _reset_bar(self):
        self.bar_open = self.bar_close = None
        self.bar_volume = self.bar_start_time_us = 0
        self.bar_levels: dict[float, dict[str, int]] = {}

    def _price(self, value) -> float:
        if (isinstance(value, bool) or not isinstance(value, Real) or not 0 < value < 1e12
                or not math.isfinite(value)):
            raise ValueError("Invalid trade or quote price")
        tick = get_tick_size(value, **self._tick_flags)
        cents = round(value * 100)
        if cents <= 0 or cents % round(tick * 100) or abs(cents - value * 100) > 1e-6:
            raise ValueError("Off-grid trade or quote price")
        return cents / 100

    def _top(self, bids, asks):
        if not bids or not asks:
            return None
        bid, bq = bids[0]
        ask, aq = asks[0]
        bid, ask = self._price(bid), self._price(ask)
        if bid >= ask:
            raise ValueError("Locked or crossed book")
        return bid, _positive_int(bq, "bid quantity"), ask, _positive_int(aq, "ask quantity")

    def _set_top(self, top):
        self.best_bid_price, self.best_bid_qty, self.best_ask_price, self.best_ask_qty = (
            top or (None, 0, None, 0)
        )

    def update_book_depth(self, bids, asks):
        """Replace the quote atomically. Never pair new depth with a stale side."""
        with self._lock:
            self._set_top(None)
            self._set_top(self._top(bids, asks))

    def compute_micro_price(self) -> float | None:
        with self._lock:
            if self.best_bid_price is None:
                return None
            return round(
                (self.best_bid_price * self.best_ask_qty + self.best_ask_price * self.best_bid_qty)
                / (self.best_bid_qty + self.best_ask_qty), 6
            )

    def _spread(self) -> float | None:
        return None if self.best_bid_price is None else round(self.best_ask_price - self.best_bid_price, 2)

    def _classify(self, price, move):
        if self.best_bid_price is not None:
            # Compare in integer cents to keep an exact midpoint neutral.
            diff = 2 * round(price * 100) - round(self.best_bid_price * 100) - round(self.best_ask_price * 100)
            if price >= self.best_ask_price:
                return 1, "QUOTE_ASK"
            if price <= self.best_bid_price:
                return -1, "QUOTE_BID"
            if diff:
                return (1, "ABOVE_MID") if diff > 0 else (-1, "BELOW_MID")
        if move:
            return (1, "UPTICK") if move > 0 else (-1, "DOWNTICK")
        if self._last_move:
            return self._last_move, "CARRY"
        return 0, "UNKNOWN"

    def process_tick(self, timestamp_us: int, price: float, volume: int) -> AggressiveTick:
        """Record one execution. Multiple distinct trades can share a timestamp."""
        with self._lock:
            timestamp_us = _positive_int(timestamp_us, "timestamp")
            if timestamp_us < self._timestamp or timestamp_us <= self._closed_through:
                raise ValueError("Trade outside the open interval")
            volume = _positive_int(volume, "trade quantity")
            price = self._price(price)
            prev = self.prev_trade_price
            move = 0 if prev is None else (price > prev) - (price < prev)
            direction, method = self._classify(price, move)
            self._timestamp = timestamp_us
            self._last_move = move or self._last_move
            self.prev_direction, self.prev_trade_price = direction, price
            self.cumulative_cvd += direction * volume
            self.total_volume += volume
            self.tick_count += 1
            if self.bar_open is None:
                self.bar_open = price
                self.bar_start_time_us = timestamp_us
            self.bar_close = price
            self.bar_volume += volume
            level = self.bar_levels.setdefault(price, {"bid": 0, "ask": 0, "unknown": 0})
            if direction > 0:
                self.buy_volume += volume
                level["ask"] += volume
            elif direction < 0:
                self.sell_volume += volume
                level["bid"] += volume
            else:
                self.unknown_volume += volume
                level["unknown"] += volume
            tick = AggressiveTick(
                timestamp_us, price, volume, direction, method,
                self.cumulative_cvd if self.buy_volume + self.sell_volume else None,
                self.compute_micro_price(), self._spread(),
            )
            self.recent_ticks.append(tick)
            del self.recent_ticks[:-1000]
            return tick

    def process_tmp_format_6(self, msg: TMPFormat6Message) -> AggressiveTick:
        """Ingest the project's replay format. Terminal quotes are post-trade."""
        with self._lock:
            if (_code(msg.symbol) != self.symbol or msg.header.msg_type != 6 or not msg.is_continuous
                    or msg.is_halt or msg.is_volatility_interruption):
                raise ValueError("Unexpected instrument or match state")
            seq = _positive_int(msg.header.sequence_number, "sequence number")
            cumulative = _positive_int(msg.cumulative_volume, "cumulative volume")
            volume = _positive_int(msg.match_volume, "trade quantity")
            gap = cumulative - self._packet_volume - volume
            if seq <= self._packet_sequence or gap < 0:
                raise ValueError("Replayed or inconsistent match")
            top = None
            if msg.is_terminal_sweep:
                top = self._top([(b.price, b.quantity) for b in msg.bids],
                                [(a.price, a.quantity) for a in msg.asks])
            saved = (self.best_bid_price, self.best_bid_qty, self.best_ask_price, self.best_ask_qty)
            prev, move = self.prev_trade_price, self._last_move
            if gap:
                # A prior quote and tick rule are invalid across unobserved executions.
                self._set_top(None)
                self.prev_trade_price, self._last_move = None, 0
            try:
                tick = self.process_tick(msg.match_time_us, msg.match_price, volume)
            except (TypeError, ValueError):
                self._set_top(saved)
                self.prev_trade_price, self._last_move = prev, move
                raise
            self._packet_sequence, self._packet_volume = seq, cumulative
            self._missing_volume += gap
            if msg.is_terminal_sweep:
                self._set_top(top)
            return tick

    def _diagonals(self, levels):
        buys, sells = [], []
        count_buy = count_sell = 0
        for lower, upper in zip(levels, levels[1:]):
            # A price gap, unclassified volume or missing denominator breaks a stack.
            comparable = (
                not lower.unknown_vol and not upper.unknown_vol and lower.bid_vol > 0 and upper.ask_vol > 0
                and tick_step(lower.price, 1, **self._tick_flags) == upper.price
            )
            upper.is_ask_imbalance = comparable and upper.ask_vol / lower.bid_vol >= self.imbalance_ratio
            lower.is_bid_imbalance = comparable and lower.bid_vol / upper.ask_vol >= self.imbalance_ratio
            count_buy = count_buy + 1 if upper.is_ask_imbalance else 0
            count_sell = count_sell + 1 if lower.is_bid_imbalance else 0
            if count_buy >= 3:
                buys.append(upper.price)
            if count_sell >= 3:
                sells.append(lower.price)
        return buys, sells

    def close_current_bar(self, end_time_us: int) -> RealtimeFootprintBar | None:
        with self._lock:
            if self.bar_open is None:
                return None
            end_time_us = _positive_int(end_time_us, "bar end")
            if end_time_us < self._timestamp:
                raise ValueError("Bar ends before its final observation")
            levels = []
            for price, values in sorted(self.bar_levels.items()):
                bid, ask, unknown = values["bid"], values["ask"], values["unknown"]
                levels.append(FootprintLevel(price, bid, ask, bid + ask + unknown,
                                             ask - bid if ask + bid else None, unknown_vol=unknown))
            unclassified = sum(row.unknown_vol for row in levels)
            delta = sum(row.delta or 0 for row in levels) if unclassified < self.bar_volume else None
            poc, low, high = _value_area(levels, self.bar_volume)
            buys, sells = self._diagonals(levels)
            bar = RealtimeFootprintBar(
                symbol=self.symbol, start_time_us=self.bar_start_time_us, end_time_us=end_time_us,
                open=self.bar_open, high=levels[-1].price, low=levels[0].price, close=self.bar_close,
                total_vol=self.bar_volume, total_delta=delta, unknown_vol=unclassified,
                poc_price=poc, value_area_high=high, value_area_low=low, levels=levels,
                stacked_buy_imbalances=buys, stacked_sell_imbalances=sells,
            )
            self.completed_bars.append(bar)
            del self.completed_bars[:-1000]
            self.completed_bar_count += 1
            self._closed_through = end_time_us
            self._reset_bar()
            return bar

    def get_order_flow_snapshot(self) -> dict:
        """Summarize classified volume separately from missing or unclassified trades."""
        with self._lock:
            known = self.buy_volume + self.sell_volume
            return {
                "status": "success" if self.tick_count else "DATA_UNAVAILABLE",
                "reason": None if self.tick_count else "NO_TICK_DATA",
                "symbol": self.symbol, "timestamp_us": self._timestamp or None,
                "volume_unit": self.volume_unit, "direction_method": "quote_midpoint_then_tick_rule",
                "direction_is_estimate": True, "classified_volume": known,
                "classified_fraction": known / self.total_volume if self.total_volume else None,
                "buy_volume": self.buy_volume, "sell_volume": self.sell_volume,
                "unknown_volume": self.unknown_volume, "total_volume": self.total_volume,
                "unobserved_packet_volume": self._missing_volume,
                "cumulative_cvd": self.cumulative_cvd if known else None,
                "micro_price": self.compute_micro_price(), "spread": self._spread(),
                "best_bid": self.best_bid_price, "best_ask": self.best_ask_price,
                "tick_count": self.tick_count, "recent_tick_count": len(self.recent_ticks),
                "completed_bar_count": self.completed_bar_count, "current_forming_volume": self.bar_volume,
            }
